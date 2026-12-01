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

from ..cad import orientation, views as cadviews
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
R_POSE_OFF = 41      # inspect.silhouette (lane OUTLINE3): the locator's position does not fit the part's outline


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
        ParamSpec("orientation_required", "bool", False, "Verify several taught mounting holes before accepting the pose"),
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
        ValueSpec("orientation_holes", "", "Number of agreeing mounting-hole landmarks"),
        ValueSpec("orientation_score", "", "Mounting-hole consensus at the accepted pose"),
        ValueSpec("orientation_rival", "", "Strongest alternative orientation consensus"),
    )
    REASONS = {
        R_NOT_FOUND: ("Part not found", "Check that the part is in view and inside the search area."),
        R_WRONG_PART: ("Wrong part or wrong hand", "Take the part out: it is not the part this program inspects."),
        orientation.ORIENTATION_REASON: ("Orientation not proven", "Check part hand, visible face and mounting holes."),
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
        expected = params["expected_part"].strip()
        reference = None
        if params["orientation_required"]:
            references = ctx.resources.get("cad_orientation", {})
            reference = references.get(self.spec.id) if isinstance(references, dict) else None
            if not expected or not orientation.valid(reference):
                raise ToolFailure(ToolStatus.ERROR, R_NOT_TAUGHT,
                                  "teach at least three separated, non-collinear mounting holes on the overview")
            # The expected hand may lose the outline contest on a good frame. Its holes must decide instead.
            models = [m for m in models if m.part_number == expected]
            if not models:
                raise ParamError(f"no taught drawing for expected part {expected}")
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
            angle_search = 180.0 if reference is not None else params["angle_range_deg"]
            found = locate(feat, models, SearchWindow(box, 0.0, angle_search, params["scale_min"],
                                                      params["scale_max"]), final_level=params["final_level"])
            mode = "full"
        if not found:
            raise ToolFailure(ToolStatus.NG, R_NOT_FOUND, "no drawing outline matched")
        best = found[0]
        dx, dy = 0, 0
        if reference is not None:
            ppm = float(entry["px_per_mm"])
            heading = math.radians(float(hint["angle_deg"])) if hint else 0.0
            candidates = [c for c in (best, best.alt) if c is not None and
                          c.support >= lo and c.visible >= 0.98 and
                          abs(math.remainder(c.theta - heading, math.tau)) <= math.radians(params["angle_range_deg"])]
            if not candidates and best.support >= lo and best.visible >= 0.98:
                raise ToolFailure(ToolStatus.NG, orientation.ORIENTATION_REASON,
                                  "part is rotated outside its taught presentation range")
            poses = [Pose2D(c.x, c.y, c.theta, ppm * c.scale) for c in candidates]
            proof = orientation.select(img.gray_u8(), poses, reference)
            if proof is None:
                raise ToolFailure(ToolStatus.NG, R_NOT_FOUND, "no usable expected outline to check orientation")
            index, score, rival, (dx, dy), points, hits = proof
            best = candidates[index]
            count = int(np.count_nonzero(hits >= orientation.HOLE_MIN_SCORE))
            out.set("orientation_holes", count)
            out.set("orientation_score", score)
            out.set("orientation_rival", rival)
            out.set("orientation_dx_px", dx)
            out.set("orientation_dy_px", dy)
            for site, point, hit in zip(reference["landmarks"], points, hits, strict=True):
                out.draw("point", [point], f"{site['id']} {hit:.2f}",
                         style="info" if hit >= orientation.HOLE_MIN_SCORE else "warn")
            if score <= 0.0 or (rival > 0.0 and score - rival < orientation.RIVAL_MARGIN):
                raise ToolFailure(ToolStatus.NG, orientation.ORIENTATION_REASON,
                                  f"{count}/{len(hits)} holes; fit {score:.2f}, alternative {rival:.2f}")
        model = models[best.model]
        margin = best.support - max((c.support for c in found[1:]), default=0.0)
        out.set("score", best.support)
        out.set("contrast", best.contrast)
        out.set("hand_margin", margin)
        out.set("x_px", best.x + dx)
        out.set("y_px", best.y + dy)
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
        pose = Pose2D(best.x + dx, best.y + dy, best.theta, float(entry["px_per_mm"]) * best.scale)
        out.pose = pose
        view = cadviews.view_for(entry, model.part_number) or {}
        outline = cadviews.outline_in_image(view, entry, pose)
        out.draw("polygon", outline, f"{model.part_number} {model.hand} {best.support:.2f}")
        holes = cadviews.points_in_image(view.get("holes"), view, entry, pose)
        if len(holes):
            out.draw("point", holes, "holes", style="info")
        axis = 0.15 * model.radius * best.scale
        r = _rotation(best.theta)
        out.draw("point", [[pose.x, pose.y]])
        out.draw("line", [[pose.x, pose.y], [pose.x + axis * r[0, 0], pose.y + axis * r[1, 0]]])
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
        # lane FLASH: comparison with the taught good-part outline (only when one is taught - see GOOD_KEY)
        ParamSpec("good_band_mm", "float", 1.0, "Band round the taught good-part outline that is not judged (on top "
                  "of the spread the good pictures showed)", "mm", minimum=0.0, maximum=20.0),
        ParamSpec("good_open_px", "int", 1, "Ignore extra / missing slivers thinner than about twice this (analysis "
                  "px) along the taught good outline", "px", minimum=0, maximum=4),
        ParamSpec("good_min_mm2", "float", 0.0, "Ignore extra / missing regions against the good outline smaller "
                  "than this", "mm2", minimum=0.0),
        # lane OUTLINE3: see GOOD_OFF_* / _good_part
        ParamSpec("good_recheck", "bool", True, "With a taught outline: extra material over the limit that runs into "
                  "the edge of the search area (where the background next to the part holds nothing in place) is "
                  "checked again with the part separated where the taught outline lines up with it; only what both "
                  "see counts"),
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
        # lane FLASH: against the taught good-part outline (only when one is taught; see GOOD_KEY). Appended so the
        # reason codes of the values above stay; index 22 is a text value (22 = R_NO_FIXTURE).
        ValueSpec("flash_mm2", "mm2", "Largest extra material against the taught good part (flash?)",
                  action="Extra material at the marked place: check the moulding for flash. If the part is good, "
                         "teach the outline again with this part among the good pictures."),
        ValueSpec("short_mm2", "mm2", "Largest missing material against the taught good part (short shot?)",
                  action="Material missing at the marked place: check the moulding for a short shot. If the part is "
                         "good, teach the outline again with this part among the good pictures."),
        ValueSpec("flash_px", "px", "Area of that extra region in picture pixels"),
        ValueSpec("short_px", "px", "Area of that missing region in picture pixels"),
        ValueSpec("good_fit_mm", "mm", "How far the taught good outline lies from this part's outline after lining "
                  "up (median; large = the part or its segmentation differs all round)"),
        ValueSpec("flash_x_px", "px", "Image x of the largest extra region"),
        ValueSpec("flash_y_px", "px", "Image y of the largest extra region"),
        ValueSpec("flash_where", "", "Where the largest extra region is, in words", numeric=False),
        ValueSpec("short_x_px", "px", "Image x of the largest missing region"),
        ValueSpec("short_y_px", "px", "Image y of the largest missing region"),
        ValueSpec("short_where", "", "Where the largest missing region is, in words", numeric=False),
        # lane OUTLINE3: how far the locator's position was from where the taught good outline lines up with this part
        ValueSpec("good_corr_deg", "deg", "Turn that lined the taught good outline up with this part (from the "
                  "locator's position)"),
        ValueSpec("good_corr_scale_pct", "%", "Size change that lined the taught good outline up with this part"),
        ValueSpec("good_corr_mm", "mm", "Largest move of the outline by that line-up (how far the locator's position "
                  "was off this part's outline)"),
        ValueSpec("flash_recheck_mm2", "mm2", "Extra material that ran into the edge of the search area and was checked "
                  "again where the good outline lines up (0 = no re-check); flash_mm2 is the smaller of the two"),
        ValueSpec("short_recheck_mm2", "mm2", "Missing material over the limit that was checked again where the good "
                  "outline lines up (0 = no re-check); short_mm2 is the smaller of the two"),
    )
    REASONS = {R_NO_FIXTURE: ("No CAD locator", "Set the fixture (or cad_tool) to a taught locate.cad tool."),
               15: ("Against the good part", ("Extra material (flash?) at the marked place: check the moulding. If "
                                              "the part is good, teach the outline again with this part among the "
                                              "good pictures.")),
               16: ("Against the good part", ("Material missing (short shot?) at the marked place: check the "
                                              "moulding. If the part is good, teach the outline again with this "
                                              "part among the good pictures.")),
               R_POSE_OFF: ("Position off", ("The locator's position does not fit this part's outline, so the outline "
                                             "was not judged as flash or short shot. Check the part (seated, right "
                                             "part, nothing in the way) and the locator."))}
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
        located = pose
        if params["local_align"]:
            fixed = pose
            pose = polish_pose(img, entry, part, pose)
            out.set("align_dx_px", pose.x - fixed.x)
            out.set("align_dy_px", pose.y - fixed.y)
            out.set("align_deg", math.degrees(pose.theta - fixed.theta))
            out.set("align_scale", pose.scale / fixed.scale)
        ref = good_outline_ref(ctx.resources, self.spec.id, part)
        poly = cadviews.outline_in_image(view, entry, pose)
        ign_mm = ((ctx.resources.get("silhouette_ignore") or {}).get(self.spec.id) or {}).get(part, [])
        ignore = [pose.apply(np.asarray(q, np.float64)) for q in ign_mm]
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
        if ref is not None:
            self._good_part(stats, pose, ref, params, out, located,
                            (img, lambda p: cadviews.outline_in_image(view, entry, p), ign_mm))

    def _good_part(self, stats: dict[str, Any], pose: Pose2D, ref: dict[str, Any], params: dict[str, Any],
                   out: ResultBuilder, located: Pose2D | None = None, recheck: tuple[Any, Any, list] | None = None
                   ) -> None:
        """lane FLASH: this part's silhouette against the taught good-part outline (values, place, boxes).
        lane OUTLINE3: also how far the locator's position (located) was from where the good outline lines up with
        this part (good_corr_*), NG "Position off" - not flash / short shot - when that is far off, and the re-check
        of extra material that runs into the edge of the search area (see GOOD_RECHECK). recheck = (picture,
        outline_at(pose) -> drawing polygon in px, ignore polygons in part mm)."""
        try:
            g = good_outline_compare(stats, pose, ref, params)
        except (cv2.error, ValueError, KeyError, IndexError) as exc:
            raise ToolFailure(ToolStatus.ERROR, 92, f"comparison with the taught good outline failed: {exc}") from exc
        k = 0.5 * (stats["_geom"][2] + stats["_geom"][3])
        limits = self.effective_limits()
        for i, poly in enumerate(g["envelope_full"]):
            out.draw("polygon", poly, "good part" if i == 0 else "", style="info")
        out.set("good_fit_mm", g["resid_px"] / max(1e-9, k * pose.scale) if math.isfinite(g["resid_px"]) else 0.0)
        located = located or pose
        lined_up = pose_from_small(_compose(g["align"], _mm_to_small(pose, stats["_geom"])), stats["_geom"])
        corr = outline_correction(located, lined_up, ref)
        out.set("good_corr_deg", corr["deg"])
        out.set("good_corr_scale_pct", corr["scale_pct"])
        out.set("good_corr_mm", corr["mm"])
        far = far_off(corr)
        if far:
            raise ToolFailure(ToolStatus.NG, R_POSE_OFF, far)
        # the re-check (GOOD_RECHECK): extra material over the limit that reaches the crop's edge, missing material
        # over the limit anywhere -> separate again at the lined-up pose; only what both separations see counts
        again = []
        for key in ("flash", "short"):
            out.set(f"{key}_recheck_mm2", 0.0)
            lim = limits.get(f"{key}_mm2")
            if lim is not None and not lim.check(float(g[key]["mm2"])) and (
                    g[key].get("edge") if key == "flash" else g[key].get("seed_out", 0.0) >= GOOD_SEED_OUT):
                again.append(key)
        if again and recheck is not None and params.get("good_recheck", True):
            img, outline_at, ign_mm = recheck
            try:
                st1 = silhouette_compare(img, outline_at(lined_up), lined_up.scale, params,
                                         [lined_up.apply(np.asarray(q, np.float64)) for q in ign_mm])
                g1 = good_outline_compare(st1, lined_up, ref, params)
            except (ToolFailure, cv2.error, ValueError, KeyError, IndexError):
                g1 = None
            for key in again:
                out.set(f"{key}_recheck_mm2", g[key]["mm2"])
                if g1 is not None and g1[key]["mm2"] < g[key]["mm2"]:
                    g = {**g, key: g1[key]}
        for key, words in (("flash", "Flash?"), ("short", "Short shot?")):
            r = g[key]
            out.set(f"{key}_mm2", r["mm2"])
            out.set(f"{key}_px", r["px"])
            out.set(f"{key}_x_px", r["x"])
            out.set(f"{key}_y_px", r["y"])
            out.set(f"{key}_where", r["where"])
            if r["box"] is not None and r["mm2"] > 0:
                x0, y0, x1, y1 = r["box"]
                x0, y0, x1, y1 = x0 - 4, y0 - 4, x1 + 4, y1 + 4
                lim = limits.get(f"{key}_mm2")
                over = lim is not None and not lim.check(float(r["mm2"]))
                out.draw("polygon", [[x0, y0], [x1, y0], [x1, y1], [x0, y1]], f"{words} {r['mm2']:.0f} mm2",
                         style=None if over else "info")

    def judge(self, values: dict[str, Any], limits: dict[str, Limits]) -> list[tuple[int, str]]:
        """As every tool (same order: a drawing-compare failure keeps its reason code), but the comparison with the
        taught good part speaks plain words: 'Extra material (flash?) 412 mm2 at the lower edge, allowed up to
        150 mm2' (reason 15 "Against the good part"; 16 for missing material)."""
        failures = super().judge(values, limits)
        names = {i: v.name for i, v in enumerate(self.VALUES, start=1)}
        out: list[tuple[int, str]] = []
        for code, detail in failures:
            name = names.get(code, "")
            key = name.split("_")[0]
            x = values.get(name)
            if name in GOOD_VALUES and isinstance(x, (int, float)) and math.isfinite(float(x)):
                lim = limits[name]
                unit = "mm2" if name.endswith("mm2") else "px"
                where = values.get(f"{key}_where") or ""
                bound = f"allowed up to {lim.hi:g} {unit}" if lim.hi is not None else f"at least {lim.lo:g} {unit}"
                code = 15 if key == "flash" else 16
                words = "Extra material (flash?)" if key == "flash" else "Material missing (short shot?)"
                out.append((code, f"{words} {float(x):.0f} {unit} {where}, {bound}".replace("  ", " ")))
            else:
                out.append((code, detail))
        return out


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
           "ms": (time.perf_counter() - t0) * 1000.0,
           # lane FLASH: the segmented silhouette itself (analysis size) for the comparison with the taught good part
           "_obs": observed, "_vis": vis_b, "_geom": (x0, y0, kx, ky),
           # lane OUTLINE3: the drawing as seeded (inside = "probably part") for the re-check of missing material
           "_exp": exp_b}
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


