"""Basler pylon driver (pypylon): GigE Vision and USB3 Vision cameras with strong GenICam identity.

Why pypylon for Basler cameras: it is the vendor-maintained binding, bundles the pylon runtime and gives the
best diagnostics (grab error codes, device removal). Cameras are opened by serial only, never by index or
"first device" (lane 06 section 4.1.8). Profiles are applied with the shared SFNC procedure in genicam_profile
(TriggerMode off while configuring, safe order, read-back, hash).

Grabbing: free-run (TriggerMode Off) uses the latest-image strategy, so a grab returns a fresh frame; triggered
modes use one-by-one so every triggered image arrives in order and a BlockID jump is reported as SEQUENCE_GAP.
With TriggerSource Software, grab() waits for trigger-ready and fires the trigger itself. After a profile with
read-back mismatches every frame is CONFIG_MISMATCH until a profile applies cleanly (fail closed).

Pylon camera emulation (PYLON_CAMEMU=n set before pypylon is first imported) is reported with WEAK identity and
production_allowed False: an emulated camera must never pass production.
"""
from __future__ import annotations

import importlib.metadata
import threading
import time
from typing import Any

import numpy as np

from ..model.camera import CameraIdentity, CameraInfo, CameraProfile, DriverInfo, IdentityStrength
from .base import AppliedSettings, Frame, FrameStatus
from .common import CameraNotFoundError, CameraUnavailableError, failed_frame
from .genicam_profile import apply_features, controls_view

_NA = {"", "N/A", "n/a", "NA"}
_EMULATION_CLASS = "BaslerCamEmu"
_INVALID_BLOCK = 0xFFFFFFFFFFFFFFFF


def _clean(value: Any) -> str | None:
    text = str(value).strip() if value is not None else ""
    return None if text in _NA else text


def _mac(value: Any) -> str | None:
    text = _clean(value)
    if text and len(text) == 12 and all(c in "0123456789abcdefABCDEF" for c in text):
        return ":".join(text[i:i + 2] for i in range(0, 12, 2)).upper()
    return text


def _get(device_info: Any, getter: str) -> str | None:
    try:
        return _clean(getattr(device_info, getter)())
    except Exception:  # noqa: BLE001 - optional properties differ per transport layer
        return None


def identity_from_device_info(device_info: Any) -> CameraIdentity:
    """CameraIdentity from a pylon DeviceInfo (serial, vendor, model, MAC, IP, firmware, user id, interface)."""
    device_class = _get(device_info, "GetDeviceClass") or ""
    emulated = device_class == _EMULATION_CLASS
    return CameraIdentity(
        serial=_get(device_info, "GetSerialNumber") or "", vendor=_get(device_info, "GetVendorName") or "Basler",
        model=_get(device_info, "GetModelName") or "", driver_id="pylon",
        mac=_mac(_get(device_info, "GetMacAddress")), firmware=_get(device_info, "GetDeviceVersion"),
        user_id=_get(device_info, "GetUserDefinedName"), ip=_get(device_info, "GetIpAddress"),
        interface=":".join(p for p in (device_class, _get(device_info, "GetInterfaceID")) if p) or None,
        strength=IdentityStrength.WEAK if emulated else IdentityStrength.STRONG, production_allowed=not emulated)


