"""Service facade used by the web layer. Owned by Jarvis; do not change signatures.

Lanes implement these Protocols in their own modules; clcvision/app_context.py (written at integration)
assembles the real implementations. The web lane uses in-memory fakes (clcvision/web/fakes.py) until then.
Every method may raise ServiceError(code, message, action) for an expected refusal; the web layer turns it
into HTTP 409 with {"error": code, "message": ..., "action": ...}. Anything else is a 500.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from ..acquisition.base import AppliedSettings, CameraHandle, Frame
from ..model.camera import Binding, BindingState, CameraInfo, CameraProfile, DriverInfo, HealthSample
from ..model.program import Program
from ..model.results import InspectionResult


class ServiceError(Exception):
    """Expected refusal (e.g. approver == author, camera not bound). code is a short slug."""

    def __init__(self, code: str, message: str, action: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.action = action

    def to_dict(self) -> dict[str, str]:
        return {"error": self.code, "message": self.message, "action": self.action}


class FleetService(Protocol):
    def drivers(self) -> list[DriverInfo]: ...
    def discover(self) -> list[CameraInfo]: ...
    def cameras(self) -> list[dict[str, Any]]: ...      # identity + binding + last health, JSON-ready
    def bindings(self) -> list[Binding]: ...
    def binding(self, station: str, role: str) -> Binding | None: ...
    def bind(self, station: str, role: str, serial: str, user: str) -> Binding: ...
    def accept_replacement(self, station: str, role: str, serial: str, user: str) -> Binding: ...
    def set_binding_state(self, station: str, role: str, state: BindingState, reason: str, user: str) -> Binding: ...
    def open(self, station: str, role: str) -> CameraHandle: ...          # cached; raises ServiceError if unavailable
    def grab(self, station: str, role: str, timeout_ms: int = 1000) -> Frame: ...
    def snapshot(self, serial: str) -> Frame: ...                          # preview of any discovered camera
    def apply_profile(self, station: str, role: str, profile: CameraProfile) -> AppliedSettings: ...
    def health(self, station: str) -> list[HealthSample]: ...
    def close_all(self) -> None: ...


class ProgramService(Protocol):
    def list(self) -> list[Program]: ...                                   # latest revision of each number
    def revisions(self, number: int) -> list[Program]: ...
    def get(self, number: int, revision: int | None = None) -> Program: ...   # None = active, else latest
    def save_draft(self, program: Program, user: str, *, new_revision: bool = False) -> Program: ...
    # editing a non-draft creates revision+1; new_revision=True always creates latest+1 as a draft (lane TUNE)
    def verify(self, number: int, revision: int, user: str) -> dict[str, Any]: ...  # regression on its image sets
    def approve(self, number: int, revision: int, user: str, *, expected_review: str | None = None) -> Program: ...   # approver must not be the author
    def activate(self, number: int, revision: int, user: str) -> Program: ...
    def diff(self, number: int, rev_a: int, rev_b: int) -> dict[str, Any]: ...


class StationService(Protocol):
    def status(self) -> dict[str, Any]: ...   # state, mode, active program, ready flags, not-ready reasons, counters
    def set_mode(self, mode: str, user: str) -> dict[str, Any]: ...   # "production" | "test"
    def trigger(self, *, source: str = "software", part_seq: int | None = None, test: bool = False,
                challenge_part: str | None = None) -> InspectionResult: ...
    def run_on_images(self, program_number: int, images: dict[str, str], *, revision: int | None = None,
                      source: str = "replay") -> InspectionResult: ...   # images: role -> library image id
    def results(self, limit: int = 100, offset: int = 0, filters: dict[str, Any] | None = None) -> list[InspectionResult]: ...
    def result(self, inspection_id: int) -> InspectionResult: ...
    def reset_counters(self, user: str) -> dict[str, Any]: ...


class ChallengeService(Protocol):
    def status(self) -> dict[str, Any]: ...      # required?, why, last pass, due
    def catalogue(self, program_number: int) -> list[dict[str, Any]]: ...
    def run(self, part_id: str, user: str, image_id: str | None = None) -> dict[str, Any]: ...
    def records(self, limit: int = 50) -> list[dict[str, Any]]: ...


class PlcService(Protocol):
    def snapshot(self) -> dict[str, Any]: ...    # decoded input/output assemblies, heartbeat ages, connection state
    def virtual_plc(self, action: str, **kwargs: Any) -> dict[str, Any]: ...   # demo PLC: arm, trigger, ack, load, reset...
    def fault_table(self) -> list[dict[str, Any]]: ...
    def tag_export(self) -> dict[str, str]: ...  # filename -> text (UDT .L5X fragments, tag CSV, Modbus map CSV)


class AuditService(Protocol):
    def log(self, event: str, user: str, details: dict[str, Any] | None = None) -> None: ...
    def recent(self, limit: int = 100) -> list[dict[str, Any]]: ...
    def verify_chain(self) -> dict[str, Any]: ...   # {"ok": bool, "entries": n, "first_bad": id | None}


class ImageLibrary(Protocol):
    """Images for teaching, replay and regression: legacy imports, uploads, captured evidence."""
    def collections(self) -> list[dict[str, Any]]: ...             # {"id","label","count","kind"}
    def list(self, collection: str | None = None, limit: int = 500) -> list[dict[str, Any]]: ...
    def get(self, image_id: str) -> dict[str, Any]: ...            # meta incl. "path", "width", "height", "label"
    def load(self, image_id: str): ...                             # numpy BGR/mono image
    def add(self, data: bytes, filename: str, collection: str, label: str = "", user: str = "") -> dict[str, Any]: ...
    def set_label(self, image_id: str, label: str, user: str) -> dict[str, Any]: ...   # "ok" | "ng" | "" (unlabelled)


@dataclass
class AppContext:
    fleet: FleetService
    programs: ProgramService
    station: StationService
    challenges: ChallengeService
    plc: PlcService
    audit: AuditService
    library: ImageLibrary
    settings: Any
    engine: Any = None        # module-like object with execute() and teach_tool() (clcvision.engine)