# ---------------------------------------------------------------------------------------------------------------------
# Taught good-part outline (lane FLASH, 2026-11-26).
# The drawing and the real part differ all round (No.102: a 6-7 % band of "extra" and a 2-4 % largest extra region on
# the GOOD part), so the drawing compare needs loose limits and a moulding flash of 110 x 70 px passed. The tool can
# therefore also learn the part's OWN outline from the good teaching pictures: every good silhouette is mapped into the
# locator's part frame (mm), lined up with the others (robust edge fit: a flash blob does not pull it), and stacked into
# an occupancy map. Stored per part number in resources["good_outline"][tool id][part] as three small polygon sets in
# part mm - "mean" (in at least half the good pictures, used to line the reference up at run time), "envelope" (good
# material can reach this far) and "core" (always material on a good part) - so the program JSON stays small and the
# program signature (sha256 of the whole program) covers it. At run time the reference is lined up with this part's
# silhouette and: material outside the envelope (+ band) = extra (flash?), no material inside the core (- band) =
# missing (short shot?). Limits come from leave-one-out runs over the teaching pictures (worst good + margin).
GOOD_KEY = "good_outline"
GOOD_VERSION = 1
GOOD_VALUES = ("flash_mm2", "flash_px", "short_mm2", "short_px")
GOOD_RARE = 0.025    # from 80 good pictures on, material seen on fewer than 2.5 % of them is not "good part"
GOOD_TRIM_N = 10     # lane FLASH2: from 10 good pictures on, material (or a gap) seen on ONE of them is not good part
GOOD_KEEP_FRAC = 0.5  # ... unless that picture's own excursion is over half the limit: then it is kept (and named)


