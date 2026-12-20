"""Filament library: the user's spools with remaining amount, assigned to the printers' slots.

A spool knows its nominal size (net filament weight, e.g. 1000 g), the weight of the empty spool (tare) and the
filament left on it. The remaining amount comes from the user (estimate or scale: gross weight minus tare) and goes
down by what a finished print used according to the G-code analysis.
"""

from __future__ import annotations

import re
import time
from contextlib import contextmanager
from typing import TYPE_CHECKING

from .cost_presets import CURRENCIES
from .gcode_check import color_list, color_type
from .i18n import tr

if TYPE_CHECKING:
    from .db import Database

# Common net filament weights in grams (250 g samples up to 8 kg / 10 kg large spools)
SIZES = (250, 500, 750, 1000, 1100, 2000, 3000, 5000, 8000, 10000)
# Typical empty spool in grams (cardboard, plastic) – rough values from SpoolmanDB and manufacturer data, only shown
# as a hint: the real tare comes from the manufacturer, the catalogue or the scale.
TYPICAL_TARE = {250: (100, 120), 500: (190, 220), 750: (125, 260), 1000: (155, 190), 1100: (120, None),
                2000: (370, 400), 3000: (425, 450), 5000: (None, 820), 8000: (None, 900), 10000: (None, 1020)}
FIELDS = ("name", "vendor", "material", "color", "colors", "color_type", "color_name", "diameter", "density",
          "net_weight", "spool_weight", "remaining", "printer_id", "slot", "source", "notes", "archived", "tag",
          "price", "price_currency")
SCHEMA = """
CREATE TABLE IF NOT EXISTS spools (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL DEFAULT '', vendor TEXT NOT NULL DEFAULT '', material TEXT NOT NULL DEFAULT '',
    color TEXT NOT NULL DEFAULT '', color_name TEXT NOT NULL DEFAULT '',
    diameter REAL NOT NULL DEFAULT 1.75, density REAL, net_weight REAL NOT NULL DEFAULT 1000,
    spool_weight REAL, remaining REAL,
    printer_id TEXT NOT NULL DEFAULT '', slot TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '', archived INTEGER NOT NULL DEFAULT 0,
    created REAL NOT NULL, updated REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS spools_slot ON spools(printer_id, slot);
"""
# Columns added after the first release: name → definition (added to older databases on start)
# tag: the spool's RFID tag as the printer reports it (hashed), set by AMPI only, never from user input
# price: what the spool cost, empty when unknown; price_currency: its currency (the print costs' currency when the
# price was entered, so a later change of that currency does not change what the spool cost)
ADDED_COLUMNS = {"colors": "TEXT NOT NULL DEFAULT ''", "color_type": "TEXT NOT NULL DEFAULT 'single'",
                 "tag": "TEXT NOT NULL DEFAULT ''", "price": "REAL", "price_currency": "TEXT NOT NULL DEFAULT ''"}
_HEX = re.compile(r"^#?([0-9a-fA-F]{6})([0-9a-fA-F]{2})?$")


class SpoolError(ValueError):
    pass


def spool_material(spool: dict) -> str:
    """The spool's material as a printer's material list names it: a PLA whose name or colour name says Silk is
    "PLA Silk" (labels print Silk as the product line, so it ends up in the name rather than in the material)."""
    material = str(spool.get("material") or "").strip()
    words = f"{spool.get('name') or ''} {spool.get('color_name') or ''}"
    if material.upper() == "PLA" and re.search(r"\bsilk\b", words, re.IGNORECASE):
        return "PLA Silk"
    return material


def _number(value, low: float, high: float) -> float | None:
    if value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise SpoolError(tr("Not a number: {value}", value=value)) from None
    return min(high, max(low, number))


