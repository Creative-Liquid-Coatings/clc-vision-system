"""Insights - baselines per check, suggested limits, red flags, cycle-time phases (clcvision/insights/baselines.py)."""
from __future__ import annotations

import pytest

from clcvision.insights.baselines import (
    check_baselines,
    cycle_phases,
    limits_text,
    load_results,
    program_checks,
    suggest_side,
    tool_limits,
)
from clcvision.insights.stats import finite, histogram, norm_margin, percentile, summary
from clcvision.model.program import CameraRole, Limits, Program, ToolSpec
from clcvision.model.results import InspectionResult, ToolResult
from clcvision.model.status import ToolStatus, TotalStatus


def prog(lo: float = 1800.0, hi: float | None = None) -> Program:
    return Program(number=5, revision=3, name="Clip panel", cameras=[CameraRole(role="main")], tools=[
        ToolSpec(id="clip", type="presence.area", name="Clip seated", fixture=None,
                 limits={"area_px": Limits(lo=lo, hi=hi, unit="px")}),
        ToolSpec(id="note", type="presence.area", name="Report only", fixture=None, gating=False,
                 limits={"area_px": Limits(lo=0.0, unit="px")})])


def res(iid: int, area: float, *, total: TotalStatus | None = None, status: ToolStatus | None = None,
        timings: dict | None = None, **kw) -> InspectionResult:
    ok = area >= 1800
    status = status if status is not None else (ToolStatus.OK if ok else ToolStatus.NG)
    total = total if total is not None else (TotalStatus.OK if status == ToolStatus.OK else TotalStatus.NG)
    return InspectionResult(inspection_id=iid, part_seq=iid, program_number=5, program_revision=3,
                            program_signature=0, variant=0, total=total,
                            tools=[ToolResult("clip", status, values={"area_px": area}),
                                   ToolResult("note", ToolStatus.REPORT_ONLY, values={"area_px": 1.0}, gating=False)],
                            timings_ms=timings or {}, **kw)


GOOD = [2500 + 10 * i for i in range(30)]          # 2500 .. 2790
BAD = [100, 140, 160, 900]


def history():
    rs = [res(i + 1, v) for i, v in enumerate(GOOD)]
    rs += [res(100 + i, v) for i, v in enumerate(BAD)]
    return rs


# ---------------------------------------------------------------- stats
def test_percentile_and_summary_match_the_original_definition():
    assert percentile([1, 2, 3, 4], 0.5) == 2.5
    assert percentile([5], 0.95) == 5
    s = summary([None, float("nan"), True, 1, 2, 3, 4, 5])
    assert s == {"count": 5, "min": 1, "p05": 1.2, "median": 3, "p95": 4.8, "max": 5}
    assert summary([]) is None and finite("3") is None and finite(True) is None


def test_histogram_shares_edges_and_includes_limits():
    h = histogram({"ok": [10, 11, 12], "ng": [1]}, bins=4, extra=(0, 20))
    assert h["edges"][0] == 0 and h["edges"][-1] == 20
    assert sum(h["counts"]["ok"]) == 3 and sum(h["counts"]["ng"]) == 1
    assert histogram({"ok": []}) is None
    assert histogram({"ok": [5, 5]})["edges"][0] < 5         # zero spread still gives a usable range


def test_norm_margin_is_the_studio_definition():
    assert norm_margin(3000, 1800, 4200) == pytest.approx(1.0)
    assert norm_margin(1900, 1800, None) == pytest.approx(100 / 1800)
    assert norm_margin(1.0, None, 2.5) == pytest.approx(0.6)
    assert norm_margin(100, 1800, None) < 0 and norm_margin(1, None, None) is None


def test_limits_text_reads_like_an_operator_would_say_it():
    assert limits_text(1800, 4200, "px") == "1800 to 4200 px"
    assert limits_text(0.6, None) == "at least 0.6"
    assert limits_text(None, 2.5, "dE") == "at most 2.5 dE"
    assert limits_text(None, None) == "no limit"


# ---------------------------------------------------------------- suggestions
def test_suggestion_halfway_when_good_and_bad_separate():
    s = suggest_side("lo", [float(v) for v in GOOD], [100.0, 140.0, 160.0, 900.0], 1800.0)
    assert s["available"] and s["separated"]
    assert s["bad_edge"] < s["suggested"] < s["good_edge"]
    # reported values are rounded to 5 significant digits for display
    assert s["margin_to_ok"] == pytest.approx(s["good_edge"] - s["suggested"], rel=1e-3)
    assert s["margin_to_ng"] == pytest.approx(s["suggested"] - s["bad_edge"], rel=1e-3)
    assert s["ok_rejected_by_suggestion"] == 0 and s["ng_missed_by_suggestion"] == 0
    assert s["ok_beyond_current"] == 0 and s["current_margin_to_ok"] > 0


def test_no_suggestion_when_good_and_bad_overlap():
    s = suggest_side("lo", [10, 11, 12, 13, 14, 15], [12, 13, 14], 9)
    assert s["available"] and s["separated"] is False and s["suggested"] is None
    assert "overlap" in s["basis"]


