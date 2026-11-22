"""Program (recipe) schema: data, not code. Hash and PLC signature per QA lane 13 section 3.6."""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from .geometry import CircleROI, PolygonROI, RectROI


class ROISpec(BaseModel):
    """Region of interest in part millimetres (or image millimetres when the tool has no fixture)."""
    shape: Literal["rect", "circle", "polygon"] = "rect"
    cx: float = 0.0
    cy: float = 0.0
    w: float = 0.0
    h: float = 0.0
    angle_deg: float = 0.0
    r: float = 0.0
    points: list[tuple[float, float]] = Field(default_factory=list)

    def to_geometry(self):
        if self.shape == "rect":
            return RectROI(self.cx, self.cy, self.w, self.h, self.angle_deg)
        if self.shape == "circle":
            return CircleROI(self.cx, self.cy, self.r)
        return PolygonROI(tuple((float(x), float(y)) for x, y in self.points))


class Limits(BaseModel):
    lo: float | None = None
    hi: float | None = None
    unit: str = ""

    def check(self, value: float | None) -> bool:
        if value is None:
            return False
        if self.lo is not None and value < self.lo:
            return False
        if self.hi is not None and value > self.hi:
            return False
        return True


class Reason(BaseModel):
    code: int
    text: str
    action: str = ""


class ToolSpec(BaseModel):
    id: str
    type: str                         # registry key, e.g. "locate.shape", "presence.area", "edge.position"
    name: str = ""
    camera_role: str = "main"
    fixture: str | None = "locator"   # id of the locating tool whose pose this tool follows; None = image frame
    roi: ROISpec = Field(default_factory=ROISpec)
    params: dict[str, Any] = Field(default_factory=dict)
    limits: dict[str, Limits] = Field(default_factory=dict)   # judged value name -> limits
    gating: bool = True
    enabled: bool = True
    reasons: list[Reason] = Field(default_factory=list)
    cp_char: str | None = None        # control-plan characteristic this check verifies
    impl_version: str = "1"


class AimSpec(BaseModel):
    """Aimed follow-up shot (added 2026-11-21) for detail too small to resolve in the overview image, such as a code
    anywhere on a large part.

    After the overview tools ran, the PTZ camera of camera_role turns to the pose of target_tool (a locating tool on
    camera_role, for example code.find) and zooms in. It then steps the focus down from focus + focus_span to
    focus - focus_span and keeps the sharpest frame as this role's image. Finally it returns to camera_role's
    programmed settings. The step is always downwards because a PTZ webcam's focus drive has backlash: about
    200 units on the ValueHD at zoom 12000, where the decodable window is only about 100 units wide.
    Pan/tilt geometry is measured on the overview image: the view centre moves pan_px_per_deg overview px to the
    right per +1 deg Pan, and tilt_px_per_deg overview px down per +1 deg Tilt (negative when +Tilt looks up).

    Fixed taught target (added 2026-11-22 for fixture programs): with target_offset_mm set, the camera aims at that
    point of the target tool's part frame (part mm, or px when the role is not calibrated) instead of the tool's
    origin. With the locator as target_tool this is a spot taught once for a part type, such as a date sticker that
    the overview cannot see: the locator's pose carries it to wherever the part sits, and a part that is not
    located is never aimed at.
    """
    camera_role: str = "main"
    target_tool: str
    target_offset_mm: tuple[float, float] | None = None   # fixed spot in the target tool's part frame; None = origin
    zoom: int = Field(ge=0)
    focus: int | None = None                  # manual focus at that zoom; None = leave the focus as it is
    focus_span: int = Field(default=150, ge=0)
    focus_step: int = Field(default=25, gt=0)
    pan_px_per_deg: float
    tilt_px_per_deg: float
    features: dict[str, Any] = Field(default_factory=dict)   # extra settings for the zoomed shot, e.g. Gain
    average: int = Field(default=1, ge=1, le=16)   # frames averaged at the best focus (less noise and MJPEG blocking)
    focus_overshoot: int = Field(default=0, ge=0)  # focus written this far above first, so each focus move ends downwards
    settle_ms: int = Field(default=500, ge=0)                  # minimum wait after the move
    max_settle_ms: int = Field(default=8000, gt=0)             # still moving after this: no aimed image (fault 2004)

    @field_validator("pan_px_per_deg", "tilt_px_per_deg")
    @classmethod
    def _usable_scale(cls, value: float) -> float:
        if not math.isfinite(value) or abs(value) < 1e-3:
            raise ValueError("must be a finite, non-zero number of overview pixels per degree")
        return value

    @field_validator("target_offset_mm")
    @classmethod
    def _finite_offset(cls, value: tuple[float, float] | None) -> tuple[float, float] | None:
        if value is not None and not all(math.isfinite(v) for v in value):
            raise ValueError("must be two finite numbers (part x, y)")
        return value


