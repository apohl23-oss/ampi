"""Anonymised printer reports for compatibility checks: ``ampi diagnose`` and Control → "Download report".

A report holds what a printer sends (Moonraker objects and status, or the Bambu MQTT report) with every address,
serial number, code, file name and user path removed, plus a summary of what AMPI makes of it. Reports sent in by
users become test fixtures (tests/fixtures/printers): the summary is replayed through the real mapping functions,
so a printer model that worked once keeps working.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import platform
import re
import ssl
import sys
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any, Callable

import aiohttp

from . import __version__
from .model import PrinterState
from .printers.base import NotSupported

FORMAT = 1
REPO_URL = "https://github.com/apohl23-oss/ampi"
REPORT_URL = f"{REPO_URL}/issues/new?template=printer-report.yml"

# Keys whose values are personal or identify a device or account
SECRET_KEYS = re.compile(
    r"(^|_)(sn|serial|serial_number|ip|ipv4|ipv6|mask|gateway|mac|ssid|bssid|hostname|host|url|uri|token|"
    r"access_code|password|passwd|secret|key|api_key|user|user_id|uid|uuid|tag_uid|tray_uuid|card_uid|chip_id|"
    r"dev_id|device_id|unique_id|addr|check_code|register_code|location|"
    r"task_id|subtask_id|project_id|profile_id|design_id|model_id|job_id|cloud|account|email)$", re.IGNORECASE)
FILE_KEYS = re.compile(r"(^|_)(file|filename|file_name|file_path|path|gcode_file|subtask_name|task_name|"
                       r"object_name)$",
                       re.IGNORECASE)
DROP_KEYS = {"net", "network", "global", "exclude_object", "upgrade_state", "ipcam", "wifi_signal"}   # nothing AMPI needs, much to leak
PRIVATE_IP = re.compile(r"(?<![\d.])(?:192\.168|10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])|100\.(?:6[4-9]|[7-9]\d|1[01]\d|"
                        r"12[0-7]))\.\d{1,3}\.\d{1,3}(?![\d.])")
MAC = re.compile(r"\b(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}\b", re.IGNORECASE)
HOME = re.compile(r"(/home/|/Users/|\\Users\\)[^/\\\s\"']+")
REDACTED = "<redacted>"
CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


# --- Anonymising ------------------------------------------------------
def _placeholder_file(value: str) -> str:
    suffix = Path(value).suffix if value else ""
    return f"print-job{suffix}" if value else value


def _clean_text(text: str, secrets: list[str]) -> str:
    for secret in secrets:
        if secret and secret in text:
            text = text.replace(secret, REDACTED)
    text = PRIVATE_IP.sub("<ip>", text)
    text = MAC.sub("<mac>", text)
    return HOME.sub(lambda m: m.group(1) + "user", text)


def sanitize(data: Any, secrets: list[str] | None = None, key: str = "") -> Any:
    """Copy of data without personal values. secrets: exact strings to remove as well (host, serial, code …)."""
    secrets = sorted({s for s in (secrets or []) if isinstance(s, str) and len(s) >= 4}, key=len, reverse=True)
    return _sanitize(data, secrets, key)


def _sanitize(data: Any, secrets: list[str], key: str) -> Any:
    if isinstance(data, dict):
        return {k: _sanitize(v, secrets, k) for k, v in data.items() if k not in DROP_KEYS}
    if isinstance(data, list):
        return [_sanitize(v, secrets, key) for v in data]
    name = CAMEL.sub("_", key)          # FlashForge: ipAddr → ip_addr, printFileName → print_file_name
    if name and SECRET_KEYS.search(name) and data not in (None, "", 0, False):
        return REDACTED
    if isinstance(data, str):
        if name and FILE_KEYS.search(name):
            return _placeholder_file(data)
        return _clean_text(data, secrets)
    return data


def secrets_of(cfg: dict) -> list[str]:
    """Values of a printer configuration that must not appear in a report."""
    values = [cfg.get(k) for k in ("host", "serial", "access_code", "api_key", "password", "camera_url",
                                   "camera_user", "camera_password")]
    camera = cfg.get("camera_url") or ""
    if "://" in camera:
        values.append(camera.split("://", 1)[1].split("/", 1)[0])
    return [str(v) for v in values if v]


# --- Summary: what AMPI makes of the data -------------------------------
def summarize(state: PrinterState) -> dict:
    """Language-independent summary used as the expected result in fixtures."""
    active = next((h.id for h in state.heaters if state.active_tool and h.label == state.active_tool), "")
    return {
        "status": state.status,
        "model": state.model,
        "heaters": [[h.id, h.kind, h.settable] for h in state.heaters],
        "sensors": [h.id for h in state.sensors],
        "mcus": [m.get("id", "") for m in state.mcus],
        "fans": [[f.id, f.settable] for f in state.fans],
        "filaments": [[f.slot, f.material, f.color] for f in state.filaments],
        "active_head": active,
        "alerts": sorted(a.key for a in state.alerts),
        "detection_flags": len(state.detection),
        "motion": state.motion,
        "position": state.position is not None,
        "speed_level": state.speed_level,
        "light": state.light,
    }


def replay(report: dict) -> PrinterState:
    """Feeds a report through the mapping functions AMPI uses at runtime."""
    from .printers.bambu import map_report
    from .printers.flashforge import map_detail
    from .printers.moonraker import build_state, fan_binding
    from .printers.reprap import map_model

    state = PrinterState(id="report", name=report.get("printer", "Printer"), kind=report["kind"])
    if report["kind"] == "moonraker":
        printer_sec = (report.get("settings") or {}).get("printer")
        build_state(state, report["status"], binding=fan_binding(report.get("settings") or {}),
                    kinematics=printer_sec.get("kinematics") if isinstance(printer_sec, dict) else None)
        state.model = report.get("model", "")
    elif report["kind"] == "bambu":
        store = report["report"]
        if isinstance(report.get("camera"), dict):          # the report keeps the camera block apart (CAMERA_KEYS)
            store = {**store, "ipcam": report["camera"]}
        map_report(state, store, report.get("model") or "p1")
    elif report["kind"] == "flashforge":
        map_detail(state, report["detail"], report.get("model") or "creator5")
    elif report["kind"] == "reprap":
        map_model(state, report["object_model"])
    else:
        raise ValueError(f"unknown report kind: {report['kind']}")
    return state


def finish(report: dict, secrets: list[str]) -> dict:
    report = sanitize(report, secrets)
    report["expected"] = summarize(replay(report))
    return report


def _header(kind: str, model: str, name: str) -> dict:
    # created: the date (read by older tools); created_at: local time to the second with its offset, for the file name
    now = dt.datetime.now().astimezone().replace(microsecond=0)
    return {"ampi_diagnose": FORMAT, "ampi_version": __version__, "created": now.date().isoformat(),
            "created_at": now.isoformat(), "kind": kind, "model": model, "printer": name}


# --- Moonraker --------------------------------------------------------
SETTINGS = ("printer", "stepper_x", "stepper_y", "stepper_z", "heater_bed")
SETTING_KEYS = ("kinematics", "max_velocity", "max_accel", "position_min", "position_max", "position_endstop",
                "nozzle_diameter", "min_extrude_temp", "max_extrude_only_distance", "max_temp", "min_temp",
                "fan")             # an extruder's part fan (Snapmaker U1), see moonraker.fan_binding


async def capture_moonraker(cfg: dict) -> dict:
    from .printers.moonraker import detect_model

    host, port = cfg["host"], int(cfg.get("port") or 80)
    base = f"http://{host}" if port == 80 else f"http://{host}:{port}"
    headers = {"X-Api-Key": cfg["api_key"]} if cfg.get("api_key") else {}
    timeout = aiohttp.ClientTimeout(total=30)
    async with aiohttp.ClientSession(timeout=timeout, headers={"User-Agent": f"AMPI/{__version__}", **headers}) as s:
        async def get(path: str) -> dict:
            async with s.get(base + path) as resp:
                resp.raise_for_status()
                return (await resp.json(content_type=None)).get("result") or {}

        server = await get("/server/info")
        info = await get("/printer/info")
        objects = (await get("/printer/objects/list"))["objects"]
        wanted = [o for o in objects if not o.startswith("gcode_macro ") and o not in ("configfile",)]
        async with s.post(base + "/printer/objects/query", json={"objects": {o: None for o in wanted}}) as resp:
            resp.raise_for_status()
            status = ((await resp.json(content_type=None)).get("result") or {}).get("status") or {}
        settings = ((await get("/printer/objects/query?configfile=settings")).get("status") or {}) \
            .get("configfile", {}).get("settings", {})
        try:
            cams = (await get("/server/webcams/list")).get("webcams") or []
        except aiohttp.ClientError:
            cams = []
    machine = {name: kept for name, sec in settings.items() if name in SETTINGS or name.startswith("extruder")
               if (kept := {k: v for k, v in sec.items() if k in SETTING_KEYS})}
    report = _header("moonraker", detect_model(objects, cfg.get("model", "")), cfg.get("name", "Klipper printer"))
    report.update({
        "software": {"klipper": info.get("software_version"), "moonraker": server.get("moonraker_version"),
                     "api": server.get("api_version_string")},
        "objects": sorted(o for o in objects if not o.startswith("gcode_macro ")),
        "macros": len([o for o in objects if o.startswith("gcode_macro ")]),
        "status": status,
        "settings": machine,
        "webcams": [{"name": c.get("name"), "service": c.get("service")} for c in cams],
    })
    return finish(report, secrets_of(cfg))


# --- Bambu Lab --------------------------------------------------------
# The camera settings of a Bambu printer's "ipcam" block that say nothing about the network; rtsp_url holds the
# printer's address, so only whether LAN liveview is on is kept of it. support_liveview_cams and current_liveview:
# a printer with two cameras (bambu_liveview).
CAMERA_KEYS = ("ipcam_dev", "ipcam_record", "timelapse", "resolution", "tutk_server", "mode_bits",
               "support_liveview_cams", "current_liveview")


def bambu_camera(store: dict) -> dict:
    from .printers.bambu import liveview

    ipcam = store.get("ipcam") if isinstance(store.get("ipcam"), dict) else {}
    camera = {k: ipcam[k] for k in CAMERA_KEYS if k in ipcam}
    if "rtsp_url" in ipcam:
        camera["liveview"] = liveview(store)
    return camera


def report_from_bambu(cfg: dict, store: dict, versions: dict | None = None) -> dict:
    report = _header("bambu", (cfg.get("model") or "p1").lower(), cfg.get("name", "Bambu Lab printer"))
    report.update({"software": {"modules": versions or {}}, "control": bool(cfg.get("control")),
                   "camera": bambu_camera(store), "report": store})
    return finish(report, secrets_of(cfg))


async def capture_bambu(cfg: dict, wait: float = 20.0) -> dict:
    """Connects once over LAN MQTT, asks for a full report and the firmware versions, then disconnects."""
    import paho.mqtt.client as mqtt

    from .printers.bambu import merge_report

    loop = asyncio.get_running_loop()
    store: dict = {}
    versions: dict = {}
    done = asyncio.Event()
    topic = f"device/{cfg['serial']}"

    def on_connect(client, userdata, flags, reason_code, properties=None):
        client.subscribe(f"{topic}/report")
        client.publish(f"{topic}/request", json.dumps({"pushing": {"sequence_id": "1", "command": "pushall",
                                                                   "version": 1, "push_target": 1}}))
        client.publish(f"{topic}/request", json.dumps({"info": {"sequence_id": "2", "command": "get_version"}}))

    def on_message(client, userdata, msg):
        try:
            payload = json.loads(msg.payload.decode("utf-8", "replace"))
        except ValueError:
            return
        merge_report(store, payload)
        for module in (payload.get("info") or {}).get("module") or []:
            if isinstance(module, dict) and module.get("name"):
                versions[str(module["name"])] = module.get("sw_ver")
        if "gcode_state" in store and versions:
            loop.call_soon_threadsafe(done.set)

    client = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
                         client_id=f"ampi-diag-{uuid.uuid4().hex[:8]}", protocol=mqtt.MQTTv311)
    client.username_pw_set("bblp", cfg["access_code"])
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE        # printers use a self-signed certificate
    client.tls_set_context(ctx)
    client.on_connect, client.on_message = on_connect, on_message
    client.connect_async(cfg["host"], 8883, keepalive=30)
    client.loop_start()
    try:
        await asyncio.wait_for(done.wait(), timeout=wait)
    except asyncio.TimeoutError:
        if not store:
            raise RuntimeError("No data from the printer – check address, serial number and access code.") from None
    finally:
        client.disconnect()
        client.loop_stop()
    return report_from_bambu(cfg, store, versions)


# --- FlashForge -------------------------------------------------------
def report_from_flashforge(cfg: dict, detail: dict, files: int | None = None, files_error: str = "") -> dict:
    """files: how many files /gcodeList names (the Creator 5 lists only its most recently used ones, 10 seen);
    files_error: why the list could not be read. Reports downloaded from the page before 0.4.0 did not ask for the
    list at all, so their "files": null says nothing about the printer."""
    from .printers.flashforge import model_from_pid

    model = model_from_pid(detail.get("pid")) or (cfg.get("model") or "creator5").lower()
    report = _header("flashforge", model, cfg.get("name", "FlashForge printer"))
    report.update({"software": {"firmware": detail.get("firmwareVersion")}, "files": files, "detail": detail})
    if files is None and files_error:
        report["files_error"] = files_error
    # The machine name is set by the owner and may contain a personal name
    own_name = str(detail.get("name") or "")
    secrets = secrets_of(cfg) + ([own_name] if own_name and own_name != detail.get("model") else [])
    return finish(report, secrets)


async def capture_flashforge(cfg: dict) -> dict:
    """Reads /detail and the number of files once over the LAN API (read-only)."""
    from .printers.flashforge import FlashForgePrinter

    printer = FlashForgePrinter(cfg, lambda _state: None)
    try:
        detail = (await printer.call("/detail")).get("detail") or {}
        files, files_error = await flashforge_files(printer)
    finally:
        await printer.close()
    return report_from_flashforge(cfg, detail, files, files_error)


async def flashforge_files(printer) -> tuple[int | None, str]:
    """How many files /gcodeList names, or why it could not be read: the reason tells whether a firmware changed
    the call."""
    try:
        return len((await printer.call("/gcodeList")).get("gcodeList") or []), ""
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"[:300]


# --- RepRapFirmware ---------------------------------------------------
def report_from_reprap(cfg: dict, object_model: dict, mode: str = "") -> dict:
    from .printers.reprap import KEYS

    data = {key: object_model[key] for key in KEYS if key in object_model}
    data["job"] = {k: v for k, v in (data.get("job") or {}).items() if k not in ("build", "layers")}  # object names
    board = ((data.get("boards") or [{}])[0]) or {}
    report = _header("reprap", "", cfg.get("name", "RepRapFirmware printer"))
    report.update({"software": {"firmware": board.get("firmwareName"), "version": board.get("firmwareVersion"),
                                "board": board.get("shortName") or board.get("name"), "mode": mode},
                   "object_model": data})
    return finish(report, secrets_of(cfg))


async def capture_reprap(cfg: dict) -> dict:
    """Logs in like Duet Web Control and reads the object model once (read-only)."""
    from .printers.reprap import RepRapPrinter

    printer = RepRapPrinter(cfg, lambda _state: None)
    try:
        await printer.connect()
        await printer.load()
    finally:
        await printer.close()
    return report_from_reprap(cfg, printer.object_model, printer.mode)


# --- Entry points -----------------------------------------------------
def runtime(driver=None) -> dict:
    """Where AMPI runs and what it makes of the camera: a missing ffmpeg or a switched-off liveview explains a
    camera image that never comes. Nothing here names the user or the network."""
    from .printers.bambu import find_ffmpeg

    info = {"system": platform.system().lower(), "installer": bool(getattr(sys, "frozen", False)),
            "container": Path("/.dockerenv").exists(), "ffmpeg": find_ffmpeg() is not None}
    if driver is not None:
        info["camera"] = {"shown": bool(driver.state.camera), "note": bool(driver.state.camera_note),
                          **driver.camera_info()}
    return info


async def report_for(cfg: dict, driver=None) -> dict:
    """Report for one configured printer; uses the running driver's data where that avoids a second connection.
    With an unavailable driver (its building block switched off, missing or unusable) the printer is never
    contacted: the report is refused with the driver's reason."""
    if driver is not None and getattr(driver, "kind", "") == "unavailable":
        raise NotSupported(driver.reason)
    report = await _report_for(cfg, driver)
    info = runtime(driver)
    second = getattr(driver, "second_stream", None)
    if second is not None and "camera" in info:
        # Two cameras: whether the printer streams the second one on its own path – then both could show at once
        delivered = await second()
        if delivered is not None:
            info["camera"]["second_stream"] = delivered
    extra = sanitize({"runtime": info}, secrets_of(cfg))
    expected = report.pop("expected", None)
    report.update(extra)
    if expected is not None:
        report["expected"] = expected               # the summary stays last, as in the fixtures
    return report