def good_outline_ref(resources: dict[str, Any], tool_id: str, part: str) -> dict[str, Any] | None:
    """The taught good-part outline of this tool and part number, or None (the tool then works on the drawing only)."""
    ref = ((resources.get(GOOD_KEY) or {}).get(tool_id) or {}).get(part)
    if not isinstance(ref, dict) or not ref.get("mean") or not ref.get("envelope"):
        return None
    return ref


def _mm_to_small(pose: Pose2D, geom: tuple[float, float, float, float]) -> np.ndarray:
    """2x3 affine: part mm -> analysis-size px of one silhouette measurement (see _measure)."""
    x0, y0, kx, ky = geom
    m = pose.matrix()
    return np.array([[kx * m[0, 0], kx * m[0, 1], kx * (m[0, 2] - x0 + 0.5) - 0.5],
                     [ky * m[1, 0], ky * m[1, 1], ky * (m[1, 2] - y0 + 0.5) - 0.5]], np.float64)


def _compose(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """a after b (2x3 affines)."""
    return np.hstack([a[:, :2] @ b[:, :2], (a[:, :2] @ b[:, 2:3] + a[:, 2:3])])


def _apply(t: np.ndarray, pts: np.ndarray) -> np.ndarray:
    return np.asarray(pts, np.float64).reshape(-1, 2) @ t[:, :2].T + t[:, 2]


def _fill(shape: tuple[int, int], polys: list[np.ndarray]) -> np.ndarray:
    out = np.zeros(shape, np.uint8)
    pts = [np.round(np.asarray(q, np.float64).reshape(-1, 2) * 16).astype(np.int32) for q in polys if len(q) >= 3]
    if pts:
        cv2.fillPoly(out, pts, 255, cv2.LINE_8, 4)
    return out


def _sdf(mask: np.ndarray) -> np.ndarray:
    """Signed distance to the mask's boundary (px): + outside, - inside."""
    m = (mask > 0).astype(np.uint8)
    out_d = cv2.distanceTransform(1 - m, cv2.DIST_L2, cv2.DIST_MASK_PRECISE)
    in_d = cv2.distanceTransform(m, cv2.DIST_L2, cv2.DIST_MASK_PRECISE)
    return (out_d - in_d).astype(np.float32)


def align_outline(pts: np.ndarray, sdf: np.ndarray, size: float) -> tuple[np.ndarray, float]:
    """Similarity (2x3) that moves boundary points onto the zero line of a signed distance map: Gauss-Newton with a
    shrinking truncation (points further than the truncation from the boundary - a flash blob, a short shot - do not
    pull), bounded to +-8 % size, +-6 deg and 15 % of the size. Returns (transform, median |distance| after)."""
    pts = np.asarray(pts, np.float64).reshape(-1, 2)
    if len(pts) < 8:
        return np.array([[1.0, 0, 0], [0, 1.0, 0]]), float("nan")
    if len(pts) > 400:
        pts = pts[np.linspace(0, len(pts) - 1, 400).astype(int)]
    gy, gx = np.gradient(sdf.astype(np.float32))
    stack = cv2.merge([sdf.astype(np.float32), gx.astype(np.float32), gy.astype(np.float32)])

    def look(p: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        mx = p[:, 0].astype(np.float32).reshape(1, -1)
        my = p[:, 1].astype(np.float32).reshape(1, -1)
        v = cv2.remap(stack, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE).reshape(-1, 3)
        return v[:, 0].astype(np.float64), v[:, 1:3].astype(np.float64)

    c = pts.mean(axis=0)
    q = pts - c
    perp = np.stack([-q[:, 1], q[:, 0]], axis=1)
    prm = np.zeros(4)                               # a (scale-1), b (rotation), tx, ty
    lim = np.array([0.08, math.radians(6.0), 0.15 * size, 0.15 * size])

    def moved(v: np.ndarray) -> np.ndarray:
        return c + (1.0 + v[0]) * q + v[1] * perp + v[2:4]

    for tau in (max(4.0, 0.05 * size), max(2.0, 0.025 * size), 1.5):
        for _ in range(10):
            p = moved(prm)
            r, g = look(p)
            w = (np.abs(r) < tau).astype(np.float64)
            if w.sum() < max(8, 0.3 * len(p)):
                break
            jac = np.stack([(g * q).sum(axis=1), (g * perp).sum(axis=1), g[:, 0], g[:, 1]], axis=1)
            jw = jac * w[:, None]
            h_m = jw.T @ jac + np.diag([1e-3 * size * size, 1e-3 * size * size, 1e-3, 1e-3])
            step = np.linalg.solve(h_m, -(jw.T @ r))
            prm = np.clip(prm + step, -lim, lim)
            if abs(step[2]) + abs(step[3]) < 0.02 and abs(step[0]) * size < 0.02 and abs(step[1]) * size < 0.02:
                break
    a, b = 1.0 + prm[0], prm[1]
    rot = np.array([[a, -b], [b, a]])
    t = np.hstack([rot, (c - rot @ c + prm[2:4]).reshape(2, 1)])
    resid = float(np.median(np.abs(look(moved(prm))[0])))
    return t, resid


def _contour_pts(mask: np.ndarray, step: float = 1.0) -> np.ndarray:
    cs, _ = cv2.findContours((mask > 0).astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not cs:
        return np.zeros((0, 2))
    pts = np.vstack([c.reshape(-1, 2) for c in cs if len(c) >= 8] or [np.zeros((0, 2))]).astype(np.float64)
    k = max(1, round(step))
    return pts[::k]


def _polys_mm(mask: np.ndarray, origin: np.ndarray, cell: float) -> list[list[list[float]]]:
    """Outer contours of a grid mask as simplified polygons in part mm (pixel centres)."""
    cs, _ = cv2.findContours((mask > 0).astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    out = []
    for c in cs:
        if cv2.contourArea(c) < 4:
            continue
        a = cv2.approxPolyDP(c, 0.35, True).reshape(-1, 2).astype(np.float64)
        if len(a) >= 3:
            mm = origin + a * cell
            out.append([[round(float(x), 2), round(float(y), 2)] for x, y in mm])
    return out


def _where(cx: float, cy: float, box: tuple[float, float, float, float]) -> str:
    """Plain words for a place on the part as seen in the picture."""
    x0, y0, x1, y1 = box
    fx = (cx - x0) / max(1e-6, x1 - x0)
    fy = (cy - y0) / max(1e-6, y1 - y0)
    v = "upper" if fy < 0.3 else ("lower" if fy > 0.7 else "")
    h = "left" if fx < 0.3 else ("right" if fx > 0.7 else "")
    if v and h:
        return f"at the {v} {h} corner"
    if v:
        return f"at the {v} edge"
    if h:
        return f"at the {h} edge"
    return "near the middle"


def good_outline_compare(stats: dict[str, Any], pose: Pose2D, ref: dict[str, Any],
                         params: dict[str, Any]) -> dict[str, Any]:
    """This part's silhouette (from silhouette_compare) against the taught good outline: largest extra region
    (flash?) and largest missing region (short shot?) in mm2 / px with place and box. See GOOD_KEY."""
    t0 = time.perf_counter()
    obs = stats["_obs"] > 0
    vis = stats["_vis"]
    geom = stats["_geom"]
    x0, y0, kx, ky = geom
    sh, sw = obs.shape
    a = _mm_to_small(pose, geom)
    mean_polys = [_apply(a, np.asarray(p, np.float64)) for p in ref["mean"]]
    size = float(max(sw, sh))
    pts = np.vstack([_contour_pts(_fill((sh, sw), mean_polys))]) if mean_polys else np.zeros((0, 2))
    sdf = _sdf(obs.astype(np.uint8))
    t, resid = align_outline(pts, sdf, size) if len(pts) else (np.array([[1.0, 0, 0], [0, 1.0, 0]]), float("nan"))
    ta = _compose(t, a)
    env = _fill((sh, sw), [_apply(ta, np.asarray(p, np.float64)) for p in ref["envelope"]])
    core = _fill((sh, sw), [_apply(ta, np.asarray(p, np.float64)) for p in ref.get("core") or ref["mean"]])
    k = 0.5 * (kx + ky)
    band = max(0.0, float(params.get("good_band_mm", 1.0)) * pose.scale * k)
    rb = round(band)
    if rb > 0:
        el = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * rb + 1, 2 * rb + 1))
        env = cv2.dilate(env, el)
        core = cv2.erode(core, el)
    extra = (obs & (env == 0) & vis).astype(np.uint8)
    missing = ((core > 0) & ~obs & vis).astype(np.uint8)
    ro = int(params.get("good_open_px", 1))
    if ro > 0:
        el = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * ro + 1, 2 * ro + 1))
        extra = cv2.morphologyEx(extra, cv2.MORPH_OPEN, el)
        missing = cv2.morphologyEx(missing, cv2.MORPH_OPEN, el)
    mean_full = [(_apply(t, q) + 0.5) / np.array([kx, ky]) + np.array([x0 - 0.5, y0 - 0.5]) for q in mean_polys]
    allp = np.vstack(mean_full) if mean_full else np.array([[0.0, 0.0], [1.0, 1.0]])
    box = (float(allp[:, 0].min()), float(allp[:, 1].min()), float(allp[:, 0].max()), float(allp[:, 1].max()))
    per_px = 1.0 / (kx * ky)
    mm2_per_px = 1.0 / (pose.scale * pose.scale)
    min_mm2 = float(params.get("good_min_mm2", 0.0))

    exp_seed = stats.get("_exp")

    def largest(mask: np.ndarray) -> dict[str, Any]:
        n, _lab, st, cen = cv2.connectedComponentsWithStats(mask, connectivity=8)
        best = None
        for i in range(1, n):
            area_px = float(st[i, cv2.CC_STAT_AREA]) * per_px
            if area_px * mm2_per_px < min_mm2:
                continue
            if best is None or area_px > best[0]:
                best = (area_px, i)
        if best is None:
            return {"px": 0.0, "mm2": 0.0, "x": float("nan"), "y": float("nan"), "box": None, "where": "",
                    "edge": False, "seed_out": 0.0}
        i = best[1]
        bx, by, bw, bh = (int(v) for v in st[i, :4])
        cx = (float(cen[i][0]) + 0.5) / kx + x0 - 0.5
        cy = (float(cen[i][1]) + 0.5) / ky + y0 - 0.5
        fb = [(bx) / kx + x0 - 0.5, (by) / ky + y0 - 0.5, (bx + bw) / kx + x0 - 0.5, (by + bh) / ky + y0 - 0.5]
        # edge: the region reaches the analysis crop's border - only possible at the drawing's extreme points, where
        # the search band runs to the crop's edge and no definite background holds the colour models (lane OUTLINE3)
        edge = bx <= 0 or by <= 0 or bx + bw >= sw or by + bh >= sh
        # seed_out: share of the region outside the drawing that seeded the separation - where the seed itself said
        # "probably background" (a drawing placed off by the locator leaves a corner of the part there)
        reg = _lab == i
        seed_out = float((reg & ~exp_seed).sum()) / max(1.0, float(reg.sum())) if exp_seed is not None else 0.0
        return {"px": best[0], "mm2": best[0] * mm2_per_px, "x": cx, "y": cy, "box": fb, "where": _where(cx, cy, box),
                "edge": bool(edge), "seed_out": seed_out}

    fl, sh_ = largest(extra), largest(missing)
    return {"flash": fl, "short": sh_, "align": t, "resid_px": resid, "envelope_full": [
        (_apply(ta, np.asarray(p, np.float64)) + 0.5) / np.array([kx, ky]) + np.array([x0 - 0.5, y0 - 0.5])
        for p in ref["envelope"]], "ms": (time.perf_counter() - t0) * 1000.0}


