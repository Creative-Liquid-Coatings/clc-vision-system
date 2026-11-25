"""Surface defects (2026-11-25, lane DEFECT): scratches, spots / contamination, dents and stains in one fast pass.

find_defects(image, mask=None, *, px_per_mm=None, sensitivity=0.5, kinds=(...)) -> list of defect dicts
(INSPECT-BRIEF contract): type, polygon, bbox [x, y, w, h], center [x, y], length_px, width_px, area_px,
length_mm (None without a scale), contrast (signed grey levels against the surrounding surface; dE a*b* for
stains), score 0..1. Extra keys: polarity ("light" | "dark" | "colour"), angle_deg (main axis; image x to the right,
y down), z (strength in noise units). Sorted by score, strongest first.

Classical and vectorised (OpenCV / numpy), about 150-250 ms for a 1080p region on the station PC:

1. Grey 0..255 (Mono8, Mono16, BGR8). The inspected area is the mask minus near-saturated pixels (a glossy
   highlight hides the surface), eroded by a margin so the part outline, label / code holes cut out of the mask
   and the region border never look like defects.
2. Illumination normalisation: background = a large mask-aware (normalised) blur, computed at low resolution;
   the image is divided by it and rescaled to the median background, so shading, vignetting and broad highlights
   vanish and contrasts become relative (a scratch counts the same on light and dark areas).
3. Noise units: every response is divided by its own robust noise level over the area and by a local texture
   factor (grainy areas need more contrast than smooth ones).
4. Scratches: Hessian line strength sigma^2 (|l1| - |l2|) (zero for round blobs and flat areas) at sigma 1 px
   (full resolution) and 1.6 / 2.8 px (half resolution), hysteresis, then collinear fragments are linked
   (texture hides a scratch for a few pixels). A candidate counts when its evidence (mean centre strength x
   sqrt(length / 2 sigma), i.e. integrated along the line) passes the threshold, it is at least the minimum length,
   and the averaged cross profile shows a line, not a step edge: centre against both sides >= the minimum
   contrast, the two sides alike; width = full width at half maximum of that profile (<= max width,
   length / width >= 3).
5. Spots / contamination: band-pass (blur 1.2 / 2 / 3.5 px minus a mask-aware local background) at half
   resolution; compact components (not line-like) above the threshold.
6. Dents: coarse band-pass at quarter resolution: smooth, low-contrast shading anomalies (under side light a
   light / dark pair) larger than spots; areas already reported as spot or scratch are not repeated.
7. Stains: local colour deviation (Lab a*, b* against the local background) on colour images, at quarter
   resolution; mono images have no stain detection (a grey stain shows as a spot or a dent).
Sensitivity 0..1 (default 0.5) moves the threshold from 10 (0) via 6.25 (0.5) to 2.5 (1) noise units and the
minimum contrast from 6.5 via 4 to 1.5 grey levels.

Speed (lane SPEED, 2026-11-25): the scratch search, the spot and dent maps and the stains do not depend on each
other, so they run side by side (OpenCV filters run outside the GIL); only the spot and dent selection waits for the
areas the scratches (and spots) took, as before. Every step computes exactly what it computed one after the other.
"""
from __future__ import annotations

import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Iterable

import cv2
import numpy as np

KINDS = ("scratch", "spot", "dent", "stain")
_MAX_DEFECTS = 200
_MAX_FRAGMENTS = 1200
_STEEP_MIN_AREA = 150      # px2: smallest blob whose rim steepness decides spot vs dent
_DEBUG: list | None = None      # tests / tuning: rejected scratch candidates with the stage


# ------------------------------------------------------------------------------------------------ helpers
def to_gray(image: np.ndarray) -> np.ndarray:
    """float32 grey on the 0..255 scale (uint16 frames are MSB-aligned full scale)."""
    img = np.asarray(image)
    if img.ndim == 3 and img.shape[2] == 1:
        img = img[:, :, 0]
    if img.ndim == 3 and img.shape[2] in (3, 4):
        if img.dtype == np.uint16:
            img = img.astype(np.float32) * np.float32(1.0 / 257.0)
        elif img.dtype != np.uint8:
            img = img.astype(np.float32)
        code = cv2.COLOR_BGR2GRAY if img.shape[2] == 3 else cv2.COLOR_BGRA2GRAY
        return cv2.cvtColor(np.ascontiguousarray(img), code).astype(np.float32)
    if img.ndim != 2:
        raise ValueError(f"unsupported image shape {img.shape}")
    if img.dtype == np.uint16:
        return img.astype(np.float32) * np.float32(1.0 / 257.0)
    return img.astype(np.float32)


