"""Stitching helpers shared by panoramas and scour mosaics (2026-11-25, lane PTZ).

Every tile is a pinhole picture taken at a known pose. It is placed into an equirectangular grid by remapping every
grid pixel through the camera model (geometry.view_maps_into_grid), so perspective is exact. Pose errors (backlash,
rounding, a slightly wrong model) are measured between overlapping neighbours with phase correlation and solved as one
least-squares problem (each tile gets a small pan/tilt correction, the model's own placement is a weak prior), then the
tiles are blended with feathered weights (each pixel mostly from the tile whose centre is nearest).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np

from .geometry import Grid, View, footprint, view_maps_into_grid

MIN_OVERLAP_PX = 24
MIN_RESPONSE = 0.06


def gray32(img: np.ndarray) -> np.ndarray:
    if img.ndim == 3:
        img = cv2.cvtColor(img[..., :3] if img.shape[2] == 4 else img, cv2.COLOR_BGR2GRAY)
    if img.dtype == np.uint16:
        return img.astype(np.float32) / 257.0
    return img.astype(np.float32)


def phase_shift(a: np.ndarray, b: np.ndarray, max_side: int = 640) -> tuple[float, float, float]:
    """(dx, dy, response): content at (x, y) in a appears at (x + dx, y + dy) in b. Same-size inputs."""
    ga, gb = gray32(a), gray32(b)
    h, w = ga.shape[:2]
    h2, w2 = h - h % 2, w - w % 2           # odd sizes bias cv2.phaseCorrelate by half a pixel
    if (h2, w2) != (h, w):
        ga, gb, h, w = ga[:h2, :w2], gb[:h2, :w2], h2, w2
    f = 1.0
    if max(h, w) > max_side:
        f = max_side / float(max(h, w))
        size = (max(8, int(round(w * f / 2)) * 2), max(8, int(round(h * f / 2)) * 2))
        ga = cv2.resize(ga, size, interpolation=cv2.INTER_AREA)
        gb = cv2.resize(gb, size, interpolation=cv2.INTER_AREA)
        fx, fy = size[0] / w, size[1] / h
    else:
        fx = fy = 1.0
    hh, ww = ga.shape[:2]
    if min(hh, ww) >= 64:        # phase correlation whitens the spectrum: keep pixel noise from dominating it
        ga = cv2.GaussianBlur(ga, (0, 0), 1.0)
        gb = cv2.GaussianBlur(gb, (0, 0), 1.0)
    win = cv2.createHanningWindow((ww, hh), cv2.CV_32F)
    ga = ga - float(ga.mean())
    gb = gb - float(gb.mean())
    (dx, dy), resp = cv2.phaseCorrelate(ga, gb, win)
    return float(dx) / fx, float(dy) / fy, float(resp)


def feather(width: int, height: int, power: float = 1.5) -> np.ndarray:
    """Blend weight of a tile: 1 at the centre, falling to ~0 at the border."""
    x = np.arange(width, dtype=np.float32)
    y = np.arange(height, dtype=np.float32)
    dx = np.minimum(x + 1.0, width - x) / (width / 2.0)
    dy = np.minimum(y + 1.0, height - y) / (height / 2.0)
    w = np.minimum(dx[None, :], dy[:, None])
    return np.clip(w, 1e-3, 1.0) ** power


@dataclass
class Tile:
    """One captured picture with its (corrected) view."""
    index: int
    image: np.ndarray
    view: View
    meta: dict[str, Any] = field(default_factory=dict)
    box: tuple[int, int, int, int] | None = None
    offset: tuple[float, float] = (0.0, 0.0)      # grid px correction found by registration

    def corrected(self, grid: Grid) -> View:
        ox, oy = self.offset
        v = self.view
        return View(v.width, v.height, v.f, v.pan - ox / grid.ppd, v.tilt + oy / grid.ppd)


def warp(tile_img: np.ndarray, view: View, grid: Grid, box: tuple[int, int, int, int],
         weight: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
    """A tile resampled onto the grid region box; returns (image, weight) with weight 0 outside the tile."""
    x0, y0, w, h = box
    mx, my = view_maps_into_grid(view, grid, x0, y0, w, h)
    img = cv2.remap(tile_img, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    if weight is None:
        weight = feather(view.width, view.height)
    ww = cv2.remap(weight, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    return img, ww


def intersect(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> tuple[int, int, int, int] | None:
    x0, y0 = max(a[0], b[0]), max(a[1], b[1])
    x1, y1 = min(a[0] + a[2], b[0] + b[2]), min(a[1] + a[3], b[1] + b[3])
    if x1 - x0 < MIN_OVERLAP_PX or y1 - y0 < MIN_OVERLAP_PX:
        return None
    return x0, y0, x1 - x0, y1 - y0


def measure_pair(ti: Tile, tj: Tile, grid: Grid, max_side: int = 512) -> tuple[float, float, float] | None:
    """Offset of tile j's placement relative to tile i in their overlap (grid px), with the correlation response."""
    if ti.box is None or tj.box is None:
        return None
    ov = intersect(ti.box, tj.box)
    if ov is None:
        return None
    a, wa = warp(ti.image, ti.view, grid, ov)
    b, wb = warp(tj.image, tj.view, grid, ov)
    both = (wa > 0.02) & (wb > 0.02)
    ys, xs = np.nonzero(both)
    if len(xs) < MIN_OVERLAP_PX * MIN_OVERLAP_PX:
        return None
    x0, x1, y0, y1 = xs.min(), xs.max() + 1, ys.min(), ys.max() + 1
    if x1 - x0 < MIN_OVERLAP_PX or y1 - y0 < MIN_OVERLAP_PX:
        return None
    sub = both[y0:y1, x0:x1]
    if sub.mean() < 0.6:                     # mostly empty corner overlap: unreliable
        return None
    ca, cb = a[y0:y1, x0:x1], b[y0:y1, x0:x1]
    dx, dy, resp = phase_shift(ca, cb, max_side)
    limit = 0.25 * min(x1 - x0, y1 - y0)
    if resp < MIN_RESPONSE or abs(dx) > limit or abs(dy) > limit:
        return None
    return dx, dy, resp


