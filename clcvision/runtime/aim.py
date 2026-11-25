"""Aimed follow-up shots (CameraRole.aim), added 2026-11-21 to read a code anywhere on a large part.

A 1920 x 1080 overview of a whole part shows an 18 x 18 Data Matrix at about 1 px per module, and a reliable read
needs about 4. A PTZ camera can zoom in, but something must first tell it where to look. So the station:

1. grabs the overview roles and runs their tools (phase 1) to find the target with a locating tool (code.find);
2. turns the overview camera onto the target (Pan/Tilt from the overview geometry) and zooms in;
3. waits until the image is still, then steps the focus downwards across the calibrated window and keeps the
   sharpest frame. Every step approaches from above, because the focus drive has backlash;
4. sends the camera back to its overview settings and lets the next trigger wait until it is still again;
5. executes the whole program on all images, so a Studio re-run on the stored images gives the same result.

Measured on CLC03-IT017 (ValueHD PTZ webcam, grey Nissan arch liner, 2026-11-21):
- the combined pan/tilt/zoom/focus move comes to rest after about 3.3 s;
- the focus backlash is about 200 units;
- at zoom 12000 the decodable focus window is only about 100 units wide (4.4 px per module);
- the thumbnail change is 0.15-0.2 grey levels at rest and 2.5 or more while moving.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from typing import Any

import cv2
import numpy as np

from ..acquisition.base import Frame, FrameStatus
from ..model.camera import CameraProfile
from ..model.program import AimSpec, CameraRole, Program
from ..model.results import ToolResult
from ..model.status import ToolStatus

log = logging.getLogger(__name__)

THUMB = (240, 135)           # stillness is judged on a blurred thumbnail: insensitive to sensor noise
STILL_LEVEL = 0.6            # mean absolute thumbnail change (grey levels) below which two frames count as still
STILL_FRAMES = 3             # consecutive still frame pairs needed
SHARP_FRACTION = 0.5         # focus is judged on the central half of the image, where the target was aimed
FORMAT_KEYS = frozenset({"PixelFormat", "Width", "Height", "AcquisitionFrameRate"})   # = acquisition.uvc
GRAB_TIMEOUT_MS = 1000
HOME_KEYS = ("Pan", "Tilt", "Zoom")
FOCUS_SETTLE_S = 0.25        # after the last focus write of a return home (it comes down from above)
FOCUS_STABLE = 0.08          # two frames whose sharpness agrees this closely: the focus drive has stopped
FOCUS_SETTLE_GRABS = 8       # at most this many extra frames waiting for it
FOCUS_RETRY_RATIO = 0.5      # a bracket this much blurrier than this target's recent shots is focused again
FOCUS_REF_DECAY = 0.97       # the reference sharpness comes down slowly when labels get softer
POSITION_TOLERANCE = {"Pan": 1.0, "Tilt": 1.0, "Zoom": 200.0}   # a PTZ webcam reports its live motor position


QUICK_FOCUS_RATIO = 0.9      # quick focus: the learned focus alone is kept when it is this sharp vs the recent best


def quick_focus(program: Program | None) -> bool:
    """Program option "quick focus" (Program.resources["options"]["quick_focus"], added 2026-11-25): an aimed shot
    first tries the focus it learned (approached from above, like every step); when that picture is at least
    QUICK_FOCUS_RATIO as sharp as this target's recent best, the rest of the bracket is skipped (0.5-0.9 s a shot on
    the real HD Camera, lane PTZ2). OFF unless the program says so (existing programs); the automatic program
    builder switches it on."""
    if program is None:
        return False
    opts = (program.resources or {}).get("options")
    return bool(isinstance(opts, dict) and opts.get("quick_focus"))


def off_target(read_back: dict[str, Any], wanted: dict[str, Any]) -> dict[str, tuple[Any, Any]]:
    """Position keys the camera is not at (beyond POSITION_TOLERANCE): {key: (wanted, reported)}. A PTZ webcam
    reads back where its motors are, not where they were sent, so only check this once the image is still."""
    out: dict[str, tuple[Any, Any]] = {}
    for key, want in wanted.items():
        if key not in POSITION_TOLERANCE:
            continue
        got = read_back.get(key)
        try:
            ok = abs(float(got) - float(want)) <= POSITION_TOLERANCE[key]
        except (TypeError, ValueError):
            ok = False
        if not ok:
            out[key] = (want, got)
    return out


def aimed_roles(program: Program) -> dict[str, AimSpec]:
    """Aimed camera role -> its AimSpec."""
    return {c.role: c.aim for c in program.cameras if c.aim is not None}


def overview_program(program: Program) -> Program:
    """The program without the tools that need an aimed image: phase 1, which finds the aim targets."""
    aims = aimed_roles(program)
    return program.model_copy(update={"tools": [t for t in program.tools if t.camera_role not in aims]})


def target_ok(result: ToolResult) -> bool:
    return result.status == ToolStatus.OK or (result.status == ToolStatus.REPORT_ONLY
                                              and result.values.get("judgement") == "OK")


def target_point(result: ToolResult, offset: tuple[float, float] | None = None) -> tuple[float, float] | None:
    """Image position (overview px) the camera should turn to: the target tool's pose, or the fixed spot offset (part
    frame of that pose, AimSpec.target_offset_mm) carried through it."""
    pose = result.pose
    if pose is None:
        return None
    if offset is None:
        return float(pose.x), float(pose.y)
    x, y = pose.apply([offset])[0]
    return float(x), float(y)


MODEL_SCALE_SLACK = 1.4      # a calibrated PTZ model whose px/deg differs more than this from the taught one is ignored


def _home_value(home: dict[str, Any], key: str) -> float | None:
    """Pan / Tilt / Zoom of an overview pose given as program features ("Pan") or as a PTZ pose ("pan")."""
    for k in (key, key.lower()):
        v = home.get(k)
        if v is not None and not isinstance(v, bool):
            try:
                return float(v)
            except (TypeError, ValueError):
                return None
    return None


def model_aim(model: Any, home: dict[str, Any], target_px: tuple[float, float], shape: tuple[int, ...],
              zoom: float) -> tuple[float, float]:
    """Exact Pan/Tilt (camera units, not rounded) that turn the optical axis onto target_px of the overview, with the
    camera's calibrated PTZ model (clcvision.ptz.model.PtzModel): the overview pixel becomes a direction through the
    pinhole of the overview view (focal length at the overview zoom, boresight, separate pan and tilt units), and that
    direction becomes Pan/Tilt at the shot's zoom (its own boresight). Linear pixel aim is up to ~2.3 deg off at the
    edge of the 57 deg wide view (lane AUTO); this is exact for a pan/tilt head (added 2026-11-25, lane RUNTIME2)."""
    h, w = shape[:2]
    m = model.scaled_to(w, h) if (int(model.width), int(model.height)) != (int(w), int(h)) else model
    view = m.view(_home_value(home, "Pan") or 0.0, _home_value(home, "Tilt") or 0.0, _home_value(home, "Zoom"),
                  size=(w, h))
    az, el = view.to_angles(float(target_px[0]), float(target_px[1]))
    pan, tilt = m.units(float(az), float(el), float(zoom))
    return float(pan), float(tilt)


def model_problem(model: Any, aim: AimSpec | None = None, home: dict[str, Any] | None = None,
                  shape: tuple[int, ...] | None = None) -> str:
    """Why a PTZ model must not aim this shot ("" = it may). Only a calibrated model whose calibration check did not
    fail is used; with an AimSpec its scale must agree with the taught overview geometry (same sign, within
    MODEL_SCALE_SLACK), so a stale or wrong model never makes a working program aim worse than it did."""
    if model is None:
        return "no PTZ model"
    if not getattr(model, "calibrated", None):
        return "the PTZ model is not calibrated"
    if (getattr(model, "validation", None) or {}).get("ok") is False:
        return "the PTZ model failed its calibration check"
    if aim is None or shape is None:
        return ""
    h, w = shape[:2]
    try:
        m = model.scaled_to(w, h) if (int(model.width), int(model.height)) != (int(w), int(h)) else model
        ppd = m.ppd(_home_value(home or {}, "Zoom"))
        pan_ppd = ppd * float(m.pan_deg_per_unit)             # overview px per pan unit (aim.pan_px_per_deg)
        tilt_ppd = -ppd * float(m.tilt_deg_per_unit)          # +Tilt looks up: the content moves down
    except Exception as exc:  # noqa: BLE001 - a broken model file aims like before
        return f"the PTZ model is unreadable ({type(exc).__name__})"
    for name, taught, mine in (("pan", aim.pan_px_per_deg, pan_ppd), ("tilt", aim.tilt_px_per_deg, tilt_ppd)):
        ratio = mine / taught if taught else 0.0
        if not (1.0 / MODEL_SCALE_SLACK <= ratio <= MODEL_SCALE_SLACK):
            return (f"the PTZ model's {name} scale ({mine:.1f} px per unit) does not match the program's "
                    f"({taught:.1f}): recalibrate the camera or re-teach the aim")
    return ""


def aim_angles(aim: AimSpec, home: dict[str, Any], target_px: tuple[float, float],
               shape: tuple[int, ...], model: Any | None = None) -> tuple[int, int]:
    """Pan/Tilt (whole degrees, as the UVC camera control takes them) that centre target_px of the overview.

    model: the camera's calibrated PTZ model (model_problem() == ""): exact pinhole aim (model_aim). Without one the
    aim is linear in overview pixels with the AimSpec's px per degree, as before (cameras without a model)."""
    if model is not None:
        pan_f, tilt_f = model_aim(model, home, target_px, shape, aim.zoom)
        return round(pan_f), round(tilt_f)
    h, w = shape[:2]
    dx = float(target_px[0]) - (w - 1) / 2.0
    dy = float(target_px[1]) - (h - 1) / 2.0
    pan = float(home.get("Pan", 0) or 0) + dx / aim.pan_px_per_deg
    tilt = float(home.get("Tilt", 0) or 0) + dy / aim.tilt_px_per_deg
    return round(pan), round(tilt)


