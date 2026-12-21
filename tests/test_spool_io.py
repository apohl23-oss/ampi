"""Filament library as a file: export, CSV for a spreadsheet, checks of an uploaded file and the import plan."""

import csv
import io
import json
from types import SimpleNamespace

import pytest

from ampi import spool_io
from ampi.db import Database
from ampi.materials import DEFAULT_MATERIALS, normalize_materials
from ampi.spool_io import LibraryError, USER_FIELDS, export_library, parse, plan_import, to_csv
from ampi.spools import SpoolStore


@pytest.fixture(autouse=True)
def english(monkeypatch):
    """The tests check the English source texts; the German catalog is checked by test_i18n."""
    monkeypatch.setattr(spool_io, "tr", lambda text, **params: text.format(**params) if params else text)


def store(tmp_path, name="ampi.db"):
    return SpoolStore(Database(tmp_path / name))


def as_file(doc):
    return json.dumps(doc).encode()


def library(spools=None, **extra):
    return {"format": spool_io.FORMAT, "version": 1, "spools": [] if spools is None else spools, **extra}


def existing(store_):
    return store_.list() + store_.list(archived=True)


def has_tag(entry):
    return "tag" in entry


def test_round_trip_keeps_every_field(tmp_path):
    src = store(tmp_path, "src.db")
    src.create({"name": "Gradient Deckel", "vendor": "Polymaker", "material": "PLA", "color": "#AA0000",
                "colors": ["#AA0000", "#00BB00"], "color_type": "gradient", "color_name": "Green, for the lid",
                "diameter": 1.75, "density": 1.24, "net_weight": 1000, "spool_weight": 190, "remaining": 812.5,
                "price": "24,90", "price_currency": "EUR", "source": "shop", "notes": "Gr\u00fcn, f\u00fcr Deckel"})
    kept = src.create({"name": "Old PETG", "vendor": "Sunlu", "material": "PETG", "color": "#00BB00",
                       "net_weight": 1000, "remaining": 0, "price": "19.99", "price_currency": "USD",
                       "spool_weight": 150, "density": 1.27, "source": "gift"})
    src.archive(kept["id"])
    src.create({"name": "Plain", "vendor": "eSun", "material": "PLA", "color": "#1A1A1A"})
    doc = export_library(src.list() + src.list(archived=True), None, app_version="9.9", exported="2026-12-20")
    parsed = parse(as_file(doc))
    dst = store(tmp_path, "dst.db")
    plan = plan_import(parsed, existing=[], printers={"u1"}, materials=None, mode="add")
    assert plan.counts["new"] == 3 and dst.apply_import(plan.creates, plan.updates) == 3
    before = sorted(src.list() + src.list(archived=True), key=lambda s: s["name"])
    after = sorted(existing(dst), key=lambda s: s["name"])
    assert [s["name"] for s in before] == [s["name"] for s in after]
    assert not ({"id", "created", "updated"} & set(doc["spools"][0]))
    for a, b in zip(before, after):
        assert {k: a.get(k) for k in USER_FIELDS} == {k: b.get(k) for k in USER_FIELDS}
    gradient = [s for s in after if s["name"] == "Gradient Deckel"][0]
    assert gradient["colors"] == ["#AA0000", "#00BB00"] and gradient["price"] == 24.9
    assert gradient["notes"] == "Gr\u00fcn, f\u00fcr Deckel" and gradient["color_type"] == "gradient"