def normalize(data: dict, current: dict | None = None) -> dict:
    """Clean user input; unknown keys are ignored, missing keys keep the current value."""
    out = dict(current or {})
    for key in ("name", "vendor", "material", "color_name", "notes", "source", "printer_id", "slot"):
        if key in data:
            out[key] = re.sub(r"\s+", " ", str(data.get(key) or "")).strip()[:200 if key == "notes" else 80]
    if "color" in data:
        match = _HEX.match(str(data.get("color") or "").strip())
        out["color"] = f"#{match.group(1).upper()}" if match else ""
        if "colors" not in data:                  # one colour given: the spool has one colour now
            out["colors"], out["color_type"] = [], "single"
    if "colors" in data:                          # several colours: the first is also "color" (older clients)
        colors = color_list(data.get("colors") or [])
        if len(colors) > 1:
            out["colors"], out["color"] = colors, colors[0]
            out["color_type"] = color_type(data.get("color_type", out.get("color_type")), len(colors))
        else:
            out["colors"], out["color_type"] = [], "single"
            if colors and "color" not in data:
                out["color"] = colors[0]
    if "diameter" in data:
        out["diameter"] = _number(data["diameter"], 1.0, 3.0) or 1.75
    if "density" in data:
        out["density"] = _number(data["density"], 0.5, 3.0)
    if "net_weight" in data:
        out["net_weight"] = _number(data["net_weight"], 1, 50000) or 1000
    if "spool_weight" in data:
        out["spool_weight"] = _number(data["spool_weight"], 0, 5000)
    if "remaining" in data:
        out["remaining"] = _number(data["remaining"], 0, 50000)
    if "price" in data:
        out["price"] = _number(str(data["price"]).replace(",", ".") if data["price"] is not None else None, 0, 100000)
    if "price_currency" in data:
        code = str(data["price_currency"] or "").strip().upper()
        out["price_currency"] = code if code in CURRENCIES else ""
    if "archived" in data:
        out["archived"] = 1 if data.get("archived") else 0
    out.setdefault("net_weight", 1000.0)
    out.setdefault("diameter", 1.75)
    if out.get("remaining") is None:
        out["remaining"] = out["net_weight"]          # a new spool is full
    if not out.get("name"):
        out["name"] = " ".join(x for x in (out.get("vendor"), out.get("material"), out.get("color_name")) if x) \
            or tr("Spool")
    return out


def from_scale(gross: float, spool_weight: float | None) -> float:
    """Filament left on a spool from its weight on a scale: gross weight minus the empty spool."""
    if spool_weight is None:
        raise SpoolError(tr("The weight of the empty spool is missing. Enter it first (manufacturer data, "
                            "SpoolmanDB or an empty spool of the same kind on the scale)."))
    return max(0.0, float(gross) - float(spool_weight))


def grams_to_metres(grams: float, density: float | None, diameter: float = 1.75) -> float | None:
    """Length of filament: mass / (density × cross-section); density in g/cm³, diameter in mm."""
    if not density or not diameter:
        return None
    area_cm2 = 3.141592653589793 * (diameter / 20) ** 2          # radius in cm
    return grams / (density * area_cm2) / 100


