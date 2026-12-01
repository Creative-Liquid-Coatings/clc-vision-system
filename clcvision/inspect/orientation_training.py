"""Review the orientation evidence in a training photo before accepting it as a reference."""
from __future__ import annotations

from typing import Any

import cv2
import numpy as np

from ..cad.orientation import HOLE_MIN_SCORE, MIN_HOLES, RIVAL_MARGIN, select, teach, valid
from ..model.geometry import Pose2D
from ..model.program import Limits
from ..tools.common import FrameImage


class OrientationViewError(ValueError):
    """The training photo needs a clearer view; no program was taught from it."""


def map_sites(features: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Read opening candidates, never the label, paint, or installed clips."""
    sites = []
    for feature in features:
        if feature["type"] != "hole" or feature["subtype"] != "round":
            continue
        x, y = feature["center"]
        diameter = feature["details"].get("diameter_px") or min(feature["size_px"])
        sites.append({"id": feature["id"], "kind": "hole", "x": x, "y": y,
                      "radius_mm": diameter / 2, "px_per_mm": 1.0})
    return sites


def review_view(image: np.ndarray, sites: list[dict[str, Any]], outline: np.ndarray) -> dict[str, Any]:
    """Require a visible, asymmetric constellation; this is not physical left/right qualification."""
    gray = FrameImage(image).gray_u8()
    h, w = gray.shape
    outline = np.asarray(outline, dtype=np.float32)
    x0, y0 = outline.min(axis=0)
    x1, y1 = outline.max(axis=0)
    span = max(x1 - x0, y1 - y0)
    if span <= 0 or min(x0, y0, w - 1 - x1, h - 1 - y1) < 3:
        raise OrientationViewError("The part is too close to the frame edge. Show the complete part with a margin.")
    pose = Pose2D((x0 + x1) / 2, (y0 + y1) / 2, 0, 1)
    # Exclude fixture/background openings, including those inside the box of a concave part.
    inside = [s for s in sites if cv2.pointPolygonTest(outline, (s['x'], s['y']), True) >= s['radius_mm']]
    reference = teach(gray, pose, inside, span)
    if not valid(reference):
        raise OrientationViewError("Not enough clear, separated mounting holes to prove orientation. "
                                   "Show the face that distinguishes the two parts; improve light, focus or framing.")
    _, score, rival, _, points, hits = select(gray, [pose], reference)
    if score <= 0 or (rival > 0 and score - rival < RIVAL_MARGIN):
        raise OrientationViewError("This view also fits a reflected or rotated presentation. "
                                   "Retake it from a view that shows the asymmetric hole pattern.")
    landmarks = [site["id"] for site, hit in zip(reference["landmarks"], hits, strict=True)
                 if hit >= HOLE_MIN_SCORE]
    return {"status": "view_ready", "landmarks": landmarks, "minimum": MIN_HOLES,
            "fit": round(score, 3), "alternative_fit": round(rival, 3), "span_px": float(span),
            "sites": [{"id": site["id"], "xy": point.tolist(), "radius": site["radius"]}
                      for site, point, hit in zip(reference["landmarks"], points, hits, strict=True)
                      if hit >= HOLE_MIN_SCORE]}


def review_map(image: np.ndarray, part_map: dict[str, Any]) -> dict[str, Any]:
    outline = part_map.get("outline")
    if not outline:
        raise OrientationViewError("The full part outline was not found. Show the complete part with a margin.")
    return review_view(image, map_sites(part_map["features"]), np.asarray(outline))


def guided_placement(locator: Any, shape: tuple[int, ...], x: float, y: float) -> None:
    """Allow bench placement drift only on a recipe with independent landmark proof."""
    h, w = shape[:2]
    tolerance = round(max(12.0, 0.035 * min(w, h)), 1)
    locator.params["angle_range_deg"] = max(7.0, locator.params.get("angle_range_deg", 0))
    # The ROI also needs room for the rotating corners around the located part center.
    locator.params["search_margin_mm"] = max(locator.params.get("search_margin_mm", 0),
                                              tolerance + 0.07 * max(locator.roi.w, locator.roi.h))
    locator.limits.update(x_px=Limits(lo=x - tolerance, hi=x + tolerance, unit="px"),
                          y_px=Limits(lo=y - tolerance, hi=y + tolerance, unit="px"),
                          angle_deg=Limits(lo=-5.0, hi=5.0, unit="deg"))


def require_proof(program: Any, image: np.ndarray, view: dict[str, Any]) -> None:
    """Bind image landmarks to the actual pattern locator pose, not the image axes."""
    from ..engine import execute

    locator = program.tool("locator")
    # Run just the locator; the label and other checks do not establish the reference pose.
    draft = program.model_copy(update={"tools": [locator]})
    result = execute(draft, {locator.camera_role: image})
    pose = result.tools[0].pose if result.tools else None
    if pose is None or result.tools[0].status.name != "OK":
        raise OrientationViewError("The part locator did not pass on the training view. Retake the master.")
    sites = [{**site, "xy": pose.inverse_apply(np.asarray([site["xy"]]))[0].tolist(),
              "radius": site["radius"] / pose.scale} for site in view["sites"]]
    reference = {"landmarks": sites, "span": view["span_px"] / pose.scale}
    if not valid(reference):
        raise OrientationViewError("The visible landmarks are not sufficiently separated in the taught pose.")
    locator.params["orientation_required"] = True
    guided_placement(locator, image.shape, pose.x, pose.y)
    program.resources.setdefault("pattern_orientation", {})[locator.id] = reference
    program.resources["orientation_training"] = view
    program.resources.setdefault("required_checks", {})[locator.id] = {
        "type": locator.type, "camera_role": locator.camera_role, "fixture": locator.fixture,
        "minimums": {}, "fixed_params": {"orientation_required": True},
    }