def test_export_with_and_without_assignments_and_tags(tmp_path):
    st = store(tmp_path)
    st.create({"name": "A", "printer_id": "u1", "slot": "0"}, tag="rfid:ABCDEF0123")
    st.create({"name": "B"})
    plain = export_library(st.list() + st.list(archived=True), None, app_version="1", exported="x")
    assert all(not ({"printer_id", "slot", "tag"} & set(s)) for s in plain["spools"])
    assert "materials" not in plain
    full = export_library(st.list(), {"hold_min": 20, "profiles": [DEFAULT_MATERIALS[0]]}, app_version="1",
                          exported="x", assignments=True, tags=True)
    assert (full["spools"][0]["printer_id"], full["spools"][0]["slot"]) == ("u1", "0")
    assert full["spools"][0]["tag"] == "rfid:ABCDEF0123"
    assert full["spools"][1]["printer_id"] == "" and not has_tag(full["spools"][1])
    assert full["materials"]["hold_min"] == 20 and full["materials"]["profiles"][0]["name"] == "PLA"
    assert full["format"] == spool_io.FORMAT and full["version"] == 1 and full["spools"][0]["archived"] == 0
    assert set(full["spools"][0]) == set(USER_FIELDS) | {"printer_id", "slot", "tag"}


def test_csv_for_a_spreadsheet():
    doc = export_library([{"name": "=1+1", "vendor": "V", "material": "PLA", "colors": ["#AA0000", "#00BB00"],
                           "net_weight": 1000.0, "remaining": 812.5, "price": 24.9, "notes": None, "archived": 0},
                          {"name": "B", "net_weight": 1000, "remaining": 0, "archived": 1, "printer_id": "u1",
                           "slot": "2", "tag": "rfid:AB12"}],
                         None, app_version="1", exported="x", assignments=True, tags=True)
    raw = to_csv(doc)
    assert raw.startswith(b"\xef\xbb\xbf") and raw.endswith(b"\r\n") and raw.count(b"\r\n") == 3
    assert b"\n" not in raw.replace(b"\r\n", b"")
    rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), delimiter=","))
    assert rows[0] == list(USER_FIELDS) + ["printer_id", "slot", "tag"]
    first = dict(zip(rows[0], rows[1]))
    assert first["name"] == "'=1+1" and first["colors"] == "#AA0000 #00BB00" and first["notes"] == ""
    assert first["net_weight"] == "1000" and first["remaining"] == "812.5" and first["price"] == "24.9"
    assert first["printer_id"] == "" and first["tag"] == "" and first["archived"] == "0"
    text = to_csv(doc, decimal_comma=True).decode("utf-8-sig")
    assert text.splitlines()[0].startswith("name;vendor;")
    rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=";"))
    first = dict(zip(rows[0], rows[1]))
    assert first["remaining"] == "812,5" and first["price"] == "24,9" and first["net_weight"] == "1000"
    assert first["colors"] == "#AA0000 #00BB00" and first["name"] == "'=1+1"
    plain = to_csv(export_library([{"name": "A"}], None, app_version="1", exported="x"))
    assert list(csv.reader(io.StringIO(plain.decode("utf-8-sig"))))[0] == list(USER_FIELDS)


@pytest.mark.parametrize("raw,text", [
    (as_file(library()), None),
    (b"\xef\xbb\xbf" + as_file(library()), None),
    (as_file({"format": "other", "version": 1}), "not an AMPI filament library"),
    (b"not json", "not an AMPI filament library"),
    (b"\xff\xfe" + "{}".encode("utf-16-le"), "not an AMPI filament library"),
    (b"[1, 2]", "not an AMPI filament library"),
    (as_file({"format": spool_io.FORMAT, "version": 2}), "format version 2"),
    (as_file({"format": spool_io.FORMAT, "version": "x"}), "not an AMPI filament library"),
    (as_file({"format": spool_io.FORMAT, "version": 0}), "not an AMPI filament library"),
    (as_file({"format": spool_io.FORMAT, "version": 1, "spools": {}}), "not an AMPI filament library"),
    (as_file({"format": spool_io.FORMAT, "version": 1, "materials": []}), "not an AMPI filament library"),
    (b"", "The file is empty."),
    (b"  \n\t ", "The file is empty."),
])
def test_parse_checks(raw, text):
    if text is None:
        assert parse(raw)["spools"] == []
        return
    with pytest.raises(LibraryError) as error:
        parse(raw)
    assert text in str(error.value)


