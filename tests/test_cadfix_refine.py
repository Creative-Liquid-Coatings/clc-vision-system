"""Lane CADFIX item 1: the CAD locator's fine search stays inside its own search range, so the same picture gives the
same pose whichever search (full or near the taught pose) found the part first. Synthetic pictures; on the old code
(match2d._refine without bounds) the climb walks out of the window and these tests fail."""
import math

import cv2
import numpy as np
import pytest

from clcvision.cad.match2d import Features, SearchWindow, build_outline_model, locate, polygon_centroid


def _shape() -> np.ndarray:
    """An arch-liner-like outline: a 360 x 300 px plate with a quarter disc (radius 160) cut from one corner."""
    t = np.radians(np.linspace(90.0, 0.0, 25))
    arc = np.stack([160.0 * np.cos(t), 160.0 * np.sin(t)], axis=1)
    return np.vstack([arc, [[360.0, 0.0], [360.0, 300.0], [0.0, 300.0]]])


def _scene(scale: float = 1.0, shift=(0.0, 0.0), seed: int = 3) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    img = np.full((720, 1000, 3), (70, 95, 120), np.uint8)
    img = cv2.add(img, rng.integers(0, 18, img.shape, dtype=np.uint8))
    base = _shape()
    c = polygon_centroid(base)
    poly = (base - c) * scale + np.array([500.0, 360.0]) + np.asarray(shift)
    cv2.fillPoly(img, [np.rint(poly).astype(np.int32)], (25, 25, 28))
    return cv2.GaussianBlur(img, (0, 0), 1.0), poly


@pytest.fixture(scope="module")
def model():
    base = _shape()
    c = polygon_centroid(base)
    poly = base - c + np.array([500.0, 360.0])
    return build_outline_model("t", "P1", "RH", poly, polygon_centroid(poly))


def test_scale_stays_inside_the_window(model):
    img, _ = _scene(scale=1.0)
    feat = Features(img)
    # a taught pose 0.90 +- 4 %: the part in this picture is at 1.00, outside the window
    win = SearchWindow((420.0, 280.0, 580.0, 440.0), 0.0, 8.0, 0.90 * 0.96, 0.90 * 1.04)
    found = locate(feat, [model], win)
    assert found
    assert win.scale_lo - 1e-9 <= found[0].scale <= win.scale_hi + 1e-9, found[0].scale


def test_position_and_angle_stay_inside_the_window(model):
    img, _ = _scene(scale=1.0, shift=(40.0, 0.0))      # the part's origin at x = 540
    feat = Features(img)
    win = SearchWindow((440.0, 330.0, 520.0, 390.0), 6.0, 3.0, 0.96, 1.04)
    found = locate(feat, [model], win)
    assert found
    c = found[0]
    assert 440.0 - 1e-6 <= c.x <= 520.0 + 1e-6 and 330.0 - 1e-6 <= c.y <= 390.0 + 1e-6, (c.x, c.y)
    assert 3.0 - 1e-6 <= math.degrees(c.theta) <= 9.0 + 1e-6, math.degrees(c.theta)


def test_full_and_hint_search_agree_on_the_same_picture(model):
    img, _ = _scene(scale=0.95, shift=(12.0, -7.0), seed=5)
    feat = Features(img)
    full = locate(feat, [model], SearchWindow((0.0, 0.0, 1000.0, 720.0), 0.0, 180.0, 0.9, 1.1))[0]
    hint = {"x": full.x, "y": full.y, "angle_deg": math.degrees(full.theta), "scale": full.scale}
    m, s = 80.0, hint["scale"]
    near = locate(Features(img), [model], SearchWindow((hint["x"] - m, hint["y"] - m, hint["x"] + m, hint["y"] + m),
                                                     hint["angle_deg"], 8.0, s * 0.96, s * 1.04))[0]
    assert abs(near.x - full.x) < 1.0 and abs(near.y - full.y) < 1.0
    assert abs(near.scale - full.scale) < 0.004 and abs(math.degrees(near.theta - full.theta)) < 0.3
    assert abs(full.scale - 0.95) < 0.01


def test_a_part_inside_the_window_is_found_exactly_as_before(model):
    img, _ = _scene(scale=1.02, shift=(5.0, 3.0), seed=9)
    found = locate(Features(img), [model], SearchWindow((440.0, 300.0, 560.0, 420.0), 0.0, 8.0, 0.96, 1.08))[0]
    assert abs(found.scale - 1.02) < 0.006 and abs(found.x - 505.0) < 1.6 and abs(found.y - 363.0) < 1.6
    assert found.support > 0.8
