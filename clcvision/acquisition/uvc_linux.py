"""Linux V4L2 USB cameras. Discovery never opens a video stream.

USB cameras have weak, port-dependent identity and are usable in Test mode only.
Their frames must never be accepted as production evidence.
"""
from __future__ import annotations

import os
import struct
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import cv2

from ..model.camera import CameraIdentity, CameraInfo, CameraProfile, DriverInfo, IdentityStrength
from .base import AppliedSettings, Frame, FrameStatus
from .common import CameraNotFoundError, CameraUnavailableError, failed_frame, normalise_image, settings_digest, values_match
from .uvc import looks_builtin, serial_for_path, uvc_enabled

_VIDIOC_QUERYCAP = 0x80685600
_CAPTURE = 0x00000001
_CAPTURE_MPLANE = 0x00001000
_DEVICE_CAPS = 0x80000000
_MAX_FRAME_AGE_S = 1.0
_PROPS = {
    "Width": cv2.CAP_PROP_FRAME_WIDTH,
    "Height": cv2.CAP_PROP_FRAME_HEIGHT,
    "AcquisitionFrameRate": cv2.CAP_PROP_FPS,
    "PixelFormat": cv2.CAP_PROP_FOURCC,
    "Brightness": cv2.CAP_PROP_BRIGHTNESS,
    "Contrast": cv2.CAP_PROP_CONTRAST,
    "Saturation": cv2.CAP_PROP_SATURATION,
    "Gain": cv2.CAP_PROP_GAIN,
    "Sharpness": cv2.CAP_PROP_SHARPNESS,
}


def _query_capability(path: Path) -> tuple[str, str, int]:
    """Read v4l2_querycap; the mask excludes UVC metadata-only nodes."""
    import fcntl  # Linux only; keep module importable by cross-platform tests.

    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    try:
        raw = bytearray(104)
        fcntl.ioctl(fd, _VIDIOC_QUERYCAP, raw, True)
    finally:
        os.close(fd)
    card = bytes(raw[16:48]).split(b"\0", 1)[0].decode("utf-8", "replace")
    bus = bytes(raw[48:80]).split(b"\0", 1)[0].decode("utf-8", "replace")
    caps, device_caps = struct.unpack_from("=II", raw, 84)
    return card, bus, device_caps if caps & _DEVICE_CAPS else caps


def _stable_path(node: Path, dev_root: Path, sys_root: Path) -> str:
    """Prefer USB by-id, then by-path, then the sysfs physical device path."""
    for folder in (dev_root / "v4l" / "by-id", dev_root / "v4l" / "by-path"):
        if folder.is_dir():
            for link in sorted(folder.iterdir()):
                if link.resolve() == node.resolve():
                    return str(link)
    physical = sys_root / "class" / "video4linux" / node.name / "device"
    return str(physical.resolve()) if physical.exists() else str(node)


def _identity(node: Path, name: str, dev_root: Path, sys_root: Path) -> CameraIdentity:
    stable = _stable_path(node, dev_root, sys_root)
    return CameraIdentity(serial=serial_for_path(stable), vendor="UVC", model=name,
                          driver_id="uvc", interface=stable, strength=IdentityStrength.WEAK,
                          production_allowed=False)