def test_parse_limits(monkeypatch):
    shown = []

    def shown_tr(text, **params):
        shown.append(text.format(**params))
        return shown[-1]
    monkeypatch.setattr(spool_io, "tr", shown_tr)
    monkeypatch.setattr(spool_io, "MAX_BYTES", 20 * 1024 * 1024)
    with pytest.raises(LibraryError):
        parse(raw=b"x" * (20 * 1024 * 1024 + 1))
    assert shown[-1] == "The file is larger than 20 MB."
    monkeypatch.undo()
    monkeypatch.setattr(spool_io, "tr", shown_tr)
    assert spool_io.MAX_BYTES == 5 * 1024 * 1024
    with pytest.raises(LibraryError):
        parse(raw=b"x" * (spool_io.MAX_BYTES + 1))
    assert shown[-1] == "The file is larger than 5 MB."
    monkeypatch.setattr(spool_io, "MAX_SPOOLS", 2)
    with pytest.raises(LibraryError):
        parse(as_file(library([{"name": "A"}, {"name": "B"}, {"name": "C"}])))
    assert shown[-1] == "The file has more than 2 spools."
    assert len(parse(as_file(library([{"name": "A"}, {"name": "B"}])))["spools"]) == 2


def test_messages_in_english():
    with pytest.raises(LibraryError, match="The file is not an AMPI filament library."):
        parse(b"{}")
    with pytest.raises(LibraryError, match="Unknown import mode: hijack"):
        plan_import(library(), existing=[], printers=set(), materials=None, mode="hijack")


def test_merge_matches_case_and_spaces(tmp_path):
    st = store(tmp_path)
    a = st.create({"name": "PLA Red", "vendor": "Sunlu", "material": "PLA", "color": "#AA0000", "remaining": 1000})
    old = st.create({"name": "PETG Blue", "vendor": "Sunlu", "material": "PETG", "color": "#0000AA",
                     "remaining": 0})
    st.archive(old["id"])
    doc = library([{"name": "  pla   red ", "vendor": "SUNLU", "material": "pla", "color": "#aa0000",
                    "remaining": 400},
                   {"name": "PETG Blue", "vendor": "Sunlu", "material": "PETG", "color": "#0000aa",
                    "remaining": 10, "archived": 0},
                   {"name": "New One", "vendor": "eSun", "material": "PLA", "color": "#111111"}])
    plan = plan_import(doc, existing=existing(st), printers=set(), materials=None, mode="merge")
    assert plan.counts == {"new": 1, "updated": 2, "skipped": 0, "materials_new": 0, "materials_updated": 0}
    assert [i for i, _ in plan.updates] == [a["id"], old["id"]]
    st.apply_import(plan.creates, plan.updates)
    updated = {spool_id: row for spool_id, row in plan.updates}
    assert updated[a["id"]]["remaining"] == 400 and updated[old["id"]]["archived"] == 0
    assert st.get(a["id"])["remaining"] == 400                          # the id stays, the file's values win
    assert st.get(old["id"])["remaining"] == 10 and st.get(old["id"])["archived"] == 0
    assert "pla red" in sorted(s["name"] for s in st.list())


def test_a_spool_is_matched_only_once(tmp_path):
    st = store(tmp_path)
    a = st.create({"name": "A", "vendor": "V", "material": "PLA", "color": "#111111"})
    doc = library([{"name": "A", "vendor": "V", "material": "PLA", "color": "#111111", "remaining": 1},
                   {"name": "a", "vendor": "v", "material": "PLA", "color": "#111111", "remaining": 2}])
    plan = plan_import(doc, existing=existing(st), printers=set(), materials=None, mode="merge")
    assert plan.counts["updated"] == 1 and plan.counts["new"] == 1
    assert plan.updates[0][0] == a["id"] and plan.creates[0]["remaining"] == 2


