"""Smoke test of a real AMPI process: starts `ampi serve --demo` on a free port with a temporary data folder and
drives it over HTTP the way the web UI does – heat a printer, lock it, see heating refused and heaters off still
work, unlock it, then the emergency stop. Exits 0 when all of it holds, 1 otherwise. Used by CI on Linux and Windows.

    python contrib/smoke_demo.py
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

PRINTER = "demo-a1mini-2"          # the idle demo printer
START_TIMEOUT_S = 60


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Client:
    def __init__(self, base: str) -> None:
        self.base = base

    def call(self, method: str, path: str, body: dict | None = None) -> tuple[int, object]:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"} if data else {})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return resp.status, json.loads(resp.read() or b"null")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"null")

    def printer(self) -> dict:
        _status, states = self.call("GET", "/api/state")
        return next(s for s in states if s["id"] == PRINTER)

    def action(self, action: str, params: dict | None = None) -> tuple[int, object]:
        return self.call("POST", f"/api/printers/{PRINTER}/action", {"action": action, "params": params or {}})


def wait_ready(client: Client, proc: subprocess.Popen) -> None:
    deadline = time.monotonic() + START_TIMEOUT_S
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise SystemExit(f"AMPI exited early with code {proc.returncode}")
        try:
            status, states = client.call("GET", "/api/state")
            if status == 200 and any(s["id"] == PRINTER and s["online"] for s in states):
                return
        except (OSError, ValueError):
            pass                                     # not listening yet
        time.sleep(0.5)
    raise SystemExit(f"AMPI did not come up within {START_TIMEOUT_S} s")


def check(label: str, condition: bool, detail: object = "") -> None:
    print(f"{'ok  ' if condition else 'FAIL'} {label}" + (f": {detail}" if detail and not condition else ""))
    if not condition:
        raise AssertionError(label)


def scenario(client: Client) -> None:
    nozzle = next(h["id"] for h in client.printer()["heaters"] if h["kind"] == "nozzle")
    status, body = client.action("set_temperature", {"heater": nozzle, "target": 200})
    check("heating an unlocked printer", status == 200, body)

    status, body = client.call("POST", f"/api/printers/{PRINTER}/lock", {"locked": True, "reason": "smoke test"})
    check("locking it", status == 200 and body["locked"]["reason"] == "smoke test", body)
    check("the state shows the lock", (client.printer().get("locked") or {}).get("reason") == "smoke test")
    status, body = client.action("set_temperature", {"heater": nozzle, "target": 210})
    check("heating refused while locked", status == 400, body)
    status, body = client.action("home")
    check("homing refused while locked", status == 400, body)
    status, body = client.action("heaters_off")
    check("heaters off still works while locked", status == 200, body)
    status, body = client.call("POST", f"/api/printers/{PRINTER}/lock", {"locked": False})
    check("unlocking it", status == 200 and body["locked"] is None, body)
    status, body = client.action("set_temperature", {"heater": nozzle, "target": 200})
    check("heating works again", status == 200, body)

    status, body = client.call("POST", "/api/emergency-stop", {"hard": False})
    check("emergency stop answers for every printer", status == 200 and len(body["printers"]) >= 5, body)
    status, body = client.call("GET", "/api/state")
    check("AMPI still answers after the emergency stop", status == 200)


def main() -> int:
    port = free_port()
    data = tempfile.mkdtemp(prefix="ampi-smoke-")
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    proc = subprocess.Popen([sys.executable, "-m", "ampi", "serve", "--demo", "--port", str(port), "--data", data,
                             "--log-level", "WARNING"], env=env)
    client = Client(f"http://127.0.0.1:{port}")
    try:
        wait_ready(client, proc)
        scenario(client)
    except AssertionError:
        return 1
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
    print("smoke test passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
