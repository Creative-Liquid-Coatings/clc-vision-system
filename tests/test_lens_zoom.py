"""Lane LENS (2026-11-25): focus commands after a zoom move that never arrive.

Live, No.102 lost 3 of 20 results (#865, #868, #873) as 'close-up not sharp' after 7-8 s lens waits: 'the focus
read-back is 12220 3046 ms after sending 8211'. The camera's zoom had driven off its target towards the wide end, and its
zoom-tracking lens dragged the focus up ~1700 units/s; the lens wait only watched the focus. The simulator gets the two
camera faults as test-only options (SimMotion.zoom_tracking, runaway_writes / runaway_rate, drop_focus_while_zoom):

- a zoom that runs off under a focus write is sent back and the focus again: the close-up is sharp, not refused;
- a zoom that keeps running off fails the shot quickly with a plain reason (never a blurred picture to judge);
- the first focus write waits for the zoom to have stopped, so a camera that drops focus writes while its zoom moves
  loses none;
- without these faults the camera gets exactly the same commands as before.

"before" = the a0a65fa sequencing: the zoom is not looked at while focusing and a lens running away is not sent manual
focus again (_zoom_ready / _ran_off / lens_again / zoom_watch switched off).
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import cv2
import numpy as np
import pytest

from clcvision.acquisition.base import AppliedSettings, Frame, FrameStatus
from clcvision.model.camera import Binding, BindingState
from clcvision.model.program import AimSpec, CameraRole
from clcvision.ptz.sim import PtzSimDriver, real_like, shared_scene
from clcvision.runtime import aim as aimmod
from tests.sim_clock import VirtualClock

W, H = 320, 180
ZOOM = 8045
HOME = {"Pan": 0, "Tilt": -12, "Zoom": 2000, "FocusAuto": "Continuous"}


class SimFleet:
    """One simulated PTZ camera bound to role main; controls readable (live Zoom/Focus), like the real station."""

    def __init__(self, handle: Any) -> None:
        self.h = handle
        self.b = Binding("station-1", "main", "PTZSIM-01", BindingState.VERIFIED, updated_at="2026-11-25T21:00:00+00:00")
        self.applied: list[dict[str, Any]] = []

    def binding(self, station: str, role: str) -> Binding | None:
        return self.b if role == "main" else None

    def apply_profile(self, station: str, role: str, profile: Any) -> AppliedSettings:
        self.applied.append(dict(profile.features))
        return self.h.apply_profile(profile)

    def grab(self, station: str, role: str, timeout_ms: int = 1000) -> Frame:
        f = self.h.grab(timeout_ms)
        return Frame(f.image, f.frame_id, f.timestamp_ns, f.camera_serial, FrameStatus.OK, settings_hash="h",
                     meta=f.meta)

    def controls(self, serial: str) -> dict[str, Any]:
        return self.h.controls()


def rig(*, before: bool = False, **faults: Any) -> tuple[aimmod.AimShooter, SimFleet, Any, CameraRole, CameraRole]:
    """The real-like simulator (echo Pan/Tilt, a 0.3 s command delay as through the station's own picture path, the
    measured lens 0.2 s + 1900 units/s, a zoom-tracking lens, no focus backlash - AIMLIVE found none) on a virtual
    clock, at the overview pose; a shooter that knows the delay (calibrated model) and aims linearly."""
    clock = VirtualClock(0.03, time_scale=1.0)
    optics, motion = real_like(W, H, latency=0.3, noise=1.0, dof=30.0, backlash_focus=0.0, focus_latency=0.2,
                               focus_speed=1900.0, zoom_tracking=True, **faults)
    drv = PtzSimDriver(scene=shared_scene(7), width=W, height=H, optics=optics, motion=motion, time_scale=1.0,
                       clock=clock.now, sleep=clock.frame, wall=clock.wall)
    fleet = SimFleet(drv.open("PTZSIM-01"))
    sim = drv.camera("PTZSIM-01")
    fleet.apply_profile("station-1", "main", SimpleNamespace(features=HOME))
    clock.sleep(3.0)
    model = SimpleNamespace(calibrated=True, motion={"delay_s": 0.3})
    s = aimmod.AimShooter(fleet, "station-1", sleep=clock.sleep, clock=clock.now, models=lambda role: model)
    s.model_for = lambda aim, home, shape: (None, "")
    if before:
        s._zoom_ready = lambda role, first: None
        s._ran_off = lambda role, zoom: False
        s.lens_again = 0
        s.zoom_watch = False
    best = round(optics.sharp_focus(ZOOM))
    aim = AimSpec(target_tool="find", zoom=ZOOM, focus=best, focus_span=80, focus_step=80, focus_overshoot=200,
                  settle_ms=300, max_settle_ms=10000, pan_px_per_deg=10.0, tilt_px_per_deg=-10.0)
    return s, fleet, sim, CameraRole(role="close", aim=aim), CameraRole(role="main", features=dict(HOME))


def shoot(s: aimmod.AimShooter, cam: CameraRole, home: CameraRole, **kw: Any) -> tuple[Any, aimmod.AimShot]:
    return s.shoot(cam, home, (W / 2, H / 2), (H, W), go_home=False, **kw)


# ------------------------------------------------------------------ the simulator's faults (test-only options)
def test_sim_faults_are_off_by_default_and_do_what_the_real_camera_did():
    _, _, plain, _, _ = rig()
    assert plain.motion.runaway_writes == () and not plain.motion.drop_focus_while_zoom
    s, fleet, sim, cam, home = rig(runaway_writes=(1,))
    sim.command(zoom=ZOOM, autofocus=False)
    sim.sleep(4.0)
    f0 = sim.reported()["focus"]
    sim.command(focus=f0 - 200)                       # a focus-only write: the zoom drives off to the wide end ...
    sim.sleep(2.0)
    rep = sim.reported()
    assert sim.runaways == 1 and rep["zoom"] < ZOOM - 1000
    assert rep["focus"] > f0 + 500                    # ... and the zoom-tracking lens climbs with it (live: +1700/s)
    s2, _, sim2, _, _ = rig(drop_focus_while_zoom=True)
    sim2.command(zoom=ZOOM, autofocus=False)
    sim2.sleep(1.0)                                   # the zoom is still moving
    before = sim2.reported()["focus"]
    sim2.command(focus=before - 500)
    assert sim2.dropped_focus == 1


# ------------------------------------------------------------------ a zoom that runs off under a focus write
@pytest.mark.parametrize("write", [1, 2, 3])
def test_a_zoom_that_runs_off_while_focusing_is_sent_back_and_the_closeup_is_sharp(write):
    s, fleet, sim, cam, home = rig(runaway_writes=(write,))
    frame, shot = shoot(s, cam, home)
    assert sim.runaways == 1
    assert frame is not None and not shot.error, shot
    assert shot.zoom_fixes == 1 and "sent back" in shot.lens_note, shot.lens_note
    assert abs(shot.focus - cam.aim.focus) <= 80 and abs(sim.reported()["zoom"] - ZOOM) <= 3
    # the shot it would have been without the fault (same rig): sharp to within the bracket's step
    ok, _, _, cam2, home2 = rig()
    ref_frame, ref = shoot(ok, cam2, home2)
    assert shot.sharpness >= 0.8 * ref.sharpness, (shot.sharpness, ref.sharpness)
    assert shot.total_ms < ref.total_ms + 3500, (shot.total_ms, ref.total_ms, shot.lens_trace)


def runoff_after_warmup(before: bool) -> tuple[Any, aimmod.AimShot, Any]:
    """Like live: the close-up has been taken before (a sharp reference), then its 2nd focus write runs the zoom off."""
    s, fleet, sim, cam, home = rig(before=before)
    _, warm = shoot(s, cam, home)
    assert not warm.error
    sim.motion.runaway_writes = (sim.focus_writes + 2,)
    frame, shot = shoot(s, cam, home)
    assert sim.runaways == 1
    return frame, shot, warm


def test_before_the_same_runoff_cost_long_lens_waits_and_a_refused_closeup():
    frame, shot, _ = runoff_after_warmup(before=True)
    # live #865 / #868 / #873: 3 s lens caps, a blank bracket retaken, refused as not sharp (no false NG, but lost)
    assert frame is None and shot.error.startswith("close-up not sharp"), shot
    assert (shot.lens_ms or 0) > 3000 and shot.total_ms > 8000, (shot.lens_ms, shot.total_ms)
    frame2, shot2, warm = runoff_after_warmup(before=False)
    assert frame2 is not None and not shot2.error and shot2.zoom_fixes == 1, shot2
    assert shot2.sharpness >= 0.8 * warm.sharpness and shot2.total_ms < shot.total_ms - 4000, (shot2, shot.total_ms)


def test_quick_focus_survives_a_runoff_on_its_one_write():
    s, fleet, sim, cam, home = rig()
    _, first = shoot(s, cam, home, quick=True)                       # learns the reference
    assert not first.error
    sim.motion.runaway_writes = (sim.focus_writes + 1,)               # the quick try's focus write runs the zoom off
    frame, shot = shoot(s, cam, home, quick=True)
    assert frame is not None and shot.quick and shot.zoom_fixes == 1, shot
    assert len(shot.bracket) == 1                                     # no bracket, no retake


def test_a_zoom_that_keeps_running_off_fails_quickly_with_a_plain_reason():
    s, fleet, sim, cam, home = rig(runaway_rate=1.0)
    frame, shot = shoot(s, cam, home)
    assert frame is None and shot.zoom_fixes == aimmod.ZOOM_FIXES
    assert "zoom kept running off the close-up" in shot.error and "sent back 2 times" in shot.error, shot.error
    assert shot.total_ms < 12000, shot.total_ms
    assert shot.homed                                                 # never left zoomed in
    old, _, _, cam2, home2 = rig(runaway_rate=1.0, before=True)
    frame2, shot2 = shoot(old, cam2, home2)
    assert frame2 is None and shot2.error.startswith("close-up not sharp") and shot2.total_ms > shot.total_ms


# ------------------------------------------------------------------ a zoom that runs off while the move settles
class Drift:
    """Live 21:17:47 / 21:18:49 / 21:19:20: the move's zoom went on past its target to the wide end at ~1000 units/s; the
    picture crept (small frame changes that add up, so neither still nor flicker) for 10-14 s, then 'did not reach
    Zoom (it reports 0); sending the move again'. Virtual clock: 33 ms a frame."""

    def __init__(self, z0: float = 9369.0, speed: float = -1000.0) -> None:
        rng = np.random.default_rng(3)
        base = cv2.GaussianBlur((rng.random((400, 700)) * 255).astype(np.float32), (0, 0), 4)
        self.base = cv2.normalize(base, None, 0, 255, cv2.NORM_MINMAX)
        self.t, self.k, self.z0, self.v = 0.0, 0, z0, speed
        self.b = Binding("station-1", "main", "S", BindingState.VERIFIED, updated_at="2026-11-25T21:00:00+00:00")

    def binding(self, station: str, role: str) -> Binding:
        return self.b

    def grab(self, station: str, role: str, timeout_ms: int = 1000) -> Frame:
        self.t += 0.033
        self.k += 1
        m = np.float32([[1, 0, -self.k * 0.4], [0, 1, 0]])
        img = np.clip(cv2.warpAffine(self.base, m, (640, 360)), 0, 255).astype(np.uint8)
        return Frame(cv2.cvtColor(img, cv2.COLOR_GRAY2BGR), self.k, int(self.t * 1e9), "S", FrameStatus.OK,
                     settings_hash="h")

    def zoom(self) -> float:
        return max(0.0, self.z0 + self.v * self.t)

    def controls(self, serial: str) -> dict[str, Any]:
        return {"controls": {"Zoom": {"value": round(self.zoom())},
                             "Focus": {"value": round(9000 + 1.6 * (self.z0 - self.zoom()))}}}


