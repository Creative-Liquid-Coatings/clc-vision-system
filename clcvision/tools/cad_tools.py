"""CAD tools (lane CAD, 2026-11-21): locate.cad and inspect.silhouette - the original station's drawing registration
and short-shot / flash check, rebuilt as fast, taught tools (docs/CAD.md).

locate.cad finds the part from its drawing (CAD outline projected in the taught 3D view, both hands), reports part
number and hand (LH / RH), score, x / y / angle / scale and the drawing outline, and provides the fixture pose.
inspect.silhouette compares the part's segmented silhouette with the drawing's silhouette at that pose.
"""
from __future__ import annotations

import math
import time
from typing import Any

import cv2
import numpy as np

from ..cad import views as cadviews
from ..cad.match2d import Features, PosePrior, SearchWindow, locate
from ..model.geometry import Pose2D
from ..model.program import Limits
from ..model.status import ToolStatus
from .base import ToolContext
from .common import (
    R_NOT_TAUGHT,
    BaseTool,
    FrameImage,
    ParamError,
    ParamSpec,
    ResultBuilder,
    ToolFailure,
    ValueSpec,
    clip_polygon,
    parse_params,
    polygon_area,
    region_from_polygon,
    register_tool,
    roi_polygon,
)

R_NOT_FOUND = 20
R_WRONG_PART = 21
R_NO_FIXTURE = 22


def _rotation(theta: float) -> np.ndarray:
    c, s = math.cos(theta), math.sin(theta)
    return np.array([[c, -s], [s, c]])


