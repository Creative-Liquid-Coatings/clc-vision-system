"""GenTL driver (EMVA GenICam producers through harvesters): non-Basler GigE Vision / USB3 Vision cameras.

Why: the Cognex CIC and other non-Basler GigE Vision cameras have no pypylon path. Any GenTL producer (.cti) found
through GENICAM_GENTL64_PATH (directories or files, separated by os.pathsep) is loaded into one shared Harvester.
With no producer the driver reports ready=False with an install note and discover() returns [].

Profiles use the shared SFNC procedure (genicam_profile.apply_features) over the genicam.genapi node map. Frames
are converted by pixel format (Mono8, Mono10/12/14/16 -> uint16 MSB-aligned, Bayer 8-bit, RGB8, BGR8, YUV422);
packed and other formats fail closed as INCOMPLETE. A software trigger is executed when TriggerMode is On with
TriggerSource Software. harvesters re-queues incomplete buffers internally, so they surface as TIMEOUT, and it
exposes no block id, so this driver cannot report SEQUENCE_GAP.
"""
from __future__ import annotations

import importlib.metadata
import os
import threading
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from ..model.camera import CameraIdentity, CameraInfo, CameraProfile, DriverInfo, IdentityStrength
from .base import AppliedSettings, Frame, FrameStatus
from .common import CameraNotFoundError, CameraUnavailableError, failed_frame
from .genicam_profile import apply_features

ENV_VAR = "GENICAM_GENTL64_PATH"
INSTALL_NOTE = ("No GenTL producer found in GENICAM_GENTL64_PATH. Install Balluff Impact Acquire (GenTL producer) "
                "for non-Basler GigE Vision cameras such as the Cognex CIC.")
# GenICam Bayer names are offset by one pixel from OpenCV's (verified against pylon's converter).
_BAYER = {"BayerRG8": cv2.COLOR_BayerBG2BGR, "BayerBG8": cv2.COLOR_BayerRG2BGR,
          "BayerGR8": cv2.COLOR_BayerGB2BGR, "BayerGB8": cv2.COLOR_BayerGR2BGR}
_MONO_DEEP = {"Mono10": 10, "Mono12": 12, "Mono14": 14, "Mono16": 16}


def find_producers(value: str | None = None) -> list[Path]:
    """GenTL producer files listed by GENICAM_GENTL64_PATH (directories are searched for *.cti)."""
    raw = os.environ.get(ENV_VAR, "") if value is None else value
    found: list[Path] = []
    for entry in raw.split(os.pathsep):
        entry = entry.strip().strip('"')
        if not entry:
            continue
        path = Path(entry)
        if path.is_file() and path.suffix.lower() == ".cti":
            found.append(path)
        elif path.is_dir():
            found.extend(sorted((p for p in path.iterdir() if p.is_file() and p.suffix.lower() == ".cti"),
                                key=lambda p: p.name.lower()))
    unique: dict[str, Path] = {}
    for path in found:
        unique.setdefault(str(path.resolve()).lower(), path)
    return list(unique.values())


def identity_from_properties(props: Mapping[str, Any]) -> CameraIdentity | None:
    """CameraIdentity from a harvesters DeviceInfo.property_dict; None when the device reports no serial."""
    def clean(key: str) -> str | None:
        value = props.get(key)
        text = str(value).strip() if value is not None else ""
        return text or None
    serial = clean("serial_number")
    if not serial:
        return None
    interface = ":".join(p for p in (clean("tl_type"), clean("id_")) if p) or None
    return CameraIdentity(serial=serial, vendor=clean("vendor") or "", model=clean("model") or "", driver_id="gentl",
                          firmware=clean("version"), user_id=clean("user_defined_name"), interface=interface,
                          strength=IdentityStrength.STRONG, production_allowed=True)


def convert_component(data: np.ndarray, width: int, height: int, pixel_format: str) -> np.ndarray:
    """GenTL image component -> frame image (BGR uint8, mono uint8 or mono uint16 MSB-aligned)."""
    w, h = int(width), int(height)
    if pixel_format == "Mono8":
        return np.array(data, dtype=np.uint8, copy=True).reshape(h, w)
    if pixel_format in _MONO_DEEP:
        shift = 16 - _MONO_DEEP[pixel_format]
        return (np.asarray(data).astype(np.uint16).reshape(h, w) << shift).astype(np.uint16)
    if pixel_format in _BAYER:
        return cv2.cvtColor(np.asarray(data, dtype=np.uint8).reshape(h, w), _BAYER[pixel_format])
    if pixel_format == "RGB8":
        return cv2.cvtColor(np.asarray(data, dtype=np.uint8).reshape(h, w, 3), cv2.COLOR_RGB2BGR)
    if pixel_format == "BGR8":
        return np.array(data, dtype=np.uint8, copy=True).reshape(h, w, 3)
    if pixel_format in ("YUV422_8", "YUYV"):
        return cv2.cvtColor(np.asarray(data, dtype=np.uint8).reshape(h, w, 2), cv2.COLOR_YUV2BGR_YUYV)
    if pixel_format in ("YUV422_8_UYVY", "UYVY"):
        return cv2.cvtColor(np.asarray(data, dtype=np.uint8).reshape(h, w, 2), cv2.COLOR_YUV2BGR_UYVY)
    raise ValueError(f"unsupported pixel format {pixel_format!r}")


