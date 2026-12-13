"""Filaments with several colours: rainbow (a gradient along the filament) and dual/tri colour (side by side), in the
filament library, from SpoolmanDB and label photos, in Bambu trays (cols/ctype), in slicer files
(filament_multi_colour), and in the G-code check's colour hint and the slot proposal."""

import json

from ampi.assistant import _filament
from ampi.db import Database
from ampi.gcode_check import analyze, color_list, color_type, color_words, colors_of, set_distance
from ampi.label import parse_label
from ampi.model import Filament
from ampi.printers.bambu import BambuPrinter, _tray_colors
from ampi.spoolman_db import normalize as catalog_entry
from ampi.spools import SpoolStore
from tests.test_gcode import GOOD_BODY, ams, codes, coloured, orca_file

RAINBOW = ["#E53935", "#FB8C00", "#FDD835", "#43A047", "#1E88E5", "#8E24AA"]
BROWN = "#AF7933"            # what the printer showed for an ERYONE Silk Rainbow on 2026-12-13


# --- Colours -------------------------------------------------------------------------
def test_colour_lists_and_kinds():
    assert color_list("#ff0000 00FF00ff ;#0000FF, nonsense") == ["#FF0000", "#00FF00", "#0000FF"]
    assert color_list(["#abcdef", None, "x"]) == ["#ABCDEF"] and len(color_list(["#000000"] * 20)) == 8
    assert color_type("gradient", 3) == "gradient" and color_type("odd", 2) == "multi"
    assert color_type("gradient", 1) == "single"
    assert colors_of({"color": BROWN, "colors": []}) == [BROWN]
    assert colors_of(Filament(slot="1", label="A", color="#FF0000", colors=["#FF0000", "#000000"])) == \
        ["#FF0000", "#000000"]
    assert set_distance(["#FF0000", "#00FF00"], ["#00FE00"]) < 1 and set_distance([], ["#000000"]) is None


def test_colours_in_words():
    assert color_words({"colors": ["#FF0000", "#FFFF00", "#0000FF"], "color_type": "gradient"}) == \
        "ein Farbverlauf aus Rot, Gelb, Blau"
    assert color_words({"colors": ["#FF0000", "#111111"], "color_type": "multi"}) == "mehrfarbig Rot/Schwarz"
    assert color_words({"color": "#00AE42"}) == "Grün"
    assert color_words({"colors": ["#FF0000", "#FE0000"], "color_type": "multi"}) == "Rot"   # one name only


# --- Where they come from --------------------------------------------------------------
def test_bambu_trays_report_their_colours():
    assert _tray_colors({"cols": ["00AE42FF"], "ctype": 0}) == {}                  # one colour: nothing extra
    assert _tray_colors({"cols": ["FF0000FF", "FFFF00FF", "0000FFFF"], "ctype": 0}) == \
        {"colors": ["#FF0000", "#FFFF00", "#0000FF"], "color_type": "gradient"}   # Bambu Studio: 0 = gradient
    assert _tray_colors({"cols": ["FF0000FF", "000000FF"], "ctype": 1})["color_type"] == "multi"
    assert _tray_colors({"cols": ["FF0000FF", "000000FF"]})["color_type"] == "multi"


def test_spoolmandb_direction_and_label_photo():
    base = {"id": "x", "manufacturer": "Eryone", "material": "PLA", "name": "Silk Rainbow"}
    assert catalog_entry({**base, "color_hexes": ["FF0000", "00FF00"], "multi_color_direction": "longitudinal"})[
        "color_type"] == "gradient"
    assert catalog_entry({**base, "color_hexes": ["FF0000", "00FF00"], "multi_color_direction": "coaxial"})[
        "color_type"] == "multi"
    assert catalog_entry({**base, "color_hex": "FF0000"})["color_type"] == "single"
    label = parse_label(json.dumps({"readable": True, "material": "PLA", "color_hexes": RAINBOW,
                                    "color_type": "gradient"}))
    assert label["color_hexes"] == RAINBOW and label["color_type"] == "gradient"
    assert parse_label(json.dumps({"readable": True, "color_hexes": ["#FF0000"]}))["color_type"] == "single"


