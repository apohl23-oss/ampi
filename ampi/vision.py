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

from . import __version__, camera_advisor, plugins
from .i18n import N_, get_language, tr, tr_marked
from .imaging import for_ai
from .model import ACTIVE
from .monitor import Event

if TYPE_CHECKING:
    from .hub import Hub

log = logging.getLogger(__name__)

# Model-facing, therefore English; the reason comes back in the AMPI language.
PROMPT = (
    "You check a camera image of a running 3D print for print failures: spaghetti (a loose, disordered nest of "
    "filament that hangs, curls or piles up, often at the nozzle or dragged across the bed), the part detached from "
    "the bed or knocked over, a blob of plastic around the nozzle, printing into the air, a clear layer shift. Normal "
    "and NOT a failure: support structures (also tree or organic supports, whose thin, curved branches rise in "
    "an orderly way from the bed or the part and fork under overhangs), purge lines, a purge or prime tower, purge "
    "waste (tangles, blobs or strands of flushed filament in a purge bin, waste chute or wiping station beside the "
    "bed or below parked tool heads), a partly finished part, motion blur, reflections. Answer only with this JSON "
    "and nothing else: "
    '{{"visible": true|false, "failure": true|false, "confidence": 0.0-1.0, "reason": "at most eight words in '
    '{language}"}}. visible = false if the image is too dark or does not show the print. Write the reason in '
    '{language}, even though these instructions are in English.'
)
LANGUAGES = {"de": "German", "en": "English"}
# The assistant's look at a camera (tool look_at_camera); model-facing, therefore English
LOOK_PROMPT = (
    "You look at a camera image of a 3D printer for its owner. Describe briefly and concretely what you see: the "
    "state of the print, the bed and the nozzle, and any problem such as spaghetti, a part that came loose, blobs, a "
    "layer shift, warping or stringing. Say plainly when the image is too dark or blurred to tell. Answer the "
    "question if there is one. At most four sentences in {language}, no Markdown."
)
TREE_STYLES = ("organic", "tree")          # support_type tree(auto), tree(manual); support_style organic, tree_*
# What a printer model shows besides the print in every image (model-facing, therefore English), keyed by the
# model a driver reports (state.model). The Snapmaker U1 parks its four heads along the side and flushes the nozzle
# there at every head change: the model took that purge waste for loose filament nests and paused a good print twice
# in a row (measured on that alarm image). The other notes follow the makers' documentation and reviews and are not
# measured on an alarm image yet: the H2 series (H2D, H2D Pro, H2C) wipes at a purge wiper above the left inner
# liner and drops the waste through a purge chute out of the back (Bambu wiki and store), the H2C keeps spare hotends
# in its Vortek rack on the right; the Creator 5 docks its heads on the right side and leaves small purge bundles from
# loading and the start of a print, with no bin (reviews of the Creator 5 and 5 Pro); SwapTek tool changers (P3C, H3C)
# keep idle PrintTools in a rack and prime every new tool on a small wipe tower (Bambu's FAQ).
_H2 = ("This printer is a Bambu Lab H2 series printer: it wipes the nozzle at a purge wiper on the left side and "
       "drops the purge waste into a purge chute that leads out of the back of the machine. Purge waste at the wiper "
       "and in the chute is normal and not a failure; judge the parts on the bed and their supports.")
_CREATOR5 = ("This printer is a FlashForge Creator 5 tool changer: its four tool heads park in docks on the right side "
             "of the printer, and it purges filament when it loads a head and at the start of a print, at its nozzle "
             "wiper or in the back right corner, where small tangled bundles of purge waste stay until somebody "
             "clears them. Parked heads and that purge waste are normal and not a failure; judge the parts on the bed "
             "and their supports.")
_SWAPTEK = ("This printer is a Bambu Lab tool changer (SwapTek): the PrintTools that are not printing wait in their "
            "tool rack, and at every tool change the new tool primes a little filament onto a small wipe tower beside "
            "the parts. Parked PrintTools and the wipe tower are normal and not a failure; judge the parts on the bed "
            "and their supports.")
