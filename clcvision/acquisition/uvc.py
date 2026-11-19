"""USB (UVC) cameras through DirectShow: named, streaming and adjustable; never production-grade.

Identity: on Windows the camera is found through the DirectShow device enumerator (clcvision.acquisition.dshow):
friendly name ("HD USB Camera"), USB vendor/product id and the device path. The serial is "UVC-" + 10 hex digits of
the SHA-1 of the device path, so it stays the same when indices move and changes when the camera moves to another
USB port. It is still WEAK (many webcams have no serial number), so a UVC camera can never pass production:
identity WEAK, production_allowed False, frames NON_PRODUCTION (lane 14 section 2.8). Test mode accepts them.

Streaming: an opened camera runs a reader thread that keeps the newest frame. grab() returns the second frame that
arrives after the call, so the image was exposed after the trigger, never a stale buffer; the live view reads the
newest frame without waiting. Opening fails with CameraUnavailableError when another program holds the camera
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


log = logging.getLogger(__name__)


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


class UVCStreamHandle:
    """An opened USB camera with a reader thread (newest frame always available, fresh frames on grab)."""

    FRESH_FRAMES = 2            # grab() returns the 2nd frame that arrives after the call: exposed after the trigger
    START_GRACE_S = 2.0         # a (re)opened DirectShow stream may take ~1.5 s to deliver its first frame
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
        self._start_reader()

    @property
    def closed(self) -> bool:
        return self._closed

    # ------------------------------------------------------------------ reader
    def _start_reader(self) -> None:
        self._last_ok = time.monotonic() + self.START_GRACE_S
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
                with self._cond:
                    self._img, self._img_ns, self._seq = image, time.time_ns(), self._seq + 1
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
        self._backoff, self._next_try = self.FIRST_BACKOFF_S, 0.0
        self._last_ok = time.monotonic() + self.START_GRACE_S
        self._reconnects += 1
        self._error = ""
        if self._ctl_features:
            try:
                dshow.set_controls(self._path, dict(self._ctl_features))
            except Exception as exc:  # noqa: BLE001
                log.warning("USB camera %s: settings not restored after reconnect: %s", self._name, exc)
        log.warning("USB camera %s (%s) reconnected at index %s after %d attempt(s)", self._name,
                    self.identity.serial, index, self._attempts)
        self._attempts = 0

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
        deadline = time.monotonic() + max(0.1, timeout_ms / 1000.0)
        with self._cond:
            target = self._seq + self.FRESH_FRAMES
            while self._seq < target:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._cond.wait(left)
            if self._seq >= target and self._img is not None:
                return self._frame(self._img, self._seq, self._img_ns)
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
            fourcc = _decode("PixelFormat", self._cap.get(cv2.CAP_PROP_FOURCC))
            return {"pixel_format": fourcc, "width": int(self._cap.get(cv2.CAP_PROP_FRAME_WIDTH)),
                    "height": int(self._cap.get(cv2.CAP_PROP_FRAME_HEIGHT)), "fps": float(self._cap.get(cv2.CAP_PROP_FPS))}

    def controls(self) -> dict[str, Any]:
        try:
            ctl = dshow.get_controls(self._path)
            err = ""
        except Exception as exc:  # noqa: BLE001
            ctl, err = {}, f"{type(exc).__name__}: {exc}"
        with self._cond:
            age = (time.time_ns() - self._img_ns) / 1e6 if self._img is not None else None
            frames = self._seq
        return {"device": self._name, "path": self._path, "modes": self._modes, "format": self.current_format(),
                "controls": ctl, "error": err or self._error, "frames": frames,
                "last_frame_age_ms": round(age, 1) if age is not None else None, "reconnects": self._reconnects}

    def apply_profile(self, profile: CameraProfile) -> AppliedSettings:
        requested = dict(profile.features)
        fmt = {k: v for k, v in requested.items() if k in FORMAT_FEATURES}
        ctl = {k: v for k, v in requested.items() if k in CONTROL_FEATURES}
        read_back: dict[str, Any] = {}
        mismatches: dict[str, tuple[Any, Any]] = {}
        with self._lock:
            if self._closed:
                raise RuntimeError(f"camera handle {self.identity.serial} is closed")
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
                    controls = dshow.set_controls(self._path, ctl)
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
        for k, v in requested.items():
            if k not in fmt and k not in ctl:
                read_back[k] = None
                mismatches[k] = (v, None)
        self._applied = AppliedSettings(requested=copy.deepcopy(requested), read_back=read_back,
                                        mismatches=mismatches, settings_sha256=settings_digest(read_back))
        return self._applied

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


def _control_matches(name: str, requested: Any, actual: Any, controls: dict[str, Any]) -> bool:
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

    def _discover_dshow(self) -> list[CameraInfo]:
        try:
            devices = self._probe.run(lambda: dshow.list_devices(modes=True, controls=False), self._budget)
        except TimeoutError:
            return []
        except Exception:  # noqa: BLE001 - enumeration broken: fall back to probing indices
            self._dshow = False
            return self.discover()
        out: list[CameraInfo] = []
        with self._lock:
            for dev in devices:
                serial = serial_for_path(dev["path"])
                self._devices[serial] = dev
                self._index_of[serial] = int(dev["index"])
                modes = dev.get("modes") or []
                best = modes[0] if modes else {}
                ident = CameraIdentity(serial=serial, vendor=dev["vendor"], model=dev["name"], driver_id="uvc",
                                       interface=dev["path"], strength=IdentityStrength.WEAK, production_allowed=False)
                out.append(CameraInfo(identity=ident, reachable=True, status="weak-identity", details={
                    "name": dev["name"], "index": dev["index"], "path": dev["path"], "vid": dev.get("vid"),
                    "pid": dev.get("pid"), "modes": [f"{m['pixel_format']} {m['width']}x{m['height']} @ {m['fps']:g} fps"
                                                     for m in modes],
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
        best = next((m for m in modes if m["pixel_format"] == "MJPG"), modes[0] if modes else None)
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
