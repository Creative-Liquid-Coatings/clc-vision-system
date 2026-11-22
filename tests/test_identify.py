"""Automatic program identification (insights/identify.py) and auto-select on trigger (runtime/autoselect.py)."""
from __future__ import annotations

from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from clcvision.engine import teach_tool
from clcvision.insights.identify import Identifier, pick_colour, pick_locator
from clcvision.model.status import ToolStatus
from clcvision.runtime.autoselect import IDENTIFY_TOOL_ID, KV_AUTO_SELECT, AutoSelect
from clcvision.runtime.services import ServiceError
from clcvision.store.db import KV_ACTIVE_PROGRAM
from clcvision.testing.programs import program, roi_rect, tool, with_outcome
from clcvision.testing.synth import make_part_image
from tests.test_runtime_fakes import Rig, make_program

S = 4.0


def part_a(center=(320, 240), angle=0.0, seed=0, **kw):
    return make_part_image(640, 480, px_per_mm=S, center=center, angle_deg=angle, seed=seed, **kw).image


def part_b(dx=0, dy=0):
    img = np.full((480, 640), 40, np.uint8)
    cv2.circle(img, (320 + dx, 240 + dy), 80, 210, -1)
    cv2.rectangle(img, (290 + dx, 150 + dy), (350 + dx, 330 + dy), 25, -1)
    cv2.circle(img, (380 + dx, 200 + dy), 14, 120, -1)
    return img


def located(number: int, name: str, img) -> object:
    prog = program(tool("loc", "locate.pattern", roi_rect(80, 60, 70, 50)))
    prog = prog.model_copy(update={"number": number, "name": name})
    return with_outcome(prog, teach_tool(prog, "loc", [{"main": img}]))


@pytest.fixture(scope="module")
def progs():
    return located(1, "Part A", part_a(seed=1)), located(2, "Part B", part_b())


def test_locator_is_the_tool_the_program_hangs_on(progs):
    a, _ = progs
    assert pick_locator(a).id == "loc"
    assert pick_locator(program(tool("p", "presence.area", roi_rect(10, 10, 5, 5)))) is None
    assert pick_colour(a, pick_locator(a)) is None


def test_the_program_whose_part_is_in_view_wins(progs):
    ident = Identifier()
    out = ident.identify(part_a(center=(300, 250), angle=4.0, seed=5), list(progs))
    assert out["best"]["number"] == 1 and out["confidence"] >= 0.6 and out["decided_by"] == "locator"
    assert out["candidates"][0]["stage"] == "full" and out["candidates"][0]["pose"]["x"] == pytest.approx(300, abs=3)
    assert "Matched program 1" in out["text"] and out["evaluated"] == 2
    out = ident.identify(part_b(dx=-25, dy=15), list(progs))
    assert out["best"]["number"] == 2 and out["confidence"] >= 0.6


def test_coarse_to_fine_rescores_at_full_resolution(progs):
    ident = Identifier(max_side=320, verify_top=2)
    out = ident.identify(part_a(center=(300, 250), angle=4.0, seed=5), list(progs))
    top = out["candidates"][0]
    assert out["best"]["number"] == 1 and top["stage"] == "fine" and top["coarse_score"] is not None
    assert top["pose"]["x"] == pytest.approx(300, abs=3) and top["pose"]["y"] == pytest.approx(250, abs=3)
    single = Identifier(max_side=None).identify(part_a(center=(300, 250), angle=4.0, seed=5), list(progs))
    assert top["score"] == pytest.approx(single["candidates"][0]["score"], abs=0.03)


def test_two_programs_for_the_same_part_are_ambiguous(progs):
    a, b = progs
    twin = a.model_copy(update={"number": 3, "name": "Part A twin"})
    out = Identifier().identify(part_a(seed=7), [a, twin, b])
    assert out["best"]["number"] in (1, 3) and out["confidence"] < 0.3 and out["text"].startswith("Ambiguous")


def test_no_part_in_view_and_programs_without_locator(progs):
    blank = np.full((480, 640), 40, np.uint8)
    out = Identifier().identify(blank, list(progs))
    assert out["best"] is None and out["confidence"] == 0.0 and "No program's locator" in out["text"]
    bare = program(tool("p", "presence.area", roi_rect(10, 10, 5, 5))).model_copy(update={"number": 9})
    out = Identifier().identify(blank, [bare])
    assert out["skipped"][0]["number"] == 9 and "no locator" in out["skipped"][0]["reason"]
    assert out["text"].startswith("No program can be identified")


