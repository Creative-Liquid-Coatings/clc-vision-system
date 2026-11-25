"""Calibration, panorama and scour on the PTZ simulator against its ground truth (lane PTZ, 2026-11-25).

The simulated lens deliberately differs from the default model (55 deg instead of 57, 9x instead of 7.7x) so the
calibration has to measure, not echo its prior.
"""
from __future__ import annotations

import math
import os

import cv2
import numpy as np
import pytest

from clcvision.inspect.jobs import JobCancelled
from clcvision.ptz.control import FeaturePtz, HandleBackend
from clcvision.ptz.geometry import Grid, hfov_from_focal
from clcvision.ptz.model import PtzModel, calibrate, default_model
from clcvision.ptz.panorama import aim_units, build_panorama, capture_angles
from clcvision.ptz.scour import (
    choose_detail,
    fixed_scour,
    plan_scour,
    polygon_angles,
    run_scour,
)
from clcvision.ptz.sim import PtzSimDriver, SimOptics
from clcvision.ptz.stitch import phase_shift

W, H = 480, 270


class VirtualClock:
    """Simulated seconds that pass only when someone waits (lane SPEED2, 2026-11-25).

    The simulator's own clock is wall time x time_scale, so a CPU stall on a loaded PC moved the camera on between
    'settled' and the grab, and panorama tiles landed up to 4 px off (max 2.45-4.04 px under 80 % CPU, ~1.3 median;
    fine on an idle PC). Here the camera advances 1/fps per grabbed frame and by every sleep of the controller (its
    own clock= / sleep= hooks), so the whole capture is the same at any CPU load. The motion, settling, backlash and
    autofocus models are unchanged - only the time base is no longer the wall clock.

    frame_s: simulated time one grabbed frame costs besides its frame interval (rendering + processing): ~5 ms of
    wall time on an idle PC x time_scale 20 = 0.1 s, the conditions these limits were set under. Checked: 0.1 and 0.2
    pass; 0.05 (frames ~2.5 ms of wall time apart) fails the panorama and scour checks - the settle detection then
    calls a still-creeping camera settled (reported to lane PTZ2).

    wall() (lane FLAKY): the wall clock of this time base - the frame timestamps and the controller's command times
    (FeaturePtz(wall=...)). With only now/sleep virtual, the controller still compared frame times with time.time(), so
    which frames counted as 'before the head can have moved' (and the command-to-motion delay calibration measured)
    depended on the CPU load: different frames, a different calibration and panorama in every run (max 1.4-2.9 px).
    Now two runs give the same numbers to the last digit at any load."""

    def __init__(self, frame_s: float = 0.1, time_scale: float = 20.0) -> None:
        self.t = 0.0
        self.frame_s = float(frame_s)
        self.time_scale = float(time_scale)
        self.epoch = 1_795_000_000.0            # a fixed wall-clock start: frame timestamps look like real ones

    def now(self) -> float:
        return self.t

    def wall(self) -> float:
        return self.epoch + self.t / self.time_scale

    def sleep(self, seconds: float) -> None:
        self.t += max(0.0, float(seconds))

    def frame(self, seconds: float) -> None:
        """The simulator's wait for the next frame (1/fps) plus the work of one frame."""
        self.t += max(0.0, float(seconds)) + self.frame_s


@pytest.fixture(scope="module")
def rig():
    optics = SimOptics(width=W, height=H, hfov0=55.0, mag_max=9.0, noise=1.5)
    clock = VirtualClock(float(os.environ.get("CLCV_TEST_PTZ_FRAME_S", "0.1")), time_scale=20)
    drv = PtzSimDriver(time_scale=20, width=W, height=H, optics=optics, fps=60,
                       clock=clock.now, sleep=clock.frame, wall=clock.wall)
    handle = drv.open("PTZSIM-01")
    ptz = FeaturePtz("PTZSIM-01", HandleBackend.of(handle), sleep=clock.sleep, clock=clock.now, wall=clock.wall)
    prior = default_model("CAM-X", ptz.ranges(), W, H, name="generic")
    model = calibrate(ptz, prior)
    pano = build_panorama(ptz, model, pan_range=(-40, 40), tilt_range=(-30, 0))
    return {"drv": drv, "cam": drv.camera("PTZSIM-01"), "optics": optics, "ptz": ptz, "model": model, "pano": pano}


