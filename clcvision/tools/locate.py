"""Locating tools: they set ToolResult.pose (part mm -> image px) for the tools that use them as fixture.

Fail-closed rule (lane 08 s2.1.5, QA lane 12 s4.1): a locator that is not OK makes every dependent tool
NOT_EXECUTED and the part NG; the executor enforces this, the locator only has to judge honestly.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np

from ..cad import orientation
from ..model.geometry import Pose2D
from ..model.program import Limits, ROISpec
from ..model.status import ToolStatus
from .base import ToolContext
from .common import (R_NOT_TAUGHT, BaseTool, FrameImage, ParamError, ParamSpec, ResultBuilder, ToolFailure,
                     ValueSpec, binarize, local_frame, region_from_polygon, register_tool, roi_polygon,
                     short_label)
from .matching import KeypointModel, PatternModel
from .options import fast_locator
from .resources import LruCache, digest, png_b64_decode

_MODELS = LruCache(16)
_TEMPLATES = LruCache(64)      # decoded templates by content digest (lane SPEED: a PNG decode per tool per part before)


@dataclass(frozen=True)
class TemplateResource:
    template: np.ndarray          # uint8 grey
    mask: np.ndarray | None       # uint8 0/255 support, None = whole crop
    ref: tuple[float, float]      # template px of the part origin
    px_per_mm: float
    key: str


def template_resource(resources: dict[str, Any], tool_id: str) -> TemplateResource:
    """Decoded resources["templates"][tool_id]; missing or corrupt -> ERROR 94 (never a guess)."""
    entry = (resources.get("templates") or {}).get(tool_id)
    if not isinstance(entry, dict) or "png_b64" not in entry:
        raise ToolFailure(ToolStatus.ERROR, R_NOT_TAUGHT, "no pattern template - teach the locator")
    try:
        key = digest("template", entry["png_b64"], entry.get("mask_png_b64") or "", entry.get("ref_x"),
                     entry.get("ref_y"), entry.get("px_per_mm"))
    except TypeError:
        return _decode_template(entry)
    return _TEMPLATES.get_or_create(key, lambda: _decode_template(entry))


def _decode_template(entry: dict[str, Any]) -> TemplateResource:
    """Decodes and checks one template entry (raises ToolFailure, which is never cached)."""
    try:
        template = png_b64_decode(entry["png_b64"], cv2.IMREAD_GRAYSCALE)
        mask = png_b64_decode(entry["mask_png_b64"], cv2.IMREAD_GRAYSCALE) if entry.get("mask_png_b64") else None
        ref = (float(entry["ref_x"]), float(entry["ref_y"]))
        scale = float(entry["px_per_mm"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ToolFailure(ToolStatus.ERROR, R_NOT_TAUGHT, f"pattern template unreadable ({exc})") from exc
    if mask is not None and mask.shape != template.shape:
        raise ToolFailure(ToolStatus.ERROR, R_NOT_TAUGHT, "template mask size differs from the template")
    if not (math.isfinite(scale) and scale > 0 and all(math.isfinite(v) for v in ref)):
        raise ToolFailure(ToolStatus.ERROR, R_NOT_TAUGHT, "template scale / reference invalid")
    key = digest(entry["png_b64"], entry.get("mask_png_b64") or "", ref, scale)
    template.setflags(write=False)               # shared by every part: nobody may draw into it
    if mask is not None:
        mask.setflags(write=False)
    return TemplateResource(template, mask, ref, scale, key)


def pattern_model(res: TemplateResource, px_per_mm: float, angle_range: float, levels: int | None,
                  fast: bool = False) -> PatternModel:
    """Cached prepared model; the template is resampled when the station scale differs by > 1 %.
    fast: the program option fast_locator (clcvision.engine.options) - big templates refine on a reduced level."""
    ratio = px_per_mm / res.px_per_mm
    if abs(ratio - 1.0) <= 0.01:
        ratio = 1.0

    def build() -> PatternModel:
        templ, mask, ref = res.template, res.mask, res.ref
        if ratio != 1.0:
            size = (max(8, int(round(templ.shape[1] * ratio))), max(8, int(round(templ.shape[0] * ratio))))
            interp = cv2.INTER_AREA if ratio < 1 else cv2.INTER_LINEAR
            templ = cv2.resize(templ, size, interpolation=interp)
            mask = None if mask is None else cv2.resize(mask, size, interpolation=cv2.INTER_NEAREST)
            ref = ((ref[0] + 0.5) * ratio - 0.5, (ref[1] + 0.5) * ratio - 0.5)
        return PatternModel(templ, mask, ref, angle_range, levels, fast=fast)

    key = digest(res.key, round(ratio, 4), angle_range, levels) if not fast else \
        digest(res.key, round(ratio, 4), angle_range, levels, "fast")
    try:
        return _MODELS.get_or_create(key, build)
    except ValueError as exc:
        raise ToolFailure(ToolStatus.ERROR, R_NOT_TAUGHT, f"pattern template unusable ({exc})") from exc


def _rotation(angle_deg: float) -> np.ndarray:
    a = math.radians(angle_deg)
    return np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]])


@register_tool
class PatternLocate(BaseTool):
    """locate.pattern - rotation-tolerant pattern search (normalised grey correlation).

    The ROI is the model region drawn on the master image; teach crops it as the template and stores
    resources["templates"][tool_id] = {png_b64, mask_png_b64?, ref_x, ref_y, px_per_mm}. The part origin
    (ref) is the ROI centre, so the pose angle is 0 and the origin is the ROI centre on the master image.

    Params: angle_range_deg (+/- search rotation, default 15); search_area "image" (whole frame, default)
    or "roi" (taught ROI grown by search_margin_mm, following the fixture); pyramid_levels (empty = auto).
    Values: score (NCC, 1 = identical), x_px / y_px (part origin, image px), angle_deg (clockwise vs the
    template). Default limit: score >= 0.6. Pose: Pose2D(x_px, y_px, angle, px_per_mm).
    Reasons: 1 score out of limits -> part missing, wrong part or badly seated (reseat; check the nest);
    2-4 position / angle outside the taught envelope -> reseat the part, check the nest;
    20 pattern not found (search window smaller than the template) -> enlarge search_margin_mm;
    94 not taught / template unusable -> teach the locator on a good part; 90/91/93 common ROI/param errors.
    Measured (tests/test_tools_locate.py, this workstation): 1280 x 960 frame, 70 x 50 mm template at
    4 px/mm (281 x 201 px), +/-15 deg, whole-frame search: 23 ms per locate after the first call (the first
    call also builds and caches the model). Accuracy: <= 0.1 px / 0.1 deg on exactly warped images.
    """

    TYPE = "locate.pattern"
    LABEL = "Pattern locate"
    CATEGORY = "locate"
    DESCRIPTION = "Finds the taught pattern (rotation +/- range) and provides the part pose for fixtured tools."
    PARAMS = (
        ParamSpec("orientation_required", "bool", False, "Verify the taught fixed mounting holes"),
        ParamSpec("method", "enum", "correlation", "Correlation, or rotation-invariant keypoints for a textured part",
                  choices=("correlation", "keypoints")),
        ParamSpec("angle_range_deg", "float", 15.0, "Search rotation range (+/-)", "deg", minimum=0.0, maximum=180.0),
        ParamSpec("search_area", "enum", "image", "Search the whole image or around the taught ROI",
                  choices=("image", "roi")),
        ParamSpec("search_margin_mm", "float", 10.0, "Margin around the ROI when search_area is roi", "mm",
                  minimum=0.0),
        ParamSpec("pyramid_levels", "int", None, "Pyramid reductions (empty = automatic)", minimum=0, maximum=5,
                  nullable=True),
    )
    VALUES = (
        ValueSpec("score", "", "Correlation or geometrically consistent keypoint share (0–1 for keypoints)", teach="lo",
                  action="Part missing, wrong part or badly seated: reseat the part; check nest and lighting."),
        ValueSpec("x_px", "px", "Image x of the part origin", action="Reseat the part; check the nest."),
        ValueSpec("y_px", "px", "Image y of the part origin", action="Reseat the part; check the nest."),
        ValueSpec("angle_deg", "deg", "Part rotation vs. the template (clockwise-positive)",
                  action="Reseat the part; check the nest."),
    )
    REASONS = {20: ("Pattern not found", "Enlarge the search margin or check that the part is in view."),
               orientation.ORIENTATION_REASON: ("Orientation not proven", "Check part hand, visible face and mounting holes.")}
    DEFAULT_LIMITS = {"score": Limits(lo=0.6)}
    ROI_SHAPES = ("rect", "circle", "polygon")
    PROVIDES_POSE = True

    def evaluate(self, ctx: ToolContext, img: FrameImage, params: dict[str, Any], out: ResultBuilder) -> None:
        res = template_resource(ctx.resources, self.spec.id)
        box = (0, 0, img.width, img.height)
        if params["search_area"] == "roi":
            frame = local_frame(self.spec.roi)
            margin = params["search_margin_mm"]
            window = ROISpec(shape="rect", cx=frame.cx, cy=frame.cy, w=frame.w + 2 * margin,
                             h=frame.h + 2 * margin, angle_deg=frame.angle_deg)
            poly = roi_polygon(window, ctx.pose)
            out.draw("polygon", poly, "search", style="info")
            box = region_from_polygon(poly, img.shape).box
        scale = 1.0
        if params["method"] == "keypoints":
            model = _MODELS.get_or_create(digest("keypoints", res.key),
                                           lambda: KeypointModel(res.template, res.mask, res.ref))
            found = model.find(img.gray_u8(box))
            if found is None:
                raise ToolFailure(ToolStatus.NG, 20, "not enough consistent part landmarks")
            m, image_scale = found
            if abs(m.angle_deg) > params["angle_range_deg"] + 0.1:
                raise ToolFailure(ToolStatus.NG, 20, "part rotation outside the taught range")
            scale = image_scale * res.px_per_mm / ctx.px_per_mm
            w, h = model.size
            ref = model.ref
            # The match is in pixels of the original template, unlike the resized correlation template.
            outline_scale = image_scale
        else:
            model = pattern_model(res, ctx.px_per_mm, params["angle_range_deg"], params["pyramid_levels"],
                                  fast=fast_locator(ctx.resources))
            matches = model.find(img.gray(box))
            if not matches:
                raise ToolFailure(ToolStatus.NG, 20, "search window smaller than the template")
            m = matches[0]
            w, h = model.size
            ref = np.asarray(model.levels[0].ref)
            outline_scale = 1.0
        x, y = m.x + box[0], m.y + box[1]
        out.set("score", m.score)
        out.set("x_px", x)
        out.set("y_px", y)
        out.set("angle_deg", m.angle_deg)
        out.pose = Pose2D(x, y, math.radians(m.angle_deg), float(ctx.px_per_mm) * scale)
        if params["orientation_required"]:
            reference = ctx.resources.get("pattern_orientation", {}).get(self.spec.id)
            if not orientation.valid(reference):
                raise ToolFailure(ToolStatus.NG, orientation.ORIENTATION_REASON, "No usable taught orientation landmarks")
            _, score, alternative, (dx, dy), points, hits = orientation.select(img.gray_u8(), [out.pose], reference)
            accepted = hits >= orientation.HOLE_MIN_SCORE
            out.set("orientation_holes", int(np.count_nonzero(accepted)))
            out.set("orientation_score", score)
            out.set("orientation_rival", alternative)
            for site, point, good in zip(reference["landmarks"], points, accepted, strict=True):
                out.draw("point", [point], site["id"], style="ok" if good else "ng")
            if score <= 0 or (alternative > 0 and score - alternative < orientation.RIVAL_MARGIN):
                raise ToolFailure(ToolStatus.NG, orientation.ORIENTATION_REASON,
                                  "Fixed mounting holes do not prove the taught hand and face")
            x, y = x + dx, y + dy
            out.set("x_px", x)
            out.set("y_px", y)
            out.pose = Pose2D(x, y, out.pose.theta, out.pose.scale)
        r = _rotation(m.angle_deg)
        corners = np.array([[-0.5, -0.5], [w - 0.5, -0.5], [w - 0.5, h - 0.5], [-0.5, h - 0.5]])
        outline = outline_scale * (corners - ref) @ r.T + np.array([x, y])
        out.draw("polygon", outline, f"{short_label(self.spec)} {m.score:.2f}")
        out.draw("point", [[x, y]])
        axis = 0.25 * min(w, h)
        out.draw("line", [[x, y], [x + axis * r[0, 0], y + axis * r[1, 0]]])


@register_tool
class BlobLocate(BaseTool):
    """locate.blob - largest blob in the ROI gives the part position and principal-axis orientation.

    Params: polarity bright|dark; threshold_mode otsu|fixed; threshold (0-255 scale, fixed mode);
    min_contrast (Otsu classes must differ by this many grey levels, else nothing is found);
    min_area_mm2; orientation moments|none; ref_angle_deg (principal-axis angle at teach; the pose angle
    is relative to it, so the pose is image-aligned on the master image).
    Values: area_mm2, x_px, y_px (centroid), angle_deg (pose angle, clockwise, (-90, 90]),
    axis_deg (raw principal-axis angle in the image; only with orientation = moments).
    Pose: Pose2D(x_px, y_px, angle, px_per_mm).
    Reasons: 1 area out of limits -> wrong or damaged part; 2-5 position/angle outside limits -> reseat;
    20 no blob found -> part missing or threshold wrong (check part, lighting, threshold);
    21 blob nearly round, orientation undefined -> use orientation = none or another locator;
    90/91/92/93 common ROI / image / parameter errors.
    """

    TYPE = "locate.blob"
    LABEL = "Blob locate"
    CATEGORY = "locate"
    DESCRIPTION = "Locates the part by its largest bright or dark blob (centroid and principal axis)."
    PARAMS = (
        ParamSpec("polarity", "enum", "bright", "Blob brighter or darker than its surroundings",
                  choices=("bright", "dark")),
        ParamSpec("threshold_mode", "enum", "otsu", "Automatic (Otsu) or fixed threshold", choices=("otsu", "fixed")),
        ParamSpec("threshold", "float", 128.0, "Fixed threshold (0-255 grey scale)", minimum=0.0, maximum=255.0),
        ParamSpec("min_contrast", "float", 10.0, "Minimum Otsu class separation", "grey", minimum=0.0),
        ParamSpec("min_area_mm2", "float", 0.0, "Ignore blobs smaller than this", "mm2", minimum=0.0),
        ParamSpec("orientation", "enum", "moments", "Angle from the principal axis or none (0)",
                  choices=("moments", "none")),
        ParamSpec("ref_angle_deg", "float", 0.0, "Principal-axis angle on the master image", "deg",
                  minimum=-90.0, maximum=90.0),
    )
    VALUES = (
        ValueSpec("area_mm2", "mm2", "Blob area", teach="both", floor=0.5,
                  action="Wrong or damaged part: check the part against the master."),
        ValueSpec("x_px", "px", "Blob centroid x", action="Reseat the part; check the nest."),
        ValueSpec("y_px", "px", "Blob centroid y", action="Reseat the part; check the nest."),
        ValueSpec("angle_deg", "deg", "Part rotation vs. the taught axis (clockwise)",
                  action="Reseat the part; check the nest."),
        ValueSpec("axis_deg", "deg", "Principal-axis angle in the image (teach sets ref_angle_deg from it)",
                  action="Reseat the part; check the nest."),
    )
    REASONS = {
        20: ("No blob found", "Part missing or threshold wrong: check the part, the lighting and the threshold."),
        21: ("Blob orientation undefined (nearly round)", "Set orientation = none or use a pattern locator."),
    }
    PROVIDES_POSE = True

    def evaluate(self, ctx: ToolContext, img: FrameImage, params: dict[str, Any], out: ResultBuilder) -> None:
        region = self.region(ctx, img, out)
        gray = img.gray(region.box)
        binary, _level = binarize(gray, region.mask, params["polarity"], params["threshold_mode"],
                                  params["threshold"], params["min_contrast"])
        n, labels, stats, _ = cv2.connectedComponentsWithStats(binary, connectivity=8)
        scale2 = ctx.px_per_mm ** 2
        areas = stats[1:, cv2.CC_STAT_AREA].astype(np.float64)
        ok = np.nonzero(areas / scale2 >= params["min_area_mm2"])[0] if n > 1 else np.array([], int)
        if ok.size == 0:
            raise ToolFailure(ToolStatus.NG, 20, "no blob in the ROI")
        label = int(ok[np.argmax(areas[ok])]) + 1
        blob = (labels == label).astype(np.uint8)
        mom = cv2.moments(blob, binaryImage=True)
        x0, y0 = region.box[0], region.box[1]
        cx, cy = mom["m10"] / mom["m00"] + x0, mom["m01"] / mom["m00"] + y0
        out.set("area_mm2", mom["m00"] / scale2)
        out.set("x_px", cx)
        out.set("y_px", cy)
        contours, _ = cv2.findContours(blob, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if contours:
            out.draw("polygon", max(contours, key=cv2.contourArea).reshape(-1, 2) + np.array([x0, y0]), "blob")
        out.draw("point", [[cx, cy]])
        angle = 0.0
        if params["orientation"] == "moments":
            mu20, mu02, mu11 = mom["mu20"], mom["mu02"], mom["mu11"]
            spread = math.hypot(mu20 - mu02, 2.0 * mu11)
            lam_hi, lam_lo = (mu20 + mu02 + spread) / 2.0, (mu20 + mu02 - spread) / 2.0
            if lam_lo <= 0 or math.sqrt(lam_hi / lam_lo) < 1.05:
                raise ToolFailure(ToolStatus.NG, 21, "major/minor axis ratio < 1.05")
            axis = math.degrees(0.5 * math.atan2(2.0 * mu11, mu20 - mu02))
            angle = (axis - params["ref_angle_deg"] + 90.0) % 180.0 - 90.0
            if angle <= -90.0:
                angle += 180.0
            out.set("axis_deg", axis)
        out.set("angle_deg", angle)
        out.pose = Pose2D(cx, cy, math.radians(angle), float(ctx.px_per_mm))
        length = 0.5 * math.sqrt(mom["m00"])
        t = math.radians(angle + params["ref_angle_deg"])
        out.draw("line", [[cx, cy], [cx + length * math.cos(t), cy + length * math.sin(t)]])


@register_tool
class PatternCount(BaseTool):
    """presence.pattern_count - how many copies of a taught pattern (a clip, a fastener) are in the ROI, wherever
    they sit (added 2026-11-21).

    The pattern is the template taught by the locate.pattern tool named in param model. That tool may be
    disabled: it then only holds the template. Every match scoring at least min_score whose reference point lies
    inside the ROI counts, at any position and within +/- angle_range_deg of the template's rotation. So clips
    are found wherever they are on the part instead of in fixed spots; fixture the ROI to the part locator so it
    follows the part.
    Several ids separated by commas (one taught example per look of the clip) count the union, each copy once,
    under the example that matches it best. Needed when the copies look different to the camera: on the grey
    arch liner the two U-nuts correlate only about 0.5 with each other (angle and light), each 1.0 with itself.
    Values: count, lowest_score (of the counted matches), positions ("x,y; ..." image px, top to bottom).
    Teach: exact count from the OK images (numeric rule).
    Reasons: 1 count out of limits -> clip or feature missing or extra (check the part); 94 model not taught;
    93 model param empty.
    Measured on CLC03-IT017 (ValueHD, black arch panel, zoom 4000): 2 metal clips in a 1100 x 850 px ROI.
    """

    TYPE = "presence.pattern_count"
    LABEL = "Pattern count"
    CATEGORY = "presence"
    DESCRIPTION = "Counts copies of a taught pattern (clips, fasteners) anywhere in the ROI."
    PARAMS = (
        ParamSpec("model", "str", "", "Tool id(s) of the locate.pattern tool(s) holding the template; separate several "
                  "taught examples with commas"),
        ParamSpec("min_score", "float", 0.6, "Least correlation (0-1) for a match to count", minimum=0.0,
                  maximum=1.0),
        ParamSpec("angle_range_deg", "float", 15.0, "Rotation range (+/-) around the template's rotation", "deg",
                  minimum=0.0, maximum=180.0),
        ParamSpec("max_count", "int", 12, "Most copies looked for", minimum=1, maximum=50),
        ParamSpec("pyramid_levels", "int", None, "Pyramid reductions (empty = automatic; more = faster, coarser)",
                  minimum=0, maximum=5, nullable=True),
    )
    VALUES = (
        ValueSpec("count", "", "Copies of the pattern in the ROI", teach="both", floor=0.5, rel=0.0,
                  action="Clip or feature missing or extra: check the part."),
        ValueSpec("lowest_score", "", "Correlation of the weakest counted copy",
                  action="A clip is damaged, tilted or partly hidden: check the part."),
        ValueSpec("positions", "", "Image positions of the copies (x,y; ...)", numeric=False),
    )
    DEFAULT_LIMITS = {"count": Limits(lo=1)}

    def evaluate(self, ctx: ToolContext, img: FrameImage, params: dict[str, Any], out: ResultBuilder) -> None:
        ids = [m.strip() for m in str(params["model"]).split(",") if m.strip()]
        if not ids:
            raise ParamError("param model must name the locate.pattern tool(s) that hold the template")
        region = self.region(ctx, img, out)
        x0, y0 = region.box[0], region.box[1]
        gray = img.gray(region.box)
        mask = region.mask
        found: list[tuple[Any, Any]] = []
        for model_id in ids:
            res = template_resource(ctx.resources, model_id)
            model = pattern_model(res, ctx.px_per_mm, params["angle_range_deg"], params["pyramid_levels"])
            # drop=1.0 keeps weaker copies: min_score is the absolute floor
            for match in model.find(gray, max_matches=params["max_count"], max_candidates=params["max_count"],
                                    drop=1.0):
                if match.score < params["min_score"]:
                    continue
                ix, iy = round(match.x), round(match.y)
                if mask is not None and not (0 <= iy < mask.shape[0] and 0 <= ix < mask.shape[1] and mask[iy, ix]):
                    continue
                found.append((match, model))
        found.sort(key=lambda f: -f[0].score)
        kept: list[tuple[Any, Any]] = []
        for match, model in found:                  # each copy once, under the example that matches it best
            if all(math.hypot(match.x - k.x, match.y - k.y) > 0.5 * min(model.levels[0].radius, km.levels[0].radius)
                   for k, km in kept):
                kept.append((match, model))
                if len(kept) == params["max_count"]:
                    break
        kept.sort(key=lambda f: (f[0].y, f[0].x))
        out.set("count", len(kept))
        out.set("lowest_score", min((k.score for k, _ in kept), default=0.0))
        out.set("positions", "; ".join(f"{k.x + x0:.0f},{k.y + y0:.0f}" for k, _ in kept))
        for i, (k, model) in enumerate(kept, 1):
            w, h = model.size
            ref = np.asarray(model.levels[0].ref)
            corners = np.array([[-0.5, -0.5], [w - 0.5, -0.5], [w - 0.5, h - 0.5], [-0.5, h - 0.5]])
            outline = (corners - ref) @ _rotation(k.angle_deg).T + np.array([k.x + x0, k.y + y0])
            out.draw("polygon", outline, f"{i} {k.score:.2f}")
