"""Driver registry: builds every acquisition driver, isolates their failures and bounds discovery time.

Why: the old application hung or crashed its camera page when one SDK misbehaved. Here each driver is
optional (a missing SDK becomes DriverInfo(installed=False) with a repair note), every discovery runs on its own
thread with its own wall-clock limit, and an exception in one driver never hides the cameras of another.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ..model.camera import CameraIdentity, CameraInfo, DriverInfo
from .base import CameraDriver, CameraHandle
from .common import CameraUnavailableError, TimedCall

DISCOVERY_LIMIT_S: dict[str, float] = {"replay": 2.0, "synthetic": 2.0, "uvc": 3.5, "pylon": 8.0, "gentl": 8.0,
                                       "netcam": 6.0, "gige": 4.0, "insight": 4.0, "folder": 2.0}
"""Per-driver discovery limits. UVC probing has its own 3 s budget inside the driver."""

DEFAULT_LIMIT_S = 5.0

PRIORITY: tuple[str, ...] = ("pylon", "gentl", "gige", "uvc", "insight", "netcam", "folder", "synthetic", "replay")
"""Vendor SDKs (pylon, a maker's GenTL producer) come before the built-in GigE Vision driver for the same serial: the
maker's path is the better-proven one when it is installed."""
FIND_LIMIT_S = 3.0
"""Per-driver limit of the Cameras page "Find cameras" scan (all drivers run in parallel)."""
DEV_DRIVERS = frozenset({"synthetic", "replay"})


def dev_cameras_enabled() -> bool:
    """Synthetic and image-folder cameras exist only on development instances and in automated tests
    (environment CLCV_DEV_CAMERAS=1). A real station never lists them."""
    return os.environ.get("CLCV_DEV_CAMERAS", "").strip().lower() in ("1", "true", "yes", "on")
"""When two drivers report the same serial (a Basler camera seen by pylon and by a GenTL producer), the
earlier driver in this list owns it: the vendor SDK gives better diagnostics than the generic path."""


@dataclass(frozen=True)
class DiscoveryReport:
    """Outcome of one driver's last discovery (shown on the driver-readiness page)."""
    driver_id: str
    ok: bool
    count: int
    seconds: float
    error: str = ""


class UnavailableDriver:
    """Stand-in for a driver whose module could not be imported or constructed."""

    def __init__(self, driver_id: str, label: str, reason: str) -> None:
        self.driver_id = driver_id
        self._label = label
        self._reason = reason

    def info(self) -> DriverInfo:
        return DriverInfo(driver_id=self.driver_id, label=self._label, installed=False, ready=False,
                          notes=self._reason)

    def discover(self) -> list[CameraInfo]:
        return []

    def open(self, serial: str) -> CameraHandle:
        raise CameraUnavailableError(f"{self._label} is not available: {self._reason}")


def _build_replay(settings: Any) -> CameraDriver:
    from .replay import ReplayDriver
    return ReplayDriver(Path(settings.data_dir))


def _build_synthetic(settings: Any) -> CameraDriver:
    from .replay import SyntheticDriver
    return SyntheticDriver()


def _build_ptzsim(settings: Any) -> CameraDriver:
    """PTZ simulator (lane PTZ): development instances only, and only with CLCV_PTZ_SIM=1 as well."""
    from ..ptz.sim import PtzSimDriver
    return PtzSimDriver()


def _build_uvc(settings: Any) -> CameraDriver:
    if sys.platform == "darwin":
        from .uvc_macos import MacUVCDriver
        return MacUVCDriver()
    if sys.platform.startswith("linux"):
        from .uvc_linux import LinuxUVCDriver
        return LinuxUVCDriver()
    from .uvc import UVCDriver
    return UVCDriver()


def _build_netcam(settings: Any) -> CameraDriver:
    from .netcam import NetCamDriver
    return NetCamDriver(Path(settings.data_dir) / "fleet" / "network_cameras.json")


def _build_pylon(settings: Any) -> CameraDriver:
    from .pylon import PylonDriver
    return PylonDriver()


def _build_gentl(settings: Any) -> CameraDriver:
    from .gentl import GenTLDriver
    return GenTLDriver()


def _build_gige(settings: Any) -> CameraDriver:
    try:
        from .gige.driver import GigEVisionDriver
    except ImportError as exc:
        raise ImportError(f"the built-in GigE Vision driver is not part of this build yet ({exc})") from exc
    return GigEVisionDriver(Path(settings.data_dir))


def _build_insight(settings: Any) -> CameraDriver:
    from .insight import InSightDriver
    return InSightDriver(Path(settings.data_dir) / "fleet" / "insight_cameras.json")


def _build_folder(settings: Any) -> CameraDriver:
    from .folder import WatchFolderDriver
    return WatchFolderDriver(Path(settings.data_dir) / "fleet" / "watch_folders.json")


_BUILDERS: tuple[tuple[str, str, Callable[[Any], CameraDriver]], ...] = (
    ("replay", "Replay folders", _build_replay),
    ("synthetic", "Synthetic test camera (development only)", _build_synthetic),
    ("ptzsim", "PTZ simulator (development only)", _build_ptzsim),
    ("uvc", "USB cameras (UVC)", _build_uvc),
    ("netcam", "IP cameras (HTTP snapshot / MJPEG / RTSP)", _build_netcam),
    ("pylon", "Basler pylon (GigE / USB3 Vision)", _build_pylon),
    ("gentl", "GenTL producers (GenICam)", _build_gentl),
    ("gige", "GigE Vision cameras (built-in, any maker)", _build_gige),
    ("insight", "Cognex In-Sight (Native Mode)", _build_insight),
    ("folder", "Watch folders (pictures saved by another device)", _build_folder),
)


class DriverRegistry:
    """All acquisition drivers of this station, keyed by driver_id."""

    def __init__(self, settings: Any, *, drivers: Iterable[CameraDriver] | None = None,
                 limits: Mapping[str, float] | None = None) -> None:
        self._settings = settings
        built = list(drivers) if drivers is not None else self._build_default(settings)
        self._drivers: dict[str, CameraDriver] = {d.driver_id: d for d in built}
        self._limits = {**DISCOVERY_LIMIT_S, **(dict(limits) if limits else {})}
        self._calls = {driver_id: TimedCall(f"discover-{driver_id}") for driver_id in self._drivers}
        self._lock = threading.Lock()
        self._reports: dict[str, DiscoveryReport] = {}

    @staticmethod
    def _build_default(settings: Any) -> list[CameraDriver]:
        drivers: list[CameraDriver] = []
        for driver_id, label, build in _BUILDERS:
            if driver_id in DEV_DRIVERS and not dev_cameras_enabled():
                continue            # synthetic / image-folder cameras: development and automated tests only
            if driver_id == "ptzsim" and not (dev_cameras_enabled() and os.environ.get("CLCV_PTZ_SIM") == "1"):
                continue
            try:
                drivers.append(build(settings))
            except Exception as exc:  # noqa: BLE001 - any import/constructor failure means "not installed"
                drivers.append(UnavailableDriver(driver_id, label, f"{type(exc).__name__}: {exc}"))
        return drivers

    def driver(self, driver_id: str) -> CameraDriver | None:
        return self._drivers.get(driver_id)

    def driver_ids(self) -> list[str]:
        return list(self._drivers)

    def infos(self) -> list[DriverInfo]:
        """DriverInfo of every driver; a failing info() is reported, not raised."""
        out: list[DriverInfo] = []
        for driver_id, driver in self._drivers.items():
            try:
                out.append(driver.info())
            except Exception as exc:  # noqa: BLE001 - isolation is the point
                out.append(DriverInfo(driver_id=driver_id, label=driver_id, installed=False, ready=False,
                                      notes=f"info() failed: {type(exc).__name__}: {exc}"))
        return out

    def reports(self) -> list[DiscoveryReport]:
        with self._lock:
            return [self._reports[d] for d in self._drivers if d in self._reports]

    def discover_driver(self, driver_id: str) -> list[CameraInfo]:
        """Discovery of one driver under its time limit; failures yield [] and a DiscoveryReport."""
        driver = self._drivers.get(driver_id)
        if driver is None:
            return []
        return self._discover_one(driver_id, driver)

    def discover_all(self) -> list[CameraInfo]:
        """Run every driver's discovery in parallel; total time is bounded by the slowest limit."""
        found: dict[str, list[CameraInfo]] = {}

        def work(driver_id: str, driver: CameraDriver) -> None:
            found[driver_id] = self._discover_one(driver_id, driver)

        threads = [threading.Thread(target=work, args=item, name=f"clcv-discover-{item[0]}", daemon=True)
                   for item in self._drivers.items()]
        start = time.monotonic()
        for t in threads:
            t.start()
        budget = max((self._limit(d) for d in self._drivers), default=0.0) + 1.0
        for t in threads:
            t.join(max(0.0, start + budget - time.monotonic()))
        return self._merge(found)

    def discover_each(self, driver_ids: Iterable[str] | None = None, *,
                      limit_s: float | None = None) -> dict[str, list[CameraInfo] | None]:
        """Discovery of several drivers in parallel, NOT merged (the Find cameras page shows who saw what).
        Each driver gets min(its limit, limit_s); a driver that failed or did not answer in time maps to None."""
        ids = [d for d in (driver_ids if driver_ids is not None else self._drivers) if d in self._drivers]
        found: dict[str, list[CameraInfo] | None] = {d: None for d in ids}

        def work(driver_id: str) -> None:
            cams = self._discover_one(driver_id, self._drivers[driver_id], limit_s=limit_s)
            report = self._reports.get(driver_id)
            found[driver_id] = cams if report is None or report.ok else None

        threads = [threading.Thread(target=work, args=(d,), name=f"clcv-find-{d}", daemon=True) for d in ids]
        start = time.monotonic()
        for t in threads:
            t.start()
        budget = max((min(self._limit(d), limit_s or self._limit(d)) for d in ids), default=0.0) + 0.5
        for t in threads:
            t.join(max(0.0, start + budget - time.monotonic()))
        return dict(found)

    def open(self, identity: CameraIdentity) -> CameraHandle:
        """Open a camera through the driver that discovered it (never by index)."""
        driver = self._drivers.get(identity.driver_id)
        if driver is None:
            raise CameraUnavailableError(f"no acquisition driver {identity.driver_id!r} on this station")
        return driver.open(identity.serial)

    def _limit(self, driver_id: str) -> float:
        return float(self._limits.get(driver_id, DEFAULT_LIMIT_S))

    def _discover_one(self, driver_id: str, driver: CameraDriver, *, limit_s: float | None = None) -> list[CameraInfo]:
        start = time.monotonic()
        limit = self._limit(driver_id) if limit_s is None else min(self._limit(driver_id), float(limit_s))
        try:
            cameras = self._calls[driver_id].run(driver.discover, limit)
            valid = [c for c in cameras if isinstance(c, CameraInfo) and c.identity.driver_id == driver_id]
            error = "" if len(valid) == len(cameras) else f"{len(cameras) - len(valid)} malformed entries dropped"
            report = DiscoveryReport(driver_id, not error, len(valid), round(time.monotonic() - start, 3), error)
        except Exception as exc:  # noqa: BLE001 - one broken driver never breaks discovery
            valid = []
            report = DiscoveryReport(driver_id, False, 0, round(time.monotonic() - start, 3),
                                     f"{type(exc).__name__}: {exc}")
        with self._lock:
            self._reports[driver_id] = report
        return valid

    def _merge(self, found: Mapping[str, list[CameraInfo]]) -> list[CameraInfo]:
        """One entry per serial; the highest-priority driver wins, the others are listed in details."""
        order = [d for d in PRIORITY if d in found] + [d for d in found if d not in PRIORITY]
        merged: dict[str, CameraInfo] = {}
        for driver_id in order:
            for info in found[driver_id]:
                serial = info.identity.serial
                if serial not in merged:
                    merged[serial] = info
                    continue
                first = merged[serial]
                also = list(first.details.get("also_seen_by", [])) + [driver_id]
                merged[serial] = replace(first, details={**first.details, "also_seen_by": also})
        return list(merged.values())