# Re-check of extra material at the search area's edge (lane OUTLINE3, 2026-11-26). The part is separated from the
# background by GrabCut seeded with the drawing at the locator's pose; the search band around the drawing runs to the
# crop's edge at the drawing's extreme points, where no definite background holds the colour models. On No.102 (dark
# part, dark cabinet post next to the lower-left tip) the SAME picture read 0 mm2 at one locator pose and 2,760 mm2
# of "flash" running into that edge at a pose 0.5 px away (#1077 / #1070 - the live false NG; #1138 the same), and the
# locator jumps between three poses 1.4 deg / 2.5 % apart on the static part. Real flash there is pose-sensitive too
# (a 60 x 40 px flash at the lower left read 544 mm2 at the locator's pose and 124 at the lined-up pose), so nothing
# else changes: the part is measured as before; only when the largest extra region is over the limit AND reaches the
# crop's edge is the part separated again at the pose where the taught good outline lines up with it, and only what
# both separations see counts (the smaller). The line-up (good_corr_*) is recorded on every part; a correction beyond
# GOOD_OFF_* means the locator's position is off (or a very different part): reason R_POSE_OFF, not flash.
GOOD_SEED_OUT = 0.5         # missing material is re-checked when at least this share lies outside the seeding drawing
GOOD_OFF_DEG = 4.0          # correction that means "the locator's position is off" (the line-up is bounded at 6 deg)
GOOD_OFF_SCALE_PCT = 5.0    # ... size change (bounded at 8 %)
GOOD_OFF_FRAC = 0.10        # ... largest move of the outline, x the outline's radius


