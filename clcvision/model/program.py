"""Program (recipe) schema: data, not code. Hash and PLC signature per QA lane 13 section 3.6."""
from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from pydantic import BaseModel, Field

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


class CameraRole(BaseModel):
    role: str = "main"
    imaging_class: str = ""
    features: dict[str, Any] = Field(default_factory=dict)   # SFNC feature values to write and verify
    strobe: dict[str, Any] = Field(default_factory=dict)
    nominal_mm_per_px: float | None = None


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
