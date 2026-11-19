"""Presence tools: binarised area (Keyence "Area") and blob count."""
from __future__ import annotations

from typing import Any

import cv2
import numpy as np

from ..model.status import ToolStatus
from .base import ToolContext
from .common import (BaseTool, FrameImage, ParamSpec, ResultBuilder, ToolFailure, ValueSpec, binarize,
                     register_tool, R_IMAGE)


def hsv_mask(bgr: np.ndarray, lo: list[float], hi: list[float]) -> np.ndarray:
    """Pixels inside an HSV box: H in degrees 0-360 (lo > hi wraps through red), S and V in percent."""
    hsv = cv2.cvtColor(bgr.astype(np.float32) * np.float32(1.0 / 255.0), cv2.COLOR_BGR2HSV)
    h, s, v = hsv[:, :, 0], hsv[:, :, 1] * 100.0, hsv[:, :, 2] * 100.0
    hue_ok = (h >= lo[0]) & (h <= hi[0]) if lo[0] <= hi[0] else (h >= lo[0]) | (h <= hi[0])
    return hue_ok & (s >= lo[1]) & (s <= hi[1]) & (v >= lo[2]) & (v <= hi[2])


@register_tool
class AreaPresence(BaseTool):
    """presence.area - Keyence-style "Area": count the pixels of the ROI that pass a binarisation.

    Params: mode bright (grey >= threshold) | dark (grey < threshold) | hsv (inside the HSV box, colour
    frames only); threshold (0-255 grey scale); hsv_lo / hsv_hi = [H deg 0-360, S %, V %] (H lo > hi
    wraps through red).
    Values: area_px, area_pct (of the ROI), area_mm2. Teach derives area_pct limits.
    Reasons: 1-3 area out of limits -> feature missing / extra material (check the part; review the
    limits with quality if it is good); 90 ROI outside image; 91 ROI empty; 92 hsv mode on a mono frame;
    93 invalid parameter.
    """

    TYPE = "presence.area"
    LABEL = "Area (presence)"
    CATEGORY = "presence"
    DESCRIPTION = "Counts bright, dark or colour-matching pixels in the ROI."
    PARAMS = (
        ParamSpec("mode", "enum", "bright", "Which pixels count", choices=("bright", "dark", "hsv")),
        ParamSpec("threshold", "float", 128.0, "Grey threshold (0-255 scale)", minimum=0.0, maximum=255.0),
        ParamSpec("hsv_lo", "float_list", [0.0, 0.0, 0.0], "HSV lower bound [H deg, S %, V %]", length=3,
                  minimum=0.0, maximum=360.0),
        ParamSpec("hsv_hi", "float_list", [360.0, 100.0, 100.0], "HSV upper bound [H deg, S %, V %]", length=3,
                  minimum=0.0, maximum=360.0),
    )
    VALUES = (
        ValueSpec("area_px", "px", "Counted pixels", action="Feature missing or extra material: check the part."),
        ValueSpec("area_pct", "%", "Counted share of the ROI", teach="both", floor=1.0,
                  action="Feature missing or extra material: check the part."),
        ValueSpec("area_mm2", "mm2", "Counted area", action="Feature missing or extra material: check the part."),
    )

    def evaluate(self, ctx: ToolContext, img: FrameImage, params: dict[str, Any], out: ResultBuilder) -> None:
        region = self.region(ctx, img, out)
        inside = region.mask > 0
        if params["mode"] == "hsv":
            if not img.color:
                raise ToolFailure(ToolStatus.ERROR, R_IMAGE, "hsv mode needs a colour (BGR8) frame")
            hit = hsv_mask(img.bgr(region.box), params["hsv_lo"], params["hsv_hi"]) & inside
        else:
            gray = img.gray(region.box)
            hit = (gray >= params["threshold"] if params["mode"] == "bright" else gray < params["threshold"]) & inside
        count = int(np.count_nonzero(hit))
        out.set("area_px", count)
        out.set("area_pct", 100.0 * count / region.pixels)
        out.set("area_mm2", count / ctx.px_per_mm ** 2)