class _GenApiNodes:
    """NodeAccess adapter over a genicam.genapi NodeMap (harvesters remote_device.node_map)."""

    def __init__(self, nodemap: Any) -> None:
        from genicam import genapi
        self._nm = nodemap
        self._ga = genapi
        t = genapi.EInterfaceType
        self._kinds = {t.intfIFloat: "float", t.intfIInteger: "int", t.intfIEnumeration: "enum",
                       t.intfIBoolean: "bool", t.intfIString: "str", t.intfICommand: "command"}

    def _node(self, name: str) -> Any:
        if not self._nm.has_node(name):
            raise KeyError(name)
        return self._nm.get_node(name)

    def available(self, name: str) -> bool:
        try:
            return bool(self._ga.is_available(self._node(name)))
        except Exception:  # noqa: BLE001
            return False

    def writable(self, name: str) -> bool:
        try:
            return bool(self._ga.is_writable(self._node(name)))
        except Exception:  # noqa: BLE001
            return False

    def kind(self, name: str) -> str:
        try:
            return self._kinds.get(self._node(name).node.principal_interface_type, "other")
        except Exception:  # noqa: BLE001
            return "other"

    def read(self, name: str) -> Any:
        value = self._node(name).value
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
            node.value = float(value)
        elif kind == "int":
            target = int(round(float(value)))
            inc = int(node.inc)
            if inc > 1:
                low = int(node.min)
                target = low + int(round((target - low) / inc)) * inc
            node.value = target
        elif kind == "bool":
            node.value = bool(value)
        elif kind in ("enum", "str"):
            node.value = str(value)
        else:
            raise TypeError(f"{name} ({kind}) cannot be set from a profile")

    def increment(self, name: str) -> float | None:
        try:
            node = self._node(name)
            kind = self.kind(name)
            if kind == "int":
                return float(node.inc)
            if kind == "float" and node.has_inc():
                return float(node.inc)
        except Exception:  # noqa: BLE001
            return None
        return None

    def execute(self, name: str) -> None:
        self._node(name).execute()


class GenTLHandle:
    """An opened GenTL camera (harvesters ImageAcquirer). close() always destroys the acquirer."""

    def __init__(self, acquirer: Any, identity: CameraIdentity, timeout_error: type[BaseException]) -> None:
        self.identity = identity
        self._ia = acquirer
        self._timeout_error = timeout_error
        self._lock = threading.RLock()
        self._closed = False
        self._counter = 0
        self._applied: AppliedSettings | None = None

    @property
    def closed(self) -> bool:
        return self._closed

    def apply_profile(self, profile: CameraProfile) -> AppliedSettings:
        with self._lock:
            self._check_open()
            if self._ia.is_acquiring():
                self._ia.stop()
            self._applied = apply_features(_GenApiNodes(self._ia.remote_device.node_map), profile.features)
            return self._applied

    def grab(self, timeout_ms: int = 1000) -> Frame:
        with self._lock:
            self._check_open()
            serial = self.identity.serial
            settings_hash = self._applied.settings_sha256 if self._applied else None
            nodes = _GenApiNodes(self._ia.remote_device.node_map)
            if not self._ia.is_acquiring():
                self._ia.start()
            if (nodes.available("TriggerMode") and nodes.read("TriggerMode") == "On"
                    and nodes.available("TriggerSource") and nodes.read("TriggerSource") == "Software"):
                nodes.execute("TriggerSoftware")
            try:
                with self._ia.fetch(timeout=max(0.001, timeout_ms / 1000.0)) as buffer:
                    component = buffer.payload.components[0]
                    fmt = str(component.data_format)
                    image = convert_component(component.data, component.width, component.height, fmt)
                    camera_ts = int(buffer.timestamp_ns)
            except self._timeout_error:
                return failed_frame(serial, FrameStatus.TIMEOUT, f"no frame within {timeout_ms} ms", code="timeout",
                                    settings_hash=settings_hash)
            except ValueError as exc:
                return failed_frame(serial, FrameStatus.INCOMPLETE, str(exc), code="pixel-format",
                                    settings_hash=settings_hash)
            self._counter += 1
            status = FrameStatus.OK
            meta: dict[str, Any] = {"source": "gentl", "defect": None, "camera_timestamp_ns": camera_ts,
                                    "pixel_format": fmt}
            if self._applied is not None and not self._applied.ok:
                status = FrameStatus.CONFIG_MISMATCH
                meta["mismatches"] = sorted(self._applied.mismatches)
            return Frame(image=image, frame_id=self._counter, timestamp_ns=time.time_ns(), camera_serial=serial,
                         status=status, settings_hash=settings_hash, meta=meta)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                if self._ia.is_acquiring():
                    self._ia.stop()
            except Exception:  # noqa: BLE001 - still destroy below
                pass
            finally:
                self._ia.destroy()

    def _check_open(self) -> None:
        if self._closed:
            raise RuntimeError(f"camera handle {self.identity.serial} is closed")


