"""USB (UVC) cameras through DirectShow: named, streaming and adjustable; never production-grade.

Identity: on Windows the camera is found through the DirectShow device enumerator (clcvision.acquisition.dshow):
friendly name ("HD USB Camera"), USB vendor/product id and the device path. The serial is "UVC-" + 10 hex digits of
the SHA-1 of the device path, so it stays the same when indices move and changes when the camera moves to another
USB port. It is still WEAK (many webcams have no serial number), so a UVC camera can never pass production:
identity WEAK, production_allowed False, frames NON_PRODUCTION (lane 14 section 2.8). Test mode accepts them.

Streaming: an opened camera runs a reader thread that keeps the newest frame (and drains the driver, so nothing
queues up; CAP_PROP_BUFFERSIZE 1 is requested too). grab() returns the second frame that arrives after the call, so
the image was exposed after the trigger, never a stale buffer; each grab records its trigger-to-frame time
(frame.meta trigger_to_frame_ms, fresh, frames_waited; timing() for the Cameras page). The live view reads the
newest frame without waiting.

Pictures after a settings write (lane PIN2, live 2026-11-25 23:05, result #972): a USB camera applies a new exposure a
few frames after the control write, and frames already on their way still show the old one - the station restored the
exposure and then judged a picture 4x too dark. The handle notes every control write that changed a picture setting
(exposure, gain, white balance, brightness, ...: the values before come from the read dshow.set_controls does anyway)
and the reader keeps each frame's mean level (a 1-in-~200 pixel sample). settle_imaging() then waits for frames that
arrived later than the write + the new exposure + two frame periods, whose level is steady (two in a row within 4 %)
and - when the exposure changed by a known factor - has moved the way that exposure moves it; at most SETTLE_BUDGET_S.
No change written: no wait at all.

Video mode (night 2): a camera opens in its best useful mode, choose_mode(): the highest resolution offered as MJPG
at >= 5 fps, else the highest-resolution YUY2 mode; a mode chosen on the Cameras page (set_preferred_mode) wins.
A fixed camera: features it does not have (Pan/Tilt/Zoom/Iris on a fixed lens, Focus without a motor, a video mode
it does not offer, names DirectShow does not know) are not written and are reported in read_back["_unsupported"]
instead of as mismatches, so a program made for another camera still runs its cycle. Opening fails with CameraUnavailableError when another program holds the camera
(DirectShow allows one streaming client per camera).

Fallback (no comtypes, or a capture factory injected by tests): probing indices with the old identity, hash of
(backend, index, default resolution).

Discovery probes indices 0..5 on a worker thread under a hard 3 s budget and releases every capture in finally
(the old app leaked capture handles). Cameras fully probed before the deadline are returned; if an earlier probe
is still stuck inside DirectShow, discovery returns [] at once instead of stacking another probe. Discovery never
reads a frame. Set the environment variable CLCV_UVC=0 to disable it.

apply_profile follows the DirectShow-safe order of lane 14 section 2.8.1:
  1. PixelFormat (FOURCC: YUY2, MJPG, NV12), Width, Height, AcquisitionFrameRate (these can reset the device)
  2. ExposureAuto Off -> ExposureTime (microseconds, written as DirectShow log2 seconds, so quantised to 2^n)
  3. BalanceWhiteAuto Off -> WhiteBalanceTemperature written after it (turning auto-WB off resets the temperature)
  4. Gain
  5. FocusAuto Off -> Focus
  6. Brightness, Contrast, Saturation, Sharpness, Gamma, BacklightCompensation
Then every requested property is read back and compared (raw units within 0.5 % or 0.5; ExposureTime by its
log2 step; Width/Height exactly). The auto-off steps are implicit when only the manual value is requested.
grab() uses VideoCapture.read(), which DirectShow cannot interrupt: timeout_ms is advisory for this driver.
"""
from __future__ import annotations

import contextlib
import copy
import hashlib
import logging
import math
import os
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any

import cv2
import numpy as np

from ..model.camera import CameraIdentity, CameraInfo, CameraProfile, DriverInfo, IdentityStrength
from .base import AppliedSettings, Frame, FrameStatus
from . import dshow
from .common import (CameraNotFoundError, CameraUnavailableError, TimedCall, failed_frame, normalise_image,
                     settings_digest, values_match)

PROPS: dict[str, int] = {
    # OpenCV's DirectShow backend re-creates the stream with the default subtype (often YUY2 at a few fps) whenever
    # the frame rate or the size changes, and forgets a FOURCC set before that. So: frame rate, then size, then
    # FOURCC last.
    "AcquisitionFrameRate": cv2.CAP_PROP_FPS, "Width": cv2.CAP_PROP_FRAME_WIDTH, "Height": cv2.CAP_PROP_FRAME_HEIGHT,
    "PixelFormat": cv2.CAP_PROP_FOURCC, "ExposureAuto": cv2.CAP_PROP_AUTO_EXPOSURE,
    "ExposureTime": cv2.CAP_PROP_EXPOSURE, "BalanceWhiteAuto": cv2.CAP_PROP_AUTO_WB,
    "WhiteBalanceTemperature": cv2.CAP_PROP_WB_TEMPERATURE, "Gain": cv2.CAP_PROP_GAIN,
    "FocusAuto": cv2.CAP_PROP_AUTOFOCUS, "Focus": cv2.CAP_PROP_FOCUS, "Brightness": cv2.CAP_PROP_BRIGHTNESS,
    "Contrast": cv2.CAP_PROP_CONTRAST, "Saturation": cv2.CAP_PROP_SATURATION, "Sharpness": cv2.CAP_PROP_SHARPNESS,
    "Gamma": cv2.CAP_PROP_GAMMA, "BacklightCompensation": cv2.CAP_PROP_BACKLIGHT, "Hue": cv2.CAP_PROP_HUE,
    "Zoom": cv2.CAP_PROP_ZOOM, "Pan": cv2.CAP_PROP_PAN, "Tilt": cv2.CAP_PROP_TILT, "Iris": cv2.CAP_PROP_IRIS,
}
"""Profile feature name -> OpenCV property. The safe write order is the order of this table."""

_ORDER = tuple(PROPS)
_AUTO_FOR = {"ExposureTime": "ExposureAuto", "WhiteBalanceTemperature": "BalanceWhiteAuto", "Focus": "FocusAuto"}
_AUTO = frozenset(_AUTO_FOR.values())
_FOURCC_ALIASES = {"YUV422_8": "YUY2", "YUYV": "YUY2"}
DISCOVERY_BUDGET_S = 3.0
SETTLE_KEYS = frozenset({"ExposureAuto", "ExposureTime", "GainAuto", "Gain", "BalanceWhiteAuto", "WhiteBalanceTemperature",
                         "Brightness", "Contrast", "Gamma", "Saturation", "Hue", "BacklightCompensation"})
"""Controls whose change shows in the picture's level or colour: the station waits for a picture made with them."""
SETTLE_BUDGET_S = 1.5           # the longest wait for a settled picture after a settings write
SETTLE_TOLERANCE = 0.04         # two frames in a row within 4 % (at least 1 grey level) = settled
# lane PIN3: gain, brightness and white balance writes are checked for the way they move the picture too (exposure:
# PIN2's rule). Only a change of at least DIRECTION_STEP of the control's range with the automatic modes off counts.
DIRECTION_STEP = 0.10           # share of the control's range a gain / brightness / white-balance change must have
LEVEL_NUDGE = 0.02              # ... then the picture level moves at least this much (log2, ~1.4 %; >= 1 grey level)
TINT_NUDGE = 0.02               # ... a white-balance change moves log2(red / blue) at least this much
WB_WARMER_WITH_HIGHER_K = True  # a higher white-balance temperature makes the picture warmer (more red, less blue)
RETRY_LEG_S = 0.6               # resettle_imaging: the longest wait for each leg of the proof write
SAME_SCENE_CORR = 0.95          # two frames' 32x18 thumbnails correlate this well: the same view (only the level differs)
CLEAR_JUMP_CORR = 0.97          # ... or their 8x5 thumbnails this well, with a jump of twice the move asked (the head
                                # starting to turn in the very frame the camera applied the write)
_DIR_AUTOS = ("ExposureAuto", "GainAuto", "BalanceWhiteAuto")


log = logging.getLogger(__name__)


def _accepts(fn: Any, name: str) -> bool:
    """Whether a callable takes the keyword name (stand-ins for dshow.list_devices in tests and demo servers take only
    modes / controls)."""
    import inspect
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


def uvc_enabled() -> bool:
    return os.environ.get("CLCV_UVC", "1").strip() != "0"


def _dshow_capture(index: int) -> Any:
    return cv2.VideoCapture(index, cv2.CAP_DSHOW)


def _encode(name: str, value: Any) -> float:
    if name in _AUTO:
        if value not in ("Off", "Continuous"):
            raise ValueError(f"{name} must be 'Off' or 'Continuous'")
        return 1.0 if value == "Continuous" else 0.0
    if name == "ExposureTime":
        return float(round(math.log2(float(value) / 1e6)))
    if name == "PixelFormat":
        code = _FOURCC_ALIASES.get(str(value), str(value))
        if len(code) != 4:
            raise ValueError(f"PixelFormat must be a FOURCC such as YUY2 or MJPG, got {value!r}")
        return float(cv2.VideoWriter_fourcc(*code))
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number")
    return float(value)


def _decode(name: str, raw: float) -> Any:
    """Read-back in profile units; None when DirectShow reports the property as unsupported."""
    if name == "PixelFormat":
        code = int(raw)
        return "".join(chr((code >> (8 * i)) & 0xFF) for i in range(4)) if code > 0 else None
    if raw is None or (raw < 0 and name not in ("ExposureTime", "Brightness", "Gain", "Contrast", "Saturation",
                                                 "Sharpness", "Gamma", "BacklightCompensation", "Focus")):
        return None
    if name in _AUTO:
        return "Continuous" if int(round(raw)) == 1 else "Off"
    if name == "ExposureTime":
        return round(math.pow(2.0, raw) * 1e6, 1)
    if name in ("Width", "Height"):
        return int(raw)
    return float(raw)


