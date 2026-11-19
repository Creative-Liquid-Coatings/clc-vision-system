"""Shared fakes for the lane N3 suites (runtime, store, PLC). No camera hardware, deterministic.

Kept in a test_*.py module because conftest.py is outside lane N3's write scope; it defines no tests itself.
"""
from __future__ import annotations

import itertools
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import numpy as np

from clcvision.acquisition.base import Frame, FrameStatus
from clcvision.config import Settings
from clcvision.engine.contract import Execution
from clcvision.model.camera import Binding, BindingState
from clcvision.model.program import CameraRole, ChallengePartSpec, Program, ToolSpec
from clcvision.model.results import Overlay, ToolResult
from clcvision.model.status import ToolStatus, TotalStatus
from clcvision.runtime.audit import AuditServiceImpl
from clcvision.runtime.programs import ProgramServiceImpl
from clcvision.runtime.services import ServiceError
from clcvision.runtime.station import StationServiceImpl
from clcvision.store.db import Store

OK_LEVEL, NG_LEVEL, BOOM_LEVEL = 200, 60, 7


class Clock:
    """Settable clock (aware UTC datetimes) shared by every service in a test."""

    def __init__(self, start: datetime | None = None) -> None:
        self.now = start or datetime(2026, 11, 18, 10, 0).astimezone().astimezone(timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kw: float) -> None:
        self.now = self.now + timedelta(**kw)

    def set_local(self, y: int, mo: int, d: int, h: int, mi: int = 0) -> None:
        self.now = datetime(y, mo, d, h, mi).astimezone().astimezone(timezone.utc)


def image(level: int, shape: tuple[int, int] = (48, 64)) -> np.ndarray:
    img = np.full((*shape, 3), level, np.uint8)
    img[10:20, 10:30] = 255 - level
    return img


class FakeEngine:
    """Judges by image brightness: >= 128 OK, otherwise the 'clip' check is NG; level 7 raises."""

    def __init__(self) -> None:
        self.calls = 0
        self.budgets: list[int | None] = []

    def execute(self, program: Program, images: dict[str, np.ndarray], *, px_per_mm: Any = None,
                time_budget_ms: int | None = None) -> Execution:
        self.calls += 1
        self.budgets.append(time_budget_ms)
        level = int(next(iter(images.values()))[0, 0, 0])
        if level == BOOM_LEVEL:
            raise RuntimeError("tool exploded")
        ok = level >= 128
        tools = [ToolResult("locator", ToolStatus.OK, values={"score": 0.97}),
                 ToolResult("clip", ToolStatus.OK if ok else ToolStatus.NG, values={"area": 812.0 if ok else 3.0},
                            reason=None if ok else 1, message="" if ok else "clip missing",
                            overlays=[Overlay("polygon", [[1, 1], [5, 1], [5, 5]], "clip", "ok" if ok else "ng")])]
        if ok:
            return Execution(TotalStatus.OK, tools, timings_ms={"total": 3.0})
        return Execution(TotalStatus.NG, tools, first_fail="clip", reason_code=201, timings_ms={"total": 3.0})

    def render_overlays(self, img: np.ndarray, tool_results: list[ToolResult], total: Any = None) -> np.ndarray:
        out = img.copy()
        out[0:4, 0:4] = (0, 0, 255)
        return out


class FakeLibrary:
    def __init__(self, images: dict[str, np.ndarray] | None = None) -> None:
        self.images = dict(images or {})

    def load(self, image_id: str) -> np.ndarray:
        if image_id not in self.images:
            raise KeyError(image_id)
        return self.images[image_id]


