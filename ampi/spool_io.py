"""Filament library as a file: export to JSON or CSV and import it again (backup, another computer, Excel).

The file holds only what the user entered (no ids, no timestamps), so it can be edited and re-read, and an import
can never overwrite a spool by accident: plan_import() only reads and compares, apply_import() writes the plan in
one transaction.
"""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass, field

from .cost_presets import CURRENCIES
from .i18n import tr
from .materials import key, normalize_materials
from .spools import normalize

FORMAT = "ampi-filament-library"
VERSION = 1
MAX_BYTES = 5 * 1024 * 1024
MAX_SPOOLS = 5000
MODES = ("add", "merge", "replace")
# What the user entered; ids, created and updated stay behind (they mean something only in one installation)
USER_FIELDS = ("name", "vendor", "material", "color", "colors", "color_type", "color_name", "diameter",
               "density", "net_weight", "spool_weight", "remaining", "price", "price_currency", "source", "notes",
               "archived")
_TAG = re.compile(r"^[a-z][a-z0-9]{0,19}:[A-Za-z0-9._-]{1,80}$")
# A text cell in a spreadsheet that starts like this is run as a formula: quotes in front stop that
CSV_FORMULA = ("=", "+", "-", "@", "\t", "\r")
_BOM = b"\xef\xbb\xbf"
MAX_WARNINGS = 50


class LibraryError(ValueError):
    """A file AMPI cannot import; the message says why (already translated)."""


def _not_a_library() -> LibraryError:
    return LibraryError(tr("The file is not an AMPI filament library."))


def _text_cell(value) -> str:
    """A text cell for a spreadsheet; leading formula characters are defused with a quote."""
    return "'" + value if value.startswith(CSV_FORMULA) else value


def _number_cell(value: float, decimal_comma: bool) -> str:
    text = str(int(value)) if float(value).is_integer() else str(value)
    return text.replace(".", ",") if decimal_comma else text


def _cell(value, decimal_comma: bool) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return _number_cell(float(value), decimal_comma)
    if isinstance(value, (list, tuple)):
        return " ".join(_text_cell(str(item)) for item in value)
    return "" if value == "" else _text_cell(str(value))


def _search_key(spool: dict) -> tuple[str, str, str, str, str]:
    """What makes two spools the same one for a merge: kind and colour (code and name) of the same vendor, ignoring
    case and extra spaces."""

    def k(text) -> str:
        return re.sub(r"\s+", " ", str(text or "")).strip().casefold()

    return (k(spool.get("name")), k(spool.get("vendor")), k(spool.get("material")),
            str(spool.get("color") or "").upper(), k(spool.get("color_name")))


def export_library(spools: list[dict], materials: dict | None, *, app_version: str, exported: str,
                   assignments: bool = False, tags: bool = False) -> dict:
    """The file content for these spools (as SpoolStore.list() gives them) and, if given, the material profiles."""
    out = []
    # Oldest first, the order in which a merge pairs equal spools: the page's order (latest change first) would make
    # a library's own export swap the rests of two equal spools when it is merged back
    for spool in sorted(spools, key=lambda s: s.get("id") or 0):
        row = {name: spool.get(name, False if name == "archived" else None) for name in USER_FIELDS}
        row["colors"] = list(row["colors"] or [])
        row["archived"] = 1 if row["archived"] else 0
        if assignments:
            row["printer_id"], row["slot"] = spool.get("printer_id") or "", spool.get("slot") or ""
        if tags and spool.get("tag"):
            row["tag"] = spool["tag"]
        out.append(row)
    doc = {"format": FORMAT, "version": VERSION, "exported": exported, "app_version": app_version, "spools": out}
    if materials is not None:
        doc["materials"] = normalize_materials(materials)
    return doc


def to_csv(doc: dict, decimal_comma: bool = False) -> bytes:
    """The spools of an export as a spreadsheet file (UTF-8 with BOM and CRLF, so Excel opens it as it is)."""
    spools = doc.get("spools") or []
    columns = list(USER_FIELDS)
    if any(s.get("printer_id") for s in spools):
        columns += ["printer_id", "slot"]
    if any(s.get("tag") for s in spools):
        columns += ["tag"]
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";" if decimal_comma else ",", lineterminator="\r\n")
    writer.writerow(columns)
    for spool in spools:
        writer.writerow([_cell(spool.get(name), decimal_comma) for name in columns])
    return _BOM + buf.getvalue().encode("utf-8")


