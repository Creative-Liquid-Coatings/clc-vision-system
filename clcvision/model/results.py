"""Result model (lane 08 section 1 item 6; status codes in model/status.py)."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from .geometry import Pose2D
from .status import ToolStatus, TotalStatus


@dataclass
class Overlay:
    kind: str                                   # "polygon" | "polyline" | "point" | "line" | "circle" | "text"
    points: list[list[float]] = field(default_factory=list)   # image px, pixel-centred
    label: str = ""
    style: str = "info"                         # "ok" | "ng" | "warn" | "info"


@dataclass
class ToolResult:
    tool_id: str
    status: ToolStatus
    values: dict[str, Any] = field(default_factory=dict)
    reason: int | None = None
    message: str = ""          # human-readable reason
    action: str = ""           # corrective action text
    gating: bool = True
    time_ms: float = 0.0
    pose: Pose2D | None = None  # set by locating tools (part mm -> image px)
    overlays: list[Overlay] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["status"] = int(self.status)
        d["status_name"] = self.status.name
        d["pose"] = self.pose.to_dict() if self.pose else None
        return d


@dataclass
class InspectionResult:
    inspection_id: int
    part_seq: int
    program_number: int
    program_revision: int
    program_signature: int
    variant: int
    total: TotalStatus
    tools: list[ToolResult] = field(default_factory=list)
    first_fail: str | None = None
    reason_code: int | None = None          # check index x 100 + reason (lane 10 DINT 27)
    camera_serials: dict[str, str] = field(default_factory=dict)
    settings_hashes: dict[str, str] = field(default_factory=dict)
    timings_ms: dict[str, float] = field(default_factory=dict)
    started_at: str = ""
    finished_at: str = ""
    is_test: bool = False
    challenge_part: str | None = None
    evidence: dict[str, str] = field(default_factory=dict)  # camera role -> lossless image path
    source: str = ""                        # "trigger" | "replay" | "manual" | "challenge"
    # lane CAM2: camera role -> the full profile the camera ran with ({"features", "program_keys", "default_keys"}):
    # the station default part under the program's own settings (runtime/station.py default_part)
    camera_profiles: dict[str, dict[str, Any]] = field(default_factory=dict)

    context: dict[str, str] = field(default_factory=dict)  # batch snapshot at trigger time

    def passed(self) -> bool:
        return self.total == TotalStatus.OK and not self.is_test and self.challenge_part is None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["total"] = int(self.total)
        d["total_name"] = self.total.name
        d["tools"] = [t.to_dict() for t in self.tools]
        return d
