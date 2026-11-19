"""Builders for programs, tool specs and contexts in tests (keeps test code about behaviour, not plumbing)."""
from __future__ import annotations

from typing import Any

import numpy as np

from ..model.geometry import Pose2D
from ..model.program import CameraRole, Limits, Program, ROISpec, ToolSpec
from ..tools.base import ToolContext


def roi_rect(cx: float, cy: float, w: float, h: float, angle_deg: float = 0.0) -> ROISpec:
    return ROISpec(shape="rect", cx=cx, cy=cy, w=w, h=h, angle_deg=angle_deg)


def roi_circle(cx: float, cy: float, r: float) -> ROISpec:
    return ROISpec(shape="circle", cx=cx, cy=cy, r=r)


def tool(tool_id: str, type_: str, roi: ROISpec, *, fixture: str | None = None, params: dict[str, Any] | None = None,
         limits: dict[str, Limits] | None = None, gating: bool = True, enabled: bool = True,
         camera_role: str = "main") -> ToolSpec:
    """ToolSpec with fixture None by default (the model's default is "locator")."""
    return ToolSpec(id=tool_id, type=type_, roi=roi, fixture=fixture, params=dict(params or {}),
                    limits=dict(limits or {}), gating=gating, enabled=enabled, camera_role=camera_role)


def program(*tools: ToolSpec, px_per_mm: float = 4.0, expressions: dict[str, str] | None = None,
            resources: dict[str, Any] | None = None) -> Program:
    return Program(number=1, name="test", cameras=[CameraRole(role="main", nominal_mm_per_px=1.0 / px_per_mm)],
                   tools=list(tools), expressions=dict(expressions or {}), resources=dict(resources or {}))


def with_outcome(prog: Program, outcome: Any) -> Program:
    """Program with a TeachOutcome applied (spec replaced, resources merged) - what the editor does."""
    tools = [outcome.spec if t.id == outcome.spec.id else t for t in prog.tools]
    return prog.model_copy(update={"tools": tools, "resources": {**prog.resources, **outcome.resources}})


def context(image: np.ndarray, spec: ToolSpec, *, px_per_mm: float = 4.0, pose: Pose2D | None = None,
            resources: dict[str, Any] | None = None) -> ToolContext:
    return ToolContext(image=image, spec=spec, pose=pose or Pose2D.identity(px_per_mm), px_per_mm=px_per_mm,
                       resources=dict(resources or {}), upstream={})


def run_tool(image: np.ndarray, spec: ToolSpec, **kwargs: Any):
    """Run one tool directly (no executor)."""
    from ..tools.base import create
    return create(spec).run(context(image, spec, **kwargs))
