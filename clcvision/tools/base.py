"""Tool contract. Owned by Jarvis; do not change signatures.

A tool turns (image, fixture pose, spec) into a ToolResult. Locating tools set ToolResult.pose.
Tools never raise for bad images: they return ERROR or NG with a reason. Unexpected exceptions are
caught by the executor and reported as ERROR (fail closed).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

import numpy as np

from ..model.geometry import Pose2D
from ..model.program import ToolSpec
from ..model.results import ToolResult


@dataclass
class ToolContext:
    image: np.ndarray                 # frame image: BGR uint8, mono uint8 or mono uint16
    spec: ToolSpec
    pose: Pose2D                      # part mm -> image px (Pose2D.identity(px_per_mm) when fixture is None)
    px_per_mm: float
    resources: dict[str, Any] = field(default_factory=dict)   # program resources (catalogues, templates)
    upstream: dict[str, ToolResult] = field(default_factory=dict)  # earlier results by tool id


class Tool(Protocol):
    def run(self, ctx: ToolContext) -> ToolResult: ...


ToolFactory = Callable[[ToolSpec], Tool]
_REGISTRY: dict[str, ToolFactory] = {}


def register(type_name: str):
    def deco(factory: ToolFactory) -> ToolFactory:
        _REGISTRY[type_name] = factory
        return factory
    return deco


def create(spec: ToolSpec) -> Tool:
    try:
        factory = _REGISTRY[spec.type]
    except KeyError as exc:
        raise KeyError(f"unknown tool type {spec.type!r}; registered: {sorted(_REGISTRY)}") from exc
    return factory(spec)


def registered_types() -> list[str]:
    return sorted(_REGISTRY)