def test_spools_keep_their_colours(tmp_path):
    store = SpoolStore(Database(tmp_path / "ampi.db"))
    spool = store.create({"vendor": "ERYONE", "material": "PLA", "color_name": "Silk Rainbow",
                          "colors": RAINBOW, "color_type": "gradient", "printer_id": "a1", "slot": "1-2"})
    assert spool["colors"] == RAINBOW and spool["color"] == RAINBOW[0] and spool["color_type"] == "gradient"
    assert store.summary("a1", "1-2")["colors"] == RAINBOW
    assert store.update(spool["id"], {"remaining": 500})["colors"] == RAINBOW            # other edits keep them
    single = store.update(spool["id"], {"color": "#00AE42"})                             # one colour given
    assert single["colors"] == [] and single["color_type"] == "single" and single["color"] == "#00AE42"
    assert store.update(spool["id"], {"colors": ["#FF0000"], "color_type": "gradient"})["color_type"] == "single"


def test_an_older_database_gets_the_colour_columns(tmp_path):
    db = Database(tmp_path / "ampi.db")
    with db._lock:
        db.conn.executescript("""CREATE TABLE spools (id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL DEFAULT '', vendor TEXT NOT NULL DEFAULT '', material TEXT NOT NULL DEFAULT '',
            color TEXT NOT NULL DEFAULT '', color_name TEXT NOT NULL DEFAULT '', diameter REAL NOT NULL DEFAULT 1.75,
            density REAL, net_weight REAL NOT NULL DEFAULT 1000, spool_weight REAL, remaining REAL,
            printer_id TEXT NOT NULL DEFAULT '', slot TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '', archived INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL,
            updated REAL NOT NULL);
            INSERT INTO spools (name, color, created, updated) VALUES ('Old', '#123456', 0, 0);""")
    store = SpoolStore(db)
    old = store.list()[0]
    assert old["colors"] == [] and old["color_type"] == "single" and old["color"] == "#123456"


def test_slicer_files_with_several_colours():
    file = orca_file(GOOD_BODY, model="Bambu Lab A1 mini", types="PLA").replace(
        b"; CONFIG_BLOCK_END", b"; filament_colour = #E53935\n; filament_multi_colour = #E53935 #FDD835 #1E88E5\n"
                               b"; filament_colour_type = 0\n; CONFIG_BLOCK_END")
    tool = analyze(file, "rainbow.gcode")["tools"][0]
    assert tool["colors"] == ["#E53935", "#FDD835", "#1E88E5"] and tool["color_type"] == "gradient"
    plain = analyze(coloured(orca_file(GOOD_BODY, types="PLA"), "#00AE42"), "plain.gcode")["tools"][0]
    assert plain["colors"] == [] and plain["color_type"] == "single"


# --- What they change ------------------------------------------------------------------
def test_a_rainbow_spool_in_a_brown_slot_is_no_colour_mismatch():
    file = coloured(orca_file(GOOD_BODY, model="Bambu Lab X1 Carbon", types="PLA"), "#FDD835")    # yellow wanted
    target = ams(("PLA", BROWN), loaded=1)
    assert "other_color" in codes(analyze(file, "p.gcode", target))                  # the printer alone: brown
    target["filaments"][0]["spool"] = {"name": "ERYONE Silk Rainbow", "colors": RAINBOW, "color_type": "gradient"}
    assert not {"other_color", "no_close_color"} & codes(analyze(file, "p.gcode", target))

    white = analyze(file.replace(b"#FDD835", b"#FFFFFF"), "p.gcode", target)      # white is not in the rainbow
    hint = next(f["text"] for f in white["findings"] if f["code"] == "other_color")
    assert "ein Farbverlauf aus Rot, Orange, Gelb, Grün, Blau, Lila" in hint and " ".join(RAINBOW) in hint


def test_the_slot_proposal_counts_every_colour_of_a_tray():
    printer = BambuPrinter({"id": "b", "name": "A1", "type": "bambu", "host": "192.168.1.50", "serial": "X",
                            "access_code": "1", "model": "a1mini", "control": True}, lambda s: None)
    cyan = Filament(slot="1-1", label="AMS 1", material="PLA", color="#00ACC1", present=True)
    brown = Filament(slot="1-2", label="AMS 2", material="PLA", color=BROWN, present=True)
    printer.state.filaments = [cyan, brown]
    tool = {"index": 0, "material": "PLA", "color": "#1E88E5"}                    # blue wanted
    assert printer.slot_proposal([tool]) == {"0": "1-1"}                           # cyan is nearer than brown
    brown.spool = {"colors": RAINBOW, "color_type": "gradient"}
    assert printer.slot_proposal([tool]) == {"0": "1-2"}                           # the rainbow has blue


def test_the_assistant_names_a_rainbow_spool():
    tray = Filament(slot="1-2", label="AMS 2", material="PLA", color=BROWN, present=True,
                    spool={"colors": RAINBOW, "color_type": "gradient"})
    assert _filament(tray) == "PLA ein Farbverlauf aus Rot, Orange, Gelb, Grün, Blau, Lila"
