"""Executor: the fail-closed judgement rules of engine/contract.py, one by one."""
import threading
import time

import numpy as np
import pytest

from clcvision.engine import execute, teach_tool
from clcvision.model.geometry import Pose2D
from clcvision.model.program import CameraRole
from clcvision.model.results import ToolResult
from clcvision.model.status import ToolStatus, TotalStatus
from clcvision.testing.programs import program, roi_rect, tool, with_outcome
from clcvision.testing.synth import make_part_image
from clcvision.tools.base import register, registered_types

IMG = np.full((120, 160), 100, np.uint8)
ROI = roi_rect(10, 10, 5, 5)


class Scripted:
    """Test tool: behaviour comes from params (status, reason, raise, sleep_ms, pose, bad)."""

    def __init__(self, spec):
        self.spec = spec

    def run(self, ctx):
        p = self.spec.params
        if p.get("raise"):
            raise RuntimeError("boom inside tool")
        if p.get("sleep_ms"):
            time.sleep(p["sleep_ms"] / 1000.0)
        status = ToolStatus[p.get("status", "OK")]
        return ToolResult(tool_id="other" if p.get("bad") else self.spec.id, status=status,
                          values={"v": p.get("v", 1.0), "scale": ctx.px_per_mm},
                          reason=None if status == ToolStatus.OK else p.get("reason", 5), gating=self.spec.gating,
                          pose=Pose2D.identity(ctx.px_per_mm) if p.get("pose") else None)


if "test.scripted" not in registered_types():
    register("test.scripted")(Scripted)


def t(tool_id, fixture=None, **params):
    return tool(tool_id, "test.scripted", ROI, fixture=fixture, params=params)


def run(*tools, **kwargs):
    return execute(program(*tools), {"main": IMG}, **kwargs)


def by_id(ex):
    return {r.tool_id: r for r in ex.tools}


def test_all_ok():
    ex = run(t("a"), t("b"))
    assert ex.total == TotalStatus.OK and ex.first_fail is None and ex.reason_code is None
    assert set(ex.timings_ms) == {"a", "b", "total"}


def test_exception_becomes_error_and_not_evaluated():
    ex = run(t("a"), t("b", **{"raise": True}))
    b = by_id(ex)["b"]
    assert b.status == ToolStatus.ERROR and b.reason == 99 and "boom inside tool" in b.message
    assert ex.total == TotalStatus.NOT_EVALUATED and ex.first_fail == "b" and ex.reason_code == 299


def test_locator_ng_makes_dependents_not_executed():
    ex = run(t("loc", status="NG", reason=1, pose=True), t("dep", fixture="loc"), t("other"))
    r = by_id(ex)
    assert r["dep"].status == ToolStatus.NOT_EXECUTED and r["dep"].reason == 97 and r["dep"].values == {}
    assert r["other"].status == ToolStatus.OK
    assert ex.total == TotalStatus.NG and ex.first_fail == "loc" and ex.reason_code == 101
    assert ex.poses == {}


def test_real_locator_on_missing_part():
    loc = tool("loc", "locate.pattern", roi_rect(80, 60, 70, 50))
    area = tool("hole", "presence.area", roi_rect(15, 6, 12, 12), fixture="loc", params={"mode": "dark"})
    prog = program(loc, area)
    prog = with_outcome(prog, teach_tool(prog, "loc", [{"main": make_part_image(seed=1).image}]))
    ex = execute(prog, {"main": make_part_image(present=False, seed=2).image})
    assert [r.status for r in ex.tools] == [ToolStatus.NG, ToolStatus.NOT_EXECUTED]
    assert ex.total == TotalStatus.NG and ex.reason_code == 101


def test_dependency_order_beats_program_order():
    ex = run(t("dep", fixture="loc"), t("loc", pose=True))
    assert [r.tool_id for r in ex.tools] == ["dep", "loc"]            # results stay in program order
    assert by_id(ex)["dep"].status == ToolStatus.OK and ex.total == TotalStatus.OK
    assert "loc" in ex.poses


def test_disabled_never_gates_but_disabled_locator_blocks_dependents():
    ex = run(t("a"), tool("b", "test.scripted", ROI, enabled=False, params={"status": "NG"}))
    b = by_id(ex)["b"]
    assert b.status == ToolStatus.DISABLED and not b.gating and ex.total == TotalStatus.OK
    ex = run(tool("loc", "test.scripted", ROI, enabled=False, params={"pose": True}), t("dep", fixture="loc"))
    assert by_id(ex)["dep"].status == ToolStatus.NOT_EXECUTED and ex.total == TotalStatus.NG
    assert ex.first_fail == "dep" and ex.reason_code == 297


