"""Surface tools (2026-11-25, lane DEFECT): scratches, spots / contamination and a learned surface.

* surface.scratch - no training. find_defects (clcvision.inspect.defects) on the ROI: thin, long marks.
* surface.spots - no training. Spots and contamination (optionally colour stains and dents).
* surface.variation - learned surface: teach from several OK pictures aligned by the program's fixture; per pixel
  the median, the OK range (min / max) and the spread (robust standard deviation). At run time the ROI is resampled
  upright through the fixture, its brightness matched to the model, and every pixel outside
  [local min - tolerance, local max + tolerance] is a deviation; the local min / max (envelope_px) tolerates a
  small misalignment, tolerance = max(abs_tolerance, sigma_factor x spread). Deviations are smoothed, grouped and
  judged by count / area.

All three: the ROI follows the fixture; exclude_rects_mm = rectangles [cx, cy, w, h, ...] in the ROI's frame (part
mm with a fixture) that are not inspected (labels, codes, moulded text). Every defect is outlined on the picture
and the failure message says what and where ("2 scratches: longest 12.4 mm at the upper left (812, 430 px)").
The model lives in program resources["surface_models"][tool id] (npz base64, like compare.template).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np

from ..inspect.defects import find_defects
from ..model.geometry import RectROI
from ..model.program import Limits
from ..model.status import ToolStatus
from .base import ToolContext
from .common import (R_NOT_TAUGHT, BaseTool, FrameImage, ParamError, ParamSpec, ResultBuilder, RoiRegion, ToolFailure,
                     ValueSpec, canonical_shape, local_frame, region_from_polygon, register_tool, roi_polygon,
                     sample_canonical)
from .resources import LruCache, digest, npz_b64_decode, npz_b64_encode

MODEL_KEY = "surface_models"
_MODELS = LruCache(32)

_SENSITIVITY = ParamSpec("sensitivity", "float", 0.5, "Sensitivity (0 = only strong marks, 1 = faint marks too)",
                         minimum=0.0, maximum=1.0)
_EDGE = ParamSpec("edge_margin_px", "int", 6, "Border of the area that is not judged (outline, ROI edge)", "px",
                  minimum=0, maximum=64)
_EXCLUDE = ParamSpec("exclude_rects_mm", "float_list", [], "Areas not inspected: [cx, cy, w, h] per rectangle, "
                     "in the ROI's frame (labels, codes, moulded text)", "mm", minimum=-1e6, maximum=1e6)
_POLARITY = ParamSpec("polarity", "enum", "both", "Light marks, dark marks or both", choices=("both", "light", "dark"))


# ------------------------------------------------------------------------------------------------ helpers
def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}{'es' if word.endswith(('ch', 'sh', 's')) else 's'}"


def place_words(x: float, y: float, box: tuple[float, float, float, float]) -> str:
    """'upper left' ... 'centre' ... 'lower right' of a box (x0, y0, x1, y1), by thirds."""
    x0, y0, x1, y1 = box
    fx = (x - x0) / max(x1 - x0, 1e-9)
    fy = (y - y0) / max(y1 - y0, 1e-9)
    col = "left" if fx < 1 / 3 else ("right" if fx > 2 / 3 else "")
    row = "upper" if fy < 1 / 3 else ("lower" if fy > 2 / 3 else "")
    if not row and not col:
        return "centre"
    if not row:
        return f"middle {col}"
    return f"{row} {col}".strip() if col else f"{row} middle"


def exclusion_rects(raw: list[float]) -> list[tuple[float, float, float, float]]:
    if len(raw) % 4:
        raise ParamError(f"exclude_rects_mm needs groups of 4 numbers [cx, cy, w, h]; got {len(raw)} numbers")
    rects = [tuple(raw[i:i + 4]) for i in range(0, len(raw), 4)]
    for r in rects:
        if r[2] <= 0 or r[3] <= 0:
            raise ParamError(f"exclude_rects_mm rectangle {list(r)} needs a positive width and height")
    return rects  # type: ignore[return-value]


def _area_mask(ctx: ToolContext, region: RoiRegion, rects, out: ResultBuilder) -> np.ndarray:
    """ROI mask (box-local) minus the exclusion rectangles (drawn as info overlays)."""
    mask = region.mask.copy()
    x0, y0 = region.box[0], region.box[1]
    for cx, cy, w, h in rects:
        poly = np.asarray(RectROI(cx, cy, w, h, 0.0).polygon_px(ctx.pose), np.float64)
        out.draw("polygon", poly, "not inspected", style="info")
        cv2.fillPoly(mask, [np.round(poly - np.array([x0, y0])).astype(np.int32)], 0)
    return mask


def _polarity_ok(d: dict[str, Any], polarity: str) -> bool:
    return polarity == "both" or d.get("polarity") in (polarity, "colour")


def _describe(defects: list[dict[str, Any]], key: str, box, unit_len: float, words: dict[str, str]) -> str:
    """Plain words for the worst defect of a list: what, how big, where."""
    if not defects:
        return ""
    counts: dict[str, int] = {}
    for d in defects:
        counts[d["type"]] = counts.get(d["type"], 0) + 1
    what = ", ".join(_plural(n, words.get(t, t)) for t, n in counts.items())
    worst = max(defects, key=lambda d: d[key])
    x, y = worst["center"]
    if key == "length_px":
        size = f"longest {worst['length_px'] / unit_len:.1f} mm"
    else:
        size = f"largest {worst['area_px'] / unit_len ** 2:.2f} mm2"
    return f"{what}: {size} at the {place_words(x, y, box)} ({x:.0f}, {y:.0f} px)"


class _DefectTool(BaseTool):
    """Shared run for the training-free surface tools."""

    KINDS: tuple[str, ...] = ()
    WORDS = {"scratch": "scratch", "spot": "spot", "stain": "stain", "dent": "dent"}

    def judge(self, values: dict[str, Any], limits: dict[str, Limits]) -> list[tuple[int, str]]:
        failures = super().judge(values, limits)
        where = values.get("where")
        if failures and where:
            code, text = failures[0]
            failures[0] = (code, f"{text} - {where}")
        return failures

    def find(self, ctx: ToolContext, img: FrameImage, params: dict[str, Any], out: ResultBuilder,
             kinds: tuple[str, ...], **tuning: Any) -> tuple[list[dict[str, Any]], RoiRegion]:
        rects = exclusion_rects(params["exclude_rects_mm"])
        region = self.region(ctx, img, out)
        mask = _area_mask(ctx, region, rects, out)
        x0, y0, x1, y1 = region.box
        crop = img.image[y0:y1, x0:x1]
        try:
            found = find_defects(crop, mask, px_per_mm=ctx.px_per_mm, sensitivity=params["sensitivity"], kinds=kinds,
                                 margin_px=params["edge_margin_px"], **tuning)
        except ValueError as exc:            # unusable picture for the analysis: fail closed with the reason
            raise ToolFailure(ToolStatus.ERROR, 92, str(exc)) from exc
        shift = np.array([x0, y0], np.float64)
        for d in found:
            d["polygon"] = (np.asarray(d["polygon"], np.float64) + shift).tolist()
            d["center"] = [d["center"][0] + x0, d["center"][1] + y0]
            d["bbox"] = [d["bbox"][0] + x0, d["bbox"][1] + y0, d["bbox"][2], d["bbox"][3]]
        return [d for d in found if _polarity_ok(d, params["polarity"])], region

    @staticmethod
    def outline(out: ResultBuilder, defects: list[dict[str, Any]], label) -> None:
        for d in defects:
            out.draw("polygon", d["polygon"], label(d))


@register_tool
class ScratchInspect(_DefectTool):
    """surface.scratch - thin, long marks on a surface (no training).

    Params: sensitivity 0..1 (default 0.5); min_length_mm (shorter marks are ignored; never below 12 px);
    max_width_mm (wider marks are not scratches; never below 4 px); polarity both | light | dark; edge_margin_px;
    exclude_rects_mm. Values: count, longest_mm, total_length_mm, widest_mm, max_contrast (grey levels against the
    surface), where (text). Default limit: count <= 0. Reasons: 1 count / 2 longest / 3 total length out of
    limits -> scratch on the surface at the marked place: check the part; 90-93 common.
    Uses find_defects (Hessian line detector with evidence integrated along the line; see
    clcvision.inspect.defects); scales in mm use the camera role's calibration.
    """

    TYPE = "surface.scratch"
    LABEL = "Scratch"
    CATEGORY = "defect"
    DESCRIPTION = "Finds scratches: thin, long light or dark marks on the surface (no teaching needed)."
    PARAMS = (
        _SENSITIVITY,
        ParamSpec("min_length_mm", "float", 3.0, "Shortest scratch reported", "mm", minimum=0.0),
        ParamSpec("max_width_mm", "float", 1.5, "Widest mark still called a scratch", "mm", minimum=0.0),
        _POLARITY, _EDGE, _EXCLUDE,
    )
    VALUES = (
        ValueSpec("count", "", "Scratches found", action="Scratch on the surface at the marked place: check the part."),
        ValueSpec("longest_mm", "mm", "Length of the longest scratch",
                  action="Scratch on the surface at the marked place: check the part."),
        ValueSpec("total_length_mm", "mm", "Length of all scratches together",
                  action="Scratches on the surface at the marked places: check the part."),
        ValueSpec("widest_mm", "mm", "Width of the widest scratch"),
        ValueSpec("max_contrast", "grey", "Strongest scratch contrast against the surface"),
        ValueSpec("where", "", "What and where, in words", numeric=False),
    )
    DEFAULT_LIMITS = {"count": Limits(hi=0.0)}

    def evaluate(self, ctx: ToolContext, img: FrameImage, params: dict[str, Any], out: ResultBuilder) -> None:
        ppm = ctx.px_per_mm
        found, region = self.find(ctx, img, params, out, ("scratch",),
                                  min_length_px=max(12.0, params["min_length_mm"] * ppm),
                                  max_width_px=max(4.0, params["max_width_mm"] * ppm))
        self.outline(out, found, lambda d: f"scratch {d['length_px'] / ppm:.1f} mm")
        out.set("count", len(found))
        out.set("longest_mm", max((d["length_px"] for d in found), default=0.0) / ppm)
        out.set("total_length_mm", sum(d["length_px"] for d in found) / ppm)
        out.set("widest_mm", max((d["width_px"] for d in found), default=0.0) / ppm)
        out.set("max_contrast", max((abs(d["contrast"]) for d in found), default=0.0))
        out.set("where", _describe(found, "length_px", region.box, ppm, self.WORDS))


@register_tool
class SpotInspect(_DefectTool):
    """surface.spots - spots and contamination (no training): small light or dark marks, optionally colour stains
    and dents.

    Params: sensitivity 0..1; min_area_mm2 (smaller marks are ignored; never below 6 px); include (spot, stain,
    dent; default spot + stain); polarity; edge_margin_px; exclude_rects_mm. Values: count, largest_area_mm2,
    total_area_mm2, max_contrast, where (text). Default limit: count <= 0. Reasons: 1 count / 2 largest / 3 total
    area out of limits -> spot / contamination at the marked place: clean or check the part; 90-93 common.
    """

    TYPE = "surface.spots"
    LABEL = "Spots / contamination"
    CATEGORY = "defect"
    DESCRIPTION = "Finds spots, dirt and stains on the surface (no teaching needed)."
    PARAMS = (
        _SENSITIVITY,
        ParamSpec("min_area_mm2", "float", 0.5, "Smallest spot reported", "mm2", minimum=0.0),
        ParamSpec("include", "str_list", ["spot", "stain"], "What counts: spots, colour stains, dents",
                  choices=("spot", "stain", "dent")),
        _POLARITY, _EDGE, _EXCLUDE,
    )
    VALUES = (
        ValueSpec("count", "", "Spots found", action="Spot or contamination at the marked place: clean or check the part."),
        ValueSpec("largest_area_mm2", "mm2", "Area of the largest spot",
                  action="Spot or contamination at the marked place: clean or check the part."),
        ValueSpec("total_area_mm2", "mm2", "Area of all spots together",
                  action="Spots or contamination at the marked places: clean or check the part."),
        ValueSpec("max_contrast", "grey", "Strongest spot contrast against the surface"),
        ValueSpec("where", "", "What and where, in words", numeric=False),
    )
    DEFAULT_LIMITS = {"count": Limits(hi=0.0)}

    def evaluate(self, ctx: ToolContext, img: FrameImage, params: dict[str, Any], out: ResultBuilder) -> None:
        ppm = ctx.px_per_mm
        kinds = tuple(params["include"]) or ("spot",)
        found, region = self.find(ctx, img, params, out, kinds, min_area_px=max(6.0, params["min_area_mm2"] * ppm * ppm))
        found = [d for d in found if d["type"] in kinds]
        self.outline(out, found, lambda d: f"{d['type']} {d['area_px'] / ppm ** 2:.1f} mm2")
        out.set("count", len(found))
        out.set("largest_area_mm2", max((d["area_px"] for d in found), default=0) / ppm ** 2)
        out.set("total_area_mm2", sum(d["area_px"] for d in found) / ppm ** 2)
        out.set("max_contrast", max((abs(d["contrast"]) for d in found), default=0.0))
        out.set("where", _describe(found, "area_px", region.box, ppm, self.WORDS))


# ---------------------------------------------------------------------------------------- learned surface
@dataclass(frozen=True)
class SurfaceModel:
    median: np.ndarray      # float32 (rows, cols)
    lo: np.ndarray          # per-pixel minimum over the OK pictures
    hi: np.ndarray          # per-pixel maximum
    spread: np.ndarray      # robust standard deviation (1.4826 MAD; 0 below 3 pictures)
    n_images: int


def build_model(patches: list[np.ndarray]) -> SurfaceModel:
    stack = np.stack([p.astype(np.float32) for p in patches])
    med = np.median(stack, axis=0)
    spread = (1.4826 * np.median(np.abs(stack - med[None]), axis=0)) if len(patches) >= 3 else np.zeros_like(med)
    return SurfaceModel(med.astype(np.float32), stack.min(axis=0), stack.max(axis=0), spread.astype(np.float32),
                        len(patches))


def encode_model(model: SurfaceModel, px_per_mm: float) -> dict[str, Any]:
    rows, cols = model.median.shape
    return {"npz_b64": npz_b64_encode(median=model.median.astype(np.float16), lo=model.lo.astype(np.float16),
                                      hi=model.hi.astype(np.float16), spread=model.spread.astype(np.float16)),
            "rows": int(rows), "cols": int(cols), "n_images": int(model.n_images), "px_per_mm": float(px_per_mm)}


def load_model(resources: dict[str, Any], tool_id: str) -> SurfaceModel:
    entry = (resources.get(MODEL_KEY) or {}).get(tool_id)
    if not isinstance(entry, dict) or "npz_b64" not in entry:
        raise ToolFailure(ToolStatus.ERROR, R_NOT_TAUGHT, "no surface model - teach on OK parts")
    try:
        shape = (int(entry["rows"]), int(entry["cols"]))

        def build() -> SurfaceModel:
            arrays = npz_b64_decode(entry["npz_b64"])
            parts = [arrays[k].astype(np.float32) for k in ("median", "lo", "hi", "spread")]
            if any(p.shape != shape for p in parts):
                raise ValueError("model arrays do not match the stored grid size")
            return SurfaceModel(*parts, n_images=int(entry.get("n_images", 0)))

        return _MODELS.get_or_create(digest(entry["npz_b64"], shape), build)
    except (KeyError, TypeError, ValueError) as exc:
        raise ToolFailure(ToolStatus.ERROR, R_NOT_TAUGHT, f"surface model unreadable ({exc})") from exc


def match_brightness(gray: np.ndarray, reference: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """gray shifted so its median difference to the reference inside the mask is zero (robust to defects)."""
    inside = mask > 0
    if not inside.any():
        return gray
    return gray - np.float32(np.median((gray - reference)[inside]))


def deviation_map(gray: np.ndarray, model: SurfaceModel, abs_tol: float, sigma_factor: float, envelope: int
                  ) -> np.ndarray:
    """Signed grey excess outside the tolerated band (> 0 lighter than any OK part, < 0 darker), 3x3 averaged."""
    if envelope > 0:
        kernel = np.ones((2 * envelope + 1,) * 2, np.uint8)
        lo, hi = cv2.erode(model.lo, kernel), cv2.dilate(model.hi, kernel)
        spread = cv2.dilate(model.spread, kernel)
    else:
        lo, hi, spread = model.lo, model.hi, model.spread
    tol = np.maximum(np.float32(abs_tol), np.float32(sigma_factor) * spread)
    over = np.maximum(gray - (hi + tol), 0.0)
    under = np.maximum((lo - tol) - gray, 0.0)
    return cv2.blur((over - under).astype(np.float32), (3, 3))


@register_tool
class SurfaceVariation(_DefectTool):
    """surface.variation - learned surface: deviations from what the OK parts looked like (teach first).

    Params: abs_tolerance (grey, default 15); sigma_factor (x the OK spread, default 4); envelope_px (allowed
    misalignment in px, default 2); min_defect_px (smaller deviations ignored, default 12); polarity;
    normalize_brightness (match the overall brightness to the model first, default on); exclude_rects_mm.
    Values: count, defect_area_px, largest_area_px, max_deviation (grey beyond the tolerance), where (text).
    Default limit: count <= 0. Reasons: 1 count / 2 area / 3 largest out of limits -> the surface differs from the
    taught OK parts at the marked place (scratch, dent, stain, missing print): check the part; 94 not taught.
    """

    TYPE = "surface.variation"
    LABEL = "Surface vs good parts"
    CATEGORY = "defect"
    DESCRIPTION = ("Learns the surface from several OK parts and marks anything different "
                   "(scratch, dent, stain, missing print).")
    PARAMS = (
        ParamSpec("abs_tolerance", "float", 15.0, "Grey levels always tolerated", "grey", minimum=0.0),
        ParamSpec("sigma_factor", "float", 4.0, "Tolerance in OK spreads (robust standard deviations)", minimum=0.0),
        ParamSpec("envelope_px", "int", 2, "Allowed misalignment", "px", minimum=0, maximum=16),
        ParamSpec("min_defect_px", "int", 12, "Smallest reported deviation", "px", minimum=1),
        _POLARITY,
        ParamSpec("normalize_brightness", "bool", True, "Match the overall brightness to the model first"),
        _EXCLUDE,
    )
    VALUES = (
        ValueSpec("count", "", "Deviations found",
                  action="The surface differs from the good parts at the marked place: check the part."),
        ValueSpec("defect_area_px", "px", "Area of all deviations",
                  action="The surface differs from the good parts at the marked place: check the part."),
        ValueSpec("largest_area_px", "px", "Area of the largest deviation",
                  action="The surface differs from the good parts at the marked place: check the part."),
        ValueSpec("max_deviation", "grey", "Largest grey difference beyond the tolerance"),
        ValueSpec("where", "", "What and where, in words", numeric=False),
    )
    DEFAULT_LIMITS = {"count": Limits(hi=0.0)}

    def evaluate(self, ctx: ToolContext, img: FrameImage, params: dict[str, Any], out: ResultBuilder) -> None:
        rects = exclusion_rects(params["exclude_rects_mm"])
        region = self.region(ctx, img, out)
        model = load_model(ctx.resources, self.spec.id)
        patch = sample_canonical(img, self.spec.roi, ctx.pose, shape=model.median.shape)
        mask = patch.mask.copy()
        for cx, cy, w, h in rects:
            poly_img = np.asarray(RectROI(cx, cy, w, h, 0.0).polygon_px(ctx.pose), np.float64)
            out.draw("polygon", poly_img, "not inspected", style="info")
            inv = cv2.invertAffineTransform(patch.to_image)
            poly_c = poly_img @ inv[:, :2].T + inv[:, 2]
            cv2.fillPoly(mask, [np.round(poly_c).astype(np.int32)], 0)
        gray = patch.gray.astype(np.float32)
        if params["normalize_brightness"]:
            gray = match_brightness(gray, model.median, mask)
        dev = deviation_map(gray, model, params["abs_tolerance"], params["sigma_factor"], params["envelope_px"])
        light, dark = dev > 0.5, dev < -0.5
        bad = {"both": light | dark, "light": light, "dark": dark}[params["polarity"]] & (mask > 0)
        n, labels, stats, cents = cv2.connectedComponentsWithStats(bad.astype(np.uint8), connectivity=8)
        found = []
        for lab in range(1, n):
            area = int(stats[lab, cv2.CC_STAT_AREA])
            if area < params["min_defect_px"]:
                continue
            comp = labels == lab
            contours, _ = cv2.findContours(comp.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            poly = patch.image_points(max(contours, key=cv2.contourArea).reshape(-1, 2).astype(np.float64))
            centre = patch.image_points(cents[lab])[0]
            level = float(np.abs(dev[comp]).max())
            kind = "lighter" if float(dev[comp].sum()) > 0 else "darker"
            found.append({"type": kind, "polygon": poly, "center": [float(centre[0]), float(centre[1])],
                          "area_px": area, "level": level})
            out.draw("polygon", poly, f"{kind} {area} px")
        out.set("count", len(found))
        out.set("defect_area_px", sum(d["area_px"] for d in found))
        out.set("largest_area_px", max((d["area_px"] for d in found), default=0))
        out.set("max_deviation", max((d["level"] for d in found), default=0.0))
        if found:
            worst = max(found, key=lambda d: d["area_px"])
            x, y = worst["center"]
            out.set("where", f"{_plural(len(found), 'deviation')} from the good parts: largest {worst['area_px']} px "
                             f"({worst['type']}) at the {place_words(x, y, region.box)} ({x:.0f}, {y:.0f} px)")
        else:
            out.set("where", "")


def teach_surface_variation(session: Any) -> Any:
    """Teach procedure for surface.variation (engine.teach.TEACHERS entry; signature of the other teachers).

    Every OK picture is resampled through its fixture pose onto the same upright grid; the model keeps per pixel
    the median, min, max and robust spread. Limits: count <= 0 unless set. The report verifies OK (in-sample) and
    NG pictures with the taught model."""
    from ..engine.contract import TeachOutcome
    from ..engine.teach_core import TeachError, build_report, merged_entry, verify
    from .common import parse_params

    spec = session.spec
    params = parse_params(spec.params, SurfaceVariation.PARAMS)
    shape = canonical_shape(local_frame(spec.roi), session.scale)
    if shape[0] < 4 or shape[1] < 4:
        raise TeachError("teach-roi-small", f"the ROI grid is only {shape[1]} x {shape[0]} px",
                         "Draw a larger ROI over the surface to learn.")
    patches = []
    for sample in session.ok:
        img = FrameImage(sample.ctx.image)
        region_from_polygon(roi_polygon(spec.roi, sample.ctx.pose), img.shape)   # ROI inside the picture?
        patches.append(sample_canonical(img, spec.roi, sample.ctx.pose, shape=shape))
    grays = [p.gray.astype(np.float32) for p in patches]
    if params["normalize_brightness"] and len(grays) > 1:
        ref = np.median(np.stack(grays), axis=0)
        grays = [match_brightness(g, ref, patches[0].mask) for g in grays]
    model = build_model(grays)
    models = merged_entry(session.program, MODEL_KEY, spec.id, encode_model(model, session.scale))
    resources = {**session.resources, MODEL_KEY: models}
    limits = dict(spec.limits)
    limits.setdefault("count", Limits(hi=0.0))
    new_spec = spec.model_copy(update={"limits": limits})
    warnings = []
    if len(grays) < 5:
        warnings.append(f"Surface learned from {len(grays)} OK picture(s); use at least 5 (better 10-20) so normal "
                        "variation is learned and good parts are not rejected.")
    spread = float(np.median(model.spread)) if len(grays) >= 3 else None
    report = build_report(session, new_spec, verify(session, new_spec, resources), {}, warnings, min_ok=3,
                          grid=[int(shape[1]), int(shape[0])], median_spread_grey=spread,
                          note="OK verification is in-sample (the OK pictures built the model).")
    return TeachOutcome(spec=new_spec, resources={MODEL_KEY: models}, report=report)