class FakeFleet:
    """Bindings per role; grab behaviour per role: a level (int), a FrameStatus override, or an exception."""

    def __init__(self, clock: Clock, station: str = "station-1") -> None:
        self.clock = clock
        self.station = station
        self.bindings_: dict[str, Binding] = {}
        self.cams: list[dict[str, Any]] = []
        self.level: dict[str, int] = {}
        self.status: dict[str, FrameStatus] = {}
        self.errors: dict[str, BaseException] = {}
        self.grabs = 0
        self._ids = itertools.count(1)

    def add_camera(self, role: str, serial: str, *, state: BindingState = BindingState.VERIFIED,
                   production_allowed: bool = True, level: int = OK_LEVEL) -> None:
        self.bindings_[role] = Binding(self.station, role, serial, state, updated_at=self.clock().isoformat())
        self.cams.append({"identity": {"serial": serial, "production_allowed": production_allowed}, "reachable": True})
        self.level[role] = level

    def binding(self, station: str, role: str) -> Binding | None:
        return self.bindings_.get(role)

    def bindings(self) -> list[Binding]:
        return list(self.bindings_.values())

    def cameras(self) -> list[dict[str, Any]]:
        return list(self.cams)

    def set_binding_state(self, station: str, role: str, state: BindingState, reason: str, user: str) -> Binding:
        b = replace(self.bindings_[role], state=state, reason=reason, updated_at=self.clock().isoformat())
        self.bindings_[role] = b
        return b

    def grab(self, station: str, role: str, timeout_ms: int = 1000) -> Frame:
        self.grabs += 1
        if role in self.errors:
            raise self.errors[role]
        b = self.bindings_.get(role)
        if b is None:
            raise ServiceError("not-bound", f"role {role} not bound", "bind it")
        return Frame(image(self.level.get(role, OK_LEVEL)), next(self._ids), 0, b.serial,
                     self.status.get(role, FrameStatus.OK), settings_hash="abc123")


def make_program(number: int = 7, *, roles: tuple[str, ...] = ("main",), parts: bool = True,
                 regression: dict[str, list[Any]] | None = None) -> Program:
    if regression is None:
        regression = {"ok": ["ok1"], "ng": ["ng1"]} if len(roles) == 1 else             {"ok": [{r: "ok1" for r in roles}], "ng": [{r: "ng1" for r in roles}]}
    return Program(
        number=number, name=f"Fascia {number}",
        cameras=[CameraRole(role=r) for r in roles],
        tools=[ToolSpec(id="locator", type="locate.shape", fixture=None, camera_role=roles[0]),
               ToolSpec(id="clip", type="presence.area", camera_role=roles[0])],
        challenge_parts=[ChallengePartSpec(id="CH-100", description="golden master", expected_total=1),
                         ChallengePartSpec(id="CH-101", description="clip 1 missing", expected_total=2,
                                           expected_checks={"clip": 2})] if parts else [],
        resources={"regression": regression},
    )


class Rig:
    """A complete in-process station: store, audit, programs, fleet, engine, library, station."""

    def __init__(self, tmp_path: Path, *, mode: str = "run", roles: tuple[str, ...] = ("main",),
                 activate: bool = True, clock: Clock | None = None, parts: bool = True) -> None:
        self.clock = clock or Clock()
        self.settings = Settings(data_dir=tmp_path / "data", modbus_port=0)
        self.store = Store.for_settings(self.settings)
        self.audit = AuditServiceImpl(self.store, clock=self.clock)
        self.engine = FakeEngine()
        self.library = FakeLibrary({"ok1": image(OK_LEVEL), "ng1": image(NG_LEVEL)})
        self.programs = ProgramServiceImpl(self.store, self.audit, self.library, self.engine, clock=self.clock)
        self.fleet = FakeFleet(self.clock)
        for i, role in enumerate(roles):
            self.fleet.add_camera(role, f"SN{i + 1:04d}")
        self.program = make_program(roles=roles, parts=parts)
        if activate:
            self.program = self.activate(self.program)
        self.station = StationServiceImpl(self.settings, self.fleet, self.programs, self.store, self.audit,
                                          self.engine, self.library, clock=self.clock)
        self.station.set_mode(mode, "setup-user")

    def activate(self, program: Program, author: str = "alice", approver: str = "quinn") -> Program:
        draft = self.programs.save_draft(program, author)
        self.programs.verify(draft.number, draft.revision, author)
        self.programs.approve(draft.number, draft.revision, approver)
        return self.programs.activate(draft.number, draft.revision, approver)

    def close(self) -> None:
        self.station.close()
        self.store.close()


def wait_for(predicate: Callable[[], bool], step: Callable[[], None] | None = None, timeout: float = 3.0) -> bool:
    """Poll predicate (calling step between polls) until true or timeout; used for threaded PLC tests."""
    import time
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if step is not None:
            step()
        if predicate():
            return True
        time.sleep(0.002)
    return predicate()