class LinuxUVCDriver:
    driver_id = "uvc"

    def __init__(self, *, dev_root: Path = Path("/dev"), sys_root: Path = Path("/sys"),
                 query: Callable[[Path], tuple[str, str, int]] = _query_capability,
                 capture_factory: Callable[[str], Any] | None = None) -> None:
        self._dev_root = Path(dev_root)
        self._sys_root = Path(sys_root)
        self._query = query
        self._factory = capture_factory or (lambda path: cv2.VideoCapture(path, cv2.CAP_V4L2))
        self._preferred: dict[str, dict[str, Any]] = {}

    def info(self) -> DriverInfo:
        notes = ("Linux V4L2 capture. USB identity is tied to a device or port; "
                 "frames are accepted in Test mode only.")
        if not uvc_enabled():
            notes += " Discovery disabled by CLCV_UVC=0."
        return DriverInfo("uvc", "USB cameras (Linux V4L2)", True, uvc_enabled(),
                          version=f"OpenCV {cv2.__version__}", notes=notes, production=False)

    def discover(self) -> list[CameraInfo]:
        if not uvc_enabled():
            return []
        result: list[CameraInfo] = []
        for node in sorted(self._dev_root.glob("video*")):
            if not node.name[5:].isdigit():
                continue
            sys_entry = self._sys_root / "class" / "video4linux" / node.name
            try:
                name = (sys_entry / "name").read_text().strip()
            except OSError:
                name = f"USB camera {node.name}"
            try:
                card, bus, caps = self._query(node)
            except PermissionError:
                # Permission problems are visible; metadata nodes are usually index 1.
                try:
                    if (sys_entry / "index").read_text().strip() != "0":
                        continue
                except OSError:
                    pass
                ident = _identity(node, name, self._dev_root, self._sys_root)
                result.append(CameraInfo(ident, reachable=False, status="permission-denied",
                                         details={"name": name, "path": str(node), "backend": "V4L2",
                                                  "builtin": looks_builtin(name),
                                                  "error": "User lacks permission to read this video device."}))
                continue
            except OSError:
                continue
            if not caps & (_CAPTURE | _CAPTURE_MPLANE):
                continue
            name = card or name
            ident = _identity(node, name, self._dev_root, self._sys_root)
            result.append(CameraInfo(ident, status="weak-identity",
                                     details={"name": name, "path": str(node), "bus": bus,
                                              "backend": "V4L2", "builtin": looks_builtin(name)}))
        return result

    def signature(self) -> tuple[str, ...]:
        return tuple(sorted(node.name for node in self._dev_root.glob("video*") if node.name[5:].isdigit()))

    def set_preferred_mode(self, serial: str, mode: Mapping[str, Any] | None) -> None:
        if mode:
            self._preferred[serial] = dict(mode)
        else:
            self._preferred.pop(serial, None)

    def open(self, serial: str) -> LinuxUVCHandle:
        camera = next((item for item in self.discover() if item.identity.serial == serial), None)
        if camera is None:
            raise CameraNotFoundError(f"USB camera {serial} is not connected.")
        if not camera.reachable:
            raise CameraUnavailableError(f"{camera.identity.model}: {camera.details.get('error')}")
        cap = self._factory(camera.details["path"])
        if not cap.isOpened():
            cap.release()
            raise CameraUnavailableError(f"{camera.identity.model} could not be opened; check USB access or another app.")
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        pref = self._preferred.get(serial)
        if pref:
            for key, prop in (("fps", cv2.CAP_PROP_FPS), ("width", cv2.CAP_PROP_FRAME_WIDTH),
                              ("height", cv2.CAP_PROP_FRAME_HEIGHT)):
                if pref.get(key):
                    cap.set(prop, float(pref[key]))
            if pref.get("pixel_format") and len(str(pref["pixel_format"])) == 4:
                cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*str(pref["pixel_format"])))
        return LinuxUVCHandle(camera.identity, cap, camera.details["path"])


