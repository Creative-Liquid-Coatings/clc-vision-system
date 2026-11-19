"""presence.area / presence.blob_count and the common tool rules (ROI, params, limits, formats)."""
import math

import numpy as np
import pytest

from clcvision.model.program import Limits, Reason
from clcvision.model.status import ToolStatus
from clcvision.testing.programs import roi_rect, run_tool, tool
from clcvision.testing.synth import make_part_image

S = 4.0
C = (320.0, 240.0)


def mm(x_part, y_part):
    """Image mm of a part point for a part centred at C with angle 0."""
    return C[0] / S + x_part, C[1] / S + y_part


@pytest.fixture(scope="module")
def part():
    return make_part_image(640, 480, px_per_mm=S, center=C, seed=11)


def test_area_dark_hole(part):
    spec = tool("hole", "presence.area", roi_rect(*mm(15, 6), 12, 12), params={"mode": "dark", "threshold": 110})
    res = run_tool(part.image, spec)
    assert res.status == ToolStatus.OK
    assert res.values["area_mm2"] == pytest.approx(math.pi * 16.0, rel=0.03)
    assert res.values["area_pct"] == pytest.approx(100.0 * res.values["area_mm2"] / (12 * 12), rel=0.05)
    assert res.overlays and res.overlays[0].kind == "polygon" and res.overlays[0].style == "ok"


def test_area_limits_and_reason_override(part):
    spec = tool("hole", "presence.area", roi_rect(*mm(15, 6), 12, 12), params={"mode": "dark", "threshold": 110},
                limits={"area_mm2": Limits(lo=60.0)})
    res = run_tool(part.image, spec)
    assert res.status == ToolStatus.NG and res.reason == 3 and "area_mm2" in res.message and res.action
    assert res.overlays[0].style == "ng"
    custom = spec.model_copy(update={"reasons": [Reason(code=3, text="Hole too small", action="Check drill")]})
    res = run_tool(part.image, custom)
    assert res.message.startswith("Hole too small") and res.action == "Check drill"


def test_area_hsv_with_hue_wrap():
    img = make_part_image(640, 480, px_per_mm=S, center=C, mode="bgr", patch_bgr=(30, 30, 200), seed=2).image
    roi = roi_rect(*mm(0, -10), 20, 12)
    res = run_tool(img, tool("p", "presence.area", roi, params={"mode": "hsv", "hsv_lo": [340, 50, 30],
                                                                "hsv_hi": [20, 100, 100]}))
    assert res.status == ToolStatus.OK
    assert res.values["area_mm2"] == pytest.approx(16 * 8, rel=0.06)
    res = run_tool(img, tool("p", "presence.area", roi, params={"mode": "hsv", "hsv_lo": [100, 50, 30],
                                                                "hsv_hi": [140, 100, 100]}))
    assert res.values["area_px"] == 0


def test_area_hsv_on_mono_is_error(part):
    res = run_tool(part.image, tool("p", "presence.area", roi_rect(*mm(0, -10), 20, 12), params={"mode": "hsv"}))
    assert res.status == ToolStatus.ERROR and res.reason == 92


def test_mono16_and_bgr_give_same_area(part):
    spec = tool("hole", "presence.area", roi_rect(*mm(15, 6), 12, 12), params={"mode": "dark", "threshold": 110})
    ref = run_tool(part.image, spec).values["area_mm2"]
    for mode in ("mono16", "bgr"):
        img = make_part_image(640, 480, px_per_mm=S, center=C, mode=mode, seed=11).image
        assert run_tool(img, spec).values["area_mm2"] == pytest.approx(ref, rel=0.02), mode


def test_blob_count_and_area_range(part):
    roi = roi_rect(*mm(0, 0), 50, 30)                 # inside the body, clear of the chamfer
    res = run_tool(part.image, tool("b", "presence.blob_count", roi, params={"threshold_mode": "fixed",
                                                                            "threshold": 100}))
    assert res.status == ToolStatus.OK and res.values["count"] == 3          # hole, slot, mark
    res = run_tool(part.image, tool("b", "presence.blob_count", roi, params={"threshold_mode": "fixed",
                                                                            "threshold": 100, "min_area_mm2": 40}))
    assert res.values["count"] == 2
    res = run_tool(part.image, tool("b", "presence.blob_count", roi, params={
        "threshold_mode": "fixed", "threshold": 100, "min_area_mm2": 20, "max_area_mm2": 35}))
    assert res.values["count"] == 1 and res.values["total_area_mm2"] == pytest.approx(32.0, rel=0.12)   # mark


def test_blob_count_otsu_on_uniform_roi_finds_nothing():
    blank = make_part_image(640, 480, px_per_mm=S, present=False, seed=5).image
    res = run_tool(blank, tool("b", "presence.blob_count", roi_rect(80, 60, 40, 30), limits={"count": Limits(lo=1)}))
    assert res.values["count"] == 0 and res.status == ToolStatus.NG and res.reason == 1


def test_common_roi_rules(part):
    outside = tool("a", "presence.area", roi_rect(158, 60, 10, 10))           # half outside the 160 mm frame
    res = run_tool(part.image, outside)
    assert res.status == ToolStatus.ERROR and res.reason == 90 and res.message.startswith("ROI outside image")
    assert res.overlays                                                        # ROI still drawn
    empty = tool("a", "presence.area", roi_rect(80, 60, 0, 10))
    assert run_tool(part.image, empty).reason == 91


@pytest.mark.parametrize("params,limits", [({"treshold": 3}, {}), ({"mode": "neon"}, {}), ({"threshold": "x"}, {}),
                                           ({"threshold": 300}, {}), ({}, {"areaa": Limits(lo=1)}),
                                           ({}, {"area_px": Limits(lo=5, hi=1)})])
def test_invalid_params_and_limits_fail_closed(part, params, limits):
    res = run_tool(part.image, tool("a", "presence.area", roi_rect(80, 60, 10, 10), params=params, limits=limits))
    assert res.status == ToolStatus.ERROR and res.reason == 93


def test_unsupported_image_is_error():
    res = run_tool(np.zeros((10, 10), np.float32), tool("a", "presence.area", roi_rect(1, 1, 1, 1)))
    assert res.status == ToolStatus.ERROR and res.reason == 92
