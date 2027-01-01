"""The AI's terminal suggestion (ADR 0010 section 6): a read-only tool that never sends.

The handler validates one proposed line, classifies it with the very capabilities the terminal
badge uses and hands back the normalised line plus a chat card. Nothing here reaches
``send_terminal``, a driver or a hub action: the user presses Send in the terminal, and every
rule applies again at that moment. Refused lines are answered with their reason only, so a
refused credential line is never echoed back to the model.
"""

from __future__ import annotations

import unicodedata
from typing import Any

from ...discovery import clean
from ...i18n import tr
from ..host import AssistantTool
from .safety import CARD_WRITE_STREAM, CREDENTIALS_REFUSED, SHELL_REFUSED
from .texts import reason_text

# The card contract counts characters the way the page's JavaScript .length does: UTF-16 code
# units, so an astral character counts two. Both caps below are in those units.
MAX_LINE_CHARS = 200
MAX_EXPLANATION_CHARS = 300
MAX_PER_ANSWER = 3

# Classes a suggestion must never propose, whatever the printer's current state: credentials and
# shell commands are refused always, card file commands (writing a file streams it whole) and a
# firmware restart or a persistent configuration write belong to a human at the terminal.
_BANNED_KLASSES = frozenset({"credentials_refused", "shell_command", "sd_file", "firmware_restart",
                             "persistent_write"})
# Reasons that mark a stored-settings, firmware, emulation or configuration write even when the
# class alone would pass (G29 storing its mesh, M555 changing the emulation, loading the stored
# settings with M501, a valueless write). The generic firmware_restart_*/persistent_write_* reasons
# need no entry here: their classes are already banned above.
_BANNED_REASONS = frozenset({CREDENTIALS_REFUSED, SHELL_REFUSED, CARD_WRITE_STREAM,
                             "safety.g29_stores_settings", "safety.emulation_change",
                             "safety.m501_loads_stored", "safety.m501_no_stored_settings",
                             "safety.m501_unknown_settings", "safety.rrf_m501_file",
                             "safety.m999_restart", "safety.valueless_write"})

_LINE_BREAKS = frozenset({"\u0085", "\u2028", "\u2029"})


def _utf16_units(text: str) -> int:
    """Length in UTF-16 code units, the metric the page's JavaScript .length counts."""
    return len(text.encode("utf-16-le")) // 2


def _truncate_utf16(text: str, limit: int) -> str:
    """Cut to at most `limit` UTF-16 code units, never splitting a surrogate pair."""
    units, out = 0, []
    for ch in text:
        width = 2 if ord(ch) > 0xFFFF else 1
        if units + width > limit:
            break
        units += width
        out.append(ch)
    return "".join(out)


def _has_bad_character(text: str) -> bool:
    """Line breaks and control characters (CR/LF/NUL included) would let one suggestion smuggle
    in more than the single proposed line."""
    return any(ch in _LINE_BREAKS or unicodedata.category(ch)[0] == "C" for ch in text)


def _error(text: str) -> dict:
    return {"error": text}