def focus_steps(aim: AimSpec) -> list[int]:
    """Focus values for the bracket, high to low (each step approaches from above); [] = leave the focus alone."""
    if aim.focus is None:
        return []
    top, bottom = aim.focus + aim.focus_span, aim.focus - aim.focus_span
    return list(range(top, bottom - 1, -aim.focus_step)) or [aim.focus]


def gray8(image: np.ndarray) -> np.ndarray:
    if image.ndim == 3:
        image = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    if image.dtype != np.uint8:
        image = cv2.convertScaleAbs(image, alpha=255.0 / max(1.0, float(image.max())))
    return image


def thumbnail(image: np.ndarray) -> np.ndarray:
    small = cv2.resize(gray8(image), THUMB, interpolation=cv2.INTER_AREA).astype(np.float32)
    return cv2.GaussianBlur(small, (3, 3), 0)


def change(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.mean(np.abs(a - b)))


def sharpness(image: np.ndarray) -> float:
    """Tenengrad (mean squared Sobel gradient) of the central part of the image."""
    g = gray8(image)
    h, w = g.shape
    mh, mw = int(h * (1 - SHARP_FRACTION) / 2), int(w * (1 - SHARP_FRACTION) / 2)
    c = g[mh:h - mh, mw:w - mw].astype(np.float32)
    gx = cv2.Sobel(c, cv2.CV_32F, 1, 0)
    gy = cv2.Sobel(c, cv2.CV_32F, 0, 1)
    return float(np.mean(gx * gx + gy * gy))


