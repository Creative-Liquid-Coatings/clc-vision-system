"""Synthetic part renderer: determinism, geometry and every defect is measurable."""
import math

import cv2
import numpy as np
import pytest
import zxingcpp

from clcvision.acquisition.synthetic import (COLOURS, DEFECTS, PART_GEOMETRY, PX_PER_MM, describe_part, nominal_pose,
                                             render_part, render_part_with_truth)
from clcvision.model.geometry import RectROI, CircleROI, roi_mask


def _roi_mean(image, pose, roi):
    mask = roi_mask(image.shape[:2], roi.polygon_px(pose))
    return np.array(cv2.mean(image, mask=mask)[:3])


def _tenengrad(image):
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.float32)
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1)
    return float(np.mean(gx * gx + gy * gy))


def test_render_is_deterministic_and_seed_dependent():
    a = render_part(11)
    assert a.shape == (960, 1280, 3) and a.dtype == np.uint8
    assert np.array_equal(a, render_part(11))
    assert not np.array_equal(a, render_part(12))
    small = render_part(11, size=(640, 480))
    assert small.shape == (480, 640, 3)


def test_placement_jitter_is_bounded_and_documented():
    nominal = nominal_pose()
    for seed in range(30):
        pose = describe_part(seed).pose
        assert abs(pose.x - nominal.x) <= 3.0 * PX_PER_MM + 1e-9
        assert abs(pose.y - nominal.y) <= 3.0 * PX_PER_MM + 1e-9
        assert abs(math.degrees(pose.theta)) <= 4.0 + 1e-9
    moved = describe_part(3, shift_mm=(10.0, -5.0), angle_deg=20.0).pose
    base = describe_part(3).pose
    assert moved.x - base.x == pytest.approx(40.0) and moved.y - base.y == pytest.approx(-20.0)
    assert math.degrees(moved.theta - base.theta) == pytest.approx(20.0)
    assert PART_GEOMETRY["px_per_mm"] == PX_PER_MM and len(PART_GEOMETRY["clips"]) == 2
    assert len(COLOURS) == 9 and len(DEFECTS) == 7


def test_body_and_chamfer_where_documented():
    image, truth = render_part_with_truth(4)
    body = _roi_mean(image, truth.pose, RectROI(-5, 30, 8, 8))         # plain paint between hole and clip
    paint = np.array(COLOURS["forest_green"], float)
    assert np.abs(body - paint).max() < 12
    chamfer = _roi_mean(image, truth.pose, RectROI(-57, -37, 3, 3))    # cut-off corner shows the dark nest
    assert chamfer.mean() < 45
    opposite = _roi_mean(image, truth.pose, RectROI(57, 37, 3, 3))     # the other corners are paint
    assert np.abs(opposite - paint).max() < 25


@pytest.mark.parametrize("seed", [0, 7, 123, 99999, 1234567890])
def test_label_decodes_to_part_number_and_seed(seed):
    found = zxingcpp.read_barcodes(render_part(seed))
    assert [b.text for b in found] == [f"PT01356769|{seed}"]


def test_defects_are_measurable():
    seed = 6
    good, gt = render_part_with_truth(seed)
    clip = PART_GEOMETRY["clips"][seed % 2]
    clip_roi = RectROI(clip["cx"], clip["cy"], 12, 6)
    hole_roi = CircleROI(-34, 24, 5)
    panel_roi = RectROI(4, 0, 26, 26)

    img, t = render_part_with_truth(seed, defect="missing_clip")
    assert t.missing_clip == clip["id"]
    assert _roi_mean(good, gt.pose, clip_roi).mean() > 150 > _roi_mean(img, t.pose, clip_roi).mean()

    img, t = render_part_with_truth(seed, defect="bare_hole")
    assert not t.plugged
    assert _roi_mean(good, gt.pose, hole_roi).mean() > 70 > 40 > _roi_mean(img, t.pose, hole_roi).mean()

    img, t = render_part_with_truth(seed, defect="wrong_colour")
    assert t.colour != "forest_green" and t.requested_colour == "forest_green"
    measured = _roi_mean(img, t.pose, panel_roi)
    assert np.linalg.norm(measured - np.array(COLOURS["forest_green"], float)) > 40
    assert np.linalg.norm(measured - np.array(COLOURS[t.colour], float)) < 15

    img, t = render_part_with_truth(seed, defect="no_label")
    assert t.label_text is None and zxingcpp.read_barcodes(img) == []

    _, t = render_part_with_truth(seed, defect="shifted")
    assert math.hypot(t.pose.x - gt.pose.x, t.pose.y - gt.pose.y) > 20 * PX_PER_MM
    assert math.degrees(t.pose.theta - gt.pose.theta) == pytest.approx(8.0)

    img, t = render_part_with_truth(seed, defect="blurred")
    assert t.blur_sigma_px >= 4.0 and _tenengrad(img) < 0.5 * _tenengrad(good)

    img, t = render_part_with_truth(seed, defect="scratch")
    mask = roi_mask(img.shape[:2], panel_roi.polygon_px(t.pose)) > 0
    bright_scratch = int((cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)[mask] > 150).sum())
    bright_good = int((cv2.cvtColor(good, cv2.COLOR_BGR2GRAY)[mask] > 150).sum())
    assert bright_good == 0 and bright_scratch > 50


def test_metallic_paint_has_more_texture_than_solid():
    def panel_std(colour):
        img, t = render_part_with_truth(2, colour=colour)
        mask = roi_mask(img.shape[:2], RectROI(4, 0, 24, 24).polygon_px(t.pose))
        return float(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)[mask > 0].std())
    assert panel_std("silver_metallic") > 2 * panel_std("red")


def test_invalid_arguments_rejected():
    with pytest.raises(ValueError):
        render_part(1, defect="dent")
    with pytest.raises(ValueError):
        render_part(1, colour="purple")
    with pytest.raises(ValueError):
        render_part(1, blur=-1.0)