def pose_from_small(ta: np.ndarray, geom: tuple[float, float, float, float]) -> Pose2D:
    """The Pose2D whose _mm_to_small(pose, geom) is (the similarity part of) ta - inverse of _mm_to_small."""
    x0, y0, kx, ky = geom
    f = np.vstack([ta[0] / kx, ta[1] / ky])
    f[0, 2] = (ta[0, 2] + 0.5) / kx + x0 - 0.5
    f[1, 2] = (ta[1, 2] + 0.5) / ky + y0 - 0.5
    s = math.sqrt(abs(float(np.linalg.det(f[:, :2]))))
    th = math.atan2(f[1, 0] - f[0, 1], f[0, 0] + f[1, 1])
    return Pose2D(float(f[0, 2]), float(f[1, 2]), th, s)


def outline_correction(located: Pose2D, lined_up: Pose2D, ref: dict[str, Any]) -> dict[str, float]:
    """How far the taught good outline moved from the locator's pose to where it lines up with the part: turn (deg),
    size (%), largest move of the outline (mm) and the outline's radius (mm)."""
    pts = np.vstack([np.asarray(p, np.float64).reshape(-1, 2) for p in ref["mean"]])
    move = np.hypot(*(lined_up.apply(pts) - located.apply(pts)).T)
    c = pts.mean(axis=0)
    dth = lined_up.theta - located.theta
    return {"deg": math.degrees(math.atan2(math.sin(dth), math.cos(dth))),
            "scale_pct": 100.0 * (lined_up.scale / located.scale - 1.0),
            "mm": float(move.max()) / located.scale, "radius_mm": float(np.hypot(*(pts - c).T).max())}