def test_role_images_and_missing_role(progs):
    out = Identifier().identify({"main": part_a(seed=3)}, list(progs))
    assert out["best"]["number"] == 1
    out = Identifier().identify({"side": part_a(seed=3), "top": part_a(seed=4)}, list(progs))
    assert out["best"] is None and all("no image for camera role" in s["reason"] for s in out["skipped"])


def test_probes_are_cached_per_content(progs):
    a, _ = progs
    ident = Identifier()
    assert ident.probe(a) is ident.probe(a)
    changed = a.model_copy(update={"name": "renamed"})
    assert ident.probe(changed) is not ident.probe(a)


def test_parallel_and_serial_agree_and_stop_score_exits_early(progs):
    a, b = progs
    many = [a, b] + [b.model_copy(update={"number": n}) for n in (4, 5, 6)]
    img = part_a(seed=11)
    par = Identifier(workers=4).identify(img, many)
    ser = Identifier(workers=1).identify(img, many)
    assert par["best"] == ser["best"] and par["confidence"] == ser["confidence"]
    early = Identifier(workers=1).identify(img, many, stop_score=0.5, prefer=1)
    assert early["early_exit"] and early["evaluated"] < len(many) and early["best"]["number"] == 1


def test_colour_check_breaks_a_locator_tie():
    orange = [part_a(mode="bgr", seed=s) for s in range(3)]
    blue = [part_a(mode="bgr", patch_bgr=(200, 90, 40), seed=10 + s) for s in range(3)]
    base = located(1, "x", orange[0])
    loc, templates = base.tools[0], base.resources["templates"]

    def variant(number: int, name: str, imgs) -> object:
        colour = tool("paint", "color.id", roi_rect(80, 50, 12, 5), params={"expected": name})
        prog = program(loc, colour, resources={"templates": templates}).model_copy(update={"number": number, "name": name})
        return with_outcome(prog, teach_tool(prog, "paint", [{"main": i} for i in imgs]))

    p_orange, p_blue = variant(11, "orange", orange), variant(12, "blue", blue)
    assert pick_colour(p_blue, pick_locator(p_blue)).id == "paint"
    out = Identifier().identify(part_a(mode="bgr", patch_bgr=(200, 90, 40), seed=21), [p_orange, p_blue])
    assert out["best"]["number"] == 12 and out["decided_by"] == "colour" and out["confidence"] >= 0.6
    out = Identifier().identify(part_a(mode="bgr", seed=22), [p_orange, p_blue])
    assert out["best"]["number"] == 11 and out["decided_by"] == "colour"


# ---------------------------------------------------------------- auto-select on trigger
class Stub:
    def __init__(self, number: int | None, confidence: float) -> None:
        self.number, self.confidence, self.calls = number, confidence, []

    def identify(self, image, programs, stop_score=None, prefer=None):
        self.calls.append((sorted(p.number for p in programs), prefer))
        best = None if self.number is None else {"number": self.number, "revision": 1, "name": f"P{self.number}"}
        return {"best": best, "confidence": self.confidence, "margin": 0.2, "decided_by": "locator",
                "candidates": [{"number": self.number or 0, "score": 0.93}], "text": "No program's locator found the part."}


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path, mode="test")
    r.activate(make_program(8))
    r.station.load_program(7, "setup-user")
    yield r
    r.close()


def enable(rig, stub, **kw):
    rig.station.auto_select.identifier = stub
    rig.station.auto_select.update({"enabled": True, **kw}, "eve", mode="test", may_allow_production=False)


def ident_tool(result):
    return next((t for t in result.tools if t.tool_id == IDENTIFY_TOOL_ID), None)


def test_auto_select_is_off_by_default(rig):
    stub = Stub(8, 0.9)
    rig.station.auto_select.identifier = stub
    assert rig.station.auto_select.settings() == {"enabled": False, "min_confidence": 0.6, "allow_in_production": False}
    r = rig.station.trigger(test=True, user="u")
    assert r.program_number == 7 and ident_tool(r) is None and stub.calls == []


def test_confident_match_switches_program_and_records_the_decision(rig):
    stub = Stub(8, 0.9)
    enable(rig, stub)
    r = rig.station.trigger(test=True, user="u")
    assert r.program_number == 8 and stub.calls == [([7, 8], 7)]
    t = ident_tool(r)
    assert t.status == ToolStatus.REPORT_ONLY and not t.gating
    assert t.values["action"] == "switched" and t.values["from_program"] == 7 and t.values["program"] == 8
    assert "identify" in r.timings_ms and int(r.total) == 1
    assert rig.store.kv_get(KV_ACTIVE_PROGRAM) == 8
    events = [(e["event"], e["user"]) for e in rig.audit.recent(20)]
    assert ("station.program_select", "auto-select") in events and ("station.auto_select", "eve") in events
    assert rig.store.get_result(r.inspection_id).tools[-1].values["action"] == "switched"   # stored with the result


