"""Versioned inspection requirements, separate from whichever tools a draft happens to contain."""
from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, TypeAdapter, ValidationError

from .program import Program
from .results import ToolResult
from .status import ToolStatus


class RequiredCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    type: str
    camera_role: str
    fixture: str | None
    minimums: dict[str, FiniteFloat]
    fixed_params: dict[str, Any] = Field(default_factory=dict)
    isolated_ng_required: bool = True  # image-quality gates ERROR rather than judging a part NG

    def preserves(self, previous: RequiredCheck) -> bool:
        """A later plan may pin additional inputs, but cannot change an established requirement."""
        return self == previous.model_copy(update={"fixed_params": self.fixed_params}) and all(
            key in self.fixed_params and self.fixed_params[key] == value
            for key, value in previous.fixed_params.items()
        )


_SCHEMA = TypeAdapter(dict[str, RequiredCheck])


def required_checks(program: Program) -> dict[str, RequiredCheck]:
    return _SCHEMA.validate_python(program.resources.get("required_checks", {}), strict=True)


def config_errors(program: Program) -> dict[str, str]:
    try:
        requirements = required_checks(program)
    except ValidationError:
        return {"_required_checks": "The required-check plan is malformed."}
    errors = {}
    for tool_id, requirement in requirements.items():
        if not requirement.isolated_ng_required and requirement.type != "quality.image":
            errors[tool_id] = "Only image-quality gates may omit an isolated NG part example."
            continue
        matches = [t for t in program.tools if t.id == tool_id]
        if len(matches) != 1:
            errors[tool_id] = f"Required check '{tool_id}' must exist exactly once."
            continue
        tool = matches[0]
        if not tool.enabled or not tool.gating:
            errors[tool_id] = f"Required check '{tool_id}' must be enabled and must affect the verdict."
        elif (tool.type, tool.camera_role, tool.fixture) != (requirement.type, requirement.camera_role, requirement.fixture):
            errors[tool_id] = f"Required check '{tool_id}' uses the wrong tool, camera role or fixture."
        elif any(key not in tool.params or tool.params[key] != value for key, value in requirement.fixed_params.items()):
            errors[tool_id] = f"Required check '{tool_id}' must retain its specified tool parameters."
        elif requirement.fixed_params.get("orientation_required") is True and not _orientation_taught(program, tool_id):
            errors[tool_id] = f"Required orientation '{tool_id}' needs at least three separated mounting holes."
        elif tool.type == "code.read" and tool.params.get("presence", "required") != "required":
            errors[tool_id] = f"Required label '{tool_id}' cannot use optional presence."
        else:
            for name, minimum in requirement.minimums.items():
                limit = tool.limits.get(name)
                if limit is None or limit.lo is None or not limit.lo >= minimum:
                    errors[tool_id] = f"Required check '{tool_id}' must have an explicit {name} minimum of at least {minimum:g}."
                    break
    return errors



def _orientation_taught(program: Program, tool_id: str) -> bool:
    from ..cad.orientation import valid

    key = "pattern_orientation" if program.tool(tool_id).type == "locate.pattern" else "cad_orientation"
    references = program.resources.get(key)
    return isinstance(references, dict) and valid(references.get(tool_id))


def result_errors(program: Program, results: Sequence[ToolResult]) -> dict[str, str]:
    """An OK verdict needs one real, enabled gating OK result for every required check."""
    errors = config_errors(program)
    if errors:
        return errors
    for tool_id, requirement in required_checks(program).items():
        matches = [r for r in results if r.tool_id == tool_id]
        if len(matches) != 1 or not matches[0].gating or matches[0].status != ToolStatus.OK:
            errors[tool_id] = f"Required check '{tool_id}' did not return a gating OK result."
        elif requirement.fixed_params.get("orientation_required") is True:
            from ..cad.orientation import MIN_HOLES

            count = matches[0].values.get("orientation_holes")
            if matches[0].pose is None or not isinstance(count, int) or count < MIN_HOLES:
                errors[tool_id] = f"Required orientation '{tool_id}' did not prove its mounting-hole geometry."
        elif requirement.type == "code.read":
            values = matches[0].values
            text, format_name = values.get("text"), values.get("format")
            pattern = requirement.fixed_params.get("expected_regex")
            formats = requirement.fixed_params.get("formats")
            if (not isinstance(text, str) or not text.strip() or not format_name
                    or (formats is not None and format_name not in formats)
                    or (pattern is not None and not re.fullmatch(pattern, text))):
                errors[tool_id] = f"Required label '{tool_id}' did not return a matching decoded payload."
    return errors
