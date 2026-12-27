"""MCP server (Model Context Protocol) at /mcp, Streamable HTTP with plain JSON answers.

AI clients such as Claude Code or Claude Desktop can read the printers and propose actions. Proposed actions wait in
AMPI like the assistant's: a person confirms each one with its button there, within 90 seconds; the G-code check
before every print start applies as well. A monitoring token can only use the read tools.

Speaks the protocol versions with an initialize handshake (2025-03-26 to 2025-11-25). Clients of a newer, handshake-
free version get the error the specification defines for unsupported versions, with the list of supported ones.
"""

from __future__ import annotations

import base64
import json
import logging
from typing import TYPE_CHECKING

from . import __version__
from .assistant import _SLOTS, print_objects, queue_entries, skip_params, spool_list, summarize_state
from .gcode_check import cost_for_ai
from .i18n import tr

if TYPE_CHECKING:
    from .hub import Hub

log = logging.getLogger(__name__)

SUPPORTED = ("2025-11-25", "2025-06-18", "2025-03-26")
VERSION_KEY = "io.modelcontextprotocol/protocolVersion"
INSTRUCTIONS = ("AMPI monitors and controls 3D printers. Use the read tools freely. Control tools only propose an "
                "action: a person has to confirm it in AMPI within 90 seconds, so tell the user to do that.")

_PRINTER = {"printer": {"type": "string", "description": "Printer name or id; may be omitted if there is only one"}}
_FILE = {"file": {"type": "string", "description": "File name exactly as returned by list_files"}}


def _tool(name: str, title: str, description: str, props: dict, required: list[str], read_only: bool) -> dict:
    schema = {"type": "object", "properties": props, "additionalProperties": False}
    if required:
        schema["required"] = required
    return {"name": name, "title": title, "description": description, "inputSchema": schema,
            "annotations": {"readOnlyHint": read_only, "destructiveHint": False, "openWorldHint": False}}