@pytest.mark.parametrize("watch", [True, False])
def test_a_zoom_running_off_while_the_move_settles_ends_the_wait_at_once(watch):
    w = Drift()
    s = aimmod.AimShooter(w, "station-1", sleep=lambda d: setattr(w, "t", w.t + d), clock=lambda: w.t)
    s.zoom_watch = watch
    frame, waited = s._wait_still("main", 300, 14000, 350, 7994)
    if watch:   # seen on the settle's own read-backs: shoot() sends the move again now (its confirm path)
        assert frame is not None and waited < 4000, waited
        assert "ran off its target while settling" in s._still_why["main"]
        assert s._settle_ran_off["main"] < 7994 - aimmod.ZOOM_LEFT
    else:       # before: the wait runs on while the zoom drives to the wide end
        assert frame is None and waited > 13000 and w.zoom() == 0.0
        assert "main" not in s._settle_ran_off


def test_shoot_sends_the_move_again_at_once_when_the_settle_saw_the_zoom_run_off():
    s, fleet, sim, cam, home = rig()
    real = s._wait_still
    calls: list[int] = []

    def wait(role: str, *a: Any, **k: Any) -> Any:
        out = real(role, *a, **k)
        calls.append(1)
        if len(calls) == 1:                  # as if the first settle had seen the zoom leave (Drift above)
            s._settle_ran_off[role] = 3000.0
        return out
    s._wait_still = wait
    s._zoom_arrives = lambda role, want: pytest.fail("a zoom that ran off is not waited for")
    frame, shot = shoot(s, cam, home)
    assert frame is not None and shot.move_retries == 1 and len(calls) == 2
    moves = [a for a in fleet.applied if a.get("Zoom") == ZOOM]
    assert len(moves) == 4                    # the move, its confirm, the move sent again, its confirm