class _PylonNodes:
    """NodeAccess adapter over a pypylon node map."""

    def __init__(self, nodemap: Any, genicam: Any) -> None:
        self._nm = nodemap
        self._g = genicam
        self._kinds = {genicam.intfIFloat: "float", genicam.intfIInteger: "int", genicam.intfIEnumeration: "enum",
                       genicam.intfIBoolean: "bool", genicam.intfIString: "str", genicam.intfICommand: "command"}

    def _node(self, name: str) -> Any:
        return self._nm.GetNode(name)

    def available(self, name: str) -> bool:
        try:
            return bool(self._g.IsAvailable(self._node(name)))
        except Exception:  # noqa: BLE001
            return False

    def writable(self, name: str) -> bool:
        try:
            return bool(self._g.IsWritable(self._node(name)))
        except Exception:  # noqa: BLE001
            return False

    def kind(self, name: str) -> str:
        try:
            return self._kinds.get(self._node(name).GetNode().GetPrincipalInterfaceType(), "other")
        except Exception:  # noqa: BLE001
            return "other"

    def read(self, name: str) -> Any:
        value = self._node(name).GetValue()
        kind = self.kind(name)
        if kind == "float":
            return float(value)
        if kind == "int":
            return int(value)
        if kind == "bool":
            return bool(value)
        return value

    def write(self, name: str, value: Any) -> None:
        node = self._node(name)
        kind = self.kind(name)
        if kind == "float":
            node.SetValue(float(value))
        elif kind == "int":
            target = int(round(float(value)))
            inc = int(node.GetInc())
            if inc > 1:
                low = int(node.GetMin())
                target = low + int(round((target - low) / inc)) * inc
            node.SetValue(target)
        elif kind == "bool":
            node.SetValue(bool(value))
        elif kind in ("enum", "str"):
            node.SetValue(str(value))
        else:
            raise TypeError(f"{name} ({kind}) cannot be set from a profile")

    def increment(self, name: str) -> float | None:
        try:
            node = self._node(name)
            kind = self.kind(name)
            if kind == "int":
                return float(node.GetInc())
            if kind == "float" and node.HasInc():
                return float(node.GetInc())
        except Exception:  # noqa: BLE001
            return None
        return None


    def limits(self, name: str) -> tuple[float, float] | None:
        try:
            node = self._node(name)
            return float(node.GetMin()), float(node.GetMax())
        except Exception:  # noqa: BLE001
            return None

    def entries(self, name: str) -> list[str]:
        try:
            return [str(s) for s in self._node(name).GetSymbolics()]
        except Exception:  # noqa: BLE001
            return []