@register_tool
class CadLocate(BaseTool):
    """locate.cad - finds the part from its CAD drawing and provides the part pose for fixtured tools.

    Teach (OK images + an ROI drawn round the part on the first one) lines the drawing up with the part in 3D once
    (clcvision/cad/register.py; a pose hint in resources["cad"]["pose_hints"] skips the view search), stores the
    projected outline of the taught part and of its mirror-image twin (LH <-> RH, same presentation), and learns
    where the OK parts lie (pose hint) and the score limits. At run time the outlines are searched with a
    shape-based matcher (clcvision/cad/match2d.py): first near the taught pose (search = auto / hint), then, if that
    fails, the whole image or ROI over +/- angle_range_deg and the scale range.
    Values: score = edge support (share of the drawing outline lying on an aligned image edge, 1 = all of it);
    contrast = share of the outline where the colour changes from part to background; hand_margin = how much better
    the found part fits than the best other drawing (LH vs RH); x_px / y_px (fixture origin = outline centroid),
    angle_deg (clockwise vs the taught view), scale (vs the taught view); part_number, hand (text).
    Pose: Pose2D(x_px, y_px, angle, taught px_per_mm * scale).
    Reasons: 1 score low -> part missing, other part or badly seated; 2 contrast low -> outline lies on background
    clutter, not on the part; 3 hand margin low -> left and right hand cannot be told apart in this view;
    20 not found; 21 the found part is not expected_part (wrong part or wrong hand); 94 not taught.
    Limits of the method: hand discrimination assumes the same face towards the camera as on the taught images (a
    nest presents parts that way); a mirror-image part turned over has the same outline - check a one-sided feature.
    """

    TYPE = "locate.cad"
    LABEL = "CAD locate (drawing)"
    CATEGORY = "locate"
    DESCRIPTION = "Finds the part from its CAD drawing (LH / RH), draws the drawing on the part, provides the pose."
    PARAMS = (
        ParamSpec("part_numbers", "str_list", [], "Drawings to look for (empty = every taught drawing)"),
        ParamSpec("expected_part", "str", "", "Part number that must be found (empty = any taught drawing)"),
        ParamSpec("search", "enum", "auto", "auto: near the taught pose first, then everywhere; hint: only near the "
                  "taught pose (fastest); full: always everywhere", choices=("auto", "hint", "full")),
        ParamSpec("search_area", "enum", "image", "Full search over the whole image or inside the ROI",
                  choices=("image", "roi")),
        ParamSpec("angle_range_deg", "float", 180.0, "Full search rotation range (+/-)", "deg", minimum=0.0,
                  maximum=180.0),
        ParamSpec("scale_min", "float", 0.9, "Smallest size vs the taught part (closer / farther)", minimum=0.5,
                  maximum=1.0),
        ParamSpec("scale_max", "float", 1.1, "Largest size vs the taught part", minimum=1.0, maximum=2.0),
        ParamSpec("hint_margin_px", "float", 80.0, "Search radius round the taught pose", "px", minimum=4.0),
        ParamSpec("hint_angle_deg", "float", 8.0, "Rotation range round the taught pose", "deg", minimum=0.0,
                  maximum=90.0),
        ParamSpec("focal_px", "float", None, "Camera focal length in px for teach (empty = 0.615 x image width)",
                  "px", minimum=10.0, nullable=True),
        ParamSpec("final_level", "int", 1, "Finest pyramid level (0 = full resolution, slower; 1 = half)", minimum=0,
                  maximum=2),
    )
    VALUES = (
        ValueSpec("score", "", "Edge support of the drawing outline (1 = all of it on an image edge)", teach="lo",
                  action="Part missing, other part or badly seated: reseat the part; check lighting."),
        ValueSpec("contrast", "", "Share of the outline where part and background differ in colour", teach="lo",
                  action="The drawing lies on background clutter: check the part is in view and seated."),
        ValueSpec("hand_margin", "", "Fit of the found drawing minus the best other drawing (LH vs RH)",
                  action="Left and right hand look alike here: check the part number on the part."),
        ValueSpec("x_px", "px", "Image x of the part origin (drawing outline centroid)",
                  action="Reseat the part; check the nest."),
        ValueSpec("y_px", "px", "Image y of the part origin", action="Reseat the part; check the nest."),
        ValueSpec("angle_deg", "deg", "Rotation vs the taught view (clockwise)", action="Reseat the part."),
        ValueSpec("scale", "", "Size vs the taught view (1 = same distance)", action="Check the camera distance."),
        ValueSpec("part_number", "", "Drawing found", numeric=False),
        ValueSpec("hand", "", "Hand of the drawing found (LH / RH)", numeric=False),
        ValueSpec("visible_pct", "%", "Share of the drawing outline inside the image"),
        ValueSpec("search", "", "Search that found it: hint (near the taught pose) or full", numeric=False),
        # lane STABLE: how unique the pose is - the best other pose of the same drawing and its score gap
        ValueSpec("pose_margin", "", "Score of the pose found minus the best other pose of the same drawing (small or "
                  "negative = two poses fit about equally; 1 = only one pose fits)",
                  action="The drawing fits the part in two places about equally: check the part's seating, the "
                         "background behind the part and the drawing (part number / side)."),
        ValueSpec("alt_x_px", "px", "Image x of the best other pose (when there is one)"),
        ValueSpec("alt_y_px", "px", "Image y of the best other pose"),
        ValueSpec("alt_angle_deg", "deg", "Rotation of the best other pose"),
        ValueSpec("alt_scale", "", "Size of the best other pose"),
        ValueSpec("poses", "", "Distinct poses the fine search ended in"),
        ValueSpec("pose_from", "", "best (highest score) or taught pose (kept: within the margin of the best)",
                  numeric=False),
    )
    REASONS = {
        R_NOT_FOUND: ("Part not found", "Check that the part is in view and inside the search area."),
        R_WRONG_PART: ("Wrong part or wrong hand", "Take the part out: it is not the part this program inspects."),
    }
    DEFAULT_LIMITS = {"score": Limits(lo=0.6), "contrast": Limits(lo=0.5)}
    PROVIDES_POSE = True

    def evaluate(self, ctx: ToolContext, img: FrameImage, params: dict[str, Any], out: ResultBuilder) -> None:
        try:
            entry = cadviews.view_entry(ctx.resources, self.spec.id)
            models = cadviews.outline_models(entry, params["part_numbers"] or None)
        except ValueError as exc:
            raise ToolFailure(ToolStatus.ERROR, R_NOT_TAUGHT, f"{exc} - teach the CAD locator") from exc
        if not models:
            raise ParamError(f"none of {params['part_numbers']} has a taught view")
        feat = Features(img.image)
        hint = entry.get("hint") if isinstance(entry.get("hint"), dict) else None
        found: list[Any] = []
        mode = "full"
        limits = self.effective_limits()
        lo = limits["score"].lo if "score" in limits and limits["score"].lo is not None else 0.6
        if params["search"] in ("auto", "hint") and hint is not None:
            m = params["hint_margin_px"]
            s = float(hint["scale"])
            window = SearchWindow((hint["x"] - m, hint["y"] - m, hint["x"] + m, hint["y"] + m),
                                  float(hint["angle_deg"]), params["hint_angle_deg"], s * 0.96, s * 1.04)
            # lane STABLE: the taught pose is one more start and is kept while it fits within the margin of the
            # best pose (no jumping between two near-equal fits)
            prior = PosePrior(float(hint["x"]), float(hint["y"]), float(hint["angle_deg"]), s)
            found = locate(feat, models, window, final_level=params["final_level"], prior=prior)
            mode = "hint"
            if params["search"] == "auto" and (not found or found[0].support < lo):
                found = []
        if not found and (params["search"] != "hint" or hint is None):
            box = (0.0, 0.0, float(img.width), float(img.height))
            if params["search_area"] == "roi":
                poly = roi_polygon(self.spec.roi, ctx.pose)
                out.draw("polygon", poly, "search", style="info")
                b = region_from_polygon(poly, img.shape).box
                box = (float(b[0]), float(b[1]), float(b[2]), float(b[3]))
            found = locate(feat, models, SearchWindow(box, 0.0, params["angle_range_deg"], params["scale_min"],
                                                      params["scale_max"]), final_level=params["final_level"])
            mode = "full"
        if not found:
            raise ToolFailure(ToolStatus.NG, R_NOT_FOUND, "no drawing outline matched")
        best = found[0]
        model = models[best.model]
        margin = best.support - max((c.support for c in found[1:]), default=0.0)
        out.set("score", best.support)
        out.set("contrast", best.contrast)
        out.set("hand_margin", margin)
        out.set("x_px", best.x)
        out.set("y_px", best.y)
        out.set("angle_deg", math.degrees(best.theta))
        out.set("scale", best.scale)
        out.set("part_number", model.part_number)
        out.set("hand", model.hand)
        out.set("visible_pct", 100.0 * best.visible)
        out.set("search", mode)
        out.set("pose_margin", 1.0 if best.pose_margin is None else best.pose_margin)
        if best.alt is not None:
            out.set("alt_x_px", best.alt.x)
            out.set("alt_y_px", best.alt.y)
            out.set("alt_angle_deg", math.degrees(best.alt.theta))
            out.set("alt_scale", best.alt.scale)
        out.set("poses", best.poses)
        out.set("pose_from", best.pose_from or "best")
        pose = Pose2D(best.x, best.y, best.theta, float(entry["px_per_mm"]) * best.scale)
        out.pose = pose
        view = cadviews.view_for(entry, model.part_number) or {}
        outline = cadviews.outline_in_image(view, entry, pose)
        out.draw("polygon", outline, f"{model.part_number} {model.hand} {best.support:.2f}")
        holes = cadviews.points_in_image(view.get("holes"), view, entry, pose)
        if len(holes):
            out.draw("point", holes, "holes", style="info")
        axis = 0.15 * model.radius * best.scale
        r = _rotation(best.theta)
        out.draw("point", [[best.x, best.y]])
        out.draw("line", [[best.x, best.y], [best.x + axis * r[0, 0], best.y + axis * r[1, 0]]])
        expected = params["expected_part"].strip()
        if expected and model.part_number != expected:
            raise ToolFailure(ToolStatus.NG, R_WRONG_PART,
                              f"found {model.part_number} {model.hand}, expected {expected}")