def test_replace_and_rollback(tmp_path):
    st = store(tmp_path)
    st.create({"name": "Old", "printer_id": "u1", "slot": "0"})
    plan = plan_import(library([{"name": "Fresh", "net_weight": 750}]), existing=existing(st), printers={"u1"},
                       materials=None, mode="replace")
    assert plan.replace and st.apply_import(plan.creates, plan.updates, replace=plan.replace) == 1
    assert [s["name"] for s in st.list()] == ["Fresh"] and st.list(archived=True) == []
    fresh = st.list()[0]
    assert fresh["net_weight"] == 750 and fresh["remaining"] == 750

    before = existing(st)
    with pytest.raises(Exception):
        st.apply_import([{"name": "Good"}, {"name": object()}], [], replace=True)
    assert existing(st) == before
    assert st.list()[0]["id"] == fresh["id"]


def test_assignments(tmp_path):
    st = store(tmp_path)
    a = st.create({"name": "A", "vendor": "V", "material": "PLA", "color": "#111111", "printer_id": "u1",
                   "slot": "0"})
    doc = library([{"name": "B", "printer_id": "u1", "slot": "0"},
                   {"name": "C", "printer_id": "mk4", "slot": "1"},
                   {"name": "D", "printer_id": "x1c", "slot": "1"}])
    plan = plan_import(doc, existing=existing(st), printers={"u1", "x1c"}, materials=None, mode="add",
                       assignments=True)
    assert plan.creates[0]["printer_id"] == "u1" and plan.creates[0]["slot"] == "0"
    assert "printer_id" not in plan.creates[1] and "slot" not in plan.creates[1]   # no printer such as that
    st.apply_import(plan.creates, plan.updates)
    assert st.in_slot("u1", "0")["name"] == "B" and st.get(a["id"])["slot"] == ""
    assert st.in_slot("x1c", "1")["name"] == "D"

    st.assign(a["id"], "x1c", "3")                    # the spool A the file merges into sits in another slot now
    ignored = plan_import(library([{"name": "A", "vendor": "V", "material": "PLA", "color": "#111111",
                                    "printer_id": "x1c", "slot": "7"}]), existing=existing(st),
                          printers={"u1", "x1c"}, materials=None, mode="merge", assignments=False)
    assert ignored.warnings == [] and ignored.updates[0][0] == a["id"]
    # The plan copies the current row, so printer_id/slot are unset in `data` and normalize() keeps the spool's
    # own slot ("x1c"/"3"): the file's slot is ignored, the merged spool keeps its slot
    assert ignored.updates[0][1].get("printer_id") == "x1c" and ignored.updates[0][1].get("slot") == "3"
    assert ignored.updates[0][1].get("name") == "A"


