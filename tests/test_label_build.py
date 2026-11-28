"""Lane LABEL: the builder's label / clip / colour planning and teaching, the scan's label fields, zoom planning."""
import json
from types import SimpleNamespace

import pytest

from clcvision.inspect import auto_label, autoroute, partmap
from clcvision.inspect.detect import zoomread
from clcvision.model.program import CameraRole, Program, ROISpec, ToolSpec
from clcvision.model.status import ToolStatus


def test_label_need_from_the_label_size():
    # the live label: 26.5 mm short side -> 1.27 mm letters -> 18 px letters need ~14 px/mm (overview 1.44 px/mm)
    need, letter = autoroute.label_need([75.7, 38.2], 1.44)
    assert 1.2 <= letter <= 1.35 and 13.0 <= need <= 15.0
    need2, letter2 = autoroute.label_need(None, 1.44)
    assert letter2 == autoroute.LETTER_MM and need2 == pytest.approx(autoroute.LETTER_PX / autoroute.LETTER_MM)
    assert autoroute.label_need([75.7, 38.2], 1.44, 0.6)[0] == need                 # 'quick' never lowers it
    assert autoroute.label_need([75.7, 38.2], 1.44, 1.5)[0] == pytest.approx(1.5 * need)
    big, _ = autoroute.label_need([600, 400], 1.44)                                   # huge print: the old floor
    assert big == autoroute.NEED_PX_PER_MM["label"]


def test_zoomread_plans_readable_letters_for_a_label():
    pm = {"features": []}
    lab = {"type": "label", "size_px": [84.0, 48.0], "details": {}, "polygon": [], "content": None}
    need = zoomread.feature_need(pm, lab)
    assert need["kind"] == "text" and need["target_px"] == zoomread.LETTER_PX
    assert 7.0 <= need["factor"] <= 9.0 and not need["readable_now"]
    lab["details"]["letter_px"] = 15.0                                               # measured on a close-up
    assert zoomread.feature_need(pm, lab)["factor"] == pytest.approx(1.2)


def test_reading_of_takes_the_label_fields():
    fields = {"hand": "RH", "colour_name": "MIDNIGHT", "part_number": "PT01216409-B-002", "serial": "000039"}
    pm2 = {"features": [{"type": "label", "details": {"fields": fields, "label_lines": ["RH MIDNIGHT"],
                                                        "letter_px": 15.0}}], "summary": {}}
    rd = zoomread.reading_of(pm2)
    assert rd["fields"] == fields and rd["read"] and "PT01216409-B-002" in rd["part_numbers"]
    pm = {"features": [{"id": "F002", "type": "label", "details": {}}], "summary": {}}
    zoomread.merge_reading(pm, "F002", rd, {"capture_id": "c1", "factor": 8.1})
    assert pm["summary"]["label_fields"][0]["fields"]["part_number"] == "PT01216409-B-002"


def test_label_fields_in_words():
    t = partmap.label_fields_text({"hand": "RH", "colour_name": "MIDNIGHT", "part_number": "PT01216409-B-002",
                                   "prod_date": "26241", "serial": "000039"})
    assert t == "RH MIDNIGHT, part number PT01216409-B-002 (date 26241, serial 000039)"
    assert partmap.label_fields_text({"code": "x"}) == ""


def _prog(paint=True):
    tools = [ToolSpec(id="locator", type="locate.cad", name="Part", roi=ROISpec(shape="rect", cx=0, cy=0, w=10, h=10),
                      params={"part_numbers": ["PT01356769"]})]
    res = {}
    if paint:
        tools.append(ToolSpec(id="paint", type="color.id", name="Paint colour", fixture="locator",
                              roi=ROISpec(shape="rect", cx=0, cy=0, w=4, h=4), params={"expected": "Part colour"}))
        res["colors"] = [{"name": "Part colour", "L": 20.6, "a": 14.2, "b": 3.4}]
    prog = Program(number=950, name="t", part_numbers=["PT01356769"], cameras=[CameraRole(role="main")],
                   tools=tools, resources=res)
    prog.tools.append(auto_label.label_tool_spec(prog, "main", "locator", ROISpec(shape="rect", cx=0, cy=0, w=5, h=5)))
    return prog


def _res(tid, status=ToolStatus.OK, **values):
    return SimpleNamespace(tool_id=tid, status=status, values=values)


def _fake_runs(reads, paint=(20.5, 14.6, 3.6), fail_field=None):
    calls = {"n": 0}

    def run(prog, sets):
        calls["n"] += 1
        out = []
        for f in reads:
            checks = [{"field": k, "ok": not (fail_field == k and calls["n"] > 1), "read": f.get(k)}
                      for k in auto_label.lf.parse_expected(prog.tool("label").params["expected"])]
            bad = any(c["ok"] is False for c in checks)
            out.append({"label": _res("label", ToolStatus.NG if bad else ToolStatus.OK, fields=json.dumps(f),
                                      text="RH MIDNIGHT / ...", letter_px=17.0, ocr_ms=180.0, code="26241A63034581AW000039",
                                      checks=json.dumps(checks)),
                        "paint": _res("paint", L=paint[0], a=paint[1], b=paint[2])})
        return out
    return run


GOOD = {"hand": "RH", "colour_name": "MIDNIGHT", "part_number": "PT01216409-B-002", "tool": "M05364", "mfg": "A",
        "prod_date": "26241", "serial": "000039"}


