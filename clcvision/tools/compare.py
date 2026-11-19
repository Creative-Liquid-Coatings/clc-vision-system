"""compare.template - aligned golden-template compare (HALCON variation model + Keyence Stain segments).

Method (QA lane 12 s3.2 and s4.6):
1. The ROI is resampled into its canonical (upright, part-aligned) grid through the fixture pose, at the
   grid size stored with the reference, so the comparison is independent of where the part sits.
2. Per pixel: deviation d = image - mean, tolerance t = max(a, b * std) (HALCON prepare_variation_model,
   defaults a = 10 grey, b = 2).
3. Segment aggregation (Keyence Stain): means of d and t over segment_px x segment_px blocks on a grid
   with shift = segment / 4 (so every pixel is covered by 4 x 4 segments). Averaging before the
   comparison suppresses pixel noise; a segment is defective when |mean d| > mean t (light / dark /
   both). Defective segments are painted back and grouped into blobs (min_defect_px removes specks).
The reference lives in resources["references"][tool_id] = {"npz_b64" (mean, std as float16), "rows",
"cols", "n_images", "px_per_mm"}; teach_tool builds it from OK images.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np

from ..model.program import Limits
from ..model.status import ToolStatus
from .base import ToolContext
from .common import (R_NOT_TAUGHT, R_PARAM, BaseTool, FrameImage, ParamSpec, ResultBuilder, ToolFailure, ValueSpec,
                     register_tool, sample_canonical)
from .resources import LruCache, digest, npz_b64_decode, npz_b64_encode

_REFERENCES = LruCache(32)


@dataclass(frozen=True)
class Reference:
    mean: np.ndarray        # float32 (rows, cols)
    std: np.ndarray         # float32 (rows, cols)
    n_images: int


def encode_reference(mean: np.ndarray, std: np.ndarray, n_images: int, px_per_mm: float) -> dict[str, Any]:
    rows, cols = mean.shape
    return {"npz_b64": npz_b64_encode(mean=mean.astype(np.float16), std=std.astype(np.float16)),
            "rows": int(rows), "cols": int(cols), "n_images": int(n_images), "px_per_mm": float(px_per_mm)}


def reference(resources: dict[str, Any], tool_id: str) -> tuple[Reference, tuple[int, int]]:
    entry = (resources.get("references") or {}).get(tool_id)
    if not isinstance(entry, dict) or "npz_b64" not in entry:
        raise ToolFailure(ToolStatus.ERROR, R_NOT_TAUGHT, "no golden reference - teach on OK parts")
    try:
        shape = (int(entry["rows"]), int(entry["cols"]))

        def build() -> Reference:
            arrays = npz_b64_decode(entry["npz_b64"])
            mean, std = arrays["mean"].astype(np.float32), arrays["std"].astype(np.float32)
            if mean.shape != shape or std.shape != shape:
                raise ValueError("reference arrays do not match the stored grid size")
            return Reference(mean, std, int(entry.get("n_images", 0)))

        return _REFERENCES.get_or_create(digest(entry["npz_b64"], shape), build), shape
    except (KeyError, TypeError, ValueError) as exc:
        raise ToolFailure(ToolStatus.ERROR, R_NOT_TAUGHT, f"reference unreadable ({exc})") from exc


def segment_sums(img: np.ndarray, seg: int, shift: int) -> np.ndarray:
    """Sums over seg x seg blocks whose top-left corners lie on a grid with spacing shift."""
    ii = cv2.integral(img.astype(np.float64))
    ys = np.arange(0, img.shape[0] - seg + 1, shift)
    xs = np.arange(0, img.shape[1] - seg + 1, shift)
    yy, xx = np.meshgrid(ys, xs, indexing="ij")
    return ii[yy + seg, xx + seg] - ii[yy, xx + seg] - ii[yy + seg, xx] + ii[yy, xx]


@register_tool
class TemplateCompare(BaseTool):
    """compare.template - defects as deviations from a taught golden mean/std image.

    Params: abs_threshold a (grey, default 10); var_threshold b (x std, default 2); segment_px (>= 4,
    default 8; shift = segment / 4); mode both | light | dark; min_defect_px (smaller defect blobs are
    ignored, default 16); normalize_mean (remove the ROI's mean brightness offset first, default off).
    Values: defect_area_px (canonical px in defect blobs), max_level (largest |segment mean deviation|,
    grey), blobs (defect blobs). Default limit: defect_area_px <= 0.
    Reasons: 1 defect area out of limits / 2 max_level / 3 blobs -> surface defect (stain, scratch,
    contamination, missing feature) at the marked area: inspect the part; 93 segment larger than the ROI;
    94 not taught or reference corrupt -> teach on OK parts; 90/91 common ROI errors.
    """

    TYPE = "compare.template"
    LABEL = "Golden template compare"
    CATEGORY = "defect"
    DESCRIPTION = "Compares the aligned ROI with a taught mean/std reference (variation model + stain segments)."
    PARAMS = (
        ParamSpec("abs_threshold", "float", 10.0, "Absolute tolerance a", "grey", minimum=0.0),
        ParamSpec("var_threshold", "float", 2.0, "Tolerance in standard deviations b", minimum=0.0),
        ParamSpec("segment_px", "int", 8, "Segment size", "px", minimum=4, maximum=256),
        ParamSpec("mode", "enum", "both", "Defect polarity", choices=("both", "light", "dark")),
        ParamSpec("min_defect_px", "int", 16, "Smallest reported defect blob", "px", minimum=1),
        ParamSpec("normalize_mean", "bool", False, "Remove the ROI mean-brightness offset before comparing"),
    )
    VALUES = (
        ValueSpec("defect_area_px", "px", "Area of the defect blobs (canonical px)",
                  action="Surface defect at the marked area: inspect the part."),
        ValueSpec("max_level", "grey", "Largest segment mean deviation from the reference",
                  action="Surface defect at the marked area: inspect the part."),
        ValueSpec("blobs", "", "Number of defect blobs", action="Surface defect at the marked area: inspect the part."),
    )
    DEFAULT_LIMITS = {"defect_area_px": Limits(hi=0.0)}

    def evaluate(self, ctx: ToolContext, img: FrameImage, params: dict[str, Any], out: ResultBuilder) -> None:
        self.region(ctx, img, out)
        ref, shape = reference(ctx.resources, self.spec.id)
        patch = sample_canonical(img, self.spec.roi, ctx.pose, shape=shape)
        seg = params["segment_px"]
        rows, cols = shape
        if rows < seg or cols < seg:
            raise ToolFailure(ToolStatus.ERROR, R_PARAM, f"segment {seg} px larger than the ROI grid {cols} x {rows}")
        inside = (patch.mask > 0).astype(np.float64)
        dev = patch.gray.astype(np.float64) - ref.mean
        if params["normalize_mean"]:
            dev -= float((dev * inside).sum() / max(inside.sum(), 1.0))
        tol = np.maximum(params["abs_threshold"], params["var_threshold"] * ref.std.astype(np.float64))
        shift = max(1, seg // 4)
        cover = segment_sums(inside, seg, shift)
        valid = cover >= 0.5 * seg * seg
        denom = np.maximum(cover, 1.0)
        seg_dev = segment_sums(dev * inside, seg, shift) / denom
        seg_tol = segment_sums(tol * inside, seg, shift) / denom
        light, dark = (seg_dev > seg_tol) & valid, (seg_dev < -seg_tol) & valid
        bad = {"both": light | dark, "light": light, "dark": dark}[params["mode"]]
        out.set("max_level", float(np.abs(seg_dev[valid]).max()) if valid.any() else 0.0)
        canvas = np.zeros(shape, np.uint8)
        for iy, ix in zip(*np.nonzero(bad)):
            canvas[iy * shift:iy * shift + seg, ix * shift:ix * shift + seg] = 255
        canvas[patch.mask == 0] = 0
        n, labels, stats, _ = cv2.connectedComponentsWithStats(canvas, connectivity=8)
        area, blobs = 0, 0
        for label in range(1, n):
            if stats[label, cv2.CC_STAT_AREA] < params["min_defect_px"]:
                continue
            area += int(stats[label, cv2.CC_STAT_AREA])
            blobs += 1
            contours, _ = cv2.findContours((labels == label).astype(np.uint8), cv2.RETR_EXTERNAL,
                                           cv2.CHAIN_APPROX_SIMPLE)
            for contour in contours:
                out.draw("polygon", patch.image_points(contour.reshape(-1, 2).astype(np.float64)), "defect")
        out.set("defect_area_px", area)
        out.set("blobs", blobs)