def test_tags(tmp_path):
    st = store(tmp_path)
    old = st.create({"name": "Old"}, tag="rfid:OLD1")
    doc = library([{"name": "New", "tag": "rfid:NEW1"}, {"name": "Bad", "tag": "not a tag"},
                   {"name": "Copy", "tag": "rfid:OLD1"}, {"name": "Again", "tag": "rfid:NEW1"}])
    plan = plan_import(doc, existing=existing(st), printers=set(), materials=None, mode="add", tags=True)
    by_name = {c.get("name"): c for c in plan.creates}
    assert by_name["New"].get("tag") == "rfid:NEW1"
    assert all(not has_tag(by_name[n]) for n in ("Bad", "Copy", "Again") if n in by_name)
    assert len(plan.warnings) == 3 and "not valid" in plan.warnings[0]
    off = plan_import(doc, existing=existing(st), printers=set(), materials=None, mode="add", tags=False)
    assert all(not has_tag(c) for c in off.creates) and off.warnings == []
    merge = plan_import(library([{"name": "Old", "tag": "rfid:OLD1"}]), existing=existing(st), printers=set(),
                        materials=None, mode="merge", tags=True)
    assert merge.warnings == [] and merge.updates[0][0] == old["id"]
    st.apply_import(merge.creates, merge.updates)
    assert st.get(old["id"])["tag"] == "rfid:OLD1"
    clash = plan_import(library([{"name": "Other", "tag": "rfid:OLD1"}]), existing=existing(st), printers=set(),
                        materials=None, mode="merge", tags=True)
    assert len(clash.warnings) == 1 and not has_tag(clash.creates[0])
    replace = plan_import(library([{"name": "Other", "tag": "rfid:NEW9"}]), existing=existing(st), printers=set(),
                          materials=None, mode="replace", tags=True)
    assert replace.warnings == [] and replace.creates[0].get("tag") == "rfid:NEW9"
    taken = plan_import(library([{"name": "Other", "tag": "rfid:OLD1"}]), existing=existing(st), printers=set(),
                        materials=None, mode="replace", tags=True)
    assert taken.warnings == [] and taken.creates[0]["tag"] == "rfid:OLD1"     # replace deletes the old spools
    twice = plan_import(library([{"name": "P", "tag": "rfid:P1"}, {"name": "Q", "tag": "rfid:P1"}]),
                        existing=[], printers=set(), materials=None, mode="add", tags=True)
    assert len(twice.warnings) == 1 and not has_tag(twice.creates[1])


def test_currency():
    plan = plan_import(library([{"name": "A", "price": 24.9}, {"name": "B", "price": 5, "price_currency": "usd"},
                                {"name": "C", "price": 3, "price_currency": " XYZ "},
                                {"name": "D", "price_currency": "EUR"}, {"name": "E", "price": ""}]),
                               existing=[], printers=set(), materials=None, mode="add", currency="USD")
    assert plan.creates[0]["price_currency"] == "USD" and plan.creates[1]["price_currency"] == "USD"
    assert plan.creates[2]["price"] == 3 and plan.creates[2]["price_currency"] == ""
    assert plan.creates[3]["price_currency"] == "EUR" and plan.creates[3].get("price") is None
    assert any(c.get("price_currency") == "USD" for c in plan.creates[1:])
    assert len(plan.warnings) == 1 and "XYZ" in plan.warnings[0] and plan.warnings[0].startswith("C: ")


def test_materials():
    current = {"hold_min": 15, "profiles": [dict(DEFAULT_MATERIALS[0]), dict(DEFAULT_MATERIALS[3])]}
    changed = dict(DEFAULT_MATERIALS[0], nozzle=230)

    def plan(section, mode, **kwargs):
        return plan_import(library(materials=section), existing=[], printers=set(), materials=current,
                           mode=mode, **kwargs)

    add = plan({"hold_min": 90, "profiles": [changed, DEFAULT_MATERIALS[1]]}, "add")
    assert [p["name"] for p in add.materials["profiles"]] == ["PLA", "PETG", "PLA Silk"]
    assert add.materials["profiles"][0]["nozzle"] == 220 and add.materials["hold_min"] == 15
    assert (add.counts["materials_new"], add.counts["materials_updated"]) == (1, 0)
    merge = plan({"profiles": [changed, DEFAULT_MATERIALS[1]]}, "merge")
    assert [p["name"] for p in merge.materials["profiles"]] == ["PLA", "PETG", "PLA Silk"]
    assert merge.materials["profiles"][0]["nozzle"] == 230
    assert (merge.counts["materials_new"], merge.counts["materials_updated"]) == (1, 1)
    replace = plan({"hold_min": 40, "profiles": [DEFAULT_MATERIALS[4]]}, "replace")
    assert replace.materials == normalize_materials({"hold_min": 40, "profiles": [DEFAULT_MATERIALS[4]]})
    assert replace.counts["materials_new"] == 1
    assert plan({"profiles": [DEFAULT_MATERIALS[1]]}, "add", with_materials=False).materials is None
    assert plan_import(library(), existing=[], printers=set(), materials=current, mode="merge").materials is None
    same = plan_import(library(materials=current), existing=[], printers=set(), materials=current, mode="replace")
    assert same.materials is None