class TerminalSuggester:
    """Builds the ``terminal_suggest_command`` tool for one run of the extension."""

    def __init__(self, extension: Any) -> None:
        self._extension = extension
        self._direct = 0          # successes since the current card list began (see _already_shown)
        self._cards_list: list | None = None   # the list itself, kept alive: its id cannot be reused

    # --- the per-answer budget ------------------------------------------------------------------

    def _already_shown(self) -> int:
        """Suggestions already shown in the current answer. The assistant keeps the turn's cards
        on its own per-answer state and replaces that list when a turn starts, so counting the
        terminal cards in the current list object bounds one answer. The list is compared by
        identity and kept referenced here, so a freed list's id can never be mistaken for the
        current one; an in-place clear() would keep the count (fail-closed, never over the cap).
        Calls outside a turn fall back to this instance's count."""
        hub = getattr(self._extension.ctx, "hub", None)
        assistant = getattr(hub, "assistant", None)
        cards = getattr(assistant, "_cards", None)
        if isinstance(cards, list):
            if cards is not self._cards_list:
                self._cards_list = cards        # a new answer began: its card list was replaced
                self._direct = 0
            shown = sum(1 for card in cards
                        if isinstance(card, dict) and card.get("key") == "terminal")
            return max(shown, self._direct)
        return self._direct

    def _note_shown(self) -> None:
        self._direct += 1         # inside a turn the assistant appends the card itself; the max() in
        # _already_shown keeps the two counts from adding up

    # --- the tool -------------------------------------------------------------------------------

    def tool(self) -> AssistantTool:
        return AssistantTool(
            name="terminal_suggest_command",
            # model-facing like the core tools: English in every language
            description=(
                "Suggests one G-code line for the manual terminal of a printer and shows it to the "
                "user as a card. This never sends anything: the user must press Send in the terminal, "
                "and every safety rule applies again at send time. Suggest at most one line, never a "
                "shell command, Wi-Fi credentials, a card write or a firmware or configuration write."),
            parameters={
                "type": "object",
                "properties": {
                    "printer_id": {"type": "string",
                                   "description": "ID of the printer, exactly as listed for the assistant"},
                    "line": {"type": "string",
                             "description": "The single suggested G-code line, at most 200 characters, "
                                            "without line breaks"},
                    "explanation": {"type": "string",
                                    "description": "A short explanation for the user, at most 300 characters"},
                },
                "required": ["printer_id", "line", "explanation"],
            },
            handler=self.suggest,
        )

    def suggest(self, args: Any) -> dict:
        """Validate and classify one proposed line; on success return it with its chat card."""
        if not isinstance(args, dict):
            return _error(tr("printer_id, line and explanation must be given as texts."))
        printer_id, line, explanation = args.get("printer_id"), args.get("line"), args.get("explanation")
        if not all(isinstance(value, str) for value in (printer_id, line, explanation)):
            return _error(tr("printer_id, line and explanation must be given as texts."))
        printer_id = printer_id.strip()
        service = getattr(self._extension, "service", None)
        if service is None or not printer_id:
            return _error(reason_text("terminal.unavailable"))
        if not service.terminal_descriptor(printer_id).get("available"):
            return _error(reason_text("terminal.unavailable"))
        if not line.strip():
            return _error(tr("The line is empty."))
        if _utf16_units(line) > MAX_LINE_CHARS:
            return _error(tr("The line is longer than 200 characters."))
        if _has_bad_character(line):
            return _error(tr("The line contains a line break or a control character."))

        verdict = service.classify_terminal(printer_id, line)
        # Error texts get no reason params: a template must never be able to echo the refused
        # line (or parts of it) back to the model, whatever placeholders it may gain later.
        if verdict.klass in _BANNED_KLASSES or verdict.reason_key in _BANNED_REASONS:
            return _error(reason_text(verdict.reason_key))
        if len(verdict.normalised_lines) > 1:
            return _error(tr("Only one command can be suggested at a time."))
        if not verdict.normalised_lines:
            # A comment-only line, or a refusal the current state produces: answer with the
            # classifier's reason, never with the proposed line itself.
            return _error(reason_text(verdict.reason_key)
                          if verdict.level == "refuse" else tr("The line contains no command."))
        if self._already_shown() >= MAX_PER_ANSWER:
            return _error(tr("At most three terminal suggestions can be shown in one answer."))

        normalised = verdict.normalised_lines[0]
        if _utf16_units(normalised) > MAX_LINE_CHARS:
            # never hand the card a cut line that was never classified
            return _error(tr("The line is longer than 200 characters."))
        cleaned = _truncate_utf16(clean(explanation, MAX_EXPLANATION_CHARS), MAX_EXPLANATION_CHARS)
        self._note_shown()
        return {
            "ok": True,
            "printer_id": printer_id,
            "line": normalised,
            "explanation": cleaned,
            "level": verdict.level,
            "klass": verdict.klass,
            "card": {
                "printer_id": printer_id,
                "printer_name": self._printer_name(printer_id),
                "line": normalised,
                "explanation": cleaned,
            },
        }

    def _printer_name(self, printer_id: str) -> str:
        """The configured name of the printer, falling back to its live state and then its id."""
        hub = getattr(self._extension.ctx, "hub", None)
        name = ""
        config = getattr(hub, "config", None)
        printer_of = getattr(config, "printer", None)
        if callable(printer_of):
            try:
                name = str((printer_of(printer_id) or {}).get("name") or "")
            except Exception:
                name = ""
        if not name:
            state = (getattr(hub, "states", None) or {}).get(printer_id)
            name = str(getattr(state, "name", "") or "")
        return clean(name or printer_id)
