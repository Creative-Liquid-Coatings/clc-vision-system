"""Lane TUNE: the rules that set limits from several good parts (clcvision/inspect/auto_limits.py).

Edge cases: constant values, one sample, values at a floor, a spread that reaches the fault; the 'at most' mirror;
counts; re-judging stored results; the out-of-focus suspects."""
from __future__ import annotations

import random

import pytest

from clcvision.inspect import auto_limits as al
from clcvision.model.program import Limits, Program, ROISpec, ToolSpec
from clcvision.model.results import InspectionResult, ToolResult
from clcvision.model.status import ToolStatus, TotalStatus

# open area of "Mounting hole 1" on the SAME good part, live No.102 results #841-#860 without the two out-of-focus
# runs #852 / #855 (the builder taught area_pct >= 26.91 from one picture: 5 of these were NG)
HOLE1 = [11.67, 23.3, 38.25, 37.55, 34.37, 35.33, 40.04, 28.05, 31.73, 30.49, 34.56, 39.05, 58.45, 27.47, 19.65,
         25.49, 27.73, 23.95]


def test_sigma_factor_is_the_upper_confidence_bound():
    assert al.sigma_factor(1) == 1.0
    assert al.sigma_factor(5) == pytest.approx(2.37, abs=0.01)
    assert al.sigma_factor(10) == pytest.approx(1.65, abs=0.01)
    assert al.sigma_factor(20) == pytest.approx(1.37, abs=0.01)
    assert al.sigma_factor(200) < al.sigma_factor(40) < al.sigma_factor(31) < al.sigma_factor(30)


def test_kinds():
    assert al.kind_of("presence.area", "area_pct") == "open_area"
    assert al.kind_of("compare.template", "defect_area_px") == "difference"
    assert al.kind_of("locate.pattern", "score") == "match_score"
    assert al.kind_of("locate.cad", "contrast") == "match_score"
    assert al.kind_of("inspect.silhouette", "extra_pct") == "outline_pct"
    assert al.kind_of("code.find", "count") == "count"
    assert al.kind_of("edge.position", "position_mm") is None


def test_the_live_hole_gets_the_floor_and_is_flagged():
    c = al.propose_value(HOLE1, "open_area", old=Limits(lo=26.91, unit="%"))
    assert c["lo"] == 5.0 and c["hi"] is None and c["unit"] == "%"
    assert all(v >= c["lo"] for v in HOLE1)                  # every good run passes
    assert 0.0 < c["lo"]                                      # a blocked hole (0 %) fails
    assert c["unstable"] and {"spread", "at_floor"} <= set(c["flags"])
    assert c["margin"] == pytest.approx(11.67 - 5.0)
    assert "spreads 11.67-58.45" in c["reasons"][0] and c["suggestion"]
    assert c["changed"] and c["old_lo"] == 26.91


def test_constant_values_use_the_relative_margin():
    c = al.propose_value([60.0] * 5, "open_area", old={"lo": 33.0})
    assert c["sigma"] == 0 and c["cv"] == 0
    assert c["lo"] == pytest.approx(51.0)                    # 60 - 15 %
    assert not c["unstable"] and c["margin"] == pytest.approx(9.0)


def test_one_sample_rests_on_the_margin_and_says_so():
    c = al.propose_value([40.0], "open_area", old={"lo": 22.0})
    assert c["n"] == 1 and c["lo"] == pytest.approx(34.0)    # 40 - 15 % (6) > 3 points
    assert "few" in c["flags"] and any("Only 1 good value" in n for n in c["notes"])
    c = al.propose_value([12.0], "open_area", old={"lo": 5.0})
    assert c["lo"] == pytest.approx(9.0) and not c["unstable"]   # the 3-point minimum margin, above the 5 % floor
    c = al.propose_value([8.0], "open_area", old={"lo": 5.0})
    assert c["lo"] == pytest.approx(5.0)                     # 8 - 3 points = the floor
    assert "too_close" in c["flags"] and c["unstable"]       # less than 10 points from a blocked hole