class LinuxUVCHandle:
    """Keep the stream drained; a trigger waits for a frame exposed after the trigger."""

    def __init__(self, identity: CameraIdentity, capture: Any, path: str) -> None:
        self.identity = identity
        self._cap = capture
        self._path = path
        self._condition = threading.Condition()
        self._capture_lock = threading.Lock()
        self._closed = False
        self._latest: tuple[Any, float, int, int] | None = None
        self._sequence = 0
        self._error = ""
        self._accept_after = 0.0
        self._settings_hash: str | None = None
        self._reader_thread = threading.Thread(target=self._read, daemon=True, name=f"clcv-v4l2-{identity.serial}")
        self._reader_thread.start()

    @property
    def closed(self) -> bool:
        return self._closed

    def _read(self) -> None:
        failures = 0
        while True:
            with self._condition:
                if self._closed:
                    break
            try:
                with self._capture_lock:
                    ok, image = self._cap.read()
                    captured, captured_ns = time.monotonic(), time.time_ns()
            except Exception as exc:  # noqa: BLE001 - a USB unplug can fail inside OpenCV
                with self._condition:
                    self._error = f"USB camera read failed: {exc}"
                    self._condition.notify_all()
                break
            if not ok or image is None or image.size == 0:
                failures += 1
                with self._condition:
                    self._error = "USB camera stopped delivering frames"
                    self._condition.notify_all()
                if failures >= 3:
                    break
                time.sleep(0.05)
                continue
            failures = 0
            try:
                image = normalise_image(image)
            except ValueError as exc:
                with self._condition:
                    self._error = f"USB camera image format unsupported: {exc}"
                    self._condition.notify_all()
                break
            with self._condition:
                if self._closed:
                    break
                self._sequence += 1
                if captured < self._accept_after:
                    continue
                self._latest = (image, captured, captured_ns, self._sequence)
                self._error = ""
                self._condition.notify_all()
        # A failed reader must let the camera keeper open the device again.
        with self._condition:
            failed = not self._closed
            self._closed = True
            self._condition.notify_all()
        if failed:
            with self._capture_lock:
                self._cap.release()

    def _frame(self, sample: tuple[Any, float, int, int], trigger: float | None = None) -> Frame:
        image, captured, captured_ns, sequence = sample
        meta = {"source": "v4l2", "path": self._path, "size": f"{image.shape[1]}x{image.shape[0]}"}
        if trigger is not None:
            meta.update(fresh=True, trigger_to_frame_ms=round((captured - trigger) * 1000, 1))
        return Frame(image.copy(), sequence, captured_ns, self.identity.serial, FrameStatus.NON_PRODUCTION,
                     self._settings_hash, meta)

    def latest(self, max_wait_ms: int = 2000) -> Frame | None:
        deadline = time.monotonic() + max(0, max_wait_ms) / 1000
        with self._condition:
            while not self._closed:
                now = time.monotonic()
                if self._latest is not None and now - self._latest[1] <= _MAX_FRAME_AGE_S:
                    return self._frame(self._latest)
                if self._error or now >= deadline:
                    return None
                self._condition.wait(deadline - now)
        return None

    def grab(self, timeout_ms: int = 1000) -> Frame:
        trigger = time.monotonic()
        deadline = trigger + max(0, timeout_ms) / 1000
        with self._condition:
            while not self._closed:
                if self._latest is not None and self._latest[1] > trigger:
                    return self._frame(self._latest, trigger)
                remaining = deadline - time.monotonic()
                if self._error or remaining <= 0:
                    break
                self._condition.wait(remaining)
            error = self._error
            sequence = self._sequence
        if error or self._closed:
            raise CameraUnavailableError(error or f"{self.identity.model} disconnected")
        return failed_frame(self.identity.serial, FrameStatus.TIMEOUT, "No new USB frame after the trigger",
                            frame_id=sequence, code="uvc-timeout", settings_hash=self._settings_hash)

    def controls(self) -> dict[str, Any]:
        with self._capture_lock:
            fmt = {"width": int(self._cap.get(cv2.CAP_PROP_FRAME_WIDTH)),
                   "height": int(self._cap.get(cv2.CAP_PROP_FRAME_HEIGHT)),
                   "fps": float(self._cap.get(cv2.CAP_PROP_FPS))}
        with self._condition:
            age = (time.monotonic() - self._latest[1]) * 1000 if self._latest else None
            frames, error = self._sequence, self._error
        return {"device": self.identity.model, "path": self._path, "format": fmt,
                "active_mode": fmt, "modes": [], "controls": {}, "error": error,
                "frames": frames, "last_frame_age_ms": round(age, 1) if age is not None else None}

    def liveness(self) -> dict[str, Any]:
        with self._condition:
            age = time.monotonic() - self._latest[1] if self._latest else None
            return {"streaming": not self._closed and self._reader_thread.is_alive(),
                    "last_frame_age_s": round(age, 2) if age is not None else None,
                    "error": self._error or None}

    def apply_profile(self, profile: CameraProfile) -> AppliedSettings:
        requested = dict(profile.features)
        read_back: dict[str, Any] = {}
        mismatches: dict[str, tuple[Any, Any]] = {}
        with self._capture_lock:
            if self._closed:
                raise CameraUnavailableError(f"{self.identity.model} disconnected")
            for name in ("AcquisitionFrameRate", "Width", "Height", "PixelFormat", "Brightness", "Contrast",
                         "Saturation", "Gain", "Sharpness"):
                if name not in requested:
                    continue
                value = requested[name]
                try:
                    encoded = cv2.VideoWriter_fourcc(*str(value)) if name == "PixelFormat" else float(value)
                    self._cap.set(_PROPS[name], encoded)
                    actual = self._cap.get(_PROPS[name])
                    if name == "PixelFormat":
                        actual = "".join(chr((int(actual) >> (8 * n)) & 255) for n in range(4))
                    read_back[name] = actual
                    if not values_match(value, actual, abs_tol=0.5):
                        mismatches[name] = (value, actual)
                except (TypeError, ValueError) as exc:
                    mismatches[name] = (value, str(exc))
            self._accept_after = time.monotonic()
        unsupported = sorted(requested.keys() - _PROPS.keys())
        if unsupported:
            read_back["_unsupported"] = unsupported
        with self._condition:
            self._latest = None  # a preview or trigger must see a frame made after the write
            self._settings_hash = settings_digest(read_back)
        return AppliedSettings(requested, read_back, mismatches, self._settings_hash)

    def close(self) -> None:
        with self._condition:
            if self._closed:
                return
            self._closed = True
            self._condition.notify_all()
        if self._capture_lock.acquire(timeout=1.5):
            try:
                self._cap.release()
            finally:
                self._capture_lock.release()
        self._reader_thread.join(timeout=0.5)
