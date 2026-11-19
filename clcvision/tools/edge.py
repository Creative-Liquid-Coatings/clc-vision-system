"""Edge tools (1-D caliper): edge position and edge width (gap / flush style) along a rotated rect ROI.

Method (lane 05 s2.1): the ROI is resampled upright (bilinear, float32), averaged across its height
(projection - suppresses noise along the edge), smoothed and differentiated with a Gaussian derivative,
and edges are the derivative extrema located to sub-pixel precision with a parabola. The derivative is
scaled by sigma * sqrt(2 pi) so 'contrast' is the grey-level step height of the edge whatever sigma is
(HALCON measure_pos convention, lane 12 s4.6): a min_contrast of 20 means a 20-grey-level step. The gain
is calibrated on the discrete kernel (step_gain); blurred edges report somewhat less than their height.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import numpy as np
from scipy.ndimage import gaussian_filter1d

from ..model.status import ToolStatus
from .base import ToolContext
from .common import (R_ROI_EMPTY, BaseTool, CanonicalPatch, FrameImage, ParamSpec, ResultBuilder, ToolFailure,
                     ValueSpec, register_tool, sample_canonical)

POLARITIES = ("rising", "falling", "either")


@dataclass(frozen=True)
class Edge:
    pos: float          # sub-sample index along the profile
    contrast: float     # step height in grey levels
    polarity: int       # +1 rising (dark -> bright along +x), -1 falling


def peak_offset(a: float, b: float, c: float) -> tuple[float, float]:
    """Sub-sample (offset, height) of a peak sampled as a, b, c (b the maximum).

    The smoothed edge derivative is a Gaussian, so the parabola is fitted to log values (exact for a
    Gaussian, removes the ~0.05 px bias of a plain parabola); plain parabola when a or c is not positive."""
    if a > 0.0 and b > 0.0 and c > 0.0:
        la, lb, lc = math.log(a), math.log(b), math.log(c)
        denom = la - 2.0 * lb + lc
        if denom < 0.0:
            off = float(np.clip(0.5 * (la - lc) / denom, -0.5, 0.5))
            return off, float(math.exp(lb - 0.25 * (la - lc) * off))
    denom = a - 2.0 * b + c
    if denom >= 0.0:
        return 0.0, float(b)
    off = float(np.clip(0.5 * (a - c) / denom, -0.5, 0.5))
    return off, float(b - 0.25 * (a - c) * off)


@lru_cache(maxsize=256)
def step_gain(sigma_samples: float) -> float:
    """Peak response of the discrete Gaussian-derivative filter to a unit step (normalises contrast).

    The sampled kernel answers ~9 % below the continuous 1 / (sigma sqrt(2 pi)) at sigma = 1, so the gain
    is measured on an ideal step once per sigma instead of using the textbook constant."""
    n = int(math.ceil(8 * sigma_samples)) + 4
    step = np.r_[np.zeros(n), np.ones(n)]
    return float(gaussian_filter1d(step, sigma_samples, order=1, mode="nearest").max())


def edge_derivative(profile: np.ndarray, sigma_samples: float, axis: int = -1) -> np.ndarray:
    """Gaussian derivative scaled so an ideal step of height H peaks at H (grey levels)."""
    s = round(float(sigma_samples), 4)
    d = gaussian_filter1d(np.asarray(profile, np.float64), s, axis=axis, order=1, mode="nearest")
    return d / step_gain(s)


def find_edges(deriv: np.ndarray, polarity: str, min_contrast: float) -> list[Edge]:
    """All derivative extrema with |step| >= min_contrast of the wanted polarity, ordered by position."""
    edges: list[Edge] = []
    signs = {"rising": (1,), "falling": (-1,), "either": (1, -1)}[polarity]
    for sign in signs:
        d = deriv * sign
        if d.size < 3:
            continue
        mid = d[1:-1]
        peaks = np.nonzero((mid >= min_contrast) & (mid >= d[:-2]) & (mid > d[2:]))[0] + 1
        for i in peaks:
            off, height = peak_offset(float(d[i - 1]), float(d[i]), float(d[i + 1]))
            edges.append(Edge(i + off, height, sign))
    edges.sort(key=lambda e: e.pos)
    return edges


class _Caliper(BaseTool):
    """Shared sampling for the edge tools (rect ROI only: the ROI x axis is the scan direction)."""

    ROI_SHAPES = ("rect",)

    def profile(self, ctx: ToolContext, img: FrameImage, out: ResultBuilder,
                sigma_px: float) -> tuple[CanonicalPatch, np.ndarray]:
        self.region(ctx, img, out)
        patch = sample_canonical(img, self.spec.roi, ctx.pose)
        if patch.gray.shape[1] < 5:
            raise ToolFailure(ToolStatus.ERROR, R_ROI_EMPTY, "ROI shorter than 5 px along its scan axis")
        sigma_samples = sigma_px / (patch.step_mm[0] * ctx.pose.scale)
        return patch, edge_derivative(patch.gray.mean(axis=0), sigma_samples)

    @staticmethod
    def draw_edge(out: ResultBuilder, patch: CanonicalPatch, pos: float, label: str) -> np.ndarray:
        rows = patch.gray.shape[0]
        ends = patch.image_points([[pos, -0.5], [pos, rows - 0.5]])
        out.draw("line", ends, label)
        centre = patch.image_points([[pos, (rows - 1) / 2.0]])[0]
        out.draw("point", [centre])
        return centre


@register_tool
class EdgePosition(_Caliper):
    """edge.position - position of one edge along the ROI x axis (rotated rect ROI).

    Params: polarity rising (dark -> bright along +x) | falling | either; select strongest | first |
    last; min_contrast (grey-level step height, default 15); sigma_px (Gaussian smoothing, default 1).
    Values: position_mm (from the ROI start along x), contrast (grey levels), x_px / y_px (edge point on
    the ROI centre line). Teach derives position_mm (both) and contrast (lower) limits.
    Reasons: 1 position out of limits -> part edge displaced (check seating / part dimensions);
    2 contrast out of limits -> weak edge (check lighting, dirt); 20 edge not found -> missing feature or
    lighting (check the part, lighting, min_contrast); 90/91/93 common ROI / parameter errors.
    """

    TYPE = "edge.position"
    LABEL = "Edge position"
    CATEGORY = "measure"
    DESCRIPTION = "Finds one edge along a rotated rectangle and reports its position in mm."
    PARAMS = (
        ParamSpec("polarity", "enum", "either", "Edge direction along +x", choices=POLARITIES),
        ParamSpec("select", "enum", "strongest", "Which edge when several qualify",
                  choices=("strongest", "first", "last")),
        ParamSpec("min_contrast", "float", 15.0, "Minimum step height", "grey", minimum=0.5),
        ParamSpec("sigma_px", "float", 1.0, "Gaussian smoothing", "px", minimum=0.5, maximum=20.0),
    )
    VALUES = (
        ValueSpec("position_mm", "mm", "Edge position from the ROI start along x", teach="both", floor=0.05,
                  rel=0.0, action="Edge displaced: check part seating and the part dimension."),
        ValueSpec("contrast", "grey", "Edge step height", teach="lo", floor=5.0, rel=0.5,
                  action="Weak edge: check lighting, lens and part surface."),
        ValueSpec("x_px", "px", "Edge point x (image)"),
        ValueSpec("y_px", "px", "Edge point y (image)"),
    )
    REASONS = {20: ("Edge not found", "Check the part, the lighting and min_contrast.")}

    def evaluate(self, ctx: ToolContext, img: FrameImage, params: dict[str, Any], out: ResultBuilder) -> None:
        patch, deriv = self.profile(ctx, img, out, params["sigma_px"])
        edges = find_edges(deriv, params["polarity"], params["min_contrast"])
        if not edges:
            best = float(np.abs(deriv).max()) if deriv.size else 0.0
            raise ToolFailure(ToolStatus.NG, 20, f"strongest step {best:.1f} grey < {params['min_contrast']:g}")
        select = params["select"]
        edge = edges[0] if select == "first" else edges[-1] if select == "last" else \
            max(edges, key=lambda e: e.contrast)
        out.set("position_mm", (edge.pos + 0.5) * patch.step_mm[0])
        out.set("contrast", edge.contrast)
        centre = self.draw_edge(out, patch, edge.pos, "")
        out.set("x_px", centre[0])
        out.set("y_px", centre[1])


@register_tool
class EdgeWidth(_Caliper):
    """edge.width - distance between two edges along the ROI x axis (gap, flush line, strip width).

    Params: polarity_start / polarity_end (rising | falling | either; default falling then rising = a dark
    gap on a bright part); select strongest (pair with the strongest weaker edge) | outer (first start
    edge from the left, last end edge from the right); min_contrast (grey step, default 15); sigma_px.
    Values: width_mm, start_mm, end_mm (from the ROI start), contrast (weaker edge). Teach derives
    width_mm (both) and contrast (lower) limits.
    Reasons: 1 width out of limits -> gap / strip out of tolerance (check fit-up, part dimensions);
    2-3 start / end position out of limits; 4 contrast out of limits -> weak edges (lighting);
    20 start edge not found; 21 end edge not found after the start edge (check part and lighting);
    90/91/93 common ROI / parameter errors.
    """

    TYPE = "edge.width"
    LABEL = "Edge width / gap"
    CATEGORY = "measure"
    DESCRIPTION = "Measures the distance between two edges (gap, flush line, strip width)."
    PARAMS = (
        ParamSpec("polarity_start", "enum", "falling", "First edge direction along +x", choices=POLARITIES),
        ParamSpec("polarity_end", "enum", "rising", "Second edge direction along +x", choices=POLARITIES),
        ParamSpec("select", "enum", "strongest", "Edge pairing", choices=("strongest", "outer")),
        ParamSpec("min_contrast", "float", 15.0, "Minimum step height", "grey", minimum=0.5),
        ParamSpec("sigma_px", "float", 1.0, "Gaussian smoothing", "px", minimum=0.5, maximum=20.0),
    )
    VALUES = (
        ValueSpec("width_mm", "mm", "Distance between the two edges", teach="both", floor=0.05,
                  action="Gap / width out of tolerance: check fit-up and part dimensions."),
        ValueSpec("start_mm", "mm", "First edge from the ROI start", action="Check part seating."),
        ValueSpec("end_mm", "mm", "Second edge from the ROI start", action="Check part seating."),
        ValueSpec("contrast", "grey", "Step height of the weaker edge", teach="lo", floor=5.0, rel=0.5,
                  action="Weak edge: check lighting, lens and part surface."),
    )
    REASONS = {
        20: ("Start edge not found", "Check the part, the lighting and min_contrast."),
        21: ("End edge not found", "Check the part, the lighting and min_contrast."),
    }

    def evaluate(self, ctx: ToolContext, img: FrameImage, params: dict[str, Any], out: ResultBuilder) -> None:
        patch, deriv = self.profile(ctx, img, out, params["sigma_px"])
        starts = find_edges(deriv, params["polarity_start"], params["min_contrast"])
        ends = find_edges(deriv, params["polarity_end"], params["min_contrast"])
        if not starts:
            raise ToolFailure(ToolStatus.NG, 20, "no edge with the start polarity")
        pair = None
        if params["select"] == "outer":
            later = [e for e in ends if e.pos > starts[0].pos + 1.0]
            pair = (starts[0], later[-1]) if later else None
        else:
            best = -1.0
            for s in starts:
                for e in ends:
                    if e.pos > s.pos + 1.0 and min(s.contrast, e.contrast) > best:
                        best, pair = min(s.contrast, e.contrast), (s, e)
        if pair is None:
            raise ToolFailure(ToolStatus.NG, 21, "no edge with the end polarity after the start edge")
        s, e = pair
        step = patch.step_mm[0]
        out.set("width_mm", (e.pos - s.pos) * step)
        out.set("start_mm", (s.pos + 0.5) * step)
        out.set("end_mm", (e.pos + 0.5) * step)
        out.set("contrast", min(s.contrast, e.contrast))
        p0 = self.draw_edge(out, patch, s.pos, "")
        p1 = self.draw_edge(out, patch, e.pos, "")
        out.draw("line", [p0, p1], f"{(e.pos - s.pos) * step:.3f} mm")