MODEL_NOTES = {
    "u1": ("This printer is a Snapmaker U1: its four tool heads park in a row along the side of the frame, and at "
           "every head change it flushes and wipes the nozzle there. Tangled, multicoloured purge waste below and "
           "beside the parked heads, in the corner next to them, is normal and not a failure; judge the parts on the "
           "bed and their supports."),
    "h2": _H2,                                      # H2D and H2D Pro
    "h2c": _H2 + (" On the right side it keeps spare hotends in its Vortek rack; hotends parked there are normal "
                  "too."),
    "creator5": _CREATOR5,
    "creator5pro": _CREATOR5.replace("FlashForge Creator 5 tool changer", "FlashForge Creator 5 Pro tool changer"),
    "p3c": _SWAPTEK,
    "h3c": _SWAPTEK,
}
HISTORY = 60                  # image checks kept per print for its report
AI_THRESHOLD = 0.7            # confidence needed for a hit
AI_HITS = 2                   # hits in a row for an alarm
EWM_ALPHA = 2 / (12 + 1)      # smoothing as in Obico (span 12)
OBICO_HIGH = 0.78             # alarm above this smoothed score (Obico's upper threshold)
OBICO_LOW = 0.38              # the score has to fall below this again before the next alarm
WARM_UP_S = 300               # no alarm in the first five minutes of a job (purge, first layer), as Obico
FRAME_TTL = 60.0
CHECK_TIMEOUT_S = 60          # longest one image check may take, built-in or building block

# The image checks that come with AMPI: plugin id, key (the "backend" in the settings), name and class.
# The class names stay strings here, so importing this module imports no check code beyond this file.
BUILT_IN = (
    ("vision.ai", "ai", N_("AI model with image input (AI providers)"), "AiCheck"),
    ("vision.obico", "obico", N_("Obico ML API (self-hosted)"), "ObicoCheck"),
)
BUILT_IN_API = ">=1.0,<2"


def register_builtins() -> None:
    """Registers AMPI's image checks as building blocks, without running a check."""
    for plugin_id, key, name, class_name in BUILT_IN:
        plugins.REGISTRY.register_builtin(plugins.Manifest(
            id=plugin_id, kind="vision", key=key, name=name, version=__version__, api=BUILT_IN_API,
            entry=f"ampi.vision:{class_name}", builtin=True))


register_builtins()


def _display_name(plugin: "plugins.Plugin | None") -> str:
    """The name a person reads: a built-in's name is a marked source string, so it is translated here."""
    if plugin is None:
        return ""
    return tr_marked(plugin.manifest.name) if plugin.source == "builtin" else plugin.manifest.name


def _valid_result(result: object) -> bool:
    """Whether a building block's answer has one of the two result shapes (extra keys are fine)."""
    if not isinstance(result, dict):
        return False
    if "score" in result:
        return (isinstance(result["score"], (int, float)) and not isinstance(result["score"], bool)
                and isinstance(result.get("boxes"), int) and not isinstance(result.get("boxes"), bool))
    return (isinstance(result.get("visible"), bool) and isinstance(result.get("failure"), bool)
            and isinstance(result.get("confidence"), (int, float))
            and not isinstance(result.get("confidence"), bool)
            and isinstance(result.get("reason"), str))


