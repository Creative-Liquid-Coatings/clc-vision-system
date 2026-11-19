"""UVC webcams through OpenCV DirectShow: development benches only.

Why WEAK: DirectShow exposes no stable serial for many webcams (the ValueHD "HD Camera", VID 0x2E7E, has none), so
the identity is derived from (backend, index, default resolution). Indices move when devices are re-plugged, so a
UVC camera can never pass production: identity WEAK, production_allowed False, frames NON_PRODUCTION
(lane 14 section 2.8, camera-plan section 4). Note the identity also changes if the device's default resolution
changes; re-bind (Replace camera) after such a change.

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
import math
import os
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any

import cv2

from ..model.camera import CameraIdentity, CameraInfo, CameraProfile, DriverInfo, IdentityStrength
from .base import AppliedSettings, Frame, FrameStatus
from .common import CameraNotFoundError, TimedCall, failed_frame, normalise_image, settings_digest, values_match

PROPS: dict[str, int] = {
    "PixelFormat": cv2.CAP_PROP_FOURCC, "Width": cv2.CAP_PROP_FRAME_WIDTH, "Height": cv2.CAP_PROP_FRAME_HEIGHT,
    "AcquisitionFrameRate": cv2.CAP_PROP_FPS, "ExposureAuto": cv2.CAP_PROP_AUTO_EXPOSURE,
    "ExposureTime": cv2.CAP_PROP_EXPOSURE, "BalanceWhiteAuto": cv2.CAP_PROP_AUTO_WB,
    "WhiteBalanceTemperature": cv2.CAP_PROP_WB_TEMPERATURE, "Gain": cv2.CAP_PROP_GAIN,
    "FocusAuto": cv2.CAP_PROP_AUTOFOCUS, "Focus": cv2.CAP_PROP_FOCUS, "Brightness": cv2.CAP_PROP_BRIGHTNESS,
    "Contrast": cv2.CAP_PROP_CONTRAST, "Saturation": cv2.CAP_PROP_SATURATION, "Sharpness": cv2.CAP_PROP_SHARPNESS,
    "Gamma": cv2.CAP_PROP_GAMMA, "BacklightCompensation": cv2.CAP_PROP_BACKLIGHT,
}
"""Profile feature name -> OpenCV property. The safe write order is the order of this table."""

_ORDER = tuple(PROPS)
_AUTO_FOR = {"ExposureTime": "ExposureAuto", "WhiteBalanceTemperature": "BalanceWhiteAuto", "Focus": "FocusAuto"}
_AUTO = frozenset(_AUTO_FOR.values())
_FOURCC_ALIASES = {"YUV422_8": "YUY2", "YUYV": "YUY2"}
DISCOVERY_BUDGET_S = 3.0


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


class UVCDriver:
    """DirectShow webcams by index probing (WEAK identity; disable with CLCV_UVC=0)."""

    driver_id = "uvc"

    def __init__(self, *, indices: Iterable[int] = range(6), budget_s: float = DISCOVERY_BUDGET_S,
                 capture_factory: Callable[[int], Any] | None = None) -> None:
        self._indices = tuple(indices)
        self._budget = float(budget_s)
        self._factory = capture_factory or _dshow_capture
        self._probe = TimedCall("uvc-probe")
        self._lock = threading.Lock()
        self._index_of: dict[str, int] = {}

    def info(self) -> DriverInfo:
        notes = ("OpenCV DirectShow. Identity = hash(backend, index, default resolution): WEAK, development only; "
                 "frames are NON_PRODUCTION.")
        if not uvc_enabled():
            notes += " Discovery disabled by CLCV_UVC=0."
        return DriverInfo(driver_id=self.driver_id, label="USB webcams (UVC, development only)", installed=True,
                          ready=uvc_enabled(), version=f"OpenCV {cv2.__version__}", notes=notes, production=False)

    def discover(self) -> list[CameraInfo]:
        if not uvc_enabled():
            return []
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

    def open(self, serial: str) -> UVCHandle:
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