def test_non_dict_entries_and_summary():
    plan = plan_import(library(["x", 3, {"name": "A"}]), existing=[], printers=set(), materials=None, mode="add")
    assert plan.counts["skipped"] == 2 and plan.counts["new"] == 1 and len(plan.warnings) == 2
    assert plan.warnings[0].startswith("Entry 1") and plan.summary()["warnings"] == plan.warnings
    plan.warnings = [f"note {i}" for i in range(53)]
    summary = plan.summary()
    assert len(summary["warnings"]) == 51 and summary["warnings"][-1] == "… and 3 more notes."
    assert summary["new"] == 1 and summary["skipped"] == 2


def test_unknown_mode():
    with pytest.raises(LibraryError, match="Unknown import mode: mix"):
        plan_import(library(), existing=[], printers=set(), materials=None, mode="mix")


def test_equal_spools_are_matched_one_to_one(tmp_path):
    """Two equal spools here and two equal entries in the file: both are updated, none is added."""
    st = store(tmp_path)
    first = st.create({"name": "A", "vendor": "V", "material": "PLA", "color": "#111111"})
    second = st.create({"name": "A", "vendor": "V", "material": "PLA", "color": "#111111"})
    doc = library([{"name": "A", "vendor": "V", "material": "PLA", "color": "#111111", "remaining": 1},
                   {"name": "A", "vendor": "V", "material": "PLA", "color": "#111111", "remaining": 2}])
    plan = plan_import(doc, existing=existing(st), printers=set(), materials=None, mode="merge")
    assert plan.counts["updated"] == 2 and plan.counts["new"] == 0
    assert [spool_id for spool_id, _ in plan.updates] == [first["id"], second["id"]]


def test_an_updated_spool_takes_its_slot_too(tmp_path):
    """A merged spool that moves into a slot takes the spool that sat there out, as a new one does."""
    st = store(tmp_path)
    sitting = st.create({"name": "Sitting", "printer_id": "u1", "slot": "2"})
    moving = st.create({"name": "Moving", "vendor": "V", "material": "PLA", "color": "#222222"})
    doc = library([{"name": "Moving", "vendor": "V", "material": "PLA", "color": "#222222",
                    "printer_id": "u1", "slot": "2"}])
    plan = plan_import(doc, existing=existing(st), printers={"u1"}, materials=None, mode="merge", assignments=True)
    assert st.apply_import(plan.creates, plan.updates) == 1
    assert st.in_slot("u1", "2")["id"] == moving["id"]
    assert (st.get(sitting["id"])["printer_id"], st.get(sitting["id"])["slot"]) == ("", "")


def test_equal_spools_are_told_apart_by_tag_and_slot(tmp_path):
    """Two equal spools, one read in an AMS by its RFID tag: the file's entries go back to the same spools, whatever
    their order, and the tag and slot stay where they were."""
    st = store(tmp_path)
    plain = st.create({"name": "A", "vendor": "V", "material": "PLA", "color": "#111111"})
    tagged = st.create({"name": "A", "vendor": "V", "material": "PLA", "color": "#111111", "printer_id": "x1c",
                        "slot": "0"}, tag="rfid:ABC1")
    spool = {"name": "A", "vendor": "V", "material": "PLA", "color": "#111111"}
    doc = library([dict(spool, remaining=5, tag="rfid:ABC1", printer_id="x1c", slot="0"), dict(spool, remaining=7)])
    plan = plan_import(doc, existing=existing(st), printers={"x1c"}, materials=None, mode="merge",
                       assignments=True, tags=True)
    assert plan.warnings == [] and plan.counts["updated"] == 2
    assert dict(plan.updates) == {tagged["id"]: plan.updates[0][1], plain["id"]: plan.updates[1][1]}
    st.apply_import(plan.creates, plan.updates)
    assert st.get(tagged["id"])["remaining"] == 5 and st.get(tagged["id"])["tag"] == "rfid:ABC1"
    assert st.in_slot("x1c", "0")["id"] == tagged["id"] and st.get(plain["id"])["remaining"] == 7
    by_slot = plan_import(library([dict(spool, remaining=1, printer_id="x1c", slot="0"), dict(spool, remaining=2)]),
                          existing=existing(st), printers={"x1c"}, materials=None, mode="merge")
    assert [spool_id for spool_id, _ in by_slot.updates] == [tagged["id"], plain["id"]]


