"""Placement check for a printer's camera: the model-facing prompt, parsing of its JSON answer and the
reference image stored after a full pass. Pure and hub-free, so it unit-tests on its own (like
``parse_answer`` in vision.py). The orchestrator is ``Vision.check_camera_image``."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path

log = logging.getLogger(__name__)

AREAS = ("bed", "nozzle", "sharpness", "lighting", "background")   # checklist keys, display order
MAX_REFERENCE_BYTES = 4_000_000    # = MAX_FRAME in ampi/printers/base.py; larger snapshots are refused
MAX_HINT = 160                     # per-area hint, characters
MAX_SUMMARY = 200
STATUSES = ("pass", "warn", "fail")

# Model-facing, therefore English; hints and summary come back in the AMPI language. The JSON example is
# brace-doubled, so .format() only substitutes {language} (same construction as vision.PROMPT).
CHECK_PROMPT = (
    "You check whether a camera is well placed to watch a 3D printer. The image shows the printer bed, the "
    "print head and usually the frame; the printer may be parked and idle or printing. Judge only the placement "
    "of the camera, not the print itself.\n"
    "Check five things:\n"
    "- bed: the whole build plate is inside the image, not clipped at any edge.\n"
    "- nozzle: the nozzle and print head are visible and the head does not hide the bed or the print area "
    "(judge at the parked position if the head is parked).\n"
    "- sharpness: the bed and print area are in focus (an autofocus that hunted on the moving head counts as "
    "not sharp).\n"
    "- lighting: the print area is lit from the camera's side, evenly, with no glare on the plate and no "
    "backlight (bright background, dark print area).\n"
    "- background: nothing distracting or confusing outside the bed (loose cables, scrap, reflections of the "
    "head on glass or PEI).\n"
    "For every area that is not \"pass\", give one concrete physical hint: what the user should move, and roughly "
    "how much (for example \"move the camera about 10 cm higher and tilt it further down\", \"add a lamp on the "
    "camera side\", \"turn the focus ring until the bed edge is sharp\").\n"
    "Answer only with this JSON and nothing else: "
    '{{"visible": true|false, "areas": {{"bed": {{"status": "pass|warn|fail", "hint": "..."}}, '
    '"nozzle": {{"status": "pass|warn|fail", "hint": "..."}}, '
    '"sharpness": {{"status": "pass|warn|fail", "hint": "..."}}, '
    '"lighting": {{"status": "pass|warn|fail", "hint": "..."}}, '
    '"background": {{"status": "pass|warn|fail", "hint": "..."}}}}, "summary": "one sentence in {language}"}}. '
    "visible = false if the image is too dark or does not show the printer at all; then put every area on "
    "\"fail\" with the hint replaced by what is missing (for example light). Write hints and summary in "
    "{language}, even though these instructions are in English."
)


MAX_ANSWER_CHARS = 20_000


def parse_check_answer(text: str) -> dict:
    """The placement verdict in a model answer, coerced like ``parse_answer``: unknown keys dropped, bad or
    missing statuses become "warn", a pass carries no hint, and ``overall`` is recomputed server-side (the
    model's own overall, if any, is ignored). No JSON object -> ValueError, so ask_image tries the next
    provider. ``visible`` must be an actual bool: a missing or string value fails closed, never a pass."""
    text = text or ""
    if len(text) > MAX_ANSWER_CHARS:
        raise ValueError("answer too long")
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON in the answer")
    depth = peak = 0
    in_string = escaped = False
    for ch in text[start:]:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch in "[{":
            depth += 1
            peak = max(peak, depth)
        elif ch in "]}":
            depth -= 1
            if depth == 0:
                break          # end of the first object: trailing text must not defeat its recovery
    if peak > 50:
        raise ValueError("answer nested too deeply")
    try:
        data, _end = json.JSONDecoder().raw_decode(text[start:])
    except (ValueError, RecursionError) as exc:
        raise ValueError("invalid JSON in the answer") from exc
    if not isinstance(data, dict):
        raise ValueError("no JSON object in the answer")
    if not isinstance(data.get("visible"), bool):
        raise ValueError("missing or invalid visible flag")
    raw_areas = data.get("areas") if isinstance(data.get("areas"), dict) else {}
    areas = {}
    for key in AREAS:
        entry = raw_areas.get(key) if isinstance(raw_areas.get(key), dict) else {}
        status = str(entry.get("status") or "").strip().lower()
        if status not in STATUSES:
            status = "warn"                     # missing or unknown: no verdict passed, not silently passed
        hint = "" if status == "pass" else str(entry.get("hint") or "").strip()[:MAX_HINT]
        areas[key] = {"status": status, "hint": hint}
    visible = data["visible"]   # checked above: an actual bool, never coerced from a string
    overall = "pass" if visible and all(a["status"] == "pass" for a in areas.values()) else "fail"
    return {"overall": overall, "visible": visible, "areas": areas,
            "summary": str(data.get("summary") or "").strip()[:MAX_SUMMARY]}


def _sanitised(pid: str) -> str:
    pid = str(pid or "")
    clean = re.sub(r"[^A-Za-z0-9._-]", "_", pid)[:48]
    if clean in ("", ".", ".."):
        raise ValueError("invalid printer id")
    digest = hashlib.sha256(pid.encode("utf-8", "surrogatepass")).hexdigest()[:16]
    return f"{clean}-{digest}"


def reference_path(data_dir: Path, printer_id: str, suffix: str = ".jpg") -> Path:
    """The reference image of a printer: data_dir/camera-references/<id><suffix>. Printer ids are generated by
    AMPI, but the path builder does not trust that."""
    if suffix not in (".jpg", ".png"):
        raise ValueError("invalid image suffix")
    return Path(data_dir) / "camera-references" / f"{_sanitised(printer_id)}{suffix}"


def reference_info(data_dir: Path, printer_id: str) -> dict | None:
    """The sidecar of a printer's reference image, or None when there is none or it is unreadable. The
    sidecar is canonical: it names the image suffix, so a format switch cannot serve a stale file."""
    try:
        image = reference_path(data_dir, printer_id, ".jpg")
    except ValueError:
        return None
    try:
        info = json.loads(image.with_suffix(".json").read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(info, dict):
        return None
    suffix = info.get("suffix") or (".png" if "png" in str(info.get("mime") or "") else ".jpg")
    if suffix not in (".jpg", ".png"):
        return None
    canonical = reference_path(data_dir, printer_id, suffix)
    gen_name = str(info.get("file") or "")
    gen_hash = str(info.get("sha256") or "")
    if gen_name and Path(gen_name).name == gen_name and gen_hash:
        # Generation sidecars (crash consistency): the sidecar is the commit pointer. Usable when the
        # generation file it names exists, or when the canonical file already carries the same bytes.
        gen = canonical.with_name(gen_name)
        if canonical.is_file() and hashlib.sha256(canonical.read_bytes()).hexdigest() == gen_hash:
            return {**info, "suffix": suffix}
        if gen.is_file() and gen.suffix == suffix:
            return {**info, "suffix": suffix}
        return None
    if not canonical.is_file():
        return None
    return {**info, "suffix": suffix}


def reference_file(data_dir: Path, printer_id: str) -> Path | None:
    """The current reference image file, as named by its sidecar, or None. After a crash between the
    sidecar commit and the canonical copy, the generation file named by the sidecar holds the bytes
    that belong to its metadata, so it is served instead of the stale canonical file."""
    info = reference_info(data_dir, printer_id)
    if not info:
        return None
    canonical = reference_path(data_dir, printer_id, info["suffix"])
    gen_name, gen_hash = str(info.get("file") or ""), str(info.get("sha256") or "")
    if gen_name and Path(gen_name).name == gen_name and gen_hash:
        if canonical.is_file() and hashlib.sha256(canonical.read_bytes()).hexdigest() == gen_hash:
            return canonical
        gen = canonical.with_name(gen_name)
        return gen if gen.is_file() else None
    return canonical


def _write_atomic(path: Path, body: bytes) -> None:
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", suffix=".tmp",
                                         delete=False) as handle:
            tmp = Path(handle.name)
            handle.write(body)
        os.replace(tmp, path)
        tmp = None
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def save_reference_image(data_dir: Path, printer_id: str, body: bytes, mime: str, meta: dict) -> Path:
    """Stores the reference image and its sidecar (same stem + .json) and keeps the replaced image as
    ``<stem>.previous<suffix>`` (one generation, so a replacement can be undone).

    Crash consistency: the new image is first written to an immutable generation file
    (``<stem>.gen-<hash><suffix>``); the sidecar naming that file (and its SHA-256) is then replaced
    atomically as the commit point. A crash before the commit leaves the old sidecar pointing at the old
    generation, a crash after it at the new generation - image and metadata never mix generations.
    Only then are the previous-generation copy and the canonical ``<stem><suffix>`` file updated, and the
    generation files removed (the canonical file then carries the committed bytes). If any step raises,
    every file (current pair, both previous suffixes) is restored from backups taken up front.
    Returns the canonical image path."""
    suffix = ".png" if "png" in (mime or "") else ".jpg"
    path = reference_path(data_dir, printer_id, suffix)
    other = reference_path(data_dir, printer_id, ".png" if suffix == ".jpg" else ".jpg")
    path.parent.mkdir(parents=True, exist_ok=True)
    sidecar_path = path.with_suffix(".json")

    def _backup(target: Path):
        return target.read_bytes() if target.is_file() else None

    def _restore(target: Path, data) -> None:
        if data is None:
            target.unlink(missing_ok=True)
        else:
            _write_atomic(target, data)

    old_info = reference_info(data_dir, printer_id)
    old_file = reference_file(data_dir, printer_id) if old_info else None
    old_body = old_file.read_bytes() if old_file is not None else None
    old_sidecar = _backup(sidecar_path)
    old_gen_name = str(old_info.get("file") or "") if old_info else ""
    old_gen = path.with_name(old_gen_name) if old_gen_name and Path(old_gen_name).name == old_gen_name else None
    path_backup, other_backup = _backup(path), _backup(other)
    previous_paths = {sfx: path.with_name(path.stem + ".previous" + sfx) for sfx in (".jpg", ".png")}
    previous_backup = {sfx: _backup(target) for sfx, target in previous_paths.items()}
    old_suffix = old_info["suffix"] if old_info else suffix
    previous = previous_paths[old_suffix] if old_info else None
    alt_previous = previous_paths[".png" if old_suffix == ".jpg" else ".jpg"]
    digest = hashlib.sha256(body).hexdigest()
    gen_name = f"{path.stem}.gen-{digest[:16]}{suffix}"
    gen = path.with_name(gen_name)
    sidecar = {
        "printer_id": str(printer_id),
        "saved_at": float(meta.get("saved_at") or time.time()),
        "provider": str(meta.get("provider") or ""),
        "overall": str(meta.get("overall") or "pass"),
        "mime": str(mime or ("image/png" if suffix == ".png" else "image/jpeg")),
        "bytes": len(body),
        "suffix": suffix,
        "file": gen_name,
        "sha256": digest,
    }
    try:
        _write_atomic(gen, body)                                       # immutable generation image
        _write_atomic(sidecar_path, json.dumps(sidecar).encode("utf-8"))   # atomic commit point
        if old_body is not None and previous is not None:
            _write_atomic(previous, old_body)
        _write_atomic(path, body)                                      # canonical copy of the committed bytes
        other.unlink(missing_ok=True)                                  # alternate-suffix current image
        alt_previous.unlink(missing_ok=True)                           # exactly one previous generation
        for stray in path.parent.glob(path.stem + ".gen-*"):           # generations are transient once committed
            stray.unlink(missing_ok=True)
    except Exception:
        try:                                # roll back every touched file to its pre-save state
            if old_gen is not None:
                _restore(old_gen, old_body)
            if gen != old_gen:
                gen.unlink(missing_ok=True)
            _restore(path, path_backup)
            _restore(other, other_backup)
            for sfx, target in previous_paths.items():
                _restore(target, previous_backup[sfx])
            _restore(sidecar_path, old_sidecar)
        except Exception:
            log.exception("Could not restore the previous reference image of %s", printer_id)
        raise
    return path

def mount_search_term(state) -> str:
    """The search term for finding a camera mount: "<name> camera mount", from the user-visible name first,
    else the model code; "" when neither exists. The web UI builds the same term from the same fields."""
    base = str(getattr(state, "name", "") or getattr(state, "model", "") or "").strip()
    return f"{base} camera mount" if base else ""
