"""Simulated defects: inputs untouched, the region really changes, the rest stays identical."""
import numpy as np
import pytest

from clcvision.testing import inject


def _img():
    img = np.full((120, 160, 3), 60, np.uint8)
    img[50:62, 70:84] = 230                         # a bright "clip"
    return img


def test_remove_feature_inpaints_only_the_region():
    img = _img()
    out, info = inject.remove_feature(img, 70, 50, 14, 12)
    assert img[55, 75, 0] == 230                     # input untouched
    assert out[55, 75, 0] < 120 and info["defect"] == "removed"
    assert np.array_equal(out[:30], img[:30])


def test_cover_shift_darken_blur():
    img = _img()
    cov, _ = inject.cover_feature(img, 70, 50, 14, 12)
    assert abs(int(cov[55, 75, 0]) - 60) < 10
    sh, info = inject.shift_part(img, dx=10, dy=0)
    assert sh[55, 85, 0] == 230 and info["dx_px"] == 10
    dk, _ = inject.darken(img, 0.5)
    assert dk[0, 0, 0] == 30
    bl, _ = inject.blur(img, 3)
    assert bl[55, 70, 0] < 230


def test_region_outside_image_is_refused():
    with pytest.raises(ValueError):
        inject.remove_feature(_img(), 500, 500, 10, 10)