async def _report_for(cfg: dict, driver=None) -> dict:
    kind = cfg.get("type", "moonraker")
    if kind == "moonraker":
        return await capture_moonraker(cfg)
    if kind == "bambu":
        if driver is not None and getattr(driver, "_store", None):
            return report_from_bambu(cfg, json.loads(json.dumps(driver._store)), getattr(driver, "versions", {}))
        return await capture_bambu(cfg)
    if kind == "reprap":
        if driver is not None and getattr(driver, "object_model", None):
            return report_from_reprap(cfg, json.loads(json.dumps(driver.object_model)), driver.mode)
        return await capture_reprap(cfg)
    if kind == "flashforge":
        if driver is not None and getattr(driver, "_detail", None):
            # The running driver's status, plus the file list over its connection (the driver does not keep it)
            files, files_error = await flashforge_files(driver)
            return report_from_flashforge(cfg, json.loads(json.dumps(driver._detail)), files, files_error)
        return await capture_flashforge(cfg)
    if kind == "demo" and driver is not None:
        raw_kind, raw = driver.raw
        report = _header(raw_kind, driver.model, cfg.get("name", "Demo"))
        report["status" if raw_kind == "moonraker" else "report"] = raw
        report["demo"] = True
        return finish(report, [])
    raise ValueError(f"Reports are not available for printers of type {kind!r}.")


