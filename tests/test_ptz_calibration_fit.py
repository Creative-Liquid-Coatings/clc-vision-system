"""The calibration's focal-length fit on the PTZ simulator, against its truth (lane FLAKY, 2026-11-25).

The mean-shift fit (_fit_f) matched the window-weighted mean displacement of the central part, but phase correlation
follows where the detail is, and over a wide-angle patch a step's displacement varies by several per cent: at the
simulator's home pose the wide-zoom focal length came out 0.4 % high, at other poses -1.4 % .. +3.3 %. A panorama only
corrects tile positions, not scale, so its tiles landed 2-3.6 px off (tests/test_ptz_stitch.py). _refine_f warps the
second picture into the first through the exact pinhole rotation and zeroes the shift that is left.
"""
from __future__ import annotations

import numpy as np
import pytest

from clcvision.ptz.geometry import hfov_from_focal
from clcvision.ptz.model import _fit_f, _refine_f, crop_for, default_model, measure
from clcvision.ptz.sim import PtzSimDriver, SimOptics

W, H = 480, 270
RANGES = {"pan": {"min": -170, "max": 170, "step": 1, "default": 0},
          "tilt": {"min": -90, "max": 90, "step": 1, "default": 0},
          "zoom": {"min": 0, "max": 16384, "step": 1, "default": 0}, "focus": None}


class _Clock:
    t = 0.0


@pytest.fixture(scope="module")
def shots():
    """Pictures of a still camera at known poses (virtual time: every shot is taken long after the motors stopped)."""
    clk = _Clock()
    optics = SimOptics(width=W, height=H, hfov0=55.0, mag_max=9.0, noise=1.5)
    drv = PtzSimDriver(width=W, height=H, optics=optics, time_scale=20, fps=60, clock=lambda: clk.t,
                       sleep=lambda s: None, wall=lambda: 1_795_000_000.0 + clk.t)
    cam = drv.camera("PTZSIM-01")

    def shot(**kw):
        cam.command(**kw)
        clk.t += 30.0
        return cam.render()[0]
    return optics, shot


@pytest.mark.parametrize("pose", [(-2, -12), (-10, -20), (-20, -12), (15, -15), (5, -5)])
@pytest.mark.parametrize("axis", ["pan", "tilt"])
def test_refined_focal_length_matches_the_lens_at_any_pose(shots, pose, axis) -> None:
    optics, shot = shots
    prior = default_model("CAM-X", RANGES, W, H, name="generic")
    p0, t0 = pose
    s = 7
    truth = optics.f(0)
    shot(pan=p0 - s, tilt=t0 - s, zoom=0)           # approach like the calibration does (same backlash side)
    a = shot(pan=p0, tilt=t0)
    b = shot(pan=p0 + s) if axis == "pan" else shot(tilt=t0 + s)
    cr = crop_for(hfov_from_focal(W, truth))
    dx, dy, _ = measure(a, b, cr)
    f_mean = _fit_f(dx if axis == "pan" else dy, prior.f(0), axis, pose, s, prior, W, H, cr)
    f = _refine_f(a, b, f_mean, axis, pose, s, prior, cr)
    assert abs(f / truth - 1) < 0.0015, (pose, axis, f_mean / truth - 1, f / truth - 1)


def test_refine_keeps_the_fit_when_the_pictures_do_not_match() -> None:
    prior = default_model("CAM-X", RANGES, W, H, name="generic")
    rng = np.random.default_rng(5)
    a = rng.integers(0, 255, (H, W, 3), dtype=np.uint8)
    b = rng.integers(0, 255, (H, W, 3), dtype=np.uint8)
    assert _refine_f(a, b, 470.0, "pan", (0, 0), 7, prior) == 470.0