def test_low_confidence_keeps_the_current_program(rig):
    enable(rig, Stub(8, 0.4))
    r = rig.station.trigger(test=True, user="u")
    t = ident_tool(r)
    assert r.program_number == 7 and t.values["action"] == "kept" and "below the minimum" in t.message
    assert rig.store.kv_get(KV_ACTIVE_PROGRAM) == 7


def test_confirmed_and_no_match(rig):
    enable(rig, Stub(7, 0.95))
    assert ident_tool(rig.station.trigger(test=True, user="u")).values["action"] == "confirmed"
    rig.station.auto_select.identifier = Stub(None, 0.0)
    r = rig.station.trigger(test=True, user="u")
    assert ident_tool(r).values["action"] == "kept" and r.program_number == 7


def test_only_active_programs_are_candidates(rig):
    rig.programs.save_draft(make_program(9), "alice")
    assert [p.number for p in rig.station.auto_select.candidates()] == [7, 8]


def test_switch_to_a_program_with_other_camera_settings_grabs_again(rig, monkeypatch):
    p8 = make_program(8)
    p8 = p8.model_copy(update={"cameras": [c.model_copy(update={"features": {"ExposureTime": 5000}}) for c in p8.cameras]})
    rig.activate(p8)
    rig.station.load_program(7, "setup-user")          # activation selected 8; start from 7 again
    monkeypatch.setattr(rig.fleet, "apply_profile", lambda *a, **k: SimpleNamespace(ok=True, mismatches={}),
                        raising=False)
    enable(rig, Stub(8, 0.9))
    before = rig.fleet.grabs
    r = rig.station.trigger(test=True, user="u")
    assert r.program_number == 8 and rig.fleet.grabs - before == 2
    assert ident_tool(r).values["action"] == "switched" and sum(t.tool_id == IDENTIFY_TOOL_ID for t in r.tools) == 1
    before = rig.fleet.grabs
    rig.station.auto_select.identifier = Stub(8, 0.9)
    r = rig.station.trigger(test=True, user="u")
    assert r.program_number == 8 and rig.fleet.grabs - before == 1 and ident_tool(r).values["action"] == "confirmed"


def test_trial_pauses_auto_select(rig):
    stub = Stub(8, 0.9)
    enable(rig, stub)
    rig.station.__dict__["trial"] = lambda: {"number": 7, "revision": 1}
    r = rig.station.trigger(test=True, user="u")
    assert ident_tool(r).values["action"] == "refused" and stub.calls == [] and r.program_number == 7


def test_settings_validation_and_production_rules(tmp_path):
    r = Rig(tmp_path, mode="run", parts=False)
    try:
        auto = r.station.auto_select
        with pytest.raises(ServiceError) as e:
            auto.update({"enabled": True}, "eve", mode="production", may_allow_production=False)
        assert e.value.code == "auto-select-production"
        with pytest.raises(ServiceError):
            auto.update({"allow_in_production": True}, "eve", mode="production", may_allow_production=False)
        with pytest.raises(ServiceError):
            auto.update({"min_confidence": 0}, "eve", mode="test", may_allow_production=False)
        with pytest.raises(ServiceError):
            auto.update({"bogus": 1}, "eve", mode="test", may_allow_production=False)
        stub = Stub(8, 0.9)
        auto.identifier = stub
        r.store.kv_set(KV_AUTO_SELECT, {"enabled": True})          # enabled earlier in Test mode
        res = r.station.trigger(user="plc")
        assert ident_tool(res).values["action"] == "refused" and stub.calls == []
        new = auto.update({"allow_in_production": True, "enabled": True}, "quinn", mode="production",
                          may_allow_production=True)
        assert new["allow_in_production"] and new["enabled"]
        res = r.station.trigger(user="plc")
        assert ident_tool(res).values["action"] in ("kept", "confirmed") and stub.calls
    finally:
        r.close()


def test_same_frame_rules():
    a, b = make_program(1), make_program(2)
    assert AutoSelect.same_frame(a, b)
    other = b.model_copy(update={"cameras": [b.cameras[0].model_copy(update={"features": {"Gain": 3}})]})
    assert not AutoSelect.same_frame(a, other)
    two = make_program(3, roles=("main", "side"))
    assert not AutoSelect.same_frame(a, two) and AutoSelect.same_frame(two, a)