def test_values_at_the_floor_go_half_way_to_the_fault():
    good = [4.0, 4.5, 5.0, 4.2]
    c = al.propose_value(good, "open_area", old={"lo": 2.0})
    assert c["lo"] == pytest.approx(2.0)                     # (0 + 4) / 2
    assert all(v >= c["lo"] for v in good) and c["lo"] > 0.0
    assert "too_close" in c["flags"] and "at_floor" not in c["flags"] and c["unstable"]
    good = [5.0, 5.0, 5.0]                                   # exactly on the floor: still passes
    c = al.propose_value(good, "open_area", old={"lo": 2.0})
    assert c["lo"] == pytest.approx(2.5) and "too_close" in c["flags"]


def test_no_values_keeps_the_limit():
    c = al.propose_value([None, float("nan"), "x"], "open_area", old={"lo": 26.0})
    assert c["lo"] == 26.0 and not c["changed"] and "no_values" in c["flags"]


def test_difference_at_most_is_the_mirror_with_a_window_ceiling():
    win = 120.0 * 120.0
    c = al.propose_value([0.0] * 5, "difference", old={"hi": 576.0}, window_px=win)
    assert c["hi"] == pytest.approx(576.0) and c["lo"] is None and not c["unstable"]
    c = al.propose_value([100.0, 300.0, 200.0, 900.0, 150.0], "difference", old={"hi": 576.0}, window_px=win)
    assert 900.0 < c["hi"] <= 0.15 * win                     # above every good value, below the ceiling
    assert c["hi"] < 0.25 * win                              # a missing clip (a quarter of the window) fails
    c = al.propose_value([0.0, 3000.0, 100.0], "difference", old={"hi": 576.0}, window_px=win)
    assert c["hi"] == pytest.approx((3600.0 + 3000.0) / 2) and "too_close" in c["flags"]
    c = al.propose_value([10.0, 20.0], "difference", old={"hi": 50.0})   # window unknown: no fault, no ceiling
    assert c["hi"] == pytest.approx(20.0 + 3 * al.sigma_factor(2) * 7.0710678, rel=0.01)   # max + 3 x sigma_up
    assert c["fault"] is None


def test_match_scores_keep_the_wrong_picture_floor():
    good = [0.956, 0.97, 0.99, 0.996, 0.98, 0.975]
    c = al.propose_value(good, "match_score", old={"lo": 0.6})
    assert 0.45 <= c["lo"] < min(good) and not c["unstable"]
    c = al.propose_value([0.5, 0.9, 0.95, 0.7], "match_score", old={"lo": 0.6})
    assert c["lo"] == pytest.approx(0.45) and c["unstable"] and c["lo"] <= 0.5
    c = al.propose_value([1.0] * 4, "match_score", old={"lo": 0.6})
    assert c["lo"] <= 1.0 and c["lo"] == pytest.approx(0.9)


def test_outline_ceiling_is_a_step_beyond_the_worst_good():
    good = [10.0, 10.6, 9.8, 10.3, 10.1]
    c = al.propose_value(good, "outline_pct", old={"hi": 16.5})
    assert max(good) < c["hi"] <= max(good) + 4.0
    c = al.propose_value([0.0] * 6, "outline_pct", old={"hi": 1.0})
    assert c["hi"] == pytest.approx(1.0) and c["cv"] is None and not c["unstable"]
    c = al.propose_value([0.0, 0.0, 0.05, 0.0, 0.0, 0.0, 0.05, 0.0], "outline_pct", old={"hi": 1.0})
    assert c["cv"] > 1.5 and not c["unstable"]               # a huge CV round zero is no spread worth a flag
    c = al.propose_value([2.0, 9.0, 1.0, 5.0], "outline_pct", old={"hi": 5.0})
    assert c["hi"] == pytest.approx(13.0) and "at_ceiling" in c["flags"]


