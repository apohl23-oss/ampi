"""HTTP bridge between the n8n container and this computer (Python standard library only).

n8n runs in a container and cannot reach services that listen on 127.0.0.1 here. The bridge listens on the
container network's gateway address only, accepts clients from that network only and offers:

  GET  /health                       state of the bridge (bridge token)
  POST /ollama/api/chat              the local model (Ollama), models from an allow-list (bridge token)
  POST /slice                        builds a name tag and slices it for a printer (bridge token)
  GET  /jobs/<job>/<file>            a sliced file (bridge token)
  PUT  /orders/<number>              keeps an order's customer data for the status mails (bridge token)
  GET  /orders/<number>              reads it back (bridge token)
  *    /ampi/<path>                  passed through to AMPI unchanged; AMPI checks the client's own token

Settings: the file named by AMPI_N8N_CONFIG, else ~/.config/ampi-n8n/config.json (see bridge.example.json).
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import nametag  # noqa: E402
import slicer  # noqa: E402

log = logging.getLogger("ampi-n8n-bridge")
CONFIG = Path(os.environ.get("AMPI_N8N_CONFIG") or Path.home() / ".config/ampi-n8n/config.json")
MAX_BODY = 64 * 1024 * 1024
JOB_RE = re.compile(r"^[a-z0-9-]{6,64}$")
FILE_RE = re.compile(r"^[A-Za-z0-9._-]{1,120}\.gcode(\.3mf)?$")
ORDER_RE = re.compile(r"^[A-Za-z0-9-]{1,40}$")
AMPI_TIMEOUT = 900                     # seconds
# One slicer run at a time: two orders that arrive together would otherwise start two slicers at once.
SLICE_LOCK = threading.Lock()


def load_config() -> dict:
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    cfg["network"] = ipaddress.ip_network(cfg["allowed_client_network"])
    cfg["jobs"] = Path(cfg.get("jobs_dir") or "~/ampi-n8n/jobs").expanduser()
    cfg["orders"] = Path(cfg.get("orders_dir") or "~/ampi-n8n/orders").expanduser()
    return cfg


class Handler(BaseHTTPRequestHandler):
    server_version = "ampi-n8n-bridge/1"
    cfg: dict = {}

    def log_message(self, fmt, *args):  # one line per request in the journal, never headers
        log.info("%s %s", self.address_string(), fmt % args)

    # --- helpers -----------------------------------------------------------
    def _json(self, status: int, data) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _allowed_client(self) -> bool:
        try:
            return ipaddress.ip_address(self.client_address[0]) in self.cfg["network"]
        except ValueError:
            return False

    def _token_ok(self) -> bool:
        header = self.headers.get("Authorization", "")
        given = header[7:] if header.startswith("Bearer ") else ""
        return bool(given) and hmac.compare_digest(given.encode(), self.cfg["token"].encode())

    def _body(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            raise ValueError("body too large")
        return self.rfile.read(length) if length else b""

    # --- dispatch ----------------------------------------------------------
    def _handle(self, method: str) -> None:
        if not self._allowed_client():
            return self._json(403, {"error": "client not allowed"})
        path = self.path.split("?", 1)[0]
        if path.startswith("/ampi/"):
            return self._ampi(method)
        if not self._token_ok():
            return self._json(401, {"error": "bridge token required"})
        try:
            if method == "GET" and path == "/health":
                return self._json(200, {"ok": True, "model": self.cfg["model"], "printers": sorted(slicer.PRINTERS)})
            if method == "POST" and path == "/ollama/api/chat":
                return self._ollama()
            if method == "POST" and path == "/slice":
                return self._slice()
            if method == "GET" and path.startswith("/jobs/"):
                return self._job_file(path)
            if method in ("GET", "PUT") and path.startswith("/orders/"):
                return self._order(method, path)
        except (ValueError, KeyError, FileNotFoundError) as exc:
            return self._json(400, {"error": str(exc)})
        except Exception as exc:  # the n8n run shows the reason
            log.exception("request failed")
            return self._json(500, {"error": f"{type(exc).__name__}: {exc}"})
        return self._json(404, {"error": "not found"})

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PUT(self):
        self._handle("PUT")

    def do_DELETE(self):
        self._handle("DELETE")

    # --- endpoints ---------------------------------------------------------
    def _ollama(self) -> None:
        payload = json.loads(self._body() or b"{}")
        if payload.get("model") not in self.cfg["models"]:
            raise ValueError(f"model not allowed: {payload.get('model')}")
        payload["stream"] = False
        req = urllib.request.Request(self.cfg["ollama_url"] + "/api/chat", data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        started = time.monotonic()
        with urllib.request.urlopen(req, timeout=300) as resp:
            result = json.loads(resp.read())
        result["bridge_seconds"] = round(time.monotonic() - started, 1)
        self._json(200, result)

    def _slice(self) -> None:
        order = json.loads(self._body() or b"{}")
        printer = str(order["printer"])
        text = nametag.clean_text(order["text"])
        job = f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
        folder = self.cfg["jobs"] / job
        reference = re.sub(r"[^A-Za-z0-9-]", "", str(order.get("order") or ""))[:24] or "auftrag"
        stl = folder / f"namensschild-{reference}.stl"
        copies = max(1, int(order.get("copies") or 1))
        # all tags of an order on as few plates as possible; the queue prints the plate as many times as needed
        on_plate = nametag.per_plate(copies, nametag.measure(text))
        model = nametag.build(text, stl, copies=on_plate)
        preset = slicer.filament_preset(printer, str(order.get("spool_name") or ""), str(order.get("material") or "PLA"))
        with SLICE_LOCK:
            sliced = slicer.slice_stl(stl, printer, preset, folder, colour=str(order.get("colour") or ""))
        name = Path(sliced["file"]).name
        self._json(200, {"job": job, "file": name, "download": f"/jobs/{job}/{name}", "filament_preset": preset,
                         "model": model, "print_minutes": sliced["print_minutes"],
                         "filament_g": sliced["filament_g"], "size": sliced["size"], "copies": copies,
                         "per_plate": on_plate, "plates": copies // on_plate,
                         "bed_type": sliced.get("bed_type"), "bed_temp": sliced.get("bed_temp"),
                         "nozzle_temp": sliced.get("nozzle_temp")})

    def _order(self, method: str, path: str) -> None:
        number = path.split("/", 2)[2]
        if not ORDER_RE.match(number):
            raise ValueError("bad order number")
        target = self.cfg["orders"] / f"{number}.json"
        if method == "GET":
            return self._json(200, json.loads(target.read_text(encoding="utf-8")))
        data = json.loads(self._body() or b"{}")
        if not isinstance(data, dict):
            raise ValueError("an order is a JSON object")
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_suffix(".part")
        part.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        part.replace(target)                           # whole or not at all, also when n8n asks at the same moment
        self._json(200, {"ok": True, "order": number})

    def _job_file(self, path: str) -> None:
        parts = path.split("/")
        if len(parts) != 4 or not JOB_RE.match(parts[2]) or not FILE_RE.match(parts[3]):
            raise ValueError("bad job file")
        file = self.cfg["jobs"] / parts[2] / parts[3]
        data = file.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Disposition", f'attachment; filename="{parts[3]}"')
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _ampi(self, method: str) -> None:
        target = self.cfg["ampi_url"] + self.path[len("/ampi"):]
        headers = {k: v for k, v in self.headers.items() if k.lower() in ("authorization", "content-type")}
        data = self._body() if method != "GET" else None
        req = urllib.request.Request(target, data=data, headers=headers, method=method)
        try:
            # AMPI up to 0.15.3 answers a queued file only once its announcement is spoken, and all printers share
            # one voice: with a voice on another computer and several orders at once the last answer takes minutes
            with urllib.request.urlopen(req, timeout=AMPI_TIMEOUT) as resp:
                status, body, ctype = resp.status, resp.read(), resp.headers.get("Content-Type", "")
        except urllib.error.HTTPError as err:
            status, body, ctype = err.code, err.read(), err.headers.get("Content-Type", "")
        except (OSError, TimeoutError) as exc:   # an answer, never a dropped connection: the request may have worked
            log.warning("AMPI did not answer %s %s: %s", method, self.path.split("?", 1)[0], exc)
            return self._json(502, {"error": f"AMPI did not answer in time ({exc}); check its queue before you "
                                             "send the same request again"})
        self.send_response(status)
        self.send_header("Content-Type", ctype or "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    cfg = load_config()
    Handler.cfg = cfg
    server = ThreadingHTTPServer((cfg["bind_host"], int(cfg["bind_port"])), Handler)
    log.info("listening on %s:%s", cfg["bind_host"], cfg["bind_port"])
    server.serve_forever()


if __name__ == "__main__":
    main()
