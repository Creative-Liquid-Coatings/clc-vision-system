"""teach_tool: fill a tool's parameters, limits and resources from OK (and NG) images (contract.TeachFn)."""
from __future__ import annotations

from typing import Any, Callable

import numpy as np

from ..cad.teach import teach_locate_cad, teach_silhouette
from ..model.program import Program, ToolSpec
from ..tools.common import ParamError, ToolFailure
from .contract import TeachOutcome
from .teach_core import TeachError, TeachSession
from .teach_paint import teach_color_paint  # lane PAINT-OCR
from .teach_types import (teach_blob, teach_code, teach_color_area, teach_color_id, teach_compare, teach_generic,
                          teach_pattern)

def _learn_outline(session: TeachSession, spec: ToolSpec, resources: dict[str, Any],
                   ) -> tuple[ToolSpec, dict[str, Any] | None, dict[str, Any]]:
    """lane FLASH: the part's own outline from the session's OK pictures (locator frame), with flash / short-shot
    limits from leave-one-out runs. Returns (spec with those limits, resources["good_outline"] or None, report)."""
    from ..inspect.auto_limits import good_outline_limits
    from ..tools.cad_tools import GOOD_KEY, learn_good_outline, observe_silhouette
    from .teach_core import merged_entry
    fid = str((spec.params or {}).get("cad_tool") or spec.fixture or "")
    items = []
    cad_rows = []
    for s in session.ok:
        up = (s.ctx.upstream or {}).get(fid)
        part = (up.values.get("part_number") if up is not None else None) or ""
        if s.ctx.pose is not None and part:
            items.append((s.ctx.image, s.ctx.pose, str(part)))
    if not items:
        return spec, None, {"pictures": 0, "notes": ["No OK picture was located: the good outline was not taught."]}
    learned = learn_good_outline(resources, spec, items)
    limits, notes = good_outline_limits(learned)
    for img, pose, part in items:            # the drawing compare on the same pictures (for a new tool's limits)
        st = observe_silhouette(resources, spec, img, part, pose)
        cad_rows.append({k: round(float(st[k]), 3) for k in ("out_of_view_pct", "missing_pct", "extra_pct",
                                                              "largest_missing_pct", "largest_extra_pct")})
    spec = spec.model_copy(update={"limits": {**spec.limits, **limits}})
    report = {"pictures": len(items), "parts": sorted(learned["refs"]), "spread": learned["spread"],
              "leave_one_out": learned["loo"], "cad_values": cad_rows,
              "limits": {k: v.model_dump(exclude_none=True) for k, v in limits.items()},
              "notes": learned["notes"] + notes}
    return spec, {GOOD_KEY: merged_entry(session.program, GOOD_KEY, spec.id, learned["refs"])}, report


def teach_silhouette_outline(session: TeachSession) -> TeachOutcome:
    """inspect.silhouette: the drawing compare exactly as before (cad.teach.teach_silhouette), then (lane FLASH) the
    part's own outline learned from the same OK pictures in the locator's frame, stored with the tool in
    resources["good_outline"] (tools.cad_tools.learn_good_outline), with flash / short-shot limits from
    leave-one-out runs over those pictures (inspect.auto_limits.good_outline_limits)."""
    outcome = teach_silhouette(session)
    spec, res_good, rep = _learn_outline(session, outcome.spec, {**session.resources, **outcome.resources})
    if res_good is None:
        return outcome
    report = dict(outcome.report)
    report["good_outline"] = rep
    report["warnings"] = list(report.get("warnings") or []) + list(rep["notes"])
    return TeachOutcome(spec=spec, resources={**outcome.resources, **res_good}, report=report)


def teach_good_outline(program: Program, tool_id: str, ok_images: list[dict[str, np.ndarray]]) -> TeachOutcome:
    """Studio "Teach outline from good pictures" (lane FLASH): ONLY the good-part outline and its flash / short-shot
    limits of an inspect.silhouette tool; the drawing compare (ignore regions, its limits) is left as it is."""
    spec = program.tool(tool_id)
    if spec is None or spec.type != "inspect.silhouette":
        raise TeachError("teach-wrong-tool", f"'{tool_id}' is not an outline check (inspect.silhouette).",
                         "Pick the program's outline check.")
    session = TeachSession(program, spec, ok_images, [])
    if not session.ok:
        raise TeachError("teach-no-pictures", "None of the good pictures could be used.",
                         "Use good results of this program (with the outline check's camera picture).")
    new_spec, res_good, rep = _learn_outline(session, spec, session.resources)
    if res_good is None:
        raise TeachError("teach-outline-failed", "; ".join(rep["notes"]) or "The good outline could not be taught.",
                         "Check that the locator finds the part on these pictures.")
    return TeachOutcome(spec=new_spec, resources=res_good, report={"good_outline": rep, "warnings": rep["notes"]})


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
    "inspect.silhouette": teach_silhouette_outline,  # lane FLASH: + the good-part outline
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
