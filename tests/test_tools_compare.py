"""compare.template: taught reference, defect detection, alignment through the fixture, failures."""
import pytest

from clcvision.engine import execute, teach_tool
from clcvision.model.status import ToolStatus, TotalStatus
from clcvision.testing.programs import program, roi_rect, run_tool, tool, with_outcome
from clcvision.testing.synth import Defect, make_part_image

S = 4.0


@pytest.fixture(scope="module")
def taught():
    loc = tool("loc", "locate.pattern", roi_rect(80, 60, 70, 50))
    cmp_ = tool("surf", "compare.template", roi_rect(0, 0, 50, 30), fixture="loc")
    prog = program(loc, cmp_)
    master = make_part_image(640, 480, px_per_mm=S, center=(320, 240), seed=1)
    prog = with_outcome(prog, teach_tool(prog, "loc", [{"main": master.image}]))
    oks = [{"main": make_part_image(640, 480, px_per_mm=S, center=(320 + i, 240 - i), angle_deg=i * 0.7,
                                    seed=20 + i).image} for i in range(5)]
    outcome = teach_tool(prog, "surf", oks)
    return with_outcome(prog, outcome), outcome


def test_teach_reports_and_limits(taught):
    prog, outcome = taught
    assert "references" in outcome.resources and "surf" in outcome.resources["references"]
    assert outcome.spec.limits["defect_area_px"].hi == 0.0
    assert outcome.report["ok_pass"] == 5 and not [w for w in outcome.report["warnings"] if "OK image" in w]


def test_good_part_passes_and_stain_fails(taught):
    prog, _ = taught
    good = make_part_image(640, 480, px_per_mm=S, center=(305.5, 251.2), angle_deg=-6.0, seed=40).image
    ex = execute(prog, {"main": good})
    assert ex.total == TotalStatus.OK, ex.tools[1].message
    bad = make_part_image(640, 480, px_per_mm=S, center=(305.5, 251.2), angle_deg=-6.0, seed=41,
                          defect=Defect(8.0, -2.0, 1.5, -45.0)).image
    ex = execute(prog, {"main": bad})
    res = ex.tools[1]
    assert ex.total == TotalStatus.NG and res.status == ToolStatus.NG and res.reason == 1
    assert res.values["defect_area_px"] > 0 and res.values["blobs"] == 1 and res.values["max_level"] > 20
    defect = [o for o in res.overlays if o.label == "defect"]
    assert defect
    cx = sum(p[0] for p in defect[0].points) / len(defect[0].points)
    cy = sum(p[1] for p in defect[0].points) / len(defect[0].points)
    exp = ex.poses["loc"].apply([[8.0, -2.0]])[0]
    assert abs(cx - exp[0]) < 6 and abs(cy - exp[1]) < 6


def test_not_taught_is_error():
    img = make_part_image(seed=1).image
    res = run_tool(img, tool("s", "compare.template", roi_rect(80, 60, 20, 10)))
    assert res.status == ToolStatus.ERROR and res.reason == 94


def test_segment_larger_than_roi(taught):
    prog, _ = taught
    spec = prog.tools[1].model_copy(update={"params": {"segment_px": 256}})
    ex = execute(prog.model_copy(update={"tools": [prog.tools[0], spec]}),
                 {"main": make_part_image(640, 480, px_per_mm=S, center=(320, 240), seed=3).image})
    assert ex.tools[1].status == ToolStatus.ERROR and ex.tools[1].reason == 93
