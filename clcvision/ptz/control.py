"""PtzControl: drive any pan/tilt/zoom camera the same way (2026-11-25, lane PTZ).

    ptz = FeaturePtz(serial, HandleBackend(borrow))         # borrow() -> context manager yielding the open handle
    ptz.ranges()   -> {"pan": {min, max, step, default}, "tilt": ..., "zoom": ..., "focus": ... | None}  (extents)
    ptz.pose()     -> {"pan", "tilt", "zoom", "focus", "autofocus"}
    ptz.move(pan=, tilt=, zoom=, focus=, autofocus=, wait=True, timeout_s=10) -> MoveResult
    ptz.home(), ptz.grab(), ptz.autofocus_frame(), ptz.focus_bracket(...)

Backends:
- HandleBackend: any open camera handle with the USB-style controls interface (controls() lists Pan / Tilt / Zoom /
  Focus with min/max/step/default/value; apply_profile() writes them and reads back the LIVE motor position). That is the
  USB (DirectShow) driver and the PTZ simulator. Each call borrows the handle under the fleet's per-camera lock, so a PTZ
  move never interleaves with a station grab on the same camera.
- OnvifBackend (onvif_ptz.py): ONVIF PTZ service (GetNodes / GetStatus / AbsoluteMove) of a network camera.

Settle detection (move(wait=True)): frames are grabbed until the blurred thumbnail changes less than STILL_LEVEL grey
levels for STILL_FRAMES consecutive pairs (the same rule as aimed shots, runtime/aim.py), then the read-back position is
compared with the target (a USB PTZ head reports where its motors are, and can stop short): off target -> the move is
sent once more and the wait continues. Bounded by timeout_s; the result says whether it settled and how long it took.
Focus: autofocus_frame() switches autofocus on and waits until the sharpness of consecutive frames agrees;
focus_bracket() steps a manual focus downwards (the drive has backlash: always approach from above) and keeps the
sharpest frame.
"""
from __future__ import annotations

import contextlib
import logging
import math
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any, Protocol

import numpy as np

from ..acquisition.base import Frame, FrameStatus
from ..model.camera import CameraProfile
from ..runtime.aim import STILL_FRAMES, STILL_LEVEL, sharpness

log = logging.getLogger(__name__)

AXES = {"pan": "Pan", "tilt": "Tilt", "zoom": "Zoom", "focus": "Focus"}
# read-back slack (units): pan/tilt land exactly on their integer step (a live read-back 1 unit short is still
# moving); zoom read-back is a little off on the ValueHD (8000 -> 7999, 0 -> 6)
TOLERANCE = {"pan": 0.5, "tilt": 0.5, "zoom": 60.0, "focus": 30.0}
GRAB_TIMEOUT_MS = 2000
FOCUS_STABLE = 0.06          # two frames whose sharpness agrees this closely: focus has stopped moving
NOISE_MARGIN = 1.7           # "still" = change below STILL_LEVEL or below this many times the quietest pair seen
FOCUS_WAIT_S = 3.0           # longest wait for the focus read-back after a focus command
# Coarse echo read-back (2026-11-25, lane PTZ2): some heads (the ValueHD over DirectShow) report Pan/Tilt as the last
# command rounded to an internal grid (5/3 deg) instead of the live motor position, and only start moving 0.6-0.9 s
# after the command. Such a read-back cannot confirm arrival: the picture must (frames taken after the measured delay).
ECHO_TOL = 1.01              # pan/tilt units: the real echo of an integer command is at most 1 unit off (-21 -> -20)
ECHO_DELAY_S = 0.9           # command-to-motion delay assumed for an echo head whose delay was not measured


def thumbnail(img: np.ndarray) -> np.ndarray:
    """Small, area-averaged, blurred grey picture: motion shows, sensor noise mostly does not."""
    import cv2
    g = img if img.ndim == 2 else cv2.cvtColor(img[..., :3], cv2.COLOR_BGR2GRAY)
    if g.dtype != np.uint8:
        g = (g.astype(np.float32) / max(float(g.max()), 1.0) * 255.0).astype(np.uint8)
    t = cv2.resize(g, (160, 90), interpolation=cv2.INTER_AREA).astype(np.float32)
    return cv2.GaussianBlur(t, (0, 0), 1.0)


def change(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.mean(np.abs(a - b)))


class PtzError(RuntimeError):
    """A PTZ operation that cannot be done (no such axis, camera gives no picture)."""


RESEND_GRACE_S = 1.0         # after the move was sent again: how long a lagging read-back may still catch up


