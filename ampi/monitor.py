"""Rules: derive events from state changes (print finished, overtemperature …)."""

from __future__ import annotations

import os
import time
from dataclasses import asdict, dataclass, field

from .i18n import tr
from .model import ACTIVE, PrinterState, can_heat
from .speech import dauer

# Hotend fan watch: a fan counts as turning from this many rpm on, as stopped below the other value, and as switched
# on from this share of full speed (Klipper switches a [heater_fan] fully on with its heater)
FAN_TURNING_RPM, FAN_STOPPED_RPM, FAN_DRIVEN = 300, 100, 0.3

PRINTER_ACTIONS = ("pause", "heaters_off", "pause_heaters_off")


@dataclass
class Event:
    printer_id: str
    printer_name: str
    kind: str
    severity: str          # info | warn | critical
    text: str
    action: str = "none"
    ts: float = field(default_factory=time.time)
    image: str = ""            # camera image at the time of the event (file name under bilder/)
    job: str = ""              # id of the print job it belongs to, if one runs (or just ended)
    catch_up: bool = False     # noticed late (the print ended while AMPI was not running): not announced
    queue: dict = field(default_factory=dict)   # print queue: entry, file, reference, copy and copies

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class _Memory:
    status: str | None = None
    seen_online: bool = False
    offline_since: float | None = None
    offline_reported: bool = False
    milestones: set = field(default_factory=set)
    targets: dict = field(default_factory=dict)
    reached: dict = field(default_factory=dict)
    deviation_since: dict = field(default_factory=dict)
    deviation_reported: set = field(default_factory=set)
    limit_reported: set = field(default_factory=set)
    idle_heat_since: float | None = None
    idle_heat_reported: bool = False
    alerts: set | None = None          # None = nothing known yet (do not report old alerts at startup)
    calibration_at: float | None = None    # time of the last calibration result reported (or seen at startup)
    calibration_seen: bool = False
    fans_turning: set = field(default_factory=set)     # hotend fans seen turning: their tachometer works
    fan_stopped_since: dict = field(default_factory=dict)
    fan_reported: set = field(default_factory=set)
    humid: set | None = None           # AMS units above the humidity limit; None = not looked at yet


def short_name(filename: str) -> str:
    name = os.path.basename(filename or "")
    for suffix in (".gcode.3mf", ".3mf", ".gcode", ".bgcode"):
        if name.lower().endswith(suffix):
            name = name[: -len(suffix)]
            break
    return name.replace("_", " ").strip() or tr("untitled")


