"""Printer control routes.

Actions, the emergency stop, job reports, sending a file, the plate, the lock and the preheat plan.
"""

from __future__ import annotations

import json

from aiohttp import web

from ..i18n import tr
from ..preheat import make_plan, preheat_unavailable
from .keys import ACTIONS, HUB


async def printer_action(request: web.Request) -> web.Response:
    hub = request.app[HUB]
    data = await request.json()
    action = data.get("action")
    if action not in ACTIONS:
        raise ValueError(tr("Unknown action: {action}", action=action))
    accept = data.get("accept_thermal_risk", False)
    if not isinstance(accept, bool):
        raise ValueError(tr("accept_thermal_risk must be true or false."))
    result = await hub.perform(request.match_info["pid"], action, data.get("params") or {}, source="user",
                               accept_thermal_risk=accept)
    return web.json_response({"ok": True, "message": result})


async def printer_lock(request: web.Request) -> web.Response:
    """Locks or unlocks a printer: {"locked": true, "reason": "…"} or {"locked": false}. Locked, AMPI does not heat,
    move or start it (policy.py); pause, cancel, heaters off and the emergency stop keep working."""
    data = await request.json()
    if not isinstance(data, dict) or not isinstance(data.get("locked"), bool):
        raise ValueError(tr("Send “locked”: true to lock the printer or false to unlock it."))
    lock = await request.app[HUB].set_lock(request.match_info["pid"], data["locked"], str(data.get("reason") or ""))
    return web.json_response({"ok": True, "locked": lock})


async def job_report(request: web.Request) -> web.Response:
    """The AI watcher's report on a finished print."""
    report = request.app[HUB].db.job_report(request.match_info["uid"])
    if report is None:
        return web.json_response({"error": tr("There is no report on this print.")}, status=404)
    return web.json_response(report)


async def emergency_stop(request: web.Request) -> web.Response:
    """The emergency stop button: every printer at once (a monitoring token is refused like any POST)."""
    data = await request.json() if request.can_read_body else {}
    return web.json_response(await request.app[HUB].emergency_stop(hard=bool((data or {}).get("hard"))))


async def preheat_plan(request: web.Request) -> web.Response:
    """What a preheat with these settings would do, without heating: for the button's preview.

    A printer that is not idle is the normal case when the control tab opens, so it answers
    200 with available=False and the reason instead of an error (the automated idle rule lives
    in preheat_unavailable(), shared with make_plan()). Real errors (unknown printer, bad
    material) still raise and become 4xx via the error middleware.
    """
    hub = request.app[HUB]
    state = hub.driver(request.match_info["pid"]).state
    if reason := preheat_unavailable(state):
        return web.json_response({"available": False, "reason": reason})
    plan = make_plan(state, hub.materials, await request.json())
    return web.json_response({"available": True, "description": plan.description, "material": plan.material,
                              "profile": plan.profile["name"], "soak_min": round(plan.soak_s / 60),
                              "soak_available_min": plan.soak_available_min})


async def printer_send(request: web.Request) -> web.Response:
    """Sends a file to the printer: the raw file in the body; name, start, leveling (on unless "0"), flow_cali (off
    unless "1"), force and the filament → slot mapping ({"0": 3, …} as JSON) as query parameters. Checked by the hub
    like every print start."""
    data = await request.read()
    query = request.query
    try:
        mapping = json.loads(query.get("mapping") or "{}")
    except ValueError:
        mapping = None
    if not isinstance(mapping, dict):
        raise ValueError(tr("The head assignment could not be read."))
    message = await request.app[HUB].send_file(
        request.match_info["pid"], query.get("name", ""), data, start=query.get("start", "1") == "1",
        mapping=mapping, leveling=query.get("leveling", "1") != "0", force=query.get("force") == "1",
        flow_cali=query.get("flow_cali") == "1")
    return web.json_response({"message": message})


async def plate_clear(request: web.Request) -> web.Response:
    message = await request.app[HUB].confirm_plate_clear(request.match_info["pid"])
    return web.json_response({"ok": True, "message": message})


def add_control_routes(app: web.Application) -> None:
    r = app.router
    r.add_post("/api/printers/{pid}/action", printer_action)
    r.add_post("/api/emergency-stop", emergency_stop)


def add_job_routes(app: web.Application) -> None:
    r = app.router
    r.add_get("/api/jobs/{uid}/report", job_report)
    r.add_post("/api/printers/{pid}/send", printer_send)


def add_plate_routes(app: web.Application) -> None:
    r = app.router
    r.add_post("/api/printers/{pid}/plate-clear", plate_clear)
    r.add_post("/api/printers/{pid}/lock", printer_lock)


def add_preheat_routes(app: web.Application) -> None:
    r = app.router
    r.add_post("/api/printers/{pid}/preheat-plan", preheat_plan)