def test_few_rejects_give_half_spread_margin_and_few_good_parts_give_nothing():
    s = suggest_side("hi", [1.0, 1.1, 1.2, 1.3, 1.4], [], 2.5)
    assert s["suggested"] > s["good_edge"] and s["margin_to_ng"] is None
    assert s["margin_to_ok"] == pytest.approx(max(0.5 * (s["good_edge"] - 1.02), 0.03 * s["good_edge"]), rel=0.2)
    assert suggest_side("lo", [1.0, 2.0], [], 0.5)["available"] is False


# ---------------------------------------------------------------- baselines
def test_effective_limits_include_tool_defaults():
    loc = ToolSpec(id="loc", type="locate.pattern", fixture=None)
    assert tool_limits(loc)["score"].lo == pytest.approx(0.6)
    checks = program_checks(prog())
    assert [c["key"] for c in checks] == ["clip.area_px", "note.area_px"] and checks[0]["unit"] == "px"


def test_check_baselines_split_ok_failed_and_other_rejects():
    rs = history() + [res(200, 2600.0, total=TotalStatus.NG)]       # NG part, but this check passed
    b = check_baselines(rs, prog())
    clip = b["checks"][0]
    assert b["counts"]["ok"] == 30 and b["counts"]["ng"] == 5 and b["counts"]["revisions"] == [3]
    assert clip["ok"]["count"] == 30 and clip["ng_failed"]["count"] == 4 and clip["ng_other"]["count"] == 1
    assert clip["good_range"] == [clip["ok"]["p05"], clip["ok"]["p95"]]
    assert sum(clip["histogram"]["counts"]["ok"]) == 30
    assert clip["suggestion"]["lo"]["separated"] is True and "hi" not in clip["suggestion"]
    assert not [f for f in clip["flags"] if f["severity"] == "bad"]


def test_red_flags_near_limit_overlap_and_outside_limits():
    rs = [res(i + 1, v) for i, v in enumerate(GOOD[:10])]
    rs += [res(50, 1850.0)]                                           # good part 2.8 % above the limit
    rs += [res(60, 1500.0, status=ToolStatus.OK, total=TotalStatus.OK)]  # judged under an older, looser limit
    rs += [res(70 + i, v, status=ToolStatus.NG, total=TotalStatus.NG) for i, v in enumerate([1700, 1750, 1790])]
    rs += [res(80, 2600.0, status=ToolStatus.NG, total=TotalStatus.NG)]  # tool NG, value inside: not a failure here
    kinds = {f["kind"]: f for f in check_baselines(rs, prog())["checks"][0]["flags"]}
    assert 50 in kinds["near_limit"]["ids"] and "false rejects" in kinds["near_limit"]["text"]
    assert kinds["ok_outside_limits"]["ids"] == [60]
    assert kinds["overlap"]["severity"] == "bad"


def test_few_results_flag_and_no_history():
    b = check_baselines([res(1, 2500.0)], prog())
    assert any(f["kind"] == "few_results" for f in b["checks"][0]["flags"])
    empty = check_baselines([], prog())
    assert empty["counts"]["results"] == 0 and empty["checks"][0]["ok"] is None


def test_not_evaluated_and_error_values_are_ignored():
    rs = history() + [res(300, 5.0, status=ToolStatus.ERROR, total=TotalStatus.NOT_EVALUATED)]
    b = check_baselines(rs, prog())
    assert b["counts"]["other"] == 1 and b["checks"][0]["ng_failed"]["count"] == 4


# ---------------------------------------------------------------- loading
class Station:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def results(self, limit=50, offset=0, filters=None):
        self.calls.append((limit, offset, dict(filters or {})))
        return self.rows[offset:offset + limit]


def test_load_results_pages_filters_and_drops_challenges():
    rows = [res(i, 2500.0) for i in range(1200, 0, -1)]
    rows.insert(3, res(9999, 2500.0, challenge_part="CH-1"))
    other = res(8888, 2500.0)
    other.program_number = 6
    rows.insert(5, other)
    st = Station(rows)
    got = load_results(st, 5, limit=1100)
    assert len(got) == 1100 and all(r.program_number == 5 and r.challenge_part is None for r in got)
    assert st.calls[0][2] == {"program": 5, "program_number": 5} and len(st.calls) == 3
    assert len(load_results(Station([res(1, 1.0, is_test=True)]), 5, include_test=False)) == 0


# ---------------------------------------------------------------- cycle time
def test_cycle_phases_median_p90_and_notes():
    rs = [res(i, 2500.0, timings={"grab": 40.0 + i, "process": 10.0, "evidence": 30.0, "cycle": 100.0 + i})
          for i in range(20)]
    rs.append(res(99, 2500.0, timings={"settings": 2100.0, "grab": 45.0, "process": 11.0, "cycle": 2200.0}))
    out = cycle_phases(rs)
    by = {p["phase"]: p for p in out["phases"]}
    assert set(by) == {"settings", "grab", "process", "evidence", "cycle"}
    assert by["process"]["median_ms"] == 10.0 and by["grab"]["p90_ms"] >= by["grab"]["median_ms"]
    assert by["settings"]["count"] == 1
    text = " ".join(out["notes"])
    assert "changeover" in text and "evidence" in text.lower()
    assert cycle_phases([])["phases"] == []