def parse(raw: bytes) -> dict:
    """Check an uploaded file and return its document; LibraryError says why a file is refused."""
    if len(raw) > MAX_BYTES:
        size = MAX_BYTES / (1024 * 1024)
        raise LibraryError(tr("The file is larger than {size} MB.", size=int(size) if size.is_integer() else size))
    if not raw.strip():
        raise LibraryError(tr("The file is empty."))
    try:
        doc = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError, RecursionError):     # RecursionError: nested a few thousand deep
        raise _not_a_library() from None
    if not isinstance(doc, dict) or doc.get("format") != FORMAT:
        raise _not_a_library()
    version = doc.get("version", 0)
    if isinstance(version, bool) or not isinstance(version, (int, float)) or version != int(version):
        raise _not_a_library()
    version = int(version)
    if version > VERSION:
        raise LibraryError(tr("This filament library comes from a newer AMPI (format version {version}). Update AMPI "
                              "first.", version=version))
    if version < 1:
        raise _not_a_library()
    spools = doc.get("spools", [])
    if not isinstance(spools, list):
        raise _not_a_library()
    if len(spools) > MAX_SPOOLS:
        raise LibraryError(tr("The file has more than {count} spools.", count=MAX_SPOOLS))
    if "materials" in doc and doc["materials"] is not None and not isinstance(doc["materials"], dict):
        raise _not_a_library()
    return doc


@dataclass
class ImportPlan:
    creates: list[dict]                  # spools to insert, each as normalize() returned it (+ printer_id/slot/tag)
    updates: list[tuple[int, dict]]      # (id of an existing spool, its full new row from normalize(data, current))
    replace: bool                        # delete every existing spool first (mode "replace")
    materials: dict | None               # the new config section "materials", or None when it stays as it is
    counts: dict = field(default_factory=lambda: {"new": 0, "updated": 0, "skipped": 0,
                                                 "materials_new": 0, "materials_updated": 0})
    warnings: list[str] = field(default_factory=list)

    def summary(self) -> dict:
        """What the import did, for the page: counts and the first notes only (the rest is a line of its own)."""
        notes = self.warnings[:MAX_WARNINGS]
        if len(self.warnings) > MAX_WARNINGS:
            notes = notes + [tr("… and {count} more notes.", count=len(self.warnings) - MAX_WARNINGS)]
        return {**self.counts, "warnings": notes}


def _plan_materials(doc: dict, current: dict, mode: str, counts: dict) -> dict | None:
    """The new materials section for the import mode, or None when it would not change."""
    incoming = normalize_materials(doc["materials"])
    mine = list(current["profiles"])
    if mode == "replace":
        counts["materials_new"] = len(incoming["profiles"])
        result = {"hold_min": incoming["hold_min"], "profiles": incoming["profiles"]}
    elif mode == "add":
        have = {key(p["name"]) for p in mine}
        for profile in incoming["profiles"]:
            if key(profile["name"]) not in have:
                have.add(key(profile["name"]))
                mine.append(profile)
                counts["materials_new"] += 1
        result = {"hold_min": current["hold_min"], "profiles": mine}
    else:
        index = {key(p["name"]): i for i, p in enumerate(mine)}
        for profile in incoming["profiles"]:
            i = index.get(key(profile["name"]))
            if i is None:
                index[key(profile["name"])] = len(mine)
                mine.append(profile)
                counts["materials_new"] += 1
            else:
                counts["materials_updated"] += 1 if mine[i] != profile else 0
                mine[i] = profile
        result = {"hold_min": current["hold_min"], "profiles": mine}
    if result == current:               # the same profiles again: nothing new, nothing to write
        counts["materials_new"] = counts["materials_updated"] = 0
        return None
    return result


def _identity(entry: dict) -> tuple[str, tuple[str, str] | None]:
    """The RFID tag and the printer slot an entry of the file names, as far as it names them."""
    tag = entry.get("tag")
    tag = tag.strip() if isinstance(tag, str) else ""
    printer_id, slot = entry.get("printer_id"), entry.get("slot")
    place = (str(printer_id), str(slot)) if printer_id not in (None, "") and slot not in (None, "") else None
    return tag, place


def _pair_by_identity(entries: list, by_key: dict) -> dict[int, dict]:
    """Entries of the file that name the RFID tag or the slot of an equal spool here: that is the same spool. They are
    paired first, so two equal spools are not swapped (the older one would otherwise take the other's slot). Only
    spools with the same name, vendor, material and colour qualify, so a file cannot take over any other spool.
    Paired spools leave their group in by_key."""
    paired: dict[int, dict] = {}
    for number, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            continue
        tag, place = _identity(entry)
        if not (tag or place):
            continue
        group = by_key.get(_search_key(normalize({k: entry[k] for k in USER_FIELDS if k in entry}))) or []
        same = next((s for s in group if tag and s.get("tag") == tag), None) or next(
            (s for s in group if place and (s.get("printer_id") or "", str(s.get("slot") or "")) == place), None)
        if same is not None:
            group.remove(same)
            paired[number] = same
    return paired


