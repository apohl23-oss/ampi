"""Bambu Lab printers with two cameras (the SwapTek H3C …): which cameras their LAN live view can show, and the
request that switches it, as Bambu Studio's camera button sends it (MachineObject::command_switch_camera).

The printer streams one camera at a time on rtsps://…:322/streaming/live/1; the switch changes which one. It reports
the choice in print.ipcam: support_liveview_cams (e.g. [4, 5]) and current_liveview (4 or 5). Bambu Studio shows its
button only when two or more cameras are listed and never opens another stream path, and neither does AMPI's live
view. The switch is no control of the printer: it changes no print, so it works with control switched off as well."""

from __future__ import annotations

import asyncio

from ..i18n import tr
from ..proc import no_window, reap
from .base import NotSupported, PrinterError

# Bambu Studio's LiveviewCameraType: 4 the main (live view) camera, 5 the bird's-eye camera
CAMERA_IDS = {4: "main", 5: "birdseye"}
VIEW_IDS = {name: ident for ident, name in CAMERA_IDS.items()}
PROBE_TIMEOUT_S = 10


def _number(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def views(store: dict) -> tuple[list[str], str]:
    """The cameras the printer can show in its live view, in the printer's order, and the one it shows ("" when it
    does not say). Fewer than two known cameras: ([], "") – there is nothing to switch."""
    ipcam = store.get("ipcam") if isinstance(store.get("ipcam"), dict) else {}
    listed = ipcam.get("support_liveview_cams")
    names = list(dict.fromkeys(CAMERA_IDS[n] for n in map(_number, listed if isinstance(listed, list) else [])
                               if n in CAMERA_IDS))
    if len(names) < 2:
        return [], ""
    shown = CAMERA_IDS.get(_number(ipcam.get("current_liveview")))
    return names, shown if shown in names else ""


def switch_request(available: list[str], view: str, sequence: str) -> dict:
    """The MQTT request that shows camera view (one of available) in the printer's live view."""
    if len(available) < 2:
        raise NotSupported(tr("This printer has only one camera."))
    if view not in available:
        raise PrinterError(tr("This printer has no such camera."))
    return {"camera": {"sequence_id": sequence, "command": "change_liveview_cam_idx", "camera_id": VIEW_IDS[view],
                       "peer_name": "studio", "version": 1}}


async def stream_delivers(ffmpeg: str, url: str, timeout: float = PROBE_TIMEOUT_S) -> bool:
    """Whether an RTSP address gives one JPEG image within timeout seconds. For the report of a printer with two
    cameras: if a second stream path delivers, AMPI could show both cameras at once. The address holds the access
    code: it is never logged or returned."""
    try:
        proc = await asyncio.create_subprocess_exec(
            ffmpeg, "-nostdin", "-loglevel", "error", "-rtsp_transport", "tcp", "-i", url,
            "-frames:v", "1", "-f", "image2", "-c:v", "mjpeg", "-",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, **no_window())
    except OSError:
        return False
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        return False
    finally:
        await reap(proc)
    return bool(out) and out.startswith(b"\xff\xd8")
