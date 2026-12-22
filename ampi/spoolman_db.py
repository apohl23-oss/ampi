"""SpoolmanDB filament catalogue: download on request, local cache, normalising and search.

SpoolmanDB (MIT, © Donkie, github.com/Donkie/SpoolmanDB) lists about 10,000 filaments with colour, density, net
weight and the weight of the empty spool. AMPI offers them as templates when a spool is added to the library.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
import time
from pathlib import Path
from typing import Any

import aiohttp

__all__ = [
    "SOURCE_URL",
    "MATERIALS_URL",
    "FILE_NAME",
    "MATERIALS_FILE",
    "ATTRIBUTION",
    "CatalogError",
    "normalize",
    "Catalog",
]

_log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Public constants
# ---------------------------------------------------------------------------

SOURCE_URL = "https://donkie.github.io/SpoolmanDB/filaments.json"
MATERIALS_URL = "https://donkie.github.io/SpoolmanDB/materials.json"
FILE_NAME = "spoolmandb-filaments.json"
MATERIALS_FILE = "spoolmandb-materials.json"
ATTRIBUTION = "SpoolmanDB (MIT) – github.com/Donkie/SpoolmanDB"

# The catalogue names colours in English ("Polymaker PolyLite PLA Pro Black"); a German search word for a colour also
# finds its English names, so "Polymaker PLA Pro schwarz" finds that spool. "dunkelgrün" and "hellblau" need "dark" or
# "light" and the colour.
COLOR_WORDS: dict[str, tuple[str, ...]] = {
    "schwarz": ("black",), "weiß": ("white",), "weiss": ("white",), "rot": ("red",), "blau": ("blue",),
    "grün": ("green",), "gruen": ("green",), "gelb": ("yellow",), "grau": ("grey", "gray"), "braun": ("brown",),
    "lila": ("purple", "lilac", "violet"), "violett": ("violet", "purple"), "rosa": ("pink", "rose"),
    "türkis": ("turquoise", "teal"), "tuerkis": ("turquoise", "teal"), "silber": ("silver",),
    "durchsichtig": ("transparent", "clear"), "transparent": ("clear",), "natur": ("natural",),
}
COLOR_SHADES = {"dunkel": "dark", "hell": "light"}


def _token_matches(token: str, haystack: str) -> bool:
    """Whether one lower-case search word appears in an entry's text: as it is or, for a German colour word, as one
    of its English names (see COLOR_WORDS)."""
    if token in haystack or any(word in haystack for word in COLOR_WORDS.get(token, ())):
        return True
    for shade, english in COLOR_SHADES.items():
        color = token[len(shade):].lstrip("-")
        if token.startswith(shade) and color in COLOR_WORDS:
            return english in haystack and _token_matches(color, haystack)
    return False


# ---------------------------------------------------------------------------
# Custom exception
# ---------------------------------------------------------------------------

class CatalogError(Exception):
    """Raised when catalogue update or I/O fails."""


def _parse_hex(hex_str: str | None) -> str | None:
    """Normalize a hex string to '#RRGGBB' (upper), stripping alpha if 8-char.

    Returns None when the input is None or empty or invalid.
    """
    if not hex_str:
        return None
    h = hex_str.strip()
    if not h:
        return None
    # Strip leading # if present (the source data has none)
    h = h.lstrip("#")
    if not h or not all(c in "0123456789abcdefABCDEF" for c in h):
        return None
    if len(h) == 8:
        # Mostly AARRGGBB in SpoolmanDB ("3CD8100C" Translucent Red, "00FFFFFF" Clear); a few vendors write
        # RRGGBBAA. Following the majority: drop the first two digits.
        h = h[2:]
    if len(h) != 6:
        return None
    return "#" + h.upper()


def _parse_hexes(hex_list: list[str] | None) -> list[str]:
    """Normalize a list of hex strings, returning a list (may be empty)."""
    if not hex_list:
        return []
    result: list[str] = []
    for h in hex_list:
        parsed = _parse_hex(h)
        if parsed is not None:
            result.append(parsed)
    return result


# ---------------------------------------------------------------------------
# normalize()
# ---------------------------------------------------------------------------

def normalize(entry: dict) -> dict | None:
    """Validate and normalise one raw SpoolmanDB filament entry.

    Returns a dict with the keys documented in the module API, or *None* if
    the entry lacks an ``id``, ``manufacturer`` or ``material`` field.
    Never raises an exception on malformed data.
    """
    if not isinstance(entry, dict):
        return None
    entry_id = entry.get("id")
    manufacturer = entry.get("manufacturer")
    material = entry.get("material")

    if not entry_id or not manufacturer or not material:
        return None

    # -- colour ------------------------------------------------------------
    raw_hex = entry.get("color_hex")
    raw_hexes = entry.get("color_hexes")

    color_hex: str | None = _parse_hex(raw_hex)
    color_hexes: list[str] = _parse_hexes(raw_hexes)

    # If color_hex is None but color_hexes has entries, use the first
    if color_hex is None and color_hexes:
        color_hex = color_hexes[0]
    # Several colours: "longitudinal" changes along the filament (gradient), "coaxial" runs them side by side
    direction = str(entry.get("multi_color_direction") or "").strip().lower()
    color_type = ("single" if len(color_hexes) < 2 else "gradient" if direction == "longitudinal" else "multi")

    # -- numeric fields ----------------------------------------------------
    def _float(v: Any) -> float | None:
        if v is None:
            return None
        try:
            return float(v)
        except (ValueError, TypeError):
            return None

    density = _float(entry.get("density"))
    diameter = _float(entry.get("diameter"))
    weight = _float(entry.get("weight"))
    spool_weight = _float(entry.get("spool_weight"))

    spool_type: str = entry.get("spool_type") or ""
    if not isinstance(spool_type, str):
        spool_type = str(spool_type) if spool_type is not None else ""

    # -- temperature fields ------------------------------------------------
    def _temp(val: Any, rng: Any) -> tuple[int | None, int | None]:
        """Return (min, max) from single value or range."""
        # Prefer range
        if rng is not None and isinstance(rng, (list, tuple)) and len(rng) == 2:
            try:
                return int(rng[0]), int(rng[1])
            except (ValueError, TypeError):
                pass
        # Fall back to single value
        if val is not None:
            try:
                v = int(val)
                return v, v
            except (ValueError, TypeError):
                pass
        return None, None

    nozzle_min, nozzle_max = _temp(
        entry.get("extruder_temp"), entry.get("extruder_temp_range")
    )
    bed_min, bed_max = _temp(
        entry.get("bed_temp"), entry.get("bed_temp_range")
    )

    finish: str = entry.get("finish") or ""
    if not isinstance(finish, str):
        finish = str(finish) if finish is not None else ""

    translucent = bool(entry.get("translucent"))
    glow = bool(entry.get("glow"))

    return {
        "id": str(entry_id),
        "manufacturer": str(manufacturer),
        "name": str(entry.get("name", "")),
        "material": str(material),
        "color_hex": color_hex,
        "color_hexes": color_hexes,
        "color_type": color_type,
        "density": density,
        "diameter": diameter,
        "weight": weight,
        "spool_weight": spool_weight,
        "spool_type": spool_type,
        "nozzle_min": nozzle_min,
        "nozzle_max": nozzle_max,
        "bed_min": bed_min,
        "bed_max": bed_max,
        "finish": finish,
        "translucent": translucent,
        "glow": glow,
    }


# ---------------------------------------------------------------------------
# Catalog
# ---------------------------------------------------------------------------

class Catalog:
    """Cached SpoolmanDB filament catalogue.

    Parameters
    ----------
    cache_dir : pathlib.Path
        Directory where the downloaded JSON files are stored.
    """

    def __init__(self, cache_dir: Path) -> None:
        self._cache_dir = Path(cache_dir)
        self._entries: list[dict] = []
        self._by_id: dict[str, dict] = {}
        self._search_index: list[dict] = []  # same as _entries but enriched
        self._materials: dict[str, float] = {}
        self._loaded = False

    # -- properties --------------------------------------------------------

    @property
    def loaded(self) -> bool:
        """``True`` if the catalogue data has been loaded into memory."""
        return self._loaded

    @property
    def count(self) -> int:
        """Number of normalised entries currently in memory."""
        return len(self._entries)

    @property
    def entries(self) -> list[dict]:
        """All normalised entries (read only; for matching a label against the catalogue)."""
        return self._entries

    # -- cache age ---------------------------------------------------------

    def age(self) -> float | None:
        """Seconds since the filaments cache file was last modified.

        Returns ``None`` when the file does not exist.
        """
        path = self._cache_dir / FILE_NAME
        if not path.is_file():
            return None
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return None
        try:
            # Never negative: on Windows a file written just now can carry a time a fraction ahead of time.time()
            return max(0.0, time.time() - mtime)
        except OSError:
            return None

    # -- load --------------------------------------------------------------

    def load(self) -> bool:
        """Read cache files from disk and build the search index.

        Returns ``True`` if data is available after loading, ``False`` when
        files are missing or corrupt (a warning is logged in that case).
        """
        fil_path = self._cache_dir / FILE_NAME
        mat_path = self._cache_dir / MATERIALS_FILE

        if not fil_path.is_file():
            _log.debug("Cache file %s not found", fil_path)
            return False

        # Read raw filaments
        try:
            with open(fil_path, "r", encoding="utf-8") as fh:
                raw: list[dict] = json.load(fh)
        except (json.JSONDecodeError, OSError) as exc:
            _log.warning("Failed to read cache file %s: %s", fil_path, exc)
            return False

        if not isinstance(raw, list):
            _log.warning("Cache file %s does not contain a list", fil_path)
            return False

        # Normalise
        entries: list[dict] = []
        for item in raw:
            n = normalize(item)
            if n is not None:
                entries.append(n)

        self._entries = entries
        self._by_id = {e["id"]: e for e in entries}

        # Build search index (we precompute lower-case tokens)
        self._search_index = list(entries)

        # Read materials (optional)
        self._materials = {}
        if mat_path.is_file():
            try:
                with open(mat_path, "r", encoding="utf-8") as fh:
                    mat_raw: list[dict] = json.load(fh)
                if isinstance(mat_raw, list):
                    for m in mat_raw:
                        name = m.get("material")
                        dens = m.get("density")
                        if name and dens is not None:
                            self._materials[name.lower()] = float(dens)
            except (json.JSONDecodeError, OSError) as exc:
                _log.warning("Failed to read materials file %s: %s", mat_path, exc)

        self._loaded = True
        return True

    # -- update ------------------------------------------------------------

    async def update(
        self, session: aiohttp.ClientSession, timeout: float = 90
    ) -> int:
        """Download the latest SpoolmanDB data from the web.

        The method fetches both the filaments and materials URLs, validates
        that the filaments payload is a non-empty list of dicts, writes both
        files atomically via a temporary file and :func:`os.replace`, then
        calls :meth:`load`.

        Parameters
        ----------
        session : aiohttp.ClientSession
            An active aiohttp session.
        timeout : float
            Total timeout in seconds for the HTTP requests (default 90).

        Returns
        -------
        int
            The number of normalised entries loaded after the update.

        Raises
        ------
        CatalogError
            On any network, JSON, or data-validation failure.  The previous
            cache files are preserved untouched.
        """
        # Fetch filaments ---------------------------------------------------
        try:
            async with session.get(
                SOURCE_URL, timeout=aiohttp.ClientTimeout(total=timeout)
            ) as resp:
                resp.raise_for_status()
                raw_fil: Any = await resp.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError,
                json.JSONDecodeError) as exc:
            raise CatalogError(
                f"Failed to fetch filaments from {SOURCE_URL}: {exc}"
            ) from exc

        # Validate filaments
        if not isinstance(raw_fil, list) or not raw_fil:
            raise CatalogError(
                "Filaments data is not a non-empty list"
            )
        if not all(isinstance(e, dict) for e in raw_fil):
            raise CatalogError(
                "Not every element in the filaments list is a dict"
            )

        # Fetch materials ---------------------------------------------------
        raw_mat: Any = None
        try:
            async with session.get(
                MATERIALS_URL, timeout=aiohttp.ClientTimeout(total=timeout)
            ) as resp:
                resp.raise_for_status()
                raw_mat = await resp.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError,
                json.JSONDecodeError) as exc:
            _log.warning(
                "Failed to fetch materials from %s: %s; continuing without",
                MATERIALS_URL,
                exc,
            )

        # Write filaments atomically ---------------------------------------
        try:
            self._cache_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise CatalogError(f"Failed to create cache directory {self._cache_dir}: {exc}") from exc
        tmp = tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            suffix=".tmp",
            dir=self._cache_dir,
            delete=False,
        )
        tmp_path = Path(tmp.name)
        try:
            json.dump(raw_fil, tmp, ensure_ascii=False)
            tmp.close()
            os.replace(str(tmp_path), str(self._cache_dir / FILE_NAME))
        except OSError as exc:
            # Clean up temp file on error
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise CatalogError(
                f"Failed to write {FILE_NAME}: {exc}"
            ) from exc

        # Write materials atomically if we have them -----------------------
        if raw_mat is not None:
            tmp2 = tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                suffix=".tmp",
                dir=self._cache_dir,
                delete=False,
            )
            tmp2_path = Path(tmp2.name)
            try:
                json.dump(raw_mat, tmp2, ensure_ascii=False)
                tmp2.close()
                os.replace(str(tmp2_path), str(self._cache_dir / MATERIALS_FILE))
            except OSError as exc:
                try:
                    tmp2_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise CatalogError(
                    f"Failed to write {MATERIALS_FILE}: {exc}"
                ) from exc

        # Reload -----------------------------------------------------------
        self.load()
        return self.count

    # -- search ------------------------------------------------------------

    def search(
        self, query: str = "", material: str = "", limit: int = 30
    ) -> list[dict]:
        """Search the catalogue.

        Case-insensitive token search: every whitespace-separated token of
        *query* must appear in the entry's manufacturer, name (which carries
        the colour, e.g. "Dark Green") or material. A German colour word
        also matches its English names ("schwarz" → "black", see COLOR_WORDS).

        If *material* is given, the entry material must equal it
        case-insensitively, or start with it followed by a non-letter
        (so ``"PLA"`` matches ``"PLA+"`` but ``"PET"`` does not match
        ``"PETG"``).

        Ranking (by score): entries whose manufacturer starts with the first
        query token first, then shorter names, then alphabetically.

        Parameters
        ----------
        query : str
            Free-text query (space-separated tokens).
        material : str
            Optional material filter.
        limit : int
            Maximum number of results (default 30).

        Returns
        -------
        list[dict]
            Normalised entries matching the query.
        """
        if not self._loaded:
            return []

        result: list[dict] = []
        query_tokens = query.lower().split()
        material_lower = material.lower().strip()

        for entry in self._search_index:
            # Material filter
            if material_lower:
                entry_mat: str = (entry.get("material") or "").lower()
                if entry_mat == material_lower:
                    pass  # exact match
                elif entry_mat.startswith(material_lower):
                    # Must be followed by a non-letter to avoid "PET" -> "PETG"
                    rest = entry_mat[len(material_lower):]
                    if rest and rest[0].isalpha():
                        continue
                else:
                    continue

            # Token filter
            if query_tokens:
                haystack = (
                    (entry.get("manufacturer") or "").lower() + " "
                    + (entry.get("name") or "").lower() + " "
                    + (entry.get("material") or "").lower() + " "
                )
                if not all(_token_matches(token, haystack) for token in query_tokens):
                    continue

            result.append(entry)

        # Rank
        first_token = query_tokens[0] if query_tokens else ""

        def _rank(e: dict) -> tuple:
            mfr: str = e.get("manufacturer") or ""
            name: str = e.get("name") or ""
            # manufacturer starts with first token
            mfr_prefix = 0 if mfr.lower().startswith(first_token) else 1
            return (mfr_prefix, len(name), mfr.lower(), name.lower())

        result.sort(key=_rank)

        return result[:limit]

    # -- get ---------------------------------------------------------------

    def get(self, entry_id: str) -> dict | None:
        """Return the normalised entry for *entry_id*, or ``None``."""
        return self._by_id.get(entry_id)

    # -- density -----------------------------------------------------------

    def density(self, material: str) -> float | None:
        """Look up the density of *material* from the materials table.

        Matching is case-insensitive.
        """
        if not self._loaded:
            return None
        return self._materials.get(material.lower().strip())

    # -- manufacturers -----------------------------------------------------

    def manufacturers(self) -> list[str]:
        """Sorted list of unique manufacturer names."""
        if not self._loaded:
            return []
        seen: set[str] = set()
        result: list[str] = []
        for e in self._entries:
            m = e.get("manufacturer")
            if m and m not in seen:
                seen.add(m)
                result.append(m)
        result.sort()
        return result

    # -- sizes -------------------------------------------------------------

    def sizes(
        self, manufacturer: str, material: str = ""
    ) -> list[tuple[float, float | None]]:
        """Distinct ``(weight, spool_weight)`` pairs for *manufacturer*.

        Parameters
        ----------
        manufacturer : str
            Case-insensitive manufacturer name.
        material : str
            Optional case-insensitive material filter.

        Returns
        -------
        list[tuple[float, float | None]]
            Sorted by weight.
        """
        if not self._loaded:
            return []
        mfr_lower = manufacturer.lower().strip()
        mat_lower = material.lower().strip() if material else ""
        pairs: set[tuple[float, float | None]] = set()
        for e in self._entries:
            if (e.get("manufacturer") or "").lower() != mfr_lower:
                continue
            if mat_lower:
                em = (e.get("material") or "").lower()
                if em != mat_lower:
                    # Also check prefix match like in search
                    if em.startswith(mat_lower):
                        rest = em[len(mat_lower):]
                        if rest and rest[0].isalpha():
                            continue
                    else:
                        continue
            w = e.get("weight")
            sw = e.get("spool_weight")
            if w is not None:
                pairs.add((w, sw))
        result = sorted(pairs, key=lambda x: x[0])
        return result