def _down(img: np.ndarray, f: int) -> np.ndarray:
    if f == 1:
        return img
    h, w = img.shape[:2]
    return cv2.resize(img, (max(1, w // f), max(1, h // f)), interpolation=cv2.INTER_AREA)


def _up(img: np.ndarray, shape: tuple[int, int], nearest: bool = False) -> np.ndarray:
    h, w = shape
    if img.shape[:2] == (h, w):
        return img
    return cv2.resize(img, (w, h), interpolation=cv2.INTER_NEAREST if nearest else cv2.INTER_LINEAR)


def nblur(img: np.ndarray, weight: np.ndarray, sigma: float) -> np.ndarray:
    """Mask-aware (normalised) Gaussian blur: pixels outside the weight do not leak in. Computed at reduced
    resolution for large sigmas (the result is smooth anyway); returned at the input size."""
    f = max(1, int(sigma // 4))
    src = _down(img, f)
    wt = _down(weight.astype(np.float32, copy=False), f)
    s = sigma / f
    num = cv2.GaussianBlur(cv2.multiply(src, wt), (0, 0), s, borderType=cv2.BORDER_REFLECT)
    den = cv2.GaussianBlur(wt, (0, 0), s, borderType=cv2.BORDER_REFLECT)
    out = cv2.divide(num, cv2.max(den, 1e-4))
    if float(den.min()) < 1e-3:              # no weight nearby: fall back to the plain blur
        plain = cv2.GaussianBlur(src, (0, 0), s, borderType=cv2.BORDER_REFLECT)
        out = np.where(den < 1e-3, plain, out)
    return _up(out.astype(np.float32, copy=False), img.shape[:2])


def robust_sigma(values: np.ndarray) -> float:
    """1.4826 x median absolute deviation (around the median); 0 for an empty sample."""
    v = np.asarray(values, np.float32).ravel()
    if v.size == 0:
        return 0.0
    if v.size > 120_000:
        v = v[:: v.size // 120_000 + 1]
    med = float(np.median(v))
    return float(1.4826 * np.median(np.abs(v - med)))


def _sub(a: np.ndarray, valid: np.ndarray, step: int = 3) -> np.ndarray:
    """Values of a on a sparse grid inside valid (fast statistics without full-size boolean indexing)."""
    return a[::step, ::step][valid[::step, ::step]]


def _gauss_kernels(sigma: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    r = max(2, int(math.ceil(3.0 * sigma)))
    x = np.arange(-r, r + 1, dtype=np.float64)
    g = np.exp(-x * x / (2 * sigma * sigma))
    g /= g.sum()
    d1 = -x / (sigma * sigma) * g
    d2 = (x * x / sigma ** 4 - 1.0 / (sigma * sigma)) * g
    d2 -= d2.mean()                 # exact zero response to a constant
    return g.astype(np.float32), d1.astype(np.float32), d2.astype(np.float32)


def thresholds(sensitivity: float) -> tuple[float, float]:
    """(threshold in noise units, minimum contrast in grey levels) for a sensitivity 0..1."""
    s = min(1.0, max(0.0, float(sensitivity)))
    return 2.5 + 7.5 * (1.0 - s), 1.5 + 5.0 * (1.0 - s)


def _hysteresis(strong: np.ndarray, weak: np.ndarray, min_area: int = 1) -> tuple[np.ndarray, np.ndarray]:
    """Components of 'weak' containing a 'strong' pixel: (labels, stats); dropped labels get area 0."""
    n, labels, stats, _ = cv2.connectedComponentsWithStats(weak.view(np.uint8), connectivity=8)
    if n <= 1:
        return labels, stats[:0]
    keep = np.zeros(n, bool)
    keep[np.unique(labels[strong])] = True
    keep[0] = False
    keep &= stats[:, cv2.CC_STAT_AREA] >= min_area
    stats = stats.copy()
    stats[~keep, cv2.CC_STAT_AREA] = 0
    return labels, stats


def _components(labels: np.ndarray, stats: np.ndarray, limit: int = 2000):
    """(x0, y0, component mask in its box) for kept labels, largest first."""
    kept = np.nonzero(stats[:, cv2.CC_STAT_AREA])[0]
    kept = kept[np.argsort(-stats[kept, cv2.CC_STAT_AREA])][:limit]
    for lab in kept:
        x0, y0 = int(stats[lab, cv2.CC_STAT_LEFT]), int(stats[lab, cv2.CC_STAT_TOP])
        bw, bh = int(stats[lab, cv2.CC_STAT_WIDTH]), int(stats[lab, cv2.CC_STAT_HEIGHT])
        yield x0, y0, labels[y0:y0 + bh, x0:x0 + bw] == lab


def _axis(ys: np.ndarray, xs: np.ndarray) -> tuple[float, float, float]:
    """(length, width, angle_deg) of a pixel set: extents along / across its principal axis (pixel sizes included)."""
    if xs.size < 2:
        return 1.0, 1.0, 0.0
    x = xs.astype(np.float64) - xs.mean()
    y = ys.astype(np.float64) - ys.mean()
    cxx, cyy, cxy = float(np.dot(x, x)), float(np.dot(y, y)), float(np.dot(x, y))
    ang = 0.5 * math.atan2(2 * cxy, cxx - cyy)
    c, s = math.cos(ang), math.sin(ang)
    u = x * c + y * s
    v = y * c - x * s
    return float(u.max() - u.min() + 1.0), float(v.max() - v.min() + 1.0), math.degrees(ang)


def _polygon(comp: np.ndarray, x0: float, y0: float, f: int = 1) -> list[list[float]]:
    """Outer outline of a component (in a grid f times coarser than the image) in image px."""
    contours, _ = cv2.findContours(comp.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return []
    c = max(contours, key=lambda q: (cv2.contourArea(q), len(q))).reshape(-1, 2).astype(np.float64)
    if len(c) > 80:
        c = cv2.approxPolyDP(c.astype(np.float32), 1.0, True).reshape(-1, 2).astype(np.float64)
    if len(c) < 3:                 # one- or two-pixel-thin: outline its box
        lo, hi = c.min(axis=0) - 0.5, c.max(axis=0) + 0.5
        c = np.array([[lo[0], lo[1]], [hi[0], lo[1]], [hi[0], hi[1]], [lo[0], hi[1]]])
    pts = (c + np.array([x0, y0])) * f + (f - 1) / 2.0
    return [[round(float(x), 2), round(float(y), 2)] for x, y in pts]


def _record(kind: str, xs: np.ndarray, ys: np.ndarray, f: int, length: float, width: float, ang: float,
            contrast: float, zpk: float, k: float, polarity: str, px_per_mm: float | None,
            polygon: list[list[float]] | None = None) -> dict[str, Any]:
    """Defect dict from component pixels (xs, ys) given on a grid f times coarser than the image."""
    x0, y0 = int(xs.min()), int(ys.min())
    comp = np.zeros((int(ys.max()) - y0 + 1, int(xs.max()) - x0 + 1), np.uint8)
    comp[ys - y0, xs - x0] = 1
    cx, cy = float(xs.mean()) * f + (f - 1) / 2.0, float(ys.mean()) * f + (f - 1) / 2.0
    bw, bh = comp.shape[1] * f, comp.shape[0] * f
    return {
        "type": kind,
        "polygon": polygon or _polygon(comp, x0, y0, f),
        "bbox": [x0 * f, y0 * f, bw, bh],
        "center": [round(cx, 2), round(cy, 2)],
        "length_px": round(float(length), 2),
        "width_px": round(float(width), 2),
        "area_px": int(xs.size * f * f),
        "length_mm": round(float(length) / px_per_mm, 3) if px_per_mm else None,
        "contrast": round(float(contrast), 2),
        "score": round(float(min(1.0, max(0.0, 0.5 * zpk / k))), 3),
        "polarity": polarity,
        "angle_deg": round(float(ang), 1),
        "z": round(float(zpk), 2),
    }


# ------------------------------------------------------------------------------------------- the surface
class _Surface:
    """Shared maps of one find_defects call: flattened grey at full / half / quarter resolution, the inspected
    area, texture factor and noise levels (computed once, reused by every defect kind)."""

    def __init__(self, image: np.ndarray, mask: np.ndarray | None, margin: int) -> None:
        self.image = image
        gray = to_gray(image)
        self.shape = gray.shape
        h, w = gray.shape
        inside = np.ones((h, w), np.uint8) if mask is None else (np.asarray(mask) > 0).astype(np.uint8)
        if inside.shape != (h, w):
            raise ValueError(f"mask shape {inside.shape} does not match the image {(h, w)}")
        sat = cv2.compare(gray, 250.0, cv2.CMP_GE)          # glossy highlight: the surface is not visible there
        if cv2.countNonZero(sat):
            inside = cv2.bitwise_and(inside, cv2.bitwise_not(cv2.dilate(sat, np.ones((7, 7), np.uint8))) // 255)
        self.weight = inside.astype(np.float32)
        er = inside
        if margin > 0:
            er = cv2.erode(inside, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * margin + 1,) * 2),
                           borderType=cv2.BORDER_CONSTANT, borderValue=0)
        b = max(1, margin)
        er[:b, :] = 0
        er[h - b:, :] = 0
        er[:, :b] = 0
        er[:, w - b:] = 0
        self.valid = er.astype(bool)
        self.fh = 2 if min(h, w) >= 64 else 1         # half-resolution factor
        self.fq = 4 if min(h, w) >= 128 else self.fh   # quarter-resolution factor
        self.bg_sigma = float(max(24.0, min(64.0, min(h, w) / 12.0)))
        self.flat = gray
        if not self.valid.any():
            return
        bg = nblur(gray, self.weight, self.bg_sigma)
        ref = float(np.median(_sub(bg, self.valid)))
        self.ref = ref
        self.flat = cv2.divide(gray, cv2.max(bg, max(4.0, 0.05 * ref)), scale=ref)
        hp = cv2.subtract(self.flat, cv2.GaussianBlur(self.flat, (0, 0), 2.0))
        self.noise_hp = max(robust_sigma(_sub(hp, self.valid)), 0.05)
        hp2 = cv2.min(cv2.multiply(hp, hp), (4.0 * self.noise_hp) ** 2)
        vq = _down(self.valid.astype(np.float32), self.fq)
        local = nblur(_down(hp2, self.fq), vq, self.bg_sigma / self.fq)
        self.texture_q = np.clip(cv2.sqrt(cv2.max(local, 1e-6)) * np.float32(1.0 / self.noise_hp),
                                 0.75, 3.0).astype(np.float32)
        self._cache: dict[str, np.ndarray] = {}

    def at(self, name: str, f: int) -> np.ndarray:
        """flat / weight / valid / texture at resolution factor f (1, fh or fq), cached."""
        key = f"{name}{f}"
        if key not in self._cache:
            if name == "texture":
                h, w = self.shape
                out = self.texture_q if f == self.fq else _up(self.texture_q, (h // f, w // f))
            elif name == "valid":
                out = self.valid if f == 1 else cv2.resize(
                    self.valid.astype(np.uint8), (self.shape[1] // f, self.shape[0] // f),
                    interpolation=cv2.INTER_NEAREST).astype(bool)
            else:
                out = _down(getattr(self, name), f)
            self._cache[key] = out
        return self._cache[key]


# ---------------------------------------------------------------------------------------------- scratches
def _line_strength(img: np.ndarray, sigma: float) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """(line strength, Hessian trace: < 0 light line, > 0 dark line, hxx - hyy, 2 hxy) at one scale.

    strength = sigma^2 (|l1| - |l2|) for the Hessian eigenvalues |l1| >= |l2|, computed as sigma^2 min(|trace|,
    discriminant): zero for flat areas and round blobs, sigma^2 |l1| across a straight line. Step edges also respond
    (beside the edge): the cross-profile test removes them."""
    g, d1, d2 = _gauss_kernels(sigma)
    hxx = cv2.sepFilter2D(img, cv2.CV_32F, d2, g, borderType=cv2.BORDER_REFLECT)
    hyy = cv2.sepFilter2D(img, cv2.CV_32F, g, d2, borderType=cv2.BORDER_REFLECT)
    hxy = cv2.sepFilter2D(img, cv2.CV_32F, d1, d1, borderType=cv2.BORDER_REFLECT)
    tr = cv2.add(hxx, hyy)
    a, b = cv2.subtract(hxx, hyy), cv2.add(hxy, hxy)
    disc = cv2.magnitude(a, b)
    strength = cv2.min(cv2.absdiff(tr, np.zeros_like(tr)), disc)
    return cv2.multiply(strength, sigma * sigma), tr, a, b


def _znorm(strength: np.ndarray, valid: np.ndarray, texture: np.ndarray) -> np.ndarray:
    """Strength in noise units: (s - P50) / ((P99 - P50) / 2.33) / texture (an upper-tail scale: the response is
    one-sided)."""
    v = _sub(strength, valid, 3)
    if v.size == 0:
        return np.zeros_like(strength)
    p50, p99 = (float(x) for x in np.percentile(v, (50, 99)))
    s = max((p99 - p50) / 2.33, 1e-3)
    return cv2.divide(cv2.subtract(strength, p50), texture, scale=1.0 / s)


def _maxpool(a: np.ndarray, f: int, shape: tuple[int, int]) -> np.ndarray:
    """f x f max pooling onto 'shape' (rows, cols)."""
    if f == 1:
        return a
    d = cv2.dilate(a, np.ones((f, f), np.uint8), anchor=(0, 0))
    return d[: shape[0] * f: f, : shape[1] * f: f][: shape[0], : shape[1]]


def _link(e1: np.ndarray, e2: np.ndarray, ctr: np.ndarray, ang: np.ndarray, gap: float) -> list[list[int]]:
    """Groups of collinear fragments: an end of one within 'gap' of an end of the other, directions within
    20 deg, small lateral offset (KD-tree over the end points, so thousands of fragments stay cheap)."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    from scipy.spatial import cKDTree

    n = len(ang)
    if n == 0:
        return []
    ends = np.concatenate([e1, e2])
    pairs = cKDTree(ends).query_pairs(gap, output_type="ndarray")
    if pairs.size:
        i, j = pairs[:, 0] % n, pairs[:, 1] % n
        keep = i != j
        i, j = i[keep], j[keep]
        dang = np.abs((ang[i] - ang[j] + 90.0) % 180.0 - 90.0)
        off = ctr[j] - ctr[i]
        dist = np.hypot(off[:, 0], off[:, 1])
        ri, rj = np.radians(ang[i]), np.radians(ang[j])
        lat_i = np.abs(off[:, 0] * np.sin(ri) - off[:, 1] * np.cos(ri))
        lat_j = np.abs(off[:, 0] * np.sin(rj) - off[:, 1] * np.cos(rj))
        ok = (dang <= 20.0) & (np.maximum(lat_i, lat_j) <= 3.0 + 0.1 * dist)
        i, j = i[ok], j[ok]
    else:
        i = j = np.zeros(0, int)
    graph = coo_matrix((np.ones(i.size), (i, j)), shape=(n, n))
    _nc, comp = connected_components(graph, directed=False)
    order = np.argsort(comp, kind="stable")
    starts = np.flatnonzero(np.r_[True, comp[order][1:] != comp[order][:-1]])
    return [order[s:e].tolist() for s, e in zip(starts, np.r_[starts[1:], n])]


def _cross_profile(flat: np.ndarray, xs: np.ndarray, ys: np.ndarray, ang_deg: float, reach: float
                   ) -> tuple[np.ndarray, np.ndarray] | None:
    """Mean grey profile across a line through the points (each point re-centred on its own extreme within
    +/- 2 px), sampled every 0.5 px out to 'reach' px: (offsets, profile)."""
    h, w = flat.shape
    if xs.size == 0:
        return None
    if xs.size > 160:
        pick = np.linspace(0, xs.size - 1, 160).astype(int)
        xs, ys = xs[pick], ys[pick]
    a = math.radians(ang_deg)
    nx, ny = -math.sin(a), math.cos(a)
    t = np.arange(-reach - 2.0, reach + 2.01, 0.5, dtype=np.float32)
    mx = (xs[:, None] + t[None, :] * nx).astype(np.float32)
    my = (ys[:, None] + t[None, :] * ny).astype(np.float32)
    prof = cv2.remap(flat, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    return t, prof


def _nms(z: np.ndarray, vx: np.ndarray, vy: np.ndarray) -> np.ndarray:
    """True where z is a maximum across the local line direction. (vx, vy) is the double-angle line field, so
    (-vx, -vy) is the double angle of the cross direction; its quadrant picks one of 4 neighbour pairs."""
    ax, ay = -vx, -vy
    aax, aay = np.abs(ax), np.abs(ay)
    bins = ((ax >= aay), (ay > aax), (-ax >= aay), (-ay > aax))      # across 0, 45, 90, 135 deg
    p = np.pad(z, 1, mode="constant", constant_values=-np.inf)
    h, w = z.shape
    out = np.zeros((h, w), bool)
    for sel, (dx, dy) in zip(bins, ((1, 0), (1, 1), (0, 1), (-1, 1))):
        n1 = p[1 + dy:1 + dy + h, 1 + dx:1 + dx + w]
        n2 = p[1 - dy:1 - dy + h, 1 - dx:1 - dx + w]
        out |= sel & (z >= n1) & (z >= n2)
    return out


def _fragments(labels: np.ndarray, stats: np.ndarray, z: np.ndarray
               ) -> list[tuple[np.ndarray, np.ndarray, float, float]]:
    """Elongated components as (xs, ys, length, angle_deg), from moments computed for all labels at once
    (bincount), the most line-like (mean z x sqrt(length)) first, at most _MAX_FRAGMENTS."""
    n = stats.shape[0]
    kept = stats[:, cv2.CC_STAT_AREA] > 0
    ys, xs = np.nonzero(labels)
    lab = labels[ys, xs]
    sel = kept[lab]
    ys, xs, lab = ys[sel], xs[sel], lab[sel]
    if lab.size == 0:
        return []
    xf, yf = xs.astype(np.float64), ys.astype(np.float64)
    cnt = np.maximum(np.bincount(lab, minlength=n).astype(np.float64), 1.0)
    mx, my = np.bincount(lab, xf, n) / cnt, np.bincount(lab, yf, n) / cnt
    cxx = np.bincount(lab, xf * xf, n) / cnt - mx * mx
    cyy = np.bincount(lab, yf * yf, n) / cnt - my * my
    cxy = np.bincount(lab, xf * yf, n) / cnt - mx * my
    half_tr, root = 0.5 * (cxx + cyy), np.sqrt(np.maximum(0.25 * (cxx - cyy) ** 2 + cxy * cxy, 0.0))
    length = np.sqrt(12.0 * np.maximum(half_tr + root, 0.0)) + 1.0
    width = np.sqrt(12.0 * np.maximum(half_tr - root, 0.0)) + 1.0
    angle = np.degrees(0.5 * np.arctan2(2.0 * cxy, cxx - cyy))
    zsum = np.bincount(lab, z[ys, xs].astype(np.float64), n)
    good = kept & (cnt >= 3) & (length >= 3.0) & (length >= 2.5 * width)
    ids = np.nonzero(good)[0]
    if ids.size == 0:
        return []
    prio = zsum[ids] / cnt[ids] * np.sqrt(length[ids])
    ids = ids[np.argsort(-prio)][:_MAX_FRAGMENTS]
    pick = np.zeros(n, bool)
    pick[ids] = True
    m = pick[lab]
    xs, ys, lab = xs[m], ys[m], lab[m]
    order = np.argsort(lab, kind="stable")
    xs, ys, lab = xs[order], ys[order], lab[order]
    starts = np.flatnonzero(np.r_[True, lab[1:] != lab[:-1]])
    ends = np.r_[starts[1:], lab.size]
    return [(xs[s:e], ys[s:e], float(length[lab[s]]), float(angle[lab[s]])) for s, e in zip(starts, ends)]


def _scratches(sf: _Surface, k: float, cmin: float, min_len: float, max_width: float,
               px_per_mm: float | None) -> list[dict[str, Any]]:
    fh = sf.fh
    h, w = sf.shape
    hs = (h // fh, w // fh)
    zs: list[np.ndarray] = []
    hess: list[tuple[np.ndarray, np.ndarray, np.ndarray]] = []     # (trace, hxx - hyy, 2 hxy) on the half grid
    sigmas: list[float] = []
    # thinnest lines at full resolution, pooled onto the half grid; wider ones on the half image
    flat_h, valid_h, tex_h = sf.at("flat", fh), sf.at("valid", fh), sf.at("texture", fh)

    def scale(sigma_full: float) -> tuple[np.ndarray, tuple[np.ndarray, ...], float]:
        if sigma_full == 1.0:
            s_full, tr_full, a_full, b_full = _line_strength(sf.flat, 1.0)
            z_full = _znorm(s_full, sf.valid, sf.at("texture", 1))
            return (_maxpool(z_full, fh, hs),
                    tuple(m[: hs[0] * fh: fh, : hs[1] * fh: fh] for m in (tr_full, a_full, b_full)), 1.0)
        st, tr, a, b = _line_strength(flat_h, sigma_full / fh)
        return _znorm(st, valid_h, tex_h), (tr, a, b), sigma_full

    # the scales are independent: computed side by side (lane SPEED), collected in the same order
    for z_s, hess_s, sigma_s in pmap(scale, (1.0, *((1.6, 2.8) if fh == 2 else (1.6, 2.5)))):
        zs.append(z_s)
        hess.append(hess_s)
        sigmas.append(sigma_s)
    best = zs[0].copy()
    for z in zs[1:]:
        cv2.max(best, z, dst=best)
    best[~valid_h] = 0.0
    # line direction field (double-angle vectors, sign-corrected so light and dark lines agree), from the
    # half-resolution 1.6 px scale, lightly smoothed: v = -sign(trace) (hxx - hyy, 2 hxy) points at 2 x direction
    tr_o, a_o, b_o = hess[1]
    sg = np.where(tr_o > 0, np.float32(-1.0), np.float32(1.0))
    vx = cv2.GaussianBlur(cv2.multiply(a_o, sg), (0, 0), 1.0)
    vy = cv2.GaussianBlur(cv2.multiply(b_o, sg), (0, 0), 1.0)
    # centre lines only (non-maximum suppression across the local line direction): a scratch must not merge
    # with the texture blobs beside it
    ridge = _nms(best, vx, vy)
    weak = (best >= 0.22 * k) & ridge
    labels, stats = _hysteresis((best >= 0.45 * k) & ridge, weak, 3)
    if not stats.size:
        return []
    # elongated fragments (the texture hides a scratch for a few pixels here and there)
    frags = _fragments(labels, stats, best)
    if not frags:
        return []
    ctr = np.array([[f_[0].mean(), f_[1].mean()] for f_ in frags])
    ang = np.array([f_[3] for f_ in frags])
    half_len = np.array([f_[2] / 2.0 for f_ in frags])
    dirs = np.stack([np.cos(np.radians(ang)), np.sin(np.radians(ang))], axis=1)
    e1, e2 = ctr - dirs * half_len[:, None], ctr + dirs * half_len[:, None]
    gap = max(5.0, 0.4 * min_len / fh)
    out: list[dict[str, Any]] = []
    sig_arr = np.asarray(sigmas)
    for group in _link(e1, e2, ctr, ang, gap):
        xs = np.concatenate([frags[i][0] for i in group])
        ys = np.concatenate([frags[i][1] for i in group])
        length_h, _w, a_deg = _axis(ys, xs) if len(group) > 1 else (frags[group[0]][2], 0.0, frags[group[0]][3])
        length = length_h * fh
        info: dict[str, Any] = {"c": [round(float(xs.mean()) * fh, 1), round(float(ys.mean()) * fh, 1)],
                                "L": round(length, 1)}

        def reject(stage: str) -> None:
            if _DEBUG is not None:
                _DEBUG.append({"stage": stage, **info})

        if length < min_len:
            reject("length")
            continue
        zc = best[ys, xs]
        n_center = max(3, min(zc.size, int(round(length_h))))
        top = np.argpartition(zc, zc.size - n_center)[zc.size - n_center:]      # ~ one pixel per unit length
        tx, ty = xs[top], ys[top]
        per_scale = np.stack([z[ty, tx] for z in zs])
        arg = np.argmax(per_scale, axis=0)
        sig = float(np.median(sig_arr[arg]))
        evidence = float(zc[top].mean()) * math.sqrt(length / (2.0 * sig))
        info["ev"] = round(evidence, 2)
        if evidence < 1.6 * k:
            reject("evidence")
            continue
        cols = np.arange(arg.size)
        tr_top = np.stack([hs_[0][ty, tx] for hs_ in hess])[arg, cols]
        dark = float(np.median(tr_top)) > 0
        # orientation coherence: the local line direction must follow the candidate's axis (1 = all along it)
        u = math.radians(2.0 * a_deg)
        vxt, vyt = vx[ty, tx], vy[ty, tx]
        coherence = float((vxt * math.cos(u) + vyt * math.sin(u)).sum() / max(float(np.hypot(vxt, vyt).sum()), 1e-9))
        info["coh"] = round(coherence, 3)
        if coherence < 0.5 or evidence * coherence < 1.6 * k:
            reject("coherence")
            continue
        sgn = -1.0 if dark else 1.0
        reach = 2.0 * sig + 4.0
        prof = _cross_profile(sf.flat, tx * fh + (fh - 1) / 2.0, ty * fh + (fh - 1) / 2.0, a_deg, reach)
        if prof is None:
            reject("profile")
            continue
        t, p = prof
        centre = np.abs(t) <= 2.0
        # re-centre every sample on its own extreme (the half grid is coarse), then average
        pk = np.argmax(p[:, centre] * sgn, axis=1) + int(np.argmax(centre))
        shift = pk - int(np.argmin(np.abs(t)))
        idx = np.clip(np.arange(t.size)[None, :] + shift[:, None], 0, t.size - 1)
        mean_p = np.take_along_axis(p, idx, axis=1).mean(axis=0) * sgn
        side = (np.abs(t) >= reach - 1.5) & (np.abs(t) <= reach)
        left, right = float(mean_p[side & (t < 0)].mean()), float(mean_p[side & (t > 0)].mean())
        base = 0.5 * (left + right)
        line_c = float(mean_p[np.abs(t) <= 1.0].max()) - base
        info.update(lc=round(line_c, 2), step=round(abs(left - right), 2))
        if line_c < cmin or abs(left - right) > 0.75 * line_c:
            reject("contrast/step")
            continue                                      # too faint, or one side of a step edge
        above = (mean_p - base) >= 0.5 * line_c
        c0 = int(np.argmin(np.abs(t)))
        lo = c0
        while lo > 0 and above[lo - 1]:
            lo -= 1
        hi = c0
        while hi < t.size - 1 and above[hi + 1]:
            hi += 1
        width = max(1.0, (hi - lo + 1) * 0.5)
        info["w"] = width
        if width > max_width or length / width < 3.0:
            reject("width")
            continue
        reject("ACCEPT")
        # outline: the centre line grown to the measured width (at least 1 px either side on the half grid)
        x0, y0 = int(xs.min()) - 4, int(ys.min()) - 4
        chain = np.zeros((int(ys.max()) - y0 + 5, int(xs.max()) - x0 + 5), np.uint8)
        chain[ys - y0, xs - x0] = 1
        r = max(1, int(round(width / 2.0 / fh)))
        chain = cv2.dilate(chain, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1,) * 2))
        gy, gx = np.nonzero(chain)
        rec = _record("scratch", gx + x0, gy + y0, fh, length, width, a_deg, sgn * line_c,
                      evidence * coherence / 1.6, k, "dark" if dark else "light", px_per_mm)
        rec["area_px"] = int(round(length * width))
        out.append(rec)
    return out


# ---------------------------------------------------------------------------------------- spots / dents
def _blobs(z: np.ndarray, valid: np.ndarray, k: float, min_area: int, join: int = 0
           ) -> tuple[np.ndarray, np.ndarray]:
    """Hysteresis components of |z| (strong k, weak 0.55 k) inside valid; join > 0 bridges gaps of that many px
    (a dent's light and dark halves become one defect)."""
    za = cv2.absdiff(z, np.zeros_like(z))
    za[~valid] = 0.0
    weak = za >= 0.55 * k
    if join:
        weak = cv2.dilate(weak.view(np.uint8), np.ones((2 * join + 1,) * 2, np.uint8)).view(bool) & valid
    return _hysteresis(za >= k, weak, min_area)


def _core(xs: np.ndarray, ys: np.ndarray, d: np.ndarray) -> tuple[np.ndarray, np.ndarray, float]:
    """Pixels of a component at or above half its own peak (same sign): the visible extent of a blob, not the
    soft halo the noise threshold reaches on very smooth surfaces. Returns (xs, ys, signed peak)."""
    dv = d[ys, xs]
    peak = float(dv[np.argmax(np.abs(dv))])
    keep = dv * np.sign(peak) >= 0.5 * abs(peak)
    return xs[keep], ys[keep], peak


def _covered(taken: np.ndarray, xs: np.ndarray, ys: np.ndarray) -> float:
    return float(taken[ys, xs].mean()) if xs.size else 0.0


def _spot_maps(sf: _Surface, k: float, min_area: int) -> tuple[Any, ...]:
    """The maps _spots selects from; they do not depend on the scratches found (computed beside them)."""
    fh = sf.fh
    flat_h, valid_h, tex_h, w_h = sf.at("flat", fh), sf.at("valid", fh), sf.at("texture", fh), sf.at("weight", fh)
    lbg = nblur(flat_h, w_h, 12.0 / fh)
    zbest = None
    d_scales: list[np.ndarray] = []
    z_scales: list[np.ndarray] = []
    for s_full in (1.2, 2.0, 3.5):
        d = cv2.subtract(cv2.GaussianBlur(flat_h, (0, 0), s_full / fh), lbg)
        noise = max(robust_sigma(_sub(d, valid_h, 2)), 0.05)
        z = cv2.divide(d, tex_h, scale=1.0 / noise)
        d_scales.append(d)
        z_scales.append(z)
        if zbest is None:
            zbest = z
        else:
            zbest = np.where(np.abs(z) > np.abs(zbest), z, zbest)
    labels, stats = _blobs(zbest, valid_h, k, max(2, int(round(min_area / (fh * fh)))))
    # edge steepness (grey per full-res px): spots have sharp rims, dents and shading are smooth
    sm = cv2.GaussianBlur(flat_h, (0, 0), 1.5 / fh)
    grad = cv2.magnitude(cv2.Sobel(sm, cv2.CV_32F, 1, 0, ksize=3), cv2.Sobel(sm, cv2.CV_32F, 0, 1, ksize=3))
    grad *= np.float32(1.0 / (8.0 * fh))
    return zbest, d_scales, z_scales, labels, stats, grad


def _spots(sf: _Surface, k: float, cmin: float, min_area: int, taken_h: np.ndarray, min_len: float,
           px_per_mm: float | None, maps: tuple[Any, ...] | None = None) -> list[dict[str, Any]]:
    """Band-pass at half resolution (blur 1.2 / 2 / 3.5 px minus the local background), each in its own noise
    units; compact components (not line-like). maps: _spot_maps(sf, k, min_area) when already computed."""
    fh = sf.fh
    zbest, d_scales, z_scales, labels, stats, grad = maps if maps is not None else _spot_maps(sf, k, min_area)
    out: list[dict[str, Any]] = []
    for x0, y0, comp in _components(labels, stats):
        ys, xs = np.nonzero(comp)
        xs, ys = xs + x0, ys + y0
        # extent from one scale (the one strongest at the peak): a mixed-scale map has no clean half maximum
        zc = np.abs(zbest[ys, xs])
        ipk = int(np.argmax(zc))
        s_pk = int(np.argmax([abs(float(zz[ys[ipk], xs[ipk]])) for zz in z_scales]))
        xs, ys, contrast = _core(xs, ys, d_scales[s_pk])
        if xs.size * fh * fh < min_area or _covered(taken_h, xs, ys) > 0.2:
            continue
        length, width, ang = _axis(ys, xs)
        length, width = length * fh, width * fh
        if length / max(width, 1.0) >= 3.0 and length >= 0.5 * min_len:
            continue                                     # line-like: a (short) scratch, not a spot
        if abs(contrast) < cmin:
            continue
        # only blobs large against the gradient blur (1.5 px) and the half grid have a reliable rim steepness:
        # synthetic spots up to r 7 px cover <= ~132 px2, smooth dents misread as spots >= ~360 px2
        if xs.size * fh * fh >= _STEEP_MIN_AREA:
            cx0, cy0 = int(xs.min()) - 1, int(ys.min()) - 1
            core = np.zeros((int(ys.max()) - cy0 + 2, int(xs.max()) - cx0 + 2), np.uint8)
            core[ys - cy0, xs - cx0] = 1
            rim = cv2.dilate(core, np.ones((3, 3), np.uint8)) - cv2.erode(core, np.ones((3, 3), np.uint8))
            ry, rx = np.nonzero(rim)
            ry, rx = ry + cy0 - y0, rx + cx0 - x0
            rim_g = grad[np.clip(ry + y0, 0, grad.shape[0] - 1), np.clip(rx + x0, 0, grad.shape[1] - 1)]
            steep = float(np.percentile(rim_g, 90))
            if _DEBUG is not None:
                _DEBUG.append({"stage": "spot-steep", "c": [float(xs.mean() * fh), float(ys.mean() * fh)],
                               "ratio": round(steep / max(abs(contrast), 1e-6), 3), "area": int(xs.size * fh * fh)})
            if steep < 0.22 * abs(contrast):                # synthetic spots >= 0.26, dents <= 0.18
                continue                                 # smooth: shading or a dent, not a spot
        zpk = float(np.abs(zbest[ys, xs]).max())
        out.append(_record("spot", xs, ys, fh, length, width, ang, contrast, zpk, k,
                           "light" if contrast > 0 else "dark", px_per_mm))
    return out


def _dent_maps(sf: _Surface, k: float, min_area: int) -> tuple[Any, ...] | None:
    """The maps _dents selects from (None: nowhere to look); independent of the scratches and spots found."""
    fq = sf.fq
    small, vq, wq, tq = sf.at("flat", fq), sf.at("valid", fq), sf.at("weight", fq), sf.at("texture", fq)
    if not vq.any():
        return None
    sc = max(2.0, sf.bg_sigma / fq / 2.0)
    d = cv2.subtract(cv2.GaussianBlur(small, (0, 0), 4.0 / fq), nblur(small, wq, sc))
    noise = max(robust_sigma(_sub(d, vq, 1)), 0.05)
    # the coarse background bends near the area edge (and the picture border): judge dents only where it is
    # at least one coarse radius inside
    rad = int(math.ceil(sc))
    vq = cv2.erode(vq.view(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * rad + 1,) * 2),
                   borderType=cv2.BORDER_CONSTANT, borderValue=0).view(bool)
    if not vq.any():
        return None
    z = cv2.divide(d, tq, scale=1.0 / noise)
    labels, stats = _blobs(z, vq, k, max(3, int(round(min_area / (fq * fq)))), join=1)
    return d, z, labels, stats


def _dents(sf: _Surface, k: float, cmin: float, taken_q: np.ndarray, min_area: int,
           px_per_mm: float | None, maps: Any = False) -> list[dict[str, Any]]:
    """maps: _dent_maps(sf, k, min_area) when already computed."""
    fq = sf.fq
    if maps is False:
        maps = _dent_maps(sf, k, min_area)
    if maps is None:
        return []
    d, z, labels, stats = maps
    out: list[dict[str, Any]] = []
    for x0, y0, comp in _components(labels, stats):
        ys, xs = np.nonzero(comp)
        xs, ys = xs + x0, ys + y0
        dv = d[ys, xs]
        contrast = float(dv[np.argmax(np.abs(dv))])
        # extent: both halves of a light / dark pair at or above half the peak magnitude
        keep = np.abs(dv) >= 0.5 * abs(contrast)
        xs, ys = xs[keep], ys[keep]
        if abs(contrast) < cmin or _covered(taken_q, xs, ys) > 0.15:
            continue
        zpk = float(np.abs(z[ys, xs]).max())
        length, width, ang = _axis(ys, xs)
        out.append(_record("dent", xs, ys, fq, length * fq, width * fq, ang, contrast, zpk, k,
                           "light" if contrast > 0 else "dark", px_per_mm))
    return out


def _stains(sf: _Surface, k: float, cmin: float, min_area: int, px_per_mm: float | None) -> list[dict[str, Any]]:
    img = np.asarray(sf.image)
    if img.ndim != 3 or img.shape[2] != 3 or img.dtype != np.uint8:
        return []
    h, w = sf.shape
    f = sf.fq if min(h, w) >= 400 else sf.fh
    small = _down(img, f).astype(np.float32) * np.float32(1.0 / 255.0)
    lab = cv2.cvtColor(small, cv2.COLOR_BGR2Lab)
    wsm, vsm = sf.at("weight", f), sf.at("valid", f)
    if not vsm.any():
        return []
    lum_ok = lab[:, :, 0] > 12.0          # the chroma of near-black pixels is noise
    dvs = []
    for c in (1, 2):
        ch = cv2.GaussianBlur(np.ascontiguousarray(lab[:, :, c]), (0, 0), max(0.6, 3.0 / f))
        dvs.append(cv2.subtract(ch, nblur(ch, wsm, sf.bg_sigma / f)))
    dev = cv2.magnitude(dvs[0], dvs[1])
    noise = max(robust_sigma(np.concatenate([_sub(dvs[0], vsm, 1), _sub(dvs[1], vsm, 1)])), 0.05)
    z = dev * np.float32(1.0 / noise)
    cabs = max(2.0, 0.75 * cmin)                  # Lab units (dE a*b*)
    labels, stats = _blobs(z, vsm & lum_ok & (dev >= 0.55 * cabs), k, max(3, int(round(min_area / (f * f)))))
    out: list[dict[str, Any]] = []
    for x0, y0, comp in _components(labels, stats):
        ys, xs = np.nonzero(comp)
        xs, ys = xs + x0, ys + y0
        de = float(dev[ys, xs].max())
        if de < cabs:
            continue
        zpk = float(z[ys, xs].max())
        length, width, ang = _axis(ys, xs)
        out.append(_record("stain", xs, ys, f, length * f, width * f, ang, de, zpk, k, "colour", px_per_mm))
    return out


# ------------------------------------------------------------------------------------------------- entry
def find_defects(image: np.ndarray, mask: np.ndarray | None = None, *, px_per_mm: float | None = None,
                 sensitivity: float = 0.5, kinds: Iterable[str] = KINDS, min_length_px: float | None = None,
                 max_width_px: float | None = None, min_area_px: float | None = None, margin_px: int | None = None,
                 timings: dict[str, float] | None = None) -> list[dict[str, Any]]:
    """Scratches, spots / contamination, dents and stains on a surface (see the module text).

    image: BGR8, Mono8 or Mono16. mask: inspect where > 0 (same height and width; label / code areas and
    everything off the part set to 0); None = the whole picture. px_per_mm: scale for length_mm and the
    defaults below (None = pixels only). Optional tuning (keyword only): min_length_px (scratch, default
    max(20 px, 1.5 mm)), max_width_px (scratch, default max(8 px, 0.6 mm)), min_area_px (spot; stains 3x, dents
    10x; default max(12 px, 0.05 mm2)), margin_px (mask erosion, default 8). timings: filled with ms per step.
    """
    t0 = time.perf_counter()
    wanted = {str(k_) for k_ in kinds}
    unknown = wanted - set(KINDS)
    if unknown:
        raise ValueError(f"unknown defect kind(s) {sorted(unknown)}; allowed: {list(KINDS)}")
    if px_per_mm is not None and not (math.isfinite(px_per_mm) and px_per_mm > 0):
        px_per_mm = None
    ppm = px_per_mm or 0.0
    min_len = float(min_length_px) if min_length_px else max(20.0, 1.5 * ppm)
    max_w = float(max_width_px) if max_width_px else max(8.0, 0.6 * ppm)
    min_area = int(round(min_area_px)) if min_area_px else int(max(12.0, 0.05 * ppm * ppm))
    margin = max(0, int(margin_px)) if margin_px is not None else 8
    k, cmin = thresholds(sensitivity)
    sf = _Surface(image, mask, margin)
    if sf.valid.any():
        cmin *= min(1.0, max(0.35, sf.ref / 128.0))    # dark surfaces: contrasts are smaller in grey levels
    found: list[dict[str, Any]] = []
    tm: dict[str, float] = {}
    if sf.valid.any():
        h, w = sf.shape
        img = np.asarray(image)
        colour = img.ndim == 3 and img.shape[2] == 3 and img.dtype == np.uint8
        need: list[tuple[str, int]] = []           # the shared maps the steps read, made once up front
        if wanted & {"scratch", "spot", "dent"}:
            need += [("texture", 1), ("flat", sf.fh), ("valid", sf.fh), ("texture", sf.fh)]
        if wanted & {"spot", "dent"}:
            need += [("weight", sf.fh)]
        if "dent" in wanted:
            need += [("flat", sf.fq), ("valid", sf.fq), ("weight", sf.fq), ("texture", sf.fq)]
        if "stain" in wanted and colour:
            fs = sf.fq if min(h, w) >= 400 else sf.fh
            need += [("weight", fs), ("valid", fs)]
        pmap(lambda nf: sf.at(*nf), list(dict.fromkeys(need)))
    tm["prepare"] = (time.perf_counter() - t0) * 1000.0
    if sf.valid.any():
        h, w = sf.shape
        taken = np.zeros((h, w), np.uint8)
        jobs: dict[str, Callable[[], Any]] = {}
        if wanted & {"scratch", "spot", "dent"}:
            jobs["scratch"] = lambda: _scratches(sf, k, cmin, min_len, max_w, px_per_mm)
        if wanted & {"spot", "dent"}:
            jobs["spot"] = lambda: _spot_maps(sf, k, min_area)
        if "dent" in wanted:
            jobs["dent"] = lambda: _dent_maps(sf, k, 10 * min_area)
        if "stain" in wanted:
            jobs["stain"] = lambda: _stains(sf, k, cmin, 3 * min_area, px_per_mm)
        got = _run_jobs(jobs, tm)

        def paint(recs: list[dict[str, Any]], grow: int) -> None:
            for r in recs:
                pts = np.round(np.asarray(r["polygon"], np.float64)).astype(np.int32)
                if len(pts) >= 3:
                    cv2.fillPoly(taken, [pts], 1)
                    cv2.polylines(taken, [pts], True, 1, 1 + 2 * grow)

        t = time.perf_counter()
        if "scratch" in got:
            scratches = got["scratch"]
            paint(scratches, 3)
            if "scratch" in wanted:
                found += scratches
        if "spot" in got:
            spots = _spots(sf, k, cmin, min_area, _maxpool(taken, sf.fh, (h // sf.fh, w // sf.fh)).astype(bool),
                           min_len, px_per_mm, got["spot"])
            paint(spots, 2)
            if "spot" in wanted:
                found += spots
        if "dent" in got:
            found += _dents(sf, k, 0.5 * cmin, _maxpool(taken, sf.fq, (h // sf.fq, w // sf.fq)).astype(bool),
                            10 * min_area, px_per_mm, got["dent"])
        if "stain" in got:
            found += got["stain"]
        tm["select"] = (time.perf_counter() - t) * 1000.0
    found.sort(key=lambda r: (-r["score"], -r["area_px"]))
    tm["total"] = (time.perf_counter() - t0) * 1000.0
    if timings is not None:
        timings.update({key: round(v, 2) for key, v in tm.items()})
    return found[:_MAX_DEFECTS]


_THREADS = 4
_POOL: ThreadPoolExecutor | None = None
_POOL_LOCK = threading.Lock()


def pmap(fn: Callable[[Any], Any], items: Iterable[Any]) -> list[Any]:
    """tools.parallel.pmap, imported late: clcvision.tools imports this module (surface tools)."""
    from ..tools.parallel import pmap as _pmap
    return _pmap(fn, items)


def _run_jobs(jobs: dict[str, Callable[[], Any]], tm: dict[str, float]) -> dict[str, Any]:
    """Runs the independent steps side by side; results by name, ms per step into tm. An exception is raised for
    the first step (in jobs order) that failed, as the one-after-the-other order would have raised it."""
    def timed(fn: Callable[[], Any]) -> tuple[Any, float, BaseException | None]:
        t = time.perf_counter()
        try:
            return fn(), (time.perf_counter() - t) * 1000.0, None
        except Exception as exc:  # noqa: BLE001 - re-raised below in the step order
            return None, (time.perf_counter() - t) * 1000.0, exc

    global _POOL
    if len(jobs) < 2 or _THREADS <= 1:
        done = {name: timed(fn) for name, fn in jobs.items()}
    else:
        with _POOL_LOCK:
            if _POOL is None:
                _POOL = ThreadPoolExecutor(max_workers=_THREADS, thread_name_prefix="clcv-defects")
            pool = _POOL
        futures = {name: pool.submit(timed, fn) for name, fn in jobs.items()}
        done = {name: f.result() for name, f in futures.items()}
    out: dict[str, Any] = {}
    for name, (res, ms, exc) in done.items():
        if exc is not None:
            raise exc
        out[name] = res
        tm[name] = ms
    return out


def summarize(defects: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts per type and the biggest defect of each type (for reports and the part map summary)."""
    out: dict[str, Any] = {"count": len(defects), "by_type": {}}
    for d in defects:
        t = out["by_type"].setdefault(d["type"], {"count": 0, "longest_px": 0.0, "largest_area_px": 0})
        t["count"] += 1
        t["longest_px"] = max(t["longest_px"], d["length_px"])
        t["largest_area_px"] = max(t["largest_area_px"], d["area_px"])
    return out
