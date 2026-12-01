"""Orientation must prove a constellation rather than choose the strongest outline or individual hole."""
from __future__ import annotations

import math

import cv2
import numpy as np
import pytest

from clcvision.cad import orientation
from clcvision.model.geometry import Pose2D
from clcvision.model.program import Program
from clcvision.runtime.programs import ProgramServiceImpl

CENTRES = [(-118, -55), (-98, 63), (16, 90), (108, -18), (84, 45)]
MASTER_POSE = Pose2D(210, 175, 0, 1)


def _image(pose, *, axes=(1, 1), blocked=()):
    img = np.full((390, 460), 160, np.uint8)
    for i, xy in enumerate(pose.apply(np.array(CENTRES) * axes)):
        if i not in blocked:
            cv2.circle(img, tuple(np.rint(xy).astype(int)), round(8 * pose.scale), 33, -1)
    return img


def _reference():
    sites = [{"id": f"hole_{i}", "kind": "hole", "x": x, "y": y, "radius_mm": 8, "px_per_mm": 1}
             for i, (x, y) in enumerate(MASTER_POSE.apply(np.array(CENTRES)))]
    return orientation.teach(_image(MASTER_POSE), MASTER_POSE, sites, 270)


@pytest.mark.parametrize("dx,dy,angle", [(10, -15, 4), (-22, 17, -5), (35, 18, 7)])
def test_nearby_placements_keep_the_right_constellation(dx, dy, angle):
    ref = _reference()
    assert orientation.valid(ref)
    actual = Pose2D(210 + dx, 175 + dy, math.radians(angle), 1.02)
    seed = Pose2D(actual.x - 3, actual.y + 2, actual.theta, actual.scale)
    incorrect = Pose2D(actual.x, actual.y, actual.theta + math.pi, actual.scale)
    best, score, rival, offset, _, hits = orientation.select(_image(actual), [incorrect, seed], ref)
    assert best == 1
    assert score >= orientation.HOLE_MIN_SCORE and score - rival >= orientation.RIVAL_MARGIN
    assert math.dist(offset, (3, -2)) <= 1.5
    assert np.all(hits >= orientation.HOLE_MIN_SCORE)


def test_reflection_and_half_turn_cannot_use_same_outline_to_pass():
    ref = _reference()
    for axes in orientation.RIVALS:
        assert orientation.select(_image(MASTER_POSE, axes=axes), [MASTER_POSE], ref)[1] == 0


def test_two_complete_constellations_are_ambiguous():
    ref = _reference()
    gray = np.minimum(_image(MASTER_POSE), _image(MASTER_POSE, axes=(-1, 1)))
    _, score, rival, *_ = orientation.select(gray, [MASTER_POSE], ref)
    assert score >= orientation.HOLE_MIN_SCORE and rival > 0 and score - rival < orientation.RIVAL_MARGIN


def test_one_blocked_hole_can_still_be_located_but_two_do_not_prove_pose():
    ref = _reference()
    assert orientation.fit(_image(MASTER_POSE, blocked=(0,)), MASTER_POSE, ref)[0] >= orientation.HOLE_MIN_SCORE
    assert orientation.fit(_image(MASTER_POSE, blocked=(0, 1)), MASTER_POSE, ref)[0] == 0


def test_formal_qualification_needs_distinct_positives_and_specific_challenges():
    program = Program(number=2, name="orientation test", resources={"regression": {
        "orientation_ng": {"opposite": "opposite_hand", "rotated": "wrong_orientation"}}})
    good = {"pass": True, "orientation_pose": [100, 120, 0], "orientation_image": "g1"}
    moved = {"pass": True, "orientation_pose": [110, 120, 0.025], "orientation_image": "g2"}
    wrong = {"pass": True, "orientation_reject": "locator", "orientation_image_id": "opposite", "orientation_image": "b1"}
    rotated = {**wrong, "orientation_image_id": "rotated", "orientation_image": "b2"}
    other_failure = {**rotated, "orientation_reject": None}
    gaps = ProgramServiceImpl._orientation_gaps
    assert len(gaps(program, "locator", [good, dict(good), wrong, other_failure])) == 2
    assert len(gaps(program, "locator", [good, moved, wrong, {**rotated, "orientation_image": "b1"}])) == 1
    assert gaps(program, "locator", [good, moved, wrong, rotated]) == []


def test_guided_pose_allows_small_placement_drift_without_replacing_landmark_proof():
    from clcvision.inspect.orientation_training import guided_placement
    from clcvision.model.program import ToolSpec

    tool = ToolSpec(id="locator", name="Locator", type="locate.pattern",
                    roi={"x": 960, "y": 540, "w": 650, "h": 750},
                    params={"orientation_required": True, "angle_range_deg": 5, "search_margin_mm": 20},
                    limits={"score": {"lo": 0.6}})
    guided_placement(tool, (1080, 1920, 3), 930, 515)
    assert tool.params["orientation_required"] is True
    assert tool.params["angle_range_deg"] >= 7
    assert tool.params["search_margin_mm"] > 37.8
    assert tool.limits["score"].lo == 0.6
    assert tool.limits["x_px"].lo == pytest.approx(892.2)
    assert tool.limits["y_px"].hi == pytest.approx(552.8)
    assert tool.limits["angle_deg"].hi == 5