class PylonHandle:
    """An opened pylon camera. Thread-safe; close() always releases the device."""

    def __init__(self, pylon: Any, genicam: Any, camera: Any, identity: CameraIdentity) -> None:
        self.identity = identity
        self._pylon = pylon
        self._genicam = genicam
        self._cam = camera
        self._lock = threading.RLock()
        self._closed = False
        self._strategy: str | None = None
        self._last_block: int | None = None
        self._counter = 0
        self._converter: Any = None
        self._applied: AppliedSettings | None = None

    @property
    def closed(self) -> bool:
        return self._closed

    def apply_profile(self, profile: CameraProfile) -> AppliedSettings:
        with self._lock:
            self._check_open()
            self._stop()
            applied = apply_features(_PylonNodes(self._cam.GetNodeMap(), self._genicam), profile.features)
            self._applied = applied
            return applied

    def grab(self, timeout_ms: int = 1000) -> Frame:
        with self._lock:
            self._check_open()
            if self._cam.IsCameraDeviceRemoved():
                raise CameraNotFoundError(f"camera {self.identity.serial} was removed")
            settings_hash = self._applied.settings_sha256 if self._applied else None
            nodes = _PylonNodes(self._cam.GetNodeMap(), self._genicam)
            triggered = nodes.available("TriggerMode") and nodes.read("TriggerMode") == "On"
            strategy = "one-by-one" if triggered else "latest"
            if not self._cam.IsGrabbing() or self._strategy != strategy:
                self._start(strategy)
            if triggered and nodes.available("TriggerSource") and nodes.read("TriggerSource") == "Software":
                if not self._cam.WaitForFrameTriggerReady(int(timeout_ms), self._pylon.TimeoutHandling_Return):
                    return failed_frame(self.identity.serial, FrameStatus.TIMEOUT,
                                        "camera not ready for a software trigger", code="trigger-not-ready",
                                        settings_hash=settings_hash)
                self._cam.ExecuteSoftwareTrigger()
            result = self._cam.RetrieveResult(int(timeout_ms), self._pylon.TimeoutHandling_Return)
            try:
                return self._frame(result, strategy, timeout_ms, settings_hash)
            finally:
                if result is not None:
                    result.Release()

    def controls(self) -> dict[str, Any]:
        """Settings this camera supports (live view panel)."""
        with self._lock:
            self._check_open()
            return controls_view(_PylonNodes(self._cam.GetNodeMap(), self._genicam), device=self.identity.model,
                                 path=self.identity.interface or "")

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            for step in (self._cam.StopGrabbing, self._cam.Close, self._cam.DestroyDevice):
                try:
                    step()
                except Exception:  # noqa: BLE001 - keep releasing; a half-closed device leaks the camera
                    continue

    def _check_open(self) -> None:
        if self._closed:
            raise RuntimeError(f"camera handle {self.identity.serial} is closed")

    def _stop(self) -> None:
        if self._cam.IsGrabbing():
            self._cam.StopGrabbing()
        self._strategy = None
        self._last_block = None

    def _start(self, strategy: str) -> None:
        self._stop()
        mode = self._pylon.GrabStrategy_OneByOne if strategy == "one-by-one" else self._pylon.GrabStrategy_LatestImageOnly
        self._cam.StartGrabbing(mode)
        self._strategy = strategy

    def _frame(self, result: Any, strategy: str, timeout_ms: int, settings_hash: str | None) -> Frame:
        serial = self.identity.serial
        if result is None or not result.IsValid():
            return failed_frame(serial, FrameStatus.TIMEOUT, f"no frame within {timeout_ms} ms", code="timeout",
                                settings_hash=settings_hash)
        block = int(result.GetBlockID())
        if not result.GrabSucceeded():
            return failed_frame(serial, FrameStatus.INCOMPLETE,
                                f"grab failed 0x{int(result.GetErrorCode()) & 0xFFFFFFFF:08X}: "
                                f"{result.GetErrorDescription()}", code="incomplete", settings_hash=settings_hash,
                                block_id=block)
        image, bit_depth = self._convert(result)
        self._counter += 1
        status = FrameStatus.OK
        meta: dict[str, Any] = {"source": "pylon", "defect": None, "block_id": block,
                                "camera_timestamp": int(result.GetTimeStamp()),
                                "image_number": int(result.GetImageNumber()),
                                "skipped": int(result.GetNumberOfSkippedImages()), "bit_depth": bit_depth,
                                "strategy": strategy}
        if block != _INVALID_BLOCK:
            if strategy == "one-by-one" and self._last_block is not None and not _consecutive(self._last_block, block):
                status = FrameStatus.SEQUENCE_GAP
                meta["expected_block_id"] = self._last_block + 1
            self._last_block = block
        if status == FrameStatus.OK and self._applied is not None and not self._applied.ok:
            status = FrameStatus.CONFIG_MISMATCH
            meta["mismatches"] = sorted(self._applied.mismatches)
        frame_id = block if block != _INVALID_BLOCK else self._counter
        return Frame(image=image, frame_id=frame_id, timestamp_ns=time.time_ns(), camera_serial=serial,
                     status=status, settings_hash=settings_hash, meta=meta)

    def _convert(self, result: Any) -> tuple[np.ndarray, int]:
        """Mono8 -> uint8; Mono10/12/16 -> uint16 MSB-aligned; Bayer/RGB/YUV -> BGR uint8 via pylon's converter."""
        pylon = self._pylon
        pixel_type = result.GetPixelType()
        depth = int(pylon.BitDepth(pixel_type))
        mono = bool(pylon.IsMono(pixel_type)) and not bool(pylon.IsBayer(pixel_type))   # pylon counts Bayer as mono
        if mono and not pylon.IsPacked(pixel_type):
            raw = np.array(result.GetArray(), copy=True)
            if depth <= 8:
                return raw.astype(np.uint8, copy=False), depth
            return (raw.astype(np.uint16) << (16 - depth)).astype(np.uint16), depth
        if self._converter is None:
            self._converter = pylon.ImageFormatConverter()
        if mono:
            self._converter.OutputPixelFormat = pylon.PixelType_Mono16
            self._converter.OutputBitAlignment = pylon.OutputBitAlignment_MsbAligned
            return np.array(self._converter.Convert(result).GetArray(), dtype=np.uint16, copy=True), depth
        self._converter.OutputPixelFormat = pylon.PixelType_BGR8packed
        return np.array(self._converter.Convert(result).GetArray(), dtype=np.uint8, copy=True), 8