def far_off(corr: dict[str, float]) -> str | None:
    """Plain words when the correction is more than the locator's noise can explain, else None."""
    lim_mm = GOOD_OFF_FRAC * corr["radius_mm"]
    if abs(corr["deg"]) <= GOOD_OFF_DEG and abs(corr["scale_pct"]) <= GOOD_OFF_SCALE_PCT and corr["mm"] <= lim_mm:
        return None
    return (f"the taught good outline fits this part only {corr['deg']:+.1f} deg / {corr['scale_pct']:+.1f} % / "
            f"{corr['mm']:.0f} mm away from the locator's position (more than {GOOD_OFF_DEG:g} deg / "
            f"{GOOD_OFF_SCALE_PCT:g} % / {lim_mm:.0f} mm). The part is not where the locator says (moved, other part, "
            f"something in the way or a large piece missing): not judged as flash or short shot")


def observe_silhouette(resources: dict[str, Any], spec: Any, img: np.ndarray, part: str, pose: Pose2D,
                       fixture: str = "locator") -> dict[str, Any]:
    """silhouette_compare for one picture at the given fixture pose, exactly as the tool measures it."""
    params = parse_params(getattr(spec, "params", None) or {}, SilhouetteInspect.PARAMS)
    fid = params.get("cad_tool") or getattr(spec, "fixture", None) or fixture
    entry = cadviews.view_entry(resources, fid)
    view = cadviews.view_for(entry, part)
    if view is None:
        raise ValueError(f"{fid} has no view of {part}")
    frame = img if isinstance(img, FrameImage) else FrameImage(img)
    if params.get("local_align"):
        pose = polish_pose(frame, entry, part, pose)
    poly = cadviews.outline_in_image(view, entry, pose)
    ign_mm = ((resources.get("silhouette_ignore") or {}).get(getattr(spec, "id", "")) or {}).get(part, [])
    ignore = [pose.apply(np.asarray(q, np.float64)) for q in ign_mm]
    stats = silhouette_compare(frame, poly, pose.scale, params, ignore)
    stats["_pose"] = pose
    stats["_params"] = params
    stats["_poly_mm"] = pose.inverse_apply(poly)
    # lane OUTLINE3: what SilhouetteInspect._good_part needs for the re-check
    stats["_recheck"] = (frame, lambda p: cadviews.outline_in_image(view, entry, p), ign_mm)
    return stats


