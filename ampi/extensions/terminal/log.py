"""Per-printer ring log for the manual G-code terminal (ADR-0010 §4, step 3).

One ``TerminalLog`` per driver instance holds the most recent terminal entries
(sent lines, received lines and system notes) in a bounded deque.  Every entry
carries a monotonic ``seq`` that keeps counting when old entries are evicted,
so a browser can detect gaps by seq and refetch with ``since()``.

This module is pure (no I/O, no clock, no hub/web/driver imports): callers
hand it already-classified material and the timestamp, and it only stores
what it is given.  That contract is deliberate for finding S11: the raw text of a refused
credential or shell line must never reach this log (or ``terminal_sents``, or a
backup).  ``append()`` therefore scrubs a sent line that still carries a
refused shell/credential token down to its reason key, and ``append_refused()``
is the explicit API the hub uses for a refusal: it records the reason key as a
``system`` entry and takes no line text at all, so there is nothing raw to
store by mistake.

Appends happen on the event loop for all families (the Marlin reader thread
only queues), so no lock is needed; do not call ``append()`` from a worker
thread.
"""

from __future__ import annotations

import re
import secrets
import unicodedata
from collections import deque
from dataclasses import dataclass

#: Entries kept per printer (ADR-0010 §4).  Covers an ``M43`` dump (112 lines)
#: and an ``M503`` (~25 lines) many times over; memory stays trivial.
DEFAULT_CAPACITY = 2000

#: Stored text is cut to this many characters: a hostile firmware line must
#: not blow up the page, and the reply lists use the same cleaned text.
MAX_TEXT_LENGTH = 500

DIRECTIONS = ("sent", "received", "system")

#: ``unattributed`` marks lines whose owner cannot be proven (ambiguous
#: Klipper/RRF-standalone lines, D6/D9) instead of silently assigning them.
SOURCES = ("manual", "ampi-poll", "autoreport", "firmware-event", "system", "unattributed")

#: Sources hidden by ``recent(..., include_ampi=False)`` (SPEC-driver §5.2).
AMPI_SOURCES = ("ampi-poll", "autoreport")

#: Commands the safety classifier refuses in every state (S11). A sent line that carries one anywhere
#: (after a line number, as a second or glued command, even inside M118 text) is a caller bug: the
#: log keeps only the reason key, never the raw line. Leading zeros are canonical (M0587); a longer
#: code number (M5879, M280) is another command. Received firmware text is never rewritten.
_REFUSED_PATTERNS = (
    (re.compile(r"(?<![A-Z_])RUN_SHELL_COMMAND(?![A-Z0-9_])"), "safety.shell_refused"),
    (re.compile(r"(?<![A-Z_])M0*587(?![\d.])"), "safety.credentials_refused"),
    (re.compile(r"(?<![A-Z_])M0*28(?![\d.])"), "safety.card_write_stream"),
)

TRUNCATION_TEXT = "truncated"


def clean_text(text: object, limit: int = MAX_TEXT_LENGTH) -> str:
    """One log line as text: trailing CR/LF stripped (SPEC-driver §5.1), interior
    CR/LF and other control characters become a space (they would let one entry
    pose as several lines or inject escapes into the page), everything else kept
    verbatim, cut to ``limit``."""
    raw = ("" if text is None else str(text)).rstrip("\r\n")
    cleaned = "".join(
        " " if ch in "\r\n" or (ch != "\t" and unicodedata.category(ch) == "Cc") else ch
        for ch in raw
    )
    return cleaned[: max(0, limit)]


def _refused_reason(text: str) -> str:
    """Reason key for a sent line that carries a command refused in every state anywhere in it
    (also glued, e.g. ``M587P"…"`` or ``M105M28``), else ``""``."""
    upper = text.upper()
    for pattern, reason in _REFUSED_PATTERNS:
        if pattern.search(upper):
            return reason
    return ""


@dataclass(frozen=True)
class TerminalEntry:
    """One terminal log line (ADR 0010 §1, the single definition). Drivers never import it: they
    hand the raw fields to their sink (ADR 0011). Primitives only, so ``dataclasses.asdict()`` and
    ``to_dict()`` both cross the plugin/JSON boundary unchanged. Ambiguous Klipper/RRF-standalone
    lines use source "unattributed" (D6/D9)."""

    seq: int
    time: float
    direction: str  # "sent" | "received" | "system"
    text: str
    source: str  # one of SOURCES
    command_id: str = ""

    def __post_init__(self) -> None:
        if self.direction not in DIRECTIONS:
            raise ValueError(f"direction must be one of {DIRECTIONS}")
        if self.source not in SOURCES:
            raise ValueError(f"source must be one of {SOURCES}")

    def to_dict(self) -> dict:
        return {
            "seq": self.seq,
            "time": self.time,
            "direction": self.direction,
            "text": self.text,
            "source": self.source,
            "command_id": self.command_id,
        }