class Monitor:
    def __init__(self):
        self._mem: dict[str, _Memory] = {}

    def forget(self, printer_id: str) -> None:
        self._mem.pop(printer_id, None)

    def evaluate(self, state: PrinterState, rules: dict, now: float | None = None) -> list[Event]:
        now = time.time() if now is None else now
        mem = self._mem.setdefault(state.id, _Memory())
        events: list[Event] = []

        def emit(kind: str, severity: str, text: str, action: str = "none") -> None:
            if not can_heat(state):    # this printer's heaters cannot be set from AMPI: drop that part
                if action == "pause_heaters_off":
                    action = "pause"
                elif action == "heaters_off":
                    action = "none"
            events.append(Event(state.id, state.name, kind, severity, text, action, now))

        name = state.name

        # --- Reachability -------------------------------------------------
        if not state.online:
            if mem.offline_since is None:
                mem.offline_since = now
            if state.status == "error" and mem.status not in (None, "error"):
                # The printer stopped with a fatal error and dropped its link (a Marlin halt): report the
                # error with its reason now, not "no longer reachable" a minute later, so the job ends as
                # an error (B16). The plain-language message comes first, the raw firmware line second.
                detail = state.message or state.error
                if mem.status in ACTIVE:
                    text = tr("{name}: Error during the print.", name=name)
                else:
                    text = tr("{name}: Error.", name=name)
                emit("print_error", "critical", text + (f" {detail}" if detail else ""))
                mem.status = "error"
                mem.offline_reported = True
                return events
            if (mem.seen_online and not mem.offline_reported
                    and now - mem.offline_since >= float(rules.get("offline_after_s", 60))):
                mem.offline_reported = True
                was_printing = mem.status in ACTIVE
                if was_printing:
                    emit("printer_offline", "critical",
                         tr("{name} is no longer reachable. A print was running.", name=name))
                else:
                    emit("printer_offline", "warn", tr("{name} is no longer reachable.", name=name))
            return events
        if mem.offline_reported:
            emit("printer_online", "info", tr("{name} is reachable again.", name=name))
        mem.offline_since, mem.offline_reported, mem.seen_online = None, False, True

        # --- Messages from the printer (built-in defect detection, HMS …) ---
        keys = {a.key for a in state.alerts}
        if mem.alerts is not None:
            for alert in state.alerts:
                if alert.key not in mem.alerts:
                    said = alert.text.rstrip()
                    emit("printer_alert", alert.level,
                         f"{name}: {said}" + ("" if said.endswith((".", "!", "?")) else "."))
        mem.alerts = keys

        # --- A calibration the printer ran (ADR 0004) ---------------------------------------------------------------
        result = state.calibration_result
        at = result.get("at") if isinstance(result, dict) else None
        if mem.calibration_seen and at is not None and at != mem.calibration_at:
            what = result.get("label") or tr("Calibration")
            if result.get("target_label"):
                what += f" – {result['target_label']}"
            if result.get("ok"):
                text = tr("{name}: {calibration} finished: {value}.", name=name, calibration=what,
                          value=result.get("value") or result.get("text") or tr("done"))
                if result.get("applyable") and not result.get("applied"):
                    text += " " + tr("Keep the result in the device view if it looks right.")
                emit("calibration_done", "info", text)
            else:
                emit("calibration_done", "warn", tr("{name}: {calibration} failed: {reason}", name=name,
                                                    calibration=what, reason=result.get("text") or tr("unknown")))
        if at is not None:
            mem.calibration_at = at
        mem.calibration_seen = True

        # --- Status changes -------------------------------------------------
        prev, cur = mem.status, state.status
        first = prev is None
        if cur == "unknown":
            # The driver does not know the state for a moment (Marlin: a pause, resume or cancel waits
            # for its confirming M27). Neither an end nor a start: the next known status is compared
            # with the last known one, so paused -> unknown -> printing is a resume, not a new print,
            # and printing -> unknown -> cancelled is a cancel (B15).
            pass
        elif first:
            mem.status = cur
            if cur in ACTIVE and state.progress is not None:
                mem.milestones = {m for m in rules.get("milestones") or [] if state.progress * 100 >= m}
        elif prev != cur:
            title = short_name(state.filename)
            if cur == "printing" and prev == "paused":
                emit("print_resumed", "info", tr("{name}: The print is continuing.", name=name))
            elif cur == "printing":
                mem.milestones = set()
                mem.reached, mem.targets = {}, {}
                if state.remaining_s:
                    text = tr("{name}: Print started – {title}. Estimated duration: {duration}.",
                              name=name, title=title, duration=dauer(state.remaining_s))
                else:
                    text = tr("{name}: Print started – {title}.", name=name, title=title)
                emit("print_started", "info", text)
            elif cur == "paused":
                why = state.message or (state.alerts[0].text if state.alerts else "")
                if why:
                    text = tr("{name}: The print is paused. Reason: {reason}.", name=name, reason=why)
                else:
                    text = tr("{name}: The print is paused.", name=name)
                emit("print_paused", "warn", text)
            elif cur == "complete" and prev in ACTIVE:
                if state.elapsed_s:
                    text = tr("{name}: Print finished – {title}. Duration: {duration}.",
                              name=name, title=title, duration=dauer(state.elapsed_s))
                else:
                    text = tr("{name}: Print finished – {title}.", name=name, title=title)
                emit("print_finished", "info", text)
            elif cur == "cancelled" and prev in ACTIVE:
                emit("print_cancelled", "warn",
                     tr("{name}: The print was cancelled – {title}.", name=name, title=title))
            elif cur == "error":
                detail = state.error or state.message
                if prev in ACTIVE:
                    text = tr("{name}: Error during the print.", name=name)
                else:
                    text = tr("{name}: Error.", name=name)
                emit("print_error", "critical", text + (f" {detail}" if detail else ""))
            mem.status = cur

        # --- Progress milestones --------------------------------------------
        if cur == "printing" and state.progress is not None:
            crossed = [m for m in sorted(rules.get("milestones") or [])
                       if m not in mem.milestones and 0 < m < 100 and state.progress * 100 >= m]
            if crossed:
                mem.milestones.update(crossed)
                if not first and (state.remaining_s or 0) >= 60:
                    emit("milestone", "info", tr("{name}: {percent} % done, about {duration} to go.",
                                                 name=name, percent=crossed[-1], duration=dauer(state.remaining_s)))
                elif not first:                 # no time left to name: not "about 0 minutes to go"
                    emit("milestone", "info", tr("{name}: {percent} % done.", name=name, percent=crossed[-1]))

        # --- Temperature limits (always active) -----------------------------
        limit = rules.get("temp_limit") or {}
        if limit.get("enabled"):
            caps = {"nozzle": limit.get("nozzle_c"), "bed": limit.get("bed_c"), "chamber": limit.get("chamber_c")}
            for heater in state.heaters:
                cap = caps.get(heater.kind)
                if cap is None or heater.actual is None:
                    continue
                if heater.actual > cap and heater.id not in mem.limit_reported:
                    mem.limit_reported.add(heater.id)
                    emit("temp_limit", "critical",
                         tr("{name}: {heater} is at {actual:.0f} °C, above the limit of {limit:.0f} °C.",
                            name=name, heater=heater.label, actual=heater.actual, limit=cap),
                         action=limit.get("action", "none"))
                elif heater.actual < cap - 5:
                    mem.limit_reported.discard(heater.id)

        # --- Deviation from the target while printing -----------------------
        deviation = rules.get("temp_deviation") or {}
        if deviation.get("enabled") and cur == "printing":
            for heater in state.heaters:
                if not heater.target or heater.actual is None:
                    for d in (mem.reached, mem.deviation_since, mem.targets):
                        d.pop(heater.id, None)
                    mem.deviation_reported.discard(heater.id)
                    continue
                if mem.targets.get(heater.id) != heater.target:   # new target: let it be reached first
                    mem.targets[heater.id] = heater.target
                    mem.reached[heater.id] = False
                    mem.deviation_since.pop(heater.id, None)
                    mem.deviation_reported.discard(heater.id)
                diff = heater.actual - heater.target
                if abs(diff) <= 3:
                    mem.reached[heater.id] = True
                if not mem.reached.get(heater.id):
                    continue
                if abs(diff) > float(deviation.get("delta_c", 15)):
                    since = mem.deviation_since.setdefault(heater.id, now)
                    if now - since >= float(deviation.get("after_s", 120)) and heater.id not in mem.deviation_reported:
                        mem.deviation_reported.add(heater.id)
                        values = {"name": name, "heater": heater.label, "actual": heater.actual,
                                  "target": heater.target}
                        if diff > 0:
                            text = tr("{name}: {heater} is too hot – {actual:.0f} instead of {target:.0f} °C.",
                                      **values)
                        else:
                            text = tr("{name}: {heater} is too cold – {actual:.0f} instead of {target:.0f} °C.",
                                      **values)
                        emit("temp_warning", "warn", text, action=deviation.get("action", "none"))
                else:
                    mem.deviation_since.pop(heater.id, None)
                    mem.deviation_reported.discard(heater.id)
        elif cur != "printing":
            mem.deviation_since.clear()
            mem.deviation_reported.clear()

        # --- Hotend fan that stopped ------------------------------------------
        # Only a fan with a tachometer, and only once it was seen turning: a tachometer that is configured but not
        # connected reports 0 rpm all the time and must not raise an alarm with every print.
        watch = rules.get("fan_watch") or {}
        for fan in state.fans if state.online and watch.get("enabled") else []:
            if not fan.hotend or fan.rpm is None:
                continue
            if fan.rpm >= FAN_TURNING_RPM:
                mem.fans_turning.add(fan.id)
            if fan.id in mem.fans_turning and (fan.speed or 0) >= FAN_DRIVEN and fan.rpm < FAN_STOPPED_RPM:
                since = mem.fan_stopped_since.setdefault(fan.id, now)
                if now - since >= float(watch.get("after_s", 20)) and fan.id not in mem.fan_reported:
                    mem.fan_reported.add(fan.id)
                    emit("fan_stalled", "critical",
                         tr("{name}: {fan} is switched on but does not turn. The filament can soften above the "
                            "nozzle and block it.", name=name, fan=fan.label), action=watch.get("action", "none"))
            else:
                mem.fan_stopped_since.pop(fan.id, None)
                mem.fan_reported.discard(fan.id)

        # --- AMS humidity ---------------------------------------------------
        # Told once when an AMS crosses the limit (again after it dropped 5 % below); not at startup, when the
        # device card already shows it
        humid = rules.get("ams_humidity") or {}
        if humid.get("enabled") and state.online and state.ams:
            limit = float(humid.get("max_pct", 40))
            above = {u["id"] for u in state.ams if u.get("humidity_pct") is not None and u["humidity_pct"] >= limit}
            below = {u["id"] for u in state.ams if u.get("humidity_pct") is not None and u["humidity_pct"] < limit - 5}
            if mem.humid is not None:
                for unit in state.ams:
                    if unit["id"] in above and unit["id"] not in mem.humid:
                        emit("ams_humid", "info",
                             tr("{name}: {ams} is at {pct} % humidity. Replace or dry the desiccant.",
                                name=name, ams=unit["label"], pct=unit["humidity_pct"]))
            mem.humid = (set(mem.humid or ()) | above) - below

        # --- Heating without printing ---------------------------------------
        idle = rules.get("heating_idle") or {}
        # A preheat heats on purpose and switches itself off (preheat.py), so it does not count here
        heating = not state.preheat and any(h.target and h.kind in ("nozzle", "bed") for h in state.heaters)
        if idle.get("enabled") and heating and cur not in ACTIVE and cur != "busy":
            if mem.idle_heat_since is None:
                mem.idle_heat_since = now
            minutes = float(idle.get("after_min", 15))
            if not mem.idle_heat_reported and now - mem.idle_heat_since >= minutes * 60:
                mem.idle_heat_reported = True
                action = idle.get("action", "none")
                if action == "pause_heaters_off":
                    action = "heaters_off"
                if action == "pause":
                    action = "none"
                emit("heating_idle", "warn",
                     tr("{name}: The heating has been on for {minutes:.0f} minutes without printing.",
                        name=name, minutes=minutes), action=action)
        else:
            mem.idle_heat_since, mem.idle_heat_reported = None, False

        return events
