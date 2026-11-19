"""quality.image: limits give ERROR (part not evaluated), never NG."""
import cv2
import numpy as np

from clcvision.engine import execute, teach_tool
from clcvision.model.program import Limits
from clcvision.model.status import ToolStatus, TotalStatus
from clcvision.testing.programs import program, roi_rect, run_tool, tool, with_outcome
from clcvision.testing.synth import make_part_image

ROI = roi_rect(80, 60, 150, 110)


def test_good_frame_is_ok_and_reports_metrics():
    res = run_tool(make_part_image(seed=1).image, tool("q", "quality.image", ROI))
    assert res.status == ToolStatus.OK
    assert 40 < res.values["mean"] < 200 and res.values["saturated_pct"] == 0.0 and res.values["focus"] > 10


def test_black_frame_is_error_not_ng():
    black = np.zeros((480, 640), np.uint8)
    res = run_tool(black, tool("q", "quality.image", ROI))
    assert res.status == ToolStatus.ERROR and res.reason == 1 and "not evaluated" in res.message
    ex = execute(program(tool("q", "quality.image", ROI)), {"main": black})
    assert ex.total == TotalStatus.NOT_EVALUATED and ex.reason_code == 101


def test_taught_focus_catches_blur():
    prog = program(tool("q", "quality.image", ROI))
    oks = [{"main": make_part_image(seed=s).image} for s in range(3)]
    prog = with_outcome(prog, teach_tool(prog, "q", oks))
    blurred = cv2.GaussianBlur(make_part_image(seed=9).image, (0, 0), 3.0)
    res = execute(prog, {"main": blurred}).tools[0]
    assert res.status == ToolStatus.ERROR and res.reason == 4


def test_saturation_limit():
    img = make_part_image(seed=2, body=255.0, noise=0.0).image
    res = run_tool(img, tool("q", "quality.image", ROI, limits={"saturated_pct": Limits(hi=1.0)}))
    assert res.status == ToolStatus.ERROR and res.reason == 2