def describe_missed(missed: dict[str, Any]) -> str:
    """'zoom 12000 (it reports 0), pan 7 (it reports 3)' from off_target()'s {axis: (want, got)} (or {axis: delta})."""
    parts = []
    for axis, v in missed.items():
        if isinstance(v, (tuple, list)) and len(v) == 2:
            want, got = v
            parts.append(f"{axis} {_num(want)} (it reports {_num(got)})")
        else:
            parts.append(f"{axis} (off by {_num(v)})")
    return ", ".join(parts) or "the target"


def _num(v: Any) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    return str(int(f)) if f.is_integer() else f"{f:.1f}"


@dataclass
class MoveResult:
    pose: dict[str, Any]
    target: dict[str, Any]
    settled: bool
    settle_ms: float
    frames: int
    resent: int = 0
    frame: Frame | None = field(default=None, repr=False)
    error: str = ""              # why it did not settle, in plain words ("" when settled)

    def to_dict(self) -> dict[str, Any]:
        return {"pose": self.pose, "target": self.target, "settled": self.settled, "settle_ms": round(self.settle_ms, 1),
                "frames": self.frames, "resent": self.resent, "error": self.error}


class Backend(Protocol):
    def read(self) -> dict[str, dict[str, Any]]: ...          # {"Pan": {min, max, step, default, value, ...}, ...}

    def write(self, features: dict[str, Any]) -> dict[str, Any]: ...   # returns read-back (may be {})

    def grab(self, timeout_ms: int = GRAB_TIMEOUT_MS) -> Frame: ...


class HandleBackend:
    """Controls of an open handle (USB DirectShow camera, PTZ simulator), each call under borrow()."""

    def __init__(self, borrow: Callable[[], Any]) -> None:
        self._borrow = borrow

    @staticmethod
    def of(handle: Any) -> HandleBackend:
        """A backend over a bare handle (tests, scripts): no fleet lock."""
        return HandleBackend(lambda: contextlib.nullcontext(handle))

    def read(self) -> dict[str, dict[str, Any]]:
        with self._borrow() as h:
            fn = getattr(h, "controls", None)
            info = fn() if callable(fn) else {}
        return dict((info or {}).get("controls") or {})

    def write(self, features: dict[str, Any]) -> dict[str, Any]:
        with self._borrow() as h:
            applied = h.apply_profile(CameraProfile(role="ptz", imaging_class="manual", features=dict(features)))
        return dict(applied.read_back or {})

    def grab(self, timeout_ms: int = GRAB_TIMEOUT_MS) -> Frame:
        with self._borrow() as h:
            return h.grab(timeout_ms)


def adjustable(ctl: dict[str, Any] | None) -> bool:
    return bool(ctl) and float(ctl.get("max", 0)) > float(ctl.get("min", 0))


def ptz_capable(controls: dict[str, dict[str, Any]]) -> bool:
    return any(adjustable(controls.get(AXES[a])) for a in ("pan", "tilt", "zoom"))


def usable(frame: Frame | None) -> bool:
    return (frame is not None and getattr(frame, "image", None) is not None and frame.image.size > 0
            and int(frame.status) in (int(FrameStatus.OK), int(FrameStatus.NON_PRODUCTION)))


