"""Spoken texts: durations, color names, units and markdown cleanup; German numbers as words.

The function names (dauer, farbname, sprechtext, zahl_wort …) are kept from the German original.
"""

from __future__ import annotations

import re

from .i18n import N_, get_language, tr, tr_marked

_EINER = ["null", "eins", "zwei", "drei", "vier", "fünf", "sechs", "sieben", "acht", "neun", "zehn", "elf",
          "zwölf", "dreizehn", "vierzehn", "fünfzehn", "sechzehn", "siebzehn", "achtzehn", "neunzehn"]
_ZEHNER = ["", "", "zwanzig", "dreißig", "vierzig", "fünfzig", "sechzig", "siebzig", "achtzig", "neunzig"]


def _unter_100(n: int) -> str:
    if n < 20:
        return _EINER[n]
    zehner, einer = divmod(n, 10)
    if einer == 0:
        return _ZEHNER[zehner]
    vorne = "ein" if einer == 1 else _EINER[einer]
    return f"{vorne}und{_ZEHNER[zehner]}"


def _unter_1000(n: int) -> str:
    hundert, rest = divmod(n, 100)
    text = ""
    if hundert:
        text = ("ein" if hundert == 1 else _EINER[hundert]) + "hundert"
    if rest:
        text += _unter_100(rest)
    return text or "null"


def zahl_wort(n: int) -> str:
    """Integer as a German number word (up to 999 999, digits above)."""
    if n < 0:
        return "minus " + zahl_wort(-n)
    if n < 1000:
        return _unter_1000(n)
    if n < 1_000_000:
        tausend, rest = divmod(n, 1000)
        vorne = "ein" if tausend == 1 else _unter_1000(tausend)
        return vorne + "tausend" + (_unter_1000(rest) if rest else "")
    return str(n)


def dauer(seconds: float | None) -> str:
    """Duration in words, e.g. "1 hour 20 minutes"; digits may be spelled out later (German)."""
    if seconds is None:
        return tr("unknown")
    minutes = int(round(max(0.0, seconds) / 60))
    if minutes < 1:
        return tr("less than a minute") if seconds > 0 else tr("{n} minutes", n=0)
    h, m = divmod(minutes, 60)
    parts = []
    if h:
        parts.append(tr("{n} hour", n=h) if h == 1 else tr("{n} hours", n=h))
    if m:
        parts.append(tr("{n} minute", n=m) if m == 1 else tr("{n} minutes", n=m))
    return " ".join(parts)


COLOR_NAMES = {
    "black": N_("Black"), "white": N_("White"), "light gray": N_("Light gray"), "gray": N_("Gray"),
    "dark gray": N_("Dark gray"), "red": N_("Red"), "brown": N_("Brown"), "orange": N_("Orange"),
    "yellow": N_("Yellow"), "green": N_("Green"), "turquoise": N_("Turquoise"), "blue": N_("Blue"),
    "purple": N_("Purple"), "pink": N_("Pink"),
    "light red": N_("Light red"), "light green": N_("Light green"), "light blue": N_("Light blue"),
    "light yellow": N_("Light yellow"),
    "dark red": N_("Dark red"), "dark green": N_("Dark green"), "dark blue": N_("Dark blue"),
    "dark purple": N_("Dark purple"),
}


def farbname(hex_color: str) -> str:
    """Rough color name for a hex value (#RRGGBB), so colors can be read out."""
    key = _color_key(hex_color)
    return tr_marked(COLOR_NAMES[key]) if key else ""


def _color_key(hex_color: str) -> str:
    text = (hex_color or "").lstrip("#")
    if len(text) < 6:
        return ""
    try:
        r, g, b = (int(text[i:i + 2], 16) / 255 for i in (0, 2, 4))
    except ValueError:
        return ""
    hi, lo = max(r, g, b), min(r, g, b)
    light = (hi + lo) / 2
    sat = 0.0 if hi == lo else (hi - lo) / (1 - abs(2 * light - 1))
    if light < 0.12:
        return "black"
    if sat < 0.18:
        return "white" if light > 0.88 else "light gray" if light > 0.65 else "dark gray" if light < 0.35 else "gray"
    d = hi - lo
    if hi == r:
        hue = (60 * ((g - b) / d)) % 360
    elif hi == g:
        hue = 60 * ((b - r) / d) + 120
    else:
        hue = 60 * ((r - g) / d) + 240
    if hue < 15 or hue >= 345:
        name = "red"
    elif hue < 40:
        name = "brown" if light < 0.35 else "orange"
    elif hue < 68:
        name = "yellow"
    elif hue < 165:
        name = "green"
    elif hue < 195:
        name = "turquoise"
    elif hue < 255:
        name = "blue"
    elif hue < 290:
        name = "purple"
    else:
        name = "pink"
    if name in ("red", "green", "blue", "yellow") and light > 0.75:
        return "light " + name
    if name in ("red", "green", "blue", "purple") and light < 0.28:
        return "dark " + name
    return name