def test_report_only_tools():
    ng = tool("r", "test.scripted", ROI, gating=False, params={"status": "NG"})
    err = tool("e", "test.scripted", ROI, gating=False, params={"raise": True})
    ex = run(t("a"), ng, err)
    r = by_id(ex)
    assert r["r"].status == ToolStatus.REPORT_ONLY and r["r"].values["judgement"] == "NG" and r["r"].reason == 5
    assert r["e"].status == ToolStatus.ERROR and not r["e"].gating
    assert ex.total == TotalStatus.OK and ex.first_fail is None


def test_report_only_locator_with_ok_judgement_still_fixtures():
    loc = tool("loc", "test.scripted", ROI, gating=False, params={"pose": True})
    ex = run(loc, t("dep", fixture="loc"))
    assert by_id(ex)["dep"].status == ToolStatus.OK and ex.total == TotalStatus.OK


def test_timeout():
    ex = run(t("slow", sleep_ms=40), t("b"), time_budget_ms=10)
    r = by_id(ex)
    assert r["slow"].status == ToolStatus.OK
    assert r["b"].status == ToolStatus.NOT_EXECUTED and r["b"].reason == 98
    assert ex.total == TotalStatus.TIMEOUT and ex.first_fail == "b" and ex.reason_code == 298


def test_missing_image_role_is_error():
    ex = execute(program(t("a")), {"side": IMG})
    assert ex.tools[0].status == ToolStatus.ERROR and ex.tools[0].reason == 95
    assert ex.total == TotalStatus.NOT_EVALUATED


@pytest.mark.parametrize("tools", [
    [t("a", fixture="ghost")],
    [t("a", fixture="b"), t("b", fixture="a")],
    [t("a"), t("a")],
    [tool("a", "no.such.type", ROI)],
    [t("a", fixture="a")],
])
def test_configuration_errors_fail_closed(tools):
    ex = run(*tools)
    assert all(r.status == ToolStatus.ERROR and r.reason == 96 for r in ex.tools)
    assert ex.total == TotalStatus.NOT_EVALUATED


def test_cross_camera_fixture_is_config_error():
    loc = tool("loc", "test.scripted", ROI, params={"pose": True})
    dep = tool("dep", "test.scripted", ROI, fixture="loc", camera_role="side")
    prog = program(loc, dep).model_copy(update={"cameras": [CameraRole(role="main"), CameraRole(role="side")]})
    ex = execute(prog, {"main": IMG, "side": IMG})
    assert by_id(ex)["dep"].status == ToolStatus.ERROR and by_id(ex)["dep"].reason == 96


def test_nothing_verified_cannot_pass():
    assert run().total == TotalStatus.NOT_EVALUATED
    assert run(tool("r", "test.scripted", ROI, gating=False)).total == TotalStatus.NOT_EVALUATED


def test_invalid_tool_result_is_error():
    ex = run(t("a", bad=True))
    assert ex.tools[0].status == ToolStatus.ERROR and ex.tools[0].reason == 99


def test_px_per_mm_resolution():
    prog = program(t("a"), px_per_mm=5.0)
    assert execute(prog, {"main": IMG}).tools[0].values["scale"] == pytest.approx(5.0)
    assert execute(prog, {"main": IMG}, px_per_mm={"main": 8.0}).tools[0].values["scale"] == 8.0
    bare = prog.model_copy(update={"cameras": [CameraRole(role="main")]})
    assert execute(bare, {"main": IMG}).tools[0].values["scale"] == 1.0


def test_expressions_with_nil():
    prog = program(t("loc", status="NG", pose=True), t("dep", fixture="loc", v=2.0), t("x", v=3.0),
                   expressions={"sum": "x.v + 1", "nil": "dep.v * 2", "status": "loc.status", "bad": "x.v ** 2"})
    ex = execute(prog, {"main": IMG})
    assert ex.values == {"sum": 4.0, "nil": None, "status": int(ToolStatus.NG), "bad": None}


def test_concurrent_executions_are_independent():
    loc = tool("loc", "locate.pattern", roi_rect(80, 60, 70, 50))
    prog = program(loc)
    prog = with_outcome(prog, teach_tool(prog, "loc", [{"main": make_part_image(seed=1).image}]))
    images = [make_part_image(center=(300 + 5 * i, 240.0), angle_deg=i, seed=i).image for i in range(4)]
    expected = [execute(prog, {"main": im}).tools[0].values["x_px"] for im in images]
    out = [None] * 8

    def work(k):
        out[k] = execute(prog, {"main": images[k % 4]}).tools[0].values["x_px"]

    threads = [threading.Thread(target=work, args=(k,)) for k in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert out == [expected[k % 4] for k in range(8)]