class GenTLDriver:
    """Generic GenICam cameras through GenTL producers (lazy import of harvesters)."""

    driver_id = "gentl"

    def __init__(self, *, producers: Sequence[Path] | None = None) -> None:
        self._explicit = list(producers) if producers is not None else None
        self._lock = threading.RLock()
        self._harvester: Any = None
        self._loaded: set[str] = set()

    def producers(self) -> list[Path]:
        return list(self._explicit) if self._explicit is not None else find_producers()

    def info(self) -> DriverInfo:
        label = "GenTL producers (GenICam)"
        try:
            self._sdk()
            version = f"harvesters {importlib.metadata.version('harvesters')}"
        except Exception as exc:  # noqa: BLE001
            return DriverInfo(driver_id=self.driver_id, label=label, installed=False, ready=False,
                              notes=f"{exc}. Install the harvesters and genicam Python packages.")
        producers = self.producers()
        if not producers:
            return DriverInfo(driver_id=self.driver_id, label=label, installed=True, ready=False, version=version,
                              notes=INSTALL_NOTE)
        return DriverInfo(driver_id=self.driver_id, label=label, installed=True, ready=True, version=version,
                          notes="Producers: " + ", ".join(str(p) for p in producers))

    def discover(self) -> list[CameraInfo]:
        producers = self.producers()
        if not producers:
            return []
        with self._lock:
            harvester = self._ensure(producers)
            harvester.update()
            devices = [dict(getattr(d, "property_dict", {}) or {}) for d in harvester.device_info_list]
        out: list[CameraInfo] = []
        for props in devices:
            identity = identity_from_properties(props)
            if identity is not None:
                out.append(CameraInfo(identity=identity, reachable=True, status="ok",
                                      details={"tl_type": props.get("tl_type"), "device_id": props.get("id_")}))
        return out

    def open(self, serial: str) -> GenTLHandle:
        producers = self.producers()
        if not producers:
            raise CameraUnavailableError(INSTALL_NOTE)
        hc = self._sdk()
        with self._lock:
            harvester = self._ensure(producers)
            props = self._find(harvester, serial)
            if props is None:
                harvester.update()
                props = self._find(harvester, serial)
            if props is None:
                raise CameraNotFoundError(f"GenTL camera {serial} not found")
            identity = identity_from_properties(props)
            try:
                acquirer = harvester.create({"serial_number": serial})
            except Exception as exc:  # noqa: BLE001
                raise CameraUnavailableError(f"GenTL camera {serial} could not be opened (in use?): {exc}") from exc
        return GenTLHandle(acquirer, identity, hc.TimeoutException)

    @staticmethod
    def _find(harvester: Any, serial: str) -> dict[str, Any] | None:
        for device in harvester.device_info_list:
            props = dict(getattr(device, "property_dict", {}) or {})
            if str(props.get("serial_number", "")).strip() == serial:
                return props
        return None

    def _sdk(self) -> Any:
        try:
            import harvesters.core as hc
        except Exception as exc:  # noqa: BLE001
            raise CameraUnavailableError(f"harvesters is not usable: {type(exc).__name__}: {exc}") from exc
        return hc

    def _ensure(self, producers: list[Path]) -> Any:
        """One Harvester per driver (a GenTL producer may be initialised only once per process)."""
        if self._harvester is None:
            self._harvester = self._sdk().Harvester()
        for path in producers:
            key = str(path)
            if key not in self._loaded:
                self._harvester.add_file(key)
                self._loaded.add(key)
        return self._harvester
