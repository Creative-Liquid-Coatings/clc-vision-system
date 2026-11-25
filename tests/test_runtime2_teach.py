"""Lane RUNTIME2 (2026-11-25) item 3: tools of an aimed camera role can be taught from the aimed close-up picture.

The teach session runs a cut-down copy of the program (the tool's fixture chain). On an aimed role that copy has no
overview aim target, and the executor refused it ("aim target ... is not a (unique) tool"); lane AUTO worked around it
by clearing every aim before teaching. Now the supplied close-up is taken as the aimed shot."""
from __future__ import annotations

import pytest

from clcvision.engine import TeachError, execute, teach_tool
from clcvision.model.program import AimSpec, CameraRole
from clcvision.model.status import ToolStatus, TotalStatus
from clcvision.testing.programs import program, roi_rect, tool, with_outcome
from clcvision.testing.synth import make_part_image

S = 4.0


def imgs(**kw):
    kw.setdefault("seed", 0)
    overview = make_part_image(640, 480, px_per_mm=S, seed=99).image
    return {"main": overview, "shot": make_part_image(640, 480, px_per_mm=S, **kw).image}


def aimed(*tools):
    p = program(tool("find", "locate.pattern", roi_rect(80, 60, 70, 50)), *tools)
    cams = [CameraRole(role="main", nominal_mm_per_px=1 / S),
            CameraRole(role="shot", nominal_mm_per_px=1 / S,
                       aim=AimSpec(camera_role="main", target_tool="find", zoom=8000, pan_px_per_deg=20.0,
                                   tilt_px_per_deg=-20.0))]
    return p.model_copy(update={"cameras": cams})


@pytest.fixture(scope="module")
def taught():
    p = aimed(tool("loc", "locate.pattern", roi_rect(80, 60, 70, 50), camera_role="shot"))
    p = with_outcome(p, teach_tool(p, "find", [imgs(center=(320, 240), seed=1)]))
    return with_outcome(p, teach_tool(p, "loc", [imgs(center=(320, 240), seed=1)]))


def oks(n=4):
    return [imgs(center=(320 + 3 * i, 240 - 2 * i), angle_deg=2.0 * i - 3, seed=30 + i) for i in range(n)]


def test_a_tool_on_an_aimed_role_is_taught_through_its_close_up_fixture(taught):
    hole = tool("hole", "presence.area", roi_rect(15, 6, 12, 12), fixture="loc", params={"mode": "dark"},
                camera_role="shot")
    p = taught.model_copy(update={"tools": taught.tools + [hole]})
    out = teach_tool(p, "hole", oks(), [imgs(center=(322, 238), hole=False, seed=50)])
    assert out.report["ok_pass"] == 4 and out.report["ng_reject"] == 1
    done = with_outcome(p, out)
    # the full program still runs the close-up tools only behind their aim target
    ok = execute(done, imgs(center=(310, 250), angle_deg=5, seed=60))
    assert ok.total == TotalStatus.OK, [(t.tool_id, t.status, t.reason_text) for t in ok.tools]
    ng = execute(done, imgs(center=(310, 250), angle_deg=5, hole=False, seed=61))
    assert ng.total == TotalStatus.NG


def test_the_executor_keeps_gating_close_ups_on_their_aim_target(taught):
    hole = tool("hole", "presence.area", roi_rect(15, 6, 12, 12), fixture="loc", params={"mode": "dark"},
                camera_role="shot")
    p = taught.model_copy(update={"tools": taught.tools + [hole]})
    # target present and failing (overview without the part): the close-up tools are not run
    bad = imgs(center=(320, 240), seed=3)
    bad["main"] = bad["main"] * 0 + 128
    ex = execute(p, bad)
    by = {t.tool_id: t for t in ex.tools}
    assert by["find"].status != ToolStatus.OK
    assert by["loc"].status == ToolStatus.NOT_EXECUTED and by["hole"].status == ToolStatus.NOT_EXECUTED
    # the cut-down copy without the target but without the close-up picture: nothing to run on
    cut = p.model_copy(update={"tools": [t for t in p.tools if t.id != "find"]})
    ex = execute(cut, {"main": bad["main"]})
    assert {t.tool_id: t.status for t in ex.tools}["loc"] != ToolStatus.OK
    # ... and with it: the close-up is the aimed shot
    ex = execute(cut, imgs(center=(320, 240), seed=4))
    assert {t.tool_id: t.status for t in ex.tools}["loc"] == ToolStatus.OK


def test_teaching_still_refuses_a_missing_close_up_picture(taught):
    hole = tool("hole", "presence.area", roi_rect(15, 6, 12, 12), fixture="loc", params={"mode": "dark"},
                camera_role="shot")
    p = taught.model_copy(update={"tools": taught.tools + [hole]})
    with pytest.raises(TeachError):
        teach_tool(p, "hole", [{"main": imgs()["main"]}])
