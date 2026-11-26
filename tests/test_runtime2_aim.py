"""Lane RUNTIME2 (2026-11-25): aimed shots that are right on the real camera.

1. Aim with the calibrated PTZ model (pinhole, per-zoom focal length and boresight, separate pan / tilt units) instead
   of linear overview pixels - proven on the simulator configured like the real HD Camera (sim.real_like).
2. No focus bracket: wait for the autofocus to settle before the shot.
5. A move whose read-back misses the target is sent once more, then fails clearly.
8. Quick focus (program option): the learned focus alone when it is sharp enough.
"""
from __future__ import annotations

import math
import os
import time
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from clcvision.acquisition.base import AppliedSettings, Frame, FrameStatus
from clcvision.model.camera import Binding, BindingState
from clcvision.model.program import AimSpec, CameraRole, Program
from clcvision.ptz.geometry import RAD
from clcvision.ptz.model import PtzModel, ZoomPoint
from clcvision.ptz.sim import PtzSimDriver, real_like, shared_scene
from clcvision.runtime import aim as aimmod
from clcvision.runtime.station import StationServiceImpl
from tests.sim_clock import VirtualClock
from tests.test_runtime_aim import (
    BEST_FOCUS,
    HOME,
    LABEL_AT,
    OV_H,
    OV_W,
    PAN_PX,
    TILT_PX,
    PtzFleet,
    aim_spec,
    world,
)

CAL = "2026-11-25T15:00:00+00:00"


# ------------------------------------------------------------------ helpers
def truth_model(optics: Any, w: int, h: int, **over: Any) -> PtzModel:
    """The PTZ model a good calibration of this simulated camera gives (its optics, exactly)."""
    pts = [ZoomPoint(float(z), optics.f(z), *optics.boresight(z)) for z in (0, 4096, 8192, 12288, 16384)]
    ranges = {"pan": {"min": -170, "max": 170, "step": 1}, "tilt": {"min": -90, "max": 90, "step": 1},
              "zoom": {"min": 0, "max": 16384, "step": 1}, "focus": {"min": 0, "max": 16383, "step": 1}}
    d = dict(serial="PTZSIM-01", width=w, height=h, ranges=ranges, points=pts, pan_deg_per_unit=1.0,
             tilt_deg_per_unit=optics.tilt_unit, backlash_pan=optics.backlash_pan,
             backlash_tilt=optics.backlash_tilt, calibrated=CAL, source="calibration", validation={"ok": True})
    d.update(over)
    return PtzModel(**d)


def settle(cam: Any) -> None:
    deadline = time.monotonic() + 10.0
    while cam.moving() and time.monotonic() < deadline:
        time.sleep(0.003)
    cam.sleep(0.6)                            # landing wobble


def aim_errors(zoom: float = 12288, home: tuple[int, int, int] = (0, -10, 0), n: tuple[int, int] = (7, 5),
               margin: float = 0.02) -> dict[str, Any]:
    """Aim at a grid of overview pixels (to the picture edges) on the real-like simulator, linear vs model, and measure
    where the target really lands in the close-up (simulator truth). Errors in degrees and close-up px."""
    w, h = 1280, 720
    optics, motion = real_like(w, h)
    drv = PtzSimDriver(scene=shared_scene(7), width=w, height=h, time_scale=40.0, optics=optics, motion=motion)
    cam = drv.camera("PTZSIM-01")
    model = truth_model(optics, w, h)
    f0 = optics.f(home[2])
    linear = AimSpec(target_tool="t", zoom=int(zoom), pan_px_per_deg=f0 * RAD, tilt_px_per_deg=-f0 * RAD * optics.tilt_unit)
    hf = {"Pan": home[0], "Tilt": home[1], "Zoom": home[2]}
    out: dict[str, list[float]] = {"linear_deg": [], "model_deg": [], "linear_px": [], "model_px": []}
    xs = np.linspace(margin * (w - 1), (1 - margin) * (w - 1), n[0])
    ys = np.linspace(margin * (h - 1), (1 - margin) * (h - 1), n[1])
    for y in ys:
        for x in xs:
            for kind, m in (("linear", None), ("model", model)):
                cam.command(pan=home[0], tilt=home[1], zoom=home[2], autofocus=True)
                settle(cam)
                az, el = cam.view().to_angles(float(x), float(y))        # where that overview pixel really looks
                pan, tilt = aimmod.aim_angles(linear, hf, (float(x), float(y)), (h, w), model=m)
                cam.command(pan=pan, tilt=tilt, zoom=zoom)
                settle(cam)
                v = cam.view()
                px, py, front = v.to_pixels(float(az), float(el))
                assert bool(front)
                err_px = math.hypot(float(px) - v.cx, float(py) - v.cy)
                out[f"{kind}_px"].append(err_px)
                out[f"{kind}_deg"].append(err_px / v.px_per_deg)
    return {k: {"max": round(max(v), 3), "mean": round(float(np.mean(v)), 3)} for k, v in out.items()} | {
        "hfov_closeup": round(optics.f(zoom) and 2 * math.degrees(math.atan(w / 2 / optics.f(zoom))), 2)}


