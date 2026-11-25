"""teach_tool: fill a tool's parameters, limits and resources from OK (and NG) images (contract.TeachFn)."""
from __future__ import annotations

from typing import Callable

import numpy as np

from ..cad.teach import teach_locate_cad, teach_silhouette
from ..model.program import Program
from ..tools.common import ParamError, ToolFailure
from .contract import TeachOutcome
from .teach_core import TeachError, TeachSession
from .teach_paint import teach_color_paint  # lane PAINT-OCR
from .teach_types import (teach_blob, teach_code, teach_color_area, teach_color_id, teach_compare, teach_generic,
                          teach_pattern)

def _teach_surface_variation(session: TeachSession) -> TeachOutcome:
    """Learned surface (surface.variation): imported on use - the tool module is large and imports the engine's
    helpers itself."""
    from ..tools.surface import teach_surface_variation
    return teach_surface_variation(session)


TEACHERS: dict[str, Callable[[TeachSession], TeachOutcome]] = {
    "locate.pattern": teach_pattern,
    "locate.blob": teach_blob,
    "presence.area": teach_generic,
    "presence.blob_count": teach_generic,
    "presence.pattern_count": teach_generic,
    "code.summary": teach_generic,
    "edge.position": teach_generic,
    "edge.width": teach_generic,
    "measure.circle": teach_generic,
    "quality.image": teach_generic,
    "color.id": teach_color_id,
    "color.area": teach_color_area,
    "code.read": teach_code,
    "compare.template": teach_compare,
    "surface.variation": lambda session: _teach_surface_variation(session),   # lane DEFECT, 2026-11-25
    "color.paint": teach_color_paint,          # lane PAINT-OCR
    "locate.cad": teach_locate_cad,
    "inspect.silhouette": teach_silhouette,
}
TEACHABLE_TYPES = frozenset(TEACHERS)


def teach_tool(program: Program, tool_id: str, ok_images: list[dict[str, np.ndarray]],
               ng_images: list[dict[str, np.ndarray]] | None = None) -> TeachOutcome:
    """Teach one tool. Upstream fixture tools run first (on every image) to give the pose.

    Returns the new ToolSpec, the resource keys it changed (complete merged values) and a report with the
    measured values on OK / NG images, margins and warnings. Raises TeachError (a ServiceError) for
    expected refusals: unknown tool, no OK images, fixture failing on an OK image, unmeasurable OK image."""
    spec = program.tool(tool_id)
    if spec is None:
        raise TeachError("teach-unknown-tool", f"no tool '{tool_id}' in the program", "Save the tool first.")
    teacher = TEACHERS.get(spec.type)
    if teacher is None:
        raise TeachError("teach-not-supported", f"tool type '{spec.type}' has no teach procedure",
                         "Set its parameters and limits by hand.")
    if not ok_images:
        raise TeachError("teach-no-ok-images", "teaching needs at least one OK image",
                         "Capture or select known-good parts.")
    try:
        return teacher(TeachSession(program, spec, list(ok_images), list(ng_images or [])))
    except ToolFailure as exc:
        raise TeachError("teach-failed", f"{tool_id}: {exc.detail or 'tool failure'} (reason {exc.reason})",
                         "Check the ROI and the images, then teach again.") from exc
    except ParamError as exc:
        raise TeachError("teach-params", f"{tool_id}: {exc}", "Correct the tool parameters first.") from exc