def test_counts_are_whole_numbers_and_one_found_is_fine():
    c = al.propose_value([1, 2, 4, 1, 3, 2], "count", old={"lo": 1})
    assert c["lo"] == 1.0 and not c["unstable"] and float(c["lo"]).is_integer()
    c = al.propose_value([3, 3, 3, 3], "count", old={"lo": 1})
    assert c["lo"] == 2.0                                    # 3 - max(0, 0.75, 1)
    c = al.propose_value([0, 2, 2], "count", old={"lo": 1})  # a good part with nothing found: cannot separate
    assert c["lo"] == 0.0 and c["unstable"] and "too_close" in c["flags"]


@pytest.mark.parametrize("seed", range(25))
def test_every_good_value_passes_and_the_fault_fails(seed):
    rnd = random.Random(seed)
    n = rnd.randint(1, 20)
    mean, sd = rnd.uniform(12, 90), rnd.uniform(0, 15)
    good = [min(100.0, max(10.5, rnd.gauss(mean, sd))) for _ in range(n)]
    c = al.propose_value(good, "open_area", old={"lo": 30.0})
    assert all(v >= c["lo"] for v in good)
    assert c["lo"] > 0.0                                     # a blocked hole reads about 0 %: NG
    s = al.propose_value([rnd.uniform(0.6, 1.0) for _ in range(n)], "match_score", old={"lo": 0.5})
    assert s["lo"] >= 0.45 and s["lo"] <= s["min"]


# ------------------------------------------------------------------------------------------------ programs
def _prog() -> Program:
    tools = [
        ToolSpec(id="locator", type="locate.pattern", name="Part found", fixture=None,
                 limits={"score": Limits(lo=0.5)}),
        ToolSpec(id="hole", type="presence.area", name="Hole open", roi=ROISpec(shape="circle", cx=0, cy=0, r=5),
                 limits={"area_pct": Limits(lo=26.91, unit="%")}),
        ToolSpec(id="pos", type="edge.position", name="Edge", limits={"position_mm": Limits(lo=-1.0, hi=1.0)}),
    ]
    return Program(number=302, revision=1, name="t", tools=tools)


def _res(rid, hole, score=0.9, pos=0.1, total=None, hole_status=None):
    hs = hole_status or (ToolStatus.OK if hole >= 26.91 else ToolStatus.NG)
    tools = [ToolResult("locator", ToolStatus.OK, {"score": score}),
             ToolResult("hole", hs, {"area_pct": hole}),
             ToolResult("pos", ToolStatus.OK, {"position_mm": pos})]
    tot = total or (TotalStatus.OK if all(t.status == ToolStatus.OK for t in tools) else TotalStatus.NG)
    return InspectionResult(rid, rid, 302, 1, 0, 0, tot, tools, is_test=True)


def test_propose_program_and_apply():
    prog = _prog()
    rs = [_res(i, v) for i, v in enumerate(HOLE1, start=1)]
    p = al.propose_program(prog, [al.tool_samples(r) for r in rs])
    keys = {c["key"]: c for c in p["checks"]}
    assert set(keys) == {"locator/score", "hole/area_pct", "pos/position_mm"}
    assert keys["pos/position_mm"]["kind"] is None and not keys["pos/position_mm"]["changed"]
    assert keys["hole/area_pct"]["lo"] == 5.0
    new, changes = al.apply(prog, p["checks"], {"hole/area_pct"})
    assert [c["key"] for c in changes] == ["hole/area_pct"]
    assert new.tool("hole").limits["area_pct"].lo == 5.0 and new.tool("hole").limits["area_pct"].unit == "%"
    assert new.tool("locator").limits["score"].lo == 0.5   # not accepted
    assert prog.tool("hole").limits["area_pct"].lo == 26.91  # the original is untouched
    # every stored result flips to OK; nothing else changes
    flips = [al.rejudge(r, prog, new) for r in rs]
    assert all(f["new"] == "OK" for f in flips)
    assert sum(1 for f in flips if f["old"] == "NG") == sum(1 for v in HOLE1 if v < 26.91) == 5
    blocked = al.rejudge(_res(99, 0.0), prog, new)
    assert (blocked["old"], blocked["new"], blocked["first_fail_new"]) == ("NG", "NG", "hole")


