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
from .genicam_profile import apply_features, controls_view

ENV_VAR = "GENICAM_GENTL64_PATH"
INSTALL_NOTE = ("No GenTL producer found (GENICAM_GENTL64_PATH and the usual install folders of Basler, Teledyne FLIR, "
                "Allied Vision, IDS, Balluff, Euresys, Hikrobot, Daheng, Cognex were searched). GigE Vision cameras "
                "such as the Cognex CIC work with the built-in GigE Vision driver; for USB3 Vision, frame grabbers or "
                "a maker's own path install its GenTL producer, e.g. Balluff Impact Acquire.")
# GenICam Bayer names are offset by one pixel from OpenCV's (verified against pylon's converter).
_BAYER = {"BayerRG8": cv2.COLOR_BayerBG2BGR, "BayerBG8": cv2.COLOR_BayerRG2BGR,
          "BayerGR8": cv2.COLOR_BayerGB2BGR, "BayerGB8": cv2.COLOR_BayerGR2BGR}
_MONO_DEEP = {"Mono10": 10, "Mono12": 12, "Mono14": 14, "Mono16": 16}


SEARCH_ENV = "CLCV_GENTL_SEARCH"
"""Set to 0 to look only at GENICAM_GENTL64_PATH (no scan of the usual install folders)."""

VENDOR_DIRS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Basler pylon", ("Basler",)),
    ("Teledyne FLIR Spinnaker", ("Teledyne\\Spinnaker", "FLIR Systems\\Spinnaker", "Point Grey Research\\Spinnaker")),
    ("Allied Vision Vimba X", ("Allied Vision",)),
    ("IDS peak", ("IDS",)),
    ("Balluff / Matrix Vision Impact Acquire", ("Balluff", "MATRIX VISION")),
    ("Euresys eGrabber", ("Euresys",)),
    ("Hikrobot MVS", ("MVS", "Hikrobot")),
    ("Daheng Galaxy", ("Daheng Imaging",)),
    ("Cognex", ("Cognex",)),
    ("Teledyne DALSA Sapera", ("Teledyne DALSA",)),
    ("The Imaging Source", ("The Imaging Source Europe GmbH",)),
    ("Matrox", ("Matrox Imaging",)),
)
"""Install folders (under Program Files, Program Files (x86) and Common Files) where makers put their GenTL
producers. Searched a few levels deep for *.cti; 32-bit producers are listed but never loaded (this is 64-bit)."""
_SKIP_DIRS = {"win32", "x86", "i86", "32bit", "cti32", "win32_i86", "lib32", "bin32", "arm64", "linux", "doc", "docs",
              "samples", "examples", "include", "help", "license"}


def program_dirs() -> list[Path]:
    seen: dict[str, Path] = {}
    for var in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)", "CommonProgramW6432", "CommonProgramFiles",
                "CommonProgramFiles(x86)"):
        value = os.environ.get(var)
        if value and Path(value).is_dir():
            seen.setdefault(str(Path(value)).lower(), Path(value))
    return list(seen.values())


