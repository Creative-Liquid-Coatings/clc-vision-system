"""Camera-side records (QA lane 13 section 3.7 unified model; lane 14 section 4.4)."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class BindingState(str, Enum):
    PENDING = "PENDING"        # new or swapped camera: hold, nothing passes
    CALIBRATED = "CALIBRATED"
    CHALLENGED = "CHALLENGED"
    VERIFIED = "VERIFIED"      # only state in which production results may pass
    FAULT = "FAULT"


class IdentityStrength(str, Enum):
    STRONG = "strong"   # GenICam serial (+ MAC)
    WEAK = "weak"       # UVC device path / no serial: development only, never production


@dataclass(frozen=True)
class CameraIdentity:
    serial: str                  # GenICam DeviceSerialNumber; UVC: stable hash of the device path
    vendor: str
    model: str
    driver_id: str               # "pylon" | "gentl" | "uvc" | "replay" | ...
    mac: str | None = None
    firmware: str | None = None
    user_id: str | None = None   # GenICam DeviceUserID
    ip: str | None = None
    interface: str | None = None  # NIC name or USB device path
    strength: IdentityStrength = IdentityStrength.STRONG
    production_allowed: bool = True


@dataclass(frozen=True)
class ImagingClass:
    """The optics + light + scale contract that tool limits and AI models bind to (never a serial)."""
    id: str
    sensor: str
    lens: str
    working_distance_mm: float
    mm_per_px: float
    lighting: str
    pixel_format: str = "Mono8"
    notes: str = ""


@dataclass
class CameraProfile:
    """Per program x camera role. Written to the camera (UserSet1), read back and hashed on every connect."""
    role: str
    imaging_class: str
    features: dict[str, Any] = field(default_factory=dict)   # SFNC names: ExposureTime, Gain, PixelFormat, TriggerMode...
    strobe: dict[str, Any] = field(default_factory=dict)

    def settings_sha256(self) -> str:
        blob = json.dumps({"features": self.features, "strobe": self.strobe},
                          sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
        return hashlib.sha256(blob).hexdigest()


@dataclass
class CalibrationRecord:
    """Per camera serial + lens + station geometry."""
    serial: str
    lens: str
    station: str
    mm_per_px: float
    distortion: dict[str, Any] = field(default_factory=dict)
    method: str = "scale"          # "scale" | "checkerboard" | "nest-target"
    created_at: str = ""
    valid_until: str | None = None
    residual_px: float | None = None


@dataclass
class Binding:
    """Station x role -> camera serial."""
    station: str
    role: str
    serial: str
    state: BindingState = BindingState.PENDING
    updated_at: str = ""
    reason: str = ""

    @property
    def key(self) -> str:
        return f"{self.station}/{self.role}"


@dataclass
class HealthBaseline:
    binding_key: str
    reference_image: str
    focus_edge_rise_px: float | None = None
    focus_tenengrad: float | None = None
    tile_mean: float | None = None
    tile_lab: tuple[float, float, float] | None = None
    fiducial: dict[str, float] | None = None     # {"x": px, "y": px, "theta_deg": deg}
    mm_per_px: float | None = None


@dataclass
class HealthSample:
    binding_key: str
    timestamp: str
    metrics: dict[str, float] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    faults: list[str] = field(default_factory=list)

    def ok(self) -> bool:
        return not self.faults


@dataclass(frozen=True)
class DriverInfo:
    driver_id: str
    label: str
    installed: bool
    ready: bool
    version: str = ""
    notes: str = ""
    production: bool = True


@dataclass(frozen=True)
class CameraInfo:
    identity: CameraIdentity
    reachable: bool = True
    status: str = "ok"     # "ok" | "wrong-subnet" | "in-use" | "not-detected" | "weak-identity"
    details: dict[str, Any] = field(default_factory=dict)