def test_rejudge_keeps_what_the_limits_do_not_explain():
    old = {"area_pct": Limits(lo=26.91)}
    new = {"area_pct": Limits(lo=5.0)}
    assert al.rejudge_tool(ToolStatus.NG, {"area_pct": 40.0}, old, new) == ToolStatus.NG       # NG for another reason
    assert al.rejudge_tool(ToolStatus.NG, {"area_pct": 12.0}, old, new) == ToolStatus.OK
    assert al.rejudge_tool(ToolStatus.OK, {"area_pct": 40.0}, old, {"area_pct": Limits(lo=50)}) == ToolStatus.NG
    assert al.rejudge_tool(ToolStatus.ERROR, {}, old, new) == ToolStatus.ERROR
    assert al.rejudge_tool(ToolStatus.NG, {}, old, new) == ToolStatus.NG                       # not measured
    prog = _prog()
    new_prog, _ = al.apply(prog, al.propose_program(prog, [al.tool_samples(_res(i, v)) for i, v in
                                                           enumerate(HOLE1)])["checks"])
    r = _res(7, 12.0, total=TotalStatus.NOT_EVALUATED)
    assert al.rejudge(r, prog, new_prog)["new"] == "NOT_EVALUATED"
    r = _res(8, 12.0)
    r.tools[2] = ToolResult("pos", ToolStatus.NG, {"position_mm": 3.0})
    j = al.rejudge(r, prog, new_prog)
    assert (j["old"], j["new"], j["tools"]) == ("NG", "NG", {"hole": ["NG", "OK"]})


def test_a_good_sample_that_stays_ng_is_flagged():
    prog = _prog()
    rs = [_res(i, 50.0, pos=0.1) for i in range(5)] + [_res(9, 50.0, pos=3.0)]
    rs[-1].tools[2] = ToolResult("pos", ToolStatus.NG, {"position_mm": 3.0})
    p = al.propose_program(prog, [al.tool_samples(r) for r in rs])
    pos = next(c for c in p["checks"] if c["key"] == "pos/position_mm")
    assert pos["unstable"] and "failed_good" in pos["flags"] and "NG on 1 of 6" in pos["reasons"][-1]


def test_suspects_find_the_out_of_focus_runs():
    prog = _prog()
    vals = [70.0, 71.2, 69.5, 0.0, 70.4, 68.9, 0.0, 70.8]
    s = al.suspects([(i, al.tool_samples(_res(i, v))) for i, v in enumerate(vals)], prog)
    assert set(s) == {3, 6} and "Hole open: area pct 0.00" in s[3][0]
    assert al.suspects([(i, al.tool_samples(_res(i, v))) for i, v in enumerate(vals[:3])], prog) == {}
    assert al.suspects([(i, al.tool_samples(_res(i, v))) for i, v in enumerate(HOLE1)], prog) == {}
    # a tiny wobble round a median of 0 (outline 0.04 % against 0.00 %) is not "unlike the others"
    sil = Program(number=303, revision=1, name="s", tools=[ToolSpec(id="sil", type="inspect.silhouette", name="Outline",
                                                                      limits={"missing_pct": Limits(hi=1.0)})])
    rows = [(i, {"sil": {"status": ToolStatus.OK, "values": {"missing_pct": v}, "gating": True}})
            for i, v in enumerate([0.0, 0.04, 0.0, 0.0, 0.04, 0.0, 0.0])]
    assert al.suspects(rows, sil) == {}
    rows.append((9, {"sil": {"status": ToolStatus.OK, "values": {"missing_pct": 6.0}, "gating": True}}))
    assert set(al.suspects(rows, sil)) == {9}


def test_tool_samples_reads_the_json_view():
    view = {"total": 2, "tools": [{"tool_id": "hole", "status": "NG", "values": {"area_px": 10},
                                   "checks": [{"name": "area_pct", "value": 12.5}]}]}
    s = al.tool_samples(view)
    assert s["hole"]["status"] == ToolStatus.NG and s["hole"]["values"]["area_pct"] == 12.5


def test_window_px_uses_the_role_scale():
    prog = _prog()
    assert al.window_px(prog, prog.tool("hole")) == pytest.approx(3.14159 * 25, rel=1e-3)