def home_controls(features: dict[str, Any]) -> dict[str, Any]:
    """The overview settings to restore after an aimed shot. Format features are left alone: writing them
    restarts a UVC stream, and an aimed shot never changes them."""
    return {k: v for k, v in features.items() if k not in FORMAT_KEYS}


@dataclass
class AimShot:
    """What one aimed shot did; logged, and its timings go into the result."""
    role: str
    target: str
    target_px: tuple[float, float]
    pan: int
    tilt: int
    zoom: int
    focus: int | None = None
    sharpness: float | None = None
    bracket: list[tuple[int, float]] = field(default_factory=list)
    settle_ms: float | None = None
    total_ms: float = 0.0
    averaged: int = 1
    homed: bool = False          # the camera was sent home after this shot (last of a tour, or a failure)
    retried: bool = False        # the whole focus bracket was blurred and was run again
    error: str = ""
    home_error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class AimShooter:
    """Takes aimed shots through the fleet and keeps track of cameras still on their way back home."""

    def __init__(self, fleet: Any, station_id: str, *, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.perf_counter) -> None:
        self._fleet = fleet
        self._station = station_id
        self._sleep = sleep
        self._clock = clock
        self._homing: dict[str, tuple[int, CameraRole, int]] = {}  # role -> (max_settle_ms, CameraRole, overshoot)
        self._sharp_ref: dict[tuple[str, str, int], float] = {}     # (role, target tool, zoom) -> recent best sharpness
        self.last: dict[str, AimShot] = {}                          # role -> its last shot (diagnostics)

    # ------------------------------------------------------------------ public
    def homing(self) -> list[str]:
        return sorted(self._homing)

    def wait_home(self, role: str, current: dict[str, Any] | None = None) -> str | None:
        """Block until a camera returning to its overview settings is still; error text if it does not settle.

        current = the overview settings of the program about to run. The return trip was started with the settings of
        the program that took the last aimed shot; when the program was edited since (a draft keeps its revision), the
        confirming write must use the new settings, or the next overview is grabbed with the old exposure
        (2026-11-22)."""
        pending = self._homing.pop(role, None)
        if pending is None:
            return None
        limit, home, overshoot = pending
        frame, waited = self._wait_still(role, 0, limit)
        if frame is None:
            return f"the camera of role '{role}' was still moving {waited:.0f} ms after returning from an aimed shot"
        features = home_controls(current if current else home.features)   # still now: confirm it is home
        profile = CameraProfile(role=role, imaging_class=home.imaging_class, features=features, strobe=home.strobe)
        applied = self._fleet.apply_profile(self._station, role, profile)
        missed = off_target(applied.read_back or {}, {k: features[k] for k in HOME_KEYS if k in features})
        if missed and self.settle(role):
            # the camera was on its way there: the program's own view was edited since the last aimed shot, or the
            # camera was moved meanwhile (a power cycle sends the ValueHD to its own home; 2026-11-22)
            applied = self._fleet.apply_profile(self._station, role, profile)
            missed = off_target(applied.read_back or {}, {k: features[k] for k in HOME_KEYS if k in features})
        if missed:
            return f"the camera of role '{role}' did not return to " + _describe(missed)
        if overshoot and "Focus" in features:
            self._sleep(FOCUS_SETTLE_S)                  # the focus came home from above: let it get there
        return None

    def settle(self, role: str, max_ms: float = 8000.0) -> bool:
        """Wait until a camera that was just sent to new Pan/Tilt/Zoom/Focus values shows a still image (a program's
        own view on activation). False if it is still moving after max_ms."""
        try:
            frame, _ = self._wait_still(role, 300, max_ms)
        except Exception:  # a camera that cannot be grabbed here is reported by the grab itself
            log.exception("waiting for role %s to settle failed", role)
            return True
        return frame is not None

    def return_home(self, role: str, home: CameraRole, aim: AimSpec) -> str:
        """Send a camera back to its overview settings (a tour cut short); the next wait_home confirms it."""
        return self._start_homing(role, home, aim)

    def shoot(self, cam: CameraRole, home: CameraRole, target_px: tuple[float, float],
              shape: tuple[int, ...], *, go_home: bool = True) -> tuple[Frame | None, AimShot]:
        """One aimed shot. go_home=False keeps the camera zoomed in for the next target of a tour (it still
        goes home after a failure)."""
        aim = cam.aim
        if aim is None:
            raise ValueError(f"camera role '{cam.role}' has no aim")
        t0 = self._clock()
        pan, tilt = aim_angles(aim, home.features, target_px, shape)
        shot = AimShot(cam.role, aim.target_tool, (round(target_px[0], 1), round(target_px[1], 1)), pan, tilt, aim.zoom)
        steps = focus_steps(aim)
        features: dict[str, Any] = {"Pan": pan, "Tilt": tilt, "Zoom": aim.zoom}
        if steps:
            features.update({"FocusAuto": "Off", "Focus": steps[0] + aim.focus_overshoot})
        features.update(aim.features)
        moved = False
        best: Frame | None = None
        try:
            self._apply(aim.camera_role, cam, features)
            moved = True
            frame, waited = self._wait_still(aim.camera_role, aim.settle_ms, aim.max_settle_ms)
            shot.settle_ms = round(waited, 1)
            if frame is None:
                shot.error = f"image still moving {waited:.0f} ms after turning to the target"
                return None, shot
            applied = self._apply(aim.camera_role, cam, features)     # same values: confirms where it stopped
            missed = off_target(applied.read_back or {}, {k: features[k] for k in HOME_KEYS})
            if missed:
                shot.error = "the camera did not reach " + _describe(missed)
                return None, shot
            # with an overshoot the sweep comes down onto the first step itself; without one, the image taken on
            # arrival is already at the first step
            best, best_s = self._sweep(aim, cam, steps, shot, None if steps and aim.focus_overshoot else frame)
            if best is None:
                shot.error = "no image after setting the focus"
                return None, shot
            if steps:
                key = (cam.role, aim.target_tool, aim.zoom)
                ref = self._sharp_ref.get(key)
                if ref and best_s < FOCUS_RETRY_RATIO * ref:
                    # the whole bracket was blurred: the focus drive missed or had not finished a move
                    shot.retried = True
                    self._apply(aim.camera_role, cam, {"Focus": steps[0] + aim.focus_overshoot})
                    best, best_s = self._sweep(aim, cam, steps, shot, None, best, best_s)
                    if best_s < FOCUS_RETRY_RATIO * ref:
                        ref = best_s                  # no sharper image there: this target is softer, adopt it
                self._sharp_ref[key] = max(best_s, (ref or 0.0) * FOCUS_REF_DECAY)
            if aim.average > 1:
                best = self._average(aim, cam, steps, shot) or best
            return best, shot
        except Exception as exc:  # camera service errors become a NOT_EVALUATED reason
            log.exception("aimed shot for role %s failed", cam.role)
            shot.error = f"{type(exc).__name__}: {exc}"
            return None, shot
        finally:
            if moved and (go_home or shot.error):
                shot.home_error = self._start_homing(aim.camera_role, home, aim)
                shot.homed = True
            shot.total_ms = round((self._clock() - t0) * 1000.0, 1)
            self.last[cam.role] = shot
            log.info("aimed shot %s", shot.to_dict())

    # ------------------------------------------------------------------ internals
    def _average(self, aim: AimSpec, cam: CameraRole, steps: list[int], shot: AimShot) -> Frame | None:
        """Mean of aim.average frames at the best focus. The bracket has gone past it, so the focus first goes
        back above it and then comes down onto it again (the drive's backlash only repeats from one side).
        Averaging lowers sensor noise and MJPEG blocking: at 4.4 px per module (ValueHD, zoom 12000) single
        frames read 6 of 12 times, 4-frame means 3 of 3."""
        role = aim.camera_role
        if steps and shot.focus is not None and shot.focus != steps[-1]:
            self._apply(role, cam, {"Focus": max(steps[0], shot.focus + aim.focus_overshoot)})
            self._fresh(role)
            self._apply(role, cam, {"Focus": shot.focus})
        first = self._fresh(role)
        frames = [first] if first is not None else []
        while len(frames) < aim.average:
            frame = self._grab(role)
            if frame is None:
                break
            frames.append(frame)
        if not frames:
            return None
        stack = np.stack([f.image.astype(np.float32) for f in frames])
        mean = np.clip(np.rint(stack.mean(axis=0)), 0, np.iinfo(frames[-1].image.dtype).max)
        shot.averaged = len(frames)
        return replace(frames[-1], image=mean.astype(frames[-1].image.dtype),
                       meta={**frames[-1].meta, "averaged_frames": len(frames)})

    # ------------------------------------------------------------------ camera
    def _apply(self, role: str, cam: CameraRole, features: dict[str, Any]) -> Any:
        profile = CameraProfile(role=role, imaging_class=cam.imaging_class, features=features)
        return self._fleet.apply_profile(self._station, role, profile)

    def _grab(self, role: str) -> Frame | None:
        frame = self._fleet.grab(self._station, role, timeout_ms=GRAB_TIMEOUT_MS)
        if frame.image is None or int(frame.status) not in (int(FrameStatus.OK), int(FrameStatus.NON_PRODUCTION)):
            return None
        return frame

    def _sweep(self, aim: AimSpec, cam: CameraRole, steps: list[int], shot: AimShot, first: Frame | None,
               best: Frame | None = None, best_s: float = -1.0) -> tuple[Frame | None, float]:
        """Step the focus down through steps and keep the sharpest frame (best/best_s carry over from an earlier
        pass). first: an image already taken at steps[0], or the only image when there are no steps."""
        role = aim.camera_role
        for i, value in enumerate(steps or [None]):
            if i == 0 and first is not None:
                frame, s = first, sharpness(first.image)
            else:
                if value is not None:
                    self._apply(role, cam, {"Focus": value})
                frame, s = self._focused(role)
                if frame is None:
                    continue
            if value is not None:
                shot.bracket.append((value, round(s, 1)))
            if s > best_s:
                best, best_s = frame, s
                shot.focus, shot.sharpness = value, round(s, 1)
        return best, best_s

    def _focused(self, role: str) -> tuple[Frame | None, float]:
        """A frame taken once the focus drive has stopped: frames are grabbed until two in a row agree in sharpness
        within FOCUS_STABLE. One or two frames after a focus write can still be mid-move; on CLC03-IT017 a whole
        bracket came back blurred that way (1 close-up in 10)."""
        self._grab(role)                         # exposed before or during the write
        frame = self._grab(role)
        if frame is None:
            return None, 0.0
        s = sharpness(frame.image)
        for _ in range(FOCUS_SETTLE_GRABS):
            nxt = self._grab(role)
            if nxt is None:
                break
            s_next = sharpness(nxt.image)
            stable = abs(s_next - s) <= FOCUS_STABLE * max(s, s_next, 1e-6)
            frame, s = nxt, s_next
            if stable:
                break
        return frame, s

    def _fresh(self, role: str) -> Frame | None:
        """A frame exposed after the last setting change (the focus drive needs a frame or two to get there)."""
        self._grab(role)
        return self._grab(role)

    def _wait_still(self, role: str, min_ms: float, max_ms: float) -> tuple[Frame | None, float]:
        t0 = self._clock()
        if min_ms > 0:
            self._sleep(min_ms / 1000.0)
        prev: np.ndarray | None = None
        still = 0
        while True:
            frame = self._grab(role)
            waited = (self._clock() - t0) * 1000.0
            if frame is not None:
                thumb = thumbnail(frame.image)
                if prev is not None:
                    still = still + 1 if change(thumb, prev) < STILL_LEVEL else 0
                prev = thumb
                if still >= STILL_FRAMES:
                    return frame, waited
            else:
                still, prev = 0, None
            if waited > max_ms:
                return None, waited

    def _start_homing(self, role: str, home: CameraRole, aim: AimSpec) -> str:
        features = home_controls(home.features)
        if not features:
            return f"role '{role}' stores no overview settings to return to"
        if aim.focus_overshoot and "Focus" in features:     # land above; wait_home brings it down onto its value
            features = {**features, "Focus": features["Focus"] + aim.focus_overshoot}
        try:
            profile = CameraProfile(role=role, imaging_class=home.imaging_class, features=features,
                                    strobe=home.strobe)
            self._fleet.apply_profile(self._station, role, profile)
        except Exception as exc:  # reported; the station re-applies the full profile next time
            log.exception("returning role %s home failed", role)
            return f"{type(exc).__name__}: {exc}"
        self._homing[role] = (aim.max_settle_ms, home, aim.focus_overshoot)   # wait_home confirms the position
        return ""


def _describe(missed: dict[str, tuple[Any, Any]]) -> str:
    return ", ".join(f"{k}={want} (it reports {got})" for k, (want, got) in missed.items())
