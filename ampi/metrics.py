"""Prometheus metrics (text exposition format 0.0.4) for Grafana and other dashboards: GET /metrics.

The endpoint needs a token like the rest of the API; the monitoring token is enough. Labels use stable ids
(printer id, heater id, fan id) so that a language switch does not start new time series.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from . import __version__
from .model import STATUSES

if TYPE_CHECKING:
    from .hub import Hub

RESULTS = (("finished", "fertig"), ("cancelled", "abgebrochen"), ("error", "Fehler"))


def _escape(value) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _labels(labels: dict) -> str:
    return "{" + ",".join(f'{k}="{_escape(v)}"' for k, v in labels.items()) + "}" if labels else ""


def _value(value) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    return repr(float(value)) if isinstance(value, float) else str(int(value))


def render(hub: "Hub") -> str:
    lines: list[str] = []

    def metric(name: str, text: str, kind: str, samples) -> None:
        lines.append(f"# HELP {name} {text}")
        lines.append(f"# TYPE {name} {kind}")
        for labels, value in samples:
            if value is not None:
                lines.append(f"{name}{_labels(labels)} {_value(value)}")

    states = list(hub.states.values())

    def base(s) -> dict:
        return {"printer_id": s.id, "printer": s.name}

    metric("ampi_info", "AMPI version.", "gauge", [({"version": __version__}, 1)])
    metric("ampi_printer_up", "1 if the printer is reachable.", "gauge",
           [({**base(s), "kind": s.kind}, s.online) for s in states])
    metric("ampi_printer_status", "1 for the current status of the printer.", "gauge",
           [({**base(s), "status": status}, s.status == status) for s in states for status in STATUSES])
    metric("ampi_print_progress_ratio", "Progress of the running print (0 to 1).", "gauge",
           [(base(s), s.progress) for s in states])
    metric("ampi_print_remaining_seconds", "Estimated time left of the running print.", "gauge",
           [(base(s), s.remaining_s) for s in states])
    metric("ampi_print_elapsed_seconds", "Time the running print has taken so far.", "gauge",
           [(base(s), s.elapsed_s) for s in states])
    metric("ampi_heater_temperature_celsius", "Current temperature of a heater.", "gauge",
           [({**base(s), "heater": h.id, "kind": h.kind}, h.actual) for s in states for h in s.heaters])
    metric("ampi_heater_target_celsius", "Target temperature of a heater.", "gauge",
           [({**base(s), "heater": h.id, "kind": h.kind}, h.target) for s in states for h in s.heaters])
    metric("ampi_fan_speed_ratio", "Fan speed (0 to 1).", "gauge",
           [({**base(s), "fan": f.id}, f.speed) for s in states for f in s.fans])
    metric("ampi_alerts_active", "Messages currently reported by the printer itself.", "gauge",
           [(base(s), len(s.alerts)) for s in states])
    stats = hub.jobs.stats()
    metric("ampi_jobs_total", "Print jobs by result.", "counter",
           [({"printer_id": pid, "printer": st["printer"], "result": result}, st.get(code, 0))
            for pid, st in stats.items() for result, code in RESULTS])
    metric("ampi_print_hours_total", "Print hours of all recorded jobs.", "counter",
           [({"printer_id": pid, "printer": st["printer"]}, float(st["hours"])) for pid, st in stats.items()])
    metric("ampi_filament_meters_total", "Filament used by all recorded jobs.", "counter",
           [({"printer_id": pid, "printer": st["printer"]}, float(st["filament_m"])) for pid, st in stats.items()])
    metric("ampi_pending_actions", "Actions waiting for confirmation.", "gauge", [({}, len(hub.pending))])
    return "\n".join(lines) + "\n"
