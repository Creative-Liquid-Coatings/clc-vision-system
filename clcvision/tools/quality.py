"""quality.image - image-quality gate: a frame that is too dark, saturated or blurred is not evaluated.

Why ERROR and not NG: a bad image says nothing about the part. Judging it NG would scrap good parts and
judging it OK would ship unseen ones, so the part is NOT_EVALUATED (lane 08 s2.1.8 fail-safe) and the
station asks for a re-trigger or maintenance. Use it as the first tool (fixture None, gating).
"""
from __future__ import annotations

from typing import Any

import cv2
import numpy as np

from ..model.program import Limits
from ..model.status import ToolStatus
from .base import ToolContext
from .common import COMMON_REASONS, BaseTool, FrameImage, ParamSpec, ResultBuilder, ValueSpec, register_tool


@register_tool
class ImageQuality(BaseTool):
    """quality.image - brightness, saturation, dark share and focus of the ROI; out of limits -> ERROR.

    Params: saturation_level (grey on the 0-255 scale at or above which a pixel counts as saturated,
    default 254); dark_level (at or below which it counts as dark, default 8).
    Values: mean (grey), saturated_pct, dark_pct, focus (Tenengrad: mean squared Sobel gradient).
    Default limits: mean in [5, 250] (lights off, lens cap, blown exposure). Teach derives all four.
    Reasons (status ERROR, part not evaluated): 1 brightness -> check lighting, exposure, strobe;
    2 saturation -> reduce exposure / gain, check for glare; 3 dark share -> check lighting and part
    presence; 4 focus -> clean the lens, check focus and vibration; 90/91/93 common errors.
    """

    TYPE = "quality.image"
    LABEL = "Image quality gate"
    CATEGORY = "quality"
    DESCRIPTION = "Stops evaluation (NOT_EVALUATED) when the frame is too dark, saturated or blurred."
    LIMIT_STATUS = ToolStatus.ERROR
    PARAMS = (
        ParamSpec("saturation_level", "float", 254.0, "Grey level counted as saturated", "grey", minimum=1.0,
                  maximum=255.0),
        ParamSpec("dark_level", "float", 8.0, "Grey level counted as dark", "grey", minimum=0.0, maximum=254.0),
    )
    VALUES = (
        ValueSpec("mean", "grey", "Mean brightness", teach="both", floor=10.0,
                  action="Check lighting, exposure and strobe timing."),
        ValueSpec("saturated_pct", "%", "Saturated pixels", teach="hi", floor=1.0,
                  action="Reduce exposure or gain; check for glare."),
        ValueSpec("dark_pct", "%", "Dark pixels", teach="hi", floor=2.0,
                  action="Check lighting and that the part is present."),
        ValueSpec("focus", "", "Tenengrad focus measure (mean squared gradient)", teach="lo", rel=0.3,
                  action="Clean the lens, check focus and vibration."),
    )
    DEFAULT_LIMITS = {"mean": Limits(lo=5.0, hi=250.0)}

    @classmethod
    def default_reasons(cls) -> dict[int, tuple[str, str]]:
        reasons = {i: (f"Image quality ({v.name}) out of limits - part not evaluated", v.action)
                   for i, v in enumerate(cls.VALUES, start=1)}
        reasons.update(COMMON_REASONS)
        return reasons

    def evaluate(self, ctx: ToolContext, img: FrameImage, params: dict[str, Any], out: ResultBuilder) -> None:
        region = self.region(ctx, img, out)
        gray = img.gray(region.box)
        inside = region.mask > 0
        values = gray[inside]
        gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
        tenengrad = (gx * gx + gy * gy)[inside]
        out.set("mean", float(values.mean()))
        out.set("saturated_pct", 100.0 * float(np.count_nonzero(values >= params["saturation_level"])) / values.size)
        out.set("dark_pct", 100.0 * float(np.count_nonzero(values <= params["dark_level"])) / values.size)
        out.set("focus", float(tenengrad.mean()))
