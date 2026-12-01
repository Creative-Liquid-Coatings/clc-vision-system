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
import threading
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
from ..tools.options import CLOSEUP_OVERLAP, FOCUS_WITH_MOVE, HOME_AHEAD

log = logging.getLogger(__name__)

THUMB = (240, 135)           # stillness is judged on a blurred thumbnail: insensitive to sensor noise
STILL_LEVEL = 0.6            # mean absolute thumbnail change (grey levels) below which two frames count as still
STILL_FRAMES = 3             # consecutive still frame pairs needed
SHARP_FRACTION = 0.5         # focus is judged on the central half of the image, where the target was aimed
FORMAT_KEYS = frozenset({"PixelFormat", "Width", "Height", "AcquisitionFrameRate"})   # = acquisition.uvc
GRAB_TIMEOUT_MS = 1000
HOME_KEYS = ("Pan", "Tilt", "Zoom")
# lane PIN3: everything else an aimed shot or the return home writes changes the picture itself (exposure, gain, white
# balance, ...): written first, on the still view, and waited for there (see AimShooter._imaging_first)
LENS_KEYS = ("Pan", "Tilt", "Zoom", "Roll", "Focus", "FocusAuto")
FOCUS_SETTLE_S = 0.25        # after the last focus write of a return home (it comes down from above)
FOCUS_STABLE = 0.08          # two frames whose sharpness agrees this closely: the focus drive has stopped
FOCUS_SETTLE_GRABS = 8       # at most this many extra frames waiting for it
FOCUS_RETRY_RATIO = 0.5      # a bracket this much blurrier than this target's recent shots is focused again
FOCUS_REF_DECAY = 0.97       # the reference sharpness comes down slowly when labels get softer
POSITION_TOLERANCE = {"Pan": 1.0, "Tilt": 1.0, "Zoom": 200.0}   # a PTZ webcam reports its live motor position


QUICK_FOCUS_RATIO = 0.9      # quick focus: the learned focus alone is kept when it is this sharp vs the recent best
QUICK_LEARN = 0.75           # quick focus learns a shot's focus only when it is this sharp vs the reference
AF_STABLE_PAIRS = 2          # autofocus settled: this many frame pairs in a row agree in sharpness (and focus read-back)
AF_SETTLE_MS = 4000.0        # longest wait for the autofocus after an aimed move

# Lane AIMLIVE (2026-11-25), measured on the real HD Camera of the live station (lane-aimlive/NOTES.md, phys1):
# the Zoom and Focus read-backs are live (they travel), Pan/Tilt echo the command; the camera moves the focus itself
# while the zoom changes (zoom tracking), so the focus sent with a move is not where the lens is when the head stops;
# an 80-280 unit focus step takes 0.26-0.41 s (read-back), 3000 units ~1.9 s; frames grabbed before that were the
# blurred "first samples" that made quick focus fail and the full bracket run (26 of 90 shots).
LENS_TOLERANCE = 40.0        # focus read-back within this many units of the command: the lens is there
LENS_STEADY = 3.0            # two focus read-backs this close: the lens has stopped
LENS_WAIT_MS = 3000.0        # longest wait for the lens after a focus write (then the picture decides, as before)
LENS_DELAY_S = 0.18          # a focus write to the lens moving (focusprobe: 282 units 0.29 s, 80 units 0.24 s) ...
LENS_SPEED = 1900.0          # ... then this many units/s (3000 units ~1.9 s, phys1), counted from the write
ZOOM_ARRIVE_MS = 3000.0      # a still picture with the zoom read-back short of the target: wait this long for it
# lane LENS (2026-11-25): live, 6 of 60 No.102 close-ups had the camera's zoom drive off to the wide end - 3 during the
# move, 3 right after a focus write, the zoom-tracking lens then dragged the focus up ~1700 units/s and the focus waits
# saw 'the focus does not arrive' (7-8 s, a blank bracket, not sharp). The zoom read-back is checked with the focus.
ZOOM_STEADY = 3.0            # two zoom read-backs this close: the zoom motor has stopped
ZOOM_AT = 40.0               # a zoom sent back is there within this many units (the read-back is good to ~3 units)
ZOOM_REST_S = 0.4            # a zoom reading steady but further off than ZOOM_AT counts as stopped after this long
ZOOM_LEFT = 150.0            # the zoom read-back this far from its target while focusing: the zoom ran off
ZOOM_BACK_MS = 4000.0        # longest wait for a zoom sent back to its target (from the wide end: ~2.5 s)
ZOOM_FIXES = 2               # at most this many run-offs are put right in one shot; then it fails with a plain reason
LENS_POLL_S = 0.02           # between two control reads while watching the lens or the zoom
LENS_AWAY = 150.0            # the focus read-back this much further from the value sent than it already was: runs away
LENS_AGAIN = 2               # manual focus sent again at most this often for one focus write
TRACE_MAX = 80               # AimShot.lens_trace entries kept (a read gives Zoom and Focus)
NOISE_MARGIN = 2.0           # still = frame change below this many times the camera's change at rest ...
NOISE_LEVEL_MAX = 1.5        # ... but never above this (grey levels): a noisy or flickering picture still settles
MOVE_SEEN = 2.0              # change against the picture at the command (grey levels): the head has started moving
FLICKER_MS = 1500.0          # this long after the camera must have stopped, a low, flat change is flicker, not motion
FLICKER_PAIRS = 6            # ... judged on this many frame pairs
FLICKER_MAX = 3.0            # ... and only up to this frame change (grey levels); more is motion
CLOSEUP_FLAT = 1.5           # a bracket whose sharpest step is less than this times its blurriest: nothing in focus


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


def aim_option(program: Program | None, name: str) -> bool:
    """A program option of the aimed shots (lane SPEED3, 2026-11-25; clcvision.tools.options), OFF unless the program
    says True: existing programs keep today's pictures and timing.
    focus_with_move: the first focus of a close-up (the quick try, else the bracket's first step) is sent with the
        Pan/Tilt/Zoom move when the camera's focus comes down onto it (backlash: always from above); the still picture
        on arrival is that focus step, once two frames agree in sharpness. One focus write and its frames fewer a shot.
    home_ahead: the return home after the last close-up is waited for and confirmed (still picture, the overview focus
        landed from above, settings read back) in the background while the result is worked out.
    closeup_overlap: (station) each close-up's tools run while the camera moves on to the next close-up."""
    if program is None:
        return False
    opts = (program.resources or {}).get("options")
    return bool(isinstance(opts, dict) and opts.get(name) is True)


def focus_with_move(program: Program | None) -> bool:
    return aim_option(program, FOCUS_WITH_MOVE)


def home_ahead(program: Program | None) -> bool:
    # lane AIMLIVE tried this as the default: on the real-like simulator the next trigger's settings stage then took
    # 3.5 s instead of 0.7 s (the program's view is written and settled again), more than the 0.3-0.5 s it saves
    return aim_option(program, HOME_AHEAD)


def closeup_overlap(program: Program | None) -> bool:
    return aim_option(program, CLOSEUP_OVERLAP)


def _manual_focus(features: dict[str, Any]) -> int | None:
    """The manual focus value of a set of camera features (None: autofocus or no number)."""
    f = features.get("Focus")
    if isinstance(f, bool) or not isinstance(f, (int, float)):
        return None
    if str(features.get("FocusAuto", "Off")).strip().lower() not in ("off", "false", "0", "manual"):
        return None
    return int(f)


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


def _applied_position(applied: Any, wanted: dict[str, Any]) -> dict[str, tuple[Any, Any]]:
    """Honor stricter verified UVC readback without changing the legacy optical-lens defaults."""
    missed = off_target(applied.read_back or {}, wanted)
    for key, pair in (getattr(applied, "mismatches", None) or {}).items():
        if key in wanted:
            missed[key] = pair
    return missed


def aimed_roles(program: Program) -> dict[str, AimSpec]:
    """Aimed camera role -> its AimSpec."""
    return {c.role: c.aim for c in program.cameras if c.aim is not None}


def overview_program(program: Program) -> Program:
    """The program without the tools that need an aimed image: phase 1, which finds the aim targets."""
    aims = aimed_roles(program)
    deferred = {t.id for t in program.tools if t.camera_role in aims}
    resources = dict(program.resources)
    checks = resources.get("required_checks")
    if isinstance(checks, dict):
        resources["required_checks"] = {key: rule for key, rule in checks.items() if key not in deferred}
    return program.model_copy(update={"tools": [t for t in program.tools if t.camera_role not in aims],
                                      "resources": resources})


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