class CameraRole(BaseModel):
    role: str = "main"
    imaging_class: str = ""
    features: dict[str, Any] = Field(default_factory=dict)   # SFNC feature values to write and verify
    strobe: dict[str, Any] = Field(default_factory=dict)
    nominal_mm_per_px: float | None = None
    aim: AimSpec | None = None        # set: this role's image is an aimed shot by another role's camera


class ChallengePartSpec(BaseModel):
    id: str                       # e.g. "CH-101"
    description: str = ""
    storage: str = ""
    expected_total: int = 2       # TotalStatus: 2 NG for a red rabbit, 1 OK for a golden master
    expected_checks: dict[str, int] = Field(default_factory=dict)   # tool id -> expected ToolStatus
    variant: int = 0


APPROVAL_FIELDS = {"state", "approved_by", "approved_at", "author", "notes", "revision_note"}


class Program(BaseModel):
    number: int
    revision: int = 1
    name: str
    part_numbers: list[str] = Field(default_factory=list)
    variants: dict[int, str] = Field(default_factory=dict)
    cameras: list[CameraRole] = Field(default_factory=lambda: [CameraRole()])
    tools: list[ToolSpec] = Field(default_factory=list)
    expressions: dict[str, str] = Field(default_factory=dict)
    challenge_parts: list[ChallengePartSpec] = Field(default_factory=list)
    max_cycle_ms: int = 1500
    resources: dict[str, Any] = Field(default_factory=dict)   # colour catalogue, template image paths...
    state: Literal["draft", "verified", "approved", "active", "retired"] = "draft"
    author: str = ""
    approved_by: str | None = None
    approved_at: str | None = None
    notes: str = ""
    revision_note: str = ""

    def canonical_json(self) -> bytes:
        """The approved base program, without approval metadata (so approval does not change the hash)."""
        data = self.model_dump(mode="json", exclude=APPROVAL_FIELDS)
        for cam in data.get("cameras") or []:
            if cam.get("aim") is None:      # added 2026-11-21: programs without an aimed shot keep their signature
                cam.pop("aim", None)
            elif cam["aim"].get("target_offset_mm") is None:   # added 2026-11-22: likewise for aims at a tool origin
                cam["aim"].pop("target_offset_mm", None)
        return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

    def content_sha256(self) -> str:
        return hashlib.sha256(self.canonical_json()).hexdigest()

    def plc_signature(self) -> int:
        return signature_from_sha256(bytes.fromhex(self.content_sha256()))

    def tool(self, tool_id: str) -> ToolSpec | None:
        return next((t for t in self.tools if t.id == tool_id), None)


def signature_from_sha256(digest: bytes) -> int:
    """First 4 bytes (big-endian) of a SHA-256 digest as a signed 32-bit DINT (QA lane 13 section 3.6)."""
    return int.from_bytes(digest[:4], "big", signed=True)


def format_signature(sig: int) -> str:
    """Display form used everywhere (HMI, logs, PLC): 16#XXXXXXXX."""
    return "16#%08X" % (sig & 0xFFFFFFFF)