def _ref_counts(n: int, trim: bool) -> tuple[int, int]:
    """(pictures with material needed for the envelope, for the core). Untrimmed: material on at least one good
    picture / on all of them; from 80 pictures on, GOOD_RARE of them. Trimmed (the stored outline, from GOOD_TRIM_N
    pictures on): material - or a gap - seen on ONE picture only does not count (lane FLASH2)."""
    out_n = max(1, int(GOOD_RARE * n))
    if trim and n >= GOOD_TRIM_N:
        out_n = max(out_n, 2)
    return out_n, max(1, n - out_n + 1)


def _ref_from_masks(masks: list[np.ndarray], origin: np.ndarray, cell: float, skip: int | None = None,
                    trim: bool = False, keep_extra: tuple[int, ...] = (), keep_missing: tuple[int, ...] = (),
                    ) -> dict[str, Any]:
    """Reference polygons from lined-up good silhouettes. keep_extra / keep_missing (indices into masks): pictures
    whose own extra material stays good part (envelope) / whose own gaps stay allowed (core) although trimmed."""
    use = [m for i, m in enumerate(masks) if i != skip]
    n = len(use)
    occ = np.sum([m.astype(np.uint16) for m in use], axis=0)
    out_n, in_n = _ref_counts(n, trim)
    env = occ >= out_n
    core = occ >= in_n
    for i in keep_extra:
        if i != skip:
            env |= masks[i] > 0
    for i in keep_missing:
        if i != skip:
            core &= masks[i] > 0
    return {"mean": _polys_mm(occ * 2 >= n, origin, cell), "envelope": _polys_mm(env, origin, cell),
            "core": _polys_mm(core, origin, cell), "n": n}