def _matches(name: str, requested: Any, actual: Any) -> bool:
    if actual is None:
        return False
    if name == "ExposureTime":
        try:
            return abs(math.log2(float(actual) / 1e6) - round(math.log2(float(requested) / 1e6))) < 0.5
        except (TypeError, ValueError):
            return False
    if name == "PixelFormat":
        return actual == _FOURCC_ALIASES.get(str(requested), str(requested))
    if name in ("Width", "Height"):
        return values_match(requested, actual, rel_tol=0.0)
    return values_match(requested, actual, abs_tol=0.5)


def apply_uvc_profile(capture: Any, features: Mapping[str, Any]) -> AppliedSettings:
    """Write the profile in the DirectShow-safe order, then read back, compare and hash."""
    requested = dict(features)
    for name in sorted((n for n in requested if n in PROPS), key=_ORDER.index):
        auto = _AUTO_FOR.get(name)
        if auto and auto not in requested:
            capture.set(PROPS[auto], 0.0)
        try:
            capture.set(PROPS[name], _encode(name, requested[name]))
        except (TypeError, ValueError):
            continue            # an invalid value is never written; the read-back reports the mismatch
    read_back: dict[str, Any] = {}
    mismatches: dict[str, tuple[Any, Any]] = {}
    for name, value in requested.items():
        actual = _decode(name, capture.get(PROPS[name])) if name in PROPS else None
        read_back[name] = actual
        if not _matches(name, value, actual):
            mismatches[name] = (value, actual)
    return AppliedSettings(requested=copy.deepcopy(requested), read_back=read_back, mismatches=mismatches,
                           settings_sha256=settings_digest(read_back))


def _identify(capture: Any, index: int) -> CameraIdentity | None:
    width, height = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH)), int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
    if width <= 0 or height <= 0:
        return None
    try:
        backend = str(capture.getBackendName())
    except Exception:  # noqa: BLE001 - only used as part of the weak identity
        backend = "DSHOW"
    digest = hashlib.sha1(f"{backend}|{index}|{width}x{height}".encode("utf-8")).hexdigest()[:10]
    return CameraIdentity(serial=f"UVC-{digest}", vendor="UVC", model=f"USB camera {width}x{height}", driver_id="uvc",
                          interface=f"{backend.lower()}:{index}", strength=IdentityStrength.WEAK,
                          production_allowed=False)


class UVCHandle:
    """An opened DirectShow capture (development only)."""

    def __init__(self, identity: CameraIdentity, capture: Any, index: int) -> None:
        self.identity = identity
        self._cap = capture
        self._index = index
        self._lock = threading.Lock()
        self._closed = False
        self._frame_id = 0
        self._applied: AppliedSettings | None = None

    @property
    def closed(self) -> bool:
        return self._closed

    def apply_profile(self, profile: CameraProfile) -> AppliedSettings:
        with self._lock:
            self._check_open()
            self._applied = apply_uvc_profile(self._cap, profile.features)
            return self._applied

    def grab(self, timeout_ms: int = 1000) -> Frame:
        with self._lock:
            self._check_open()
            self._frame_id += 1
            settings_hash = self._applied.settings_sha256 if self._applied else None
            ok, image = self._cap.read()
            if not ok or image is None or image.size == 0:
                return failed_frame(self.identity.serial, FrameStatus.INCOMPLETE, "UVC read returned no image",
                                    frame_id=self._frame_id, code="uvc-read", settings_hash=settings_hash)
            return Frame(image=normalise_image(image), frame_id=self._frame_id, timestamp_ns=time.time_ns(),
                         camera_serial=self.identity.serial, status=FrameStatus.NON_PRODUCTION,
                         settings_hash=settings_hash, meta={"source": f"uvc:{self._index}", "defect": None})

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
                self._cap.release()

    def _check_open(self) -> None:
        if self._closed:
            raise RuntimeError(f"camera handle {self.identity.serial} is closed")


FORMAT_FEATURES = ("PixelFormat", "Width", "Height", "AcquisitionFrameRate")
CONTROL_FEATURES = frozenset(set(dshow.VIDEO_PROC_AMP) | set(dshow.CAMERA_CONTROL) | set(dshow.AUTO_FEATURE.values()))


def serial_for_path(path: str) -> str:
    return "UVC-" + hashlib.sha1(path.lower().encode("utf-8")).hexdigest()[:10]


MIN_USEFUL_FPS = 5.0
"""The best useful mode must stream at least this fast: slower modes make the live view and triggers sluggish."""
PTZ_FEATURES = ("Pan", "Tilt", "Roll", "Zoom", "Iris")
BUILTIN_NAME = ("integrated", "built-in", "builtin", "internal", " ir camera", "front camera", "rear camera")


def mode_text(mode: Mapping[str, Any] | None) -> str:
    if not mode:
        return "-"
    fps = mode.get("fps") or 0
    return f"{mode.get('width')}x{mode.get('height')} {mode.get('pixel_format')} @ {float(fps):g} fps"