@register_tool
class BlobCount(BaseTool):
    """presence.blob_count - number of blobs whose area lies in [min_area_mm2, max_area_mm2].

    Params: polarity bright|dark; threshold_mode otsu|fixed; threshold (0-255, fixed mode); min_contrast
    (Otsu classes must differ by this many grey levels, else no blob); min_area_mm2; max_area_mm2 (empty
    = no upper bound); exclude_border (drop blobs touching the ROI bounding box).
    Values: count, total_area_mm2 (of counted blobs). Teach derives count limits (exact count).
    Reasons: 1 count out of limits -> clip / feature missing or extra (check the part); 2 total area out
    of limits; 90 ROI outside image; 91 ROI empty; 93 invalid parameter.
    """

    TYPE = "presence.blob_count"
    LABEL = "Blob count"
    CATEGORY = "presence"
    DESCRIPTION = "Counts blobs within an area range (clips, holes, inserts)."
    PARAMS = (
        ParamSpec("polarity", "enum", "dark", "Blobs brighter or darker than the background",
                  choices=("bright", "dark")),
        ParamSpec("threshold_mode", "enum", "otsu", "Automatic (Otsu) or fixed threshold", choices=("otsu", "fixed")),
        ParamSpec("threshold", "float", 128.0, "Fixed threshold (0-255 grey scale)", minimum=0.0, maximum=255.0),
        ParamSpec("min_contrast", "float", 10.0, "Minimum Otsu class separation", "grey", minimum=0.0),
        ParamSpec("min_area_mm2", "float", 0.0, "Smallest counted blob", "mm2", minimum=0.0),
        ParamSpec("max_area_mm2", "float", None, "Largest counted blob (empty = no limit)", "mm2", minimum=0.0,
                  nullable=True),
        ParamSpec("exclude_border", "bool", False, "Ignore blobs touching the ROI bounding box"),
    )
    VALUES = (
        ValueSpec("count", "", "Blobs within the area range", teach="both", floor=0.5, rel=0.0,
                  action="Feature missing or extra: check the part (clips, holes, inserts)."),
        ValueSpec("total_area_mm2", "mm2", "Area of the counted blobs",
                  action="Check the part for damaged or partial features."),
    )

    def evaluate(self, ctx: ToolContext, img: FrameImage, params: dict[str, Any], out: ResultBuilder) -> None:
        region = self.region(ctx, img, out)
        binary, _level = binarize(img.gray(region.box), region.mask, params["polarity"], params["threshold_mode"],
                                  params["threshold"], params["min_contrast"])
        n, labels, stats, centroids = cv2.connectedComponentsWithStats(binary, connectivity=8)
        scale2 = ctx.px_per_mm ** 2
        hi = params["max_area_mm2"]
        x0, y0 = region.box[0], region.box[1]
        bh, bw = binary.shape
        count, total = 0, 0.0
        for label in range(1, n):
            area = stats[label, cv2.CC_STAT_AREA] / scale2
            if area < params["min_area_mm2"] or (hi is not None and area > hi):
                continue
            left, top = stats[label, cv2.CC_STAT_LEFT], stats[label, cv2.CC_STAT_TOP]
            right, bottom = left + stats[label, cv2.CC_STAT_WIDTH], top + stats[label, cv2.CC_STAT_HEIGHT]
            if params["exclude_border"] and (left == 0 or top == 0 or right == bw or bottom == bh):
                continue
            count += 1
            total += area
            contours, _ = cv2.findContours((labels == label).astype(np.uint8), cv2.RETR_EXTERNAL,
                                           cv2.CHAIN_APPROX_SIMPLE)
            if contours:
                out.draw("polygon", contours[0].reshape(-1, 2) + np.array([x0, y0]), str(count))
            out.draw("point", [centroids[label] + np.array([x0, y0])])
        out.set("count", count)
        out.set("total_area_mm2", total)