def _fill_external(mask: np.ndarray) -> np.ndarray:
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    out = np.zeros_like(mask)
    if contours:
        cv2.drawContours(out, contours, -1, 255, -1)
    return out


@register_tool
class SilhouetteInspect(BaseTool):
    """inspect.silhouette - short shot and flash: the part's silhouette against the drawing's silhouette.

    Fixture: a locate.cad tool (param cad_tool, default the fixture). The drawing outline of the part number that
    locator found is placed by its pose. The part is segmented in a band round that outline by GrabCut seeded with
    the drawing (deep inside = part, beyond the band = background), colour models learned on this very image, so
    paint colour and lighting changes need no re-teach; holes and labels inside the part are filled, because a short shot starts at the edge.
    Values: out_of_view_pct = share of the drawing outside the image (reported first and separately: a part partly
    out of frame is not a short shot - only the visible part is compared); missing_pct = drawing area without part
    material (short shot), extra_pct = material outside the drawing (flash), both % of the visible drawing area, after
    ignoring tolerance_mm along the outline; largest_missing_pct / _mm2 and its position (x/y px) = the biggest
    missing region; iou = overlap of silhouette and drawing.
    Teach: numeric rule from OK images (upper limits). Reasons: 1 part out of view; 2 short shot; 3 flash;
    4 largest missing region too big; 22 fixture is not a taught locate.cad tool.
    """

    TYPE = "inspect.silhouette"
    LABEL = "Silhouette vs drawing (short shot / flash)"
    CATEGORY = "defect"
    DESCRIPTION = "Compares the part's silhouette with the CAD drawing: missing material (short shot) and flash."
    PARAMS = (
        ParamSpec("cad_tool", "str", "", "locate.cad tool whose drawing and pose are used (empty = the fixture)"),
        ParamSpec("tolerance_mm", "float", 2.0, "Band along the drawing outline that is not judged", "mm",
                  minimum=0.0),
        ParamSpec("min_tolerance_px", "float", 4.0, "Smallest tolerance band in image px", "px", minimum=0.0),
        ParamSpec("band_mm", "float", 25.0, "How far outside the drawing flash is looked for", "mm", minimum=1.0),
        ParamSpec("min_region_px", "float", 30.0, "Ignore missing / extra specks smaller than this (full-res px)",
                  "px", minimum=0.0),
        ParamSpec("work_px", "int", 240, "Analysis size of the part's longer side (speed vs detail)", "px",
                  minimum=160, maximum=2000),
        ParamSpec("iterations", "int", 1, "Segmentation iterations (more = steadier, slower)", minimum=1, maximum=8),
        ParamSpec("local_align", "bool", False, "Refine the drawing's pose against the part's edges at full "
                  "resolution (small window round the fixture's pose) before measuring. Off by default: on program "
                  "No.102 it did not make the measurement steadier (lane STABLE, 2026-11-25)"),
    )
    VALUES = (
        ValueSpec("out_of_view_pct", "%", "Share of the drawing outside the image (partial view)",
                  action="The part is partly out of the picture: reseat it or check the camera aim."),
        ValueSpec("missing_pct", "%", "Drawing area without part material (short shot)", teach="hi", floor=0.5,
                  rel=0.5, action="Short shot: material missing at the edge - check the moulding."),
        ValueSpec("extra_pct", "%", "Material outside the drawing (flash)", teach="hi", floor=0.5, rel=0.5,
                  action="Flash or foreign material on the edge - check the moulding."),
        ValueSpec("largest_missing_pct", "%", "Largest single missing region", teach="hi", floor=0.3, rel=0.5,
                  action="Short shot: a corner or edge is not filled - check the moulding."),
        ValueSpec("largest_missing_mm2", "mm2", "Area of the largest missing region"),
        # lane STABLE: a flash blob is one region; total extra_pct also sums the thin band where the drawing and the
        # part differ a little all round (No.102: 6-7 % on the good part, so a 3 % blob stayed under the limit)
        ValueSpec("largest_extra_pct", "%", "Largest single extra region (flash blob)", teach="hi", floor=0.3, rel=0.5,
                  action="Flash or foreign material at one place on the edge - check the moulding."),
        ValueSpec("largest_missing_x_px", "px", "Image x of the largest missing region"),
        ValueSpec("largest_missing_y_px", "px", "Image y of the largest missing region"),
        ValueSpec("iou", "", "Overlap of the part's silhouette with the drawing (1 = identical)"),
        ValueSpec("ignored_pct", "%", "Share of the drawing not judged (regions taught as unreliable on OK parts)"),
        ValueSpec("align_dx_px", "px", "Local alignment: drawing moved in x from the fixture's pose"),
        ValueSpec("align_dy_px", "px", "Local alignment: drawing moved in y"),
        ValueSpec("align_deg", "deg", "Local alignment: drawing turned"),
        ValueSpec("align_scale", "", "Local alignment: drawing size change (1 = none)"),
    )
    REASONS = {R_NO_FIXTURE: ("No CAD locator", "Set the fixture (or cad_tool) to a taught locate.cad tool.")}
    DEFAULT_LIMITS = {"out_of_view_pct": Limits(hi=1.0), "missing_pct": Limits(hi=2.0), "extra_pct": Limits(hi=3.0),
                      "largest_missing_pct": Limits(hi=1.0)}

    def evaluate(self, ctx: ToolContext, img: FrameImage, params: dict[str, Any], out: ResultBuilder) -> None:
        fid = params["cad_tool"] or self.spec.fixture
        upstream = ctx.upstream.get(fid) if fid else None
        part = (upstream.values.get("part_number") if upstream is not None else None)
        if not fid or upstream is None or not isinstance(part, str):
            raise ToolFailure(ToolStatus.ERROR, R_NO_FIXTURE, f"'{fid}' gave no CAD part number")
        try:
            entry = cadviews.view_entry(ctx.resources, fid)
        except ValueError as exc:
            raise ToolFailure(ToolStatus.ERROR, R_NOT_TAUGHT, f"{fid}: {exc}") from exc
        view = cadviews.view_for(entry, part)
        if view is None:
            raise ToolFailure(ToolStatus.ERROR, R_NOT_TAUGHT, f"{fid} has no view of {part}")
        pose = ctx.pose if self.spec.fixture == fid else (upstream.pose or ctx.pose)
        if params["local_align"]:
            fixed = pose
            pose = polish_pose(img, entry, part, pose)
            out.set("align_dx_px", pose.x - fixed.x)
            out.set("align_dy_px", pose.y - fixed.y)
            out.set("align_deg", math.degrees(pose.theta - fixed.theta))
            out.set("align_scale", pose.scale / fixed.scale)
        poly = cadviews.outline_in_image(view, entry, pose)
        ignore = [pose.apply(np.asarray(q, np.float64)) for q in
                  ((ctx.resources.get("silhouette_ignore") or {}).get(self.spec.id) or {}).get(part, [])]
        stats = silhouette_compare(img, poly, pose.scale, params, ignore)
        out.draw("polygon", poly, f"drawing {part}", style="info")
        for key in ("out_of_view_pct", "missing_pct", "extra_pct", "largest_missing_pct", "largest_extra_pct",
                    "largest_missing_mm2", "largest_missing_x_px", "largest_missing_y_px", "iou"):
            out.set(key, stats[key])
        out.set("ignored_pct", stats["ignored_pct"])
        for contour in stats["missing_contours"]:
            out.draw("polygon", contour, "", style="warn")
        for contour in stats["extra_contours"]:
            out.draw("polygon", contour, "", style="warn")
        if stats["largest_missing_pct"] > 0:
            x, y = stats["largest_missing_x_px"], stats["largest_missing_y_px"]
            out.draw("point", [[x, y]], f"missing {stats['largest_missing_pct']:.1f} %")
        if stats["extra_pct"] > 0 and stats["extra_contours"]:
            # the picture names the extra material too (2026-11-25, lane LIVE2: a part that failed on 'extra' only
            # showed a 'missing' label)
            big = max(stats["extra_contours"], key=lambda c: abs(polygon_area(np.asarray(c, np.float64).reshape(-1, 2))))
            cx, cy = np.asarray(big, np.float64).reshape(-1, 2).mean(axis=0)
            out.draw("point", [[float(cx), float(cy)]], f"extra {stats['extra_pct']:.1f} %")