def pe_machine(path: Path) -> str:
    """"x64", "x86", "arm64" or "?" from the DLL's PE header (a .cti file is a DLL)."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(4096)
        off = int.from_bytes(head[0x3C:0x40], "little")
        if head[:2] != b"MZ" or head[off:off + 4] != b"PE\x00\x00":
            return "?"
        machine = int.from_bytes(head[off + 4:off + 6], "little")
    except (OSError, ValueError):
        return "?"
    return {0x8664: "x64", 0x14C: "x86", 0xAA64: "arm64"}.get(machine, "?")


_INSTALL_CACHE: dict[str, tuple[float, list[dict]]] = {}
INSTALL_CACHE_S = 60.0


def install_producers(roots: list[Path] | None = None, *, max_depth: int = 6, budget_s: float = 1.5) -> list[dict]:
    """GenTL producers found in the makers' usual install folders: [{path, vendor, machine}]. The default search is
    cached for a minute (driver info is asked for on every page refresh)."""
    import time as _time
    if roots is None:
        hit = _INSTALL_CACHE.get("default")
        if hit is not None and _time.monotonic() - hit[0] < INSTALL_CACHE_S:
            return list(hit[1])
        found = _install_walk(program_dirs(), max_depth, budget_s)
        _INSTALL_CACHE["default"] = (_time.monotonic(), found)
        return list(found)
    return _install_walk(roots, max_depth, budget_s)


def _install_walk(roots: list[Path], max_depth: int, budget_s: float) -> list[dict]:
    import time as _time
    deadline = _time.monotonic() + budget_s
    found: list[dict] = []
    for base in roots:
        for vendor, subdirs in VENDOR_DIRS:
            for sub in subdirs:
                top = base / sub
                if not top.is_dir():
                    continue
                for dirpath, dirnames, filenames in os.walk(top):
                    depth = len(Path(dirpath).relative_to(top).parts)
                    dirnames[:] = [d for d in dirnames if d.lower() not in _SKIP_DIRS and depth < max_depth]
                    for name in filenames:
                        if name.lower().endswith(".cti"):
                            path = Path(dirpath) / name
                            found.append({"path": path, "vendor": vendor, "machine": pe_machine(path)})
                    if _time.monotonic() > deadline:
                        return found
    return found


def find_producers(value: str | None = None, *, roots: list[Path] | None = None) -> list[Path]:
    """64-bit GenTL producers: the ones listed by GENICAM_GENTL64_PATH (directories are searched for *.cti) and, when
    value is None, the ones in the makers' usual install folders. An explicit value means "exactly this list"."""
    if value is not None:
        return _listed(value)
    found = _listed(os.environ.get(ENV_VAR, ""))
    if os.environ.get(SEARCH_ENV, "1").strip().lower() not in ("0", "false", "no", "off"):
        found += [p["path"] for p in install_producers(roots) if p["machine"] in ("x64", "?")]
    unique: dict[str, Path] = {}
    for path in found:
        unique.setdefault(str(path.resolve()).lower(), path)
    return list(unique.values())


def producer_report(roots: list[Path] | None = None) -> list[dict]:
    """Every producer found, where it came from and whether this 64-bit app can load it (Cameras page)."""
    out: dict[str, dict] = {}
    for path in _listed(os.environ.get(ENV_VAR, "")):
        out[str(path.resolve()).lower()] = {"path": str(path), "file": path.name, "vendor": _vendor_of(path),
                                            "source": ENV_VAR, "machine": pe_machine(path)}
    if os.environ.get(SEARCH_ENV, "1").strip().lower() not in ("0", "false", "no", "off"):
        for p in install_producers(roots):
            out.setdefault(str(p["path"].resolve()).lower(), {"path": str(p["path"]), "file": p["path"].name,
                                                               "vendor": p["vendor"], "source": "install folder",
                                                               "machine": p["machine"]})
    for item in out.values():
        item["usable"] = item["machine"] in ("x64", "?")
    return sorted(out.values(), key=lambda i: (not i["usable"], i["vendor"], i["file"].lower()))


def _vendor_of(path: Path) -> str:
    text = str(path).lower()
    for vendor, subdirs in VENDOR_DIRS:
        if any(s.lower() in text for s in subdirs):
            return vendor
    return ""


def _listed(raw: str) -> list[Path]:
    """Producer files listed in a GENICAM_GENTL64_PATH-style value (directories are searched for *.cti)."""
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

    def limits(self, name: str) -> tuple[float, float] | None:
        try:
            node = self._node(name)
            return float(node.min), float(node.max)
        except Exception:  # noqa: BLE001
            return None

    def entries(self, name: str) -> list[str]:
        try:
            node = self._node(name)
            return [str(s) for s in node.symbolics]
        except Exception:  # noqa: BLE001
            return []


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

    def controls(self) -> dict[str, Any]:
        """Settings this camera supports (live view panel)."""
        with self._lock:
            self._check_open()
            return controls_view(_GenApiNodes(self._ia.remote_device.node_map), device=self.identity.model,
                                 path=self.identity.interface or "")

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