def _same_mode(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    return (int(a.get("width") or 0) == int(b.get("width") or 0) and int(a.get("height") or 0) == int(b.get("height") or 0)
            and _FOURCC_ALIASES.get(str(a.get("pixel_format")), str(a.get("pixel_format")))
            == _FOURCC_ALIASES.get(str(b.get("pixel_format")), str(b.get("pixel_format"))))


def choose_mode(modes: Iterable[Mapping[str, Any]], preferred: Mapping[str, Any] | None = None,
                min_fps: float = MIN_USEFUL_FPS) -> dict[str, Any] | None:
    """The video mode a USB camera is opened with.

    preferred (the per-camera choice made on the Cameras page) wins when the camera offers it: the exact mode, else
    the same size in the best pixel format. Otherwise the best useful mode: the highest resolution offered as MJPG at
    min_fps or more (MJPG is compressed, so high resolutions still stream fast over USB 2); when there is none, the
    highest-resolution YUY2 mode (uncompressed: the best image, but slow at high resolution); else the largest mode.
    Ties go to the higher frame rate.
    """
    items = [dict(m) for m in modes if m and int(m.get("width") or 0) > 0 and int(m.get("height") or 0) > 0]
    if not items:
        return None

    def rank(m: Mapping[str, Any]) -> tuple[int, float]:
        return int(m["width"]) * int(m["height"]), float(m.get("fps") or 0.0)

    if preferred:
        exact = [m for m in items if _same_mode(m, preferred)]
        if exact:
            return max(exact, key=rank)
        same_size = [m for m in items if int(m["width"]) == int(preferred.get("width") or 0)
                     and int(m["height"]) == int(preferred.get("height") or 0)]
        if same_size:
            mjpg = [m for m in same_size if m.get("pixel_format") == "MJPG"]
            return max(mjpg or same_size, key=lambda m: float(m.get("fps") or 0.0))
    fast_mjpg = [m for m in items if m.get("pixel_format") == "MJPG" and float(m.get("fps") or 0.0) >= min_fps]
    if fast_mjpg:
        return max(fast_mjpg, key=rank)
    yuy2 = [m for m in items if _FOURCC_ALIASES.get(str(m.get("pixel_format")), str(m.get("pixel_format"))) == "YUY2"]
    if yuy2:
        return max(yuy2, key=rank)
    return max(items, key=rank)


def mode_features(mode: Mapping[str, Any]) -> dict[str, Any]:
    """A video mode as profile features (the order apply_uvc_profile writes them in is fixed by PROPS)."""
    out: dict[str, Any] = {}
    if mode.get("fps"):
        out["AcquisitionFrameRate"] = float(mode["fps"])
    out.update(Width=int(mode["width"]), Height=int(mode["height"]))
    if mode.get("pixel_format") in ("MJPG", "YUY2", "NV12"):
        out["PixelFormat"] = mode["pixel_format"]
    return out


def looks_builtin(name: str | None) -> bool:
    """A laptop's own camera (never the camera someone just plugged in for the station)."""
    low = f" {(name or '').lower()} "
    return any(word in low for word in BUILTIN_NAME)


def capabilities(controls: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """What a camera can adjust, from its DirectShow control list. A control whose range is a single value is
    reported as fixed (cheap UVC chips list Zoom 0..0 or Pan 0..0)."""
    def adjustable(name: str) -> bool:
        c = controls.get(name) or {}
        return bool(c) and int(c.get("max", 0)) > int(c.get("min", 0))

    ptz = [n for n in PTZ_FEATURES if adjustable(n)]
    return {"ptz": bool([n for n in ("Pan", "Tilt", "Zoom") if adjustable(n)]), "ptz_controls": ptz,
            "focus": adjustable("Focus"), "autofocus": bool((controls.get("Focus") or {}).get("auto_capable")),
            "exposure": adjustable("ExposureTime"), "gain": adjustable("Gain"),
            "white_balance": adjustable("WhiteBalanceTemperature"),
            "fixed": sorted(n for n, c in controls.items() if not adjustable(n))}


class UVCStreamHandle:
    """An opened USB camera with a reader thread (newest frame always available, fresh frames on grab)."""

    FRESH_FRAMES = 2            # grab() returns the 2nd frame that arrives after the call: exposed after the trigger
    START_GRACE_S = 2.0         # a (re)opened DirectShow stream may take ~1.5 s to deliver its first frame
    STARTING_WAIT_S = 4.0       # a grab while the stream is still starting waits this long for its fresh frames
    RECONNECT_AFTER_S = 3.0     # no frame for this long: release the camera and reopen it by its device path
    FIRST_BACKOFF_S = 1.0
    MAX_BACKOFF_S = 10.0

    def __init__(self, identity: CameraIdentity, capture: Any, index: int, path: str, name: str,
                 modes: list[dict[str, Any]] | None = None, *, factory: Callable[[int], Any] | None = None,
                 open_format: dict[str, Any] | None = None) -> None:
        self.identity = identity
        self._cap = capture
        self._index = index
        self._path = path
        self._name = name
        self._modes = list(modes or [])
        self._factory = factory                      # None: no self-healing (tests, legacy callers)
        self._format_features: dict[str, Any] = dict(open_format or {})
        self._ctl_features: dict[str, Any] = {}      # last manual settings, restored after a reconnect
        self._reconnects = 0
        self._attempts = 0
        self._next_try = 0.0
        self._backoff = self.FIRST_BACKOFF_S
        self._last_ok = time.monotonic()
        self._lock = threading.Lock()          # capture configuration
        self._cond = threading.Condition()
        self._img: Any = None
        self._img_ns = 0
        self._seq = 0
        self._fails = 0
        self._error = ""
        self._closed = False
        self._applied: AppliedSettings | None = None
        self._run = False
        self._thread: threading.Thread | None = None
        self._arrivals: list[float] = []             # monotonic arrival times of the last frames (measured fps)
        self._grab_ms: list[float] = []              # trigger-to-frame times of the last grabs
        self._ctl_cache: dict[str, dict[str, Any]] | None = None
        self._stream_t0 = time.monotonic()           # when the stream last (re)started, and the frame count then
        self._stream_seq0 = 0
        self._levels: list[tuple[int, float]] = []   # (arrival time_ns, mean level) of the last frames (lane PIN2)
        self._tints: list[tuple[int, float]] = []    # (arrival time_ns, log2 red / blue) of the same frames (lane PIN3)
        self._thumbs: list[tuple[int, Any]] = []     # (arrival time_ns, 32x18 grey thumbnail): did the view move?
        self._level_max = 255.0
        self._pending: dict[str, Any] | None = None  # a picture-changing write not yet seen settled in the frames
        self._start_reader()

    @property
    def closed(self) -> bool:
        return self._closed

    # ------------------------------------------------------------------ reader
    def _start_reader(self) -> None:
        self._last_ok = time.monotonic() + self.START_GRACE_S
        self._stream_t0, self._stream_seq0 = time.monotonic(), self._seq
        self._run = True
        self._thread = threading.Thread(target=self._reader, name=f"clcv-uvc-{self._index}", daemon=True)
        self._thread.start()

    def _stop_reader(self) -> None:
        self._run = False
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout=10.0)          # a reconnect in progress may take a few seconds
        self._thread = None

    def _reader(self) -> None:
        while self._run:
            try:
                ok, image = self._cap.read()
            except Exception as exc:  # noqa: BLE001 - keep the thread alive; grab() reports the problem
                ok, image = False, None
                self._error = f"{type(exc).__name__}: {exc}"
            if ok and image is not None and getattr(image, "size", 0):
                level, tint, thumb = _frame_stats(image)
                with self._cond:
                    self._img, self._img_ns, self._seq = image, time.time_ns(), self._seq + 1
                    self._levels.append((self._img_ns, level))
                    del self._levels[:-120]
                    self._tints.append((self._img_ns, tint))
                    del self._tints[:-120]
                    self._thumbs.append((self._img_ns, thumb))
                    del self._thumbs[:-120]
                    if getattr(image, "dtype", None) is not None and image.dtype.itemsize > 1:
                        self._level_max = 65535.0
                    self._arrivals.append(time.monotonic())
                    del self._arrivals[:-30]
                    self._fails = 0
                    self._error = ""
                    self._last_ok = time.monotonic()
                    self._cond.notify_all()
            else:
                self._fails += 1
                quiet = time.monotonic() - self._last_ok
                if quiet >= 1.0 and not self._error:
                    self._error = "the camera stopped delivering frames (unplugged, or taken by another program?)"
                if (quiet >= self.RECONNECT_AFTER_S and self._factory is not None
                        and time.monotonic() >= self._next_try):
                    self._reconnect()
                else:
                    time.sleep(0.05)

    def _reconnect(self) -> None:
        """Self-healing: release the camera and reopen it by its device path (unplug / replug, USB hub reset, another
        program let go). The video mode and the last manual settings are restored; back-off doubles to MAX_BACKOFF_S."""
        self._attempts += 1
        try:
            self._cap.release()
        except Exception:  # noqa: BLE001
            pass
        self._forget_device()          # a re-plugged camera is a new device: its controls are bound again
        why = "the camera is not connected (unplugged?)"
        cap = None
        try:
            index = dshow.device_index(self._path)
        except Exception as exc:  # noqa: BLE001
            index, why = None, f"device lookup failed: {type(exc).__name__}: {exc}"
        if index is not None and self._run:
            try:
                cap = self._factory(index)
                if not cap.isOpened():
                    cap.release()
                    cap, why = None, "the camera is connected but another program is using it"
            except Exception as exc:  # noqa: BLE001
                cap, why = None, f"open failed: {type(exc).__name__}: {exc}"
        if cap is None:
            self._error = f"reconnecting (attempt {self._attempts}): {why}"
            self._next_try = time.monotonic() + self._backoff
            self._backoff = min(self._backoff * 2.0, self.MAX_BACKOFF_S)
            return
        if self._format_features:
            try:
                apply_uvc_profile(cap, self._format_features)
            except Exception as exc:  # noqa: BLE001 - frames in the default mode are better than none
                log.warning("USB camera %s: video mode not restored after reconnect: %s", self._name, exc)
        self._cap, self._index = cap, index
        self._ctl_cache = None
        self._backoff, self._next_try = self.FIRST_BACKOFF_S, 0.0
        self._last_ok = time.monotonic() + self.START_GRACE_S
        self._stream_t0, self._stream_seq0 = time.monotonic(), self._seq
        self._reconnects += 1
        self._error = ""
        if self._ctl_features:
            try:
                self._write_controls(dict(self._ctl_features))
            except Exception as exc:  # noqa: BLE001
                log.warning("USB camera %s: settings not restored after reconnect: %s", self._name, exc)
        log.warning("USB camera %s (%s) reconnected at index %s after %d attempt(s)", self._name,
                    self.identity.serial, index, self._attempts)
        self._attempts = 0

    def _forget_device(self) -> None:
        """Release the cached DirectShow control filter of this camera (dshow keeps one per device path)."""
        forget = getattr(dshow, "forget", None)
        if callable(forget) and self._path:
            try:
                forget(self._path)
            except Exception:
                log.debug("USB camera %s: control cache not released", self._name, exc_info=True)

    def _remember_controls(self, ctl: dict[str, Any]) -> None:
        autos = {v: k for k, v in dshow.AUTO_FEATURE.items()}     # auto switch -> the value it controls
        for k, v in ctl.items():
            self._ctl_features[k] = v
            if k in dshow.AUTO_FEATURE:                             # a manual value switches its control to manual
                self._ctl_features[dshow.AUTO_FEATURE[k]] = "Off"
            elif k in autos and str(v) == "Continuous":
                self._ctl_features.pop(autos[k], None)

    def _frame(self, image: Any, seq: int, t_ns: int) -> Frame:
        settings_hash = self._applied.settings_sha256 if self._applied else None
        h, w = image.shape[:2]
        return Frame(image=normalise_image(image.copy()), frame_id=seq, timestamp_ns=t_ns,
                     camera_serial=self.identity.serial, status=FrameStatus.NON_PRODUCTION,
                     settings_hash=settings_hash,
                     meta={"source": f"uvc:{self._name}", "device": self._name, "size": f"{w}x{h}", "defect": None})

    def grab(self, timeout_ms: int = 1000) -> Frame:
        if self._closed:
            raise RuntimeError(f"camera handle {self.identity.serial} is closed")
        t0 = time.monotonic()
        t0_ns = time.time_ns()
        deadline = t0 + max(0.1, timeout_ms / 1000.0)
        with self._cond:
            start = self._seq
            if (start - self._stream_seq0 < self.FRESH_FRAMES and not self._error
                    and t0 < self._stream_t0 + self.STARTING_WAIT_S):
                # the stream is still starting (just opened, a test picture or a reconnect): its first frames take up
                # to ~2 s, which is not a camera fault. Wait for them instead of failing the part as TIMEOUT (lane HW
                # 2026-11-25: first trigger after switching to the laptop webcam, 2.75 s). The fresh-frame rule stays.
                deadline = max(deadline, self._stream_t0 + self.STARTING_WAIT_S)
            target = start + self.FRESH_FRAMES
            while self._seq < target:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._cond.wait(left)
            if self._seq >= target and self._img is not None:
                took = (time.monotonic() - t0) * 1000.0
                self._grab_ms.append(took)
                del self._grab_ms[:-50]
                frame = self._frame(self._img, self._seq, self._img_ns)
                # proof of freshness: the frame arrived after the trigger and FRESH_FRAMES frames were skipped
                frame.meta.update(trigger_to_frame_ms=round(took, 1), fresh=self._img_ns > t0_ns,
                                  frames_waited=self._seq - start)
                return frame
            error = self._error or f"no new frame within {timeout_ms} ms"
        settings_hash = self._applied.settings_sha256 if self._applied else None
        return failed_frame(self.identity.serial, FrameStatus.TIMEOUT, f"{self._name}: {error}", frame_id=self._seq,
                            code="uvc-timeout", settings_hash=settings_hash,
                            action="Check the USB cable; close any other program that uses the camera.")

    def latest(self, max_wait_ms: int = 2000) -> Frame | None:
        """Newest frame without waiting for a new one (live view); waits only until the very first frame."""
        deadline = time.monotonic() + max_wait_ms / 1000.0
        with self._cond:
            while self._img is None and time.monotonic() < deadline:
                self._cond.wait(0.05)
            if self._img is None:
                return None
            return self._frame(self._img, self._seq, self._img_ns)

    # ------------------------------------------------------------------ settings
    def current_format(self) -> dict[str, Any]:
        with self._lock:
            return self._format_now()

    def _format_now(self) -> dict[str, Any]:
        """The capture's current mode; the caller holds self._lock."""
        fourcc = _decode("PixelFormat", self._cap.get(cv2.CAP_PROP_FOURCC))
        return {"pixel_format": fourcc, "width": int(self._cap.get(cv2.CAP_PROP_FRAME_WIDTH)),
                "height": int(self._cap.get(cv2.CAP_PROP_FRAME_HEIGHT)), "fps": float(self._cap.get(cv2.CAP_PROP_FPS))}

    def liveness(self) -> dict[str, Any]:
        """What the stream says about itself, for the camera lost / back watch (fleet/reconnect.py prefers this public
        method to reading the handle's private fields - lane OPS request 3)."""
        with self._cond:
            img_ns, error, reconnects = self._img_ns, self._error, self._reconnects
        age = round(max(0.0, time.time() - img_ns / 1e9), 2) if img_ns > 0 else None
        return {"fps": self.measured_fps(), "last_frame_age_s": age, "error": error or None,
                "reconnects": reconnects, "streaming": not self._closed,
                "control_lost": str(getattr(getattr(self, "camera", None), "control_lost", None) or "") or None}

    def measured_fps(self) -> float | None:
        with self._cond:
            arr = list(self._arrivals)
        if len(arr) < 3 or time.monotonic() - arr[-1] > 2.0:
            return None
        span = arr[-1] - arr[0]
        return round((len(arr) - 1) / span, 1) if span > 0 else None

    def timing(self) -> dict[str, Any]:
        """Trigger-to-frame statistics of the last grabs (milliseconds) and the measured stream rate."""
        with self._cond:
            g = list(self._grab_ms)
        return {"grabs": len(g), "last_ms": round(g[-1], 1) if g else None,
                "avg_ms": round(sum(g) / len(g), 1) if g else None, "max_ms": round(max(g), 1) if g else None,
                "fps": self.measured_fps(), "fresh_frames": self.FRESH_FRAMES}

    def _device_controls(self, refresh: bool = False) -> dict[str, dict[str, Any]] | None:
        """The camera's control list (cached; None when it cannot be read, so nothing is called unsupported)."""
        if self._ctl_cache is None or refresh:
            try:
                ctl = dshow.get_controls(self._path)
            except Exception:  # noqa: BLE001
                return None
            self._ctl_cache = dict(ctl) if ctl else None
        return self._ctl_cache

    def controls(self) -> dict[str, Any]:
        try:
            ctl = dshow.get_controls(self._path)
            err = ""
            if ctl:
                self._ctl_cache = dict(ctl)
        except Exception as exc:  # noqa: BLE001
            ctl, err = {}, f"{type(exc).__name__}: {exc}"
        with self._cond:
            age = (time.time_ns() - self._img_ns) / 1e6 if self._img is not None else None
            frames = self._seq
        fmt = self.current_format()
        active = next((m for m in self._modes if _same_mode(m, fmt)), None)
        caps = capabilities(ctl)
        # a fixed camera: pan / tilt / zoom are not offered at all (and single-value ranges are not adjustable)
        shown = {k: v for k, v in ctl.items() if k not in caps["fixed"]}
        return {"device": self._name, "path": self._path, "modes": self._modes, "format": fmt,
                "active_mode": active or {"pixel_format": fmt.get("pixel_format"), "width": fmt.get("width"),
                                          "height": fmt.get("height"), "fps": fmt.get("fps")},
                "best_mode": choose_mode(self._modes), "controls": shown, "capabilities": caps,
                "error": err or self._error, "frames": frames, "timing": self.timing(),
                "last_frame_age_ms": round(age, 1) if age is not None else None, "reconnects": self._reconnects}

    def _split_unsupported(self, fmt: dict[str, Any], ctl: dict[str, Any],
                           other: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
        """Features this camera does not have (a fixed camera asked for Pan/Tilt/Zoom, a fixed-focus lens asked for
        Focus, a video mode it does not offer) are not written and not counted as mismatches: they are reported as
        not supported, so a program made for another camera still runs its cycle. Only decided when the camera's
        control list (and mode list) is known; otherwise everything is written and read back as before."""
        unsupported = sorted(other)
        if fmt and self._modes:
            cur = self._format_now()
            want = {"width": fmt.get("Width", cur.get("width")), "height": fmt.get("Height", cur.get("height")),
                    "pixel_format": fmt.get("PixelFormat", cur.get("pixel_format"))}
            mode = next((m for m in self._modes if _same_mode(m, want)), None)
            if mode is None:
                unsupported += sorted(fmt)
                fmt = {}
            elif "AcquisitionFrameRate" in fmt and float(fmt["AcquisitionFrameRate"] or 0) > float(mode.get("fps") or 0) + 0.5:
                unsupported.append("AcquisitionFrameRate")
                fmt = {k: v for k, v in fmt.items() if k != "AcquisitionFrameRate"}
        known = self._device_controls() if ctl else None
        if ctl and known:
            caps = capabilities(known)
            autos = {v: k for k, v in dshow.AUTO_FEATURE.items()}
            keep: dict[str, Any] = {}
            for k, v in ctl.items():
                base = autos.get(k, k)
                c = known.get(base)
                if not c or base in caps["fixed"]:
                    unsupported.append(k)
                elif k in autos and str(v) == "Continuous" and not c.get("auto_capable"):
                    unsupported.append(k)
                else:
                    keep[k] = v
            ctl = keep
        return fmt, ctl, sorted(set(unsupported))

    def apply_profile(self, profile: CameraProfile) -> AppliedSettings:
        requested = dict(profile.features)
        fmt = {k: v for k, v in requested.items() if k in FORMAT_FEATURES}
        ctl = {k: v for k, v in requested.items() if k in CONTROL_FEATURES}
        other = {k: v for k, v in requested.items() if k not in fmt and k not in ctl}
        read_back: dict[str, Any] = {}
        mismatches: dict[str, tuple[Any, Any]] = {}
        with self._lock:
            if self._closed:
                raise RuntimeError(f"camera handle {self.identity.serial} is closed")
            fmt, ctl, unsupported = self._split_unsupported(fmt, ctl, other)
            if fmt and self._modes:
                cur = self._format_now()
                if (_same_mode(cur, {"width": fmt.get("Width", cur["width"]), "height": fmt.get("Height", cur["height"]),
                                     "pixel_format": fmt.get("PixelFormat", cur["pixel_format"])})
                        and ("AcquisitionFrameRate" not in fmt
                             or abs(float(fmt["AcquisitionFrameRate"]) - float(cur.get("fps") or 0)) <= 0.5)):
                    # already streaming in this mode: no re-open (a mode write restarts the stream, ~1-2 s)
                    for k in fmt:
                        read_back[k] = {"Width": cur["width"], "Height": cur["height"], "PixelFormat": cur["pixel_format"],
                                        "AcquisitionFrameRate": cur.get("fps")}[k]
                    self._format_features.update(fmt)
                    fmt = {}
            if fmt:
                self._stop_reader()
                try:
                    applied = apply_uvc_profile(self._cap, fmt)
                finally:
                    self._start_reader()
                read_back.update(applied.read_back)
                mismatches.update(applied.mismatches)
                self._format_features.update(fmt)
            if ctl:
                self._remember_controls(ctl)
                try:
                    controls = self._write_controls(ctl)
                except Exception as exc:  # noqa: BLE001 - report every requested control as not applied
                    controls = {}
                    log_error = f"{type(exc).__name__}: {exc}"
                    for k, v in ctl.items():
                        mismatches[k] = (v, None)
                        read_back[k] = None
                    read_back["_error"] = log_error
                feats = dshow.features_from_controls(controls)
                for k, v in ctl.items():
                    actual = feats.get(k)
                    read_back.setdefault(k, actual)
                    if not _control_matches(k, v, actual, controls):
                        mismatches[k] = (v, actual)
        for k in unsupported:
            read_back[k] = "not supported"
        if unsupported:
            read_back["_unsupported"] = list(unsupported)
        for k, v in requested.items():
            if k not in read_back and k not in fmt and k not in ctl:
                read_back[k] = None
                mismatches[k] = (v, None)
        self._applied = AppliedSettings(requested=copy.deepcopy(requested), read_back=read_back,
                                        mismatches=mismatches, settings_sha256=settings_digest(read_back))
        return self._applied

    # ------------------------------------------------------------------ the station's imaging check (lane PIN)
    @property
    def reconnects(self) -> int:
        """How often this handle reopened the camera inside the driver (unplug / replug, another program let go):
        each one makes the camera's settings unknown to the station."""
        return int(self._reconnects)

    def imaging_readback(self) -> dict[str, Any] | None:
        """The camera's controls now, for the station's check before every inspection: one read through the reused
        DirectShow device (lane DSHOW, ~3-10 ms), nothing written, the stream and the settings hash untouched.
        {"features": SFNC-style values, "controls": the raw control list}; None when nothing can be read."""
        if self._closed:
            return None
        try:
            ctl = dshow.get_controls(self._path)
        except Exception:  # noqa: BLE001 - cannot tell: nothing is judged changed
            return None
        if not ctl:
            return None
        return {"features": dshow.features_from_controls(ctl), "controls": ctl, "reconnects": int(self._reconnects)}

    def restore_controls(self, features: Mapping[str, Any]) -> AppliedSettings:
        """Write back settings someone else changed on the camera (lane PIN) without replacing the profile this handle
        last applied: frames keep the settings hash of the program's own settings, exactly as when they were written.
        Same DirectShow write order as apply_profile (auto mode before its value, WB temperature after BalanceWhiteAuto
        Off). Returns the read-back and the mismatches of these keys only."""
        requested = dict(features)
        ctl = {k: v for k, v in requested.items() if k in CONTROL_FEATURES}
        mismatches: dict[str, tuple[Any, Any]] = {}
        with self._lock:
            if self._closed:
                raise RuntimeError(f"camera handle {self.identity.serial} is closed")
            if ctl:
                self._remember_controls(ctl)
                controls = self._write_controls(ctl)
            else:
                controls = dshow.get_controls(self._path) or {}
            feats = dshow.features_from_controls(controls)
            read_back = {k: feats.get(k) for k in requested}
            for k, v in requested.items():
                if k not in ctl or not _control_matches(k, v, feats.get(k), controls):
                    mismatches[k] = (v, feats.get(k))
            applied = self._applied
            if applied is not None:
                rb = dict(applied.read_back)
                touched = [k for k in ctl if k in rb and k in feats]
                for k in touched:
                    rb[k] = feats[k]
                if touched:
                    self._applied = AppliedSettings(requested=applied.requested, read_back=rb,
                                                    mismatches=applied.mismatches, settings_sha256=settings_digest(rb))
        return AppliedSettings(requested=requested, read_back=read_back, mismatches=mismatches,
                               settings_sha256=settings_digest(read_back))

    # ------------------------------------------------------------------ a picture made WITH the settings (lane PIN2)
    def _write_controls(self, ctl: Mapping[str, Any]) -> dict[str, Any]:
        """dshow.set_controls, noting a write that changed the picture (settle_imaging waits for it)."""
        pop = getattr(dshow, "pop_before", None)
        if callable(pop):
            pop(self._path)                          # an older snapshot (another caller) is not this write's
        t0_ns = time.time_ns()
        controls = dshow.set_controls(self._path, dict(ctl))
        before = pop(self._path) if callable(pop) else None
        try:
            self._note_write(t0_ns, time.time_ns(), dict(ctl), before, controls)
        except Exception:  # noqa: BLE001 - never fails a write; the read-back checks still run
            log.debug("USB camera %s: settings write not noted", self._name, exc_info=True)
        return controls

    def _note_write(self, t0_ns: int, t1_ns: int, ctl: dict[str, Any], before: dict[str, Any] | None,
                    after: dict[str, Any] | None) -> None:
        keys = [k for k in ctl if k in SETTLE_KEYS]
        if not keys:
            return
        old = dshow.features_from_controls(before) if before else None
        new = dshow.features_from_controls(after) if after else {}
        # a control the camera does not have is not written (dshow ignores it): not a change
        changed = {k: (old.get(k) if old else None, new.get(k, ctl[k])) for k in keys
                   if old is None or (k in old and not _control_matches(k, ctl[k], old.get(k), before or {}))}
        if not changed:
            return                                   # the camera had these values already: nothing to wait for
        with self._cond:
            pend = self._pending
            if pend is None:
                prior = [lv for ts, lv in self._levels if ts <= t0_ns]
                pend = self._pending = {"t0_ns": t0_ns, "level_before": prior[-1] if prior else None, "changes": {},
                                        "exposure_before": None, "spans": {},
                                        "auto_before": {a: (old or {}).get(a) for a in _DIR_AUTOS},
                                        "thumb_before": next((th for ts, th in reversed(self._thumbs)
                                                              if ts <= t0_ns), None)}
            if "ExposureTime" in changed and "ExposureTime" not in pend["changes"] and old \
                    and str(old.get("ExposureAuto", "Off")) == "Off" and old.get("ExposureTime"):
                pend["exposure_before"] = float(old["ExposureTime"])     # the exposure the old frames were made with
            for k, (was, now) in changed.items():
                prev = pend["changes"].get(k)
                pend["changes"][k] = [prev[0] if prev else was, now, prev[2] if prev else t0_ns]
            pend["t_ns"] = t1_ns
            auto = str(new.get("ExposureAuto", ctl.get("ExposureAuto", "Off"))) != "Off"
            exp = new.get("ExposureTime", ctl.get("ExposureTime"))
            pend["exposure_us"] = float(exp) if exp is not None else pend.get("exposure_us")
            pend["exposure_manual"] = not auto
            pend["expect"] = True        # ask for the move a new exposure makes (settle_imaging decides if it can)
            for k in changed:            # lane PIN3: the control's range (a gain / brightness / WB step is judged by it)
                c = (before or {}).get(k) or (after or {}).get(k) or {}
                try:
                    span = float(c.get("max")) - float(c.get("min"))
                except (TypeError, ValueError):
                    span = 0.0
                if span > 0:
                    pend["spans"][k] = span
            was_auto = pend.get("auto_after") or {}
            pend["auto_after"] = {a: new.get(a, ctl.get(a, was_auto.get(a))) for a in _DIR_AUTOS}

    def settle_imaging(self, budget_s: float = SETTLE_BUDGET_S) -> dict[str, Any] | None:
        """After a write that changed the picture: wait until the frames are made with it. None when nothing was
        written since the last settled picture (no wait at all). Otherwise {"settled", "waited_ms", "frames",
        "levels", "level_before", "changes": {key: [before, after, write time_ns]}, "why", "settled_ns", "checked"};
        not settled within budget_s (longer only while the stream itself is still starting) -> settled False with the
        reason. settled_ns: arrival time of the first frame of the settled pair - frames from then on are made with
        the new settings (lane PIN3: an aimed shot takes a newer picture when the one it holds is older).

        Lane PIN3: besides exposure (PIN2), a gain or brightness change of at least DIRECTION_STEP of the control's range
        must move the picture level its way (with the exposure manual), and a white-balance change the red / blue
        balance (warmer with a higher temperature, automatic white balance off); changes that pull the level opposite
        ways are judged for steadiness only."""
        with self._cond:
            pend = self._pending
        if pend is None:
            return None
        t0 = time.monotonic()
        fps = self.measured_fps() or 30.0
        period_ns = int(1e9 / max(1.0, float(fps)))
        not_before = int(pend["t_ns"]) + int(float(pend.get("exposure_us") or 0.0) * 1000.0) + 2 * period_ns
        deadline = t0 + float(budget_s)
        since = int(pend["t0_ns"]) - 500_000_000
        ref: float | None = None
        what = ""
        tint_expect: float | None = None
        tint_ref: float | None = None
        fresh: list[tuple[int, float]] = []
        tints: dict[int, float] = {}
        with self._cond:
            if self._seq - self._stream_seq0 < self.FRESH_FRAMES and t0 < self._stream_t0 + self.STARTING_WAIT_S:
                deadline = max(deadline, self._stream_t0 + self.STARTING_WAIT_S)   # a stream (re)starting: grab's rule
            while True:
                fresh = [(ts, lv) for ts, lv in self._levels if ts >= not_before]
                tints = dict(self._tints)
                expect = tint_expect = None
                moving, applied_ns, why_ev = False, None, ""
                if pend.get("expect"):
                    # the old picture: the darkest (brighter expected) or brightest frame from just before the write
                    # on, without the two being judged - an outside change that reached the frames only after the
                    # station's write is seen too
                    around = [(ts, lv) for ts, lv in self._levels if ts >= since and lv == lv][:-2]
                    expect, ref, what = _level_expectation(pend, [lv for _, lv in around], self._level_max)
                    if ref is None:
                        ref = pend.get("level_before")
                    tint_expect, tint_ref = _tint_expectation(pend, [tints.get(ts) for ts, _ in around], ref)
                    if (expect is not None or tint_expect is not None) and _scene_moved(
                            pend.get("thumb_before"), [th for ts, th in self._thumbs if ts >= since]):
                        # lane PIN3: the view moved meanwhile (an aimed shot, the return home) - the level before is
                        # another picture. The camera must be seen applying it: two frames of one view, the later
                        # one moved the way the write moves it (the PTZ head starts ~0.85 s after the command, the
                        # imaging write shows within a few frames); the frames judged come after that one
                        moving = True
                        seq = self._frames_since(int(pend["t_ns"]) - 3 * period_ns, tints)
                        applied_ns, why_ev = _evidence(pend, seq, int(pend["t_ns"]), self._level_max)
                if moving and applied_ns is None:
                    ok, why = False, why_ev
                elif moving:
                    fresh = [(ts, lv) for ts, lv in fresh if ts >= applied_ns]
                    ok, why = _settled([lv for _, lv in fresh], None, None)
                else:
                    ok, why = _settled([lv for _, lv in fresh], expect, ref, what=what or "exposure",
                                       tints=[tints.get(ts) for ts, _ in fresh], tint_expect=tint_expect,
                                       tint_ref=tint_ref)
                left = deadline - time.monotonic()
                if ok or left <= 0 or self._closed:
                    break
                self._cond.wait(min(left, 0.25))
            if ok and self._pending is pend:
                self._pending = None
            elif not ok:
                pend["expect"] = None      # the next trigger asks only for steady frames (never stuck on a guess)
        checked = [w for w in (what.split(" and ") if what and what != "conflict" else [])]
        if moving:
            checked.append("view moved")
        if tint_expect is not None:
            checked.append("white balance")
        last_tint = tints.get(fresh[-1][0]) if fresh else None
        return {"settled": ok, "waited_ms": round((time.monotonic() - t0) * 1000.0, 1), "frames": len(fresh),
                "levels": [round(v, 1) for _, v in fresh[-4:]],
                "level_before": round(ref if ref is not None else (pend.get("level_before") or 0.0), 1),
                "changes": {k: list(v) for k, v in pend["changes"].items()}, "why": why,
                "exposure_us": pend.get("exposure_us"),
                "settled_ns": int(fresh[-2][0]) if ok and len(fresh) >= 2 else None, "checked": checked,
                "tint": round(last_tint, 3) if last_tint is not None and last_tint == last_tint else None,
                "tint_before": round(tint_ref, 3) if tint_ref is not None else None}

    def resettle_imaging(self, budget_s: float = SETTLE_BUDGET_S,
                         guard: Callable[[], Any] | None = None) -> dict[str, Any] | None:
        """Lane PIN3: one more try after settle_imaging gave up, before the station calls the picture NOT EVALUATED.

        An outside write and the station's write within one frame of each other: either the outside write came just
        after the station's (the camera has the outside value again: writing the station's values back is a real
        change, waited for with the full rules), or no frame ever showed the outside value (the picture was right
        all along, but nothing moved the way the rules ask). Then the camera must prove it applies the settings: the
        values it had before are written (RETRY_LEG_S for the picture to move that way, never judged), the station's
        values again (the picture must move back), and the frames after that are the ones judged. A camera that
        shows neither (it never applies them) stays not settled. guard: a context manager around each write (the
        fleet's per-camera lock). None when nothing is waiting to be settled or nothing is known to write."""
        with self._cond:
            pend = self._pending
        if pend is None or self._closed:
            return None
        t0 = time.monotonic()
        changes = {k: list(v) for k, v in pend["changes"].items()}
        want = self._station_values(changes)
        if not want:
            return None
        with self._cond:
            if self._pending is pend:
                self._pending = None          # the failed wait is over: what follows is measured afresh
        self._rewrite(want, guard)
        with self._cond:
            again = self._pending
        if again is not None:
            got = self.settle_imaging(budget_s)
            how = "written again (the camera had other values)"
        else:
            before = self._before_values(changes)
            how = "the camera had the values: its previous ones and these written again"
            if not before:
                got = {"settled": False, "why": "the camera already had the new values and nothing showed them"}
            else:
                self._rewrite(before, guard)
                leg = self.settle_imaging(min(RETRY_LEG_S, float(budget_s)))
                self._rewrite(want, guard)                      # always back to the station's values
                if not isinstance(leg, dict) or not leg.get("settled"):
                    why = leg.get("why") if isinstance(leg, dict) else "the camera took no write"
                    with self._cond:                           # the picture is not proven: keep the wait pending
                        if self._pending is None:
                            self._pending = {**pend, "expect": None}
                    got = {"settled": False, "why": f"it did not show its previous settings either ({why})"}
                else:
                    got = self.settle_imaging(min(RETRY_LEG_S, float(budget_s))) or {
                        "settled": False, "why": "the camera did not take the values written back"}
        out = dict(got or {"settled": False, "why": "nothing to wait for"})
        out.update(changes=changes, retry=how, waited_ms=round((time.monotonic() - t0) * 1000.0, 1))
        return out

    def _frames_since(self, t_ns: int, tints: Mapping[int, float]) -> list[tuple[int, float, Any, Any]]:
        """(arrival time_ns, level, log2 red / blue, thumbnail) of the frames since t_ns (caller holds _cond)."""
        thumbs = dict(self._thumbs)
        return [(ts, lv, tints.get(ts), thumbs.get(ts)) for ts, lv in self._levels if ts >= t_ns and lv == lv]

    def _station_values(self, changes: Mapping[str, Any]) -> dict[str, Any]:
        """The values the station last wrote for these keys (and their automatic modes), as it remembers them."""
        autos = {v: k for k, v in dshow.AUTO_FEATURE.items()}
        keys = set(changes)
        for k in list(keys):
            if k in dshow.AUTO_FEATURE:
                keys.add(dshow.AUTO_FEATURE[k])
            if k in autos:
                keys.add(autos[k])
        return {k: self._ctl_features[k] for k in sorted(keys) if k in self._ctl_features}

    @staticmethod
    def _before_values(changes: Mapping[str, Any]) -> dict[str, Any]:
        """The values the camera had before the station's write (a manual value under an automatic mode is left out:
        writing it would switch the mode off)."""
        before = {k: v[0] for k, v in changes.items() if v and v[0] is not None and k in CONTROL_FEATURES}
        for manual, auto in dshow.AUTO_FEATURE.items():
            if str(before.get(auto)) == "Continuous":
                before.pop(manual, None)
        return before

    def _rewrite(self, values: Mapping[str, Any], guard: Callable[[], Any] | None) -> None:
        with (guard() if guard is not None else contextlib.nullcontext()):
            with self._lock:
                if self._closed:
                    raise RuntimeError(f"camera handle {self.identity.serial} is closed")
                self._write_controls(dict(values))

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._stop_reader()
        try:
            self._cap.release()
        except Exception:  # noqa: BLE001
            pass
        self._forget_device()


def _level(image: Any) -> float:
    """Mean level of a frame from about 10 000 sampled pixels (~30 us for 1920x1080)."""
    try:
        h, w = image.shape[:2]
        step = max(1, int(math.sqrt(h * w / 10000.0)))
        return float(image[::step, ::step].mean())
    except Exception:  # noqa: BLE001 - an odd frame: no level, never a reader failure
        return float("nan")


def _frame_stats(image: Any) -> tuple[float, float, Any]:
    """Mean level, log2(red / blue) and a 32x18 grey thumbnail of a frame from about 10 000 sampled pixels (lane
    PIN3; ~0.1 ms for 1920x1080). The colour balance is NaN for a grey picture."""
    try:
        h, w = image.shape[:2]
        step = max(1, int(math.sqrt(h * w / 10000.0)))
        s = image[::step, ::step]
        level = float(s.mean())
        tint = float("nan")
        grey = s
        if s.ndim == 3 and s.shape[2] >= 3:
            b, r = float(s[..., 0].mean()), float(s[..., 2].mean())
            tint = math.log2((r + 1.0) / (b + 1.0))
            grey = s.mean(axis=2)
        elif s.ndim == 3:
            grey = s[..., 0]
        thumb = cv2.resize(np.asarray(grey, dtype=np.float32), (32, 18), interpolation=cv2.INTER_AREA)
        return level, tint, thumb
    except Exception:  # noqa: BLE001 - an odd frame: no level, never a reader failure
        return float("nan"), float("nan"), None


def _corr(a: Any, b: Any) -> float:
    """Correlation of two thumbnails; 1.0 when either has no structure (flat, or unknown: cannot tell)."""
    if a is None or b is None:
        return 1.0
    sa, sb = float(a.std()), float(b.std())
    if sa < 0.5 or sb < 0.5:
        return 1.0
    return float(((a - a.mean()) * (b - b.mean())).mean()) / (sa * sb)


def _same_scene(a: Any, b: Any) -> bool:
    """Two thumbnails show the same view (a level or colour change only): correlation >= SAME_SCENE_CORR."""
    return _corr(a, b) >= SAME_SCENE_CORR


def _coarse(t: Any) -> Any:
    return None if t is None else cv2.resize(t, (8, 5), interpolation=cv2.INTER_AREA)


def _scene_moved(before: Any, thumbs: list[Any]) -> bool:
    """The view changed since the write's frames before it (an aimed move, the return home)."""
    if not thumbs:
        return False
    if not _same_scene(before, thumbs[-1]):
        return True
    return any(not _same_scene(a, b) for a, b in zip(thumbs, thumbs[1:]))


def _evidence(pend: Mapping[str, Any], seq: list[tuple[int, float, Any, Any]], t_ns: int,
              level_max: float) -> tuple[int | None, str]:
    """While the view moved: the arrival time of the first frame seen applying the write - a frame arriving after the
    write that, against one of the three frames before it showing the same view, moved the level (and the red / blue
    balance for a white-balance change) the way the write moves it. (None, why) until seen."""
    level_at = tint_at = None
    level_needed = tint_needed = False
    what = ""
    for j in range(1, len(seq)):
        tj, lj, cj, hj = seq[j]
        if tj < t_ns:
            continue
        for i in range(max(0, j - 3), j):
            ti, li, ci, hi = seq[i]
            if not li:
                continue
            same = _same_scene(hi, hj)
            e, _, w = _level_expectation(pend, [li], level_max)
            if e is not None:
                level_needed, what = True, w
                moved = math.log2(max(lj, 1e-6) / li)
                clear = same or (_corr(_coarse(hi), _coarse(hj)) >= CLEAR_JUMP_CORR and abs(moved) >= 2.0 * abs(e))
                if level_at is None and clear and ((e > 0 and moved >= e) or (e < 0 and moved <= e)):
                    level_at = tj
            if not same:
                continue
            te, _ = _tint_expectation(pend, [ci], li)
            if te is not None and cj is not None and cj == cj:
                tint_needed = True
                if tint_at is None and ((te > 0 and cj - ci >= te) or (te < 0 and cj - ci <= te)):
                    tint_at = tj
    if (level_needed and level_at is None) or (tint_needed and tint_at is None) or not (level_needed or tint_needed):
        names = [n for n, need in ((what or "exposure", level_needed), ("white balance", tint_needed)) if need]
        return None, ("the view moved and no picture was seen taking the new " + (" and ".join(names) or "settings")
                      + " yet")
    return max(t for t in (level_at, tint_at) if t is not None), ""


def _step(pend: Mapping[str, Any], key: str) -> int:
    """+1 / -1 when the pending write moved this control by at least DIRECTION_STEP of its range, else 0."""
    ch = (pend.get("changes") or {}).get(key)
    span = (pend.get("spans") or {}).get(key)
    if not ch or not span:
        return 0
    try:
        d = float(ch[1]) - float(ch[0])
    except (TypeError, ValueError):
        return 0
    if abs(d) < DIRECTION_STEP * float(span):
        return 0
    return 1 if d > 0 else -1


def _manual(pend: Mapping[str, Any], auto_key: str) -> bool:
    """The automatic mode was off before and after the write (or the camera has none)."""
    a, b = pend.get("auto_after") or {}, pend.get("auto_before") or {}
    return str(a.get(auto_key) or "Off") != "Continuous" and str(b.get(auto_key) or "Off") != "Continuous"


def _nudge(ref: float | None, sign: int, level_max: float) -> float | None:
    """The least log2 level move asked for a gain / brightness change (no known factor): LEVEL_NUDGE, at least one
    grey level, None when the picture has no room left that way."""
    if not ref or ref != ref:
        return None
    if sign > 0:
        room = math.log2(0.98 * level_max / max(ref, 1e-6))
        need = max(LEVEL_NUDGE, math.log2((ref + 1.0) / max(ref, 1e-6)))
    else:
        room = math.log2(max(ref, 1e-6) / max(0.02 * level_max, 1.0))
        need = max(LEVEL_NUDGE, math.log2(max(ref, 1e-6) / max(ref - 1.0, 1e-6)))
    if room < 2.0 * need:
        return None
    return need if sign > 0 else -need


def _level_expectation(pend: Mapping[str, Any], around: list[float],
                       level_max: float) -> tuple[float | None, float | None, str]:
    """(least signed log2 level move, the old picture's level it is measured from, what moves it) for the pending
    write: exposure by its known factor (PIN2), gain and brightness by their sign (lane PIN3). Changes pulling the
    level opposite ways: (None, None, "conflict") - steadiness only."""
    signs: dict[str, int] = {}
    exp_before = pend.get("exposure_before")
    exp_after = pend.get("exposure_us") if pend.get("exposure_manual") else None
    if exp_before and exp_after:
        f = math.log2(float(exp_after) / float(exp_before))
        if abs(f) >= 0.9:
            signs["exposure"] = 1 if f > 0 else -1
    if pend.get("exposure_manual"):        # an automatic exposure takes a gain / brightness step back
        for key, name in (("Gain", "gain"), ("Brightness", "brightness")):
            s = _step(pend, key)
            if s and (key != "Gain" or _manual(pend, "GainAuto")):
                signs[name] = s
    if not signs:
        return None, None, ""
    if len(set(signs.values())) > 1:
        return None, None, "conflict"
    sign = next(iter(signs.values()))
    ref = (min(around) if sign > 0 else max(around)) if around else pend.get("level_before")
    if "exposure" in signs:
        expect = _expected_move(ref, exp_before, exp_after, level_max)
    else:
        expect = _nudge(ref, sign, level_max)
    return expect, ref, " and ".join(signs)


def _tint_expectation(pend: Mapping[str, Any], around: list[float | None],
                      level: float | None) -> tuple[float | None, float | None]:
    """(least signed log2(red / blue) move, the old picture's balance) for a white-balance change of at least
    DIRECTION_STEP of its range with automatic white balance off before and after; None for a grey or dark picture."""
    s = _step(pend, "WhiteBalanceTemperature")
    if not s or not _manual(pend, "BalanceWhiteAuto") or not level or level != level or level < 8.0:
        return None, None
    vals = [t for t in around if t is not None and t == t]
    if not vals:
        return None, None
    warmer = s if WB_WARMER_WITH_HIGHER_K else -s
    return (TINT_NUDGE if warmer > 0 else -TINT_NUDGE), (min(vals) if warmer > 0 else max(vals))


def _expected_move(level_before: float | None, exp_before: float | None, exp_after: float | None,
                   level_max: float) -> float | None:
    """The least log2 change of the picture level a new exposure must show (signed), or None when it cannot be told:
    no level or exposure before, an automatic exposure, less than one step, or a picture already clipped that way.
    A picture follows exposure roughly as exposure^0.45 (gamma); 0.15 x the exposure step is asked, and at most half
    of the room left before clipping."""
    if not level_before or not exp_before or not exp_after or level_before != level_before:
        return None
    f = math.log2(float(exp_after) / float(exp_before))
    if abs(f) < 0.9:
        return None
    if f > 0:                                    # brighter: room left below clipping
        room = math.log2(0.98 * level_max / max(level_before, 1e-6))
    else:                                        # darker: room left above black
        room = math.log2(max(level_before, 1e-6) / max(0.02 * level_max, 1.0))
    if room < 0.3:
        return None
    need = min(0.15 * abs(f), 0.5 * room)
    return need if f > 0 else -need


def _settled(levels: list[float], expect: float | None, level_before: float | None, *, what: str = "exposure",
             tints: list[float | None] | None = None, tint_expect: float | None = None,
             tint_ref: float | None = None) -> tuple[bool, str]:
    """Two frames in a row within SETTLE_TOLERANCE (at least 1 level apart allowed), moved as expected (level, and
    the red / blue balance for a white-balance change: lane PIN3)."""
    if len(levels) < 2:
        return False, "no picture made after the write yet"
    a, b = levels[-2], levels[-1]
    if a != a or b != b:
        return False, "picture level unknown"
    if abs(a - b) > max(1.0, SETTLE_TOLERANCE * max(a, b)):
        return False, f"brightness still changing ({a:.0f} -> {b:.0f})"
    if expect is not None and level_before:
        moved = math.log2(max(b, 1e-6) / float(level_before))
        if (expect > 0 and moved < expect) or (expect < 0 and moved > expect):
            return False, (f"brightness {b:.0f} has not moved from {float(level_before):.0f} the way the new "
                           f"{what} moves it")
    if tint_expect is not None and tint_ref is not None:
        t = tints[-1] if tints else None
        if t is None or t != t:
            return False, "colour balance unknown"
        moved = t - float(tint_ref)
        if (tint_expect > 0 and moved < tint_expect) or (tint_expect < 0 and moved > tint_expect):
            way = "warmer" if tint_expect > 0 else "cooler"
            return False, (f"the colour has not turned {way} the way the new white balance turns it (red/blue "
                           f"{2 ** t:.3f}, before {2 ** float(tint_ref):.3f})")
    return True, ""


def _control_matches(name: str, requested: Any, actual: Any, controls: dict[str, Any]) -> bool:
    """A control read back equals the value asked for (auto modes exactly, ExposureTime by its log2 step, else
    within half a step). Public as control_matches (lane PIN: the station's per-trigger imaging check)."""
    if actual is None:
        return False
    if name in ("ExposureAuto", "BalanceWhiteAuto", "FocusAuto", "GainAuto"):
        return str(actual) == str(requested)
    if name == "ExposureTime":
        try:
            return abs(math.log2(float(actual) / 1e6) - round(math.log2(float(requested) / 1e6))) < 0.5
        except (TypeError, ValueError):
            return False
    step = (controls.get(name) or {}).get("step", 1) or 1
    try:
        return abs(float(actual) - float(requested)) <= max(0.5, step / 2.0)
    except (TypeError, ValueError):
        return False


control_matches = _control_matches


class UVCDriver:
    """USB cameras: DirectShow enumeration by name and device path (fallback: index probing). WEAK identity."""

    driver_id = "uvc"

    def __init__(self, *, indices: Iterable[int] = range(6), budget_s: float = DISCOVERY_BUDGET_S,
                 capture_factory: Callable[[int], Any] | None = None, use_dshow: bool | None = None) -> None:
        self._indices = tuple(indices)
        self._budget = float(budget_s)
        self._factory = capture_factory or _dshow_capture
        self._dshow = (capture_factory is None and dshow.available()) if use_dshow is None else bool(use_dshow)
        self._probe = TimedCall("uvc-probe")
        self._lock = threading.Lock()
        self._index_of: dict[str, int] = {}
        self._devices: dict[str, dict[str, Any]] = {}
        self._preferred: dict[str, dict[str, Any]] = {}      # serial -> video mode chosen on the Cameras page
        self._quick = TimedCall("uvc-quick")
        self._mode_cache: dict[str, list[dict[str, Any]]] = {}   # device path (lower) -> modes, read once per plug-in
        self._dshow_ok = False                                  # the DirectShow list has worked in this process
        self.last_look: dict[str, Any] = {}                     # how the last look went (fleet / Find cameras)

    def set_preferred_mode(self, serial: str, mode: Mapping[str, Any] | None) -> None:
        """Remember the video mode to open this camera with (None: back to the best useful mode)."""
        with self._lock:
            if mode:
                self._preferred[serial] = {k: mode[k] for k in ("pixel_format", "width", "height", "fps") if k in mode}
            else:
                self._preferred.pop(serial, None)

    def preferred_mode(self, serial: str) -> dict[str, Any] | None:
        with self._lock:
            pref = self._preferred.get(serial)
            return dict(pref) if pref else None

    def signature(self) -> tuple[str, ...] | None:
        """Device paths of the USB cameras connected right now: names only, no modes, no stream (~5-50 ms). Used
        to notice a camera being plugged in or out; None when it cannot be told (then the caller runs discovery)."""
        if not uvc_enabled():
            return ()
        if not self._dshow:
            return None
        try:
            devices = self._quick.run(lambda: dshow.list_devices(modes=False, controls=False), self._budget)
        except Exception:  # noqa: BLE001 - timeout or COM trouble: let the caller run a full discovery
            return None
        return tuple(sorted(str(d.get("path", "")).lower() for d in devices))

    def info(self) -> DriverInfo:
        how = ("DirectShow device enumerator: names, device paths, modes and control ranges"
               if self._dshow else "OpenCV DirectShow index probing")
        notes = (f"{how}. Identity = hash of the device path (USB port): WEAK, development and trials only; frames "
                 "are NON_PRODUCTION (accepted in Test mode, refused in Production mode).")
        if not uvc_enabled():
            notes += " Discovery disabled by CLCV_UVC=0."
        return DriverInfo(driver_id=self.driver_id, label="USB cameras (UVC)", installed=True,
                          ready=uvc_enabled(), version=f"OpenCV {cv2.__version__}", notes=notes, production=False)

    def discover(self) -> list[CameraInfo]:
        if not uvc_enabled():
            return []
        if self._dshow:
            return self._discover_dshow()
        found: list[CameraInfo] = []
        stop = threading.Event()

        def probe_all() -> list[CameraInfo]:
            for index in self._indices:
                if stop.is_set():
                    break
                info = self._probe_index(index)
                if info is not None:
                    found.append(info)
            return list(found)

        try:
            result = self._probe.run(probe_all, self._budget)
        except TimeoutError:
            stop.set()
            result = list(found)
        with self._lock:
            self._index_of.update({c.identity.serial: int(c.details["index"]) for c in result})
        return result

    def _list_dshow(self) -> list[dict[str, Any]]:
        """The USB cameras connected now, from DirectShow. Never an empty list by mistake: a look that does not finish
        raises (the fleet then keeps the cameras as they were - a failed look, not an unplug).

        Lane CAMFIX (live station 2026-11-26 02:18): this list used to give [] when it ran out of its 3 s, and Find
        cameras then marked every USB camera unplugged, the bound, streaming main camera too (NOT READY 2001). It ran
        out of time because reading every camera's modes slows from ~150 ms to 3-8 s when other Python threads of the
        station keep the interpreter busy (dshow.list_devices). Now the names and device paths come first (~10-300 ms
        even then); modes are read once per plugged-in device and kept (they do not change while it stays plugged in);
        when the mode reading runs late the look still answers with the names and the modes read before, and the late
        reading fills the cache for the next look. A look that cannot even list the names raises TimeoutError."""
        t0 = time.monotonic()
        names: list[dict[str, Any]] = []
        fn = dshow.list_devices
        staged = _accepts(fn, "need_modes") and _accepts(fn, "names_out")

        def need(dev: dict[str, Any]) -> bool:
            with self._lock:
                return str(dev.get("path") or "").lower() not in self._mode_cache

        def work() -> list[dict[str, Any]]:
            devs = (fn(modes=True, controls=False, need_modes=need, names_out=names) if staged
                    else fn(modes=True, controls=False))
            self._remember_modes(devs, complete=True)
            return devs

        how = "full"
        if self._probe.busy:
            # an earlier look is still reading modes (busy PC): answer from the quick name list instead of waiting
            devices, how = self._quick_list(), "names (an earlier look was still reading the camera modes)"
        else:
            try:
                devices = self._probe.run(work, self._budget)
            except TimeoutError:
                if not names:
                    devices, how = self._quick_list(), "names (the full look ran out of time)"
                else:
                    devices, how = [dict(d) for d in names], "names (the camera modes were still being read)"
        devices = self._with_cached_modes(devices)
        self._dshow_ok = True
        self.last_look = {"ok": True, "how": how, "count": len(devices), "ms": round((time.monotonic() - t0) * 1e3, 1)}
        if how != "full":
            log.info("USB look answered from %s in %.0f ms (%d camera(s))", how, self.last_look["ms"], len(devices))
        return devices

    def _quick_list(self) -> list[dict[str, Any]]:
        """Names and device paths only (no filter is bound), under its own time limit; TimeoutError when even that
        does not answer - the caller's look has then failed."""
        try:
            return self._quick.run(lambda: dshow.list_devices(modes=False, controls=False), self._budget)
        except TimeoutError as exc:
            self.last_look = {"ok": False, "how": "none", "error": str(exc)}
            raise TimeoutError(f"the USB camera list did not answer within {self._budget:.1f} s (busy PC); the cameras "
                               "are kept as they were") from exc

    def _remember_modes(self, devices: list[dict[str, Any]], *, complete: bool) -> None:
        """Keep the modes read for each device path; a complete list also forgets the paths that are gone (a camera
        plugged in again is read again)."""
        with self._lock:
            for dev in devices:
                key = str(dev.get("path") or "").lower()
                if dev.get("modes"):
                    self._mode_cache[key] = [dict(m) for m in dev["modes"]]
            if complete:
                present = {str(d.get("path") or "").lower() for d in devices}
                for key in [k for k in self._mode_cache if k not in present]:
                    del self._mode_cache[key]

    def _with_cached_modes(self, devices: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        with self._lock:
            for dev in devices:
                dev = dict(dev)
                if not dev.get("modes"):
                    cached = self._mode_cache.get(str(dev.get("path") or "").lower())
                    if cached:
                        dev["modes"] = [dict(m) for m in cached]
                out.append(dev)
        return out

    def _discover_dshow(self) -> list[CameraInfo]:
        try:
            devices = self._list_dshow()
        except TimeoutError:
            raise                        # a failed look: the fleet keeps every camera as it was
        except Exception as exc:  # noqa: BLE001
            if self._dshow_ok:
                # DirectShow worked before in this process: a passing COM error is a failed look, not a reason to
                # switch to index probing for good (that names the cameras differently: every bound USB camera would
                # look unplugged until the station restarts)
                self.last_look = {"ok": False, "how": "none", "error": f"{type(exc).__name__}: {exc}"}
                raise RuntimeError(f"the USB camera list failed ({type(exc).__name__}: {exc}); the cameras are kept "
                                   "as they were") from exc
            self._dshow = False          # enumeration never worked here: fall back to probing indices
            return self.discover()
        out: list[CameraInfo] = []
        with self._lock:
            for dev in devices:
                serial = serial_for_path(dev["path"])
                self._devices[serial] = dev
                self._index_of[serial] = int(dev["index"])
                modes = dev.get("modes") or []
                best = modes[0] if modes else {}
                useful = choose_mode(modes)
                chosen = choose_mode(modes, self._preferred.get(serial))
                ident = CameraIdentity(serial=serial, vendor=dev["vendor"], model=dev["name"], driver_id="uvc",
                                       interface=dev["path"], strength=IdentityStrength.WEAK, production_allowed=False)
                out.append(CameraInfo(identity=ident, reachable=True, status="weak-identity", details={
                    "name": dev["name"], "index": dev["index"], "path": dev["path"], "vid": dev.get("vid"),
                    "pid": dev.get("pid"), "modes": [f"{m['pixel_format']} {m['width']}x{m['height']} @ {m['fps']:g} fps"
                                                     for m in modes],
                    "mode_list": [dict(m) for m in modes], "best_mode": useful, "open_mode": chosen,
                    "best_mode_text": mode_text(useful), "builtin": looks_builtin(dev["name"]),
                    "max_resolution": f"{best.get('width')}x{best.get('height')}" if best else None,
                    "megapixels": round(best["width"] * best["height"] / 1e6, 2) if best else None}))
        return out

    def open(self, serial: str) -> Any:
        if self._dshow:
            return self._open_dshow(serial)
        with self._lock:
            index = self._index_of.get(serial)
        if index is None:
            self.discover()
            with self._lock:
                index = self._index_of.get(serial)
        if index is None:
            raise CameraNotFoundError(f"UVC camera {serial} not found")
        capture = self._factory(index)
        try:
            identity = _identify(capture, index) if capture.isOpened() else None
            if identity is None or identity.serial != serial:
                raise CameraNotFoundError(f"UVC camera {serial} is no longer at index {index}")
        except BaseException:
            capture.release()
            raise
        return UVCHandle(identity, capture, index)

    def _open_dshow(self, serial: str) -> UVCStreamHandle:
        with self._lock:
            dev = self._devices.get(serial)
        if dev is None:
            self.discover()
            with self._lock:
                dev = self._devices.get(serial)
        if dev is None:
            raise CameraNotFoundError(f"USB camera {serial} is not connected")
        index = dshow.device_index(dev["path"])
        if index is None:
            raise CameraNotFoundError(f"USB camera '{dev['name']}' ({serial}) is not connected")
        capture = self._factory(index)
        if not capture.isOpened():
            capture.release()
            raise CameraUnavailableError(
                f"'{dev['name']}' is connected but could not be opened: another program is using it (Windows lets "
                "one program stream from a USB camera at a time). Close that program, for example the old vision "
                "app or its live view, then retry.")
        modes = dev.get("modes") or []
        with self._lock:
            preferred = self._preferred.get(serial)
        best = choose_mode(modes, preferred)
        try:
            capture.set(cv2.CAP_PROP_BUFFERSIZE, 1.0)   # keep at most one frame queued (ignored by some drivers)
        except Exception:  # noqa: BLE001
            pass
        if best:                             # order matters for OpenCV DirectShow: see PROPS
            if best.get("fps"):
                capture.set(cv2.CAP_PROP_FPS, float(best["fps"]))
            capture.set(cv2.CAP_PROP_FRAME_WIDTH, float(best["width"]))
            capture.set(cv2.CAP_PROP_FRAME_HEIGHT, float(best["height"]))
            if best["pixel_format"] in ("MJPG", "YUY2", "NV12"):
                capture.set(cv2.CAP_PROP_FOURCC, float(cv2.VideoWriter_fourcc(*best["pixel_format"])))
        ident = CameraIdentity(serial=serial, vendor=dev["vendor"], model=dev["name"], driver_id="uvc",
                               interface=dev["path"], strength=IdentityStrength.WEAK, production_allowed=False)
        open_format: dict[str, Any] = {}
        if best:
            if best.get("fps"):
                open_format["AcquisitionFrameRate"] = best["fps"]
            open_format.update(Width=best["width"], Height=best["height"])
            if best["pixel_format"] in ("MJPG", "YUY2", "NV12"):
                open_format["PixelFormat"] = best["pixel_format"]
        return UVCStreamHandle(ident, capture, index, dev["path"], dev["name"], modes, factory=self._factory,
                               open_format=open_format)

    def _probe_index(self, index: int) -> CameraInfo | None:
        capture = None
        try:
            capture = self._factory(index)
            if not capture.isOpened():
                return None
            identity = _identify(capture, index)
            if identity is None:
                return None
            return CameraInfo(identity=identity, reachable=True, status="weak-identity",
                              details={"index": index, "fourcc": _decode("PixelFormat", capture.get(cv2.CAP_PROP_FOURCC)),
                                       "backend": identity.interface})
        except Exception:  # noqa: BLE001 - a broken index is simply not a camera
            return None
        finally:
            if capture is not None:
                capture.release()
