"""SpoolmanDB catalogue: normalising, cache, search and download (without network).

The fixture entries are taken from SpoolmanDB (MIT, © Donkie, github.com/Donkie/SpoolmanDB).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from yarl import URL

from ampi.spoolman_db import (
    SOURCE_URL,
    MATERIALS_URL,
    FILE_NAME,
    MATERIALS_FILE,
    ATTRIBUTION,
    CatalogError,
    normalize,
    Catalog,
)

# ---------------------------------------------------------------------------
# Fixture data – a small representative sample copied from the real file
# ---------------------------------------------------------------------------

FILAMENTS_FIXTURE: list[dict[str, Any]] = [
    # 0: regular single-colour entry with single temperatures
    {
        "id": "3d-fuel_pla+_almond_1000_175_n",
        "manufacturer": "3D-Fuel",
        "name": "Almond",
        "material": "PLA+",
        "density": 1.22,
        "weight": 1000.0,
        "spool_weight": 225,
        "spool_type": None,
        "diameter": 1.75,
        "color_hex": "CFBCAE",
        "color_hexes": None,
        "transmission_distance": None,
        "extruder_temp": 220,
        "extruder_temp_range": None,
        "bed_temp": 60,
        "bed_temp_range": None,
        "finish": None,
        "multi_color_direction": None,
        "pattern": None,
        "translucent": False,
        "glow": False,
        "country_of_origin": None,
    },
    # 1: multi-colour entry
    {
        "id": "3dhojor_pla_silkblackgold_1000_175_n",
        "manufacturer": "3DHoJor",
        "name": "Silk Black Gold",
        "material": "PLA",
        "density": 1.23,
        "weight": 1000,
        "spool_weight": 168.7,
        "spool_type": None,
        "diameter": 1.75,
        "color_hex": None,
        "color_hexes": ["080808", "FDAE49"],
        "transmission_distance": None,
        "extruder_temp": None,
        "extruder_temp_range": [210, 220],
        "bed_temp": None,
        "bed_temp_range": [45, 60],
        "finish": "glossy",
        "multi_color_direction": "coaxial",
        "pattern": None,
        "translucent": False,
        "glow": False,
        "country_of_origin": None,
    },
    # 2: entry with ranges (no single values)
    {
        "id": "3dhojor_pla_prolightblue_1000_175_n",
        "manufacturer": "3DHoJor",
        "name": "Pro Light Blue",
        "material": "PLA",
        "density": 1.25,
        "weight": 1000,
        "spool_weight": 168.7,
        "spool_type": None,
        "diameter": 1.75,
        "color_hex": "3CD0F1",
        "color_hexes": None,
        "transmission_distance": None,
        "extruder_temp": None,
        "extruder_temp_range": [205, 225],
        "bed_temp": None,
        "bed_temp_range": [45, 60],
        "finish": None,
        "multi_color_direction": None,
        "pattern": None,
        "translucent": False,
        "glow": False,
        "country_of_origin": None,
    },
    # 3: entry with single temperatures
    {
        "id": "3d-fuel_pla+_aquamarine_1000_175_n",
        "manufacturer": "3D-Fuel",
        "name": "Aquamarine",
        "material": "PLA+",
        "density": 1.22,
        "weight": 1000.0,
        "spool_weight": 225,
        "spool_type": None,
        "diameter": 1.75,
        "color_hex": "97E9EB",
        "color_hexes": None,
        "transmission_distance": None,
        "extruder_temp": 220,
        "extruder_temp_range": None,
        "bed_temp": 60,
        "bed_temp_range": None,
        "finish": None,
        "multi_color_direction": None,
        "pattern": None,
        "translucent": False,
        "glow": False,
        "country_of_origin": None,
    },
    # 4: 8-digit hex (alpha channel) – "00FFFFFF" -> "#FFFFFF"
    {
        "id": "3dxtech_hips_3dxmaxclear_1000_175_p",
        "manufacturer": "3DXTECH",
        "name": "3DXMAX\u2122 Clear",
        "material": "HIPS",
        "density": 1.04,
        "weight": 1000.0,
        "spool_weight": 340.0,
        "spool_type": "plastic",
        "diameter": 1.75,
        "color_hex": "00FFFFFF",
        "color_hexes": None,
        "transmission_distance": None,
        "extruder_temp": 227,
        "extruder_temp_range": None,
        "bed_temp": 105,
        "bed_temp_range": None,
        "finish": None,
        "multi_color_direction": None,
        "pattern": None,
        "translucent": False,
        "glow": False,
        "country_of_origin": None,
    },
    # 5: broken entry – missing id (should be filtered out)
    {
        "manufacturer": "NoName",
        "name": "Ghost",
        "material": "PETG",
        "density": 1.27,
        "weight": 500,
        "spool_weight": 150,
        "spool_type": None,
        "diameter": 1.75,
        "color_hex": "FF0000",
        "color_hexes": None,
        "extruder_temp": None,
        "extruder_temp_range": None,
        "bed_temp": None,
        "bed_temp_range": None,
        "translucent": False,
        "glow": False,
    },
    # 6: broken entry – missing manufacturer (should be filtered out)
    {
        "id": "no_mfr_001",
        "name": "No Manufacturer",
        "material": "ABS",
        "density": 1.04,
        "weight": 750,
        "spool_weight": 200,
        "spool_type": None,
        "diameter": 1.75,
        "color_hex": "0000FF",
        "color_hexes": None,
        "extruder_temp": None,
        "extruder_temp_range": None,
        "bed_temp": None,
        "bed_temp_range": None,
        "translucent": False,
        "glow": False,
    },
    # 7: broken entry – missing material (should be filtered out)
    {
        "id": "no_mat_001",
        "manufacturer": "TestCorp",
        "name": "No Material",
        "density": 1.0,
        "weight": 500,
        "spool_weight": 100,
        "spool_type": None,
        "diameter": 1.75,
        "color_hex": None,
        "color_hexes": None,
        "extruder_temp": None,
        "extruder_temp_range": None,
        "bed_temp": None,
        "bed_temp_range": None,
        "translucent": False,
        "glow": False,
    },
    # 8: PETG entry for material filter tests
    {
        "id": "test_petg_001",
        "manufacturer": "TestCorp",
        "name": "Test PETG Clear",
        "material": "PETG",
        "density": 1.27,
        "weight": 1000,
        "spool_weight": 200,
        "spool_type": "cardboard",
        "diameter": 1.75,
        "color_hex": None,
        "color_hexes": None,
        "transmission_distance": None,
        "extruder_temp": None,
        "extruder_temp_range": None,
        "bed_temp": None,
        "bed_temp_range": None,
        "finish": None,
        "multi_color_direction": None,
        "pattern": None,
        "translucent": False,
        "glow": False,
        "country_of_origin": None,
    },
    # 9: Another PLA entry to test duplicate weights
    {
        "id": "test_pla_001",
        "manufacturer": "3DHoJor",
        "name": "Another PLA",
        "material": "PLA",
        "density": 1.24,
        "weight": 500,
        "spool_weight": 100,
        "spool_type": None,
        "diameter": 1.75,
        "color_hex": "FF5733",
        "color_hexes": None,
        "transmission_distance": None,
        "extruder_temp": None,
        "extruder_temp_range": None,
        "bed_temp": None,
        "bed_temp_range": None,
        "finish": None,
        "multi_color_direction": None,
        "pattern": None,
        "translucent": False,
        "glow": False,
        "country_of_origin": None,
    },
]

MATERIALS_FIXTURE: list[dict[str, Any]] = [
    {"material": "PLA", "density": 1.24},
    {"material": "PLA+", "density": 1.22},
    {"material": "ABS", "density": 1.04},
    {"material": "PETG", "density": 1.27},
    {"material": "HIPS", "density": 1.03},
]


# ---------------------------------------------------------------------------
# Fake aiohttp response / session
# ---------------------------------------------------------------------------

class _FakeRequestInfo:
    """Minimal mock of aiohttp.RequestInfo for fake response errors."""
    def __init__(self) -> None:
        self.real_url = URL("http://fake.invalid/")  # type: ignore[no-untyped-call]
        self.url = self.real_url
        self.method = "GET"
        self.headers: dict[str, str] = {}


class FakeResponse:
    """A fake aiohttp response for testing."""

    def __init__(self, json_data: Any, status: int = 200) -> None:
        self._json_data = json_data
        self.status = status
        self._request_info = _FakeRequestInfo()
        self._history: tuple = ()

    async def __aenter__(self) -> "FakeResponse":
        return self

    async def __aexit__(self, *args: Any) -> None:
        pass

    async def json(self, content_type: Any = None) -> Any:
        return self._json_data

    def raise_for_status(self) -> None:
        if self.status >= 400:
            raise aiohttp.ClientResponseError(
                self._request_info,
                self._history,
                status=self.status,
            )


class FakeSession:
    """A fake aiohttp.ClientSession for testing."""

    def __init__(self, fil_data: Any, mat_data: Any) -> None:
        self._fil_data = fil_data
        self._mat_data = mat_data
        self._call_count = 0

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        self._call_count += 1
        if "filaments" in url:
            return FakeResponse(self._fil_data)
        elif "materials" in url:
            return FakeResponse(self._mat_data)
        return FakeResponse([], 404)


# ---------------------------------------------------------------------------
# Tests for normalize()
# ---------------------------------------------------------------------------

class TestNormalize:
    """Tests for the standalone normalize() function."""

    def test_single_colour(self) -> None:
        raw = FILAMENTS_FIXTURE[0]
        n = normalize(raw)
        assert n is not None
        assert n["id"] == "3d-fuel_pla+_almond_1000_175_n"
        assert n["manufacturer"] == "3D-Fuel"
        assert n["name"] == "Almond"
        assert n["material"] == "PLA+"
        assert n["color_hex"] == "#CFBCAE"
        assert n["color_hexes"] == []
        assert n["density"] == 1.22
        assert n["diameter"] == 1.75
        assert n["weight"] == 1000.0
        assert n["spool_weight"] == 225.0
        assert n["spool_type"] == ""
        assert n["nozzle_min"] == 220
        assert n["nozzle_max"] == 220
        assert n["bed_min"] == 60
        assert n["bed_max"] == 60
        assert n["finish"] == ""
        assert n["translucent"] is False
        assert n["glow"] is False

    def test_multi_colour(self) -> None:
        raw = FILAMENTS_FIXTURE[1]
        n = normalize(raw)
        assert n is not None
        assert n["id"] == "3dhojor_pla_silkblackgold_1000_175_n"
        # First colour from color_hexes
        assert n["color_hex"] == "#080808"
        assert n["color_hexes"] == ["#080808", "#FDAE49"]
        assert n["finish"] == "glossy"
        # Range temperatures
        assert n["nozzle_min"] == 210
        assert n["nozzle_max"] == 220
        assert n["bed_min"] == 45
        assert n["bed_max"] == 60

    def test_ranges(self) -> None:
        """Entry with extruder_temp_range / bed_temp_range only."""
        raw = FILAMENTS_FIXTURE[2]
        n = normalize(raw)
        assert n is not None
        assert n["nozzle_min"] == 205
        assert n["nozzle_max"] == 225
        assert n["bed_min"] == 45
        assert n["bed_max"] == 60

    def test_single_temperatures(self) -> None:
        """Entry with single extruder_temp / bed_temp, no range."""
        raw = FILAMENTS_FIXTURE[3]
        n = normalize(raw)
        assert n is not None
        assert n["nozzle_min"] == 220
        assert n["nozzle_max"] == 220
        assert n["bed_min"] == 60
        assert n["bed_max"] == 60

    def test_eight_digit_hex(self) -> None:
        """8-digit hex should have alpha stripped."""
        raw = FILAMENTS_FIXTURE[4]
        n = normalize(raw)
        assert n is not None
        # "00FFFFFF" -> drop "00" prefix -> "#FFFFFF"
        assert n["color_hex"] == "#FFFFFF"
        assert n["spool_type"] == "plastic"

    def test_missing_id(self) -> None:
        raw = FILAMENTS_FIXTURE[5]
        assert normalize(raw) is None

    def test_missing_manufacturer(self) -> None:
        raw = FILAMENTS_FIXTURE[6]
        assert normalize(raw) is None

    def test_missing_material(self) -> None:
        raw = FILAMENTS_FIXTURE[7]
        assert normalize(raw) is None

    def test_odd_data_never_raises(self) -> None:
        """normalize should never raise on strange input."""
        # None
        assert normalize(None) is None  # type: ignore[arg-type]
        # Empty dict
        assert normalize({}) is None
        # Wrong types
        assert normalize({"id": 123, "manufacturer": 456, "material": 789}) is not None
        # Colour with #
        n = normalize({
            "id": "x", "manufacturer": "y", "material": "z",
            "color_hex": "#FF00FF",
        })
        assert n is not None
        assert n["color_hex"] == "#FF00FF"


# ---------------------------------------------------------------------------
# Tests for Catalog
# ---------------------------------------------------------------------------

@pytest.fixture
def tmp_cache(tmp_path: Path) -> Path:
    """Return a temporary directory for cache files."""
    return tmp_path / "cache"


@pytest.fixture
def write_fixture(tmp_cache: Path) -> Path:
    """Write the test fixture filaments and materials JSON to tmp_cache."""
    tmp_cache.mkdir(parents=True, exist_ok=True)
    with open(tmp_cache / FILE_NAME, "w", encoding="utf-8") as f:
        json.dump(FILAMENTS_FIXTURE, f)
    with open(tmp_cache / MATERIALS_FILE, "w", encoding="utf-8") as f:
        json.dump(MATERIALS_FIXTURE, f)
    return tmp_cache


class TestCatalogInit:
    """Test basic Catalog initialisation and properties."""

    def test_init(self, tmp_cache: Path) -> None:
        cat = Catalog(tmp_cache)
        assert cat.loaded is False
        assert cat.count == 0
        assert cat.age() is None  # no file yet

    def test_load_success(self, write_fixture: Path) -> None:
        cat = Catalog(write_fixture)
        assert cat.load() is True
        assert cat.loaded is True
        assert cat.count == 7  # 10 entries minus 3 invalid (missing id/mfr/material)
        assert cat.age() is not None

    def test_age_returns_float(self, write_fixture: Path) -> None:
        cat = Catalog(write_fixture)
        cat.load()
        assert cat.age() is not None
        age = cat.age()
        assert isinstance(age, float)
        assert age >= 0

    def test_load_missing_file(self, tmp_cache: Path) -> None:
        cat = Catalog(tmp_cache)
        assert cat.load() is False
        assert cat.loaded is False

    def test_load_corrupt_file(self, tmp_cache: Path) -> None:
        tmp_cache.mkdir(parents=True, exist_ok=True)
        with open(tmp_cache / FILE_NAME, "w") as f:
            f.write("{invalid json}")
        cat = Catalog(tmp_cache)
        # Should log a warning and return False
        assert cat.load() is False
        assert cat.loaded is False

    def test_load_empty_list(self, tmp_cache: Path) -> None:
        tmp_cache.mkdir(parents=True, exist_ok=True)
        with open(tmp_cache / FILE_NAME, "w") as f:
            json.dump([], f)
        cat = Catalog(tmp_cache)
        assert cat.load() is True
        assert cat.count == 0


class TestCatalogGet:
    """Test Catalog.get()."""

    def test_get_existing(self, write_fixture: Path) -> None:
        cat = Catalog(write_fixture)
        cat.load()
        entry = cat.get("3d-fuel_pla+_almond_1000_175_n")
        assert entry is not None
        assert entry["manufacturer"] == "3D-Fuel"

    def test_get_missing(self, write_fixture: Path) -> None:
        cat = Catalog(write_fixture)
        cat.load()
        assert cat.get("nonexistent") is None

    def test_get_before_load(self, tmp_cache: Path) -> None:
        cat = Catalog(tmp_cache)
        assert cat.get("x") is None


class TestCatalogDensity:
    """Test Catalog.density()."""

    def test_density_found(self, write_fixture: Path) -> None:
        cat = Catalog(write_fixture)
        cat.load()
        assert cat.density("PLA") == 1.24
        assert cat.density("pla") == 1.24
        assert cat.density("PETG") == 1.27

    def test_density_not_found(self, write_fixture: Path) -> None:
        cat = Catalog(write_fixture)
        cat.load()
        assert cat.density("Nylon") is None

    def test_density_before_load(self, tmp_cache: Path) -> None:
        cat = Catalog(tmp_cache)
        assert cat.density("PLA") is None


class TestCatalogManufacturers:
    """Test Catalog.manufacturers()."""

    def test_manufacturers(self, write_fixture: Path) -> None:
        cat = Catalog(write_fixture)
        cat.load()
        mfrs = cat.manufacturers()
        assert mfrs == sorted(mfrs)  # sorted
        assert "3D-Fuel" in mfrs
        assert "3DHoJor" in mfrs
        assert "3DXTECH" in mfrs
        assert "TestCorp" in mfrs
        assert "NoName" not in mfrs  # filtered out (no id)

    def test_manufacturers_before_load(self, tmp_cache: Path) -> None:
        cat = Catalog(tmp_cache)
        assert cat.manufacturers() == []


class TestCatalogSizes:
    """Test Catalog.sizes()."""

    def test_sizes_simple(self, write_fixture: Path) -> None:
        cat = Catalog(write_fixture)
        cat.load()
        # 3D-Fuel has 2 entries both with weight=1000, spool_weight=225
        sizes = cat.sizes("3D-Fuel")
        assert sizes == [(1000.0, 225.0)]

    def test_sizes_with_material(self, write_fixture: Path) -> None:
        cat = Catalog(write_fixture)
        cat.load()
        # 3DHoJor has PLA entries with weight=1000 or 500
        sizes = cat.sizes("3DHoJor", "PLA")
        assert (1000.0, 168.7) in sizes
        assert (500.0, 100.0) in sizes

    def test_sizes_unknown_manufacturer(self, write_fixture: Path) -> None:
        cat = Catalog(write_fixture)
        cat.load()
        assert cat.sizes("NonExistent") == []

    def test_sizes_before_load(self, tmp_cache: Path) -> None:
        cat = Catalog(tmp_cache)
        assert cat.sizes("3D-Fuel") == []


class TestCatalogSearch:
    """Test Catalog.search()."""

    def test_search_simple(self, write_fixture: Path) -> None:
        cat = Catalog(write_fixture)
        cat.load()
        results = cat.search("almond")
        assert len(results) >= 1
        assert any(e["id"] == "3d-fuel_pla+_almond_1000_175_n" for e in results)

    def test_search_case_insensitive(self, write_fixture: Path) -> None:
        cat = Catalog(write_fixture)
        cat.load()
        results = cat.search("ALMOND")
        assert len(results) >= 1

    def test_search_multi_token(self, write_fixture: Path) -> None:
        cat = Catalog(write_fixture)
        cat.load()
        # "silk gold" should match "Silk Black Gold"
        results = cat.search("silk gold")
        assert any("silk" in e["name"].lower() for e in results)

    def test_search_material_filter_pla(self, write_fixture: Path) -> None:
        cat = Catalog(write_fixture)
        cat.load()
        results = cat.search(material="PLA")
        # "PLA" should match both "PLA" (exact) and "PLA+" (starts with PLA + non-letter)
        materials_found = set(e["material"] for e in results)
        assert "PLA" in materials_found
        assert "PLA+" in materials_found
        # 3DHoJor has PLA entries
        assert any(e["manufacturer"] == "3DHoJor" for e in results)

    def test_search_material_filter_pla_plus_exact(self, write_fixture: Path) -> None:
        """'PLA+' should match only PLA+ exactly."""
        cat = Catalog(write_fixture)
        cat.load()
        results = cat.search(material="PLA+")
        assert all(e["material"] == "PLA+" for e in results)

    def test_search_material_filter_petg_exact(self, write_fixture: Path) -> None:
        """'PETG' should match PETG exactly."""
        cat = Catalog(write_fixture)
        cat.load()
        results = cat.search(material="PETG")
        assert all(e["material"] == "PETG" for e in results)

    def test_search_material_filter_pet_not_petg(self, write_fixture: Path) -> None:
        """'PET' should NOT match 'PETG' because 'G' is a letter."""
        cat = Catalog(write_fixture)
        cat.load()
        results = cat.search(material="PET")
        # No PETG entries should match because 'G' after 'PET' is a letter
        assert all(e["material"] != "PETG" for e in results)

    def test_search_ranking(self, write_fixture: Path) -> None:
        """Entries whose manufacturer starts with the first token should come first."""
        cat = Catalog(write_fixture)
        cat.load()
        results = cat.search("3D")
        if len(results) >= 2:
            # "3D-Fuel" and "3DHoJor" both start with "3D"
            # They should be before "3DXTECH" (alphabetically) but all start with "3D"
            pass
        # Check that results are sorted: shorter names first, then alpha
        names = [e["name"] for e in results[:5]]
        for i in range(len(names) - 1):
            assert len(names[i]) <= len(names[i + 1])

    def test_search_limit(self, write_fixture: Path) -> None:
        cat = Catalog(write_fixture)
        cat.load()
        results = cat.search("a", limit=3)
        assert len(results) <= 3

    def test_search_empty(self, write_fixture: Path) -> None:
        cat = Catalog(write_fixture)
        cat.load()
        results = cat.search()
        # No query, no material -> all entries
        assert len(results) == 7

    def test_search_german_colour_words(self, write_fixture: Path) -> None:
        """The catalogue names colours in English; the German words find them, as the search field's example
        "z. B. Polymaker PLA Pro schwarz" promises."""
        cat = Catalog(write_fixture)
        cat.load()
        names = lambda q: sorted(e["name"] for e in cat.search(q))
        assert names("3DHoJor schwarz") == ["Silk Black Gold"]
        assert names("SCHWARZ") == names("black")                      # any case, the same as the English word
        assert names("blau") == names("hellblau") == ["Pro Light Blue"]
        assert names("hell-blau") == ["Pro Light Blue"]
        assert names("dunkelblau") == []                               # dark needs "Dark" in the name
        assert names("durchsichtig") == names("clear") != []
        assert names("weiß") == names("weiss") == []                   # no white spool in this catalogue
        assert names("almond") == ["Almond"]                           # other words as before

    def test_token_matches(self) -> None:
        from ampi.spoolman_db import _token_matches
        assert _token_matches("grün", "prusament petg galaxy green petg ")
        assert _token_matches("gruen", "x dark green y") and _token_matches("dunkelgrün", "x dark green y")
        assert not _token_matches("hellgrün", "x dark green y")
        assert _token_matches("grau", "space gray") and _token_matches("grau", "space grey")
        assert not _token_matches("dunkel", "dark") and not _token_matches("dunkelfoo", "dark foo")

    def test_search_before_load(self, tmp_cache: Path) -> None:
        cat = Catalog(tmp_cache)
        assert cat.search("test") == []


class TestCatalogUpdate:
    """Test Catalog.update() with a fake aiohttp session."""

    def test_update_success(self, tmp_cache: Path) -> None:
        async def scenario():
            cat = Catalog(tmp_cache)
            session = FakeSession(FILAMENTS_FIXTURE, MATERIALS_FIXTURE)
            count = await cat.update(session, timeout=30)
            assert count == 7
            assert cat.loaded is True
            # Verify one entry
            entry = cat.get("3d-fuel_pla+_almond_1000_175_n")
            assert entry is not None
            # Verify density lookup
            assert cat.density("HIPS") == 1.03
            # Verify the cache file was written
            assert (tmp_cache / FILE_NAME).is_file()
        asyncio.run(scenario())

    def test_update_materials_failure_logged(self, tmp_cache: Path) -> None:
        async def scenario():
            """If materials fetch fails, update should still succeed (materials optional)."""
            cat = Catalog(tmp_cache)
            # Make the materials URL fail
            class FailMatSession(FakeSession):
                def get(self, url: str, **kwargs: Any) -> FakeResponse:
                    if "materials" in url:
                        return FakeResponse([], 500)
                    return FakeResponse(FILAMENTS_FIXTURE)

            session = FailMatSession(FILAMENTS_FIXTURE, [])
            count = await cat.update(session, timeout=30)
            assert count == 7
            assert cat.loaded is True
        asyncio.run(scenario())

    def test_update_network_error(self, tmp_cache: Path) -> None:
        async def scenario():
            """Network errors should raise CatalogError and keep old cache."""
            # First load successfully
            cat = Catalog(tmp_cache)
            session = FakeSession(FILAMENTS_FIXTURE, MATERIALS_FIXTURE)
            await cat.update(session)

            # Now update with a failing session
            class FailSession:
                def get(self, url: str, **kwargs: Any) -> FakeResponse:
                    raise aiohttp.ClientError("Connection refused")

            with pytest.raises(CatalogError):
                await cat.update(FailSession(), timeout=30)

            # Old cache should still be intact
            assert cat.loaded is True
            assert cat.get("3d-fuel_pla+_almond_1000_175_n") is not None
        asyncio.run(scenario())

    def test_update_invalid_data(self, tmp_cache: Path) -> None:
        async def scenario():
            """Non-list or empty-list data should raise CatalogError."""
            cat = Catalog(tmp_cache)
            session = FakeSession("not_a_list", [])
            with pytest.raises(CatalogError):
                await cat.update(session, timeout=30)
        asyncio.run(scenario())

    def test_update_write_error_preserves_cache(self, tmp_cache: Path, monkeypatch) -> None:
        """If writing the new cache fails, update() raises CatalogError and the old cache stays."""
        async def scenario():
            cat = Catalog(tmp_cache)
            await cat.update(FakeSession(FILAMENTS_FIXTURE, MATERIALS_FIXTURE))
            before = (tmp_cache / FILE_NAME).read_bytes()

            def broken_replace(src, dst):
                raise OSError("disk full")
            monkeypatch.setattr("ampi.spoolman_db.os.replace", broken_replace)
            with pytest.raises(CatalogError):
                await cat.update(FakeSession(FILAMENTS_FIXTURE[:2], MATERIALS_FIXTURE), timeout=30)
            assert (tmp_cache / FILE_NAME).read_bytes() == before
            assert not list(tmp_cache.glob("*.tmp"))              # no temp files left behind
        asyncio.run(scenario())


    def test_update_not_a_dict_in_list(self, tmp_cache: Path) -> None:
        async def scenario():
            """When filaments list contains non-dict elements, raise."""
            cat = Catalog(tmp_cache)
            session = FakeSession([1, 2, 3], [])
            with pytest.raises(CatalogError):
                await cat.update(session, timeout=30)
        asyncio.run(scenario())