def silhouette_values_at(resources: dict[str, Any], spec: Any, img: np.ndarray, part: str, x_px: float, y_px: float,
                         angle_deg: float, scale: float, fixture: str = "locator") -> dict[str, float]:
    """inspect.silhouette's measured values for one drawing pose given like locate.cad's values (not the fixture's):
    the builder's teaching rounds measure the outline at the locator's second pose too when two poses fit about
    equally (lane STABLE), so the learned limits hold whichever pose a later run lands in."""
    params = parse_params(getattr(spec, "params", None) or {}, SilhouetteInspect.PARAMS)
    fid = params.get("cad_tool") or getattr(spec, "fixture", None) or fixture
    entry = cadviews.view_entry(resources, fid)
    pose = Pose2D(float(x_px), float(y_px), math.radians(float(angle_deg)), float(entry["px_per_mm"]) * float(scale))
    view = cadviews.view_for(entry, part)
    if view is None:
        raise ValueError(f"{fid} has no view of {part}")
    frame = FrameImage(img) if not isinstance(img, FrameImage) else img
    if params.get("local_align"):
        pose = polish_pose(frame, entry, part, pose)
    poly = cadviews.outline_in_image(view, entry, pose)
    ignore = [pose.apply(np.asarray(q, np.float64)) for q in
              ((resources.get("silhouette_ignore") or {}).get(getattr(spec, "id", "")) or {}).get(part, [])]
    stats = silhouette_compare(frame, poly, pose.scale, params, ignore)
    return {k: float(stats[k]) for k in ("out_of_view_pct", "missing_pct", "extra_pct", "largest_missing_pct",
                                         "largest_extra_pct",
                                         "largest_missing_mm2", "iou", "ignored_pct") if k in stats}


