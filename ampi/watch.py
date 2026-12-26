"""AI watcher beyond the camera images: follows every print while it runs and writes a report when it ends.

Its warnings and the report only come while the assistant is switched on (Assistant.ready): not everybody has an AI.

While a print runs (called from the hub's ticker every few seconds):
- records its course: progress, the time of every layer change and the temperatures against their targets, one
  sample every SAMPLE_S, so the report can tell how even the layers and the temperatures were;
- reports a print that makes no progress any more and a spool that is about to run out, once per print each.
  Temperatures that leave their target are reported by the monitor's rule (rules.temp_deviation), not here.

When a print ends, the watcher sums up what it recorded, adds the events of the print and the image checks, and asks
the AI for an assessment with concrete suggestions for the next print – with the camera image from the end of the
print if the model takes images. The report is kept with the job (shown in the events and under Maintenance & stats).
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import statistics
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .calibrations import for_report
from .i18n import get_language, tr
from .imaging import for_ai
from .model import ACTIVE, PrinterState
from .monitor import Event, short_name

if TYPE_CHECKING:
    from .hub import Hub

log = logging.getLogger(__name__)

SAMPLE_S = 30.0            # one sample of the course every 30 s
MAX_SAMPLES = 480          # beyond this every second sample goes: a long print keeps its whole course
STALL_FACTOR = 3           # a stall lasts stall_min and at least three times the longest layer so far
LOW_PERCENT = 3            # rest of a loaded spool as the printer reports it (Bambu AMS), in percent
WARM_UP_S = 300            # temperatures of the first five minutes (heating up) do not count as deviations
FORGET_S = 3600            # a record whose print ended unseen is dropped after an hour
RESULTS = {"print_finished": "finished", "print_cancelled": "cancelled", "print_error": "error"}
LANGUAGES = {"de": "German", "en": "English"}
# Model-facing, therefore English; the answer comes in the AMPI language.
REPORT_PROMPT = (
    "You are an experienced 3D printing expert. You get the log of a print that has just ended as JSON: printer, "
    "file, result, the times, layer times, temperatures against their targets, the filaments, the printer's saved "
    "calibrations (routine, head, value, age in days and the filament they were measured with), the events during "
    "the print and what the image checks saw. A camera image from the end of the print may be attached. The times: "
    "wall_clock_min runs from start to end with every pause, paused_min is the time spent paused, printing_min is "
    "the time without the pauses. Compare printing_min with slicer_estimate_min: a pause never explains a print that "
    "ran longer than its estimate. duration_min is the printer's own figure; some printers count pauses in it, "
    "others do not. Write in {language}:\n"
    "1. One or two sentences: how did the print go, and what does the image show if there is one?\n"
    "2. At most five concrete suggestions for the next print, each naming the slicer or printer setting and a value "
    "or a direction. Only suggest what the data or the image supports; if nothing stands out, say so instead of "
    "inventing problems. Suggest a new calibration only when the print shows a fault it would fix or a head now "
    "prints another filament than the one it was calibrated with.\n"
    "No introduction, no Markdown except dashes for the suggestions."
)


@dataclass
class Record:
    """What the watcher notes about one running print."""
    uid: str
    printer_id: str
    started: float
    file: str = ""
    samples: list = field(default_factory=list)       # [seconds since start, progress, layer, {heater: [actual, target]}]
    layers: dict = field(default_factory=dict)        # layer number → time it was first seen
    last_mark: tuple = ()                             # (progress, layer) last seen
    last_change: float = 0.0                          # when progress or layer last changed
    last_sample: float = 0.0
    paused_s: float = 0.0
    paused_since: float | None = None
    estimate_s: float | None = None                   # the printer's first estimate of the whole print
    filaments: dict = field(default_factory=dict)     # slot → description of a filament that printed
    alerted: set = field(default_factory=set)         # what was reported already: "stall", "low:<slot>"
    progress: float | None = None


def layer_times(rec: Record) -> list[tuple[int, float]]:
    """(layer, seconds) for every finished layer seen from its start; the first layer (heating, purge) is left out."""
    seen = sorted(rec.layers.items())
    return [(layer, round(t2 - t1, 1)) for (layer, t1), (nxt, t2) in zip(seen, seen[1:])
            if nxt == layer + 1 and layer > min(rec.layers)]


def in_use(state: PrinterState, filament) -> bool:
    """Does this filament print right now? Fed into the nozzle, in the active head, or the printer's only one."""
    if filament.loaded:
        return True
    if state.active_tool and state.active_tool in (filament.label, filament.head):
        return True
    present = [f for f in state.filaments if f.present is not False]
    return len(present) == 1 and present[0] is filament