def _consecutive(previous: int, current: int) -> bool:
    """True if current follows previous (GigE Vision 1.x 16-bit block ids wrap 65535 -> 1, skipping 0)."""
    return current == previous + 1 or (previous == 0xFFFF and current == 1)


class PylonDriver:
    """Basler cameras through pypylon (lazy import: a missing SDK only marks this driver not installed)."""

    driver_id = "pylon"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._modules: tuple[Any, Any] | None = None
        self._error: str | None = None

    def _sdk(self) -> tuple[Any, Any]:
        with self._lock:
            if self._modules is None and self._error is None:
                try:
                    from pypylon import genicam, pylon
                    self._modules = (pylon, genicam)
                except Exception as exc:  # noqa: BLE001 - ImportError or a broken runtime DLL
                    self._error = f"{type(exc).__name__}: {exc}"
            if self._modules is None:
                raise CameraUnavailableError(f"pypylon is not usable: {self._error}")
            return self._modules

    def info(self) -> DriverInfo:
        try:
            pylon, _ = self._sdk()
            runtime = pylon.GetPylonVersionString()
            pkg = importlib.metadata.version("pypylon")
        except Exception as exc:  # noqa: BLE001
            return DriverInfo(driver_id=self.driver_id, label="Basler pylon (GigE / USB3 Vision)", installed=False,
                              ready=False, notes=f"{exc}. Install pypylon (bundles the pylon runtime) and, for GigE, "
                                                 "the pylon GigE filter driver.")
        return DriverInfo(driver_id=self.driver_id, label="Basler pylon (GigE / USB3 Vision)", installed=True,
                          ready=True, version=f"pypylon {pkg}, pylon {runtime}",
                          notes="Cameras are opened by serial number only. GigE: jumbo frames and the pylon filter "
                                "driver on the camera NIC.")

    def discover(self) -> list[CameraInfo]:
        pylon, _ = self._sdk()
        out: list[CameraInfo] = []
        for device in pylon.TlFactory.GetInstance().EnumerateDevices():
            identity = identity_from_device_info(device)
            if not identity.serial:
                continue
            emulated = identity.strength == IdentityStrength.WEAK
            out.append(CameraInfo(identity=identity, reachable=True, status="weak-identity" if emulated else "ok",
                                  details={"device_class": _get(device, "GetDeviceClass"),
                                           "friendly_name": _get(device, "GetFriendlyName"),
                                           "emulated": emulated}))
        return out

    def open(self, serial: str) -> PylonHandle:
        pylon, genicam = self._sdk()
        if not serial:
            raise CameraNotFoundError("empty serial")
        factory = pylon.TlFactory.GetInstance()
        wanted = pylon.DeviceInfo()
        wanted.SetSerialNumber(serial)
        try:
            device = factory.CreateDevice(wanted)
        except Exception as exc:  # noqa: BLE001 - pylon raises RuntimeException when no device matches
            raise CameraNotFoundError(f"pylon camera {serial} not found: {exc}") from exc
        camera = pylon.InstantCamera(device)
        try:
            camera.Open()
            identity = identity_from_device_info(camera.GetDeviceInfo())
            if identity.serial != serial:
                raise CameraUnavailableError(f"pylon opened {identity.serial} instead of {serial}")
        except Exception as exc:
            try:
                if camera.IsOpen():
                    camera.Close()
            finally:
                camera.DestroyDevice()
            if isinstance(exc, CameraUnavailableError):
                raise
            raise CameraUnavailableError(f"pylon camera {serial} could not be opened (in use?): {exc}") from exc
        return PylonHandle(pylon, genicam, camera, identity)