def test_teach_label_from_good_rounds(monkeypatch):
    rounds = [dict(GOOD), dict(GOOD, serial="000040", part_number="PTO1216409-8-002"), dict(GOOD, serial="000041")]
    monkeypatch.setattr(auto_label, "_run", _fake_runs(rounds))
    prog, rows, notes = _prog(), {"label": {"id": "label"}, "paint": {"id": "paint"}}, []
    rep = auto_label.teach_label(prog, [{}, {}, {}], rows, notes, "PT01356769", "RH")
    t = prog.tool("label")
    assert t.params["expected"][0].startswith("part_number=") and "hand=RH" in t.params["expected"]
    assert "colour_name=MIDNIGHT" in t.params["expected"] and len(t.params["expected"]) == 3   # tool, mfg recorded
    assert t.params["part_labels"] == ["PT01356769=" + rep["expected"]["part_number"]]
    assert t.params["colour_families"] == ["MIDNIGHT=black"]
    assert prog.tool("paint").params["expected"] == "MIDNIGHT (black)"
    assert prog.resources["colors"][0]["name"] == "MIDNIGHT (black)"
    assert rep["rounds"] == 3 and rep["colour_family"] == "black" and rep["letter_px"] == 17.0
    assert "must match" in rows["label"]["check"] and any("Label checked" in n for n in notes)
    assert {f["field"]: f["judged"] for f in rep["fields"]}["serial"] is False


def test_teach_label_drops_a_field_that_fails_a_good_round(monkeypatch):
    monkeypatch.setattr(auto_label, "_run", _fake_runs([dict(GOOD)] * 2, fail_field="colour_name"))
    prog, notes = _prog(), []
    rep = auto_label.teach_label(prog, [{}, {}], {}, notes, "PT01356769", "RH")
    assert "colour_name" in rep["dropped_fields"]
    assert not any(e.startswith("colour_name=") for e in prog.tool("label").params["expected"])


def test_teach_label_colour_conflict_turns_the_cross_check_off(monkeypatch):
    monkeypatch.setattr(auto_label, "_run", _fake_runs([dict(GOOD)] * 2, paint=(92.0, 0.0, 2.0)))
    prog, notes = _prog(), []
    auto_label.teach_label(prog, [{}, {}], {}, notes, "PT01356769", "RH")
    assert prog.tool("label").params["colour_tool"] == ""
    assert any("paint measures white" in n for n in notes)


def test_teach_label_without_a_paint_tool_names_nothing(monkeypatch):
    monkeypatch.setattr(auto_label, "_run", _fake_runs([dict(GOOD)]))
    prog = _prog(paint=False)
    assert prog.tool("label").params["colour_tool"] == ""
    rep = auto_label.teach_label(prog, [{}], {}, [], "PT01356769", "RH")
    assert rep["rounds"] == 1


def test_label_fallback_keeps_the_code():
    t = ToolSpec(id="label", type="label.read", name="Label contents", roi=ROISpec(shape="rect", cx=0, cy=0, w=5, h=5))
    notes, rows = [], {"label": {}}
    auto_label.label_fallback(t, _res("label", ToolStatus.NG, code="26241A63034581AW000039", letter_px=7.0),
                              rows, notes)
    assert t.type == "code.read" and t.params["expected_regex"]
    assert "letters 7 px" in notes[0] and "15 px" in notes[0]


def test_clip_summary_counts_drawing_reachable_and_checked():
    sites = [{"id": "clip_1", "kind": "clip", "name": "Clip 1", "visible": True, "enabled": True},
             {"id": "clip_2", "kind": "clip", "name": "Clip 2", "visible": True, "enabled": True},
             {"id": "clip_3", "kind": "clip", "name": "Clip 3", "visible": False, "enabled": False,
              "why_off": "hidden behind the part"},
             {"id": "mount_hole_1", "kind": "hole"}]
    prog = _prog()
    prog.tools.append(ToolSpec(id="clip_1", type="compare.template", name="c1", roi=ROISpec(shape="rect", cx=0, cy=0,
                                                                                             w=5, h=5)))
    s = auto_label.clip_summary(sites, prog)
    assert (s["drawing"], s["reachable"], s["checked"]) == (3, 2, 1)
    assert "Clip 3: hidden behind the part" in s["text"]


def test_results_csv_has_the_label_text_column():
    import datetime as dt

    from clcvision.reports.data import Filters, Row
    from clcvision.reports.export import results_csv

    class Src:
        def __init__(self, labels):
            self.labels = labels

        def rows(self, f):
            yield Row(1, "2026-11-28T18:00:00+00:00", 102, 2, 1, None, None, 5300.0, "main")
            yield Row(2, "2026-11-28T18:01:00+00:00", 102, 2, 1, None, None, 5400.0, "main")

        def values_by_result(self, f):
            return iter(())

        def label_texts(self, f):
            return self.labels

    f = Filters(dt.datetime(2026, 11, 28, tzinfo=dt.UTC), dt.datetime(2026, 11, 29, tzinfo=dt.UTC))
    cfg = SimpleNamespace(tz=dt.UTC)
    rep = {"values": [], "pareto": []}
    out = "".join(results_csv(rep, Src({1: "RH MIDNIGHT / Item # PT01216409-B-002"}), f, cfg, None)).splitlines()
    assert out[0].endswith(",label_text") and out[1].endswith("RH MIDNIGHT / Item # PT01216409-B-002")
    assert out[2].endswith(",")                                   # a result without a label read: empty cell
    plain = "".join(results_csv(rep, Src({}), f, cfg, None)).splitlines()
    assert "label_text" not in plain[0]                            # no label reads: the CSV is as before