def _plain(text: str) -> str:
    text = (text or "").strip()
    if not text:
        raise ValueError("empty answer")
    return text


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
        self._busy: set[str] = set()       # print checks; camera placement checks have their own set below
        self._camera_checks: set[str] = set()
        self.history: dict[str, list[dict]] = {}                  # per job: what the checks saw (for its report)

    @property
    def cfg(self) -> dict:
        return self.hub.config.get("vision") or {}

    def _engine(self, backend: str) -> type:
        """The class of the image check for a backend. Missing: PluginError with the translated reason; loaded but
        not a class with check: ValueError with the reason – both are the error result in check()."""
        missing = tr("No building block for the image check “{backend}”.", backend=backend)
        entry = plugins.REGISTRY.resolve("vision", backend, missing=missing)
        if not (isinstance(entry, type) and callable(getattr(entry, "check", None))):
            raise ValueError(tr("The building block “{name}” does not provide an image check.",
                                name=_display_name(plugins.REGISTRY.find("vision", backend))))
        plugin = plugins.REGISTRY.find("vision", backend)
        if plugin is not None and plugin.runtime == "inprocess" and "process" in plugin.manifest.runtime:
            from .plugin_process.kinds.vision import inprocess     # the narrow context, wherever it runs

            return inprocess(plugin, entry)
        return entry

    def problem(self) -> str:
        """Why the chosen image check cannot run at all – no building block, switched off, broken, no image check –
        or "". Not being ready (the AI check while the assistant is off) is no problem: that only pauses checks."""
        try:
            self._engine(str(self.cfg.get("backend") or "ai"))
        except Exception as exc:
            return str(exc) or type(exc).__name__
        return ""

    @property
    def active(self) -> bool:
        """Switched on, the backend resolves and its ready() is true (no ready(): ready). Never raises: tick asks
        this every few seconds, and a missing, switched-off or broken building block just means no checks."""
        cfg = self.cfg
        if not cfg.get("enabled"):
            return False
        try:
            instance = self._engine(str(cfg.get("backend") or "ai"))(self)
            ready = getattr(instance, "ready", None)
            return bool(ready()) if callable(ready) else True
        except Exception:      # the printer card shows the reason (problem()); active just stays quiet
            return False

    def tick(self, now: float | None = None) -> None:
        """Called every few seconds: starts the checks that are due."""
        cfg, now = self.cfg, now or time.time()
        active = self.active               # once per tick: it may load and ask the chosen check
        for token, (_, _, created) in list(self.frames.items()):
            if now - created > FRAME_TTL:
                self.frames.pop(token, None)
        for pid, state in list(self.hub.states.items()):
            if state.status not in ("printing", "paused"):
                self._jobs.pop(pid, None)                # job over: start fresh with the next one
            if not active or state.status != "printing" or not state.camera or pid in self._busy:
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
            backend = str(self.cfg.get("backend") or "ai")
            instance = self._engine(backend)(self)
            # Only the built-in AI check takes the print's context: building blocks keep check(data, mime)
            pending = (instance.check(data, mime, context=self.context_note(pid)) if isinstance(instance, AiCheck)
                       else instance.check(data, mime))
            result = await asyncio.wait_for(pending, CHECK_TIMEOUT_S)
            if not _valid_result(result):
                raise ValueError(tr("The image check gave no usable result."))
            result["time"], result["job"] = time.time(), uid
            if self._job_uid(pid) != uid:          # the print changed while the model was looking: too late
                result["stale"] = True
                self.status[pid] = result
                return result
            self.status[pid] = result
            if uid:
                self.history.setdefault(uid, []).append(self.assess(result))
                del self.history[uid][:-HISTORY]
            if alert and self._judge(pid, result, result["time"], uid):
                await self._alarm(pid, state, data, mime, result, uid)
            return result
        except Exception as exc:      # a failed check must never disturb the print or AMPI
            self.status[pid] = {"time": time.time(), "error": str(exc) or type(exc).__name__, "job": uid}
            log.info("Image recognition for %s failed: %s", pid, exc)
            return self.status[pid]
        finally:
            self._busy.discard(pid)
            self.hub.refresh_state(pid)            # the card shows the new result

    def context_note(self, pid: str) -> str:
        """What the image shows besides the parts, as sentences for the model (English, model-facing): what the slicer
        put on the bed, from the G-code check of the running file, and what the printer model always shows
        (MODEL_NOTES); "" when neither applies."""
        context = self.hub.print_context(pid) or {}
        things = []
        if context.get("support"):
            style = f"{context.get('support_type') or ''} {context.get('support_style') or ''}".lower()
            things.append("tree supports (thin, curved, branching columns that rise from the bed and fork under the "
                          "part)" if any(word in style for word in TREE_STYLES) else "support structures under "
                          "overhangs")
        if context.get("prime_tower"):
            things.append("a prime tower (a separate block or column beside the part)")
        notes = []
        if things:
            notes.append("The slicer settings of this print add " + " and ".join(things)
                         + ". They are expected in the image and are not a failure.")
        state = self.hub.states.get(pid)
        model_note = MODEL_NOTES.get(str(getattr(state, "model", "") or "").lower())
        if model_note:
            notes.append(model_note)
        return " ".join(notes)

    def assess(self, result: dict) -> dict:
        """A check as the printer card and the report show it: level ok / warn / off, a short text and when."""
        when = result.get("time")
        if result.get("error"):
            return {"level": "off", "text": result["error"], "time": when}
        sensitivity = float(self.cfg.get("sensitivity") or 1.0)
        if "score" in result:                          # Obico: sum of the box confidences
            warn = result["score"] * sensitivity > OBICO_HIGH
            return {"level": "warn" if warn else "ok", "text": tr("score {score:.2f}", score=result["score"]),
                    "time": when}
        if not result.get("visible", True):
            return {"level": "off", "text": result.get("reason") or tr("The image shows nothing usable."),
                    "time": when}
        hit = result.get("failure") and result.get("confidence", 0) * sensitivity >= AI_THRESHOLD
        return {"level": "warn" if hit else "ok", "text": result.get("reason") or "", "time": when}

    def card(self, pid: str) -> dict | None:
        """What the printer card shows about the image checks of the print running now (None: nothing)."""
        state = self.hub.states.get(pid)
        if not self.cfg.get("enabled") or state is None or state.status not in ACTIVE or not state.camera:
            return None
        problem = self.problem()
        if problem:              # switched on, but the chosen check cannot run at all: the card says why
            return {"level": "off", "text": problem, "time": None}
        if not self.active:
            return None
        result = self.status.get(pid)
        if not result or result.get("job") != self._job_uid(pid) or result.get("stale"):
            return {"level": "wait", "text": "", "time": None}
        return self.assess(result)

    async def look(self, pid: str, question: str = "") -> dict:
        """The assistant looks at a printer's camera: the current image, stored so the user sees it too, and what
        a model with image input says about it."""
        driver, state = self.hub.drivers.get(pid), self.hub.states.get(pid)
        if driver is None or state is None:
            raise ValueError(tr("Printer unknown or disabled."))
        if not state.camera or not state.online:
            raise ValueError(tr("{name}: no camera image.", name=state.name))
        shot = await asyncio.wait_for(driver.snapshot(), 15)
        if not shot or not shot[0]:
            raise ValueError(tr("{name}: no camera image.", name=state.name))
        data, mime = shot
        image = self.hub.store_image(pid, data, mime)
        progress = "" if state.progress is None else f", {round(state.progress * 100)} %"
        context = (f"Printer {state.name}: {state.status}{progress}"
                   + (f", file {state.filename}" if state.filename else "")
                   + (", the camera image is older (the camera was asleep)" if getattr(driver, "stale_image_time", None)
                      else ""))
        note = self.context_note(pid)
        if note:
            context += "\n" + note
        prompt = LOOK_PROMPT.format(language=LANGUAGES.get(get_language(), "English"))
        language = LANGUAGES.get(get_language(), "English")
        small = await asyncio.to_thread(for_ai, data, mime)          # the stored image keeps its size
        text, provider = await self.hub.assistant.ask_image(
            prompt, f"{context}\nQuestion: {question or '-'}\nAnswer in {language}.", small, _plain)
        return {"text": text, "image": image, "provider": provider}

    async def check_camera_image(self, pid: str, save_reference: bool = True) -> dict:
        """One placement check of a printer's camera: snapshot -> vision model -> five-area checklist. Stores
        the snapshot as the printer's reference image when every area passes and save_reference is set.
        Raises ValueError (user-readable tr() text) on any refusal. Never touches the printer."""
        driver, state = self.hub.drivers.get(pid), self.hub.states.get(pid)
        if driver is None or state is None:
            raise ValueError(tr("Printer unknown or disabled."))
        if not state.camera or not state.online:
            raise ValueError(tr("{name}: no camera image.", name=state.name))
        if pid in self._camera_checks:
            raise ValueError(tr("A check of this camera is already running."))
        self._camera_checks.add(pid)
        try:
            try:
                shot = await asyncio.wait_for(driver.snapshot(), 15)
            except TimeoutError:    # read-only snapshot: no printer command may be running
                raise ValueError(tr("{name}: no camera image.", name=state.name))
            if not shot or not shot[0]:
                raise ValueError(tr("{name}: no camera image.", name=state.name))
            data, mime = shot
            if getattr(driver, "stale_image_time", None):   # a sleeping camera's old frame proves nothing
                raise ValueError(tr("{name}: the camera image is not current.", name=state.name))
            if len(data) > camera_advisor.MAX_REFERENCE_BYTES:
                raise ValueError(tr("The camera image is too large."))
            image = self.hub.store_image(pid, data, mime)   # the assessed snapshot, shown back to the user
            # Placement only: progress/file are deliberately left out of the context.
            context = f"Printer {state.name}: {state.status}"
            language = LANGUAGES.get(get_language(), "English")
            prompt = camera_advisor.CHECK_PROMPT.format(language=language)
            small = await asyncio.to_thread(for_ai, data, mime)      # the stored image keeps its size
            try:
                answer, provider = await self.hub.assistant.ask_image(
                    prompt, f"{context}\nCheck this image. Write hints and summary in {language}.", small,
                    camera_advisor.parse_check_answer, max_tokens=600)
            except ValueError as exc:
                if str(exc) == tr("No AI provider is active. Set one up under Settings → AI."):
                    raise                       # no provider at all: ask_image's own translated error
                log.exception("No image model gave a usable camera-check answer for %s", pid)
                # with the providers' reasons: "not reachable" needs another fix than a bad answer
                raise ValueError(tr("The image model gave no usable answer ({reason}). Please try again.",
                                    reason=str(exc)))
            result = {**answer, "provider": provider, "image": image, "taken_at": time.time(),
                      "reference_saved": False, "reference_at": None}
            if answer["overall"] == "pass" and save_reference:
                saved_at = time.time()
                try:
                    camera_advisor.save_reference_image(
                        self.hub.data_dir, pid, data, mime,
                        {"provider": provider, "saved_at": saved_at, "overall": "pass"})
                except Exception:
                    log.exception("Could not save the reference image of %s", pid)
                    result["reference_note"] = tr("The reference image could not be saved.")
                else:
                    state.camera_reference_at = saved_at
                    self.hub.refresh_state(pid)
                    result["reference_saved"] = True
                    result["reference_at"] = saved_at
            return result
        finally:
            self._camera_checks.discard(pid)

    def _judge(self, pid: str, result: dict, now: float, uid: str = "") -> bool:
        backend = str(self.cfg.get("backend") or "ai")
        job = self._jobs.get(pid)
        # A new print, or another engine than the one the last judgement used: hits and warm-up start from scratch,
        # so a score-shaped and an AI-shaped result never mix in one job.
        if job is None or job.get("uid", "") != uid or job.get("backend", backend) != backend:
            job = self._jobs[pid] = {"uid": uid, "backend": backend, "since": now, "hits": 0, "ewm": 0.0,
                                     "alerted": False}
        else:
            job["backend"] = backend       # an entry from older code now remembers which engine judged it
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

    def frame(self, token: str) -> tuple[bytes, str] | None:
        """The image behind a one-time address (only while its check runs)."""
        entry = self.frames.get(token)
        if entry is None or time.time() - entry[2] > FRAME_TTL:
            return None
        return entry[0], entry[1]


