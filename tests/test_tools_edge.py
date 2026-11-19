"""edge.position / edge.width: sub-pixel accuracy on analytic step images, polarity, failures."""
import math

import numpy as np
import pytest

from clcvision.model.program import Limits
from clcvision.model.status import ToolStatus
from clcvision.testing.programs import roi_circle, roi_rect, run_tool, tool
from clcvision.testing.synth import make_part_image

S = 4.0


def band_image(edges_px, levels, angle_deg=0.0, size=(480, 640), centre=(320.0, 240.0)):
    """Exact area-sampled bands: level[i] between edges[i-1] and edges[i] along the direction angle_deg.

    Edge positions are signed distances (px) from 'centre' along the direction; pixel-centred coordinates."""
    h, w = size
    t = math.radians(angle_deg)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float64)
    d = (xx - centre[0]) * math.cos(t) + (yy - centre[1]) * math.sin(t)
    img = np.full((h, w), float(levels[0]))
    for e, lo, hi in zip(edges_px, levels[:-1], levels[1:]):
        img += (hi - lo) * np.clip(d - e + 0.5, 0.0, 1.0)
    return np.clip(img + 0.5, 0, 255).astype(np.uint8)


@pytest.mark.parametrize("edge_px", [0.0, 0.25, 0.5, -3.7])
def test_edge_position_subpixel(edge_px):
    img = band_image([edge_px], [40, 200])
    roi = roi_rect(320 / S, 240 / S, 10, 5)                      # ROI start at x = 300 px
    res = run_tool(img, tool("e", "edge.position", roi, params={"polarity": "rising"}))
    assert res.status == ToolStatus.OK
    assert res.values["position_mm"] == pytest.approx((20.0 + edge_px) / S, abs=0.05 / S)
    assert res.values["contrast"] == pytest.approx(160, rel=0.12)       # area sampling blurs a little
    assert res.values["x_px"] == pytest.approx(320.0 + edge_px, abs=0.05)


def test_edge_position_rotated_roi():
    img = band_image([2.3], [200, 50], angle_deg=30.0)
    roi = roi_rect(320 / S, 240 / S, 12, 4, angle_deg=30.0)
    res = run_tool(img, tool("e", "edge.position", roi, params={"polarity": "falling"}))
    assert res.status == ToolStatus.OK
    assert res.values["position_mm"] == pytest.approx(6.0 + 2.3 / S, abs=0.06 / S)


def test_edge_polarity_and_not_found():
    img = band_image([0.0], [40, 200])
    roi = roi_rect(320 / S, 240 / S, 10, 5)
    res = run_tool(img, tool("e", "edge.position", roi, params={"polarity": "falling"}))
    assert res.status == ToolStatus.NG and res.reason == 20 and res.action
    flat = np.full((480, 640), 90, np.uint8)
    assert run_tool(flat, tool("e", "edge.position", roi)).reason == 20


def test_edge_select_first_last():
    img = band_image([-10.0, 0.0, 12.0], [40, 120, 220, 60])
    roi = roi_rect(320 / S, 240 / S, 15, 5)                      # starts at x = 290 px
    first = run_tool(img, tool("e", "edge.position", roi, params={"polarity": "rising", "select": "first"}))
    last = run_tool(img, tool("e", "edge.position", roi, params={"polarity": "rising", "select": "last"}))
    either_last = run_tool(img, tool("e", "edge.position", roi, params={"select": "last"}))
    assert first.values["x_px"] == pytest.approx(310.0, abs=0.1)
    assert last.values["x_px"] == pytest.approx(320.0, abs=0.1)
    assert either_last.values["x_px"] == pytest.approx(332.0, abs=0.1)


def test_edge_width_gap_exact():
    img = band_image([-4.6, 6.2], [190, 30, 190])
    roi = roi_rect(320 / S, 240 / S, 10, 6)
    res = run_tool(img, tool("w", "edge.width", roi))
    assert res.status == ToolStatus.OK
    assert res.values["width_mm"] == pytest.approx(10.8 / S, abs=0.05 / S)
    assert res.values["start_mm"] < res.values["end_mm"]


def test_edge_width_on_part_slot_and_limits():
    part = make_part_image(640, 480, px_per_mm=S, center=(320.3, 240.6), slot_w=2.5, seed=3)
    roi = roi_rect(320.3 / S - 20, 240.6 / S, 8, 10)
    res = run_tool(part.image, tool("w", "edge.width", roi))
    assert res.status == ToolStatus.OK and res.values["width_mm"] == pytest.approx(2.5, abs=0.05)
    res = run_tool(part.image, tool("w", "edge.width", roi, limits={"width_mm": Limits(lo=1.8, hi=2.2)}))
    assert res.status == ToolStatus.NG and res.reason == 1 and "width_mm" in res.message


def test_edge_width_end_missing():
    img = band_image([0.0], [190, 30])
    res = run_tool(img, tool("w", "edge.width", roi_rect(320 / S, 240 / S, 10, 6)))
    assert res.status == ToolStatus.NG and res.reason == 21


def test_edge_tools_need_rect_roi():
    img = band_image([0.0], [40, 200])
    res = run_tool(img, tool("e", "edge.position", roi_circle(80, 60, 5)))
    assert res.status == ToolStatus.ERROR and res.reason == 93
