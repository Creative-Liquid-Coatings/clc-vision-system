"""AVFoundation USB capture for macOS. Enumerate without opening streams; never use camera indices."""
from __future__ import annotations

import math
import threading
import time
from typing import Any

import AVFoundation as av
import CoreMedia as cm
import Foundation
import Quartz
import cv2
import dispatch
import numpy as np
import objc

from ..model.camera import CameraIdentity, CameraInfo, CameraProfile, DriverInfo, IdentityStrength
from .base import AppliedSettings, Frame, FrameStatus
from .common import CameraNotFoundError, CameraUnavailableError, TimedCall, failed_frame, settings_digest, values_match
from .uvc import capabilities, serial_for_path, uvc_enabled

_USB = int.from_bytes(b"usb ", "big")
_MAX_FRAME_AGE_S = 1.0


def _usb_devices() -> list[Any]:
    external = getattr(av, "AVCaptureDeviceTypeExternal", None) or av.AVCaptureDeviceTypeExternalUnknown
    session = av.AVCaptureDeviceDiscoverySession.discoverySessionWithDeviceTypes_mediaType_position_(
        [external], av.AVMediaTypeVideo, av.AVCaptureDevicePositionUnspecified)
    return [device for device in session.devices() if device.transportType() == _USB]


def _identity(device: Any) -> CameraIdentity:
    uid = str(device.uniqueID())
    return CameraIdentity(serial=serial_for_path(uid), vendor="UVC", model=str(device.localizedName()),
                          driver_id="uvc", interface=uid, strength=IdentityStrength.WEAK, production_allowed=False)


class MacUVCDriver:
    driver_id = "uvc"

    def __init__(self) -> None:
        self._enumerate = TimedCall("mac-uvc-enumeration")

    def _devices(self) -> list[Any]:
        return self._enumerate.run(_usb_devices, 1.5) if uvc_enabled() else []

    def signature(self) -> tuple[str, ...]:
        return tuple(sorted(str(device.uniqueID()) for device in self._devices()))

    def info(self) -> DriverInfo:
        granted = av.AVCaptureDevice.authorizationStatusForMediaType_(av.AVMediaTypeVideo) == av.AVAuthorizationStatusAuthorized
        notes = "AVFoundation external USB cameras, selected by macOS device ID. Test mode only."
        if not uvc_enabled():
            notes += " Discovery disabled by CLCV_UVC=0."
        elif not granted:
            notes += " To capture, allow the Vision launcher under macOS Privacy & Security > Camera."
        return DriverInfo(self.driver_id, "USB cameras (macOS UVC)", True, uvc_enabled() and granted, notes=notes,
                          production=False)

    def discover(self) -> list[CameraInfo]:
        return [CameraInfo(_identity(device), status="weak-identity",
                           details={"name": str(device.localizedName()), "path": str(device.uniqueID()),
                                    "backend": "AVFoundation", "builtin": False})
                for device in self._devices()]

    def open(self, serial: str) -> MacUVCHandle:
        device = next((device for device in self._devices() if _identity(device).serial == serial), None)
        if device is None:
            raise CameraNotFoundError(f"USB camera {serial} is not connected.")
        if av.AVCaptureDevice.authorizationStatusForMediaType_(av.AVMediaTypeVideo) != av.AVAuthorizationStatusAuthorized:
            raise CameraUnavailableError("Camera permission is off. Allow the Vision launcher under macOS "
                                         "Privacy & Security > Camera and retry.")
        return MacUVCHandle(_identity(device), device)


class CLCVisionMacVideoDelegate(Foundation.NSObject,
                              protocols=[objc.protocolNamed("AVCaptureVideoDataOutputSampleBufferDelegate")]):
    def captureOutput_didOutputSampleBuffer_fromConnection_(self, output, sample, connection):
        receiver = self.receiver
        if receiver is not None:
            receiver(sample)


