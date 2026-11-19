"""Driver contract (lane 06 section 4.1; lane 14 section 4.3-4.4). Owned by Jarvis; do not change signatures."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Protocol, runtime_checkable

import numpy as np

from ..model.camera import CameraIdentity, CameraInfo, CameraProfile, DriverInfo


class FrameStatus(IntEnum):
    OK = 0
    INCOMPLETE = 1
    TIMEOUT = 2
    SEQUENCE_GAP = 3
    CONFIG_MISMATCH = 4
    NON_PRODUCTION = 5     # e.g. webcam or replay: fine for development, never passes production


@dataclass
class Frame:
    image: np.ndarray
    frame_id: int
    timestamp_ns: int
    camera_serial: str
    status: FrameStatus = FrameStatus.OK
    settings_hash: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def usable_for_production(self) -> bool:
        return self.status == FrameStatus.OK


@dataclass
class AppliedSettings:
    requested: dict[str, Any]
    read_back: dict[str, Any]
    mismatches: dict[str, tuple[Any, Any]]
    settings_sha256: str

    @property
    def ok(self) -> bool:
        return not self.mismatches


@runtime_checkable
class CameraHandle(Protocol):
    identity: CameraIdentity

    def apply_profile(self, profile: CameraProfile) -> AppliedSettings: ...

    def grab(self, timeout_ms: int = 1000) -> Frame: ...

    def close(self) -> None: ...


@runtime_checkable
class CameraDriver(Protocol):
    driver_id: str

    def info(self) -> DriverInfo: ...

    def discover(self) -> list[CameraInfo]: ...

    def open(self, serial: str) -> CameraHandle: ...