def plan_import(doc: dict, *, existing: list[dict], printers: set[str], materials: dict | None, mode: str,
                assignments: bool = False, tags: bool = False, with_materials: bool = True,
                currency: str = "EUR") -> ImportPlan:
    """Decide what an import does without changing anything: which spools are new, which existing ones are updated
    (mode "merge") and whether the library is replaced first (mode "replace")."""
    if mode not in MODES:
        raise LibraryError(tr("Unknown import mode: {mode}", mode=mode))
    replace = mode == "replace"
    plan = ImportPlan(creates=[], updates=[], replace=replace, materials=None)
    counts, warnings = plan.counts, plan.warnings
    taken_slots: set[tuple[str, str]] = set()
    taken_tags: set[str] = set()
    # Spools of the library per merge key, older first: an import into an unchanged library updates the same spools
    # again, and two equal spools in the file update two equal spools here (each one at most once)
    by_key: dict[tuple[str, ...], list[dict]] = {}
    for spool in sorted(existing, key=lambda s: s.get("id") or 0):
        by_key.setdefault(_search_key(spool), []).append(spool)
    tag_owners: dict[str, set] = {}
    for spool in existing:
        if spool.get("tag"):
            tag_owners.setdefault(spool["tag"], set()).add(spool.get("id"))
    entries = doc.get("spools", [])
    paired = _pair_by_identity(entries, by_key) if mode == "merge" else {}
    for number, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            counts["skipped"] += 1
            warnings.append(tr("Entry {number} is not a spool and was skipped.", number=number))
            continue
        data = {name: entry[name] for name in USER_FIELDS if name in entry}
        if data.get("price") not in (None, "") and not data.get("price_currency"):
            data["price_currency"] = currency
        currency_given = str(data.get("price_currency") or "").strip().upper()
        row = normalize(data)
        name = row["name"]
        if currency_given and currency_given not in CURRENCIES:
            warnings.append(tr("{name}: unknown currency {currency}, the price was kept without a currency.",
                               name=name, currency=currency_given))
        if assignments:
            printer_id = entry.get("printer_id")
            slot = entry.get("slot")
            if printer_id not in (None, "") and slot not in (None, ""):
                printer_id, slot = str(printer_id), str(slot)
                if printer_id not in printers:
                    message = tr("{name}: the printer {printer} does not exist here, the spool was imported "
                                 "without a slot.", name=name, printer=printer_id)
                    warnings.append(message)
                elif (printer_id, slot) in taken_slots:
                    message = tr("{name}: slot {slot} of {printer} is already taken by another spool in the file, "
                                 "the spool was imported without a slot.", name=name, slot=slot, printer=printer_id)
                    warnings.append(message)
                else:
                    taken_slots.add((printer_id, slot))
                    row["printer_id"], row["slot"] = printer_id, slot
                    data["printer_id"], data["slot"] = printer_id, slot
        match = None
        if mode == "merge":
            candidates = by_key.get(_search_key(row)) or []
            match = paired.get(number) or (candidates.pop(0) if candidates else None)
        tag = entry.get("tag")
        if tags and isinstance(tag, str) and tag.strip():
            tag = tag.strip()
            if not _TAG.match(tag):
                warnings.append(tr("{name}: the RFID tag is not valid and was not imported.", name=name))
            else:
                own_id = (match or {}).get("id")
                # Taken: by an earlier entry of the file, or by a spool of the library that stays – none does with
                # "replace", and the spool this entry merges into may keep its own tag
                used = tag in taken_tags or (not replace and bool(tag_owners.get(tag, set()) - {own_id}))
                if used:
                    warnings.append(tr("{name}: the RFID tag is already used by another spool and was not imported.",
                                       name=name))
                else:
                    taken_tags.add(tag)
                    row["tag"] = tag
        if match is not None:
            if data.get("remaining") is None:
                data.pop("remaining", None)     # unknown in the file: keep the weighed rest, normalize() would fill up
            new = normalize(data, match)
            if tags and "tag" in row:
                new["tag"] = row["tag"]
            plan.updates.append((match["id"], new))
            counts["updated"] += 1
        else:
            plan.creates.append(row)
            counts["new"] += 1
    if with_materials and isinstance(doc.get("materials"), dict):
        plan.materials = _plan_materials(doc, normalize_materials(materials or {}), mode, counts)
    return plan
