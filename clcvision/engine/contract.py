"""Engine contract. Owned by Jarvis; do not change signatures.

Lane N2 implements:
  clcvision/engine/executor.py :: execute(program, images, *, px_per_mm=None, time_budget_ms=None) -> Execution
  clcvision/engine/teach.py    :: teach_tool(program, tool_id, ok_images, ng_images=None) -> TeachOutcome

Judgement rules (fail closed, lane 08 section 4, QA lane 12 section 3):
* Tools run in dependency order (a tool runs after the tool named in its fixture); otherwise program order.
* A tool whose fixture tool is not OK is NOT_EXECUTED (explicit, never "0").
* Disabled tools report DISABLED and never gate.
* Non-gating tools report REPORT_ONLY; their own verdict goes in values["judgement"] ("OK"/"NG").
* Unexpected exceptions inside a tool become ERROR with the exception text in message.
* Total: any gating ERROR -> NOT_EVALUATED; else any gating NG or NOT_EXECUTED -> NG; else OK.
  Exceeding time_budget_ms -> TIMEOUT (remaining tools NOT_EXECUTED).
* first_fail = id of the first gating tool (program order) that is not OK.
  reason_code = (1-based index of that tool in program.tools) * 100 + its ToolResult.reason (1..99, 0 if none).
* px_per_mm: role -> pixels per millimetre. Missing role -> 1 / CameraRole.nominal_mm_per_px when set, else 1.0
  (then ROI units are pixels).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

import numpy as np

from ..model.geometry import Pose2D
from ..model.program import Program, ToolSpec
from ..model.results import ToolResult
from ..model.status import TotalStatus


@dataclass
class Execution:
    total: TotalStatus
    tools: list[ToolResult] = field(default_factory=list)
    first_fail: str | None = None
    reason_code: int | None = None
    timings_ms: dict[str, float] = field(default_factory=dict)   # tool id -> ms, plus "total"
    values: dict[str, Any] = field(default_factory=dict)         # expression outputs: name -> value or None (Nil)
    poses: dict[str, Pose2D] = field(default_factory=dict)       # locating tool id -> part pose in image px


class ExecuteFn(Protocol):
    def __call__(self, program: Program, images: dict[str, np.ndarray], *,
                 px_per_mm: dict[str, float] | None = None,
                 time_budget_ms: int | None = None) -> Execution: ...


@dataclass
class TeachOutcome:
    spec: ToolSpec                                   # tool spec with params / limits filled in
    resources: dict[str, Any] = field(default_factory=dict)   # merged into Program.resources (templates, colours)
    report: dict[str, Any] = field(default_factory=dict)      # measured values on OK/NG images, margins, warnings


class TeachFn(Protocol):
    def __call__(self, program: Program, tool_id: str, ok_images: list[dict[str, np.ndarray]],
                 ng_images: list[dict[str, np.ndarray]] | None = None) -> TeachOutcome: ...