def dauer_kurz(seconds: float | None) -> str:
    if seconds is None:
        return "–"
    minutes = int(round(max(0.0, seconds) / 60))
    h, m = divmod(minutes, 60)
    return f"{h} h {m:02d} min" if h else f"{m} min"


_MARKDOWN = [
    (re.compile(r"```.*?```", re.S), " "),
    (re.compile(r"`([^`]*)`"), r"\1"),
    (re.compile(r"\*\*([^*]+)\*\*"), r"\1"),
    (re.compile(r"__([^_]+)__"), r"\1"),
    (re.compile(r"(?<!\w)\*([^*\n]+)\*(?!\w)"), r"\1"),
    (re.compile(r"\[([^\][]+)\]\([^)]+\)"), r"\1"),      # no [ inside: a run of [ stays fast
    (re.compile(r"^\s{0,3}#{1,6}\s*", re.M), ""),
    (re.compile(r"^\s*[-*•]\s+", re.M), ""),
    (re.compile(r"^\s*\d+\.\s+", re.M), ""),
]

_EINHEITEN = [
    (re.compile(r"\s*°\s*C\b"), " Grad"),
    (re.compile(r"\s*°"), " Grad"),
    (re.compile(r"\s*%"), " Prozent"),
    (re.compile(r"(?<=\d)\s*mm\b"), " Millimeter"),
    (re.compile(r"(?<=\d)\s*cm\b"), " Zentimeter"),
    (re.compile(r"(?<=\d)\s*min\b"), " Minuten"),
    (re.compile(r"(?<=\d)\s*h\b"), " Stunden"),
    (re.compile(r"(?<=\d)\s*g\b"), " Gramm"),
    (re.compile(r"\s*->\s*|\s*→\s*"), " zu "),
    (re.compile(r"\s*&\s*"), " und "),
    (re.compile(r"\s*×\s*"), " mal "),
    (re.compile(r"\s*·\s*"), ", "),
    (re.compile(r"\b(Stunden?) (?=\d+ Minuten?\b)"), r"\1 und "),       # "1 Stunde und 20 Minuten"
]

_UNITS_EN = [
    (re.compile(r"\s*°\s*C\b"), " degrees"),
    (re.compile(r"\s*°"), " degrees"),
    (re.compile(r"\s*%"), " percent"),
    (re.compile(r"(?<=\d)\s*mm\b"), " millimeters"),
    (re.compile(r"(?<=\d)\s*cm\b"), " centimeters"),
    (re.compile(r"(?<=\d)\s*min\b"), " minutes"),
    (re.compile(r"(?<=\d)\s*h\b"), " hours"),
    (re.compile(r"(?<=\d)\s*g\b"), " grams"),
    (re.compile(r"\s*->\s*|\s*→\s*"), " to "),
    (re.compile(r"\s*&\s*"), " and "),
    (re.compile(r"\s*×\s*"), " times "),
    (re.compile(r"\s*·\s*"), ", "),
]

# Read out, a file name ends at its name and an error code is digit noise: the text on the screen keeps both.
_ENDUNG = re.compile(r"(?<=\w)\.(?:gcode\.3mf|gcode|bgcode|3mf|gco)\b", re.I)
_CODE = r"\b[0-9A-Fa-f]{4}(?:_[0-9A-Fa-f]{4})+\b"            # HMS 0300_0D00_0002_0001, print error 0300_400C
_CODES = {
    True: [(re.compile(r"\bHMS\s+" + _CODE), "einen Fehler"),
           (re.compile(r"[,;:]?\s*\bFehlercode\s+" + _CODE, re.I), ""),
           (re.compile(r"\s*" + _CODE), "")],
    False: [(re.compile(r"\bHMS\s+" + _CODE), "an error"),
            (re.compile(r"[,;:]?\s*\berror code\s+" + _CODE, re.I), ""),
            (re.compile(r"\s*" + _CODE), "")],
}

_MONATE = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober",
           "November", "Dezember"]