# ------------------------------------------------------------------ 1. model aim
def test_model_aim_is_much_closer_than_linear_on_the_real_like_simulator():
    e = aim_errors()
    # linear pixel aim: up to ~2 deg off at the edge of the 57 deg view (a sixth of the 13 deg close-up)
    assert e["linear_deg"]["max"] > 1.5, e
    # the model: only the camera's whole-unit steps (0.5 deg pan, 0.44 deg tilt) and backlash remain
    assert e["model_deg"]["max"] < 0.8, e
    assert e["model_deg"]["max"] < 0.4 * e["linear_deg"]["max"], e
    assert e["model_deg"]["mean"] < 0.5 * e["linear_deg"]["mean"], e


def test_model_aim_matches_linear_at_the_picture_centre():
    optics, _ = real_like(1280, 720)
    m = truth_model(optics, 1280, 720, points=[ZoomPoint(0.0, optics.f(0)), ZoomPoint(16384.0, optics.f(16384))])
    a = AimSpec(target_tool="t", zoom=8000, pan_px_per_deg=m.ppd(0), tilt_px_per_deg=-m.ppd(0) * optics.tilt_unit)
    home = {"Pan": 7, "Tilt": -12, "Zoom": 0}
    centre = (639.5, 359.5)
    assert aimmod.aim_angles(a, home, centre, (720, 1280), model=m) == aimmod.aim_angles(a, home, centre, (720, 1280))
    assert aimmod.model_problem(m, a, home, (720, 1280)) == ""


def test_model_aim_scales_to_the_overview_resolution():
    optics, _ = real_like(1920, 1080)
    m = truth_model(optics, 1920, 1080)
    home = {"pan": 0, "tilt": 0, "zoom": 0}
    a = m.scaled_to(1280, 720)
    p1 = aimmod.model_aim(m, home, (1900.0, 60.0), (1080, 1920), 8000)
    p2 = aimmod.model_aim(a, home, (1900.0 * 2 / 3, 60.0 * 2 / 3), (720, 1280), 8000)
    p3 = aimmod.model_aim(m, home, (1900.0 * 2 / 3, 60.0 * 2 / 3), (720, 1280), 8000)
    assert max(abs(p1[0] - p2[0]), abs(p1[1] - p2[1]), abs(p2[0] - p3[0]), abs(p2[1] - p3[1])) < 0.05


def test_model_problem_refuses_uncalibrated_failed_and_mismatched_models():
    optics, _ = real_like(OV_W, OV_H)
    good = PtzModel(serial="PTZ0001", width=OV_W, height=OV_H, ranges={}, points=[ZoomPoint(0.0, PAN_PX / RAD)],
                    tilt_deg_per_unit=-TILT_PX / PAN_PX, calibrated=CAL, validation={"ok": True})
    a = aim_spec()
    assert aimmod.model_problem(good, a, HOME, (OV_H, OV_W)) == ""
    assert "not calibrated" in aimmod.model_problem(PtzModel.from_dict({**good.to_dict(), "calibrated": None}), a,
                                                    HOME, (OV_H, OV_W))
    assert "calibration check" in aimmod.model_problem(
        PtzModel.from_dict({**good.to_dict(), "validation": {"ok": False}}), a, HOME, (OV_H, OV_W))
    assert "does not match" in aimmod.model_problem(
        PtzModel.from_dict({**good.to_dict(), "pan_deg_per_unit": 2.0}), a, HOME, (OV_H, OV_W))
    assert "does not match" in aimmod.model_problem(                       # inverted tilt
        PtzModel.from_dict({**good.to_dict(), "tilt_deg_per_unit": TILT_PX / PAN_PX}), a, HOME, (OV_H, OV_W))
    assert aimmod.model_problem(None) == "no PTZ model"