def still_change(a: np.ndarray, b: np.ndarray) -> float:
    """Frame change for the stillness test: what is left of b - a once a uniform brightness and contrast change is
    taken out (least squares b ~ g * a + o). The camera's auto exposure settling after a zoom (a white label fills the
    view) changes every pixel a little; that is not motion. Grey levels, like change()."""
    x = a.astype(np.float64).ravel()
    y = b.astype(np.float64).ravel()
    xm, ym = x.mean(), y.mean()
    xc = x - xm
    var = float(np.dot(xc, xc))
    g = float(np.dot(xc, y - ym)) / var if var > 1e-9 else 1.0
    g = min(max(g, 0.8), 1.25)         # exposure steps are small; a scene change is not explained away
    return float(np.mean(np.abs((y - ym) - g * xc)))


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
    aim_by: str = "linear"       # "model": the calibrated PTZ model aimed it (pinhole); "linear": overview px / degree
    aim_note: str = ""           # why a camera's PTZ model was not used
    move_retries: int = 0        # the move was sent again because the camera did not report the target
    focus_wait_ms: float | None = None   # waited for the autofocus to settle (shots without a focus bracket)
    af_settled: bool | None = None       # the autofocus settled (sharpness and focus read-back steady) in time
    quick: bool = False          # quick focus: the learned focus alone was sharp enough (no bracket)
    focus_moved: bool = False    # focus_with_move: the first focus went with the move (no separate focus write)
    lens_ms: float | None = None # waited for the lens to finish its focus moves (live focus read-back), all writes
    still_note: str = ""         # how the wait for a still picture ended when not plainly (flicker taken as still)
    lens_trace: list[tuple[str, float, float]] = field(default_factory=list)  # (control, read-back, ms) this shot
    zoom_fixes: int = 0          # the zoom ran off its target while focusing and was sent back (lane LENS)
    lens_note: str = ""          # how a lens wait ended when not plainly (zoom sent back, focus re-sent, gave up)
    # lane PIN3: a setting the station wrote that changes the picture (the shot's own AimSpec.features: exposure, gain,
    # white balance ...): frames made with it waited for (PIN2's settle helper), None when nothing changed
    imaging_ms: float | None = None
    imaging_note: str = ""       # what was settled and how (keys, written again once, directions checked) or why not
    imaging_failed: bool = False  # the camera never showed them: NOT EVALUATED (2002), never a wrong picture judged
    home_imaging_ms: float | None = None   # the last shot of a tour: the overview's settings written back first
    home_imaging_note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class AimShooter:
    """Takes aimed shots through the fleet and keeps track of cameras still on their way back home."""

    def __init__(self, fleet: Any, station_id: str, *, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.perf_counter,
                 models: Callable[[str], Any] | None = None) -> None:
        self._fleet = fleet
        self._station = station_id
        self._models = models          # camera role -> the PTZ model of its bound camera (or None)
        self._sleep = sleep
        self._clock = clock
        self._homing: dict[str, tuple[int, CameraRole, int]] = {}  # role -> (max_settle_ms, CameraRole, overshoot)
        self._sharp_ref: dict[tuple[str, str, int], float] = {}     # (role, target tool, zoom) -> recent best sharpness
        self._best_focus: dict[tuple[str, str, int], int] = {}     # ... -> focus of the last good shot (quick focus)
        self._last_sharp: dict[tuple[str, str, int], float] = {}   # ... -> sharpness of that shot (quick reference)
        self.last: dict[str, AimShot] = {}                          # role -> its last shot (diagnostics)
        # camera role -> (focus last written during this tour, it came down onto it): focus_with_move only
        self._tour_focus: dict[str, tuple[int, bool]] = {}
        # camera role -> (thread, outcome) of a return home finished in the background (home_ahead)
        self._ahead: dict[str, tuple[threading.Thread, dict[str, Any]]] = {}
        self._noise: dict[str, float] = {}      # camera role -> its frame change at rest (learned from still pictures)
        self._still_why: dict[str, str] = {}    # camera role -> why its last wait for a still picture ended as it did
        self._lens_at: dict[str, float] = {}    # camera role -> where its focus read back last (lens waits)
        self._lens_done: dict[str, bool] = {}   # camera role -> the lens was waited for since its last focus write
        # camera role -> (Pan/Tilt/Zoom of the shot being taken, that shot, its camera role): the lens waits check the
        # zoom with the focus and send a zoom that ran off back (lane LENS)
        self._move: dict[str, tuple[dict[str, Any], AimShot, CameraRole]] = {}
        self._zoom_rest: dict[str, float] = {}  # camera role -> where its zoom came to rest for this shot
        self.lens_again = LENS_AGAIN             # manual focus sent again at most this often per focus write
        self._settle_ran_off: dict[str, float] = {}  # camera role -> zoom read-back when it ran off while settling
        self.zoom_watch = True                   # the settle's read-backs end the wait when the zoom runs off

    # ------------------------------------------------------------------ public
    def homing(self) -> list[str]:
        return sorted(self._homing)

    def wait_home(self, role: str, current: dict[str, Any] | None = None) -> str | None:
        """Block until a camera returning to its overview settings is still; error text if it does not settle.

        current = the overview settings of the program about to run. The return trip was started with the settings of
        the program that took the last aimed shot; when the program was edited since (a draft keeps its revision), the
        confirming write must use the new settings, or the next overview is grabbed with the old exposure
        (2026-11-22).

        home_ahead: the return was already finished in the background (_finish_home); it is waited for here, and
        when it confirmed these very settings nothing else is done. Otherwise (it failed, or the settings changed)
        the camera is confirmed now, as without the option."""
        ahead = self._ahead.pop(role, None)
        pending = self._homing.pop(role, None)
        if ahead is not None:
            thread, outcome = ahead
            thread.join()
            if pending is not None and not outcome.get("error") and outcome.get("done") and \
                    outcome.get("features") == home_controls(current if current else pending[1].features):
                return None
        if pending is None:
            return None
        return self._confirm_home(role, pending, current)

    def _confirm_home(self, role: str, pending: tuple[int, CameraRole, int], current: dict[str, Any] | None,
                      outcome: dict[str, Any] | None = None) -> str | None:
        limit, home, overshoot = pending
        features = home_controls(current if current else home.features)
        target = {k: features[k] for k in HOME_KEYS if k in features}
        # lane CAMFIX (PIN3 item 10): a head with a command-to-motion delay (calibrated model; the simulator like the
        # real ValueHD, ~0.1-0.75 s) still shows the aimed view, perfectly still, for that long after the return was
        # sent: a quick re-trigger took that for "home", wrote the home view again (which restarts the head's delay)
        # and found the head away from home -> NOT EVALUATED 2004. When the head does not report the home position
        # yet, the picture only counts as still after it moved or the delay passed.
        delay = self.motion_delay_ms(role) if target else 0.0

        def at_home() -> bool:
            read = getattr(self._fleet, "controls", None)
            binding = getattr(self._fleet, "binding", None)
            if not callable(read) or not callable(binding):
                return False
            try:
                b = binding(self._station, role)
                ctl = (read(b.serial) or {}).get("controls") or {} if b is not None else {}
            except Exception:  # noqa: BLE001 - unknown: wait out the delay
                return False
            got = {k: (v.get("value") if isinstance(v, dict) else None) for k, v in ctl.items()}
            if off_target(got, target):
                return False
            return all(abs(float(got[key]) - float(want)) <= float(ctl[key]["tolerance"])
                       for key, want in target.items() if "tolerance" in ctl.get(key, {}))

        ready = delay if delay > 0 and not at_home() else 0.0
        frame, waited = self._wait_still(role, 0, limit, ready)
        if frame is None:
            return f"the camera of role '{role}' was still moving {waited:.0f} ms after returning from an aimed shot"
        if outcome is not None:                                            # still now: confirm it is home
            outcome["features"] = features
        profile = CameraProfile(role=role, imaging_class=home.imaging_class, features=features, strobe=home.strobe)
        applied = self._fleet.apply_profile(self._station, role, profile)
        missed = _applied_position(applied, target)

        def settled() -> bool:
            if delay <= 0:
                return self.settle(role)
            try:                                  # the confirming write may have started the head: wait it out
                return self._wait_still(role, 300, max(8000.0, float(limit)), delay)[0] is not None
            except Exception:  # noqa: BLE001 - a camera that cannot be grabbed is reported by the grab itself
                log.exception("waiting for role %s to settle failed", role)
                return True

        if missed and settled():
            # the camera was on its way there: the program's own view was edited since the last aimed shot, or the
            # camera was moved meanwhile (a power cycle sends the ValueHD to its own home; 2026-11-22)
            applied = self._fleet.apply_profile(self._station, role, profile)
            missed = _applied_position(applied, {k: features[k] for k in HOME_KEYS if k in features})
        if missed:
            return f"the camera of role '{role}' did not return to " + _describe(missed)
        if overshoot and "Focus" in features:
            self._sleep(FOCUS_SETTLE_S)                  # the focus came home from above: let it get there
        return None

    def _finish_home(self, role: str, pending: tuple[int, CameraRole, int], outcome: dict[str, Any]) -> None:
        """home_ahead: wait_home's work right after the return was sent (background thread)."""
        try:
            outcome["error"] = self._confirm_home(role, pending, None, outcome)
            outcome["done"] = True
        except Exception as exc:  # the next wait_home confirms the camera itself
            log.warning("finishing the return home of role %s failed: %s", role, exc)
            outcome["error"] = f"{type(exc).__name__}: {exc}"

    def settle(self, role: str, max_ms: float = 8000.0) -> bool:
        """Wait until a camera that was just sent to new Pan/Tilt/Zoom/Focus values shows a still image (a program's
        own view on activation). False if it is still moving after max_ms."""
        try:
            frame, _ = self._wait_still(role, 300, max_ms)
        except Exception:  # a camera that cannot be grabbed here is reported by the grab itself
            log.exception("waiting for role %s to settle failed", role)
            return True
        return frame is not None

    def return_home(self, role: str, home: CameraRole, aim: AimSpec, *, ahead: bool = False) -> str:
        """Send a camera back to its overview settings (a tour cut short); the next wait_home confirms it."""
        return self._start_homing(role, home, aim, ahead)

    def motion_delay_ms(self, role: str) -> float:
        """The command-to-motion delay a calibration measured for this camera (PtzModel.motion["delay_s"]), in ms;
        0 without a calibrated model. Pictures from before it still show the old view, so the wait for a still
        picture never ends earlier (simulator like the real camera at 0.75 s: the bracket ran before the head moved;
        through the station's own picture path the real HD Camera starts ~0.1 s after a command, lane PTZ2)."""
        if self._models is None:
            return 0.0
        try:
            model = self._models(role)
            if model is None or not getattr(model, "calibrated", None):
                return 0.0
            delay = (getattr(model, "motion", None) or {}).get("delay_s")
            return 0.0 if delay is None else max(0.0, float(delay) * 1000.0 + 50.0)
        except Exception:  # noqa: BLE001 - no delay known: the AimSpec's own wait
            return 0.0

    def model_for(self, aim: AimSpec, home: CameraRole, shape: tuple[int, ...]) -> tuple[Any | None, str]:
        """(the PTZ model that aims this shot, or None; why a model of this camera is not used)."""
        if self._models is None:
            return None, ""
        try:
            model = self._models(aim.camera_role)
        except Exception:  # noqa: BLE001 - no model: the shot aims like before
            log.warning("PTZ model of role %s not readable", aim.camera_role, exc_info=True)
            return None, ""
        if model is None:
            return None, ""
        problem = model_problem(model, aim, home.features, shape)
        return (None, problem) if problem else (model, "")

    def shoot(self, cam: CameraRole, home: CameraRole, target_px: tuple[float, float],
              shape: tuple[int, ...], *, go_home: bool = True, quick: bool = False, focus_move: bool = False,
              ahead: bool = False) -> tuple[Frame | None, AimShot]:
        """One aimed shot. go_home=False keeps the camera zoomed in for the next target of a tour (it still
        goes home after a failure). quick: the program's "quick focus" option (see quick_focus()); focus_move and
        ahead: the options focus_with_move and home_ahead (see aim_option())."""
        aim = cam.aim
        if aim is None:
            raise ValueError(f"camera role '{cam.role}' has no aim")
        t0 = self._clock()
        model, model_note = self.model_for(aim, home, shape)
        pan, tilt = aim_angles(aim, home.features, target_px, shape, model=model)
        shot = AimShot(cam.role, aim.target_tool, (round(target_px[0], 1), round(target_px[1], 1)), pan, tilt, aim.zoom,
                       aim_by="model" if model is not None else "linear", aim_note=model_note)
        self._trace = (shot.lens_trace, t0)
        steps = focus_steps(aim)
        key = (cam.role, aim.target_tool, aim.zoom)
        features: dict[str, Any] = {"Pan": pan, "Tilt": tilt, "Zoom": aim.zoom}
        early: int | None = None         # focus_with_move: the focus sent with the move (the picture on arrival)
        if steps and focus_move and "Focus" not in aim.features:
            early = self._early_focus(aim, cam, home, steps, bool(quick and self._sharp_ref.get(key)))
        if steps:
            features.update({"FocusAuto": "Off", "Focus": early if early is not None else steps[0] + aim.focus_overshoot})
        features.update(aim.features)
        moved = False
        best: Frame | None = None
        try:
            if not self._imaging_first(aim.camera_role, cam, aim.features, shot):
                return None, shot
            self._apply(aim.camera_role, cam, features)
            moved = True
            self._move[aim.camera_role] = ({k: features[k] for k in HOME_KEYS}, shot, cam)
            # the command delay is no longer slept through: the picture is watched from the command on and counts once
            # it has visibly moved (or once the calibrated delay has passed without that; lane AIMLIVE)
            min_ms = float(aim.settle_ms)
            ready_ms = self.motion_delay_ms(aim.camera_role)
            frame, waited = self._wait_still(aim.camera_role, min_ms, aim.max_settle_ms, ready_ms, features["Zoom"])
            shot.settle_ms = round(waited, 1)
            shot.still_note = self._still_why.get(aim.camera_role, "")
            if frame is None:
                shot.error = f"image still moving {waited:.0f} ms after turning to the target ({shot.still_note})"
                return None, shot
            # lane PIN3: a picture setting written with the move is waited for in the frames - the frames were watched
            # for motion meanwhile, so this costs nothing once the camera shows it (a still picture says nothing about
            # brightness: still_change takes a uniform level change out)
            frame = self._imaging(aim.camera_role, shot, frame)
            if frame is None:
                return None, shot
            applied = self._apply(aim.camera_role, cam, features)     # same values: confirms where it stopped
            missed = _applied_position(applied, {k: features[k] for k in HOME_KEYS})
            ran_off = self._settle_ran_off.pop(aim.camera_role, None)   # the zoom left: no waiting for it (LENS)
            if ran_off is not None and not missed:
                missed = {"Zoom": (features["Zoom"], ran_off)}
            if (set(missed) == {"Zoom"} and "Zoom" not in (getattr(applied, "mismatches", None) or {})
                    and ran_off is None and self._zoom_arrives(aim.camera_role, features["Zoom"])):
                missed = {}                     # the zoom was finishing its last bit: wait for it, do not resend
                frame = self._fresh(aim.camera_role) or frame
            if missed:
                # a command over the USB controls sometimes never arrives (the zoom reads 0; lane PTZ2): send the
                # move once more and wait for the picture again before giving up
                shot.move_retries = 1
                log.warning("aimed shot %s: the camera did not reach %s; sending the move again", cam.role,
                            _describe(missed))
                self._apply(aim.camera_role, cam, features)
                frame, waited2 = self._wait_still(aim.camera_role, min_ms, aim.max_settle_ms, ready_ms,
                                                  features["Zoom"])
                shot.settle_ms = round(waited + waited2, 1)
                shot.still_note = self._still_why.get(aim.camera_role, "")
                if frame is None:
                    shot.error = (f"image still moving {waited2:.0f} ms after sending the move again "
                                  f"({shot.still_note})")
                    return None, shot
                frame = self._imaging(aim.camera_role, shot, frame)
                if frame is None:
                    return None, shot
                applied = self._apply(aim.camera_role, cam, features)
                missed = _applied_position(applied, {k: features[k] for k in HOME_KEYS})
                if missed:
                    shot.error = "the camera did not reach " + _describe(missed) + " (move sent twice)"
                    return None, shot
            if steps and early is None:
                # where the lens is now: the camera drags the focus along with the zoom (live: 7856-7913 for 8111 sent)
                # and the confirming write does not move it; its live read-back tells how far the next focus write
                # travels, so the lens wait (_lens) needs no read of its own (lane AIMLIVE)
                at = (applied.read_back or {}).get("Focus")
                if isinstance(at, (int, float)) and not isinstance(at, bool):
                    self._lens_at[aim.camera_role] = float(at)
                    shot.lens_trace.append(("Focus", float(at), round((self._clock() - t0) * 1000.0)))
                # the first focus write only once the zoom is at its target and has stopped; a zoom that ran off is
                # sent back first (lane LENS). Its read gives where the lens is now.
                at = self._zoom_ready(aim.camera_role, (applied.read_back or {}).get("Zoom"))
                if at is not None:
                    self._lens_at[aim.camera_role] = at
            if not steps:
                # no focus bracket: the camera's autofocus (or its fixed focus) decides. A picture can be still while
                # the autofocus is still hunting (a blurred close-up, lane AUTO): wait until it has settled
                frame = self._settle_focus(aim.camera_role, frame, shot)
            ref = self._sharp_ref.get(key)
            best = None
            best_s = -1.0
            if early is not None:
                best, best_s = self._arrived(aim, cam, steps, shot, frame, early, ref if quick else None, key)
            elif quick and steps and ref and aim.focus is not None:
                # quick reference: the last shot of this target (the same view of the same label), not the slowly
                # decaying best, which a slightly different view of the part keeps out of reach (A/B, lane RUNTIME2)
                best, best_s = self._quick(aim, cam, shot, self._last_sharp.get(key, ref))
            if best is None and early is None:
                # with an overshoot the sweep comes down onto the first step itself; without one, the image taken on
                # arrival is already at the first step (a failed quick try went back above the bracket)
                first = None if steps and (aim.focus_overshoot or shot.bracket) else frame
                best, best_s = self._sweep(aim, cam, steps, shot, first)
            if best is None:
                shot.error = "no image after setting the focus"
                return None, shot
            if steps:
                if not self._sharp_enough(best_s, ref, shot.bracket):
                    # the whole bracket was blurred: the focus drive missed or had not finished a move. Retake once.
                    shot.retried = True
                    self._focus_to(aim.camera_role, cam, steps[0] + aim.focus_overshoot, shot)
                    best, best_s = self._sweep(aim, cam, steps, shot, None, best, best_s)
                    if not self._sharp_enough(best_s, ref, shot.bracket):
                        if not _clear_peak(shot.bracket[-len(steps):]):
                            # never judge a blurred close-up (lane AIMLIVE: 9 of 30 live results NG on blurred holes)
                            usual = f", this close-up is usually {ref:.0f}" if ref else ""
                            shot.error = (f"close-up not sharp (sharpness {best_s:.0f}{usual}; focus bracket "
                                          f"{_bracket_text(shot.bracket)})")
                            return None, shot
                        ref = best_s    # a clear focus peak, only lower: this target is softer now, adopt it
                self._sharp_ref[key] = max(best_s, (ref or 0.0) * FOCUS_REF_DECAY)
                if shot.focus is not None and (not ref or best_s >= QUICK_LEARN * ref):
                    # only a really sharp shot teaches quick focus: live, a soft 12182 learned once made every later
                    # quick try accept ~1200 against ~5000 (holes NG on blurred close-ups, lane AIMLIVE)
                    self._best_focus[key] = int(shot.focus)
                    self._last_sharp[key] = float(best_s)
            best = self._imaging_after(aim, cam, steps, shot, best)
            if best is None:
                return None, shot
            if aim.average > 1:
                best = self._average(aim, cam, steps, shot) or best
            return best, shot
        except _LensLost as exc:  # the zoom kept running off the close-up: a plain reason, never a blurred picture
            log.warning("aimed shot %s: %s", cam.role, exc)
            shot.error = str(exc)
            return None, shot
        except Exception as exc:  # camera service errors become a NOT_EVALUATED reason
            log.exception("aimed shot for role %s failed", cam.role)
            shot.error = f"{type(exc).__name__}: {exc}"
            return None, shot
        finally:
            if moved and (go_home or shot.error):
                shot.home_error = self._start_homing(aim.camera_role, home, aim, ahead, shot)
                shot.homed = True
            elif not moved:
                self._tour_focus.pop(aim.camera_role, None)     # where the focus is is not known for sure
            shot.total_ms = round((self._clock() - t0) * 1000.0, 1)
            self._trace = None
            self._move.pop(aim.camera_role, None)
            self._zoom_rest.pop(aim.camera_role, None)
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
            self._focus_to(role, cam, max(steps[0], shot.focus + aim.focus_overshoot), shot)
            self._fresh(role)
            self._focus_to(role, cam, shot.focus, shot)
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

    # ------------------------------------------------------------------ picture settings (lane PIN3)
    def _tour_imaging(self) -> dict[str, bool]:
        """Roles whose close-ups wrote picture settings of their own this tour (the return home writes them back first)."""
        got = self.__dict__.get("_pin3_tour_imaging")
        if got is None:
            got = self.__dict__["_pin3_tour_imaging"] = {}
        return got

    def _imaging_first(self, role: str, cam: CameraRole, features: dict[str, Any], shot: AimShot) -> bool:
        """The shot's own picture settings (AimSpec.features other than LENS_KEYS) are written before the move and
        waited for on the still view: the head starts ~0.1 s after a command (lane PTZ2) - sooner than a camera shows a
        new setting (PIN2: ~0.1 s), so a change applied while the view moves could not be told from an old picture.
        Nothing written or nothing changed: no wait. False: never seen in the picture (shot.error says why)."""
        pre = {k: v for k, v in features.items() if k not in LENS_KEYS}
        if not pre:
            return True
        self._tour_imaging()[role] = True
        self._apply(role, cam, pre)
        got = self._settle_imaging(role, shot)
        return got is None or bool(got.get("settled"))

    def _imaging_home(self, role: str, home: CameraRole, features: dict[str, Any], shot: AimShot | None) -> None:
        """Before the return home: the overview's picture settings back first, on the still close-up view (as
        _imaging_first), so the next overview is not left to a change hidden by the move. Never fails the tour: not
        seen -> written again once, then the next overview's settle (station) decides."""
        pre = {k: v for k, v in features.items() if k not in LENS_KEYS}
        if not pre:
            return
        t0 = self._clock()
        try:
            self._fleet.apply_profile(self._station, role, CameraProfile(role=role, imaging_class=home.imaging_class,
                                                                         features=pre, strobe=home.strobe))
            fn = getattr(self._fleet, "settle_imaging", None)
            got = fn(self._station, role) if callable(fn) else None
            if isinstance(got, dict) and not got.get("settled"):
                again_fn = getattr(self._fleet, "resettle_imaging", None)
                again = again_fn(self._station, role) if callable(again_fn) else None
                got = again if isinstance(again, dict) else got
        except Exception:  # noqa: BLE001 - the return home itself writes them again; the next overview waits
            log.warning("writing role %s's overview picture settings before the return home failed", role,
                        exc_info=True)
            return
        if not isinstance(got, dict):
            return
        ms = (self._clock() - t0) * 1000.0
        note = (f"overview settings back in the picture after {ms:.0f} ms" if got.get("settled") else
                f"overview settings not seen in the picture ({got.get('why')}): the next overview waits for them")
        log.info("role %s, before the return home: %s", role, note)
        if shot is not None:
            shot.home_imaging_ms, shot.home_imaging_note = round(ms, 1), note

    def _imaging(self, role: str, shot: AimShot, frame: Frame | None) -> Frame | None:
        """After a write that changed a picture setting (the shot's AimSpec.features), the frame used from here on is
        one made with it: PIN2's settle helper (fleet.settle_imaging) - None at once when nothing changed - and a newer
        frame when the one held arrived before the settled frames. None: not applied (shot.error says why)."""
        got = self._settle_imaging(role, shot)
        if got is None:
            return frame
        if not got.get("settled"):
            return None
        if frame is not None and int(frame.timestamp_ns or 0) < int(got.get("settled_ns") or 0):
            nxt = self._grab(role)
            if nxt is None:
                shot.error = "no image after the close-up's camera settings were applied"
            return nxt
        return frame

    def _imaging_after(self, aim: AimSpec, cam: CameraRole, steps: list[int], shot: AimShot,
                       best: Frame | None) -> Frame | None:
        """Before the close-up is handed over: a picture setting written while it was taken (the shot's own writes
        were settled on arrival) - wait for it, and take the picture again at the chosen focus when the one kept is
        older than the settled frames. Nothing written: no wait (one lock)."""
        if best is None:
            return None
        role = aim.camera_role
        got = self._settle_imaging(role, shot)
        if got is None:
            return best
        if not got.get("settled"):
            return None
        if int(best.timestamp_ns or 0) >= int(got.get("settled_ns") or 0):
            return best
        kept = shot.sharpness
        if steps and shot.focus is not None:
            self._focus_to(role, cam, max(steps[0], shot.focus + aim.focus_overshoot), shot)
            self._fresh(role)
            self._focus_to(role, cam, shot.focus, shot)
            frame, s = self._focused(role)
        else:
            frame = self._grab(role)
            s = sharpness(frame.image) if frame is not None else 0.0
        if frame is None:
            shot.error = "no image after the camera settings were applied"
            return None
        if kept and s < FOCUS_RETRY_RATIO * float(kept):
            shot.error = (f"close-up not sharp (sharpness {s:.0f} after the camera settings were applied, "
                          f"{float(kept):.0f} before)")
            return None
        shot.sharpness = round(s, 1)
        shot.imaging_note = f"{shot.imaging_note}; taken again after it" if shot.imaging_note else "taken again"
        return frame

    def _settle_imaging(self, role: str, shot: AimShot) -> dict[str, Any] | None:
        """fleet.settle_imaging for the shot's camera, and once more after writing the settings again (fleet.
        resettle_imaging) when it did not settle. Records shot.imaging_ms / imaging_note; on failure shot.error and
        imaging_failed. None when nothing was waiting (no wait, no timing) or the fleet has no such call."""
        fn = getattr(self._fleet, "settle_imaging", None)
        if not callable(fn):
            return None
        t0 = self._clock()
        try:
            got = fn(self._station, role)
        except Exception:  # noqa: BLE001 - the grab reports a camera that cannot be used
            log.debug("settle of role %s failed", role, exc_info=True)
            return None
        if not isinstance(got, dict):
            return None
        if not got.get("settled"):
            again_fn = getattr(self._fleet, "resettle_imaging", None)
            again: Any = None
            if callable(again_fn):
                try:
                    again = again_fn(self._station, role)
                except Exception:  # noqa: BLE001 - the first settle's reason stands
                    log.debug("second settle of role %s failed", role, exc_info=True)
            if isinstance(again, dict) and again.get("settled"):
                got = again
            elif isinstance(again, dict):
                got = {**got, "why": f"{got.get('why') or 'picture not steady'}; written again once: "
                                     f"{again.get('why') or 'not settled'}"}
        ms = (self._clock() - t0) * 1000.0
        shot.imaging_ms = round((shot.imaging_ms or 0.0) + ms, 1)
        keys = ", ".join(sorted(got.get("changes") or {})) or "settings"
        if got.get("settled"):
            checked = ", ".join(got.get("checked") or [])
            note = (f"{keys} in the picture after {ms:.0f} ms" + (" (written again once)" if got.get("retry") else "")
                    + (f"; moved as the {checked} moves it" if checked else ""))
            shot.imaging_note = f"{shot.imaging_note}; {note}" if shot.imaging_note else note
            log.info("aimed shot %s: %s", shot.role, note)
            return got
        shot.imaging_failed = True
        shot.error = (f"the camera had not applied the close-up's settings ({keys}) to the picture {ms:.0f} ms after "
                      f"they were written ({got.get('why') or 'picture not steady'})")
        shot.imaging_note = shot.error
        log.warning("aimed shot %s: %s", shot.role, shot.error)
        return got

    # ------------------------------------------------------------------ focus with the move (option)
    def _early_focus(self, aim: AimSpec, cam: CameraRole, home: CameraRole, steps: list[int],
                     quick: bool) -> int | None:
        """focus_with_move: the focus to send with the move - the quick try (quick focus with a reference) or the
        bracket's first step - when the camera's focus comes DOWN onto it (backlash, as every bracket step): it is
        above it now (the overview focus at the start of a tour, else the focus the last shot of this tour left), or
        it is that very value and came down onto it. None: the move goes above the bracket as without the option."""
        want = self._quick_focus_value(aim, cam, steps) if quick else steps[0]
        now = self._tour_focus.get(aim.camera_role)
        if now is None:
            f = _manual_focus(home.features)        # the station confirmed the overview focus before this tour
            if f is None:
                return None
            now = (f, bool(aim.focus_overshoot))   # the station lands it from above when the aims overshoot
            self._tour_focus[aim.camera_role] = now
        value, came_down = now
        return want if value > want or (value == want and came_down) else None

    def _quick_focus_value(self, aim: AimSpec, cam: CameraRole, steps: list[int]) -> int:
        """The quick try's focus: the one that won this target's last shot (inside the bracket), else the learned one."""
        assert aim.focus is not None
        focus = self._best_focus.get((cam.role, aim.target_tool, aim.zoom), aim.focus)
        return focus if min(steps) <= focus <= max(steps) else aim.focus

    def _arrived(self, aim: AimSpec, cam: CameraRole, steps: list[int], shot: AimShot, frame: Frame, early: int,
                 ref: float | None, key: tuple[str, str, int]) -> tuple[Frame | None, float]:
        """focus_with_move: the still picture on arrival was taken at focus 'early'. Two frames in a row must agree in
        sharpness first (the lens may still be on its way). Quick (ref): sharp enough -> the shot, else back above
        the bracket and the full bracket. Without quick it is the bracket's first step and the bracket goes on."""
        shot.focus_moved = True
        frame, s = self._steady(aim.camera_role, frame)
        if ref is None:
            return self._sweep(aim, cam, steps, shot, frame)
        shot.bracket.append((early, round(s, 1)))
        if s >= QUICK_FOCUS_RATIO * self._last_sharp.get(key, ref):
            shot.quick = True
            shot.focus, shot.sharpness = early, round(s, 1)
            return frame, s
        self._focus_to(aim.camera_role, cam, steps[0] + aim.focus_overshoot, shot)
        return self._sweep(aim, cam, steps, shot, None)

    def _steady(self, role: str, frame: Frame) -> tuple[Frame, float]:
        """The newest of frames grabbed until two in a row agree in sharpness within FOCUS_STABLE (as _focused)."""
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

    # ------------------------------------------------------------------ camera
    def _apply(self, role: str, cam: CameraRole, features: dict[str, Any]) -> Any:
        profile = CameraProfile(role=role, imaging_class=cam.imaging_class, features=features)
        if "Focus" in features and role in self._tour_focus:     # focus_with_move bookkeeping (this tour only)
            try:
                v = int(features["Focus"])
                prev, down = self._tour_focus[role]
                self._tour_focus[role] = (v, v < prev or (v == prev and down))
            except (TypeError, ValueError):
                self._tour_focus.pop(role, None)
        return self._fleet.apply_profile(self._station, role, profile)

    def _focus_to(self, role: str, cam: CameraRole, value: int, shot: AimShot | None = None) -> Any:
        """A focus-only write, then the wait for the lens to finish it (_lens)."""
        t_write = self._clock()
        applied = self._apply(role, cam, {"Focus": value})
        self._lens_wait(role, value, shot, cam, t_write)
        return applied

    def _lens_wait(self, role: str, value: Any, shot: AimShot | None, cam: CameraRole | None = None,
                   t_write: float | None = None) -> None:
        ms = self._lens(role, value, cam, t_write)
        if ms is not None:
            self._lens_done[role] = True
        if ms is not None and shot is not None:
            shot.lens_ms = round((shot.lens_ms or 0.0) + ms, 1)

    def _sharp_enough(self, s: float, ref: float | None, bracket: list[tuple[int, float]]) -> bool:
        """The sharpness gate of a close-up: at least FOCUS_RETRY_RATIO of this target's sharp reference; without one
        (the first shot since the start) a bracket of 3+ steps must not be flat (sharpest < CLOSEUP_FLAT x blurriest:
        nothing was in focus)."""
        if ref:
            return s >= FOCUS_RETRY_RATIO * ref
        vals = [v for _, v in bracket]
        return not (len(vals) >= 3 and max(vals) < CLOSEUP_FLAT * max(min(vals), 1e-6))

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
                fixes = shot.zoom_fixes
                if value is not None:
                    self._focus_to(role, cam, value, shot)
                if i > 0 and shot.zoom_fixes != fixes:
                    # the zoom ran off during the bracket and was sent back: the steps before may have been taken
                    # on a zoom already on its way out - the bracket starts again (bounded by ZOOM_FIXES; lane LENS)
                    return self._sweep(aim, cam, steps, shot, None)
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
        bracket came back blurred that way (1 close-up in 10). After a lens wait (_lens) the next frame is already
        newer than the move: no frame is thrown away then."""
        if not self._lens_done.pop(role, False):
            self._grab(role)                     # exposed before or during the write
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

    def _focus_readback(self, role: str) -> float | None:
        """The focus value the camera reports now (read only), or None when it cannot be read."""
        read = getattr(self._fleet, "controls", None)
        binding = getattr(self._fleet, "binding", None)
        if not callable(read) or not callable(binding):
            return None
        try:
            b = binding(self._station, role)
            if b is None:
                return None
            value = (((read(b.serial) or {}).get("controls") or {}).get("Focus") or {}).get("value")
            return None if value is None or isinstance(value, bool) else float(value)
        except Exception:  # noqa: BLE001 - only a hint; the picture's sharpness decides on its own
            return None

    def _settle_focus(self, role: str, frame: Frame, shot: AimShot) -> Frame:
        """Wait for the autofocus to settle before a shot without a focus bracket: the picture's sharpness must agree
        within FOCUS_STABLE over AF_STABLE_PAIRS frame pairs in a row, and the focus the camera reports (when it can
        be read) must not change meanwhile. At most AF_SETTLE_MS; then the sharpest frame seen is taken (logged).
        A still picture is not enough: the autofocus hunts after the zoom stops (lane AUTO, 2026-11-25: a blurred
        last close-up made three holes NG)."""
        t0 = self._clock()
        prev_s = sharpness(frame.image)
        prev_f = self._focus_readback(role)
        best, best_s = frame, prev_s
        steady = 0
        while True:
            nxt = self._grab(role)
            waited = (self._clock() - t0) * 1000.0
            if nxt is not None:
                s = sharpness(nxt.image)
                f = self._focus_readback(role)
                same_s = abs(s - prev_s) <= FOCUS_STABLE * max(s, prev_s, 1e-6)
                same_f = f is None or prev_f is None or abs(f - prev_f) <= 3.0
                steady = steady + 1 if same_s and same_f else 0
                prev_s, prev_f = s, f
                if s > best_s:
                    best, best_s = nxt, s
                if steady >= AF_STABLE_PAIRS:
                    shot.focus_wait_ms, shot.af_settled = round(waited, 1), True
                    return nxt
            if waited > AF_SETTLE_MS:
                shot.focus_wait_ms, shot.af_settled = round(waited, 1), False
                log.warning("aimed shot %s: the autofocus did not settle within %.0f ms; the sharpest frame is used",
                            shot.role, waited)
                return best

    def _quick(self, aim: AimSpec, cam: CameraRole, shot: AimShot, ref: float) -> tuple[Frame | None, float]:
        """Quick focus: the focus that won this target's last shot (else the learned focus) first - the camera landed
        above the bracket, so this move comes down onto it, like every bracket step. Sharp enough (QUICK_FOCUS_RATIO of this target's recent best): that frame is
        the shot. Otherwise the focus goes back above the bracket and the full bracket runs (None)."""
        role = aim.camera_role
        assert aim.focus is not None
        # the focus that won this target's last shot (inside the bracket), else the learned one: a learned focus a
        # little off would fail the quick try on every part (A/B on the simulator, lane RUNTIME2)
        focus = self._best_focus.get((cam.role, aim.target_tool, aim.zoom), aim.focus)
        steps = focus_steps(aim)
        if not (min(steps) <= focus <= max(steps)):
            focus = aim.focus
        self._focus_to(role, cam, focus, shot)
        frame, s = self._focused(role)
        if frame is not None:
            shot.bracket.append((focus, round(s, 1)))
            if s >= QUICK_FOCUS_RATIO * ref:
                shot.quick = True
                shot.focus, shot.sharpness = focus, round(s, 1)
                return frame, s
        steps = focus_steps(aim)
        self._focus_to(role, cam, steps[0] + aim.focus_overshoot, shot)
        return None, -1.0

    def _still_level(self, role: str, floor: float | None = None) -> float:
        """Frame change below which two frames count as still: STILL_LEVEL, raised for a camera whose picture changes
        more than that at rest (NOISE_MARGIN x its learned rest change, or the quietest pairs before the head moved),
        never above NOISE_LEVEL_MAX. A fixed 0.6 sat inside the real HD Camera's rest noise (0.2-0.67, lane AIMLIVE)."""
        noise = max(self._noise.get(role, 0.0), floor or 0.0)
        return min(NOISE_LEVEL_MAX, max(STILL_LEVEL, NOISE_MARGIN * noise))

    def _wait_still(self, role: str, min_ms: float, max_ms: float,
                    ready_ms: float = 0.0, zoom_target: Any = None) -> tuple[Frame | None, float]:
        """A still picture: STILL_FRAMES frame pairs in a row change less than _still_level (brightness drift taken out,
        still_change). (None, waited) after max_ms; self._still_why[role] then says why in plain words.

        ready_ms > 0: a move was just sent and the camera's command delay is known (calibrated). Frames are watched
        from the start; pairs count once the picture has visibly moved away from the first frame (MOVE_SEEN), or once
        ready_ms has passed without that (a move too small to see) - never before min_ms. Without it the wait sleeps
        min_ms first, as before. A picture whose change stays low and flat FLICKER_MS after it should have stopped is
        flicker (light, MJPEG): still, with a note - never a 10 s wait for a camera that is already still (#804).
        zoom_target: when the picture keeps changing a little but in a way that adds up (something in view moves),
        the camera's live read-backs decide: zoom at its target and zoom and focus unchanged over 0.5 s = the camera
        has stopped; the picture is taken, with a note (live: a close-up waited 10 s for exactly this)."""
        t0 = self._clock()
        watch = ready_ms > 0
        if min_ms > 0 and not watch:
            self._sleep(min_ms / 1000.0)
        first: np.ndarray | None = None
        prev: np.ndarray | None = None
        moved = not watch
        still = 0
        quiet: list[float] = []          # pair changes before the head moved: the noise floor of this picture
        recent: list[float] = []         # pair changes once eligible
        thumbs: list[np.ndarray] = []    # the last FLICKER_PAIRS + 1 thumbnails (flicker vs slow motion)
        run: list[np.ndarray] = []       # the thumbnails of the current run of still pairs
        last_rb: tuple[float, float, float] | None = None    # (clock, zoom, focus) of the last read-back check
        zoom_gap: float | None = None    # the zoom read-back's closest approach to zoom_target so far (lane LENS)
        self._settle_ran_off.pop(role, None)
        while True:
            frame = self._grab(role)
            waited = (self._clock() - t0) * 1000.0
            if frame is not None:
                thumb = thumbnail(frame.image)
                floor = sorted(quiet)[len(quiet) // 2] if len(quiet) >= 2 else None
                if first is None:
                    first = thumb
                elif not moved and still_change(first, thumb) > max(MOVE_SEEN, 2.0 * self._still_level(role, floor)):
                    moved = True
                eligible = waited >= min_ms and (moved or waited >= ready_ms)
                if prev is not None:
                    c = still_change(prev, thumb)
                    if not eligible:
                        if not moved:
                            quiet.append(c)
                    else:
                        level = self._still_level(role, floor)
                        if c < level:
                            still += 1
                            run = (run or [prev]) + [thumb]
                            # a slow creep (a zoom slowing down at its end) changes little from frame to frame, but
                            # the changes add up across the run: then it is not still yet
                            while still > 0 and still_change(run[0], thumb) >= 1.5 * level:
                                run, still = run[1:], still - 1
                        else:
                            still, run = 0, []
                        recent = (recent + [c])[-FLICKER_PAIRS:]
                        thumbs = (thumbs + [thumb])[-(FLICKER_PAIRS + 1):]
                        if still >= STILL_FRAMES:
                            self._learn_noise(role, recent[-STILL_FRAMES:])
                            self._still_why[role] = ""
                            return frame, waited
                        low = (waited >= max(min_ms, ready_ms) + FLICKER_MS and len(recent) >= FLICKER_PAIRS
                               and max(recent) <= FLICKER_MAX and len(thumbs) > FLICKER_PAIRS)
                        if (low and max(recent) <= 2.5 * max(min(recent), 0.1)
                                # flicker does not add up; motion does: frames FLICKER_PAIRS apart differ no more
                                # than neighbours do
                                and still_change(thumbs[0], thumbs[-1]) <= 1.5 * sorted(recent)[len(recent) // 2]):
                            self._still_why[role] = (f"the picture kept changing a little (frame change "
                                                     f"{min(recent):.2f}-{max(recent):.2f}, still is below {level:.2f}) "
                                                     f"after the camera must have stopped: taken as flicker")
                            log.info("role %s: %s", role, self._still_why[role])
                            return frame, waited
                        if low and zoom_target is not None and (last_rb is None or self._clock() - last_rb[0] >= 0.5):
                            z, f = self._readback(role, "Zoom"), self._readback(role, "Focus")
                            if z is not None and f is not None:
                                gap = abs(z - float(zoom_target))
                                if (self.zoom_watch and zoom_gap is not None and gap > ZOOM_LEFT
                                        and gap > zoom_gap + ZOOM_LEFT):
                                    # the zoom moves AWAY from its target (live: on to the wide end, ~1000 units/s,
                                    # 10-14 s until the picture was still there): no use waiting - shoot() sends the
                                    # move again at once (lane LENS)
                                    self._settle_ran_off[role] = z
                                    self._still_why[role] = (f"the zoom ran off its target while settling (it reports "
                                                             f"{z:.0f} for {float(zoom_target):.0f})")
                                    log.info("role %s: %s", role, self._still_why[role])
                                    return frame, waited
                                zoom_gap = gap if zoom_gap is None else min(zoom_gap, gap)
                                if (last_rb is not None and abs(z - last_rb[1]) <= 3 and abs(f - last_rb[2]) <= 3
                                        and abs(z - float(zoom_target)) <= POSITION_TOLERANCE["Zoom"]):
                                    self._still_why[role] = (
                                        f"the camera reports it has stopped (zoom {z:.0f}, focus {f:.0f} unchanged) "
                                        f"but the picture keeps changing a little (frame change {min(recent):.2f}-"
                                        f"{max(recent):.2f}): something in view moves or the light changes; taken")
                                    log.info("role %s: %s", role, self._still_why[role])
                                    return frame, waited
                                last_rb = (self._clock(), z, f)
                prev = thumb
            else:
                still, prev, run = 0, None, []
            if waited > max_ms:
                self._still_why[role] = self._unsettled_reason(role, recent, moved, watch, waited)
                return None, waited

    def _learn_noise(self, role: str, pairs: list[float]) -> None:
        if not pairs:
            return
        c = sorted(pairs)[len(pairs) // 2]
        old = self._noise.get(role)
        self._noise[role] = c if old is None else 0.7 * old + 0.3 * c

    def _unsettled_reason(self, role: str, recent: list[float], moved: bool, watch: bool, waited: float) -> str:
        if not recent:
            return f"no usable picture for {waited / 1000.0:.0f} s"
        med = sorted(recent)[len(recent) // 2]
        level = self._still_level(role)
        if med > 4.0 * NOISE_LEVEL_MAX:
            what = "the camera kept moving or something large moves in view"
        else:
            what = "something in view moves, the light flickers, or the camera creeps"
        seen = "" if (moved or not watch) else "; the picture never moved away from where it was when the move was sent"
        return (f"the picture kept changing for {waited / 1000.0:.1f} s (frame change about {med:.1f} grey levels, "
                f"still is below {level:.2f}): {what}{seen}")

    def _readback(self, role: str, key: str) -> float | None:
        """A control's value as the camera reports it now (read only; Zoom and Focus are live on a PTZ webcam), or
        None when the fleet cannot read it."""
        read = getattr(self._fleet, "controls", None)
        binding = getattr(self._fleet, "binding", None)
        if not callable(read) or not callable(binding):
            return None
        try:
            b = binding(self._station, role)
            if b is None:
                return None
            value = (((read(b.serial) or {}).get("controls") or {}).get(key) or {}).get("value")
            value = None if value is None or isinstance(value, bool) else float(value)
            trace = getattr(self, "_trace", None)
            if trace is not None and value is not None and len(trace[0]) < TRACE_MAX:
                trace[0].append((key, value, round((self._clock() - trace[1]) * 1000.0)))
            return value
        except Exception:  # noqa: BLE001 - only a hint; the picture decides on its own
            return None

    def _lens(self, role: str, value: Any, cam: CameraRole | None = None,
              t_write: float | None = None) -> float | None:
        """Wait for the lens to finish a focus move, so that the frames judged next are newer than it.

        Where the lens starts is known (a read-back since the move): the measured travel time is waited from the
        write (LENS_DELAY_S + distance / LENS_SPEED; the write itself takes 0.1-0.2 s of it), then ONE read confirms
        it (~0.05-0.1 s). Not there, or the start unknown: the live focus read-back is watched until it is within
        LENS_TOLERANCE and steady (at most LENS_WAIT_MS); a lens that stopped elsewhere gets the command once more,
        one unit off (the camera ignores a value it already has, focusprobe). Returns the ms waited, None when the
        camera's focus cannot be read at all (the pictures alone decide, as before).

        Lane LENS: every read also brings the zoom. When the focus has not arrived because the zoom ran off its target
        (the zoom-tracking lens follows it: live the focus climbed ~1700 units/s for 3 s after a write, 'the focus
        read-back is 12220 3046 ms after sending 8211'), the zoom is sent back and waited for, then the focus is sent
        again (_refocus) - at most ZOOM_FIXES times a shot, then the shot fails with a plain reason (_LensLost)."""
        try:
            want = float(value)
        except (TypeError, ValueError):
            return None
        t0 = self._clock()
        start = t_write if t_write is not None else t0
        last = self._lens_at.get(role)
        if last is not None:
            travel = abs(want - last)
            rest = start + LENS_DELAY_S + travel / LENS_SPEED - self._clock()
            if rest > 0:
                self._sleep(rest)
        # one read confirms it (live, a time-only wait missed twice: the start read while the zoom still dragged the
        # focus, or a write the camera ignored); off target -> watch the read-back and send once more
        rb = self._readbacks(role)
        prev = rb.get("Focus")
        if prev is None:
            return None
        self._lens_at[role] = prev
        ran_off = self._ran_off(role, rb.get("Zoom"))    # then the focus read-back means nothing (it is dragged)
        if last is not None and abs(prev - want) <= LENS_TOLERANCE and not ran_off:
            return (self._clock() - t0) * 1000.0
        if ran_off:
            prev = self._refocus(role, want, cam, rb.get("Zoom"))
            if prev is None:
                return (self._clock() - t0) * 1000.0
            if abs(prev - want) <= LENS_TOLERANCE:
                return (self._clock() - t0) * 1000.0
        same = 0
        resent = False
        t_watch = self._clock()
        closest = abs(prev - want)       # the lens's closest approach to want since it was (re)sent
        again = 0                        # manual focus sent again because the lens ran away from it
        while True:
            waited = (self._clock() - t_watch) * 1000.0
            if waited > LENS_WAIT_MS:
                log.info("role %s: the focus read-back is %.0f %.0f ms after sending %.0f", role, prev, waited, want)
                self._lens_note(role, f"the focus read-back was {prev:.0f} {waited:.0f} ms after sending {want:.0f}")
                return (self._clock() - t0) * 1000.0
            self._sleep(LENS_POLL_S)
            rb = self._readbacks(role)
            now = rb.get("Focus")
            if now is None:
                return (self._clock() - t0) * 1000.0
            self._lens_at[role] = now
            if self._ran_off(role, rb.get("Zoom")):
                fixed = self._refocus(role, want, cam, rb.get("Zoom"))
                if fixed is None:
                    return (self._clock() - t0) * 1000.0
                now, same, resent, t_watch = fixed, 0, False, self._clock()
                closest = abs(now - want)
                if abs(now - want) <= LENS_TOLERANCE:
                    return (self._clock() - t0) * 1000.0
                prev = now
                continue
            if abs(now - want) <= LENS_TOLERANCE and abs(now - prev) <= LENS_STEADY:
                return (self._clock() - t0) * 1000.0
            dist = abs(now - want)
            closest = min(closest, dist)
            auto = bool(rb.get("FocusAuto"))
            if cam is not None and again < self.lens_again and (auto or dist - closest > LENS_AWAY):
                # the lens runs AWAY from the value sent (live 21:12:19: +1700 units/s with the zoom steady at its
                # target, like an autofocus search) - manual focus at once, not after the 3 s cap (lane LENS)
                again += 1
                why = "the autofocus came on" if auto else f"the lens ran away from it (at {now:.0f})"
                log.info("role %s: %s while focusing to %.0f; manual focus sent again", role, why, want)
                self._lens_note(role, f"focus {want:.0f}: {why}; manual focus sent again")
                t_w = self._clock()
                self._apply(role, cam, {"FocusAuto": "Off", "Focus": round(want)})
                rest = t_w + LENS_DELAY_S + dist / LENS_SPEED - self._clock()
                if rest > 0:
                    self._sleep(rest)
                closest, same, resent, t_watch = float("inf"), 0, False, self._clock()
                prev = now
                continue
            same = same + 1 if abs(now - prev) <= LENS_STEADY else 0
            if same >= 3 and not resent and cam is not None and waited > 300.0:
                # stopped elsewhere: the camera ignored the command (a value it already had); send it once more
                resent = True
                self._apply(role, cam, {"Focus": round(want) + 1})
                self._lens_note(role, f"focus {want:.0f} sent again one unit off (the lens stopped at {now:.0f})")
                same = 0
            prev = now

    # ------------------------------------------------------------------ the zoom under the lens (lane LENS)
    def _readbacks(self, role: str) -> dict[str, float]:
        """Zoom and Focus as the camera reports them now, from ONE read of its controls ({} when it cannot be read)."""
        read = getattr(self._fleet, "controls", None)
        binding = getattr(self._fleet, "binding", None)
        if not callable(read) or not callable(binding):
            return {}
        try:
            b = binding(self._station, role)
            if b is None:
                return {}
            ctl = (read(b.serial) or {}).get("controls") or {}
        except Exception:  # noqa: BLE001 - only a hint; the picture decides on its own
            return {}
        out: dict[str, float] = {}
        trace = getattr(self, "_trace", None)
        if isinstance(ctl.get("Focus"), dict) and ctl["Focus"].get("auto") is True:
            out["FocusAuto"] = 1.0                       # the camera says its autofocus is on (traced only then)
            if trace is not None and len(trace[0]) < TRACE_MAX:
                trace[0].append(("FocusAuto", 1.0, round((self._clock() - trace[1]) * 1000.0)))
        for key in ("Zoom", "Focus"):
            value = (ctl.get(key) or {}).get("value") if isinstance(ctl.get(key), dict) else None
            if value is None or isinstance(value, bool):
                continue
            try:
                out[key] = float(value)
            except (TypeError, ValueError):
                continue
            if trace is not None and len(trace[0]) < TRACE_MAX:
                trace[0].append((key, out[key], round((self._clock() - trace[1]) * 1000.0)))
        return out

    def _zoom_target(self, role: str) -> float | None:
        move = self._move.get(role)
        try:
            return float(move[0]["Zoom"]) if move and "Zoom" in move[0] else None
        except (TypeError, ValueError):
            return None

    def _ran_off(self, role: str, zoom: float | None) -> bool:
        """The zoom read-back is far from where the shot's zoom came to rest (else its target): the zoom drive ran off
        (live: towards the wide end)."""
        want = self._zoom_target(role)
        if want is None or zoom is None:
            return False
        return abs(zoom - self._zoom_rest.get(role, want)) > ZOOM_LEFT

    def _lens_note(self, role: str, text: str) -> None:
        move = self._move.get(role)
        if move is not None:
            shot = move[1]
            shot.lens_note = f"{shot.lens_note}; {text}" if shot.lens_note else text

    def _zoom_ready(self, role: str, first: Any) -> float | None:
        """Before the first focus write of a shot: the zoom read-back at the shot's zoom and stopped (two reads within
        ZOOM_STEADY; the confirming write's read-back is the first, so a zoom at rest costs one read). A zoom still
        arriving is watched (at most ZOOM_ARRIVE_MS); one that ran off (moving away, or stopped far from it) is sent
        back (_zoom_back). Returns the focus read with it (where the lens is now), None without live read-backs."""
        want = self._zoom_target(role)
        if want is None:
            return None
        prev = float(first) if isinstance(first, (int, float)) and not isinstance(first, bool) else None
        t0 = self._clock()
        still_since: float | None = None      # a zoom resting short of the target must stay there ZOOM_REST_S
        while True:
            self._sleep(LENS_POLL_S)          # two reads must be apart in time to tell a stopped zoom
            rb = self._readbacks(role)
            z, f = rb.get("Zoom"), rb.get("Focus")
            if z is None:
                return f
            steady = prev is not None and abs(z - prev) <= ZOOM_STEADY
            still_since = (still_since or self._clock()) if steady else None
            if steady and (abs(z - want) <= ZOOM_AT or (abs(z - want) <= POSITION_TOLERANCE["Zoom"] and still_since
                                                        is not None and self._clock() - still_since >= ZOOM_REST_S)):
                self._zoom_rest[role] = z
                return f
            if prev is not None and abs(z - want) > ZOOM_LEFT and (
                    abs(z - prev) <= ZOOM_STEADY or abs(z - want) > abs(prev - want) + ZOOM_STEADY):
                f = self._zoom_back(role, z, "before focusing")
                if f is not None:
                    return f
                prev, t0 = None, self._clock()
                continue
            if (self._clock() - t0) * 1000.0 > ZOOM_ARRIVE_MS:
                self._lens_note(role, f"the zoom was still moving ({z:.0f} for {want:.0f}) when focusing started")
                return f
            prev = z

    def _zoom_back(self, role: str, zoom: float, when: str) -> float | None:
        """Send a zoom that ran off back to the shot's Pan/Tilt/Zoom (no focus with it: the focus goes after the zoom
        has stopped) and wait until its read-back is there and steady (ZOOM_BACK_MS). Returns the focus read then.
        _LensLost after ZOOM_FIXES run-offs in this shot, or when the zoom does not come back."""
        move, shot, cam = self._move[role]
        want = float(move["Zoom"])
        if shot.zoom_fixes >= ZOOM_FIXES:
            raise _LensLost(f"the camera's zoom kept running off the close-up {when} (it reports Zoom {zoom:.0f}, "
                            f"sent {want:.0f}; sent back {shot.zoom_fixes} times already)")
        shot.zoom_fixes += 1
        log.warning("aimed shot %s: the zoom ran off %s (it reports %.0f for %.0f); sending it back", shot.role, when,
                    zoom, want)
        self._apply(role, cam, dict(move))
        t0 = self._clock()
        prev: float | None = None
        z = zoom
        while (self._clock() - t0) * 1000.0 <= ZOOM_BACK_MS:
            self._sleep(LENS_POLL_S)
            rb = self._readbacks(role)
            z_now = rb.get("Zoom")
            if z_now is None:
                return rb.get("Focus")
            z = z_now
            took = (self._clock() - t0) * 1000.0
            # there and stopped: close to the target (a reading frozen where it ran off is not 'there'), or after 1 s
            # within the move tolerance like any confirmed move
            if prev is not None and abs(z - prev) <= ZOOM_STEADY and (
                    abs(z - want) <= ZOOM_AT or (took >= 1000.0 and abs(z - want) <= POSITION_TOLERANCE["Zoom"])):
                self._zoom_rest[role] = z
                self._lens_note(role, f"the zoom ran off {when} ({zoom:.0f} for {want:.0f}) and was sent back "
                                      f"({(self._clock() - t0) * 1000.0:.0f} ms)")
                return rb.get("Focus")
            prev = z
        raise _LensLost(f"the camera's zoom ran off the close-up {when} and did not come back (it reports Zoom {z:.0f}, "
                        f"sent {want:.0f}, {ZOOM_BACK_MS / 1000.0:.0f} s after sending it again)")

    def _refocus(self, role: str, want: float, cam: CameraRole | None, zoom: float | None) -> float | None:
        """The zoom ran off under a focus move: zoom back first, then the focus again (exactly; the zoom dragged the
        lens away, so the camera does not take it for a value it already has), its travel time waited and read."""
        f = self._zoom_back(role, float(zoom if zoom is not None else 0.0), "while focusing")
        if f is None or cam is None:
            return f
        if abs(f - want) <= LENS_STEADY:
            return f
        t_write = self._clock()
        self._apply(role, cam, {"Focus": round(want)})
        rest = t_write + LENS_DELAY_S + abs(want - f) / LENS_SPEED - self._clock()
        if rest > 0:
            self._sleep(rest)
        rb = self._readbacks(role)
        got = rb.get("Focus")
        if got is not None:
            self._lens_at[role] = got
        return got

    def _zoom_arrives(self, role: str, want: Any) -> bool:
        """A still picture but the live zoom read-back short of the target: the zoom drive slows down at the end and
        a blurred thumbnail barely changes (live: 'it reports 9246' for 9530). Watch the read-back up to
        ZOOM_ARRIVE_MS; True when it gets there, False when it stops elsewhere or cannot be read."""
        try:
            target = float(want)
        except (TypeError, ValueError):
            return False
        t0 = self._clock()
        prev = self._readback(role, "Zoom")
        same = 0
        while prev is not None and prev != 0 and (self._clock() - t0) * 1000.0 <= ZOOM_ARRIVE_MS:
            if abs(prev - target) <= POSITION_TOLERANCE["Zoom"]:
                return True
            now = self._readback(role, "Zoom")
            if now is None:
                return False
            same = same + 1 if now == prev else 0
            if same >= 2:                       # three equal reads: the zoom has stopped there
                return abs(now - target) <= POSITION_TOLERANCE["Zoom"]
            prev = now
        return False

    def _start_homing(self, role: str, home: CameraRole, aim: AimSpec, ahead: bool = False,
                      shot: AimShot | None = None) -> str:
        self._tour_focus.pop(role, None)
        features = home_controls(home.features)
        if not features:
            return f"role '{role}' stores no overview settings to return to"
        if self._tour_imaging().pop(role, False):
            self._imaging_home(role, home, features, shot)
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
        old = self._ahead.pop(role, None)
        if old is not None:
            old[0].join()
        if ahead:
            outcome: dict[str, Any] = {}
            thread = threading.Thread(target=self._finish_home, args=(role, self._homing[role], outcome),
                                      name=f"clcv-home-{role}", daemon=True)
            self._ahead[role] = (thread, outcome)
            thread.start()
        return ""


class _LensLost(RuntimeError):
    """The camera's zoom kept running off the close-up while it was being focused (lane LENS): the shot fails with
    this plain reason instead of a bracket of blurred pictures."""


def _clear_peak(bracket: list[tuple[int, float]]) -> bool:
    """A focus bracket whose sharpest step lies inside it (not at either end) and is at least twice its blurriest:
    the lens went through focus, the target is simply less sharp than it used to be."""
    if len(bracket) < 3:
        return False
    vals = [s for _, s in bracket]
    i = vals.index(max(vals))
    return 0 < i < len(vals) - 1 and vals[i] >= 2.0 * max(min(vals), 1e-6)


def _bracket_text(bracket: list[tuple[int, float]]) -> str:
    return ", ".join(f"{f}: {s:.0f}" for f, s in bracket[-8:])


def _describe(missed: dict[str, tuple[Any, Any]]) -> str:
    return ", ".join(f"{k}={want} (it reports {got})" for k, (want, got) in missed.items())