class MacUVCHandle:
    """A warm, single-camera stream with one buffered frame and bounded waits for fresh exposures."""

    def __init__(self, identity: CameraIdentity, device: Any) -> None:
        self.identity = identity
        self._device = device
        self._condition = threading.Condition()
        self._closed = False
        self._sequence = 0
        self._latest: tuple[np.ndarray, float, int, int] | None = None
        self._settings_hash: str | None = None
        self._control_lock = threading.Lock()
        self._lens = None
        self._lens_error = ""
        self._accept_after = 0.0
        try:
            from .uvc_lens_macos import MacUVCLens
            self._lens = MacUVCLens(identity.interface)
        except (ImportError, OSError, ValueError, TypeError) as exc:
            self._lens_error = str(exc)

        self._session = av.AVCaptureSession.alloc().init()
        camera, error = av.AVCaptureDeviceInput.deviceInputWithDevice_error_(device, None)
        if camera is None or not self._session.canAddInput_(camera):
            raise CameraUnavailableError(f"{identity.model} could not be opened: {error or 'input unavailable'}")
        self._session.addInput_(camera)
        if self._session.canSetSessionPreset_(av.AVCaptureSessionPresetHigh):
            self._session.setSessionPreset_(av.AVCaptureSessionPresetHigh)
        self._output = av.AVCaptureVideoDataOutput.alloc().init()
        self._output.setAlwaysDiscardsLateVideoFrames_(True)
        self._output.setVideoSettings_({Quartz.kCVPixelBufferPixelFormatTypeKey: Quartz.kCVPixelFormatType_32BGRA})
        if not self._session.canAddOutput_(self._output):
            raise CameraUnavailableError(f"{identity.model}: AVFoundation video output unavailable.")
        self._session.addOutput_(self._output)
        self._delegate = CLCVisionMacVideoDelegate.alloc().init()
        self._delegate.receiver = self._receive
        self._queue = dispatch.dispatch_queue_create(b"com.clcvision.avfoundation", None)
        self._output.setSampleBufferDelegate_queue_(self._delegate, self._queue)
        try:
            self._session.startRunning()
            if not self._session.isRunning():
                raise CameraUnavailableError(f"{identity.model} did not start streaming.")
        except BaseException:
            self.close()
            raise

    @property
    def closed(self) -> bool:
        return self._closed

    def _receive(self, sample: Any) -> None:
        buffer = cm.CMSampleBufferGetImageBuffer(sample)
        if buffer is None:
            return
        # AVFoundation presentation timestamps use the host clock. Translate into the clocks used by Frame and grab.
        host_clock = cm.CMClockGetHostTimeClock()
        presentation = cm.CMSampleBufferGetPresentationTimeStamp(sample)
        age = cm.CMTimeGetSeconds(cm.CMClockGetTime(host_clock)) - cm.CMTimeGetSeconds(presentation)
        if not math.isfinite(age) or not 0 <= age <= _MAX_FRAME_AGE_S:
            return
        captured = time.monotonic() - age
        captured_ns = time.time_ns() - int(age * 1e9)
        flags = Quartz.kCVPixelBufferLock_ReadOnly
        if Quartz.CVPixelBufferLockBaseAddress(buffer, flags) != 0:
            return
        try:
            stride = Quartz.CVPixelBufferGetBytesPerRow(buffer)
            height = Quartz.CVPixelBufferGetHeight(buffer)
            width = Quartz.CVPixelBufferGetWidth(buffer)
            raw = Quartz.CVPixelBufferGetBaseAddress(buffer).as_buffer(stride * height)
            bgra = np.frombuffer(raw, np.uint8).reshape(height, stride)[:, :width * 4].reshape(height, width, 4)
            image = cv2.cvtColor(bgra, cv2.COLOR_BGRA2BGR)
        finally:
            Quartz.CVPixelBufferUnlockBaseAddress(buffer, flags)
        with self._condition:
            if not self._closed and captured >= self._accept_after:
                self._sequence += 1
                self._latest = (image, captured, captured_ns, self._sequence)
                self._condition.notify_all()

    def _frame(self, sample: tuple[np.ndarray, float, int, int], *, trigger_time: float | None = None) -> Frame:
        image, captured, captured_ns, sequence = sample
        height, width = image.shape[:2]
        meta = {"source": "avfoundation", "device": self.identity.model, "size": f"{width}x{height}"}
        if trigger_time is not None:
            meta.update(fresh=True, trigger_to_frame_ms=round((captured - trigger_time) * 1000, 1))
        return Frame(image.copy(), sequence, captured_ns, self.identity.serial, FrameStatus.NON_PRODUCTION,
                     self._settings_hash, meta)

    def grab(self, timeout_ms: int = 1000) -> Frame:
        trigger = time.monotonic()
        deadline = trigger + max(0, timeout_ms) / 1000
        sample = None
        with self._condition:
            while not self._closed:
                if self._latest is not None and trigger < self._latest[1] <= deadline:
                    sample = self._latest
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._condition.wait(remaining)
        if sample is not None:
            return self._frame(sample, trigger_time=trigger)
        if not self._device.isConnected() or not self._session.isRunning():
            # The fleet discards the dead handle and reopens this same device on the next attempt.
            raise CameraUnavailableError(f"{self.identity.model} stopped streaming; reconnect the USB camera.")
        return failed_frame(self.identity.serial, FrameStatus.TIMEOUT, "No new USB frame after the trigger",
                            frame_id=self._sequence, code="uvc-timeout", settings_hash=self._settings_hash)

    def latest(self, max_wait_ms: int = 2000) -> Frame | None:
        deadline = time.monotonic() + max_wait_ms / 1000
        with self._condition:
            while not self._closed:
                now = time.monotonic()
                if self._latest is not None and now - self._latest[1] <= _MAX_FRAME_AGE_S:
                    sample = self._latest
                    break
                if now >= deadline:
                    return None
                self._condition.wait(deadline - now)
            else:
                return None
        return self._frame(sample)

    def controls(self) -> dict[str, Any]:
        controls = {}
        error = self._lens_error
        if self._lens is not None:
            with self._control_lock:
                try:
                    controls = self._lens.controls()
                except OSError as exc:
                    error = f"USB lens controls unavailable: {exc}"
        with self._condition:
            sample = self._latest
        image = sample[0] if sample is not None else None
        fmt = {"width": int(image.shape[1]), "height": int(image.shape[0])} if image is not None else {}
        return {"device": self.identity.model, "format": fmt, "controls": controls,
                "capabilities": capabilities(controls), "error": error}

    def apply_profile(self, profile: CameraProfile) -> AppliedSettings:
        requested = dict(profile.features)
        lens_features = {name: value for name, value in requested.items()
                         if name in ("Pan", "Tilt", "Zoom", "Focus", "FocusAuto")}
        with self._control_lock:
            with self._condition:
                sample = self._latest
                if lens_features and self._lens is not None:
                    self._accept_after = math.inf
            actual = {"Width": sample[0].shape[1], "Height": sample[0].shape[0]} if sample is not None else {}
            try:
                if lens_features and self._lens is not None:
                    try:
                        controls = self._lens.apply(lens_features)
                    except ValueError as exc:
                        failed = {name: (value, str(exc)) for name, value in lens_features.items()}
                        return AppliedSettings(requested, {}, failed, self._settings_hash or settings_digest({}))
                    actual.update({name: value["value"] for name, value in controls.items()})
                    focus = controls.get("Focus", {})
                    if focus.get("auto_capable"):
                        actual["FocusAuto"] = "Continuous" if focus["auto"] else "Off"
                read_back = {name: actual[name] for name in requested if name in actual}
                unsupported = sorted(requested.keys() - actual.keys())
                if unsupported:
                    read_back["_unsupported"] = unsupported
                tolerances = ({name: entry["tolerance"] for name, entry in controls.items()}
                              if lens_features and self._lens is not None else {})
                mismatches = {name: (value, actual.get(name)) for name, value in requested.items()
                              if name not in actual or not values_match(
                                  value, actual[name], rel_tol=0.0, abs_tol=tolerances.get(name, 0))}
                if "Focus" in lens_features and actual.get("FocusAuto") == "Continuous":
                    mismatches["Focus"] = (requested["Focus"], "autofocus on")
                if lens_features:
                    for name in ("Pan", "Tilt", "Zoom", "FocusAuto"):
                        if name in actual:
                            read_back[name] = actual[name]
                    if actual.get("FocusAuto") != "Continuous" and "Focus" in actual:
                        read_back["Focus"] = actual["Focus"]
                with self._condition:
                    self._settings_hash = settings_digest(read_back)
                return AppliedSettings(requested, read_back, mismatches, self._settings_hash)
            finally:
                if lens_features and self._lens is not None:
                    with self._condition:
                        self._latest = None
                        self._accept_after = time.monotonic()
                        self._condition.notify_all()

    def close(self) -> None:
        with self._condition:
            if self._closed:
                return
            self._closed = True
            self._latest = None
            self._condition.notify_all()
        self._output.setSampleBufferDelegate_queue_(None, None)
        self._session.stopRunning()
        self._delegate.receiver = None