class TerminalLog:
    """Bounded per-printer ring of :class:`TerminalEntry` with monotonic seq."""

    def __init__(self, capacity: int = DEFAULT_CAPACITY):
        if capacity < 1:
            raise ValueError("capacity must be at least 1")
        #: Identity of this log instance: a restart builds a new log whose seqs start at 1
        #: again, so the page tells the logs apart by epoch, not by seq alone.
        self.epoch = secrets.token_hex(8)
        self.capacity = capacity
        self._entries: deque[TerminalEntry] = deque(maxlen=capacity)
        self._seq = 0

    # --- appending -----------------------------------------------------

    def append(self, direction: str, text: object, source: str, command_id: str = "",
               *, time: float = 0.0) -> TerminalEntry:
        """Store one already-classified line and return its entry.

        ``text`` is cleaned (see :func:`clean_text`).  A *sent* line whose leading
        command is a refused shell/credential/card-stream command is never stored
        raw (S11): only its ``safety.…`` reason key is kept, as hub-handed
        ``system`` material.  Callers must still prefer :meth:`append_refused`
        for a refusal known at classification time.
        """
        if direction not in DIRECTIONS:
            raise ValueError(f"unknown terminal direction: {direction!r}")
        if source not in SOURCES:
            raise ValueError(f"unknown terminal source: {source!r}")
        cleaned = clean_text(text)
        reason = _refused_reason(cleaned) if direction == "sent" else ""
        if reason:
            direction, cleaned, source = "system", reason, "system"
        stamp = float(time)  # before seq += 1: a bad stamp must not burn a seq
        self._seq += 1
        entry = TerminalEntry(seq=self._seq, time=stamp, direction=direction,
                              text=cleaned, source=source,
                              command_id="" if command_id is None else str(command_id))
        self._entries.append(entry)
        return entry

    def append_system(self, text: object, command_id: str = "", *, time: float = 0.0) -> TerminalEntry:
        """Store a ``system``/``system`` note (outcome wording, never a raw refused line)."""
        return self.append("system", text, "system", command_id, time=time)

    def append_refused(self, reason_key: str, command_id: str = "", *, time: float = 0.0) -> TerminalEntry:
        """Record a refusal by reason key only (S11) — this API takes no line text,
        so a refused credential/shell line cannot end up in the ring log raw."""
        return self.append_system(reason_key, command_id, time=time)

    def append_truncation(self, command_id: str = "", *, detail: str = "", time: float = 0.0) -> TerminalEntry:
        """Record that a reply/buffer hit its line or byte cap (D15) as a ``system`` entry."""
        text = TRUNCATION_TEXT if not detail else f"{TRUNCATION_TEXT}: {clean_text(detail)}"
        return self.append_system(text, command_id, time=time)

    # Aliases kept short for driver call sites that narrate a cap being hit.
    note_truncation = append_truncation

    # --- reading -------------------------------------------------------

    def since(self, seq: int, limit: int = DEFAULT_CAPACITY) -> list[TerminalEntry]:
        """Entries with ``seq`` greater than the given one, oldest first, at most ``limit``.

        Entries evicted before the caller caught up are simply absent; the seq
        gap tells the caller to refetch from the start of what remains.
        """
        if limit <= 0:
            return []
        out: list[TerminalEntry] = []
        for entry in self._entries:
            if entry.seq > seq:
                out.append(entry)
                if len(out) >= limit:
                    break
        return out

    def recent(self, limit: int = DEFAULT_CAPACITY, *, include_ampi: bool = True) -> list[TerminalEntry]:
        """The most recent ``limit`` entries, oldest first.

        With ``include_ampi=False`` AMPI's own polls/autoreports are filtered
        out *before* the limit, so the caller still gets ``limit`` visible lines.
        """
        if limit <= 0:
            return []
        entries = [e for e in self._entries if include_ampi or e.source not in AMPI_SOURCES]
        return entries[-limit:]

    @property
    def entries(self) -> list[TerminalEntry]:
        """Snapshot of the entries still held, oldest first."""
        return list(self._entries)

    def __len__(self) -> int:
        return len(self._entries)

    def __iter__(self):
        return iter(list(self._entries))

    @property
    def last_seq(self) -> int:
        """Seq of the most recent append (0 when nothing was ever appended)."""
        return self._seq

    @property
    def first_seq(self) -> int:
        """Seq of the oldest entry still held (0 when the ring is empty)."""
        return self._entries[0].seq if self._entries else 0