def _ncc(a: np.ndarray, b: np.ndarray, mask: np.ndarray | None = None) -> float:
    a = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY).astype(np.float64)
    b = cv2.cvtColor(b, cv2.COLOR_BGR2GRAY).astype(np.float64)
    if mask is not None:
        a, b = a[mask], b[mask]
    a, b = a - a.mean(), b - b.mean()
    return float((a * b).sum() / math.sqrt((a * a).sum() * (b * b).sum()))


def test_calibration_recovers_field_of_view_and_scale(rig) -> None:
    m, o = rig["model"], rig["optics"]
    assert m.source == "calibration" and m.calibrated
    for pt in m.points:
        truth_f = o.f(pt.zoom)
        assert abs(pt.f_px / truth_f - 1) < 0.03, (pt.zoom, pt.f_px, truth_f)
        assert abs(hfov_from_focal(W, pt.f_px) - hfov_from_focal(W, truth_f)) / hfov_from_focal(W, truth_f) < 0.03
        bp, bt = o.boresight(pt.zoom)
        assert abs(pt.bore_pan - bp) < 0.1 and abs(pt.bore_tilt - bt) < 0.1
    # px per degree at an un-measured zoom (interpolated) and the model's own validation
    z = 6000.0
    assert abs(m.ppd(z) / (o.f(z) * math.pi / 180) - 1) < 0.03
    assert m.validation["ok"] and abs(m.validation["error_pct"]) < 3
    assert m.pan_deg_per_unit == 1.0 and m.tilt_deg_per_unit == 1.0
    assert abs(m.backlash_pan - o.backlash_pan) < 0.05 and abs(m.backlash_tilt - o.backlash_tilt) < 0.05
    assert m.settle["samples"] >= 20


def test_model_round_trip(tmp_path, rig) -> None:
    m = rig["model"]
    m.save(tmp_path)
    m2 = PtzModel.load(tmp_path, m.serial)
    assert m2 is not None and abs(m2.f(5000) - m.f(5000)) < 1e-9 and m2.backlash_pan == m.backlash_pan
    assert abs(m.zoom_for_ppd(m.ppd(7000)) - 7000) < 1.0


def test_panorama_tiles_are_placed_within_two_pixels(rig) -> None:
    pano = rig["pano"]
    g, img, cov = pano["grid"], pano["image"], pano["covered"]
    truth = rig["cam"].scene.truth(g)
    errs = []
    for y in range(0, img.shape[0] - 64, 48):
        for x in range(0, img.shape[1] - 64, 48):
            if not cov[y:y + 64, x:x + 64].all() or truth[y:y + 64, x:x + 64].std() < 8:
                continue
            dx, dy, r = phase_shift(truth[y:y + 64, x:x + 64], img[y:y + 64, x:x + 64])
            if r > 0.2:
                errs.append(math.hypot(dx, dy))
    assert len(errs) > 60
    assert max(errs) < 2.0, f"max {max(errs):.2f} px, median {np.median(errs):.2f}"
    assert len(pano["tiles"]) == 12 and pano["registration"]["pairs_used"] >= 12
    m = pano["ptz_map"]
    assert m["projection"] == "equirect" and m["pan_per_px"] > 0 and m["tilt_per_px"] < 0


def test_aim_from_panorama_centres_the_point(rig) -> None:
    pano, m, ptz, cam = rig["pano"], rig["model"], rig["ptz"], rig["cam"]
    meta = {"width": pano["image"].shape[1], "height": pano["image"].shape[0], "extra": {"ptz_map": pano["ptz_map"]}}
    g = pano["grid"]
    x, y = g.pixels(-18.0, -15.0)                          # the label on the arch liner
    az, el = capture_angles(meta, m, float(x), float(y))
    pan, tilt = aim_units(m, float(az), float(el), 12000, ptz.pose())
    ptz.move(pan=pan, tilt=tilt, zoom=12000, timeout_s=10)
    phys = cam.physical()
    # integer pan/tilt units: the centre lands within half a unit (+ model error) of the point
    assert abs(phys["pan"] - (-18.0)) < 0.6 and abs(phys["tilt"] - (-15.0)) < 0.6