class AiCheck:
    """The AI image check: a vision-capable model of the configured AI providers looks at the image."""

    def __init__(self, vision: Vision):
        self.vision = vision

    def ready(self) -> bool:
        """Only runs while the assistant is on and has an active provider that answers."""
        return self.vision.hub.assistant.ready

    async def check(self, data: bytes, mime: str, context: str = "") -> dict:
        """context: what the image shows besides the parts (Vision.context_note), so the model expects it."""
        prompt = PROMPT.format(language=LANGUAGES.get(get_language(), "English")) + (f" {context}" if context else "")
        language = LANGUAGES.get(get_language(), "English")
        small = await asyncio.to_thread(for_ai, data, mime)          # an alarm stores the full image
        answer, provider = await self.vision.hub.assistant.ask_image(
            prompt, f"Check this image. Write the reason in {language}.", small, parse_answer)
        return {**answer, "provider": provider}


class ObicoCheck:
    """The Obico image check: a self-hosted Obico ML API fetches the frame from AMPI and returns boxes."""

    def __init__(self, vision: Vision):
        self.vision = vision

    async def check(self, data: bytes, mime: str) -> dict:
        cfg = self.vision.cfg
        if not cfg.get("obico_url") or not cfg.get("frame_url"):
            raise ValueError(tr("Enter the address of the Obico ML API and the address under which it reaches "
                                "AMPI."))
        token = secrets.token_urlsafe(24)
        self.vision.frames[token] = (data, mime, time.time())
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
            self.vision.frames.pop(token, None)
        detections = [d for d in (body or {}).get("detections") or [] if isinstance(d, list) and len(d) >= 2]
        score = sum(float(d[1]) for d in detections)
        return {"score": round(score, 3), "boxes": len(detections)}