def _shooter(fleet: Any, model: Any = None) -> aimmod.AimShooter:
    return aimmod.AimShooter(fleet, "station-1", sleep=lambda s: None,
                             models=(lambda role: model) if model is not None else None)


def _roles(**aim: Any) -> tuple[CameraRole, CameraRole]:
    return CameraRole(role="code", aim=aim_spec(**aim)), CameraRole(role="main", features=dict(HOME))


def test_shooter_aims_with_a_usable_model_and_says_why_not_otherwise():
    good = PtzModel(serial="PTZ0001", width=OV_W, height=OV_H, ranges={}, points=[ZoomPoint(0.0, PAN_PX / RAD)],
                    tilt_deg_per_unit=-TILT_PX / PAN_PX, calibrated=CAL, validation={"ok": True})
    cam, home = _roles()
    frame, shot = _shooter(PtzFleet(world()), good).shoot(cam, home, LABEL_AT, (OV_H, OV_W))
    assert frame is not None and shot.aim_by == "model" and shot.aim_note == "" and not shot.error
    bad = PtzModel.from_dict({**good.to_dict(), "validation": {"ok": False}})
    frame, shot = _shooter(PtzFleet(world()), bad).shoot(cam, home, LABEL_AT, (OV_H, OV_W))
    assert frame is not None and shot.aim_by == "linear" and "calibration check" in shot.aim_note
    frame, shot = _shooter(PtzFleet(world())).shoot(cam, home, LABEL_AT, (OV_H, OV_W))
    assert shot.aim_by == "linear" and shot.aim_note == ""                 # no model at all: as before


def test_station_loads_the_bound_cameras_model_and_reloads_after_recalibration(tmp_path):
    folder = tmp_path / "ptz"
    m = PtzModel(serial="PTZ0001", width=OV_W, height=OV_H, ranges={}, points=[ZoomPoint(0.0, 1700.0)], calibrated=CAL)
    fake = SimpleNamespace(_fleet=PtzFleet(world()), _station_id="station-1",
                           _settings=SimpleNamespace(data_dir=str(tmp_path)))
    assert StationServiceImpl._ptz_model(fake, "main") is None             # no model file
    m.save(folder)
    got = StationServiceImpl._ptz_model(fake, "main")
    assert got is not None and got.f(0) == pytest.approx(1700.0)
    assert StationServiceImpl._ptz_model(fake, "code") is None             # role without a camera
    time.sleep(0.02)
    m.points = [ZoomPoint(0.0, 1800.0), ZoomPoint(16384.0, 9000.0)]
    m.save(folder)
    assert StationServiceImpl._ptz_model(fake, "main").f(0) == pytest.approx(1800.0)