class FeaturePtz:
    """PtzControl over a Backend.

    Read-back mode (self.readback): "live" (the camera reports where its motors are: arrival is confirmed by the
    read-back), "echo" (it reports the command, maybe rounded to a coarse grid: arrival is confirmed by the picture
    only, using frames taken at least delay_s after the command) or None (not known yet: treated as live, and switched
    to echo when the camera proves it - a read-back on target right after a long move, or a picture that is still with
    a read-back a grid step off that a resend does not change). Calibration measures both (model.motion).
    """

    def __init__(self, serial: str, backend: Backend, *, home: dict[str, Any] | None = None,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.perf_counter,
                 motion: dict[str, Any] | None = None, wall: Callable[[], float] = time.time) -> None:
        self.serial = serial
        self.backend = backend
        self._home = dict(home or {})
        self._sleep = sleep
        self._clock = clock
        # wall-clock seconds (frame timestamps, command times). Tests that run a simulator on a virtual clock pass the
        # simulator's own wall clock here, so "taken after the command" compares times of the same clock
        self._wall = wall
        self._ranges: dict[str, Any] | None = None
        self.readback: str | None = None
        self.delay_s: float | None = None
        self.last_pose: dict[str, Any] = {}
        self._last_cmd: dict[str, float] = {}
        self._cmd_wall = 0.0                 # wall time of the last command that should move something
        self._moving_cmd = False             # the last command changed a target (a move is expected)
        self.stats: dict[str, int] = {"moves": 0, "early_frames": 0, "echo_settles": 0, "resends": 0, "timeouts": 0,
                                     "missed": 0}
        if motion:
            self.set_motion(motion)

    # ------------------------------------------------------------------ motion behaviour (measured / known)
    def set_motion(self, motion: dict[str, Any] | None) -> None:
        """Apply a measured or known motion behaviour: {"readback": "live"|"echo", "delay_s": seconds}."""
        motion = motion or {}
        if motion.get("readback") in ("live", "echo"):
            self.readback = str(motion["readback"])
        if motion.get("delay_s") is not None:
            try:
                self.delay_s = max(0.0, min(5.0, float(motion["delay_s"])))
            except (TypeError, ValueError):
                pass

    def wall_time(self) -> float:
        """Wall-clock seconds on the clock the camera's frame timestamps use (time.time unless a test injects one)."""
        return float(self._wall())

    def motion(self) -> dict[str, Any]:
        return {"readback": self.readback, "delay_s": self.delay_s, "min_wait_s": round(self.min_wait_s(), 3)}

    def min_wait_s(self) -> float:
        """How long after a command the picture may still show the old view (frames before that never count)."""
        if self.delay_s is not None:
            return self.delay_s
        return ECHO_DELAY_S if self.readback == "echo" else 0.0

    def tolerance(self, axis: str) -> float:
        if self.readback == "echo" and axis in ("pan", "tilt"):
            return max(TOLERANCE[axis], ECHO_TOL)
        return TOLERANCE[axis]

    def _learn_from_write(self, target: dict[str, Any], back: dict[str, Any], before: dict[str, float]) -> None:
        """A read-back already on target right after a long pan/tilt command cannot be a live motor position."""
        if self.readback is not None or not isinstance(back, dict):
            return
        for axis in ("pan", "tilt"):
            if axis not in target or before.get(axis) is None:
                continue
            got = back.get(AXES[axis])
            if isinstance(got, dict):
                got = got.get("value")
            try:
                got_f = float(got)
            except (TypeError, ValueError):
                continue
            if abs(float(target[axis]) - float(before[axis])) >= 3.0 and abs(got_f - float(target[axis])) <= ECHO_TOL:
                self.readback = "echo"
                log.info("camera %s: pan/tilt read-back is an echo of the command (settling by picture)", self.serial)
                return

    # ------------------------------------------------------------------ state
    def ranges(self, refresh: bool = False) -> dict[str, Any]:
        """The camera's extents: {pan, tilt, zoom, focus} -> {min, max, step, default[, auto_capable]} or None."""
        if self._ranges is None or refresh:
            ctl = self.backend.read()
            out: dict[str, Any] = {}
            for axis, name in AXES.items():
                c = ctl.get(name)
                if adjustable(c):
                    out[axis] = {"min": float(c["min"]), "max": float(c["max"]), "step": float(c.get("step") or 1) or 1.0,
                                 "default": float(c.get("default", c["min"]))}
                    if axis == "focus":
                        out[axis]["auto_capable"] = bool(c.get("auto_capable"))
                else:
                    out[axis] = None
            self._ranges = out
        return dict(self._ranges)

    def pose(self) -> dict[str, Any]:
        ctl = self.backend.read()
        out: dict[str, Any] = {}
        for axis, name in AXES.items():
            c = ctl.get(name) or {}
            out[axis] = float(c["value"]) if c.get("value") is not None else None
        f = ctl.get("Focus") or {}
        out["autofocus"] = bool(f.get("auto")) if f else None
        self.last_pose = dict(out)
        return out

    def clamp(self, axis: str, value: float) -> float:
        r = self.ranges().get(axis)
        if r is None:
            raise PtzError(f"this camera has no {axis} control")
        v = min(max(float(value), r["min"]), r["max"])
        step = r["step"] or 1.0
        return r["min"] + round((v - r["min"]) / step) * step

    # ------------------------------------------------------------------ moving
    def command(self, *, pan: float | None = None, tilt: float | None = None, zoom: float | None = None,
                focus: float | None = None, autofocus: bool | None = None) -> dict[str, Any]:
        """Send a move without waiting; returns the (clamped, quantised) target."""
        target: dict[str, Any] = {}
        feats: dict[str, Any] = {}
        for axis, value in (("pan", pan), ("tilt", tilt), ("zoom", zoom)):
            if value is not None:
                v = self.clamp(axis, value)
                target[axis] = v
                feats[AXES[axis]] = int(v) if float(v).is_integer() else v
        if autofocus is not None:
            fr = self.ranges().get("focus")
            if fr is None or (autofocus and not fr.get("auto_capable")):
                if autofocus:
                    raise PtzError("this camera has no autofocus")
            else:
                feats["FocusAuto"] = "Continuous" if autofocus else "Off"
                target["autofocus"] = bool(autofocus)
        if focus is not None and not autofocus:
            v = self.clamp("focus", focus)
            target["focus"] = v
            feats.setdefault("FocusAuto", "Off")
            feats["Focus"] = int(v) if float(v).is_integer() else v
        if feats:
            before = dict(self._last_cmd)
            if self.readback is None and any(a in target and a not in before for a in ("pan", "tilt")):
                try:                    # first move: where the head says it is now (to learn the read-back kind)
                    now = self.pose()
                    before.update({a: float(now[a]) for a in ("pan", "tilt") if now.get(a) is not None
                                   and a not in before})
                except Exception:  # noqa: BLE001 - learning only
                    pass
            moving = any(a in target and before.get(a) != float(target[a]) for a in ("pan", "tilt", "zoom"))
            t_wall = self._wall()
            back = self.backend.write(feats)
            if moving:
                self._cmd_wall = t_wall
            self._moving_cmd = moving
            self._learn_from_write(target, back, before)
            for a in ("pan", "tilt", "zoom", "focus"):
                if a in target:
                    self._last_cmd[a] = float(target[a])
        return target

    def move(self, *, pan: float | None = None, tilt: float | None = None, zoom: float | None = None,
             focus: float | None = None, autofocus: bool | None = None, wait: bool = True,
             timeout_s: float = 10.0) -> MoveResult:
        t0 = self._clock()
        target = self.command(pan=pan, tilt=tilt, zoom=zoom, focus=focus, autofocus=autofocus)
        if not wait:
            return MoveResult(pose=self.pose(), target=target, settled=False, settle_ms=0.0, frames=0)
        return self.settle(target, timeout_s=timeout_s, t0=t0)

    def frame_taken(self, frame: Frame) -> float:
        """Wall-clock time a frame was taken: its timestamp (or now) minus the backend's known picture latency."""
        lat = float(getattr(self.backend, "latency_s", 0.0) or 0.0)
        meta = getattr(frame, "meta", None) or {}
        split = meta.get("split") if isinstance(meta, dict) else None
        if isinstance(split, dict) and split.get("taken_s") is not None:
            return float(split["taken_s"])
        now = self._wall()
        ts = float(getattr(frame, "timestamp_ns", 0) or 0) / 1e9
        if ts and abs(ts - now) < 3600.0 and ts <= now + 1.0:
            return ts - lat
        return now - lat

    def settle(self, target: dict[str, Any], *, timeout_s: float = 10.0, t0: float | None = None) -> MoveResult:
        """Wait until the picture is still and the camera reports the target position (bounded).

        Frames taken before the command-to-motion delay (min_wait_s) never count as still: a head that starts moving
        late would otherwise look settled before it moved. With an echo read-back the position check accepts the
        echo (within ECHO_TOL), so the picture decides."""
        t0 = self._clock() if t0 is None else t0
        deadline = t0 + max(0.1, float(timeout_s))
        ready_at = self._cmd_wall + self.min_wait_s() if self._moving_cmd else 0.0
        prev: np.ndarray | None = None
        still = frames = resent = 0
        floor = float("inf")          # the quietest frame pair so far ~ the sensor noise once the camera stops
        last: Frame | None = None
        pose: dict[str, Any] = {}
        before_resend: dict[str, Any] | None = None
        missed_again_at: float | None = None
        self.stats["moves"] += 1
        while True:
            frame = self.backend.grab(GRAB_TIMEOUT_MS)
            frames += 1
            if usable(frame):
                last = frame
                th = thumbnail(frame.image)
                if ready_at and self.frame_taken(frame) < ready_at:
                    self.stats["early_frames"] += 1          # from before the head can have moved: not evidence
                    if prev is not None:                     # ... of stillness, but the noise floor at rest
                        floor = min(floor, change(th, prev))
                    prev, still = th, 0
                    if self._clock() > deadline:
                        pose = self.pose()
                        self.stats["timeouts"] += 1
                        return MoveResult(pose, target, False, (self._clock() - t0) * 1000.0, frames, resent, last,
                                          error=f"no picture after the move within {float(timeout_s):.0f} s")
                    continue
                if prev is not None:
                    c = change(th, prev)
                    floor = min(floor, c)
                    still = still + 1 if (c < STILL_LEVEL or (frames > 3 and c < NOISE_MARGIN * floor)) else 0
                prev = th
            else:
                prev, still = None, 0
            if still >= STILL_FRAMES:
                pose = self.pose()
                missed = off_target(pose, target, self.tolerance)
                if not missed:
                    if self.readback == "echo":
                        self.stats["echo_settles"] += 1
                    return MoveResult(pose, target, True, (self._clock() - t0) * 1000.0, frames, resent, last)
                if (resent and before_resend is not None and self.readback != "live"
                        and set(missed) <= {"pan", "tilt"}
                        and all(abs(float(pose[a]) - float(target[a])) <= ECHO_TOL for a in missed)
                        and all(pose.get(a) == before_resend.get(a) for a in missed)):
                    # still picture, read-back a grid step off and unchanged by a resend: a coarse echo, not a stall
                    self.readback = "echo"
                    self.stats["echo_settles"] += 1
                    log.info("camera %s: coarse pan/tilt read-back detected (%s)", self.serial, missed)
                    return MoveResult(pose, target, True, (self._clock() - t0) * 1000.0, frames, resent, last)
                if resent == 0:            # stopped short, a command lost on the way (over the USB controls a zoom
                    resent += 1            # sometimes never arrives: it reads 0, lane PTZ2) or another client moved
                    self.stats["resends"] += 1      # it: send once more
                    before_resend = dict(pose)
                    log.info("camera %s: did not reach %s; sending the move again", self.serial, describe_missed(missed))
                    self.command(**{k: v for k, v in target.items() if k in ("pan", "tilt", "zoom", "focus")})
                    if self._moving_cmd:
                        ready_at = self._cmd_wall + self.min_wait_s()
                else:
                    # sent twice and the picture is still: a read-back that lags gets RESEND_GRACE_S, then it fails
                    missed_again_at = self._clock() if missed_again_at is None else missed_again_at
                    if self._clock() - missed_again_at >= RESEND_GRACE_S:
                        self.stats["missed"] += 1
                        why = f"the camera did not reach {describe_missed(missed)} after the move was sent twice"
                        log.warning("camera %s: %s", self.serial, why)
                        return MoveResult(pose, target, False, (self._clock() - t0) * 1000.0, frames, resent, last,
                                          error=why)
                still, prev = 0, None
            if self._clock() > deadline:
                pose = pose or self.pose()
                self.stats["timeouts"] += 1
                missed = off_target(pose, target, self.tolerance) if pose else {}
                why = (f"the camera did not reach {describe_missed(missed)}" if missed else "the picture did not come to rest")
                return MoveResult(pose, target, False, (self._clock() - t0) * 1000.0, frames, resent, last,
                                  error=f"{why} within {float(timeout_s):.0f} s")

    def home(self, *, wait: bool = True, timeout_s: float = 12.0) -> MoveResult:
        r = self.ranges()
        tgt: dict[str, Any] = {}
        for axis in ("pan", "tilt", "zoom"):
            if r.get(axis):
                tgt[axis] = self._home.get(axis, r[axis]["default"] if axis != "zoom" else r[axis]["min"])
        af = None
        if r.get("focus") and r["focus"].get("auto_capable"):
            af = True
        return self.move(**tgt, autofocus=af, wait=wait, timeout_s=timeout_s)

    # ------------------------------------------------------------------ pictures
    def grab(self) -> Frame:
        frame = self.backend.grab(GRAB_TIMEOUT_MS)
        if not usable(frame):
            meta = getattr(frame, "meta", {}) or {}
            raise PtzError(f"camera {self.serial} gave no picture: {meta.get('error') or meta.get('message') or 'no image'}")
        return frame

    def wait_focus(self, value: float, timeout_s: float = FOCUS_WAIT_S) -> bool:
        """Wait (bounded) until the camera reports this focus position; True when it does (or reports none)."""
        deadline = self._clock() + max(0.0, timeout_s)
        while True:
            got = self.pose().get("focus")
            if got is None or abs(float(got) - float(value)) <= TOLERANCE["focus"]:
                return True
            if self._clock() >= deadline:
                return False
            self._sleep(0.03)

    def fresh_grab(self, after_ns: int, max_frames: int = 40) -> Frame:
        """The first frame taken at or after after_ns (wall clock): a frame from before a command shows the old state.
        A backend's known picture latency (latency_s) is taken off the frame's timestamp; frames without a wall-clock
        timestamp cost one dropped frame instead."""
        lat_ns = int(float(getattr(self.backend, "latency_s", 0.0) or 0.0) * 1e9)
        frame = self.grab()
        for _ in range(max(1, int(max_frames))):
            ts = int(getattr(frame, "timestamp_ns", 0) or 0)
            if abs(ts - int(self._wall() * 1e9)) > 3_600_000_000_000:        # not wall-clock time: drop one frame
                return self.grab()
            if ts - lat_ns >= after_ns:
                return frame
            frame = self.grab()
        return frame

    def stable_frame(self, max_frames: int = 10, after_ns: int | None = None) -> tuple[Frame, float]:
        """A frame whose sharpness agrees with the previous one (focus drive stopped); with after_ns only frames taken
        after that moment count."""
        frame = self.grab() if after_ns is None else self.fresh_grab(after_ns)
        s = sharpness(frame.image)
        for _ in range(max_frames):
            nxt = self.grab()
            s2 = sharpness(nxt.image)
            stable = abs(s2 - s) <= FOCUS_STABLE * max(s, s2, 1e-6)
            frame, s = nxt, s2
            if stable:
                break
        return frame, s

    def autofocus_frame(self, max_frames: int = 14) -> tuple[Frame, float]:
        r = self.ranges().get("focus")
        if r and r.get("auto_capable"):
            self.command(autofocus=True)
            return self.stable_frame(max_frames, after_ns=int(self._wall() * 1e9))
        return self.stable_frame(max_frames)

    def focus_bracket(self, center: float, span: float, steps: int = 5, overshoot: float = 0.0) -> tuple[Frame, float, float, list[tuple[float, float]]]:
        """Manual focus from center+span down to center-span; returns (best frame, its sharpness, focus, curve)."""
        r = self.ranges().get("focus")
        if r is None:
            frame, s = self.stable_frame(4)
            return frame, s, float("nan"), []
        n = max(1, int(steps))
        values = [center + span - i * (2.0 * span / max(n - 1, 1)) for i in range(n)] if n > 1 else [center]
        values = [self.clamp("focus", v) for v in values]
        if overshoot > 0:
            self.command(focus=values[0] + overshoot)
            self.wait_focus(self.clamp("focus", values[0] + overshoot))
        best: tuple[Frame, float, float] | None = None
        curve: list[tuple[float, float]] = []
        for v in values:
            self.command(focus=v)
            self.wait_focus(v)                       # the drive has arrived ...
            frame, s = self.stable_frame(6, after_ns=int(self._wall() * 1e9))   # ... and the picture is from after that
            curve.append((v, round(s, 2)))
            if best is None or s > best[1]:
                best = (frame, s, v)
        assert best is not None
        return best[0], best[1], best[2], curve