TOOLS = [
    _tool("list_printers", "List printers", "All printers with status, progress and time left.", {}, [], True),
    _tool("get_printer_status", "Printer status", "Detailed status: temperatures, fans, filament, job, alerts, "
          "maintenance.", _PRINTER, [], True),
    _tool("list_files", "List print files", "Print files stored on the printer, newest first.", _PRINTER, [], True),
    _tool("check_file", "Check a print file", "Runs AMPI's G-code check on a file on the printer: printer "
          "profile, build volume, temperatures, material, flow; with what printing it costs.", {**_PRINTER, **_FILE},
          ["file"], True),
    _tool("get_camera_image", "Camera image", "The current camera image of the printer.", _PRINTER, [], True),
    _tool("get_events", "Recent events", "The newest events: print starts and ends, alerts, executed actions.",
          {"limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20}}, [], True),
    _tool("pause_print", "Pause print", "Proposes to pause the print. Needs confirmation in AMPI.", _PRINTER, [],
          False),
    _tool("resume_print", "Resume print", "Proposes to resume the print. Needs confirmation in AMPI.", _PRINTER, [],
          False),
    _tool("cancel_print", "Cancel print", "Proposes to cancel the print. Needs confirmation in AMPI.", _PRINTER, [],
          False),
    _tool("heaters_off", "Heaters off", "Proposes to switch all heaters off. Needs confirmation in AMPI.", _PRINTER,
          [], False),
    _tool("set_temperature", "Set temperature", "Proposes a target temperature for a heater (0 = off). Needs "
          "confirmation in AMPI.", {**_PRINTER, "heater": {"type": "string", "description": "Heater name or id, "
                                                            "as in get_printer_status"},
                                    "target": {"type": "number", "minimum": 0, "maximum": 350}},
          ["heater", "target"], False),
    _tool("preheat", "Preheat", "Proposes to preheat print head and bed for a filament with the user's material "
          "profiles in AMPI (with a heat soak for materials such as ABS). Without a material, the loaded filament is "
          "used. Needs confirmation in AMPI.",
          {**_PRINTER, "material": {"type": "string", "description": "e.g. PLA, PETG, ABS; empty = loaded filament"},
           "head": {"type": "string", "description": "Print head name or id; empty = the active head"},
           "soak": {"type": "boolean", "description": "Use the profile's heat soak (default true)"}}, [], False),
    _tool("start_print", "Start print", "Proposes to print a file stored on the printer. Needs confirmation in "
          "AMPI; the G-code check runs before the start. On printers that print each filament from a chosen head or "
          "slot (Snapmaker U1 heads, Bambu AMS trays) AMPI proposes them and names them in the confirmation; slots "
          "chooses them for the filaments it names.", {**_PRINTER, **_FILE, "slots": _SLOTS}, ["file"], False),
    _tool("list_print_objects", "List print objects", "The labelled objects of the running print with their status "
          "(active, printing now, skipped), and whether this printer can skip objects.", _PRINTER, [], True),
    _tool("skip_print_objects", "Skip print objects", "Proposes to leave objects of the running print out for the "
          "rest of it, e.g. one that came loose; the others go on printing. Cannot be undone. Needs confirmation in "
          "AMPI.", {**_PRINTER, "objects": {"type": "array", "items": {"type": "string"}, "minItems": 1,
                                             "description": "Names or ids as returned by list_print_objects"}},
          ["objects"], False),
    _tool("list_queue", "Print queue", "The open entries of the print queue (file, copies, how many are printed, "
          "status, reference) and whether each printer's build plate is confirmed clear. Without a printer, all "
          "printers.", {"printer": {"type": "string", "description": "Printer name or id; empty = all printers"}},
          [], True),
    _tool("queue_file", "Queue a print file", "Proposes to add a file stored on the printer to its print queue, to "
          "print it several times in a row. Checked now; every copy starts only after somebody confirms the build "
          "plate clear in AMPI (if it is confirmed already, the first copy starts at once). Needs confirmation in "
          "AMPI.", {**_PRINTER, **_FILE,
                    "copies": {"type": "integer", "minimum": 1, "maximum": 999, "default": 1},
                    "reference": {"type": "string", "maxLength": 100,
                                  "description": "Optional note such as an order number"}},
          ["file"], False),
    _tool("confirm_plate_clear", "Build plate clear", "Proposes to confirm that the build plate is clear, so the "
          "next copy in the printer's queue starts. Only when the user says they have cleared it. Needs "
          "confirmation in AMPI.", _PRINTER, [], False),
    _tool("list_spools", "List spools", "The spools of the user's filament library (not archived): number, name, "
          "material, colour, what is left and the printer slot it is in. Use the number with set_slot.",
          {"query": {"type": "string", "description": "Optional words to look for in name, vendor, material or "
                                                      "colour"}}, [], True),
    _tool("set_slot", "Set slot filament", "Proposes to enter the filament of a printer slot, as the device view does: "
          "material and colour of a Bambu AMS tray, a FlashForge head, a Happy Hare gate or an AFC lane. With spool, a "
          "spool of the filament library goes into the slot: AMPI takes its material and colour (material and color "
          "then override them) and assigns the spool there, so prints are charged to it; on printers that cannot "
          "store a slot's filament (such as the Snapmaker U1) only the library assignment is made. Writing to the "
          "printer only while it is idle. Needs confirmation in AMPI.",
          {**_PRINTER, "slot": {"type": "string", "description": "Slot exactly as named under filament in the printer "
                                                                 "state"},
           "material": {"type": "string", "description": "e.g. PLA, PETG; optional with spool"},
           "color": {"type": "string", "description": "#RRGGBB or a colour name; optional with spool"},
           "spool": {"type": "integer", "minimum": 1, "description": "Spool number from list_spools"}},
          ["slot"], False),
    _tool("set_light", "Switch light", "Proposes to switch the printer's light (chamber or work light) on or off. "
          "Needs confirmation in AMPI.", {**_PRINTER, "on": {"type": "boolean", "description": "true = on, false = "
                                                                                                "off"}},
          ["on"], False),
    _tool("home_printer", "Home axes", "Proposes to home all axes of the printer (it moves to its home position). "
          "Only while it is idle. Needs confirmation in AMPI.", _PRINTER, [], False),
]
CONTROL = {"pause_print": "pause", "resume_print": "resume", "cancel_print": "cancel", "heaters_off": "heaters_off",
           "set_temperature": "set_temperature", "start_print": "start_print", "preheat": "preheat",
           "skip_print_objects": "skip_objects", "queue_file": "queue_file", "confirm_plate_clear": "plate_clear",
           "set_slot": "set_slot", "set_light": "set_light", "home_printer": "home"}


def _result(mid, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _error(mid, code: int, message: str, data=None) -> dict:
    error = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": mid, "error": error}


def _text(data, is_error: bool = False) -> dict:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
    result = {"content": [{"type": "text", "text": text}], "isError": is_error}
    if isinstance(data, dict) and not is_error:
        result["structuredContent"] = data
    return result


def allowed(tool: dict, level: str) -> bool:
    """Whether an access level may use a tool: full access everything, any other level (a monitoring token, or none)
    only the read tools."""
    return level == "full" or bool(tool["annotations"].get("readOnlyHint"))


async def handle(hub: "Hub", message, level: str, header_version: str = "") -> tuple[int, dict | None]:
    """One JSON-RPC message; returns the HTTP status and the answer (None = 202 without body)."""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return 400, _error(None, -32600, "Invalid Request")
    if "method" not in message:                      # a response or error sent by the client
        return 202, None
    method, mid = message["method"], message.get("id")
    meta = ((message.get("params") or {}).get("_meta") or {}) if isinstance(message.get("params"), dict) else {}
    requested = meta.get(VERSION_KEY) or (header_version if method != "initialize" else "")
    if requested and requested not in SUPPORTED:
        return 400, _error(mid, -32022, "Unsupported protocol version",
                           {"supported": list(SUPPORTED), "requested": requested})
    if "id" not in message:                          # notifications (initialized, cancelled …)
        return 202, None
    if not isinstance(mid, (str, int)) or isinstance(mid, bool):     # MCP: a string or integer, never null
        return 400, _error(None, -32600, "Invalid Request")
    params = message.get("params")
    if params is not None and not isinstance(params, dict):
        return 200, _error(mid, -32602, "Invalid params")
    params = params or {}
    if method == "initialize":
        version = params.get("protocolVersion")
        return 200, _result(mid, {
            "protocolVersion": version if version in SUPPORTED else SUPPORTED[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "ampi", "title": "AMPI", "version": __version__},
            "instructions": INSTRUCTIONS})
    if method == "ping":
        return 200, _result(mid, {})
    if method == "tools/list":                       # a monitoring token only sees what it may use
        return 200, _result(mid, {"tools": [t for t in TOOLS if allowed(t, level)]})
    if method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        tool = next((t for t in TOOLS if t["name"] == name), None) if isinstance(name, str) else None
        if tool is None:
            return 200, _error(mid, -32602, f"Unknown tool: {name}")
        if not allowed(tool, level):                 # checked here and again before a control action (call_tool)
            return 200, _result(mid, _text(tr("This access token only allows monitoring."), is_error=True))
        try:
            return 200, _result(mid, await call_tool(hub, name, args if isinstance(args, dict) else {}, level))
        except Exception as exc:                     # tool errors go to the model, not to the transport
            return 200, _result(mid, _text(str(exc) or type(exc).__name__, is_error=True))
    return 200, _error(mid, -32601, "Method not found")


async def call_tool(hub: "Hub", name: str, args: dict, level: str) -> dict:
    if name == "list_printers":
        return _text({"printers": [{"id": s.id, "name": s.name, "kind": s.kind, "status": s.status,
                                    "progress_percent": round(s.progress * 100) if s.progress is not None else None,
                                    "remaining_min": round(s.remaining_s / 60) if s.remaining_s else None}
                                   for s in hub.states.values()]})
    if name == "get_events":
        limit = max(1, min(100, int(args.get("limit") or 20)))
        return _text({"events": [{k: e.get(k) for k in ("ts", "printer_name", "kind", "severity", "text")}
                                 for e in list(hub.events)[-limit:]]})
    if name == "list_queue" and not str(args.get("printer") or "").strip():
        return _text(queue_entries(hub))
    if name == "list_spools":                        # the library needs no printer
        return _text(spool_list(hub, str(args.get("query") or "")))
    state = hub.assistant._resolve(args.get("printer"))
    if name == "list_queue":
        return _text(queue_entries(hub, state))
    if name == "get_printer_status":
        return _text(summarize_state(state, hub.maintenance.status(state.id)))
    if name == "list_print_objects":
        return _text({"printer": state.name, "file": state.filename, **print_objects(state)})
    if name == "list_files":
        files = await hub.list_files(state.id)
        return _text({"files": [f["name"] for f in files[:100]]})
    if name == "check_file":
        report = await hub.analyze_printer_file(state.id, str(args.get("file") or ""))
        return _text({"verdict": report["verdict"],
                      "findings": [{"level": f["level"], "text": f["text"]} for f in report["findings"]],
                      "cost": cost_for_ai(hub.with_cost(report).get("cost"))})
    if name == "get_camera_image":
        driver = hub.driver(state.id)
        shot = await driver.snapshot() if state.camera else None
        if not shot or not shot[0]:
            return _text(tr("{name}: no camera image.", name=state.name), is_error=True)
        return {"content": [{"type": "image", "data": base64.b64encode(shot[0]).decode(), "mimeType": shot[1]}],
                "isError": False}
    # Control: never executed directly – it waits for a person in AMPI
    if level != "full":
        return _text(tr("This access token only allows monitoring."), is_error=True)
    action = CONTROL[name]
    params: dict = {}
    if action == "set_temperature":
        params = {"heater": str(args.get("heater") or ""), "target": float(args.get("target") or 0)}
    elif action == "start_print":
        params = await hub.start_proposal(state.id, str(args.get("file") or ""), args.get("slots"))
    elif action == "preheat":
        params = {"material": str(args.get("material") or ""), "head": str(args.get("head") or ""),
                  "soak": args.get("soak", True) is not False}
    elif action == "skip_objects":
        params = skip_params(hub, state, args.get("objects"))
    elif action == "queue_file":
        params = await hub.queue_proposal(state.id, str(args.get("file") or ""), args.get("copies") or 1,
                                          str(args.get("reference") or ""))
    elif action == "set_slot":
        params = await hub.slot_request(state.id, args.get("slot"), args.get("material"), args.get("color"),
                                        args.get("spool"))
    elif action == "set_light":
        params = {"on": args.get("on") is True}
    pending = await hub.propose(state.id, action, params, source="mcp")
    return _text({"status": "waiting for confirmation in AMPI", "action": pending.description,
                  "valid_seconds": round(pending.expires - pending.created)})
