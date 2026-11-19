"""measure.circle - hole / boss measurement from radial calipers with a RANSAC-guarded circle fit.

Why rays + RANSAC: a partial flash, burr or paint run on one side must not drag the fit (lane 05
pitfall 6: never trust a plain Kasa fit on contaminated points). RANSAC uses a fixed seed (42, as HALCON
metrology) so the same image always gives the same answer (lane 05 s4.1 determinism). The inlier set is
then refined with an algebraic (Kasa) fit followed by geometric Gauss-Newton, which removes the
algebraic bias on short arcs.
"""
from __future__ import annotations

import math
from typing import Any

import cv2
import numpy as np

from ..model.status import ToolStatus
from .base import ToolContext
from .common import (R_PARAM, R_ROI_EMPTY, BaseTool, FrameImage, ParamSpec, ResultBuilder, ToolFailure, ValueSpec,
                     region_from_polygon, register_tool)
from .edge import edge_derivative, peak_offset

RANSAC_SEED = 42
RANSAC_ITERATIONS = 200
RAY_STEP_PX = 0.5


def circle_from_3(p: np.ndarray) -> tuple[float, float, float] | None:
    (x1, y1), (x2, y2), (x3, y3) = p
    d = 2.0 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if abs(d) < 1e-9:
        return None
    s1, s2, s3 = x1 * x1 + y1 * y1, x2 * x2 + y2 * y2, x3 * x3 + y3 * y3
    cx = (s1 * (y2 - y3) + s2 * (y3 - y1) + s3 * (y1 - y2)) / d
    cy = (s1 * (x3 - x2) + s2 * (x1 - x3) + s3 * (x2 - x1)) / d
    return cx, cy, math.hypot(x1 - cx, y1 - cy)


def fit_circle(points: np.ndarray) -> tuple[float, float, float]:
    """Kasa algebraic fit, then geometric Gauss-Newton (minimises sum (|p - c| - r)^2)."""
    p = np.asarray(points, np.float64)
    a = np.column_stack([p[:, 0], p[:, 1], np.ones(len(p))])
    b = -(p[:, 0] ** 2 + p[:, 1] ** 2)
    (d, e, f), *_ = np.linalg.lstsq(a, b, rcond=None)
    cx, cy = -d / 2.0, -e / 2.0
    r = math.sqrt(max(cx * cx + cy * cy - f, 1e-12))
    for _ in range(10):
        dx, dy = p[:, 0] - cx, p[:, 1] - cy
        dist = np.maximum(np.hypot(dx, dy), 1e-12)
        jac = np.column_stack([-dx / dist, -dy / dist, -np.ones(len(p))])
        step, *_ = np.linalg.lstsq(jac, -(dist - r), rcond=None)
        cx, cy, r = cx + step[0], cy + step[1], r + step[2]
        if float(np.abs(step).max()) < 1e-7:
            break
    return float(cx), float(cy), float(abs(r))


def ransac_circle(points: np.ndarray, inlier_px: float) -> tuple[tuple[float, float, float], np.ndarray]:
    """Best consensus circle and its inlier mask (deterministic)."""
    n = len(points)
    rng = np.random.default_rng(RANSAC_SEED)
    best_mask = np.ones(n, bool)
    best_count = -1
    for _ in range(RANSAC_ITERATIONS):
        c = circle_from_3(points[rng.choice(n, 3, replace=False)])
        if c is None:
            continue
        mask = np.abs(np.hypot(points[:, 0] - c[0], points[:, 1] - c[1]) - c[2]) <= inlier_px
        count = int(mask.sum())
        if count > best_count:
            best_count, best_mask = count, mask
            if count == n:
                break
    circle = fit_circle(points[best_mask])
    mask = np.abs(np.hypot(points[:, 0] - circle[0], points[:, 1] - circle[1]) - circle[2]) <= inlier_px
    if mask.sum() >= 3:
        circle = fit_circle(points[mask])
    return circle, mask


