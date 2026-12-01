"""locate.pattern / locate.blob: accuracy, speed and failure modes on synthetic parts."""
import math
import time

import cv2
import numpy as np
import pytest

from clcvision.engine import execute, teach_tool
from clcvision.model.status import ToolStatus, TotalStatus
from clcvision.testing.programs import program, roi_rect, run_tool, tool, with_outcome
from clcvision.testing.synth import make_part_image

S = 4.0


def taught_locator(width=640, height=480, centre=(320.0, 240.0), mode="mono8", **params):
    master = make_part_image(width, height, px_per_mm=S, center=centre, mode=mode, seed=1)
    loc = tool("loc", "locate.pattern", roi_rect(centre[0] / S, centre[1] / S, 70, 50), params=params)
    prog = program(loc)
    return with_outcome(prog, teach_tool(prog, "loc", [{"main": master.image}]))


@pytest.fixture(scope="module")
def locator():
    return taught_locator()


@pytest.mark.parametrize("cx,cy,angle", [(350.3, 221.7, 7.3), (300.0, 260.25, -12.6), (280.7, 250.2, 14.2),
                                         (321.4, 239.9, 0.4)])
def test_pattern_pose_accuracy_on_rendered_parts(locator, cx, cy, angle):
    part = make_part_image(640, 480, px_per_mm=S, center=(cx, cy), angle_deg=angle, seed=7)
    ex = execute(locator, {"main": part.image})
    res = ex.tools[0]
    assert res.status == ToolStatus.OK and ex.total == TotalStatus.OK
    assert abs(res.values["x_px"] - cx) <= 0.5 and abs(res.values["y_px"] - cy) <= 0.5
    assert abs(res.values["angle_deg"] - angle) <= 0.5
    pose = ex.poses["loc"]
    assert pose.theta == pytest.approx(math.radians(res.values["angle_deg"]))
    assert pose.scale == pytest.approx(S)
    assert res.values["score"] > 0.9


