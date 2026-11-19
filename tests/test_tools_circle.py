"""measure.circle: diameter / centre accuracy, RANSAC robustness, coverage ERROR, fixture frame."""
import cv2
import pytest

from clcvision.engine import execute, teach_tool
from clcvision.model.status import ToolStatus, TotalStatus
from clcvision.testing.programs import program, roi_circle, roi_rect, run_tool, tool, with_outcome
from clcvision.testing.synth import make_part_image

S = 4.0
C = (320.37, 240.62)
HOLE_MM = (C[0] / S + 15.0, C[1] / S + 6.0)


def hole_tool(**params):
    return tool("h", "measure.circle", roi_circle(*HOLE_MM, 4.0), params=params)


def test_hole_diameter_and_centre():
    part = make_part_image(640, 480, px_per_mm=S, center=C, hole_d=8.0, seed=1)
    res = run_tool(part.image, hole_tool())
    assert res.status == ToolStatus.OK
    assert res.values["diameter_mm"] == pytest.approx(8.0, abs=0.05)
    assert res.values["x_mm"] == pytest.approx(HOLE_MM[0], abs=0.03)
    assert res.values["y_mm"] == pytest.approx(HOLE_MM[1], abs=0.03)
    assert res.values["roundness_mm"] < 0.15 and res.values["coverage"] == pytest.approx(100.0)
    assert any(o.kind == "circle" for o in res.overlays)


def test_hole_with_spur_is_rejected_by_ransac():
    part = make_part_image(640, 480, px_per_mm=S, center=C, hole_d=8.0, seed=2)
    img = part.image.copy()
    cx, cy = part.part_to_px(15.0 + 4.0, 6.0)
    cv2.circle(img, (int(round(cx)), int(round(cy))), 6, 30, -1)            # dark flash bulging out of the hole
    res = run_tool(img, hole_tool())
    assert res.status == ToolStatus.OK
    assert res.values["diameter_mm"] == pytest.approx(8.0, abs=0.08)
    assert res.values["coverage"] < 100.0
    assert any(o.style == "warn" for o in res.overlays)


def test_low_coverage_is_error_and_not_evaluated():
    part = make_part_image(640, 480, px_per_mm=S, center=C, hole_d=8.0, seed=3)
    img = part.image.copy()
    x0, y0 = part.part_to_px(15.0 - 7.0, 6.0 - 7.0)
    x1, y1 = part.part_to_px(15.0 + 1.0, 6.0 + 7.0)
    img[int(y0):int(y1), int(x0):int(x1)] = 190                            # cover > 40 % of the rim
    res = run_tool(img, hole_tool())
    assert res.status == ToolStatus.ERROR and res.reason == 20 and res.values["coverage"] < 60
    ex = execute(program(hole_tool()), {"main": img})
    assert ex.total == TotalStatus.NOT_EVALUATED and ex.reason_code == 120


def test_missing_hole_is_error():
    part = make_part_image(640, 480, px_per_mm=S, center=C, hole=False, seed=4)
    res = run_tool(part.image, hole_tool())
    assert res.status == ToolStatus.ERROR and res.reason == 20


def test_hole_in_part_frame_through_locator():
    master = make_part_image(640, 480, px_per_mm=S, center=(320.0, 240.0), seed=1)
    loc = tool("loc", "locate.pattern", roi_rect(80, 60, 70, 50))
    hole = tool("h", "measure.circle", roi_circle(15.0, 6.0, 4.0), fixture="loc")
    prog = program(loc, hole)
    prog = with_outcome(prog, teach_tool(prog, "loc", [{"main": master.image}]))
    part = make_part_image(640, 480, px_per_mm=S, center=(300.4, 255.2), angle_deg=-9.0, seed=5)
    ex = execute(prog, {"main": part.image})
    res = ex.tools[1]
    assert ex.total == TotalStatus.OK
    assert res.values["x_mm"] == pytest.approx(15.0, abs=0.15) and res.values["y_mm"] == pytest.approx(6.0, abs=0.15)
    assert res.values["diameter_mm"] == pytest.approx(8.0, abs=0.06)


def test_circle_needs_circle_roi():
    res = run_tool(make_part_image().image, tool("h", "measure.circle", roi_rect(80, 60, 5, 5)))
    assert res.status == ToolStatus.ERROR and res.reason == 93
