"""Shared pieces of the part-map detectors (Inspect workspace, 2026-11-25): the prepared scene and feature helpers.

Geometry conventions: every feature a detector returns is in FULL IMAGE pixels (x right, y down). Detectors work on
the crop around the user's region (Scene.box) and, for the coarse searches, on a reduced copy of it (Scene.work_gray,
scale Scene.f): to_image() maps work px back to image px.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np

WORK_SIDE = 1000          # coarse searches (holes, clips, tabs, edges) run on a copy at most this long
SMALL_SIDE = 320          # segmentation and colour clustering run on a copy at most this long


def to_bgr8(img: np.ndarray) -> np.ndarray:
    out = img
    if out.dtype == np.uint16:
        out = (out >> 8).astype(np.uint8)
    elif out.dtype != np.uint8:
        out = np.clip(np.nan_to_num(out.astype(np.float32)), 0, 255).astype(np.uint8)
    if out.ndim == 2:
        out = cv2.cvtColor(out, cv2.COLOR_GRAY2BGR)
    elif out.shape[2] == 4:
        out = cv2.cvtColor(out, cv2.COLOR_BGRA2BGR)
    elif out.shape[2] == 1:
        out = cv2.cvtColor(out[:, :, 0], cv2.COLOR_GRAY2BGR)
    return np.ascontiguousarray(out)


@dataclass
class Scene:
    """The picture prepared once for every detector."""
    bgr: np.ndarray                         # full image, BGR uint8
    gray: np.ndarray                        # full image, grey uint8
    box: tuple[int, int, int, int]          # region bounding box (x0, y0, x1, y1), clipped to the image
    region_mask: np.ndarray                 # crop-sized uint8 0/255: inside the user's region
    polygon: list[list[float]] | None       # the user's region (image px) or None for the whole picture
    px_per_mm: float | None
    options: dict[str, Any]
    f: float = 1.0                          # work scale (work px = crop px * f)
    work_gray: np.ndarray | None = None
    work_mask: np.ndarray | None = None     # region mask at work scale
    is_color: bool = True
    # filled by the first stage
    part_mask: np.ndarray | None = None     # work-scale uint8 0/255 (the part's silhouette) or None
    labels: list[dict[str, Any]] = field(default_factory=list)
    codes: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    through: np.ndarray | None = None       # work-scale see-through openings found by the outline (or None)

    @property
    def crop_gray(self) -> np.ndarray:
        x0, y0, x1, y1 = self.box
        return self.gray[y0:y1, x0:x1]

    @property
    def crop_bgr(self) -> np.ndarray:
        x0, y0, x1, y1 = self.box
        return self.bgr[y0:y1, x0:x1]

    @property
    def sensitivity(self) -> float:
        try:
            return float(min(1.0, max(0.0, float(self.options.get("sensitivity", 0.5)))))
        except (TypeError, ValueError):
            return 0.5

    def to_image(self, pts: Any) -> np.ndarray:
        """Work px -> image px (pixel-centred)."""
        a = np.asarray(pts, np.float64).reshape(-1, 2)
        return (a + 0.5) / self.f - 0.5 + np.array([self.box[0], self.box[1]], np.float64)

    def to_work(self, pts: Any) -> np.ndarray:
        a = np.asarray(pts, np.float64).reshape(-1, 2)
        return (a - np.array([self.box[0], self.box[1]], np.float64) + 0.5) * self.f - 0.5

    def part_or_region(self) -> np.ndarray:
        """Work-scale mask of the part (the region when no silhouette was found)."""
        return self.part_mask if self.part_mask is not None else self.work_mask

    def exclusion_work(self, grow: float = 0.15) -> np.ndarray:
        """Work-scale mask of the labels and codes (grown): other detectors leave them alone."""
        m = np.zeros(self.work_gray.shape[:2], np.uint8)
        for feat in list(self.labels) + list(self.codes):
            poly = np.asarray(feat["polygon"], np.float64)
            if poly.shape[0] < 3:
                continue
            c = poly.mean(axis=0)
            poly = c + (poly - c) * (1.0 + grow)
            cv2.fillPoly(m, [np.round(self.to_work(poly)).astype(np.int32)], 255)
        return m


def prepare(image: np.ndarray, box: tuple[int, int, int, int], polygon: list[list[float]] | None,
            px_per_mm: float | None, options: dict[str, Any]) -> Scene:
    bgr = to_bgr8(image)
    is_color = not (image.ndim == 2 or (image.ndim == 3 and image.shape[2] == 1))
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    region_mask = np.zeros((h, w), np.uint8)
    if polygon:
        pts = np.round(np.asarray(polygon, np.float64) - np.array([x0, y0])).astype(np.int32)
        cv2.fillPoly(region_mask, [pts], 255)
    else:
        region_mask[:] = 255
    f = min(1.0, WORK_SIDE / float(max(w, h)))
    if f < 1.0:
        size = (max(8, int(round(w * f))), max(8, int(round(h * f))))
        work_gray = cv2.resize(gray[y0:y1, x0:x1], size, interpolation=cv2.INTER_AREA)
        work_mask = cv2.resize(region_mask, size, interpolation=cv2.INTER_NEAREST)
        f = size[0] / float(w)
    else:
        work_gray = gray[y0:y1, x0:x1].copy()
        work_mask = region_mask.copy()
    return Scene(bgr=bgr, gray=gray, box=box, region_mask=region_mask, polygon=polygon, px_per_mm=px_per_mm,
                 options=options, f=f, work_gray=work_gray, work_mask=work_mask, is_color=is_color)


# ------------------------------------------------------------------------------------------------ features
def _r(v: float, d: int = 1) -> float:
    return round(float(v), d)


def feature(scene: Scene, ftype: str, polygon: Any, *, subtype: str = "", content: str | None = None,
            confidence: float = 0.5, angle: float | None = None, size: tuple[float, float] | None = None,
            details: dict[str, Any] | None = None) -> dict[str, Any]:
    """A part-map feature (schema in INSPECT-BRIEF): polygon in image px; size and angle from its turned rectangle
    unless given."""
    poly = np.asarray(polygon, np.float64).reshape(-1, 2)
    centre = poly.mean(axis=0) if poly.shape[0] <= 2 else _centroid(poly)
    if size is None or angle is None:
        if poly.shape[0] >= 3:
            (_, _), (rw, rh), ra = cv2.minAreaRect(poly.astype(np.float32))
            if rw < rh:
                rw, rh, ra = rh, rw, ra + 90.0
        elif poly.shape[0] == 2:
            d = poly[1] - poly[0]
            rw, rh, ra = float(np.hypot(*d)), 0.0, math.degrees(math.atan2(d[1], d[0]))
        else:
            rw = rh = ra = 0.0
        size = size if size is not None else (rw, rh)
        angle = angle if angle is not None else ra
    angle = ((float(angle) + 90.0) % 180.0) - 90.0
    ppm = scene.px_per_mm
    return {"type": ftype, "subtype": subtype, "polygon": [[_r(x), _r(y)] for x, y in poly],
            "center": [_r(centre[0]), _r(centre[1])], "size_px": [_r(size[0]), _r(size[1])],
            "size_mm": [_r(size[0] / ppm, 2), _r(size[1] / ppm, 2)] if ppm else None, "angle": _r(angle),
            "content": content, "confidence": round(float(min(1.0, max(0.0, confidence))), 3),
            "details": dict(details or {})}


def _centroid(poly: np.ndarray) -> np.ndarray:
    m = cv2.moments(poly.astype(np.float32))
    if abs(m["m00"]) < 1e-9:
        return poly.mean(axis=0)
    return np.array([m["m10"] / m["m00"], m["m01"] / m["m00"]])


def contour_polygon(contour: np.ndarray, max_points: int = 64, eps_frac: float = 0.004) -> np.ndarray:
    """A simplified contour (Douglas-Peucker), at most max_points points."""
    c = contour.reshape(-1, 1, 2).astype(np.float32)
    peri = cv2.arcLength(c, True)
    eps = max(0.5, eps_frac * peri)
    out = cv2.approxPolyDP(c, eps, True)
    while len(out) > max_points:
        eps *= 1.5
        out = cv2.approxPolyDP(c, eps, True)
    return out.reshape(-1, 2).astype(np.float64)


def rect_polygon(cx: float, cy: float, w: float, h: float, angle: float = 0.0) -> np.ndarray:
    return cv2.boxPoints(((float(cx), float(cy)), (float(w), float(h)), float(angle))).astype(np.float64)


def box_polygon(x0: float, y0: float, x1: float, y1: float) -> np.ndarray:
    return np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], np.float64)


def noise_sigma(gray: np.ndarray, mask: np.ndarray | None = None) -> float:
    """Immerkaer's single-image noise estimate (grey levels)."""
    g = gray.astype(np.float32)
    k = np.array([[1, -2, 1], [-2, 4, -2], [1, -2, 1]], np.float32)
    r = np.abs(cv2.filter2D(g, -1, k))
    if mask is not None and mask.any():
        r = r[mask > 0]
    return float(math.sqrt(math.pi / 2.0) * r.mean() / 6.0) if r.size else 1.0