# ------------------------------------------------------------------ a lens that runs away from the focus sent
def lens_runaway_after_warmup(before: bool) -> tuple[Any, aimmod.AimShot, Any, Any]:
    """Live 21:12:19: the focus climbed ~1700 units/s with the zoom steady at its target (like an autofocus search).
    The close-up has a sharp reference; then the lens runs away on its 2nd focus write (sim: until the next write)."""
    s, fleet, sim, cam, home = rig(before=before)
    _, warm = shoot(s, cam, home)
    assert not warm.error
    sim.motion.lens_runaway_writes = (sim.focus_writes + 2,)
    frame, shot = shoot(s, cam, home)
    assert sim.runaways == 1
    return frame, shot, warm, fleet


def test_a_lens_that_runs_away_from_the_focus_sent_gets_manual_focus_again_at_once():
    frame, shot, warm, fleet = lens_runaway_after_warmup(before=False)
    assert frame is not None and not shot.error, shot
    assert "ran away" in shot.lens_note and shot.zoom_fixes == 0, shot.lens_note
    assert {"FocusAuto": "Off", "Focus": shot.bracket[1][0]} in fleet.applied     # manual focus, sent again
    assert shot.sharpness >= 0.8 * warm.sharpness
    old, shot2, _, _ = lens_runaway_after_warmup(before=True)
    # before: the 3 s cap ran out first (the next write then stopped the run-away in this sim)
    assert (shot2.lens_ms or 0) > (shot.lens_ms or 0) + 2000, (shot2.lens_ms, shot.lens_ms)