def solve_offsets(n: int, pairs: list[tuple[int, int, float, float, float]],
                  prior_weight: float = 0.05) -> np.ndarray:
    """Per-tile (ox, oy) minimising sum w (o_j - o_i - d)^2 + prior_weight * |o|^2 (model placement as weak prior)."""
    if n == 0:
        return np.zeros((0, 2))
    rows = len(pairs) + n
    a = np.zeros((rows, n))
    bx = np.zeros(rows)
    by = np.zeros(rows)
    for k, (i, j, dx, dy, w) in enumerate(pairs):
        s = math.sqrt(max(w, 1e-6))
        a[k, j] += s
        a[k, i] -= s
        bx[k], by[k] = s * dx, s * dy
    s = math.sqrt(prior_weight)
    for i in range(n):
        a[len(pairs) + i, i] = s
    ox = np.linalg.lstsq(a, bx, rcond=None)[0]
    oy = np.linalg.lstsq(a, by, rcond=None)[0]
    return np.stack([ox, oy], axis=1)


def neighbours(tiles: list[Tile]) -> list[tuple[int, int]]:
    out = []
    for i in range(len(tiles)):
        for j in range(i + 1, len(tiles)):
            if tiles[i].box and tiles[j].box and intersect(tiles[i].box, tiles[j].box):
                out.append((i, j))
    return out


def register(tiles: list[Tile], grid: Grid, *, max_side: int = 512, check=None) -> dict[str, Any]:
    """Measure every overlapping pair and set each tile's offset; returns statistics."""
    pairs: list[tuple[int, int, float, float, float]] = []
    measured = 0
    for i, j in neighbours(tiles):
        if check:
            check()
        m = measure_pair(tiles[i], tiles[j], grid, max_side)
        measured += 1
        if m is not None:
            pairs.append((i, j, m[0], m[1], max(m[2], 0.05)))
    offs = solve_offsets(len(tiles), pairs)
    resid = []
    for i, j, dx, dy, _ in pairs:
        resid.append(math.hypot(offs[j, 0] - offs[i, 0] - dx, offs[j, 1] - offs[i, 1] - dy))
    for t, o in zip(tiles, offs):
        t.offset = (float(o[0]), float(o[1]))
    return {"pairs_measured": measured, "pairs_used": len(pairs),
            "max_correction_px": round(float(np.max(np.hypot(offs[:, 0], offs[:, 1]))) if len(offs) else 0.0, 2),
            "residual_px": round(float(np.max(resid)) if resid else 0.0, 2),
            "pairs": [[i, j, round(dx, 2), round(dy, 2)] for i, j, dx, dy, _ in pairs]}


class Accumulator:
    """Weighted sum of warped tiles on a grid (float32), then normalised to the picture."""

    def __init__(self, grid: Grid, channels: int) -> None:
        self.grid = grid
        self.channels = channels
        shape = (grid.height, grid.width) + ((channels,) if channels > 1 else ())
        self.acc = np.zeros(shape, np.float32)
        self.wsum = np.zeros((grid.height, grid.width), np.float32)

    def add(self, img: np.ndarray, view: View, weight: np.ndarray | None = None) -> tuple[int, int, int, int] | None:
        box = footprint(view, self.grid)
        if box is None:
            return None
        x0, y0, w, h = box
        wi, ww = warp(img.astype(np.float32), view, self.grid, box, weight)
        if self.channels > 1 and wi.ndim == 2:
            wi = wi[..., None]
        self.acc[y0:y0 + h, x0:x0 + w] += wi * (ww[..., None] if self.channels > 1 else ww)
        self.wsum[y0:y0 + h, x0:x0 + w] += ww
        return box

    def image(self, background: int = 0, dtype: Any = np.uint8) -> np.ndarray:
        w = self.wsum[..., None] if self.channels > 1 else self.wsum
        with np.errstate(invalid="ignore", divide="ignore"):
            out = np.where(w > 1e-6, self.acc / np.maximum(w, 1e-6), float(background))
        hi = 65535 if dtype == np.uint16 else 255
        return np.clip(np.rint(out), 0, hi).astype(dtype)

    def covered(self) -> np.ndarray:
        return self.wsum > 1e-4