class SpoolStore:
    def __init__(self, db: "Database"):
        self.db = db
        with self._conn() as con:
            con.executescript(SCHEMA)
            have = {row[1] for row in con.execute("PRAGMA table_info(spools)")}
            for name, definition in ADDED_COLUMNS.items():
                if name not in have:
                    con.execute(f"ALTER TABLE spools ADD COLUMN {name} {definition}")
        self._slots: dict[tuple[str, str], dict] = {}
        self._refresh()

    @contextmanager
    def _conn(self):
        """The database's one connection (autocommit) under its lock; never nest these blocks."""
        with self.db._lock:
            yield self.db.conn

    def _rows(self, sql: str, args: tuple = ()) -> list[dict]:
        with self._conn() as con:
            cur = con.execute(sql, args)
            names = [c[0] for c in cur.description]
            rows = [dict(zip(names, row)) for row in cur.fetchall()]
        for row in rows:                                  # stored as "#RRGGBB #RRGGBB", handed out as a list
            if "colors" in row:
                row["colors"] = color_list(row["colors"] or "")
        return rows

    def _refresh(self) -> None:
        """In-memory index of assigned spools, so every state update can show them without a query."""
        self._slots = {(s["printer_id"], s["slot"]): s for s in self.list() if s["printer_id"] and s["slot"]}

    def list(self, archived: bool = False) -> list[dict]:
        return self._rows("SELECT * FROM spools WHERE archived = ? ORDER BY printer_id = '', printer_id, slot, "
                          "updated DESC", (1 if archived else 0,))

    def get(self, spool_id: int) -> dict:
        rows = self._rows("SELECT * FROM spools WHERE id = ?", (int(spool_id),))
        if not rows:
            raise SpoolError(tr("Spool not found."))
        return rows[0]

    @staticmethod
    def _stored(spool: dict, key: str):
        return " ".join(spool[key]) if key == "colors" else spool[key]

    def create(self, data: dict, tag: str = "") -> dict:
        spool = normalize(data)
        spool["tag"] = tag
        now = time.time()
        keys = [k for k in FIELDS if k in spool]
        with self._conn() as con:
            cur = con.execute(f"INSERT INTO spools ({', '.join(keys)}, created, updated) "
                              f"VALUES ({', '.join('?' for _ in keys)}, ?, ?)",
                              (*[self._stored(spool, k) for k in keys], now, now))
            spool_id = cur.lastrowid
        if spool.get("printer_id") and spool.get("slot"):
            self.assign(spool_id, spool["printer_id"], spool["slot"])
        self._refresh()
        return self.get(spool_id)

    def update(self, spool_id: int, data: dict) -> dict:
        current = self.get(spool_id)
        spool = normalize(data, current)
        keys = [k for k in FIELDS if k in spool]
        with self._conn() as con:
            con.execute(f"UPDATE spools SET {', '.join(f'{k} = ?' for k in keys)}, updated = ? WHERE id = ?",
                        (*[self._stored(spool, k) for k in keys], time.time(), int(spool_id)))
        if {"printer_id", "slot"} & data.keys() and spool.get("printer_id") and spool.get("slot"):
            self.assign(spool_id, spool["printer_id"], spool["slot"])
        self._refresh()
        return self.get(spool_id)

    def weigh(self, spool_id: int, gross: float) -> dict:
        spool = self.get(spool_id)
        return self.update(spool_id, {"remaining": from_scale(gross, spool["spool_weight"])})

    def assign(self, spool_id: int, printer_id: str, slot: str) -> dict:
        """Puts a spool into a printer slot; a spool that was there before is taken out."""
        with self._conn() as con:
            if printer_id and slot:
                con.execute("UPDATE spools SET printer_id = '', slot = '' WHERE printer_id = ? AND slot = ? AND id != ?",
                            (printer_id, str(slot), int(spool_id)))
            con.execute("UPDATE spools SET printer_id = ?, slot = ?, updated = ? WHERE id = ?",
                        (printer_id or "", str(slot or "") if printer_id else "", time.time(), int(spool_id)))
        self._refresh()
        return self.get(spool_id)

    def find_tag(self, tag: str) -> dict | None:
        """The spool with this RFID tag; one in use before an archived one."""
        rows = self._rows("SELECT * FROM spools WHERE tag = ? ORDER BY archived, updated DESC", (tag,)) if tag else []
        return rows[0] if rows else None

    def set_tag(self, spool_id: int, tag: str) -> dict:
        with self._conn() as con:
            con.execute("UPDATE spools SET tag = ?, updated = ? WHERE id = ?", (tag, time.time(), int(spool_id)))
        self._refresh()
        return self.get(spool_id)

    def take_out(self, printer_id: str, slot: str) -> dict | None:
        """Takes the spool out of a printer slot (it stays in the library); returns it, or None if none was there."""
        spool = self._slots.get((printer_id, str(slot)))
        if spool is None:
            return None
        with self._conn() as con:
            con.execute("UPDATE spools SET printer_id = '', slot = '', updated = ? WHERE id = ?",
                        (time.time(), spool["id"]))
        self._refresh()
        return self.get(spool["id"])

    def archive(self, spool_id: int) -> None:
        with self._conn() as con:
            con.execute("UPDATE spools SET archived = 1, printer_id = '', slot = '', updated = ? WHERE id = ?",
                        (time.time(), int(spool_id)))
        self._refresh()

    def consume(self, printer_id: str, slot: str, grams: float) -> dict | None:
        """Takes what a print used off the spool in that slot; returns the spool or None if none is assigned."""
        spool = self._slots.get((printer_id, str(slot)))
        if spool is None or not grams or grams <= 0:
            return None
        left = max(0.0, (spool["remaining"] or 0.0) - grams)
        return self.update(spool["id"], {"remaining": round(left, 1)})

    def charge_job(self, uid: str, used: dict[int, float]) -> list[dict]:
        """Takes a job's filament off its spools (spool id → grams), once per job: the job is marked as charged in
        the same transaction, and the rest is reduced in SQL, so a parallel edit or weighing is not overwritten.
        Returns the spools that changed; nothing if this job was charged before."""
        if not used:
            return []
        with self._conn() as con:
            con.execute("BEGIN IMMEDIATE")
            try:
                if con.execute("UPDATE jobs SET charged = 1 WHERE uid = ? AND charged = 0", (uid,)).rowcount != 1:
                    con.execute("ROLLBACK")
                    return []
                for spool_id, grams in used.items():
                    con.execute("UPDATE spools SET remaining = MAX(0, ROUND(COALESCE(remaining, net_weight) - ?, 1)), "
                                "updated = ? WHERE id = ?", (float(grams), time.time(), int(spool_id)))
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
        self._refresh()
        return [self.get(spool_id) for spool_id in used]

    def apply_import(self, creates: list[dict], updates: list[tuple[int, dict]], replace: bool = False) -> int:
        """Writes an import plan (from spool_io.plan_import) in one transaction: all spools or none.
        Returns the number of rows written."""
        now = time.time()
        with self._conn() as con:
            con.execute("BEGIN IMMEDIATE")
            try:
                if replace:
                    con.execute("DELETE FROM spools")
                placed: list[tuple[int, dict]] = []
                for spool_id, row in updates:
                    keys = [k for k in FIELDS if k in row]
                    con.execute(f"UPDATE spools SET {', '.join(f'{k} = ?' for k in keys)}, updated = ? WHERE id = ?",
                                (*[self._stored(row, k) for k in keys], now, int(spool_id)))
                    placed.append((int(spool_id), row))
                for row in creates:
                    keys = [k for k in FIELDS if k in row]
                    cur = con.execute(f"INSERT INTO spools ({', '.join(keys)}, created, updated) "
                                      f"VALUES ({', '.join('?' for _ in keys)}, ?, ?)",
                                      (*[self._stored(row, k) for k in keys], now, now))
                    placed.append((cur.lastrowid, row))
                for spool_id, row in placed:          # a slot holds one spool: its earlier one goes out
                    if row.get("printer_id") and row.get("slot"):
                        con.execute("UPDATE spools SET printer_id = '', slot = '' "
                                    "WHERE printer_id = ? AND slot = ? AND id != ?",
                                    (row["printer_id"], str(row["slot"]), spool_id))
                written = len(placed)
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
        self._refresh()
        return written

    def assigned(self, printer_id: str) -> dict[str, int]:
        """slot → spool id of the spools in this printer."""
        return {slot: spool["id"] for (pid, slot), spool in self._slots.items() if pid == printer_id}

    def in_slot(self, printer_id: str, slot: str) -> dict | None:
        """The spool assigned to a printer slot with all its fields, or None."""
        spool = self._slots.get((printer_id, str(slot)))
        return dict(spool) if spool else None

    def summary(self, printer_id: str, slot: str) -> dict | None:
        """What the overview shows under a filament: name, remaining grams and share of the nominal size."""
        spool = self._slots.get((printer_id, str(slot)))
        if spool is None:
            return None
        remaining, net = spool["remaining"] or 0.0, spool["net_weight"] or 1000.0
        return {"id": spool["id"], "name": spool["name"], "remaining": round(remaining),
                "net_weight": round(net), "share": round(min(1.0, remaining / net), 3),
                "color": spool.get("color") or "", "colors": spool.get("colors") or [],
                "color_type": spool.get("color_type") or "single"}