def file_name(report: dict, taken: Callable[[str], bool] | None = None) -> str:
    """ampi-report-<kind>-<model>-<date>_<HH-MM-SS>.json (a report without created_at: the date only); with taken,
    -2, -3 … is added until the name is free, so two printers of one model never overwrite each other."""
    slug = re.sub(r"[^a-z0-9]+", "-", f"{report['kind']}-{report.get('model') or 'printer'}".lower()).strip("-")
    stamp = str(report["created"])
    clock = re.match(r"\d{4}-\d{2}-\d{2}T(\d{2}):(\d{2}):(\d{2})", str(report.get("created_at") or ""))
    if clock:
        stamp += "_" + "-".join(clock.groups())
    base = name = f"ampi-report-{slug}-{stamp}"
    counter = 1
    while taken is not None and taken(f"{name}.json"):
        counter += 1
        name = f"{base}-{counter}"
    return f"{name}.json"


_ISSUED: deque[str] = deque(maxlen=64)       # names handed to downloads lately (two clicks in one second)


def download_name(report: dict) -> str:
    """The file name of a downloaded report: unique among the recent downloads of this AMPI."""
    name = file_name(report, _ISSUED.__contains__)
    _ISSUED.append(name)
    return name


def dumps(report: dict) -> str:
    return json.dumps(report, ensure_ascii=False, indent=1, sort_keys=False) + "\n"


async def run_cli(configs: list[dict], out: Path) -> list[tuple[str, str]]:
    """Writes one report per printer. Returns (printer name, file or error) pairs."""
    out.mkdir(parents=True, exist_ok=True)
    results = []
    for cfg in configs:
        started = time.monotonic()
        try:
            report = await report_for(cfg)
            path = out / file_name(report, lambda name: (out / name).exists())
            path.write_text(dumps(report), encoding="utf-8")
            results.append((cfg.get("name", "?"), f"{path} ({time.monotonic() - started:.1f} s)"))
        except Exception as exc:  # report every printer, even if one fails
            results.append((cfg.get("name", "?"), f"failed: {exc}"))
    return results


def replay_file(path: Path, update: bool = False) -> tuple[dict, dict]:
    """Expected and current summary of a report file; with update, the file's expectation is rewritten."""
    report = json.loads(path.read_text(encoding="utf-8"))
    current = summarize(replay(report))
    expected = report.get("expected") or {}
    if update:
        report["expected"] = current
        path.write_text(dumps(report), encoding="utf-8")
    return expected, current