def test_scour_mosaic_matches_ground_truth(rig) -> None:
    pano, m, ptz, cam = rig["pano"], rig["model"], rig["ptz"], rig["cam"]
    meta = {"width": pano["image"].shape[1], "height": pano["image"].shape[0], "extra": {"ptz_map": pano["ptz_map"]}}
    g = pano["grid"]
    xs, ys = g.pixels(np.array([-30.0, -8, -4, -30]), np.array([-9.0, -9, -24, -22]))
    poly = [[float(a), float(b)] for a, b in zip(xs, ys)]
    parts = []
    res = run_scour(ptz, m, meta, poly, detail={"px_per_deg": 40.0}, partial=parts.append)
    assert len(res["tiles"]) >= 4 and len(parts) == len(res["tiles"])
    assert res["coverage"] > 0.99
    assert abs(res["px_per_deg"] - 40.0) < 1.0
    assert all(p["outline"] for p in parts)
    mp = res["ptz_map"]
    mg = Grid(mp["az_at_x0"], mp["el_at_y0"], mp["px_per_deg"], res["image"].shape[1], res["image"].shape[0])
    truth = cam.scene.truth(mg)
    mask = np.zeros(truth.shape[:2], np.uint8)
    cv2.fillPoly(mask, [np.round(np.array(res["polygon"])).astype(np.int32)], 1)
    mask = cv2.erode(mask, np.ones((9, 9), np.uint8)) > 0
    dx, dy, _ = phase_shift(truth, res["image"], 2048)
    assert math.hypot(dx, dy) < 3.0                          # absolute placement (model + registration)
    assert _ncc(truth, res["image"], mask) > 0.9              # the mosaic IS the scene at the requested detail
    assert res["sharpness"]["min_relative"] > 0.4


def test_scour_detail_choices_and_limits(rig) -> None:
    pano, m = rig["pano"], rig["model"]
    meta = {"width": pano["image"].shape[1], "height": pano["image"].shape[0], "extra": {"ptz_map": pano["ptz_map"]},
            "px_per_mm": 0.5}
    poly = [[100, 100], [200, 100], [200, 160]]
    fine = choose_detail(m, "fine", meta, poly)
    finest = choose_detail(m, "finest", meta, poly)
    assert finest["zoom"] == 16384 and fine["zoom"] < finest["zoom"]
    want = choose_detail(m, 2.0, meta, poly)                 # px/mm on the part, via the overview's scale
    assert abs(want["px_per_mm"] - 2.0) < 0.05
    too_much = choose_detail(m, 100.0, meta, poly)
    assert too_much["zoom"] == 16384 and too_much["notes"]
    plan = plan_scour(m, polygon_angles(meta, m, poly), finest["zoom"], 0.25)
    assert plan["tiles"] and all(t["row"] >= 0 for t in plan["tiles"])
    rows = [t["row"] for t in plan["tiles"]]
    assert rows == sorted(rows)                               # top to bottom, serpentine inside rows
    with pytest.raises(Exception, match="three corners"):
        polygon_angles(meta, m, [[1, 1], [2, 2]])


def test_scour_cancel_stops_between_tiles(rig) -> None:
    pano, m, ptz = rig["pano"], rig["model"], rig["ptz"]
    meta = {"width": pano["image"].shape[1], "height": pano["image"].shape[0], "extra": {"ptz_map": pano["ptz_map"]}}
    g = pano["grid"]
    xs, ys = g.pixels(np.array([-35.0, 35, 35, -35]), np.array([-5.0, -5, -30, -30]))
    poly = [[float(a), float(b)] for a, b in zip(xs, ys)]
    seen = []

    def check():
        if len(seen) >= 2:
            raise JobCancelled()
    with pytest.raises(JobCancelled):
        run_scour(ptz, m, meta, poly, detail="finest", partial=seen.append, check=check)
    assert len(seen) == 2


def test_fixed_camera_scour_is_a_native_crop() -> None:
    img = np.random.default_rng(3).integers(0, 255, (400, 600, 3), dtype=np.uint8)
    meta = {"width": 300, "height": 200, "px_per_mm": 1.5}          # overview stored at half size
    res = fixed_scour(img, meta, [[50, 40], [120, 40], [120, 90], [50, 90]])
    assert res["flags"] == ["no zoom on this camera"]
    assert res["px_per_mm"] == pytest.approx(3.0)
    x0, y0 = res["offset"]
    assert np.array_equal(res["image"], img[y0:y0 + res["image"].shape[0], x0:x0 + res["image"].shape[1]])
    assert 140 <= res["image"].shape[1] <= 150