def _measure(img: FrameImage, poly: np.ndarray, px_per_mm: float, params: dict[str, Any],
             ignore: list[np.ndarray] | None = None) -> dict[str, Any]:
    """One segmentation + measurement at the given drawing polygon."""
    t0 = time.perf_counter()
    h, w = img.height, img.width
    full_area = polygon_area(poly)
    if full_area < 50:
        raise ToolFailure(ToolStatus.ERROR, 91, "the drawing outline has no area")
    visible_area = polygon_area(clip_polygon(poly, -0.5, -0.5, w - 0.5, h - 0.5))
    out_pct = 100.0 * max(0.0, 1.0 - visible_area / full_area)
    band_px = params["band_mm"] * px_per_mm
    lo = poly.min(axis=0) - band_px
    hi = poly.max(axis=0) + band_px
    x0, y0 = int(max(0, math.floor(lo[0]))), int(max(0, math.floor(lo[1])))
    x1, y1 = int(min(w, math.ceil(hi[0]) + 1)), int(min(h, math.ceil(hi[1]) + 1))
    if x1 - x0 < 8 or y1 - y0 < 8:
        raise ToolFailure(ToolStatus.ERROR, 90, "the drawing outline is outside the image")
    k = min(1.0, params["work_px"] / max(poly.max(axis=0) - poly.min(axis=0)).max())
    crop = img.image[y0:y1, x0:x1]
    if crop.dtype == np.uint16:
        crop = (crop.astype(np.float32) / 257.0 + 0.5).astype(np.uint8)
    if crop.ndim == 2:
        crop = cv2.cvtColor(crop, cv2.COLOR_GRAY2BGR)
    sw, sh = max(8, round((x1 - x0) * k)), max(8, round((y1 - y0) * k))
    small = cv2.resize(crop, (sw, sh), interpolation=cv2.INTER_AREA)
    kx, ky = sw / (x1 - x0), sh / (y1 - y0)
    p_small = (poly - np.array([x0 - 0.5, y0 - 0.5])) * np.array([kx, ky]) - 0.5
    expected = np.zeros((sh, sw), np.uint8)
    cv2.fillPoly(expected, [np.round(p_small * 16).astype(np.int32)], 255, cv2.LINE_8, 4)
    size = float(max(sw, sh))
    tol = max(params["tolerance_mm"] * px_per_mm, params["min_tolerance_px"]) * k
    band = max(3.0, params["band_mm"] * px_per_mm * k)
    inside_d = cv2.distanceTransform(expected, cv2.DIST_L2, 3)
    outside_d = cv2.distanceTransform(255 - expected, cv2.DIST_L2, 3)
    # GrabCut seeded by the drawing: deep inside = part, beyond the tolerance ring = background, the rest is
    # decided by colour models (5-component GMMs) plus edge-aware smoothness. A colour histogram ratio alone marks the
    # part's dark flanges as background wherever they resemble dark wood; the smoothness term keeps them attached.
    core = inside_d > max(tol + 2.0, 0.12 * size)
    labels = np.full((sh, sw), cv2.GC_BGD, np.uint8)
    near = outside_d <= band + tol
    labels[near] = cv2.GC_PR_BGD
    labels[expected > 0] = cv2.GC_PR_FGD
    labels[core] = cv2.GC_FGD
    if int(core.sum()) < 20:
        core = inside_d > max(1.0, 0.5 * float(inside_d.max()))
        labels[core] = cv2.GC_FGD
    cv2.setRNGSeed(7)
    try:
        cv2.grabCut(small, labels, None, np.zeros((1, 65)), np.zeros((1, 65)), params["iterations"],
                    cv2.GC_INIT_WITH_MASK)
    except cv2.error as exc:                         # degenerate colour statistics (flat image)
        raise ToolFailure(ToolStatus.ERROR, 92, f"silhouette segmentation failed: {exc}") from exc
    observed = (((labels == cv2.GC_FGD) | (labels == cv2.GC_PR_FGD)) & near).astype(np.uint8) * 255
    observed = cv2.morphologyEx(observed, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    n, comp_labels, _st, _ = cv2.connectedComponentsWithStats(observed, connectivity=8)
    keep = np.zeros(n, bool)
    keep[np.unique(comp_labels[core & (comp_labels > 0)])] = True
    keep[0] = False
    observed = _fill_external((keep[comp_labels]).astype(np.uint8) * 255)
    vis = np.zeros((sh, sw), np.uint8)
    vx0, vy0 = (0 - x0) * kx, (0 - y0) * ky
    cv2.rectangle(vis, (int(max(0, vx0)), int(max(0, vy0))), (sw - 1, sh - 1), 255, -1)
    exp_b, obs_b, vis_b = expected > 0, observed > 0, vis > 0
    min_px = params["min_region_px"] * k * k
    judged = vis_b.copy()
    if ignore:
        skip = np.zeros((sh, sw), np.uint8)
        for q in ignore:
            qs = (np.asarray(q, np.float64).reshape(-1, 2) - np.array([x0 - 0.5, y0 - 0.5])) * np.array([kx, ky]) - 0.5
            if len(qs) >= 3:
                cv2.fillPoly(skip, [np.round(qs * 16).astype(np.int32)], 255, cv2.LINE_8, 4)
        r = max(1, round(tol))
        skip = cv2.dilate(skip, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1)))
        judged &= skip == 0
    missing = (exp_b & ~obs_b & (inside_d > tol) & judged).astype(np.uint8)
    extra = (obs_b & ~exp_b & (outside_d > tol) & judged).astype(np.uint8)

    def regions(mask: np.ndarray) -> tuple[np.ndarray, list[tuple[int, np.ndarray, np.ndarray]]]:
        n2, lab, st2, cen = cv2.connectedComponentsWithStats(mask, connectivity=8)
        kept = np.zeros(mask.shape, np.uint8)
        found = []
        for i in range(1, n2):
            if st2[i, cv2.CC_STAT_AREA] < max(1.0, min_px):
                continue
            comp = (lab == i).astype(np.uint8)
            kept |= comp
            found.append((int(st2[i, cv2.CC_STAT_AREA]), cen[i], comp))
        return kept, found

    missing, miss_regions = regions(missing)
    extra, extra_regions = regions(extra)
    exp_vis = float((exp_b & vis_b).sum())
    largest = max(miss_regions, key=lambda r: r[0], default=None)
    to_full = np.array([1.0 / kx, 1.0 / ky])
    origin = np.array([x0 - 0.5, y0 - 0.5])

    def contours_of(found: list[tuple[int, np.ndarray, np.ndarray]]) -> list[np.ndarray]:
        cs = []
        for _area, _c, comp in sorted(found, key=lambda r: -r[0])[:40]:
            for c in cv2.findContours(comp, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
                cs.append((c.reshape(-1, 2) + 0.5) * to_full + origin)
        return cs

    inter = float((exp_b & obs_b & vis_b).sum())
    union = float(((exp_b | obs_b) & vis_b).sum())
    res = {"out_of_view_pct": out_pct,
           "missing_pct": 100.0 * float(missing.sum()) / max(1.0, exp_vis),
           "extra_pct": 100.0 * float(extra.sum()) / max(1.0, exp_vis),
           "largest_missing_pct": 100.0 * (largest[0] if largest else 0) / max(1.0, exp_vis),
           "largest_extra_pct": 100.0 * max((r[0] for r in extra_regions), default=0) / max(1.0, exp_vis),
           "largest_missing_mm2": (largest[0] / (kx * ky) / px_per_mm ** 2) if largest else 0.0,
           "largest_missing_x_px": float((largest[1][0] + 0.5) / kx + x0 - 0.5) if largest else float("nan"),
           "largest_missing_y_px": float((largest[1][1] + 0.5) / ky + y0 - 0.5) if largest else float("nan"),
           "iou": inter / max(1.0, union),
           "ignored_pct": 100.0 * float((exp_b & vis_b & ~judged).sum()) / max(1.0, exp_vis),
           "missing_contours": contours_of(miss_regions), "extra_contours": contours_of(extra_regions),
           "ms": (time.perf_counter() - t0) * 1000.0}
    return res


# Local alignment of inspect.silhouette (lane STABLE, 2026-11-25): the drawing's pose is refined at full resolution
# against the part's edges - the locator's own fit (match2d._refine on level 0) - in a small window round the fixture's
# pose, and the part is measured at the refined pose. Fixture poses a little apart (the locator ends on level 1, with
# the 0.3-0.6 deg / few px jitter of a flat optimum) then give the same drawing pose and the same measurement.
# Tried first and dropped (measured on No.102, five fixture poses of the same picture): lining the drawing up with
# the segmented silhouette (area overlap or a truncated chamfer on its boundary) - the projected drawing does not have
# exactly the part's silhouette, the optimum was flat and ran to the window's edge, and the spread of extra_pct grew
# (1.1-3.3 points against 0.8-1.2 unaligned).
ALIGN_DEG = 1.0
ALIGN_SCALE = 0.01
ALIGN_SHIFT = 0.03       # x the outline's radius in the picture


def polish_pose(img: FrameImage, entry: dict[str, Any], part: str, pose: Pose2D) -> Pose2D:
    """The fixture's pose refined against the part's edges at full resolution in a small window (see ALIGN_*)."""
    models = cadviews.outline_models(entry, [part])
    if not models:
        return pose
    model = models[0]
    ppm = float(entry["px_per_mm"])
    s = pose.scale / ppm
    m = max(3.0, ALIGN_SHIFT * model.radius * s)
    window = SearchWindow((pose.x - m, pose.y - m, pose.x + m, pose.y + m), math.degrees(pose.theta), ALIGN_DEG,
                          s * (1.0 - ALIGN_SCALE), s * (1.0 + ALIGN_SCALE))
    feat = Features(img.image)
    from ..cad.match2d import Candidate, _refine
    r = _refine(feat, model, Candidate(0, pose.theta, s, pose.x, pose.y), [0], window)
    return Pose2D(r.x, r.y, r.theta, ppm * r.scale)


def silhouette_compare(img: FrameImage, poly: np.ndarray, px_per_mm: float, params: dict[str, Any],
                       ignore: list[np.ndarray] | None = None) -> dict[str, Any]:
    """Missing / extra material of the part against the drawing polygon (full-res image px). See SilhouetteInspect.
    'ignore' polygons (image px) are regions taught as unreliable on OK parts (dark flange on dark background...)."""
    return _measure(img, poly, px_per_mm, params, ignore)
