"""Part silhouette inside the region, tabs (outline protrusions) and the major straight edges.

Silhouette: GrabCut on a small copy (at most SMALL_SIDE px), seeded by the user's region: outside the region is
background, a band inside its border probable background, the rest probable part. The largest component with its
holes filled is the part; the filled-in holes are through-holes (the holes detector reports them). A silhouette
that covers almost none or almost all of the region is implausible: the region itself is used and the map says so.
"""
from __future__ import annotations

import math
from typing import Any

import cv2
import numpy as np

from .base import Scene, contour_polygon, feature, fill_holes

MIN_PART_SHARE = 0.03
MAX_PART_SHARE = 0.97
SEG_SIDE = 240            # GrabCut size: 240 px takes ~0.14 s where 320 px took ~0.35-1.1 s on real 1080p frames
DRAWN_MIN_SHARE = 0.12   # a drawn area is drawn round the part: a 'part' under this share of it is a detail


def segment(scene: Scene) -> tuple[np.ndarray | None, np.ndarray | None, str]:
    """(part mask, through-hole mask) at work scale, and a note when the silhouette was not usable."""
    crop = scene.crop_bgr
    h, w = crop.shape[:2]
    k = min(1.0, SEG_SIDE / float(max(h, w)))
    size = (max(16, int(round(w * k))), max(16, int(round(h * k))))
    small = cv2.resize(crop, size, interpolation=cv2.INTER_AREA)
    region = cv2.resize(scene.region_mask, size, interpolation=cv2.INTER_NEAREST) > 0
    band = max(2, int(round(0.035 * max(size))))
    inner = cv2.erode(region.astype(np.uint8), np.ones((2 * band + 1, 2 * band + 1), np.uint8)) > 0
    gc = np.full(size[::-1], cv2.GC_PR_BGD, np.uint8)
    gc[inner] = cv2.GC_PR_FGD
    gc[~region] = cv2.GC_BGD
    if not (gc == cv2.GC_PR_FGD).any():
        return None, None, "The region is too small to find the part's outline."
    if not ((gc == cv2.GC_BGD) | (gc == cv2.GC_PR_BGD)).any():
        gc[0, :] = gc[-1, :] = gc[:, 0] = gc[:, -1] = cv2.GC_PR_BGD
    bgd, fgd = np.zeros((1, 65), np.float64), np.zeros((1, 65), np.float64)
    try:
        cv2.grabCut(small, gc, None, bgd, fgd, 3, cv2.GC_INIT_WITH_MASK)
    except cv2.error as exc:
        return None, None, f"Outline search failed ({exc.err if hasattr(exc, 'err') else exc})."
    fg = ((gc == cv2.GC_FGD) | (gc == cv2.GC_PR_FGD)).astype(np.uint8) * 255
    fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(fg, connectivity=8)
    if n < 2:
        return None, None, "No part outline found in the region (the part blends into the background)."
    best = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    part = (labels == best).astype(np.uint8) * 255
    loose = ""
    share = float(stats[best, cv2.CC_STAT_AREA]) / max(1.0, float(region.sum()))
    low = DRAWN_MIN_SHARE if scene.polygon else MIN_PART_SHARE
    if not low <= share <= MAX_PART_SHARE:
        alt = _contrast_blob(small, region, low)    # a loose rectangle: GrabCut took the sheet behind the part too
        if alt is not None:
            part, share = alt
            loose = ("Outline found by contrast in a loose area: it may include dark background next to the part - "
                     "draw the area closer round the part for a tight outline.")
    if not low <= share <= MAX_PART_SHARE:
        return None, None, ("The part's outline could not be told from the background "
                            f"({share * 100:.0f} % of the region): draw the region closer around the part.")
    filled = fill_holes(part)
    holes = cv2.subtract(filled, part)
    holes = cv2.morphologyEx(holes, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    wsize = scene.work_gray.shape[1], scene.work_gray.shape[0]
    filled_w = (cv2.resize(cv2.GaussianBlur(filled, (3, 3), 0), wsize, interpolation=cv2.INTER_LINEAR) >= 128)
    holes_w = cv2.resize(holes, wsize, interpolation=cv2.INTER_NEAREST) > 0
    filled_w &= scene.work_mask > 0
    return filled_w.astype(np.uint8) * 255, holes_w.astype(np.uint8) * 255, loose


def _contrast_blob(small: np.ndarray, region: np.ndarray, low: float) -> tuple[np.ndarray, float] | None:
    """Fallback when GrabCut takes (almost) the whole drawn area (QA2: a plain rectangle round the fascia on a white
    sheet): split the area's grey levels in two (Otsu), call 'part' the class that is rarer along the area's border,
    keep its biggest blob and let GrabCut refine that. None when no blob of a sensible size comes out."""
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    vals = gray[region]
    if vals.size < 100:
        return None
    t, _ = cv2.threshold(vals.reshape(-1, 1), 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    dark = (gray <= t) & region
    edge = region & ~(cv2.erode(region.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0)
    obj = dark if (dark & edge).sum() <= 0.5 * max(1, edge.sum()) else (~dark & region)
    m = cv2.morphologyEx(obj.astype(np.uint8) * 255, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    n, lab, st, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    if n < 2:
        return None
    i = 1 + int(np.argmax(st[1:, cv2.CC_STAT_AREA]))
    blob = lab == i
    gc = np.full(gray.shape, cv2.GC_PR_BGD, np.uint8)
    gc[cv2.dilate(blob.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0] = cv2.GC_PR_FGD
    gc[cv2.erode(blob.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0] = cv2.GC_FGD
    gc[~region] = cv2.GC_BGD
    try:
        cv2.grabCut(small, gc, None, np.zeros((1, 65)), np.zeros((1, 65)), 2, cv2.GC_INIT_WITH_MASK)
        fg = ((gc == cv2.GC_FGD) | (gc == cv2.GC_PR_FGD)).astype(np.uint8) * 255
    except cv2.error:
        fg = blob.astype(np.uint8) * 255
    fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    n, lab, st, _ = cv2.connectedComponentsWithStats(fg, connectivity=8)
    if n < 2:
        return None
    i = 1 + int(np.argmax(st[1:, cv2.CC_STAT_AREA]))
    share = float(st[i, cv2.CC_STAT_AREA]) / max(1.0, float(region.sum()))
    if not low <= share <= 0.9:
        return None
    return (lab == i).astype(np.uint8) * 255, share


def outline_of(scene: Scene, mask: np.ndarray) -> np.ndarray | None:
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not contours:
        return None
    c = max(contours, key=cv2.contourArea)
    return scene.to_image(contour_polygon(c, max_points=160, eps_frac=0.0015))


def shape_descriptor(poly: np.ndarray | None) -> dict[str, Any] | None:
    """Scale- and turn-free description of the outline, for identification: Hu moments (log), solidity, aspect."""
    if poly is None or len(poly) < 3:
        return None
    c = np.asarray(poly, np.float32).reshape(-1, 1, 2)
    area = float(cv2.contourArea(c))
    if area <= 1.0:
        return None
    hull = float(cv2.contourArea(cv2.convexHull(c)))
    (_, _), (rw, rh), ang = cv2.minAreaRect(c)
    hu = cv2.HuMoments(cv2.moments(c)).ravel()
    loghu = [float(-math.copysign(1.0, v) * math.log10(abs(v))) if abs(v) > 1e-30 else 0.0 for v in hu]
    return {"area_px": round(area, 1), "solidity": round(area / hull, 4) if hull > 0 else 1.0,
            "aspect": round(max(rw, rh) / max(1e-6, min(rw, rh)), 4), "hu": [round(v, 5) for v in loghu],
            "extent": round(area / max(1e-6, rw * rh), 4)}


def detect_tabs(scene: Scene, part: np.ndarray) -> list[dict[str, Any]]:
    area = float(np.count_nonzero(part))
    if area < 400:
        return []
    r = max(3, int(round(0.05 * math.sqrt(area))))
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))
    opened = cv2.morphologyEx(part, cv2.MORPH_OPEN, k)
    prot = cv2.subtract(part, opened)
    prot = cv2.morphologyEx(prot, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(prot, connectivity=8)
    found = []
    for i in range(1, n):
        a = float(stats[i, cv2.CC_STAT_AREA])
        if a < max(12.0, 0.6 * r * r) or a > 0.08 * area:
            continue
        sub = (labels == i).astype(np.uint8)
        contours, _ = cv2.findContours(sub, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        cont = max(contours, key=cv2.contourArea)
        (_, _), (rw, rh), _ = cv2.minAreaRect(cont)
        short, long_ = min(rw, rh), max(rw, rh)
        if short < 0.3 * r or long_ < 0.6 * r:
            continue
        fill = a / max(1.0, rw * rh)
        if fill < 0.45:                    # a thin sliver along a corner, not a tab
            continue
        found.append((a, cont, fill))
    found.sort(key=lambda t: -t[0])
    out = []
    for a, cont, fill in found[:12]:
        poly = scene.to_image(contour_polygon(cont, max_points=24, eps_frac=0.01))
        out.append(feature(scene, "tab", poly, subtype="outline protrusion", confidence=0.35 + 0.4 * min(1.0, fill),
                           details={"area_px": round(a / scene.f ** 2, 1),
                                    "note": "Sticks out of the outline (tab, clip tower, lug or flange)."}))
    return out


def detect_edges(scene: Scene) -> list[dict[str, Any]]:
    g = cv2.GaussianBlur(scene.work_gray, (0, 0), 1.0)
    try:
        lines = cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD).detect(g)[0]
    except cv2.error:
        return []
    if lines is None or len(lines) == 0:
        return []
    lines = np.asarray(lines, np.float64).reshape(-1, 4)
    h, w = g.shape
    diag = math.hypot(w, h)
    segs = [list(map(float, l)) for l in lines if math.hypot(l[2] - l[0], l[3] - l[1]) >= 0.03 * diag]
    segs = _merge(segs)
    part = scene.part_or_region()
    near = cv2.dilate(part, np.ones((9, 9), np.uint8)) > 0
    out = []
    gf = scene.work_gray.astype(np.float32)
    for x1, y1, x2, y2 in sorted(segs, key=lambda s: -math.hypot(s[2] - s[0], s[3] - s[1])):
        length = math.hypot(x2 - x1, y2 - y1)
        if length < 0.12 * diag:
            break
        mx, my = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        if not near[int(np.clip(my, 0, h - 1)), int(np.clip(mx, 0, w - 1))]:
            continue
        nx, ny = -(y2 - y1) / length, (x2 - x1) / length
        ts = np.linspace(0.1, 0.9, 9)
        px, py = x1 + ts * (x2 - x1), y1 + ts * (y2 - y1)
        a = _sample(gf, px + 3 * nx, py + 3 * ny)
        b = _sample(gf, px - 3 * nx, py - 3 * ny)
        step = a - b
        contrast = float(np.median(np.abs(step)))
        consistent = float(np.mean(np.sign(step) == np.sign(np.median(step))))
        if contrast < 12.0 or consistent < 0.75:
            continue
        p = scene.to_image([[x1, y1], [x2, y2]])
        on_outline = bool(scene.part_mask is not None and _near_boundary(scene.part_mask, mx, my))
        out.append(feature(scene, "edge", p, subtype="outline edge" if on_outline else "straight edge",
                           confidence=min(0.95, 0.4 + contrast / 120.0),
                           details={"contrast": round(contrast, 1), "length_px": round(length / scene.f, 1)}))
        if len(out) >= 8:
            break
    return out


def _sample(img: np.ndarray, xs: np.ndarray, ys: np.ndarray) -> np.ndarray:
    mx = np.asarray(xs, np.float32).reshape(1, -1)
    my = np.asarray(ys, np.float32).reshape(1, -1)
    return cv2.remap(img, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE).ravel()


def _near_boundary(mask: np.ndarray, x: float, y: float, r: int = 6) -> bool:
    h, w = mask.shape
    xi, yi = int(np.clip(x, 0, w - 1)), int(np.clip(y, 0, h - 1))
    win = mask[max(0, yi - r):yi + r + 1, max(0, xi - r):xi + r + 1]
    return bool(win.min() == 0 and win.max() > 0)


def _merge(segs: list[list[float]], tol_px: float = 2.5, tol_deg: float = 3.0) -> list[list[float]]:
    """Join collinear, overlapping or nearly touching segments."""
    segs = [s[:] for s in segs]
    changed = True
    while changed:
        changed = False
        out: list[list[float]] = []
        while segs:
            a = segs.pop()
            i = 0
            while i < len(segs):
                b = segs[i]
                if _joinable(a, b, tol_px, tol_deg):
                    a = _join(a, b)
                    segs.pop(i)
                    changed = True
                else:
                    i += 1
            out.append(a)
        segs = out
    return segs


def _angle(s: list[float]) -> float:
    return math.degrees(math.atan2(s[3] - s[1], s[2] - s[0])) % 180.0


def _joinable(a: list[float], b: list[float], tol_px: float, tol_deg: float) -> bool:
    d = abs(_angle(a) - _angle(b))
    if min(d, 180.0 - d) > tol_deg:
        return False
    la = math.hypot(a[2] - a[0], a[3] - a[1])
    nx, ny = -(a[3] - a[1]) / la, (a[2] - a[0]) / la
    for x, y in ((b[0], b[1]), (b[2], b[3])):
        if abs((x - a[0]) * nx + (y - a[1]) * ny) > tol_px:
            return False
    ux, uy = (a[2] - a[0]) / la, (a[3] - a[1]) / la
    ta = sorted([0.0, la])
    tb = sorted([(b[0] - a[0]) * ux + (b[1] - a[1]) * uy, (b[2] - a[0]) * ux + (b[3] - a[1]) * uy])
    gap = max(tb[0] - ta[1], ta[0] - tb[1])
    return gap <= max(4.0, 0.05 * la)


def _join(a: list[float], b: list[float]) -> list[float]:
    pts = np.array([[a[0], a[1]], [a[2], a[3]], [b[0], b[1]], [b[2], b[3]]])
    la = math.hypot(a[2] - a[0], a[3] - a[1])
    u = np.array([(a[2] - a[0]) / la, (a[3] - a[1]) / la])
    t = (pts - pts[0]) @ u
    p0, p1 = pts[int(np.argmin(t))], pts[int(np.argmax(t))]
    return [float(p0[0]), float(p0[1]), float(p1[0]), float(p1[1])]