class ProcessWatch:
    def __init__(self, hub: "Hub"):
        self.hub = hub
        self.records: dict[str, Record] = {}          # by job id

    @property
    def cfg(self) -> dict:
        return self.hub.config.get("watch") or {}

    # --- While printing ----------------------------------------------------
    def tick(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        cfg = self.cfg
        for pid, state in list(self.hub.states.items()):
            job = self.hub.jobs.current(pid)
            if job is None or state.status not in ACTIVE:
                continue
            rec = self.records.get(job["uid"])
            if rec is None:
                rec = self.records[job["uid"]] = Record(job["uid"], pid, job.get("started") or now,
                                                        job.get("file") or state.filename, last_change=now)
            self.note(rec, state, now)
            if cfg.get("process", True) and state.status == "printing" and self.hub.assistant.ready:
                for event in self.check(rec, state, now):
                    asyncio.get_running_loop().create_task(self.hub.handle_event(event, copy.deepcopy(state)))
        for uid, rec in list(self.records.items()):
            current = self.hub.jobs.current(rec.printer_id)
            if (current is None or current["uid"] != uid) and now - rec.last_sample > FORGET_S:
                self.records.pop(uid, None)

    def note(self, rec: Record, state: PrinterState, now: float) -> None:
        """Adds what the printer shows now to the record of its print."""
        mark = (round(state.progress or 0.0, 4), state.layer)
        if mark != rec.last_mark:
            rec.last_mark, rec.last_change = mark, now
        rec.progress = state.progress if state.progress is not None else rec.progress
        if state.layer is not None and state.layer not in rec.layers:
            rec.layers[state.layer] = now
        if state.status == "paused":
            rec.paused_since = rec.paused_since or now
            rec.last_change = now                      # a pause is not a stall
        elif rec.paused_since is not None:
            rec.paused_s += now - rec.paused_since
            rec.paused_since = None
        if rec.estimate_s is None and state.remaining_s:
            rec.estimate_s = (state.elapsed_s or 0.0) + state.remaining_s
        for f in state.filaments:
            if in_use(state, f):
                rec.filaments[f.slot] = " ".join(x for x in (f.label + ":", f.vendor, f.material, f.color) if x)
        if now - rec.last_sample >= SAMPLE_S:
            rec.last_sample = now
            temps = {h.label: [None if h.actual is None else round(h.actual, 1), h.target]
                     for h in state.heaters if h.target is not None}
            rec.samples.append([round(now - rec.started), round(state.progress or 0.0, 4), state.layer, temps])
            if len(rec.samples) > MAX_SAMPLES:
                rec.samples = rec.samples[::2]

    def check(self, rec: Record, state: PrinterState, now: float) -> list[Event]:
        """Stall and a spool about to run out: each reported once per print (a stall again once it moved on)."""
        cfg, name, events = self.cfg, state.name, []
        longest = max((s for _, s in layer_times(rec)), default=0.0)
        limit = max(float(cfg.get("stall_min", 30)) * 60, STALL_FACTOR * longest)
        idle = now - rec.last_change
        if idle >= limit and "stall" not in rec.alerted:
            rec.alerted.add("stall")
            percent = round((state.progress or 0.0) * 100)
            if state.layer is not None:
                text = tr("{name}: the print has made no progress for {minutes} min (layer {layer}, {percent} %). "
                          "Is it stuck?", name=name, minutes=round(idle / 60), layer=state.layer, percent=percent)
            else:
                text = tr("{name}: the print has made no progress for {minutes} min ({percent} %). Is it stuck?",
                          name=name, minutes=round(idle / 60), percent=percent)
            events.append(Event(state.id, name, "process_alert", "warn", text, job=rec.uid))
        elif idle < limit / 2:
            rec.alerted.discard("stall")
        low_g = float(cfg.get("low_filament_g", 25))
        for f in state.filaments:
            key = f"low:{f.slot}"
            if key in rec.alerted or not in_use(state, f):
                continue
            grams = f.spool["remaining"] if f.spool else None
            if low_g and grams is not None and grams < low_g:
                amount = f"{grams:.0f} g"
            elif f.remaining is not None and 0 <= f.remaining <= LOW_PERCENT:
                amount = f"{f.remaining} %"
            else:
                continue
            rec.alerted.add(key)
            events.append(Event(state.id, name, "process_alert", "warn",
                                tr("{name}: {slot} has only about {amount} of filament left – the print may run out.",
                                   name=name, slot=f.label, amount=amount), job=rec.uid))
        return events

    # --- After the print ------------------------------------------------------
    def summary(self, rec: Record, job: dict, event: Event, state: PrinterState | None) -> dict:
        """The course of the print as the AI gets it (English keys, readable values)."""
        times = layer_times(rec)
        seconds = [s for _, s in times]
        temps: dict[str, dict] = {}
        for label in sorted({label for sample in rec.samples for label in sample[3]}):
            pairs = [sample[3][label] for sample in rec.samples
                     if sample[0] >= WARM_UP_S and label in sample[3] and sample[3][label][0] is not None
                     and sample[3][label][1]]
            if not pairs:
                continue
            deviations = [actual - target for actual, target in pairs]
            temps[label] = {"target_c": round(statistics.median(t for _, t in pairs)),
                            "mean_deviation_c": round(statistics.fmean(abs(d) for d in deviations), 1),
                            "largest_deviation_c": round(max(deviations, key=abs), 1),
                            "share_more_than_5c_off": round(sum(abs(d) > 5 for d in deviations) / len(deviations), 2)}
        checks = self.hub.vision.history.pop(rec.uid, [])
        events = [e["text"] for e in self.hub.events
                  if e.get("job") == rec.uid and e.get("kind") not in ("print_started", "milestone", "spool_used",
                                                                         "action", "print_report")][-15:]
        duration = job.get("duration_s") or (time.time() - rec.started)
        # The printer's own figure counts pauses on some firmwares (Bambu) and not on others (Klipper), so AMPI
        # measures the course itself: start to end, the time paused, and what is left for printing.
        ended = job.get("ended") or event.ts
        wall = max(0.0, ended - min(rec.started, job.get("started") or rec.started))
        paused = rec.paused_s + (max(0.0, ended - rec.paused_since) if rec.paused_since is not None else 0.0)
        return {
            "printer": state.name if state else job.get("printer", ""),
            "model": (state.model if state else "") or "",
            "nozzle_mm": state.nozzle_diameter if state else None,
            "file": short_name(rec.file),
            "result": RESULTS.get(event.kind, event.kind),
            "progress_at_end_percent": None if rec.progress is None else round(rec.progress * 100),
            "duration_min": round(duration / 60),               # the printer's figure (the report view shows it)
            "wall_clock_min": round(wall / 60),                 # start to end, pauses included
            "paused_min": round(paused / 60),
            "printing_min": round(max(0.0, wall - paused) / 60),   # without the pauses: what the estimate is about
            "slicer_estimate_min": round(rec.estimate_s / 60) if rec.estimate_s else None,
            "layers": {"seen": len(rec.layers), "total": state.total_layers if state else None,
                       "median_s": round(statistics.median(seconds)) if seconds else None,
                       "longest_s": round(max(seconds)) if seconds else None,
                       "slowest": [{"layer": layer, "s": round(s)} for layer, s in
                                   sorted(times, key=lambda x: -x[1])[:3]]},
            "temperatures": temps,
            "filaments": list(rec.filaments.values()),
            "calibrations": for_report(state.calibration_saved if state else [], time.time()),
            "events_during_print": events,
            "image_checks": {"count": len(checks),
                             "possible_failures": [c["text"] for c in checks if c.get("level") == "warn"][:5],
                             "last": checks[-1]["text"] if checks else ""},
        }

    async def report(self, event: Event, job: dict | None, state: PrinterState | None) -> dict | None:
        """At the end of a print: the summary, the AI's assessment and an event that points to it."""
        rec = self.records.pop(event.job, None) if event.job else None
        cfg = self.cfg
        if rec is None or job is None or not cfg.get("report", True):
            return None
        if (job.get("duration_s") or time.time() - rec.started) < float(cfg.get("report_min_min", 10)) * 60:
            return None
        if not self.hub.assistant.ready:
            return None
        summary = self.summary(rec, job, event, state)
        image = event.image or await self.hub.capture(rec.printer_id)
        picture = None
        if image:
            path = self.hub.image_dir / image
            if path.is_file():
                picture = await asyncio.to_thread(for_ai, path.read_bytes(),
                                                  "image/png" if image.endswith(".png") else "image/jpeg")
        prompt = REPORT_PROMPT.format(language=LANGUAGES.get(get_language(), "English"))
        try:
            text, provider = await self.hub.assistant.analyze(prompt, json.dumps(summary, ensure_ascii=False), picture)
        except Exception as exc:                   # the course is still worth keeping
            log.info("Report on %s: no AI assessment: %s", rec.file, exc)
            text, provider = tr("The AI could not assess this print: {error}", error=exc), ""
        report = {"text": text, "provider": provider, "summary": summary, "image": image, "time": time.time()}
        self.hub.db.set_job_report(rec.uid, report)
        name = summary["printer"]
        lead = next((line.strip() for line in text.splitlines() if line.strip()), "")
        await self.hub.handle_event(Event(rec.printer_id, name, "print_report", "info",
                                          tr("{name}: report on “{title}” – {lead}", name=name,
                                             title=summary["file"], lead=lead[:240]),
                                          image=image, job=rec.uid))
        return report