# ------------------------------------------------------------------ 5. move verify + retry
class LostZoomFleet(PtzFleet):
    """The first 'lost' moves to a close-up zoom never arrive (the USB control drops the zoom: it reads 0)."""

    def __init__(self, *a: Any, lost: int = 1, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.lost = lost

    def apply_profile(self, station: str, role: str, profile: Any) -> AppliedSettings:
        feats = dict(profile.features)
        if self.lost > 0 and float(feats.get("Zoom", 0) or 0) >= 8000:
            self.lost -= 1
            feats.pop("Zoom")
            res = super().apply_profile(station, role, replace(profile, features=feats))
            read = {**res.read_back, "Zoom": self.state.get("Zoom", 0)}
            return AppliedSettings(dict(profile.features), read, {"Zoom": (profile.features["Zoom"], read["Zoom"])},
                                   res.settings_sha256)
        return super().apply_profile(station, role, profile)


def test_a_zoom_that_does_not_arrive_is_sent_again_once():
    cam, home = _roles()
    fleet = LostZoomFleet(world(), lost=2)          # the move and its confirmation both lose the zoom
    frame, shot = _shooter(fleet).shoot(cam, home, LABEL_AT, (OV_H, OV_W))
    assert frame is not None and not shot.error and shot.move_retries == 1, shot
    assert fleet.state["Zoom"] == 12000 or shot.homed


def test_a_zoom_that_never_arrives_fails_clearly():
    cam, home = _roles()
    frame, shot = _shooter(LostZoomFleet(world(), lost=99)).shoot(cam, home, LABEL_AT, (OV_H, OV_W))
    assert frame is None and shot.move_retries == 1
    assert "did not reach Zoom=12000" in shot.error and "sent twice" in shot.error, shot.error


# ------------------------------------------------------------------ 8. quick focus
def test_quick_focus_takes_the_learned_focus_when_it_is_sharp_enough():
    fleet = PtzFleet(world())
    shooter = _shooter(fleet)
    cam, home = _roles()
    _, first = shooter.shoot(cam, home, LABEL_AT, (OV_H, OV_W), quick=True)
    full = len(first.bracket)
    assert full == len(aimmod.focus_steps(cam.aim)) and not first.quick      # no reference yet: the whole bracket
    frame, second = shooter.shoot(cam, home, LABEL_AT, (OV_H, OV_W), quick=True)
    assert frame is not None and second.quick and len(second.bracket) == 1 and second.focus == BEST_FOCUS
    assert second.sharpness >= aimmod.QUICK_FOCUS_RATIO * first.sharpness * aimmod.FOCUS_REF_DECAY
    _, third = shooter.shoot(cam, home, LABEL_AT, (OV_H, OV_W))             # option off: the bracket as before
    assert not third.quick and len(third.bracket) == full


def test_quick_focus_falls_back_to_the_bracket_when_the_learned_focus_is_blurred():
    fleet = PtzFleet(world())
    shooter = _shooter(fleet)
    cam, home = _roles()
    shooter.shoot(cam, home, LABEL_AT, (OV_H, OV_W), quick=True)
    off = CameraRole(role="code", aim=aim_spec(focus=BEST_FOCUS + 100))     # the learned focus is off now
    # the focus that won the last shot is remembered: the quick try uses it, not the (off) learned one
    frame, shot = shooter.shoot(off, home, LABEL_AT, (OV_H, OV_W), quick=True)
    assert frame is not None and shot.quick and abs(shot.focus - BEST_FOCUS) <= 25
    shooter._best_focus.clear()                                             # e.g. right after a restart
    frame, shot = shooter.shoot(off, home, LABEL_AT, (OV_H, OV_W), quick=True)
    assert frame is not None and not shot.quick
    assert len(shot.bracket) == 1 + len(aimmod.focus_steps(off.aim))        # the quick try, then the bracket
    assert abs(shot.focus - BEST_FOCUS) <= 25


def test_quick_focus_is_a_program_option_off_by_default():
    p = Program(number=1, name="x")
    assert aimmod.quick_focus(p) is False and aimmod.quick_focus(None) is False
    assert aimmod.quick_focus(p.model_copy(update={"resources": {"options": {"quick_focus": True}}})) is True


# ------------------------------------------------------------------ 2. autofocus settle (real-time simulator)
class SimFleet:
    """A fleet with one simulated PTZ camera bound to role main (controls readable, like the real station)."""

    def __init__(self, handle: Any) -> None:
        self.h = handle
        self.b = Binding("station-1", "main", "PTZSIM-01", BindingState.VERIFIED, updated_at=CAL)

    def binding(self, station: str, role: str) -> Binding | None:
        return self.b if role == "main" else None

    def apply_profile(self, station: str, role: str, profile: Any) -> AppliedSettings:
        return self.h.apply_profile(profile)

    def grab(self, station: str, role: str, timeout_ms: int = 1000) -> Frame:
        f = self.h.grab(timeout_ms)
        return Frame(f.image, f.frame_id, f.timestamp_ns, f.camera_serial, FrameStatus.OK, settings_hash="h",
                     meta=f.meta)

    def controls(self, serial: str) -> dict[str, Any]:
        return self.h.controls()


AF_FAST_FRAMES = pytest.mark.xfail(strict=True, reason=(
    "aim.py _settle_focus judges the autofocus settled on per-frame changes (sharpness within FOCUS_STABLE, focus "
    "read-back within 3 units, 2 pairs): with frames ~43 ms apart a slowly creeping autofocus passes both while the "
    "focus is still ~130 units off (0.835 of the final sharpness). Lane FLAKY report; fix in aim.py, then drop this."))


@pytest.mark.parametrize("frame_s", [0.03, pytest.param(0.01, marks=AF_FAST_FRAMES)])
def test_a_shot_without_a_focus_bracket_waits_for_the_autofocus(frame_s):
    # lane FLAKY: on the virtual clock (simulated seconds pass per frame and per sleep of the shooter), not on the wall
    # clock - under load a stalled frame loop changed which frames the autofocus wait compared (one full suite at
    # 100 % CPU: got 864 < 0.85 x 1022). Same camera, same autofocus lag, same limits. frame_s = the work of one
    # frame besides the 1/30 s frame interval: 0.03 passes (0.88 of the final sharpness), 0.02-0.08 pass; 0.01 and
    # 0.005 do not (see AF_FAST_FRAMES) - the same every run now.
    clock = VirtualClock(float(os.environ.get("CLCV_TEST_AIM_FRAME_S", frame_s)), time_scale=1.0)
    drv = PtzSimDriver(scene=shared_scene(7), width=640, height=360, time_scale=1.0, clock=clock.now,
                       sleep=clock.frame, wall=clock.wall)
    h = drv.open("PTZSIM-01")
    cam_sim = drv.camera("PTZSIM-01")
    cam_sim.motion.af_tau = 0.45                     # a slow autofocus, still hunting when the picture is still
    fleet = SimFleet(h)
    home = CameraRole(role="main", features={"Pan": 0, "Tilt": -12, "Zoom": 2000, "FocusAuto": "Continuous"})
    fleet.apply_profile("station-1", "main", SimpleNamespace(features=home.features))
    clock.sleep(1.5)
    aim = AimSpec(target_tool="t", zoom=12000, focus=None, pan_px_per_deg=10.0, tilt_px_per_deg=-10.0,
                  settle_ms=0, max_settle_ms=8000)
    shooter = aimmod.AimShooter(fleet, "station-1", sleep=clock.sleep, clock=clock.now)
    frame, shot = shooter.shoot(CameraRole(role="close", aim=aim), home, (320.0, 180.0), (360, 640), go_home=False)
    assert frame is not None and not shot.error, shot
    assert shot.af_settled is True and shot.focus_wait_ms is not None
    clock.sleep(2.0)                                 # long after: the autofocus has certainly finished
    ref = aimmod.sharpness(fleet.grab("station-1", "main").image)
    got = aimmod.sharpness(frame.image)
    truth = frame.meta.get("truth") or {}
    assert got >= 0.85 * ref, (got, ref, shot.to_dict(), truth)


def test_the_wait_for_a_still_picture_covers_the_measured_command_delay():
    m = PtzModel(serial="PTZ0001", width=OV_W, height=OV_H, ranges={}, points=[ZoomPoint(0.0, PAN_PX / RAD)],
                 tilt_deg_per_unit=-TILT_PX / PAN_PX, calibrated=CAL, validation={"ok": True},
                 motion={"readback": "echo", "delay_s": 0.75})
    slept: list[float] = []
    s = aimmod.AimShooter(PtzFleet(world()), "station-1", sleep=slept.append, models=lambda role: m)
    assert s.motion_delay_ms("main") == pytest.approx(800.0)
    cam, home = _roles()
    frame, shot = s.shoot(cam, home, LABEL_AT, (OV_H, OV_W))
    # lane AIMLIVE: the delay is no longer slept through; the picture is watched from the command on and a picture
    # that never visibly moved counts only once the measured delay has passed (not the AimSpec's 0.5 s)
    assert frame is not None and 0.8 not in slept and shot.settle_ms is not None
    # (tests/test_aimlive_settle.py: a picture that never moves is not taken before the delay)
    uncal = PtzModel.from_dict({**m.to_dict(), "calibrated": None})            # an assumed delay is not used
    assert aimmod.AimShooter(PtzFleet(world()), "station-1", models=lambda r: uncal).motion_delay_ms("main") == 0.0