@pytest.mark.parametrize("tx,ty,angle", [(10.0, 10.0, 5.0), (-7.3, 4.6, -11.0), (3.25, -8.5, 13.0)])
def test_pattern_subpixel_on_exactly_warped_image(locator, tx, ty, angle):
    master = make_part_image(640, 480, px_per_mm=S, center=(320, 240), seed=1, noise=0, blur_sigma=1.0)
    t = math.radians(angle)
    r = np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])
    new = np.array([320.0 + tx, 240.0 + ty])
    m = np.hstack([r, (new - r @ np.array([320.0, 240.0]))[:, None]])
    img = cv2.warpAffine(master.image, m, (640, 480), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    res = execute(locator, {"main": img}).tools[0]
    assert abs(res.values["x_px"] - new[0]) <= 0.1 and abs(res.values["y_px"] - new[1]) <= 0.1
    assert abs(res.values["angle_deg"] - angle) <= 0.1


def test_pattern_speed_1280x960_15deg():
    prog = taught_locator(1280, 960, centre=(640.0, 480.0))
    part = make_part_image(1280, 960, px_per_mm=S, center=(700.2, 400.6), angle_deg=-14.0, seed=3)
    execute(prog, {"main": part.image})                       # warm-up builds the cached model
    best = min(_timed(prog, part.image) for _ in range(3))
    print(f"locate.pattern 1280x960 +/-15 deg: {best:.1f} ms")
    assert best < 200.0


def _timed(prog, image):
    t0 = time.perf_counter()
    res = execute(prog, {"main": image}).tools[0]
    assert res.status == ToolStatus.OK
    return (time.perf_counter() - t0) * 1000.0


def test_pattern_missing_part_is_ng_by_score(locator):
    blank = make_part_image(640, 480, px_per_mm=S, present=False, seed=4).image
    res = execute(locator, {"main": blank}).tools[0]
    assert res.status == ToolStatus.NG and res.reason == 1
    assert res.values["score"] < 0.6 and "score" in res.message


def test_pattern_accepts_mono16_and_bgr(locator):
    for mode in ("mono16", "bgr"):
        part = make_part_image(640, 480, px_per_mm=S, center=(330.0, 250.0), angle_deg=4.0, mode=mode, seed=5)
        res = execute(locator, {"main": part.image}).tools[0]
        assert res.status == ToolStatus.OK, mode
        assert abs(res.values["x_px"] - 330.0) <= 0.5 and abs(res.values["angle_deg"] - 4.0) <= 0.5


def test_pattern_not_taught_is_error_94():
    spec = tool("loc", "locate.pattern", roi_rect(80, 60, 70, 50))
    res = run_tool(make_part_image().image, spec)
    assert res.status == ToolStatus.ERROR and res.reason == 94 and res.action


def test_pattern_search_area_roi(locator):
    loc = locator.tools[0].model_copy(update={"params": {"search_area": "roi", "search_margin_mm": 8.0}})
    prog = locator.model_copy(update={"tools": [loc]})
    near = make_part_image(640, 480, px_per_mm=S, center=(335.0, 250.0), angle_deg=3.0, seed=6)
    assert execute(prog, {"main": near.image}).tools[0].status == ToolStatus.OK
    far = make_part_image(640, 480, px_per_mm=S, center=(420.0, 240.0), seed=6)   # 25 mm away
    assert execute(prog, {"main": far.image}).tools[0].status == ToolStatus.NG


def test_pattern_rescales_template_for_other_station_scale(locator):
    part = make_part_image(800, 600, px_per_mm=5.0, center=(400.0, 300.0), angle_deg=2.0, seed=8)
    res = execute(locator, {"main": part.image}, px_per_mm={"main": 5.0}).tools[0]
    assert res.status == ToolStatus.OK
    assert abs(res.values["x_px"] - 400.0) <= 0.7 and abs(res.values["angle_deg"] - 2.0) <= 0.5


def test_keypoint_pattern_keeps_a_corner_measurement_on_the_part():
    master = np.full((440, 640, 3), (25, 30, 35), np.uint8)
    cv2.rectangle(master, (160, 100), (460, 320), (80, 100, 140), -1)
    rng = np.random.default_rng(112)
    for x, y in rng.integers((170, 110), (450, 310), size=(80, 2)):
        radius = int(rng.integers(3, 10))
        shade = int(rng.integers(45, 220))
        cv2.circle(master, (int(x), int(y)), radius, (shade, shade, shade), -1)
    cv2.rectangle(master, (177, 116), (201, 140), (83, 120, 172), -1)
    loc = tool("loc", "locate.pattern", roi_rect(310, 210, 300, 220),
               params={"method": "keypoints", "angle_range_deg": 180})
    paint = tool("corner", "color.paint", roi_rect(-121, -82, 20, 20), fixture="loc",
                 gating=False, params={"check": "measure", "min_spots": 1, "grid": 1})
    prog = program(loc, paint, px_per_mm=1.0)
    prog = with_outcome(prog, teach_tool(prog, "loc", [{"main": master}]))
    first = execute(prog, {"main": master}).tools[1]
    assert first.status == ToolStatus.REPORT_ONLY
    move = cv2.getRotationMatrix2D((310, 210), 117, 1)
    move[:, 2] += (31, 4)
    rotated = cv2.warpAffine(master, move, (640, 440), borderValue=(45, 40, 31))
    result = execute(prog, {"main": rotated}).tools
    assert result[0].values["angle_deg"] == pytest.approx(-117, abs=0.5)
    assert result[1].status == ToolStatus.REPORT_ONLY
    assert result[1].values["decision"] == "measured only (unqualified)"
    assert not result[1].values.get("code")
    for axis in ("L", "a", "b"):
        assert result[1].values[axis] == pytest.approx(first.values[axis], abs=1)
    blank = execute(prog, {"main": np.full_like(master, 50)}).tools
    assert blank[0].status == ToolStatus.NG
    assert blank[1].status == ToolStatus.NOT_EXECUTED


def test_blob_locator_angle_and_position():
    spec = tool("blob", "locate.blob", roi_rect(80, 60, 150, 110), params={"polarity": "bright"})
    prog = program(spec)
    master = make_part_image(640, 480, px_per_mm=S, center=(320, 240), seed=1)
    prog = with_outcome(prog, teach_tool(prog, "blob", [{"main": master.image}]))
    m0 = execute(prog, {"main": master.image}).tools[0]
    assert m0.status == ToolStatus.OK and abs(m0.values["angle_deg"]) < 0.05
    part = make_part_image(640, 480, px_per_mm=S, center=(300.0, 250.0), angle_deg=10.0, seed=2)
    res = execute(prog, {"main": part.image}).tools[0]
    assert res.status == ToolStatus.OK
    assert abs(res.values["angle_deg"] - 10.0) < 0.3
    t = math.radians(10.0)
    off = np.array([m0.values["x_px"] - 320.0, m0.values["y_px"] - 240.0])
    exp = np.array([300.0, 250.0]) + np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]]) @ off
    assert abs(res.values["x_px"] - exp[0]) < 0.3 and abs(res.values["y_px"] - exp[1]) < 0.3
    assert res.pose is not None and res.values["area_mm2"] > 1500


def test_blob_locator_failures():
    spec = tool("blob", "locate.blob", roi_rect(80, 60, 150, 110))
    blank = make_part_image(present=False, seed=3).image
    res = run_tool(blank, spec)
    assert res.status == ToolStatus.NG and res.reason == 20
    disc = np.full((480, 640), 30, np.uint8)
    cv2.circle(disc, (320, 240), 60, 200, -1)
    res = run_tool(disc, spec)
    assert res.status == ToolStatus.NG and res.reason == 21
    res = run_tool(disc, spec.model_copy(update={"params": {"orientation": "none"}}))
    assert res.status == ToolStatus.OK and res.values["angle_deg"] == 0.0