def test_replacing_materials_with_the_same_counts_nothing():
    current = normalize_materials({})
    plan = plan_import(library(materials=current), existing=[], printers=set(), materials=current, mode="replace")
    assert plan.materials is None and (plan.counts["materials_new"], plan.counts["materials_updated"]) == (0, 0)


def test_deeply_nested_json_is_no_library():
    with pytest.raises(LibraryError, match="not an AMPI filament library"):
        parse(b"[" * 100000 + b"]" * 100000)


def test_colour_name_is_part_of_the_merge_key(tmp_path):
    st = store(tmp_path)
    st.create({"name": "Matte", "vendor": "V", "material": "PLA", "color_name": "Sand"})
    olive = st.create({"name": "Matte", "vendor": "V", "material": "PLA", "color_name": "Olive"})
    plan = plan_import(library([{"name": "Matte", "vendor": "V", "material": "PLA", "color_name": "olive",
                                 "remaining": 10}]), existing=existing(st), printers=set(), materials=None,
                       mode="merge")
    assert [spool_id for spool_id, _ in plan.updates] == [olive["id"]]


def test_an_unknown_rest_in_the_file_keeps_the_weighed_rest(tmp_path):
    """normalize() treats a missing rest as a full new spool; a merge must not refill a spool that way."""
    st = store(tmp_path)
    half = st.create({"name": "Half", "vendor": "V", "material": "PLA", "net_weight": 1000, "remaining": 400})
    doc = library([{"name": "Half", "vendor": "V", "material": "PLA", "remaining": None, "notes": "checked"},
                   {"name": "New", "remaining": None, "net_weight": 750}])
    plan = plan_import(doc, existing=existing(st), printers=set(), materials=None, mode="merge")
    st.apply_import(plan.creates, plan.updates)
    assert st.get(half["id"])["remaining"] == 400 and st.get(half["id"])["notes"] == "checked"
    assert plan.creates[0]["remaining"] == 750                         # a new spool is still full


def test_own_export_merged_back_changes_nothing(tmp_path, monkeypatch):
    """The export lists spools as the page shows them (latest change first), the merge pairs equal spools oldest
    first: the file must list them oldest first too, or merging a library's own export swaps the rests."""
    clock = iter(range(1000, 2000))                   # Windows' clock ticks every 15 ms: give every write its own time
    monkeypatch.setattr("ampi.spools.time", SimpleNamespace(time=lambda: next(clock)))
    st = store(tmp_path)
    spool = {"name": "Sunlu PETG", "vendor": "Sunlu", "material": "PETG", "color": "#EFF0F1"}
    older = st.create(dict(spool, remaining=850))
    newer = st.create(dict(spool, remaining=900))
    st.update(newer["id"], {"notes": "weighed again"})           # changed last: first in list(), first in the file
    assert [s["id"] for s in st.list()] == [newer["id"], older["id"]]
    doc = parse(as_file(export_library(st.list(), None, app_version="9.9", exported="2026-12-21")))
    plan = plan_import(doc, existing=existing(st), printers=set(), materials=None, mode="merge")
    st.apply_import(plan.creates, plan.updates)
    assert (st.get(older["id"])["remaining"], st.get(newer["id"])["remaining"]) == (850, 900)
    assert st.get(older["id"])["notes"] == "" and st.get(newer["id"])["notes"] == "weighed again"