# ------------------------------------------------------------------ a camera that drops focus writes while it zooms
def creeping(s: aimmod.AimShooter, sim: Any) -> None:
    """The still picture comes while the zoom does its last ~100 units (live: 'it reports 9246' for 9530): a slow end
    of the zoom that a blurred thumbnail does not show."""
    def still(role: str, a: float, b: float, ready_ms: float = 0.0, zoom_target: Any = None) -> tuple[Any, float]:
        t0 = s._clock()
        while sim.zoom.moving(sim.now()) and abs(sim.zoom.at(sim.now()) - ZOOM) > 100:
            sim.sleep(0.03)
        return s._grab(role), (s._clock() - t0) * 1000.0
    s._wait_still = still


def test_the_first_focus_write_waits_for_the_zoom_to_stop():
    s, fleet, sim, cam, home = rig(drop_focus_while_zoom=True, zoom_speed=300.0)
    creeping(s, sim)
    frame, shot = shoot(s, cam, home)
    assert frame is not None and not shot.error, shot
    assert sim.dropped_focus == 0 and len(shot.bracket) == 3 and not shot.retried
    old, _, sim2, cam2, home2 = rig(drop_focus_while_zoom=True, zoom_speed=300.0, before=True)
    creeping(old, sim2)
    frame2, shot2 = shoot(old, cam2, home2)
    assert sim2.dropped_focus >= 1                                    # before: written into the moving zoom, lost
    assert (shot2.lens_ms or 0) > (shot.lens_ms or 0), (shot2.lens_ms, shot.lens_ms)


# ------------------------------------------------------------------ nothing else changes
def test_without_faults_the_camera_gets_the_same_commands_as_before():
    for quick in (False, True):
        new, f_new, _, cam, home = rig()
        old, f_old, _, cam2, home2 = rig(before=True)
        for _ in range(2):
            a, sa = shoot(new, cam, home, quick=quick)
            b, sb = shoot(old, cam2, home2, quick=quick)
            assert a is not None and b is not None
            assert sa.zoom_fixes == 0 and sa.lens_note == ""
            assert (sa.focus, sa.quick, sa.retried) == (sb.focus, sb.quick, sb.retried)
        assert f_new.applied == f_old.applied


def test_a_camera_without_zoom_read_back_is_not_waited_for():
    _, _, sim, _, _ = rig()
    assert sim.motion.lens_runaway_writes == ()
    s = aimmod.AimShooter(SimpleNamespace(), "station-1")
    assert s._readbacks("main") == {} and s._zoom_ready("main", 9369) is None
    assert not s._ran_off("main", 0.0)
