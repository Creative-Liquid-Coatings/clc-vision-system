"""Synthetic painted-part images with exact ground truth (lane N2 tests).

Why signed-distance coverage: sub-pixel tests (edges, circles, pattern pose) need anti-aliased edges whose
true position is known exactly. Every feature is a convex polygon or a circle; each pixel gets the
coverage clip(0.5 - signed_distance, 0, 1) of its pixel-centred square (exact for axis-aligned straight
edges and symmetric, hence unbiased, for rotated ones). Supersampled polygon filling was tried first and
biased edges by ~0.1-0.2 px (OpenCV's AA fill grows shapes), which is the size of the errors under test.

The part (all sizes in part mm, origin at the part centre, x right, y down):

* body 60 x 40 mm with a chamfered top-left corner (breaks the symmetry for the pattern locator);
* dark round hole, centre (15, 6), diameter 8;
* dark vertical slot, centre x = -20, width 2, height 28 (a gap for edge-width tools);
* paint patch 16 x 8 mm centred at (0, -10) in 'patch_bgr';
* dark triangular mark ((-10, 14), (-2, 14), (-10, 6));
* optional round defect (stain) and an optional 2-D code pasted by the caller.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

import cv2
import numpy as np

from ..model.geometry import Pose2D


@dataclass(frozen=True)
class PartGeometry:
    body_w: float = 60.0
    body_h: float = 40.0
    chamfer: float = 8.0
    hole_center: tuple[float, float] = (15.0, 6.0)
    hole_d: float = 8.0
    slot_x: float = -20.0
    slot_w: float = 2.0
    slot_h: float = 28.0
    patch_center: tuple[float, float] = (0.0, -10.0)
    patch_size: tuple[float, float] = (16.0, 8.0)
    mark: tuple[tuple[float, float], ...] = ((-10.0, 14.0), (-2.0, 14.0), (-10.0, 6.0))


@dataclass(frozen=True)
class Defect:
    x_mm: float
    y_mm: float
    r_mm: float
    delta: float          # grey-level change (negative = dark stain)


@dataclass
class SynthPart:
    image: np.ndarray
    pose: Pose2D                  # ground truth: part mm -> image px
    px_per_mm: float
    geometry: PartGeometry
    info: dict = field(default_factory=dict)

    def part_to_px(self, x_mm: float, y_mm: float) -> tuple[float, float]:
        p = self.pose.apply([[x_mm, y_mm]])[0]
        return float(p[0]), float(p[1])


def _rect(cx: float, cy: float, w: float, h: float) -> np.ndarray:
    return np.array([[cx - w / 2, cy - h / 2], [cx + w / 2, cy - h / 2], [cx + w / 2, cy + h / 2],
                     [cx - w / 2, cy + h / 2]], np.float64)


def _box(points: np.ndarray, shape: tuple[int, int]) -> tuple[int, int, int, int] | None:
    h, w = shape
    x0, y0 = max(0, int(math.floor(points[:, 0].min())) - 2), max(0, int(math.floor(points[:, 1].min())) - 2)
    x1, y1 = min(w, int(math.ceil(points[:, 0].max())) + 3), min(h, int(math.ceil(points[:, 1].max())) + 3)
    return (x0, y0, x1, y1) if x1 > x0 and y1 > y0 else None


def convex_coverage(shape: tuple[int, int], poly_px: np.ndarray):
    """(box, coverage) of a convex polygon given in image px (pixel-centred)."""
    p = np.asarray(poly_px, np.float64)
    box = _box(p, shape)
    if box is None:
        return None
    x0, y0, x1, y1 = box
    yy, xx = np.mgrid[y0:y1, x0:x1].astype(np.float64)
    centre = p.mean(axis=0)
    sd = np.full(xx.shape, -np.inf)
    for i in range(len(p)):
        a, b = p[i], p[(i + 1) % len(p)]
        e = b - a
        n = np.array([e[1], -e[0]]) / math.hypot(*e)
        if np.dot(n, centre - a) > 0:
            n = -n
        sd = np.maximum(sd, (xx - a[0]) * n[0] + (yy - a[1]) * n[1])
    return box, np.clip(0.5 - sd, 0.0, 1.0)


def circle_coverage(shape: tuple[int, int], cx: float, cy: float, r: float):
    box = _box(np.array([[cx - r, cy - r], [cx + r, cy + r]]), shape)
    if box is None:
        return None
    x0, y0, x1, y1 = box
    yy, xx = np.mgrid[y0:y1, x0:x1].astype(np.float64)
    return box, np.clip(0.5 - (np.hypot(xx - cx, yy - cy) - r), 0.0, 1.0)


def _paint(img: np.ndarray, cov, color) -> None:
    if cov is None:
        return
    (x0, y0, x1, y1), alpha = cov
    region = img[y0:y1, x0:x1]
    a = alpha[:, :, None].astype(np.float32)
    region *= 1.0 - a
    region += a * np.asarray(color, np.float32)


def luminance(bgr) -> float:
    b, g, r = (float(v) for v in bgr)
    return 0.114 * b + 0.587 * g + 0.299 * r


def make_part_image(width: int = 640, height: int = 480, *, px_per_mm: float = 4.0,
                    center: tuple[float, float] | None = None, angle_deg: float = 0.0, mode: str = "mono8",
                    background: float = 40.0, body: float = 190.0, dark: float = 30.0,
                    patch_bgr: tuple[float, float, float] = (60.0, 140.0, 210.0), hole: bool = True,
                    hole_d: float | None = None, slot: bool = True, slot_w: float | None = None,
                    patch: bool = True, mark: bool = True, defect: Defect | None = None,
                    present: bool = True, noise: float = 1.5, blur_sigma: float = 0.6, seed: int = 0,
                    geometry: PartGeometry | None = None) -> SynthPart:
    """Render one part. mode: "mono8" | "mono16" | "bgr". The part centre is 'center' (image px)."""
    if mode not in ("mono8", "mono16", "bgr"):
        raise ValueError(f"unknown mode {mode!r}")
    geo = geometry or PartGeometry()
    if hole_d is not None:
        geo = replace(geo, hole_d=hole_d)
    if slot_w is not None:
        geo = replace(geo, slot_w=slot_w)
    cx, cy = center if center is not None else ((width - 1) / 2.0, (height - 1) / 2.0)
    pose = Pose2D(float(cx), float(cy), math.radians(angle_deg), float(px_per_mm))
    shape = (height, width)
    img = np.full((height, width, 3), background, np.float32)
    grey = lambda v: (float(v),) * 3      # noqa: E731
    if present:
        hw, hh, ch = geo.body_w / 2, geo.body_h / 2, geo.chamfer
        body_poly = np.array([[-hw + ch, -hh], [hw, -hh], [hw, hh], [-hw, hh], [-hw, -hh + ch]])
        _paint(img, convex_coverage(shape, pose.apply(body_poly)), grey(body))
        if patch:
            _paint(img, convex_coverage(shape, pose.apply(_rect(*geo.patch_center, *geo.patch_size))), patch_bgr)
        if hole:
            hx, hy = pose.apply([geo.hole_center])[0]
            _paint(img, circle_coverage(shape, hx, hy, geo.hole_d / 2 * px_per_mm), grey(dark))
        if slot:
            _paint(img, convex_coverage(shape, pose.apply(_rect(geo.slot_x, 0.0, geo.slot_w, geo.slot_h))), grey(dark))
        if mark:
            _paint(img, convex_coverage(shape, pose.apply(np.asarray(geo.mark, np.float64))), grey(dark + 30.0))
        if defect is not None:
            dx, dy = pose.apply([[defect.x_mm, defect.y_mm]])[0]
            cov = circle_coverage(shape, dx, dy, defect.r_mm * px_per_mm)
            if cov is not None:
                (x0, y0, x1, y1), alpha = cov
                img[y0:y1, x0:x1] += (defect.delta * alpha)[:, :, None].astype(np.float32)
    if blur_sigma > 0:
        img = cv2.GaussianBlur(img, (0, 0), blur_sigma)
    if noise > 0:
        img = img + np.random.default_rng(seed).normal(0.0, noise, img.shape).astype(np.float32)
    img = np.clip(img, 0.0, 255.0)
    if mode == "bgr":
        out = (img + 0.5).astype(np.uint8)
    else:
        gray = img[:, :, 0] * 0.114 + img[:, :, 1] * 0.587 + img[:, :, 2] * 0.299
        out = (np.clip(gray * 257.0 + 0.5, 0, 65535)).astype(np.uint16) if mode == "mono16" \
            else (gray + 0.5).astype(np.uint8)
    return SynthPart(out, pose, float(px_per_mm), geo, {"mode": mode, "angle_deg": angle_deg})


def paste(image: np.ndarray, patch: np.ndarray, x0: int, y0: int) -> np.ndarray:
    """Copy of image with a mono uint8 patch pasted at (x0, y0) (converted to the image's format)."""
    out = image.copy()
    h, w = patch.shape[:2]
    p = patch
    if out.ndim == 3:
        p = cv2.cvtColor(patch, cv2.COLOR_GRAY2BGR)
    elif out.dtype == np.uint16:
        p = patch.astype(np.uint16) * 257
    out[y0:y0 + h, x0:x0 + w] = p
    return out


def code_image(text: str, fmt: str = "DataMatrix", scale: int = 4) -> np.ndarray:
    """Mono uint8 image of a code with quiet zone, rendered by zxing-cpp's writer."""
    import zxingcpp
    barcode = zxingcpp.create_barcode(text, getattr(zxingcpp.BarcodeFormat, fmt))
    return np.ascontiguousarray(np.array(zxingcpp.write_barcode_to_image(barcode, scale=scale)), np.uint8)
