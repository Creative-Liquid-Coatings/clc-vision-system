"""Inspection engine: executes a Program on images (lane N2).

Public API: execute (contract.ExecuteFn), teach_tool (contract.TeachFn), render_overlays, tool_types,
check_expression, TeachError. Importing the engine imports every tool module, so registration happens.
"""
from .. import tools  # noqa: F401  (registers every tool type)
from .catalog import tool_types
from .executor import execute
from .expressions import ExpressionError, check_expression
from .render import render_overlays
from .teach import TEACHABLE_TYPES, teach_tool
from .teach_core import TeachError

__all__ = ["execute", "teach_tool", "render_overlays", "tool_types", "check_expression", "ExpressionError",
           "TeachError", "TEACHABLE_TYPES"]
