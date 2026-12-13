"""Independent failure detection on the camera images while a print runs.

Works for every printer with a camera, also those without a detection of their own (Duet, FlashForge, most
Klipper printers). Two engines:

- ai: a vision-capable model of the AI providers (local, e.g. a Qwen-VL in llama.cpp, or a cloud model) looks at
  the image and answers in JSON. An alarm needs two hits in a row, which keeps false alarms down.
- obico: a self-hosted Obico ML API (github.com/TheSpaghettiDetective/obico-server, ml_api) returns boxes with
  confidences. AMPI smooths their sum with an exponentially weighted mean, like Obico does, and raises an alarm
  above a threshold. The ML API only fetches images by URL, so AMPI hands it each frame once under a random,
  short-lived address. The ML API is a separate program; AMPI only talks to it over HTTP.

An alarm becomes the event "vision_alert" with the analysed image; the configured reaction (announce only, or pause)
runs like the reactions of the temperature rules.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
import secrets
import time
from typing import TYPE_CHECKING

import aiohttp

from .i18n import get_language, tr
from .monitor import Event

if TYPE_CHECKING:
    from .hub import Hub

log = logging.getLogger(__name__)

# Model-facing, therefore English; the reason comes back in the AMPI language.
PROMPT = (
    "You check a camera image of a running 3D print for print failures: spaghetti (loose, tangled filament "
    "strands), the part detached from the bed or knocked over, a blob of plastic around the nozzle, printing into "
    "the air, a clear layer shift. Normal and NOT a failure: support structures, purge lines or a purge tower, a "
    "partly finished part, motion blur, reflections. Answer only with this JSON and nothing else: "
    '{{"visible": true|false, "failure": true|false, "confidence": 0.0-1.0, "reason": "at most eight words in '
    '{language}"}}. visible = false if the image is too dark or does not show the print.'
)
LANGUAGES = {"de": "German", "en": "English"}
AI_THRESHOLD = 0.7            # confidence needed for a hit
AI_HITS = 2                   # hits in a row for an alarm
EWM_ALPHA = 2 / (12 + 1)      # smoothing as in Obico (span 12)
OBICO_HIGH = 0.78             # alarm above this smoothed score (Obico's upper threshold)
OBICO_LOW = 0.38              # the score has to fall below this again before the next alarm
WARM_UP_S = 300               # no alarm in the first five minutes of a job (purge, first layer), as Obico
FRAME_TTL = 60.0


def parse_answer(text: str) -> dict:
    """The JSON object in a model answer (models sometimes wrap it in text or code fences)."""
    match = re.search(r"\{.*\}", text or "", re.S)
    if not match:
        raise ValueError("no JSON in the answer")
    data = json.loads(match.group(0))
    return {"visible": bool(data.get("visible", True)), "failure": bool(data.get("failure")),
            "confidence": max(0.0, min(1.0, float(data.get("confidence") or 0))),
            "reason": str(data.get("reason") or "").strip()[:120]}


class Vision:
    def __init__(self, hub: "Hub"):
        self.hub = hub
        self.frames: dict[str, tuple[bytes, str, float]] = {}     # one-time frame addresses for the Obico ML API
        self.status: dict[str, dict] = {}                         # last result per printer
        self._jobs: dict[str, dict] = {}                          # per running job: checks, hits, ewm, alerted
        self._last: dict[str, float] = {}
        self._busy: set[str] = set()

    @property
    def cfg(self) -> dict:
        return self.hub.config.get("vision") or {}

    def tick(self, now: float | None = None) -> None:
        """Called every few seconds: starts the checks that are due."""
        cfg, now = self.cfg, now or time.time()
        for token, (_, _, created) in list(self.frames.items()):
            if now - created > FRAME_TTL:
                self.frames.pop(token, None)
        for pid, state in list(self.hub.states.items()):
            if state.status not in ("printing", "paused"):
                self._jobs.pop(pid, None)                # job over: start fresh with the next one
            if not cfg.get("enabled") or state.status != "printing" or not state.camera or pid in self._busy:
                continue
            if now - self._last.get(pid, 0.0) < cfg.get("interval_s", 120):
                continue
            self._last[pid] = now
            asyncio.get_running_loop().create_task(self.check(pid))

    def _job_uid(self, pid: str) -> str:
        job = self.hub.jobs.current(pid)
        return job["uid"] if job else ""

    async def check(self, pid: str, alert: bool = True) -> dict:
        """One check of the current camera image; with alert, an alarm becomes an event. The result belongs to the
        job that ran when the image was taken: if another one runs when the answer comes, it is dropped."""
        self._busy.add(pid)
        uid = self._job_uid(pid)
        try:
            driver, state = self.hub.drivers.get(pid), self.hub.states.get(pid)
            if driver is None or state is None:
                raise ValueError(tr("Printer unknown or disabled."))
            shot = await asyncio.wait_for(driver.snapshot(), 15)
            if not shot or not shot[0]:
                raise ValueError(tr("{name}: no camera image.", name=state.name))
            if getattr(driver, "stale_image_time", None):     # an old image says nothing about the print
                raise ValueError(tr("{name}: the camera image is not current.", name=state.name))
            data, mime = shot
            if self.cfg.get("backend") == "obico":
                result = await self._obico(data, mime)
            else:
                result = await self._ai(data, mime)
            result["time"] = time.time()
            if self._job_uid(pid) != uid:          # the print changed while the model was looking: too late
                result["stale"] = True
                self.status[pid] = result
                return result
            self.status[pid] = result
            if alert and self._judge(pid, result, result["time"], uid):
                await self._alarm(pid, state, data, mime, result, uid)
            return result
        except Exception as exc:      # a failed check must never disturb the print or AMPI
            self.status[pid] = {"time": time.time(), "error": str(exc) or type(exc).__name__}
            log.info("Image recognition for %s failed: %s", pid, exc)
            return self.status[pid]
        finally:
            self._busy.discard(pid)

    def _judge(self, pid: str, result: dict, now: float, uid: str = "") -> bool:
        job = self._jobs.get(pid)
        if job is None or job.get("uid", "") != uid:    # a new print: hits and warm-up start from scratch
            job = self._jobs[pid] = {"uid": uid, "since": now, "hits": 0, "ewm": 0.0, "alerted": False}
        warm = now - job["since"] >= WARM_UP_S
        sensitivity = float(self.cfg.get("sensitivity") or 1.0)
        if "score" in result:                          # Obico: smoothed sum of the box confidences
            job["ewm"] = EWM_ALPHA * result["score"] + (1 - EWM_ALPHA) * job["ewm"]
            level = job["ewm"] * sensitivity
            if level < OBICO_LOW:
                job["alerted"] = False
            failing = warm and level > OBICO_HIGH
        else:                                          # AI: hits in a row
            hit = result.get("visible", True) and result.get("failure") and \
                result.get("confidence", 0) * sensitivity >= AI_THRESHOLD
            job["hits"] = job["hits"] + 1 if hit else 0
            failing = warm and job["hits"] >= AI_HITS
        if failing and not job["alerted"]:
            job["alerted"] = True
            return True
        return False

    async def _alarm(self, pid: str, state, data: bytes, mime: str, result: dict, uid: str = "") -> None:
        reason = result.get("reason") or tr("score {score:.2f}", score=result.get("score", 0))
        event = Event(pid, state.name, "vision_alert", "critical",
                      tr("{name}: the image recognition sees a possible print failure – {reason}",
                         name=state.name, reason=reason),
                      action="pause" if self.cfg.get("action") == "pause" else "none",
                      image=self.hub.store_image(pid, data, mime), job=uid)
        await self.hub.handle_event(event, copy.deepcopy(state))

    async def _ai(self, data: bytes, mime: str) -> dict:
        prompt = PROMPT.format(language=LANGUAGES.get(get_language(), "English"))
        answer, provider = await self.hub.assistant.ask_image(prompt, "Check this image.", (data, mime),
                                                              parse_answer)
        return {**answer, "provider": provider}

    async def _obico(self, data: bytes, mime: str) -> dict:
        cfg = self.cfg
        if not cfg.get("obico_url") or not cfg.get("frame_url"):
            raise ValueError(tr("Enter the address of the Obico ML API and the address under which it reaches "
                                "AMPI."))
        token = secrets.token_urlsafe(24)
        self.frames[token] = (data, mime, time.time())
        headers = {"Authorization": f"Bearer {cfg['obico_token']}"} if cfg.get("obico_token") else {}
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
                async with session.get(f"{cfg['obico_url']}/p/", headers=headers,
                                       params={"img": f"{cfg['frame_url']}/vision/frame/{token}"}) as resp:
                    body = await resp.json(content_type=None)
                    if resp.status != 200:
                        raise ValueError(tr("The Obico ML API answered {status}: {message}", status=resp.status,
                                            message=(body or {}).get("message", "")))
        finally:
            self.frames.pop(token, None)
        detections = [d for d in (body or {}).get("detections") or [] if isinstance(d, list) and len(d) >= 2]
        score = sum(float(d[1]) for d in detections)
        return {"score": round(score, 3), "boxes": len(detections)}

    def frame(self, token: str) -> tuple[bytes, str] | None:
        """The image behind a one-time address (only while its check runs)."""
        entry = self.frames.get(token)
        if entry is None or time.time() - entry[2] > FRAME_TTL:
            return None
        return entry[0], entry[1]
