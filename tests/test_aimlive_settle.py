"""Lane AIMLIVE (2026-11-25): aimed close-ups on the real HD Camera that are fast and sharp.

A virtual-clock camera (LensWorld) behaves like the one measured on the live station (lane-aimlive/NOTES.md, phys1):
the head starts moving a while after a command, the Zoom and Focus read-backs are live and travel, Pan/Tilt echo the
command, a focus step takes a few hundred ms, the picture has sensor noise and can drift in brightness.
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import cv2
import numpy as np
import pytest

from clcvision.acquisition.base import AppliedSettings, Frame, FrameStatus
from clcvision.model.program import AimSpec, CameraRole
from clcvision.runtime import aim as aimmod

W, H = 320, 180
BEST = 9916.0


class LensWorld:
    """One PTZ camera on role main with a virtual clock (grab = one 33 ms frame, read-back = 100 ms)."""

    def __init__(self, *, delay: float = 0.4, move_s: float = 0.5, focus_speed: float = 1000.0,
                 focus_delay: float = 0.15, noise: float = 1.0, drift: float = 0.0, dof: float = 30.0,
                 readable: bool = True, zoom_short: float = 0.0, seed: int = 3) -> None:
        rng = np.random.default_rng(seed)
        coarse = rng.integers(0, 255, (H * 3 // 16, W * 3 // 16)).astype(np.float32)
        fine = rng.integers(0, 255, (H * 3, W * 3)).astype(np.float32)
        big = cv2.resize(coarse, (W * 3, H * 3), interpolation=cv2.INTER_CUBIC)
        big = cv2.normalize(big, None, 20, 235, cv2.NORM_MINMAX)
        self.scene = np.clip(0.85 * big + 0.15 * cv2.GaussianBlur(fine, (0, 0), 1.0), 0, 255).astype(np.uint8)
        self.t = 0.0
        self.delay, self.move_s = delay, move_s
        self.focus_speed, self.focus_delay = focus_speed, focus_delay
        self.noise, self.drift, self.dof = noise, drift, dof
        self.readable = readable
        self.zoom_short = zoom_short          # the zoom stops this short and creeps on for 1 s (it reports less)
        self.rng = np.random.default_rng(seed + 1)
        self.pos = {"Pan": 0.0, "Tilt": 0.0, "Zoom": 0.0, "Focus": 15900.0}
        self.moves: dict[str, tuple[float, float, float, float]] = {}   # key -> (from, to, t_start, t_end)
        self.applied: list[dict[str, Any]] = []
        self.reads = 0
        self.binding_ = SimpleNamespace(serial="LENS-1")

    # time ------------------------------------------------------------------
    def sleep(self, s: float) -> None:
        self.t += max(0.0, s)

    def clock(self) -> float:
        return self.t

    def at(self, key: str) -> float:
        m = self.moves.get(key)
        if m is None:
            return self.pos[key]
        a, b, t0, t1 = m
        if self.t <= t0:
            return a
        if self.t >= t1:
            return b
        return a + (b - a) * (self.t - t0) / (t1 - t0)

    # fleet -----------------------------------------------------------------
    def binding(self, station: str, role: str) -> Any:
        return self.binding_

    def controls(self, serial: str) -> dict[str, Any]:
        self.t += 0.1
        self.reads += 1
        if not self.readable:
            raise RuntimeError("no read-back")
        return {"controls": {"Focus": {"value": round(self.at("Focus"))}, "Zoom": {"value": round(self.at("Zoom"))}}}

    def apply_profile(self, station: str, role: str, profile: Any) -> AppliedSettings:
        feats = dict(profile.features)
        self.applied.append(feats)
        self.t += 0.12
        for key in ("Pan", "Tilt", "Zoom", "Focus"):
            if key not in feats:
                continue
            now, want = self.at(key), float(feats[key])
            self.pos[key] = now
            if abs(want - now) < 1e-9:
                continue
            if key == "Focus":
                t0 = self.t + self.focus_delay
                self.moves[key] = (now, want, t0, t0 + abs(want - now) / self.focus_speed)
            elif key == "Zoom" and self.zoom_short:
                t0 = self.t + self.delay
                self.moves[key] = (now, want, t0, t0 + self.move_s + 1.0)      # a slow creep at the end
            else:
                t0 = self.t + self.delay
                self.moves[key] = (now, want, t0, t0 + self.move_s)
        read = {k: feats[k] for k in ("Pan", "Tilt") if k in feats}
        read.update({k: round(self.at(k)) for k in ("Zoom", "Focus") if k in feats})
        return AppliedSettings(feats, read, {}, f"h{len(self.applied)}")

    def grab(self, station: str, role: str, timeout_ms: int = 1000) -> Frame:
        self.t += 0.033
        x0 = int(W + self.at("Pan") * 8.0) % (2 * W)
        y0 = int(H + self.at("Tilt") * 8.0) % (2 * H)
        img = self.scene[y0:y0 + H, x0:x0 + W].astype(np.float32)
        sigma = abs(self.at("Focus") - BEST) / self.dof
        if sigma > 0.3:
            img = cv2.GaussianBlur(img, (0, 0), min(sigma, 30.0))
        img = img * (1.0 + self.drift * self.t) + self.rng.normal(0, self.noise, img.shape)
        return Frame(np.clip(img, 0, 255).astype(np.uint8), 1, 0, "LENS-1", FrameStatus.OK, settings_hash="h")


def shooter(world: LensWorld, delay_s: float | None = 0.85) -> aimmod.AimShooter:
    model = None if delay_s is None else SimpleNamespace(calibrated=True, motion={"delay_s": delay_s})
    s = aimmod.AimShooter(world, "station-1", sleep=world.sleep, clock=world.clock, models=lambda role: model)
    s.model_for = lambda aim, home, shape: (None, "")       # linear aim; only the delay comes from the "model"
    return s


def roles(**kw: Any) -> tuple[CameraRole, CameraRole]:
    base = {"target_tool": "find", "zoom": 8045, "focus": round(BEST), "focus_span": 80, "focus_step": 80,
            "focus_overshoot": 200, "settle_ms": 300, "max_settle_ms": 10000, "pan_px_per_deg": 8.0,
            "tilt_px_per_deg": 8.0}
    home = CameraRole(role="main", features={"Pan": 0, "Tilt": 0, "Zoom": 0, "FocusAuto": "Continuous"})
    return CameraRole(role="close", aim=AimSpec(**{**base, **kw})), home


# ------------------------------------------------------------------ the still picture
def test_still_change_ignores_an_exposure_drift_but_not_motion():
    w = LensWorld(noise=0.5)
    a = aimmod.thumbnail(w.grab("s", "main").image)
    brighter = np.clip(a * 1.06 + 4.0, 0, 255)
    assert aimmod.change(a, brighter) > 3.0 and aimmod.still_change(a, brighter) < 0.4
    w.pos["Pan"] = 4.0
    moved = aimmod.thumbnail(w.grab("s", "main").image)
    assert aimmod.still_change(a, moved) > 2.0


def test_a_move_is_watched_from_the_command_and_settles_right_after_the_head_stops():
    w = LensWorld(delay=0.3, move_s=0.4)
    s = shooter(w)
    w.apply_profile("s", "main", SimpleNamespace(features={"Pan": 5, "Tilt": 2}))
    t0 = w.t
    frame, waited = s._wait_still("main", 300, 10000, ready_ms=s.motion_delay_ms("main"))
    assert frame is not None
    stop = 0.3 + 0.4 - 0.12                          # the head stops this long after the write returned
    assert stop * 1000 <= waited <= stop * 1000 + 250, waited       # 3 still pairs, never the 0.9 s delay first
    assert (w.t - t0) * 1000 == pytest.approx(waited, abs=1)


def test_a_picture_that_never_moves_counts_only_after_the_measured_delay():
    w = LensWorld(delay=0.3, move_s=0.4)
    s = shooter(w)
    frame, waited = s._wait_still("main", 300, 10000, ready_ms=s.motion_delay_ms("main"))
    assert frame is not None and waited >= 904.0     # 0.854 s + 50 ms: the head might start late


def test_a_noisy_still_camera_settles_quickly_never_after_ten_seconds(monkeypatch):
    # rest noise above the old fixed 0.6 level (a dark zoomed MJPEG picture): the level follows the measured noise
    w = LensWorld(noise=3.5, delay=0.4, move_s=0.4)
    s = shooter(w)
    w.apply_profile("s", "main", SimpleNamespace(features={"Pan": 6}))
    frame, waited = s._wait_still("main", 300, 10000, ready_ms=s.motion_delay_ms("main"))
    assert frame is not None and waited < 1500, (waited, s._still_why)
    assert s._still_why["main"] == ""                                      # a plain still picture
    # much noisier (frame change ~2.5, more than the noise-calibrated level may rise): flicker, after ~2.5 s
    w2 = LensWorld(noise=9.0)
    s2 = shooter(w2)
    w2.apply_profile("s", "main", SimpleNamespace(features={"Pan": 3}))
    frame, waited = s2._wait_still("main", 300, 10000, ready_ms=s2.motion_delay_ms("main"))
    assert frame is not None and waited < 3000 and "flicker" in s2._still_why["main"], (waited, s2._still_why)
    old = aimmod.AimShooter(w, "station-1", sleep=w.sleep, clock=w.clock)
    old._still_level = lambda role, floor=None: aimmod.STILL_LEVEL            # the old fixed level ...
    monkeypatch.setattr(aimmod, "FLICKER_MAX", 0.0)                         # ... and no flicker rule
    w.apply_profile("s", "main", SimpleNamespace(features={"Pan": 0}))
    frame, waited = old._wait_still("main", 904, 10000)
    assert frame is None and waited > 10000                               # what #804 / #827 did live


def test_a_camera_that_keeps_moving_gives_a_plain_reason():
    w = LensWorld(delay=0.1, move_s=6.0)              # a head that is still panning when the wait gives up
    s = shooter(w)
    w.apply_profile("s", "main", SimpleNamespace(features={"Pan": 300}))
    frame, waited = s._wait_still("main", 300, 3000, ready_ms=s.motion_delay_ms("main"))
    assert frame is None and waited > 3000
    why = s._still_why["main"]
    assert "kept changing" in why and "grey levels" in why


# ------------------------------------------------------------------ the lens
def test_quick_focus_waits_for_the_lens_and_keeps_the_learned_focus():
    w = LensWorld(focus_speed=1900.0, focus_delay=0.15)        # the real HD Camera's lens (focusprobe)
    s = shooter(w)
    cam, home = roles()
    s._sharp_ref[("close", "find", 8045)] = s._last_sharp[("close", "find", 8045)] = 1.0
    frame, shot = s.shoot(cam, home, (W / 2, H / 2), (H, W), go_home=False, quick=True)
    assert frame is not None and not shot.error, shot
    # the quick try alone; its frame was taken with the lens at the learned focus
    assert shot.quick and len(shot.bracket) == 1 and shot.focus == round(BEST)
    assert shot.lens_ms and shot.lens_ms > 200
    assert abs(w.at("Focus") - BEST) < 1


def test_without_the_lens_wait_the_first_sample_is_blurred():
    # the behaviour the live station showed (26 of 90 shots): a frame grabbed while the lens still travels
    w = LensWorld(focus_speed=1900.0, focus_delay=0.15, readable=False)
    s = shooter(w)
    cam, home = roles()
    key = ("close", "find", 8045)
    s._sharp_ref[key] = s._last_sharp[key] = 200.0
    frame, shot = s.shoot(cam, home, (W / 2, H / 2), (H, W), go_home=False, quick=True)
    w.moves.clear()
    w.pos["Focus"] = BEST
    sharp = aimmod.sharpness(w.grab("s", "main").image)
    assert shot.bracket[0][0] == round(BEST) and shot.bracket[0][1] < 0.5 * sharp    # the quick try was blurred


def test_a_zoom_finishing_its_last_bit_is_waited_for_not_sent_again():
    w = LensWorld(zoom_short=1.0, delay=0.2, move_s=0.3)
    s = shooter(w)
    cam, home = roles()
    def still_while_creeping(role: str, a: float, b: float, ready_ms: float = 0.0,
                             zoom_target: Any = None) -> tuple[Any, float]:
        w.sleep(0.8)                                 # the head has done most of the zoom, the last bit creeps
        return w.grab("s", role), 800.0
    s._wait_still = still_while_creeping
    frame, shot = s.shoot(cam, home, (W / 2, H / 2), (H, W), go_home=False)
    assert frame is not None and shot.move_retries == 0, shot
    moves = [a for a in w.applied if "Zoom" in a]
    assert len(moves) == 2                           # the move and its confirmation, no resend


# ------------------------------------------------------------------ the sharpness gate
def test_a_blurred_closeup_is_retaken_once_then_refused_not_judged():
    w = LensWorld(dof=30.0)
    s = shooter(w)
    cam, home = roles(focus=round(BEST) + 2000)       # the focus window misses the target completely
    frame, shot = s.shoot(cam, home, (W / 2, H / 2), (H, W), go_home=False)
    assert frame is None and shot.retried
    assert shot.error.startswith("close-up not sharp")


def test_a_soft_shot_never_teaches_quick_focus():
    w = LensWorld()
    s = shooter(w)
    cam, home = roles()
    key = ("close", "find", 8045)
    frame, shot = s.shoot(cam, home, (W / 2, H / 2), (H, W), go_home=False)
    assert frame is not None and shot.focus == round(BEST)
    good = s._sharp_ref[key]
    s._best_focus[key] = 12345
    s._sharp_ref[key] = good * 1.6                   # this shot: above the gate (0.5), below QUICK_LEARN (0.75)
    frame, shot = s.shoot(cam, home, (W / 2, H / 2), (H, W), go_home=False)
    assert frame is not None and not shot.retried
    assert aimmod.FOCUS_RETRY_RATIO * good * 1.6 <= shot.sharpness < aimmod.QUICK_LEARN * good * 1.6
    assert s._best_focus[key] == 12345              # a soft shot does not become the quick focus


def test_clear_peak_and_flat_brackets():
    assert aimmod._clear_peak([(12182, 1244.0), (12102, 5786.0), (12022, 787.0)])
    assert not aimmod._clear_peak([(12182, 675.0), (12102, 103.0), (12022, 84.0)])    # live #818: peak at the edge
    s = aimmod.AimShooter(None, "s")
    assert not s._sharp_enough(30.0, None, [(1, 27.0), (2, 30.0), (3, 28.0)])          # flat: nothing in focus
    assert s._sharp_enough(5786.0, None, [(1, 1244.0), (2, 5786.0), (3, 787.0)])
    assert not s._sharp_enough(1235.0, 5000.0, [(1, 1235.0)])                         # live: 12182 accepted at 1235


def test_home_ahead_is_the_default_unless_switched_off():
    from clcvision.model.program import Program
    p = Program(number=1, name="x", cameras=[CameraRole(role="main", features={})], tools=[])
    assert aimmod.home_ahead(p) is True
    off = p.model_copy(update={"resources": {"options": {"home_ahead": False}}})
    assert aimmod.home_ahead(off) is False


class PatchWorld(LensWorld):
    """The camera has stopped, but something small keeps moving through the view (a hand, a cable, a fan)."""

    def grab(self, station: str, role: str, timeout_ms: int = 1000) -> Frame:
        f = super().grab(station, role, timeout_ms)
        img = f.image.copy()
        x = int(self.t * 60.0) % (W - 40)
        img[10:40, x:x + 30] = 255
        return Frame(img, 1, 0, "LENS-1", FrameStatus.OK, settings_hash="h")


def test_a_stopped_camera_with_something_moving_in_view_is_taken_on_its_read_backs():
    w = PatchWorld(delay=0.2, move_s=0.4)
    s = shooter(w)
    w.apply_profile("s", "main", SimpleNamespace(features={"Pan": 3, "Zoom": 8045}))
    frame, waited = s._wait_still("main", 300, 10000, ready_ms=s.motion_delay_ms("main"), zoom_target=8045)
    assert frame is not None and waited < 4000, (waited, s._still_why)
    assert "reports it has stopped" in s._still_why["main"]
    # without the read-backs the same picture never counts as still
    w2 = PatchWorld(delay=0.2, move_s=0.4, readable=False)
    s2 = shooter(w2)
    w2.apply_profile("s", "main", SimpleNamespace(features={"Pan": 3, "Zoom": 8045}))
    frame, waited = s2._wait_still("main", 300, 5000, ready_ms=s2.motion_delay_ms("main"), zoom_target=8045)
    assert frame is None and "kept changing" in s2._still_why["main"]