@register_tool
class CircleMeasure(BaseTool):
    """measure.circle - diameter, centre and roundness of a hole or boss from radial edge points.

    The circle ROI is the nominal circle (part mm). Rays run outward through the annulus
    [r_min_mm, r_max_mm] around the ROI centre; each ray keeps its strongest edge of the wanted polarity.
    Params: r_min_mm / r_max_mm (empty = 0.5 x / 1.5 x the ROI radius); rays (default 72); polarity
    rising (dark inside -> bright outside, a dark hole on a bright part) | falling | either;
    min_contrast (grey step, default 15); sigma_px (default 1); inlier_px (RANSAC tolerance, default
    1.5 px); min_coverage (% of rays that must hit the circle, default 60).
    Values: diameter_mm; x_mm, y_mm (centre, part frame); roundness_mm (max - min radial deviation of the
    inliers); coverage (% of rays). Teach derives diameter (both), roundness (upper), coverage (lower).
    Reasons: 1 diameter out of limits -> wrong hole size, flash or burr (check the moulding / drilling);
    2-3 centre out of limits -> hole position (check part and fixture); 4 roundness out of limits ->
    deformed hole, flash; 5 coverage out of limits; 20 coverage below min_coverage (ERROR: hole not
    measurable - covered, missing or out of the annulus; check part and ROI); 90/91/93 common errors.
    """

    TYPE = "measure.circle"
    LABEL = "Circle / hole"
    CATEGORY = "measure"
    DESCRIPTION = "Fits a circle to radial edge points: diameter, centre, roundness."
    ROI_SHAPES = ("circle",)
    PARAMS = (
        ParamSpec("r_min_mm", "float", None, "Inner search radius (empty = 0.5 x ROI radius)", "mm", minimum=0.0,
                  nullable=True),
        ParamSpec("r_max_mm", "float", None, "Outer search radius (empty = 1.5 x ROI radius)", "mm", minimum=0.0,
                  nullable=True),
        ParamSpec("rays", "int", 72, "Number of radial calipers", minimum=8, maximum=720),
        ParamSpec("polarity", "enum", "either", "Edge direction going outward",
                  choices=("rising", "falling", "either")),
        ParamSpec("min_contrast", "float", 15.0, "Minimum step height", "grey", minimum=0.5),
        ParamSpec("sigma_px", "float", 1.0, "Gaussian smoothing along the rays", "px", minimum=0.5, maximum=10.0),
        ParamSpec("inlier_px", "float", 1.5, "RANSAC inlier distance", "px", minimum=0.1),
        ParamSpec("min_coverage", "float", 60.0, "Rays that must hit the circle", "%", minimum=10.0, maximum=100.0),
    )
    VALUES = (
        ValueSpec("diameter_mm", "mm", "Fitted diameter", teach="both", floor=0.05,
                  action="Wrong hole size, flash or burr: check the moulding / drilling."),
        ValueSpec("x_mm", "mm", "Centre x in the part frame", action="Hole position: check part and fixture."),
        ValueSpec("y_mm", "mm", "Centre y in the part frame", action="Hole position: check part and fixture."),
        ValueSpec("roundness_mm", "mm", "Max - min radial deviation of the inliers", teach="hi", floor=0.05,
                  action="Deformed hole or flash: check the part."),
        ValueSpec("coverage", "%", "Rays that found the circle", teach="lo", floor=5.0, rel=0.1,
                  action="Hole partly covered or edge weak: check part and lighting."),
    )
    REASONS = {20: ("Circle not measurable (edge coverage too low)",
                    "Hole covered, missing or outside the search annulus: check the part and the ROI.")}

    def evaluate(self, ctx: ToolContext, img: FrameImage, params: dict[str, Any], out: ResultBuilder) -> None:
        roi = self.spec.roi
        r_min = params["r_min_mm"] if params["r_min_mm"] is not None else 0.5 * roi.r
        r_max = params["r_max_mm"] if params["r_max_mm"] is not None else 1.5 * roi.r
        if roi.r <= 0 or r_max <= r_min:
            raise ToolFailure(ToolStatus.ERROR, R_ROI_EMPTY if roi.r <= 0 else R_PARAM,
                              "need r > 0 and r_max_mm > r_min_mm")
        pose = ctx.pose
        a72 = np.linspace(0.0, 2.0 * math.pi, 72, endpoint=False)

        def circle_poly(r: float) -> np.ndarray:
            return pose.apply(np.stack([roi.cx + r * np.cos(a72), roi.cy + r * np.sin(a72)], 1))

        out.draw("polygon", circle_poly(roi.r), self.spec.id)
        out.draw("polygon", circle_poly(r_max), "", style="info")
        out.draw("polygon", circle_poly(max(r_min, 1e-6)), "", style="info")
        region = region_from_polygon(circle_poly(r_max), img.shape)
        x0, y0, _, _ = region.box
        gray = img.gray(region.box)

        n_rays = params["rays"]
        step_mm = RAY_STEP_PX / pose.scale
        n_samples = max(5, int(math.ceil((r_max - r_min) / step_mm)) + 1)
        radii = r_min + step_mm * np.arange(n_samples)
        phi = np.linspace(0.0, 2.0 * math.pi, n_rays, endpoint=False)
        px = roi.cx + np.cos(phi)[:, None] * radii[None, :]
        py = roi.cy + np.sin(phi)[:, None] * radii[None, :]
        pts = pose.apply(np.stack([px.ravel(), py.ravel()], 1))
        map_x = (pts[:, 0] - x0).reshape(n_rays, n_samples).astype(np.float32)
        map_y = (pts[:, 1] - y0).reshape(n_rays, n_samples).astype(np.float32)
        profiles = cv2.remap(gray, map_x, map_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        deriv = edge_derivative(profiles, params["sigma_px"] / RAY_STEP_PX, axis=1)
        signs = {"rising": (1.0,), "falling": (-1.0,), "either": (1.0, -1.0)}[params["polarity"]]

        edge_pts, edge_ray = [], []
        for k in range(n_rays):
            best = None
            for sign in signs:
                d = deriv[k] * sign
                i = int(np.argmax(d[1:-1])) + 1
                if d[i] >= params["min_contrast"] and (best is None or d[i] > best[1]):
                    off, _height = peak_offset(float(d[i - 1]), float(d[i]), float(d[i + 1]))
                    best = (i + off, d[i])
            if best is not None:
                r = r_min + best[0] * step_mm
                edge_pts.append(pose.apply([[roi.cx + r * math.cos(phi[k]), roi.cy + r * math.sin(phi[k])]])[0])
                edge_ray.append(k)
        points = np.asarray(edge_pts, np.float64).reshape(-1, 2)
        if len(points) < 3:
            out.set("coverage", 100.0 * len(points) / n_rays)
            raise ToolFailure(ToolStatus.ERROR, 20, f"{len(points)} of {n_rays} rays found an edge")
        (cx, cy, r_px), inliers = ransac_circle(points, params["inlier_px"])
        coverage = 100.0 * float(inliers.sum()) / n_rays
        centre_mm = pose.inverse_apply([[cx, cy]])[0]
        residual = np.hypot(points[inliers, 0] - cx, points[inliers, 1] - cy) - r_px
        out.set("diameter_mm", 2.0 * r_px / pose.scale)
        out.set("x_mm", centre_mm[0])
        out.set("y_mm", centre_mm[1])
        out.set("roundness_mm", float(residual.max() - residual.min()) / pose.scale if residual.size else None)
        out.set("coverage", coverage)
        for p, keep in zip(points, inliers):
            out.draw("point", [p], style=None if keep else "warn")
        out.draw("circle", [[cx, cy], [cx + r_px, cy]], f"D {2.0 * r_px / pose.scale:.3f} mm")
        if coverage < params["min_coverage"]:
            raise ToolFailure(ToolStatus.ERROR, 20,
                              f"coverage {coverage:.0f} % < {params['min_coverage']:g} %")