_DATUM = re.compile(r"(?<![\d.])(\d{1,2})\.(\d{1,2})\.(\d{4}|\d{2})?(?![\d])")
_DATIV = re.compile(r"\b(?:am|vom|zum|seit dem|bis zum|ab dem)\s*$", re.I)
# The "1" in front of these words is an article in German: "eine Minute", "ein Grad" – never "eins Minute"
_EINE = {"Minute", "Stunde", "Sekunde", "Schicht", "Kopie", "Datei", "Spule", "Platte", "Woche"}
_EIN = {"Uhr", "Grad", "Gramm", "Millimeter", "Zentimeter", "Meter", "Kilogramm", "Prozent", "Mal", "Objekt", "Teil",
        "Druck", "Kopf", "Fehler", "Tag"}

_UHRZEIT = re.compile(r"(?<![\d:])([01]?\d|2[0-3]):([0-5]\d)(?![\d:])")
_ZAHL = re.compile(r"(?<![\w.,])(-?\d{1,6})(?:[.,](\d{1,3}))?(?![\w]|[.,]\d)")


def _uhrzeit(m: re.Match) -> str:
    h, mi = int(m.group(1)), int(m.group(2))
    return f"{h} Uhr" if mi == 0 else f"{h} Uhr {mi}"


def _ordinal(n: int, dativ: bool) -> str:
    """A day of the month as a German ordinal: "siebzehnter" (Dezember), after "am" "siebzehnten"."""
    stamm = {1: "erst", 3: "dritt", 7: "siebt", 8: "acht"}.get(n) or zahl_wort(n) + ("t" if n < 20 else "st")
    return stamm + ("en" if dativ else "er")


def _datum(spell: bool):
    def replace(m: re.Match) -> str:
        day, month = int(m.group(1)), int(m.group(2))
        if not (1 <= day <= 31 and 1 <= month <= 12):
            return m.group(0)
        year = m.group(3) or ""
        if len(year) == 2:
            year = "20" + year
        if spell:
            text = f"{_ordinal(day, bool(_DATIV.search(m.string[:m.start()])))} {_MONATE[month - 1]}"
            return text + (f" {zahl_wort(int(year))}" if year else "")
        return f"{day}. {_MONATE[month - 1]}" + (f" {year}" if year else "")
    return replace


def _zahl(m: re.Match) -> str:
    ganz = zahl_wort(int(m.group(1)))
    if m.group(2):
        nach = " ".join(_EINER[int(c)] for c in m.group(2))
        return f"{ganz} Komma {nach}"
    if m.group(1) == "1":
        after = re.match(r"\s+(\w+)", m.string[m.end():])
        word = after.group(1) if after else ""
        if word in _EINE:
            return "eine"
        if word in _EIN:
            return "ein"
    return ganz


def sprechtext(text: str, spell_numbers: bool = False) -> str:
    """Prepares text for speech output in the current language.

    German also reads clock times ("14 Uhr 5") and dates ("17. Dezember") and can spell out numbers; English keeps
    them as they are. File endings and error codes (HMS, print errors) are left out in both: the screen shows them.
    """
    german = get_language() == "de"
    text = _tidy_space(_without_thinking(text or ""))
    for pattern, repl in _MARKDOWN:
        text = pattern.sub(repl, text)
    text = _ENDUNG.sub("", text)
    for pattern, repl in _CODES[german]:
        text = pattern.sub(repl, text)
    if german:
        text = _DATUM.sub(_datum(spell_numbers), text)
        text = _UHRZEIT.sub(_uhrzeit, text)
    for pattern, repl in (_EINHEITEN if german else _UNITS_EN):
        text = pattern.sub(repl, text)
    if german and spell_numbers:
        text = _ZAHL.sub(_zahl, text)
    text = _tidy_space(text)
    text = re.sub(r" ([.,;:!?)])", r"\1", text)           # where a code or an ending was taken out
    text = re.sub(r"\.{2,}", ".", text)
    return text.strip()


def _tidy_space(text: str) -> str:
    """One space for every run of white space, no blank lines, no spaces at line ends. Done first as well: many
    patterns here begin with \\s*, which gets slow on a long run of spaces (an AI answer that ran off into blanks)."""
    return "\n".join(line for line in (" ".join(part.split()) for part in text.split("\n")) if line)


def _without_thinking(text: str) -> str:
    """Takes out what a reasoning model thought (<think>…</think>); an opening without its end stays. With find
    rather than a lazy pattern, which gets slow on a long text with many openings and no end."""
    parts, pos = [], 0
    while (start := text.find("<think>", pos)) >= 0 and (end := text.find("</think>", start)) >= 0:
        parts += [text[pos:start], " "]
        pos = end + len("</think>")
    parts.append(text[pos:])
    return "".join(parts)