def learn_good_outline(resources: dict[str, Any], spec: Any, items: list[tuple[np.ndarray, Pose2D, str]],
                       ) -> dict[str, Any]:
    """Learn the good-part outline from good pictures: items = (image, fixture pose, part number). Returns
    {"refs": {part: ref}, "loo": [{flash_mm2, flash_px, short_mm2, short_px, ...} per picture], "limits": {...},
    "notes": [...], "spread": {...}}. Leave-one-out: every picture is compared with the outline learned from the
    others (the same code as the run), so the limits rest on how much a good part really differs from the others.
    The stored outline is trimmed from GOOD_TRIM_N pictures on (one odd picture does not widen it for every part),
    except where a picture would fail on its own outline: that picture keeps its outline there and is named in notes."""
    by_part: dict[str, list[dict[str, Any]]] = {}
    notes: list[str] = []
    for i, (img, pose, part) in enumerate(items, start=1):
        st = observe_silhouette(resources, spec, img, part, pose)
        st["_index"] = i
        by_part.setdefault(part, []).append(st)
    refs: dict[str, Any] = {}
    loo: list[dict[str, Any]] = []
    spread: dict[str, Any] = {}
    learned: dict[str, tuple[list[np.ndarray], np.ndarray, float, dict[str, Any], np.ndarray]] = {}
    for part, sts in by_part.items():
        p0 = sts[0]
        params = p0["_params"]
        _x0, _y0, kx, ky = p0["_geom"]
        k = 0.5 * (kx + ky)
        cell = 1.0 / (p0["_pose"].scale * k)          # one grid cell = one analysis px of the first picture
        pad = float(params["band_mm"]) + 2.0
        lo = p0["_poly_mm"].min(axis=0) - pad
        hi = p0["_poly_mm"].max(axis=0) + pad
        gw, gh = math.ceil((hi[0] - lo[0]) / cell) + 1, math.ceil((hi[1] - lo[1]) / cell) + 1
        g = np.array([[cell, 0.0, lo[0]], [0.0, cell, lo[1]]])

        def grid_masks(sts_: list[dict[str, Any]]) -> list[np.ndarray]:
            out_: list[np.ndarray] = []
            for st in sts_:
                gs = _compose(_mm_to_small(st["_pose"], st["_geom"]), g)          # grid -> analysis px
                m = cv2.warpAffine(st["_obs"], gs, (gw, gh), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)
                out_.append((m > 127).astype(np.uint8))
            return out_

        def line_up(masks_: list[np.ndarray]) -> tuple[list[np.ndarray], list[float]]:
            """line every silhouette up with the first, then with the mean of all (two passes); then put the stack
            back into the AVERAGE locator frame (lane OUTLINE3): the line-up's frame is the first picture's, and each
            pass shrinks it a little (contour points sit half a cell inside, the distance map's zero on the edge) -
            3 % in size after the passes on a clean synthetic part. The line-up correction (good_corr_*) and the
            re-check pose are measured from that frame, so it must be the locators' average."""
            aligned_ = list(masks_)
            shifts_: list[float] = []
            ts_: list[np.ndarray] = []
            for _ in range(2):
                occ_ = np.sum([m.astype(np.uint16) for m in aligned_], axis=0)
                refm = (occ_ * 2 >= len(aligned_)).astype(np.uint8) if len(aligned_) > 1 else aligned_[0]
                pts = _contour_pts(refm)
                new, shifts_, ts_ = [], [], []
                for m in masks_:
                    t, _r = align_outline(pts, _sdf(m), float(max(gw, gh)))
                    # t moves reference points onto this silhouette: sample this silhouette there
                    new.append((cv2.warpAffine(m * 255, t, (gw, gh), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)
                                > 127).astype(np.uint8))
                    shifts_.append(float(np.hypot(t[0, 2], t[1, 2])) * cell)
                    ts_.append(np.asarray(t, np.float64))
                aligned_ = new
            if len(ts_) > 1:
                back = cv2.invertAffineTransform(np.mean(ts_, axis=0))
                aligned_ = [(cv2.warpAffine(m * 255, _compose(t, back), (gw, gh),
                                            flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP) > 127).astype(np.uint8)
                            for m, t in zip(masks_, ts_)]
            return aligned_, shifts_

        masks = grid_masks(sts)
        aligned, shifts = line_up(masks)
        occ = np.sum([m.astype(np.uint16) for m in aligned], axis=0)
        ring = (occ > 0) & (occ < len(aligned))
        spread[part] = {"pictures": len(aligned), "unsure_mm2": round(float(ring.sum()) * cell * cell, 1),
                        "align_mm_max": round(max(shifts), 2) if shifts else 0.0}
        # leave-one-out against ALL the others (untrimmed): with the trimmed outline stored below, a teaching
        # picture reads exactly this value at run time (its own material counts once)
        for j, st in enumerate(sts):
            if len(aligned) < 2:
                break
            r_j = _ref_from_masks(aligned, lo, cell, skip=j)
            cmp_ = good_outline_compare(st, st["_pose"], r_j, params)
            loo.append({"picture": st["_index"], "part": part, "flash_mm2": cmp_["flash"]["mm2"],
                        "flash_px": cmp_["flash"]["px"], "short_mm2": cmp_["short"]["mm2"],
                        "short_px": cmp_["short"]["px"], "flash_where": cmp_["flash"]["where"],
                        "short_where": cmp_["short"]["where"], "resid_px": cmp_["resid_px"]})
        learned[part] = (aligned, lo, cell, params, occ)
    # lane FLASH2: the stored outline is TRIMMED - from GOOD_TRIM_N pictures on, material (or a gap) seen on one good
    # picture only is not good part, so one odd picture cannot open the envelope (or shrink the core) for every
    # part. A picture whose own excursion is over half the limit (it would fail on its own outline) keeps it, named
    # in the notes: on No.102 the shadow at the upper-left tip (#1004) recurs on 3 of 39 later good parts.
    from ..inspect.auto_limits import good_outline_limits
    lims, _lnotes = good_outline_limits({"refs": {p: {"area_mm2": round(float((v[4] * 2 >= len(v[0])).sum())
                                                                        * v[2] * v[2], 1)} for p, v in learned.items()},
                                         "loo": loo})
    n_all = len(items)
    for part, (aligned, lo, cell, params, occ) in learned.items():
        idx = {st["_index"]: j for j, st in enumerate(by_part[part])}
        keep: dict[str, list[int]] = {"flash": [], "short": []}
        for r in loo:
            if r["part"] != part:
                continue
            for key, kept in keep.items():
                lim = lims.get(f"{key}_mm2")
                if lim is not None and lim.hi is not None and float(r[f"{key}_mm2"]) > GOOD_KEEP_FRAC * lim.hi:
                    kept.append(idx[r["picture"]])
                    words = ("extra material (flash?)", "is kept as good part there") if key == "flash" else \
                        ("missing material (short shot?)", "stays allowed there")
                    notes.append(f"Good picture {r['picture']} of {n_all} measured {float(r[f'{key}_mm2']):.0f} mm2 "
                                 f"of {words[0]} {r[f'{key}_where'] or ''} against the others: its outline {words[1]}"
                                 f", so up to about that much at that place passes. Elsewhere one odd good picture "
                                 f"does not widen the taught outline.".replace("  ", " "))
        ref = _ref_from_masks(aligned, lo, cell, trim=True, keep_extra=tuple(keep["flash"]),
                              keep_missing=tuple(keep["short"]))
        out_n, in_n = _ref_counts(len(aligned), True)
        ref.update({"version": GOOD_VERSION, "cell_mm": round(cell, 4), "band_mm": float(params["good_band_mm"]),
                    "area_mm2": round(float((occ * 2 >= len(aligned)).sum()) * cell * cell, 1),
                    "envelope_min": out_n, "core_min": in_n,
                    "kept": {"extra": sorted(by_part[part][j]["_index"] for j in keep["flash"]),
                             "missing": sorted(by_part[part][j]["_index"] for j in keep["short"])}})
        refs[part] = ref
        spread[part].update({"envelope_min": out_n, "core_min": in_n})
    if len(items) < 3:
        notes.append(f"The good outline was learned from {len(items)} picture{'s' if len(items) != 1 else ''}: use 3 "
                     "or more good pictures so the limits rest on a measured spread.")
    return {"refs": refs, "loo": loo, "notes": notes, "spread": spread}