def odd(v: float, lo: int = 3) -> int:
    n = max(lo, int(round(v)))
    return n if n % 2 else n + 1


ELLIPSE_SPLIT_MIN = 41    # from this element size the row-run split below beats OpenCV's ellipse morphology


def _ellipse_runs(k: int) -> list[tuple[int, int]] | None:
    """(row offset, half width) of every row of OpenCV's k x k ellipse element (None if a row is not one centred run)."""
    se = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    c = k // 2
    out = []
    for i in range(k):
        nz = np.flatnonzero(se[i])
        if nz.size == 0:
            continue
        if nz[-1] - nz[0] + 1 != nz.size or nz[0] + nz[-1] != 2 * c:
            return None
        out.append((i - c, (int(nz.size) - 1) // 2))
    return out


def _runs_morph(img: np.ndarray, runs: list[tuple[int, int]], dilate: bool) -> np.ndarray:
    """Erosion (dilation) by the union of the rows: the min (max) over the rows of a horizontal erosion (dilation)
    with that row's width, shifted by its row offset - exactly OpenCV's erode / dilate with the whole element and its
    default border (rows outside the picture do not count)."""
    h = img.shape[0]
    fn, comb = (cv2.dilate, cv2.max) if dilate else (cv2.erode, cv2.min)
    acc = np.full_like(img, 0 if dilate else 255)
    rows: dict[int, np.ndarray] = {}
    for dy, a in runs:
        hz = rows.get(a)
        if hz is None:
            hz = rows[a] = fn(img, np.ones((1, 2 * a + 1), np.uint8)) if a > 0 else img
        d = -dy if dilate else dy
        if abs(d) >= h:
            continue
        if d >= 0:
            acc[:h - d] = comb(acc[:h - d], hz[d:])
        else:
            acc[-d:] = comb(acc[-d:], hz[:h + d])
    return acc


def morph_ellipse(img: np.ndarray, k: int, op: int) -> np.ndarray:
    """cv2.morphologyEx(img, op, ellipse k x k) for op OPEN / CLOSE / ERODE / DILATE, bit-identical; a big element on a
    uint8 picture is split into its rows (lane SPEED3: k 65 on a 1000 px mask 126 -> 84 ms, k 91 grey 77 -> 36 ms;
    tests/test_speed3_partmap.py checks it against OpenCV)."""
    runs = _ellipse_runs(k) if k >= ELLIPSE_SPLIT_MIN and img.dtype == np.uint8 and img.ndim == 2 else None
    if runs is None:
        return cv2.morphologyEx(img, op, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    if op == cv2.MORPH_ERODE:
        return _runs_morph(img, runs, False)
    if op == cv2.MORPH_DILATE:
        return _runs_morph(img, runs, True)
    if op == cv2.MORPH_OPEN:
        return _runs_morph(_runs_morph(img, runs, False), runs, True)
    if op == cv2.MORPH_CLOSE:
        return _runs_morph(_runs_morph(img, runs, True), runs, False)
    return cv2.morphologyEx(img, op, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))


def fill_holes(mask: np.ndarray) -> np.ndarray:
    contours, _ = cv2.findContours((mask > 0).astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    out = np.zeros_like(mask, np.uint8)
    cv2.drawContours(out, contours, -1, 255, -1)
    return out


# ------------------------------------------------------------------------------------------------ colour words
def colour_word(lab: Any) -> str:
    """Plain colour name of an L*a*b* colour: black, white, light/dark grey, grey, red, orange, yellow, green, teal,
    blue, purple, pink, brown."""
    L, a, b = (float(v) for v in lab)
    c = math.hypot(a, b)
    if L > 78 and c < 22:                  # white under warm or cool light
        return "white"
    if L < 34 and c < 24:
        # lane HAND: the black RH arch panel under the station's warm light on the HD Camera reads L 28-30, a 18-19,
        # b 7 (chroma 20): it was called 'red' / 'brown'. A truly dark red or brown part has far more colour than that.
        return "black" if L < 31 else "dark grey"
    if c < 10.0 or (L < 22 and c < 16) or (L < 30 and c < 13) or (L > 62 and c < 14):
        # (L < 30, c < 13: black plastic under warm light, L 24 a 10 b 0 - lane PTZREAL's mosaic was called 'red')
        if L < 25:
            return "black"
        if L > 82:
            return "white"
        if L > 60:
            return "light grey"
        if L < 40:
            return "dark grey"
        return "grey"
    h = (math.degrees(math.atan2(b, a)) + 360.0) % 360.0
    if h < 25 or h >= 345:
        name = "pink" if L > 65 else "red"
    elif h < 70:
        name = "brown" if L < 45 else "orange"
    elif h < 105:
        name = "brown" if L < 40 else "yellow"
    elif h < 165:
        name = "green"
    elif h < 220:
        name = "teal"
    elif h < 290:
        name = "blue"
    else:
        name = "purple" if L < 60 else "pink"
    return name


def bgr_to_lab(bgr: np.ndarray) -> np.ndarray:
    """L*a*b* (L 0-100) of BGR uint8 pixels (N x 3, or an image -> H x W x 3)."""
    a = np.ascontiguousarray(np.asarray(bgr, np.uint8))
    shape = a.shape
    lab = cv2.cvtColor(a.reshape(-1, 1, 3), cv2.COLOR_BGR2LAB).reshape(-1, 3).astype(np.float64)
    lab[:, 0] *= 100.0 / 255.0
    lab[:, 1:] -= 128.0
    return lab.reshape(shape[:-1] + (3,)) if len(shape) > 2 else lab
