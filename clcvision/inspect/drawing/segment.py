"""The part's silhouette in a picture (2026-11-25, lane DRAW): outer outline and through-holes with sub-pixel edges.

From the part map when the Inspect page made one (outline + hole/slot features), else by segmentation inside the
region the user drew (or the whole picture): the background colour is learned on a ring just inside the region border,
every pixel gets a colour distance to it, Otsu splits part from background, and GrabCut takes over when that split is
implausible. Bright markings inside the part (labels, stickers) look like background; they are told apart from real
through-holes by their texture (print) and are not reported as holes.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np

from .geometry import inside, polygon_area, resample

GC_SIDE = 640


class SegmentError(ValueError):
    def __init__(self, message: str, action: str = "") -> None:
        super().__init__(message)
        self.action = action or "Draw a line round the part (leaving a little background all round) and try again."


@dataclass
class PartShape:
    outer: np.ndarray                                 # N x 2, full-image px, sub-pixel
    holes: list[np.ndarray] = field(default_factory=list)
    source: str = "segmentation"
    info: dict[str, Any] = field(default_factory=dict)
    markings: list[np.ndarray] = field(default_factory=list)   # bright regions inside the part judged not holes

    _raster: Any = None

    @property
    def area(self) -> float:
        return polygon_area(self.outer) - sum(polygon_area(h) for h in self.holes)

    def contains(self, pts: np.ndarray) -> np.ndarray:
        p = np.asarray(pts, np.float64).reshape(-1, 2)
        res = inside(p, self.outer)
        for h in self.holes:
            if res.any():
                lo, hi = h.min(axis=0), h.max(axis=0)
                cand = res & (p[:, 0] >= lo[0]) & (p[:, 0] <= hi[0]) & (p[:, 1] >= lo[1]) & (p[:, 1] <= hi[1])
                if cand.any():
                    idx = np.nonzero(cand)[0]
                    res[idx[inside(p[idx], h)]] = False
        return res

    def contains_fast(self, pts: np.ndarray) -> np.ndarray:
        """Like contains(), from a cached raster of the part (at most 2400 px on the long side): for points that are
        not right on the edge (hole interiors, material areas)."""
        if self._raster is None:
            lo = np.floor(self.outer.min(axis=0)) - 2
            hi = np.ceil(self.outer.max(axis=0)) + 2
            q = min(1.0, 2400.0 / float(max(hi - lo)))
            size = (int(math.ceil((hi[1] - lo[1]) * q)) + 1, int(math.ceil((hi[0] - lo[0]) * q)) + 1)
            self._raster = (self.mask(size, q, (lo[0], lo[1])), q, lo)
        m, q, lo = self._raster
        p = np.asarray(pts, np.float64).reshape(-1, 2)
        ij = np.floor((p - lo) * q + 0.5).astype(np.int64)
        ok = (ij[:, 0] >= 0) & (ij[:, 0] < m.shape[1]) & (ij[:, 1] >= 0) & (ij[:, 1] < m.shape[0])
        out = np.zeros(len(p), bool)
        out[ok] = m[ij[ok, 1], ij[ok, 0]] > 0
        return out

    def outer_with_normals(self, step: float = 0.5) -> tuple[np.ndarray, np.ndarray]:
        """Outline points every 'step' px and their outward unit normals."""
        pts = resample(self.outer, step)[0]
        t = np.roll(pts, -1, axis=0) - np.roll(pts, 1, axis=0)
        n = np.column_stack([t[:, 1], -t[:, 0]])
        ln = np.hypot(n[:, 0], n[:, 1])
        ln[ln == 0] = 1.0
        n /= ln[:, None]
        probe = pts[:: max(1, len(pts) // 40)] + n[:: max(1, len(pts) // 40)] * 1.5
        if inside(probe, self.outer).mean() > 0.5:
            n = -n
        return pts, n

    def edge_points(self, step: float = 0.5, holes: bool = True) -> np.ndarray:
        pts = [resample(self.outer, step)[0]]
        if holes:
            pts += [resample(h, step)[0] for h in self.holes]
        return np.vstack(pts)

    def mask(self, shape: tuple[int, int], scale: float = 1.0, offset: tuple[float, float] = (0.0, 0.0)) -> np.ndarray:
        """Rasterised part (255) at 'scale' of full-image px, shifted by -offset (full px)."""
        m = np.zeros(shape, np.uint8)
        off = np.array(offset, np.float64)

        def poly(p: np.ndarray) -> np.ndarray:
            return np.round(((p - off) * scale) * 16).astype(np.int32).reshape(-1, 1, 2)

        cv2.fillPoly(m, [poly(self.outer)], 255, cv2.LINE_8, 4)
        for h in self.holes:
            cv2.fillPoly(m, [poly(h)], 0, cv2.LINE_8, 4)
        return m


# ------------------------------------------------------------------------------------------------ helpers
def to_bgr(img: np.ndarray) -> np.ndarray:
    out = img
    if out.dtype == np.uint16:
        out = (out >> 8).astype(np.uint8)
    elif out.dtype != np.uint8:
        out = np.clip(out, 0, 255).astype(np.uint8)
    if out.ndim == 2:
        out = cv2.cvtColor(out, cv2.COLOR_GRAY2BGR)
    elif out.shape[2] == 4:
        out = cv2.cvtColor(out, cv2.COLOR_BGRA2BGR)
    elif out.shape[2] == 1:
        out = cv2.cvtColor(out[:, :, 0], cv2.COLOR_GRAY2BGR)
    return out


def _normals(p: np.ndarray) -> np.ndarray:
    t = np.roll(p, -2, axis=0) - np.roll(p, 2, axis=0)
    n = np.column_stack([t[:, 1], -t[:, 0]])
    ln = np.hypot(n[:, 0], n[:, 1])
    ln[ln == 0] = 1.0
    return n / ln[:, None]


def refine_edges(contour: np.ndarray, score: np.ndarray, thr: float, reach: float = 2.5,
                 step: float = 0.25) -> np.ndarray:
    """Move contour points (work px, pixel centres) along their normals to where score crosses thr (sub-pixel)."""
    p = np.asarray(contour, np.float64)
    if len(p) < 8:
        return p
    n = _normals(p)
    ts = np.arange(-reach, reach + 1e-9, step)
    xs = (p[:, 0][:, None] + n[:, 0][:, None] * ts[None, :]).astype(np.float32)
    ys = (p[:, 1][:, None] + n[:, 1][:, None] * ts[None, :]).astype(np.float32)
    vals = cv2.remap(score.astype(np.float32), xs, ys, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    # orient normals outward: score (part-ness) should fall along +n
    if float(np.median(vals[:, -1] - vals[:, 0])) > 0:
        n = -n
        vals = vals[:, ::-1]
    above = vals > thr
    change = above[:, :-1] != above[:, 1:]
    if not change.any():
        return p
    v0, v1 = vals[:, :-1], vals[:, 1:]
    den = np.where(np.abs(v1 - v0) > 1e-9, v1 - v0, 1.0)
    frac = np.clip((thr - v0) / den, 0.0, 1.0)
    tpos = ts[:-1][None, :] + frac * step
    cost = np.where(change, np.abs(tpos), np.inf)
    j = np.argmin(cost, axis=1)
    best = cost[np.arange(len(p)), j]
    shift = np.where(np.isfinite(best), tpos[np.arange(len(p)), j], 0.0)
    shift = np.clip(shift, -reach, reach)
    # light smoothing of the shifts (noise), not of the geometry
    k = np.array([1, 2, 3, 2, 1], np.float64)
    k /= k.sum()
    padded = np.concatenate([shift[-2:], shift, shift[:2]])
    shift = np.convolve(padded, k, mode="valid")
    return p + n * shift[:, None]


def _ring(mask: np.ndarray, width: int) -> np.ndarray:
    er = cv2.erode(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * width + 1, 2 * width + 1)),
                   borderType=cv2.BORDER_CONSTANT, borderValue=0)
    return (mask > 0) & (er == 0)


def _largest(mask: np.ndarray) -> np.ndarray:
    n, lab, st, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    if n <= 1:
        return np.zeros_like(mask)
    i = 1 + int(np.argmax(st[1:, cv2.CC_STAT_AREA]))
    return (lab == i).astype(np.uint8) * 255


# ------------------------------------------------------------------------------------------------ main entry
def segment_part(image: np.ndarray, region: list[list[float]] | np.ndarray | None = None, *,
                 max_side: int = 1400, min_hole_px: float = 12.0) -> PartShape:
    """The part inside 'region' (polygon, full-image px; None = whole picture)."""
    t0 = time.perf_counter()
    img = to_bgr(image)
    H, W = img.shape[:2]
    if region is not None and len(region) >= 3:
        reg = np.asarray(region, np.float64).reshape(-1, 2)
        lo = np.floor(reg.min(axis=0)).astype(int)
        hi = np.ceil(reg.max(axis=0)).astype(int)
        x0, y0 = max(0, lo[0]), max(0, lo[1])
        x1, y1 = min(W, hi[0] + 1), min(H, hi[1] + 1)
        if x1 - x0 < 16 or y1 - y0 < 16:
            raise SegmentError("The drawn area is too small or outside the picture.")
    else:
        reg = None
        x0, y0, x1, y1 = 0, 0, W, H
    crop = img[y0:y1, x0:x1]
    k = min(1.0, max_side / float(max(crop.shape[:2])))
    work = cv2.resize(crop, (max(8, round(crop.shape[1] * k)), max(8, round(crop.shape[0] * k))),
                      interpolation=cv2.INTER_AREA) if k < 1.0 else crop.copy()
    kx, ky = work.shape[1] / float(x1 - x0), work.shape[0] / float(y1 - y0)
    hh, ww = work.shape[:2]
    region_mask = np.zeros((hh, ww), np.uint8)
    if reg is not None:
        rp = (reg - [x0, y0]) * [kx, ky]
        cv2.fillPoly(region_mask, [np.round(rp * 16).astype(np.int32).reshape(-1, 1, 2)], 255, cv2.LINE_8, 4)
    else:
        region_mask[:] = 255
    ring_w = max(2, int(round(0.02 * max(hh, ww))))
    ring = _ring(region_mask, ring_w)
    if reg is None:
        ring = np.zeros((hh, ww), bool)
        ring[:ring_w, :] = ring[-ring_w:, :] = True
        ring[:, :ring_w] = ring[:, -ring_w:] = True
    lab = cv2.cvtColor(work, cv2.COLOR_BGR2LAB).astype(np.float32)
    lab = cv2.GaussianBlur(lab, (0, 0), 0.8)
    bg = lab[ring]
    if len(bg) < 20:
        raise SegmentError("Not enough background round the part to tell part from background.")
    med = np.median(bg, axis=0)
    mad = np.median(np.abs(bg - med), axis=0) * 1.4826
    spread = np.maximum(mad, np.array([4.0, 3.0, 3.0]))
    dist = np.sqrt((((lab - med) / spread) ** 2).sum(axis=2))
    inreg = region_mask > 0
    dvals = dist[inreg]
    cap = float(np.percentile(dvals, 99.5)) or 1.0
    d8 = np.clip(dist / cap * 255.0, 0, 255).astype(np.uint8)
    thr8, _ = cv2.threshold(d8[inreg].reshape(-1, 1), 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    thr = max(float(thr8) / 255.0 * cap, 3.0)
    fg = ((dist > thr) & inreg).astype(np.uint8) * 255
    fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    fg = _largest(fg)
    share = float((fg > 0).sum()) / max(1.0, float(inreg.sum()))
    touches = float((fg[ring] > 0).mean()) if ring.any() else 0.0
    method = "colour distance"
    score = dist
    if share < 0.03 or share > 0.95 or touches > 0.35:
        method = "grabcut"
        # GrabCut is slow: run it on at most GC_SIDE px, then bring the result back to the working size
        g = min(1.0, GC_SIDE / float(max(hh, ww)))
        gs = (max(8, round(ww * g)), max(8, round(hh * g)))
        small = cv2.resize(work, gs, interpolation=cv2.INTER_AREA) if g < 1.0 else work
        s_reg = cv2.resize(inreg.astype(np.uint8), gs, interpolation=cv2.INTER_NEAREST) > 0
        s_ring = cv2.resize(ring.astype(np.uint8), gs, interpolation=cv2.INTER_NEAREST) > 0
        gc = np.full((gs[1], gs[0]), cv2.GC_BGD, np.uint8)
        gc[s_reg] = cv2.GC_PR_FGD
        gc[s_ring] = cv2.GC_BGD
        cv2.setRNGSeed(11)
        try:
            cv2.grabCut(small, gc, None, np.zeros((1, 65)), np.zeros((1, 65)), 4, cv2.GC_INIT_WITH_MASK)
        except cv2.error as exc:
            raise SegmentError(f"The part could not be separated from the background ({exc}).") from exc
        sfg = (((gc == cv2.GC_FGD) | (gc == cv2.GC_PR_FGD)) & s_reg).astype(np.float32)
        prob = cv2.resize(sfg, (ww, hh), interpolation=cv2.INTER_LINEAR) if g < 1.0 else sfg
        score = cv2.GaussianBlur(prob, (0, 0), 1.0)
        thr = 0.5
        fg = ((score > thr) & inreg).astype(np.uint8) * 255
        fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        fg = _largest(fg)
        share = float((fg > 0).sum()) / max(1.0, float(inreg.sum()))
    if share < 0.01:
        raise SegmentError("No part found in the area: it looks like background only.",
                           "Draw the line round the part itself, or check the lighting.")
    contours, hier = cv2.findContours(fg, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    if not contours:
        raise SegmentError("No part outline found.")
    outer_i = max((i for i in range(len(contours)) if hier[0][i][3] == -1),
                  key=lambda i: cv2.contourArea(contours[i]))
    grey = cv2.cvtColor(work, cv2.COLOR_BGR2GRAY).astype(np.float32)
    if method == "colour distance":
        # sub-pixel edges on a LINEAR score (pixel values, not Lab): an anti-aliased edge pixel is a linear mix of
        # part and background, so half-way between the two levels is where the edge really is
        bgr = cv2.GaussianBlur(work.astype(np.float32), (0, 0), 0.7)
        bg_bgr = np.median(work[ring].astype(np.float32), axis=0)
        lin = np.sqrt(((bgr - bg_bgr) ** 2).sum(axis=2))
        core = cv2.erode(fg, np.ones((5, 5), np.uint8)) > 0
        level = float(np.median(lin[core])) if core.any() else float(np.median(lin[fg > 0]))
        if level > 6.0:
            score, thr = lin, 0.5 * level
    lap = np.abs(cv2.Laplacian(cv2.GaussianBlur(grey, (0, 0), 0.8), cv2.CV_32F))
    ring_lap = float(lap[ring].mean()) if ring.any() else 2.0
    ring_l = float(np.median(lab[:, :, 0][ring])) if ring.any() else 128.0
    t_soft, t_hard = max(8.0, 4.5 * ring_lap), max(12.0, 7.0 * ring_lap)
    to_full = np.array([1.0 / kx, 1.0 / ky])
    origin = np.array([x0, y0], np.float64)

    def full(c: np.ndarray) -> np.ndarray:
        return (c + 0.5) * to_full - 0.5 + origin

    outer = refine_edges(contours[outer_i].reshape(-1, 2).astype(np.float64), score, thr)
    holes: list[np.ndarray] = []
    markings: list[np.ndarray] = []
    min_area = max(min_hole_px * k * k, 6.0)
    for i in range(len(contours)):
        if hier[0][i][3] != outer_i:
            continue
        c = contours[i]
        a = cv2.contourArea(c)
        if a < min_area:
            continue
        hm = np.zeros((hh, ww), np.uint8)
        cv2.drawContours(hm, [c], -1, 255, -1)
        # texture is measured away from the opening's own edge (an edge is texture too)
        hm = cv2.erode(hm, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9)))
        sel = hm > 0
        # printed / bright areas (labels, stickers) are not through-holes: a hole shows the smooth background (often
        # in shadow), a label is at least as bright as the background and carries print (texture)
        textured = False
        if int(sel.sum()) >= 40:
            tex = float(lap[sel].mean())
            light = float(np.median(lab[:, :, 0][sel]))
            textured = (tex > t_soft and light >= ring_l - 15.0) or tex > t_hard
        ref = refine_edges(c.reshape(-1, 2).astype(np.float64), score, thr)
        (markings if textured else holes).append(full(ref))
    info = {"method": method, "threshold": round(float(thr), 3), "work_scale": round(k, 4),
            "part_share": round(share, 4), "markings_ignored": len(markings),
            "ms": round((time.perf_counter() - t0) * 1000.0, 1)}
    return PartShape(full(outer), holes, "segmentation", info, markings)


def from_partmap(pm: dict[str, Any]) -> PartShape | None:
    """The part shape the Inspect page's part map found: its outline and hole / slot features."""
    outline = pm.get("outline") if isinstance(pm, dict) else None
    if not outline or len(outline) < 3:
        return None
    outer = np.asarray(outline, np.float64).reshape(-1, 2)
    holes = []
    for f in pm.get("features") or []:
        if f.get("type") in ("hole", "slot") and f.get("polygon") and len(f["polygon"]) >= 3:
            holes.append(np.asarray(f["polygon"], np.float64).reshape(-1, 2))
    if polygon_area(outer) < 25:
        return None
    # dense outline for distance measurements
    outer = resample(outer, 1.0)[0] if len(outer) < 400 else outer
    holes = [resample(h, 1.0)[0] if len(h) < 100 else h for h in holes]
    return PartShape(outer, holes, "part map", {"method": "part map", "features": len(holes)})


def scale_hint(text: Any) -> float | None:
    try:
        v = float(text)
    except (TypeError, ValueError):
        return None
    return v if v > 0 and math.isfinite(v) else None
