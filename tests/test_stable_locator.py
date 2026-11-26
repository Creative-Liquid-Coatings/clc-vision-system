"""Lane STABLE: the CAD locator's fine search is multi-start and deterministic, reports how unique the pose is
(pose_margin, alt) and keeps the taught pose when two poses fit about equally (prior / hysteresis)."""
import math

import cv2
import numpy as np

from clcvision.cad import match2d as m2

# an asymmetric part outline (px, master image), ~420 x 300 px
POLY = np.array([[0, 0], [420, 0], [420, 90], [300, 90], [300, 300], [180, 300], [180, 160], [60, 160], [60, 90],
                 [0, 90]], np.float64)
CENTRE = m2.polygon_centroid(POLY)


def _model():
    return m2.build_outline_model("p", "P1", "RH", POLY, CENTRE)


def _placed(x, y, deg, s):
    th = math.radians(deg)
    c, si = math.cos(th), math.sin(th)
    d = (POLY - CENTRE) * s
    return np.stack([c * d[:, 0] - si * d[:, 1] + x, si * d[:, 0] + c * d[:, 1] + y], axis=1)


def _picture(poses, *, filled=True, noise=0.0, seed=0):
    img = np.full((900, 1200), 60, np.uint8)
    for p in poses:
        pts = np.rint(_placed(*p) * 16).astype(np.int32)
        if filled:
            cv2.fillPoly(img, [pts], 170, cv2.LINE_AA, 4)
        else:
            cv2.polylines(img, [pts], True, 170, 4, cv2.LINE_AA, 4)
    img = cv2.GaussianBlur(img, (0, 0), 1.2).astype(np.float64)
    if noise:
        img += np.random.default_rng(seed).normal(0.0, noise, img.shape)
    return cv2.cvtColor(np.clip(img, 0, 255).astype(np.uint8), cv2.COLOR_GRAY2BGR)


def _window(x, y, deg, s, m=80.0):
    return m2.SearchWindow((x - m, y - m, x + m, y + m), deg, 8.0, s * 0.96, s * 1.04)


TRUE = (610.0, 450.0, 3.0, 1.0)


def test_same_picture_same_pose_bit_for_bit():
    img = _picture([TRUE])
    a = m2.locate(m2.Features(img), [_model()], _window(600, 445, 0.0, 1.0))[0]
    b = m2.locate(m2.Features(img.copy()), [_model()], _window(600, 445, 0.0, 1.0))[0]
    assert (a.x, a.y, a.theta, a.scale, a.alignment) == (b.x, b.y, b.theta, b.scale, b.alignment)


def test_noise_only_pictures_give_poses_within_half_a_degree_and_half_a_percent():
    model = [_model()]
    got = []
    for seed in range(5):
        c = m2.locate(m2.Features(_picture([TRUE], noise=3.0, seed=seed)), model, _window(600, 445, 0.0, 1.0))[0]
        got.append((math.degrees(c.theta), c.scale, c.x, c.y))
    a = np.array(got)
    assert np.ptp(a[:, 0]) <= 0.5 and np.ptp(a[:, 1]) <= 0.005, got
    assert abs(np.median(a[:, 0]) - TRUE[2]) < 0.5 and abs(np.median(a[:, 1]) - 1.0) < 0.01
    assert np.ptp(a[:, 2]) <= 2.0 and np.ptp(a[:, 3]) <= 2.0


def test_unique_part_reports_a_clear_margin():
    c = m2.locate(m2.Features(_picture([TRUE])), [_model()], _window(600, 445, 0.0, 1.0),
                  prior=m2.PosePrior(600, 445, 0.0, 1.0))[0]
    assert c.pose_margin is None or c.pose_margin > 0.03
    assert c.pose_from in ("best", "taught pose")
    assert abs(math.degrees(c.theta) - TRUE[2]) < 0.5


def test_two_equal_fits_keep_the_taught_pose_and_report_the_other():
    """Two outlines of the part drawn 5 deg / 4 % apart with the same contrast: both fit the drawing about equally.
    The taught pose wins (whichever it is) and the other pose is reported with a small margin."""
    p1 = (590.0, 455.0, -2.5, 1.0)
    p2 = (630.0, 440.0, 3.5, 0.96)
    img = _picture([p1, p2], filled=False)
    feat = m2.Features(img)
    win = _window(610, 448, 0.5, 0.98)
    for want, other in ((p1, p2), (p2, p1)):
        c = m2.locate(feat, [_model()], win, prior=m2.PosePrior(*want))[0]
        assert abs(math.degrees(c.theta) - want[2]) < 1.5 and abs(c.scale - want[3]) < 0.015, \
            (math.degrees(c.theta), c.scale, want)
        assert abs(c.x - want[0]) < 8 and abs(c.y - want[1]) < 8
        assert c.alt is not None and abs(math.degrees(c.alt.theta) - other[2]) < 1.5, c.groups
        assert c.pose_margin is not None and abs(c.pose_margin) < m2.PRIOR_MARGIN + 0.03 and c.poses >= 2


def test_without_starts_or_prior_the_search_is_single_start():
    img = _picture([TRUE])
    c = m2.locate(m2.Features(img), [_model()], _window(600, 445, 0.0, 1.0), starts=0)[0]
    assert c.pose_margin is None and c.alt is None and c.groups is None