def off_target(pose: dict[str, Any], target: dict[str, Any],
               tolerance: Callable[[str], float] | None = None) -> dict[str, tuple[Any, Any]]:
    out: dict[str, tuple[Any, Any]] = {}
    for axis, want in target.items():
        if axis not in TOLERANCE:
            continue
        if axis == "focus" and target.get("autofocus"):
            continue
        got = pose.get(axis)
        tol = tolerance(axis) if tolerance else TOLERANCE[axis]
        try:
            if abs(float(got) - float(want)) > tol:
                out[axis] = (want, got)
        except (TypeError, ValueError):
            out[axis] = (want, got)
    return out


def adapter_for(serial: str, handle: Any, borrow: Callable[[], Any], *, home: dict[str, Any] | None = None) -> FeaturePtz | None:
    """The PTZ control of an open handle, or None for a fixed camera (or one whose controls cannot be read)."""
    make = getattr(handle, "ptz_control", None)
    if callable(make):
        return make()
    if not callable(getattr(handle, "controls", None)) or not callable(getattr(handle, "apply_profile", None)):
        return None
    try:
        info = handle.controls() or {}
    except Exception:
        log.debug("controls of %s unreadable", serial, exc_info=True)
        return None
    caps = info.get("capabilities") or {}
    ctl = info.get("controls") or {}
    if not (caps.get("ptz") or ptz_capable(ctl)):
        return None
    return FeaturePtz(serial, HandleBackend(borrow), home=home)


@contextlib.contextmanager
def nothing() -> Iterator[None]:
    yield None


def angle_between(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])
