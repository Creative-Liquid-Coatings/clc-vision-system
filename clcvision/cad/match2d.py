"""Fast 2D location of a CAD outline in an image (run-time half of locate.cad).

Why this design: the original station (Neo) solved a full 3D pose from mounting holes or a 420-view outline search
on every frame and needed 2-40 s. On a station the part is presented in a nest, so its view of the drawing is fixed
and only position, rotation in the image plane and a little scale change. Teach therefore registers the drawing in
3D once (clcvision/cad/register.py) and stores the projected outline; at run time this module finds that outline
with a shape-based matcher of the kind used by commercial vision libraries:

* image gradients from the colour channel with the strongest edge (a grey part on brown wood can have little
  luminance contrast but a large chroma step);
* polarity-free orientation agreement: each outline point scores cos(2 * angle between its normal and the image
  gradient), weighted by a saturating edge strength. Doubling the angle makes the score linear in the doubled-angle
  field (A, B), so the exhaustive coarse search is one FFT correlation per (angle, scale) and the result does not
  care whether the part is darker or lighter than what is behind it;
* coarse-to-fine: exhaustive search on a pyramid level where the part is ~60 px across, then local hill-climbing
  down to half resolution;
* verification on the final level: edge support (share of the outline lying on an aligned edge, the original's
  0.80 rule) and boundary contrast (share of the outline where the colour just inside differs from just outside -
  the original's defence against cabinet doors, which are full of straight edges).
"""
from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import cv2
import numpy as np

try:                                   # scipy.fft runs batched transforms on several cores
    from scipy import fft as _fft
    _WORKERS: dict = {"workers": -1}
except ImportError:                    # pragma: no cover - scipy is a station dependency
    _fft = np.fft                      # type: ignore[assignment]
    _WORKERS = {}

COARSE_RADIUS_PX = 30.0
# Lane STABLE (2026-11-25): multi-start fine search and a taught-pose prior. Program No.102 (dark part on a dark
# cabinet) has two optima of the outline fit about 5 deg / 4 % apart; the coarse grid (7 angles x 3 scales on a 1/16
# picture) gave them near-equal coarse scores (0.5777 vs 0.5776), so ~3 grey levels of noise decided which basin the
# single hill-climb started in. Now every candidate configuration near the top is refined, the refined poses are
# grouped, and the best group wins by the verified rank - in a fixed order, so the same picture always gives the same
# pose and noise cannot switch basins unless the two fits really score the same.
MULTI_STARTS = 4            # extra coarse configurations refined per leading drawing (besides the position peaks)
LEAD_SHARE = 0.6            # a drawing gets the extra starts when its coarse score is >= this share of the best
SAME_POSE_DEG = 1.0         # two refined poses closer than this (and SAME_POSE_SCALE, SAME_POSE_PX) are one pose
SAME_POSE_SCALE = 0.01
SAME_POSE_PX = 0.04         # x radius of the outline (at least 3 px)
PRIOR_DEG = 2.0             # a pose this close to the taught pose (and PRIOR_SCALE / PRIOR_PX) "is" the taught pose
PRIOR_SCALE = 0.02
PRIOR_PX = 0.05
PRIOR_MARGIN = 0.02         # the taught pose is kept while its fit (alignment) is at most this much below the best


@dataclass(frozen=True)
class OutlineModel:
    """A taught outline: points relative to the fixture origin (master-image px) with outward unit normals."""
    key: str
    part_number: str
    hand: str
    points: np.ndarray        # (N, 2) px, relative to ref
    normals: np.ndarray       # (N, 2) outward unit normals
    radius: float             # max |point|

    def at(self, level_scale: float, step: float = 1.5, cap: int = 700) -> tuple[np.ndarray, np.ndarray]:
        """Points (scaled) and normals resampled so neighbouring points are about 'step' px apart at that scale."""
        n = len(self.points)
        perimeter = float(np.sum(np.linalg.norm(np.diff(self.points, axis=0, append=self.points[:1]), axis=1)))
        want = int(min(cap, max(24, perimeter * level_scale / step)))
        idx = np.linspace(0, n, want, endpoint=False).astype(int)
        return self.points[idx] * level_scale, self.normals[idx]


def resample_closed(polygon: np.ndarray, step: float) -> np.ndarray:
    p = np.asarray(polygon, np.float64).reshape(-1, 2)
    closed = np.vstack([p, p[:1]])
    seg = np.linalg.norm(np.diff(closed, axis=0), axis=1)
    cum = np.r_[0.0, np.cumsum(seg)]
    total = float(cum[-1])
    if total <= 0:
        raise ValueError("outline has no length")
    s = np.arange(0.0, total, step)
    x = np.interp(s, cum, closed[:, 0])
    y = np.interp(s, cum, closed[:, 1])
    return np.stack([x, y], axis=1)


def build_outline_model(key: str, part_number: str, hand: str, polygon: np.ndarray, ref: Sequence[float],
                        step: float = 2.0) -> OutlineModel:
    """Outline model from a polygon in master-image px; 'ref' is the fixture origin (outline centroid)."""
    poly = np.asarray(polygon, np.float64).reshape(-1, 2)
    if len(poly) < 8:
        raise ValueError("outline needs at least 8 points")
    pts = resample_closed(poly, step)
    tangent = np.roll(pts, -2, axis=0) - np.roll(pts, 2, axis=0)
    tangent /= np.maximum(np.linalg.norm(tangent, axis=1, keepdims=True), 1e-9)
    normals = np.stack([tangent[:, 1], -tangent[:, 0]], axis=1)
    contour = poly.astype(np.float32).reshape(-1, 1, 2)
    probe = pts[:: max(1, len(pts) // 50)] + 3.0 * normals[:: max(1, len(pts) // 50)]
    inside = sum(cv2.pointPolygonTest(contour, (float(x), float(y)), False) > 0 for x, y in probe)
    if inside > len(probe) / 2:
        normals = -normals
    rel = pts - np.asarray(ref, np.float64)
    return OutlineModel(key, part_number, hand, rel, normals, float(np.linalg.norm(rel, axis=1).max()))


def polygon_centroid(poly: np.ndarray) -> np.ndarray:
    m = cv2.moments(np.asarray(poly, np.float32).reshape(-1, 1, 2))
    if abs(m["m00"]) < 1e-9:
        return np.asarray(poly, np.float64).mean(axis=0)
    return np.array([m["m10"] / m["m00"], m["m01"] / m["m00"]])


class Features:
    """Per-pyramid-level doubled-angle gradient fields and a blurred Lab image, computed on demand."""

    def __init__(self, image: np.ndarray, min_contrast: float = 8.0) -> None:
        img = image
        if img.ndim == 3 and img.shape[2] == 1:
            img = img[:, :, 0]
        if img.dtype == np.uint16:
            img = (img.astype(np.float32) / 257.0 + 0.5).astype(np.uint8)
        self.image = img
        self.color = img.ndim == 3
        self.height, self.width = img.shape[:2]
        self.k2 = float((4.0 * min_contrast) ** 2)
        self._levels: dict[int, tuple[np.ndarray, np.ndarray]] = {}
        self._blurred: dict[int, tuple[np.ndarray, np.ndarray]] = {}
        self._lab: dict[int, np.ndarray] = {}
        self._small: dict[int, np.ndarray] = {}

    def small(self, level: int) -> np.ndarray:
        if level not in self._small:
            if level == 0:
                self._small[0] = self.image
            else:
                src = self.small(level - 1)
                self._small[level] = cv2.resize(src, ((src.shape[1] + 1) // 2, (src.shape[0] + 1) // 2),
                                                interpolation=cv2.INTER_AREA)
        return self._small[level]

    def fields(self, level: int) -> tuple[np.ndarray, np.ndarray]:
        if level not in self._levels:
            img = cv2.GaussianBlur(self.small(level), (0, 0), 0.8).astype(np.float32)
            gx = cv2.Sobel(img, cv2.CV_32F, 1, 0, ksize=3)
            gy = cv2.Sobel(img, cv2.CV_32F, 0, 1, ksize=3)
            if self.color:
                mag = gx * gx + gy * gy
                pick = np.argmax(mag, axis=2)[..., None]
                gx = np.take_along_axis(gx, pick, axis=2)[..., 0]
                gy = np.take_along_axis(gy, pick, axis=2)[..., 0]
            m2 = gx * gx + gy * gy
            w = m2 / (m2 + self.k2)
            inv = w / np.maximum(m2, 1e-6)
            a = (gx * gx - gy * gy) * inv
            b = 2.0 * gx * gy * inv
            self._levels[level] = (a, b)
        return self._levels[level]

    def blurred(self, level: int) -> tuple[np.ndarray, np.ndarray]:
        if level not in self._blurred:
            a, b = self.fields(level)
            self._blurred[level] = (cv2.GaussianBlur(a, (0, 0), 1.0), cv2.GaussianBlur(b, (0, 0), 1.0))
        return self._blurred[level]

    def complex_blurred(self, level: int) -> np.ndarray:
        a, b = self.blurred(level)
        z = np.empty(a.shape, np.complex64)
        z.real, z.imag = a, b
        return z

    def lab(self, level: int) -> np.ndarray:
        if level not in self._lab:
            img = self.small(level)
            if not self.color:
                img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
            self._lab[level] = cv2.cvtColor(cv2.GaussianBlur(img, (0, 0), 1.2), cv2.COLOR_BGR2LAB).astype(np.float32)
        return self._lab[level]


def _sample(field: np.ndarray, pts: np.ndarray) -> np.ndarray:
    """Bilinear samples of a float32 2D (or HxWx3) field at (K, N, 2) or (N, 2) points; 0 outside the image.
    cv2.remap does the interpolation in C (about 20x faster than the same arithmetic in numpy)."""
    p = np.asarray(pts, np.float32)
    shape = p.shape[:-1]
    flat = p.reshape(1, -1, 2) if p.ndim == 2 else p.reshape(p.shape[0], -1, 2)
    if flat.shape[1] > 32000 or flat.shape[0] > 32000:
        return _sample_np(field, pts)
    v = cv2.remap(field, flat[..., 0], flat[..., 1], cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    return v.reshape(shape + field.shape[2:]).astype(np.float64)


def _sample_np(field: np.ndarray, pts: np.ndarray) -> np.ndarray:
    h, w = field.shape[:2]
    x, y = pts[..., 0], pts[..., 1]
    ok = (x >= 0) & (y >= 0) & (x <= w - 1.001) & (y <= h - 1.001)
    xc = np.clip(x, 0, w - 1.001)
    yc = np.clip(y, 0, h - 1.001)
    x0 = xc.astype(np.int32)
    y0 = yc.astype(np.int32)
    fx = xc - x0
    fy = yc - y0
    if field.ndim == 3:
        fx, fy, ok_ = fx[..., None], fy[..., None], ok[..., None]
    else:
        ok_ = ok
    v = (field[y0, x0] * (1 - fx) * (1 - fy) + field[y0, x0 + 1] * fx * (1 - fy)
         + field[y0 + 1, x0] * (1 - fx) * fy + field[y0 + 1, x0 + 1] * fx * fy)
    return np.where(ok_, v, 0.0)


def _doubled(normals: np.ndarray, theta: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """cos / sin of twice the rotated normal angle, for thetas (K,) and normals (N, 2): (K, N) each."""
    phi = np.arctan2(normals[:, 1], normals[:, 0])[None, :] + np.asarray(theta, np.float64).reshape(-1, 1)
    return np.cos(2 * phi), np.sin(2 * phi)


def _transform(points: np.ndarray, theta: np.ndarray, scale: np.ndarray, tx: np.ndarray, ty: np.ndarray) -> np.ndarray:
    c, s = np.cos(theta)[:, None], np.sin(theta)[:, None]
    k = np.asarray(scale, np.float64)[:, None]
    x = k * (c * points[None, :, 0] - s * points[None, :, 1]) + np.asarray(tx)[:, None]
    y = k * (s * points[None, :, 0] + c * points[None, :, 1]) + np.asarray(ty)[:, None]
    return np.stack([x, y], axis=-1)


def score_batch(field: tuple[np.ndarray, np.ndarray], points: np.ndarray, normals: np.ndarray,
                cfg: np.ndarray) -> np.ndarray:
    """Mean orientation agreement for configurations cfg (K, 4) = (theta, scale, tx, ty) at one level."""
    q = _transform(points, cfg[:, 0], cfg[:, 1], cfg[:, 2], cfg[:, 3])
    c2, s2 = _doubled(normals, cfg[:, 0])
    return np.mean(_sample(field[0], q) * c2 + _sample(field[1], q) * s2, axis=1)


@dataclass
class Candidate:
    model: int
    theta: float
    scale: float
    x: float           # full-resolution px of the fixture origin
    y: float
    coarse: float = 0.0
    alignment: float = 0.0
    support: float = 0.0
    contrast: float = 0.0
    visible: float = 1.0
    extra: bool = False          # an extra start (multi-start), not a position peak of the coarse search
    pose_margin: float | None = None      # alignment of this pose minus the best other distinct pose (None: no other)
    alt: Candidate | None = None          # the best other distinct pose of the same drawing
    pose_from: str = ""                   # "best" or "taught pose" (kept by the prior)
    poses: int = 1                        # distinct poses found for this drawing
    groups: list[Candidate] | None = None  # every distinct pose found (multi-start), best first

    @property
    def rank(self) -> float:
        # a sliver of outline at the image border can fit anything: rank falls off below 60 % visible
        return (0.6 * self.support + 0.4 * self.contrast) * min(1.0, self.visible / 0.6)


def _coarse(feat: Features, models: Sequence[OutlineModel], level: int, box: tuple[float, float, float, float],
            thetas: np.ndarray, scales: np.ndarray, keep: int, starts: int = 0) -> list[Candidate]:
    """Exhaustive (angle, scale, position) search by FFT correlation on one pyramid level. Returns per drawing the
    best position peaks (up to keep, at least 0.35 x radius apart) and then up to 'starts' further configurations
    in coarse-score order (extra=True: other angle / scale near the top, for the multi-start fine search)."""
    z = feat.complex_blurred(level)
    f = 0.5 ** level
    h, w = z.shape
    bx0, by0, bx1, by1 = (math.floor(box[0] * f), math.floor(box[1] * f),
                          math.ceil(box[2] * f), math.ceil(box[3] * f))
    bx0, by0 = max(0, bx0), max(0, by0)
    bx1, by1 = min(w, max(bx0 + 1, bx1)), min(h, max(by0 + 1, by1))
    out: list[Candidate] = []
    for mi, model in enumerate(models):
        r = model.radius * f * float(scales.max()) + 2
        wx0, wy0 = int(max(0, bx0 - r)), int(max(0, by0 - r))
        wx1, wy1 = int(min(w, bx1 + r)), int(min(h, by1 + r))
        win = z[wy0:wy1, wx0:wx1]
        pad = math.ceil(r) + 1
        shape = (_fft.next_fast_len(win.shape[0] + pad) if hasattr(_fft, "next_fast_len") else win.shape[0] + pad,
                 _fft.next_fast_len(win.shape[1] + pad) if hasattr(_fft, "next_fast_len") else win.shape[1] + pad)
        big = np.zeros(shape, np.complex64)
        big[: win.shape[0], : win.shape[1]] = win
        fz = _fft.fft2(big, **_WORKERS)
        pts, nrm = model.at(f, step=1.2, cap=400)
        cfgs = [(t, s) for s in scales for t in thetas]
        best: list[tuple[float, float, float, float, float]] = []
        # valid reference positions inside the window coordinates
        vx0, vy0, vx1, vy1 = bx0 - wx0, by0 - wy0, bx1 - wx0, by1 - wy0
        for start in range(0, len(cfgs), 48):
            chunk = cfgs[start:start + 48]
            th = np.array([c[0] for c in chunk])
            sc = np.array([c[1] for c in chunk])
            q = _transform(pts, th, sc, np.zeros(len(chunk)), np.zeros(len(chunk)))      # (K, N, 2)
            c2, s2 = _doubled(nrm, th)
            wv = (c2 + 1j * s2).astype(np.complex64) / len(pts)
            kern = np.zeros((len(chunk),) + shape, np.complex64)
            qx, qy = q[..., 0], q[..., 1]
            x0 = np.floor(qx).astype(np.int64)
            y0 = np.floor(qy).astype(np.int64)
            fx, fy = qx - x0, qy - y0
            kidx = np.arange(len(chunk))[:, None]
            flat = kern.reshape(len(chunk), -1)
            for dx, dy, wt in ((0, 0, (1 - fx) * (1 - fy)), (1, 0, fx * (1 - fy)), (0, 1, (1 - fx) * fy),
                               (1, 1, fx * fy)):
                lin = ((y0 + dy) % shape[0]) * shape[1] + ((x0 + dx) % shape[1])
                np.add.at(flat, (np.broadcast_to(kidx, lin.shape), lin), wv * wt)
            fk = _fft.fft2(kern, axes=(1, 2), **_WORKERS)
            corr = _fft.ifft2(fz[None] * np.conj(fk), axes=(1, 2), **_WORKERS).real
            valid = corr[:, vy0:vy1, vx0:vx1]
            flatv = valid.reshape(len(chunk), -1)
            arg = np.argmax(flatv, axis=1)
            for k in range(len(chunk)):
                yy, xx = divmod(int(arg[k]), valid.shape[2])
                best.append((float(flatv[k, arg[k]]), float(th[k]), float(sc[k]),
                             (xx + vx0 + wx0) / f, (yy + vy0 + wy0) / f))
        best.sort(key=lambda b: -b[0])
        kept: list[tuple[float, float, float, float, float]] = []
        for b in best:
            if all(math.hypot(b[3] - k[3], b[4] - k[4]) > 0.35 * model.radius for k in kept):
                kept.append(b)
            if len(kept) >= keep:
                break
        out += [Candidate(mi, b[1], b[2], b[3], b[4], coarse=b[0]) for b in kept]
        if starts > 0:
            more = [b for b in best if not any(b is k for k in kept)][:starts]
            out += [Candidate(mi, b[1], b[2], b[3], b[4], coarse=b[0], extra=True) for b in more]
    return out


def _bounds(window: SearchWindow | None) -> tuple[np.ndarray, np.ndarray]:
    """Lower / upper limits of (theta rad, scale, x, y full-res px) the search may report: the coarse search's own
    range. A full turn (angle_range_deg >= 180) leaves the angle free."""
    lo = np.array([-np.inf, -np.inf, -np.inf, -np.inf])
    hi = -lo
    if window is None:
        return lo, hi
    if window.angle_range_deg < 180.0:
        lo[0] = math.radians(window.angle_center_deg - max(0.0, window.angle_range_deg))
        hi[0] = math.radians(window.angle_center_deg + max(0.0, window.angle_range_deg))
    lo[1], hi[1] = float(window.scale_lo), float(window.scale_hi)
    lo[2], lo[3], hi[2], hi[3] = (float(v) for v in window.box)
    return lo, hi


def _refine(feat: Features, model: OutlineModel, cand: Candidate, levels: Sequence[int],
            window: SearchWindow | None = None) -> Candidate:
    """Hill-climb (x, y, angle, scale) on each level, coarse to fine; positions in full-res px.

    Lane CADFIX (2026-11-25): the climb stays inside the search window the coarse search used (angle range, scale
    range, position box). Before, it could walk out of it: on program No.102's teach picture the scale went from the
    window's 0.90-0.97 to 1.002 (a neighbouring fit of the drawing on the part plus the filter edge) while every run
    picture stayed at 0.933, so the outline limits were taught at a pose the run never finds again. Inside the
    window the same picture gives the same pose whichever search found it first."""
    th, sc, x, y = cand.theta, cand.scale, cand.x, cand.y
    # pattern search: centre, +-1 step per parameter and the four position diagonals (13 configurations per move)
    grid = np.vstack([np.zeros(4), np.eye(4), -np.eye(4),
                      [[0, 0, 1, 1], [0, 0, 1, -1], [0, 0, -1, 1], [0, 0, -1, -1]]])
    lo_full, hi_full = _bounds(window)
    value = cand.coarse
    for level in levels:
        f = 0.5 ** level
        lvl = np.array([1.0, 1.0, f, f])
        lo, hi = lo_full * lvl, hi_full * lvl
        field = feat.fields(level) if level == levels[-1] else feat.blurred(level)
        pts, nrm = model.at(f, step=1.5, cap=500 if level == levels[-1] else 300)
        rad = max(8.0, model.radius * f * sc)
        steps = np.array([1.0 / rad, 1.0 / rad, 1.0, 1.0])      # theta (rad), scale, x, y (level px)
        cur = np.clip(np.array([th, sc, x * f, y * f]), lo, hi)
        for _halving in range(3):
            for _it in range(20):
                cfg = np.clip(cur[None, :] + grid * steps[None, :], lo, hi)
                vals = score_batch(field, pts, nrm, cfg)
                i = int(np.argmax(vals))
                value = float(vals[i])
                # a move clipped onto the limit can equal the centre: that is no move (stop, as at a maximum)
                if np.all(grid[i] == 0) or np.array_equal(cfg[i], cur):
                    break
                cur = cfg[i]
            steps = steps * 0.5
        th, sc, x, y = float(cur[0]), float(cur[1]), float(cur[2] / f), float(cur[3] / f)
    return Candidate(cand.model, th, sc, x, y, coarse=cand.coarse, alignment=value)


def _verify(feat: Features, model: OutlineModel, cand: Candidate, level: int) -> Candidate:
    """Edge support and boundary contrast of the outline at the candidate pose (on 'level')."""
    f = 0.5 ** level
    a, b = feat.fields(level)
    pts, nrm = model.at(f, step=1.5, cap=900)
    c, s = math.cos(cand.theta), math.sin(cand.theta)
    rot = np.array([[c, -s], [s, c]])
    q = (pts * cand.scale) @ rot.T + np.array([cand.x * f, cand.y * f])
    n = nrm @ rot.T
    h, w = a.shape
    inside = (q[:, 0] >= 2) & (q[:, 1] >= 2) & (q[:, 0] <= w - 3) & (q[:, 1] <= h - 3)
    c2, s2 = _doubled(nrm, np.array([cand.theta]))
    best = np.full(len(q), -1.0)
    for o in (-2.0, -1.0, 0.0, 1.0, 2.0):
        qq = q + o * n
        v = _sample(a, qq) * c2[0] + _sample(b, qq) * s2[0]
        best = np.maximum(best, v)
    # judged over the visible part of the outline: a part partly out of frame is still located (with visible < 1),
    # so the silhouette check can report "out of view" instead of the locator failing or a short shot
    support = float(np.mean((best > 0.5)[inside])) if inside.any() else 0.0
    lab = feat.lab(level)
    d = max(2.0, 4.0 * f * 2)
    lin = _sample(lab, q - d * n)
    lout = _sample(lab, q + d * n)
    okc = inside & (q[:, 0] - d * abs(n[:, 0]) >= 0) & (q[:, 0] + d * abs(n[:, 0]) <= w - 1)
    diff = lin - lout
    step = np.sqrt((0.5 * diff[:, 0]) ** 2 + diff[:, 1] ** 2 + diff[:, 2] ** 2)
    contrast = float(np.mean((step >= 6.0)[okc])) if okc.any() else 0.0
    cand.support, cand.contrast, cand.visible = support, contrast, float(inside.mean())
    return cand


@dataclass(frozen=True)
class SearchWindow:
    box: tuple[float, float, float, float]       # allowed fixture-origin positions, full-res px
    angle_center_deg: float = 0.0
    angle_range_deg: float = 180.0
    scale_lo: float = 0.92
    scale_hi: float = 1.08


def _same_pose(a: Candidate, b: Candidate, radius: float, deg: float, rel_scale: float, rel_px: float) -> bool:
    d = abs((a.theta - b.theta + math.pi) % (2 * math.pi) - math.pi)
    return (math.degrees(d) <= deg and abs(a.scale - b.scale) <= rel_scale * max(a.scale, b.scale)
            and math.hypot(a.x - b.x, a.y - b.y) <= max(3.0, rel_px * radius))


@dataclass(frozen=True)
class PosePrior:
    """The taught pose (locate.cad's hint): refined as one more start, and kept when it scores within PRIOR_MARGIN
    of the best pose (a fixture's hysteresis: two near-equal fits never make the pose jump)."""
    x: float
    y: float
    angle_deg: float
    scale: float


def locate(feat: Features, models: Sequence[OutlineModel], window: SearchWindow, *, final_level: int = 1,
           keep: int = 3, starts: int = MULTI_STARTS, prior: PosePrior | None = None) -> list[Candidate]:
    """Best candidate per model (sorted best first). Candidate.rank orders them; support/contrast verify them.

    Lane STABLE: drawings whose coarse score is in the lead (>= LEAD_SHARE of the best) are refined from several
    starts - the coarse position peaks, the next 'starts' configurations by coarse score and the taught pose
    (prior) - in a fixed order. The refined poses are grouped (SAME_POSE_*), each group keeps its best alignment,
    and the group with the best alignment (the fit the fine search maximises) wins; the taught pose's group wins
    instead while its alignment is within PRIOR_MARGIN of the best. Candidate.pose_margin = its alignment minus the
    best other group's, Candidate.alt that group (None when every start ended in the same pose). Drawings compete
    by rank as before (hand decision). starts=0 and no prior = the single-start search of
    before (same candidates, same order)."""
    if not models:
        return []
    radius = max(m.radius for m in models)
    coarse_level = int(np.clip(round(math.log2(max(radius, 1.0) / COARSE_RADIUS_PX)), 0, 6))
    final_level = min(final_level, coarse_level)
    r_c = radius * 0.5 ** coarse_level
    step_deg = math.degrees(1.6 / max(r_c, 8.0))
    rng = float(min(180.0, max(0.0, window.angle_range_deg)))
    n_t = max(1, math.ceil(2 * rng / step_deg) + (0 if rng >= 180.0 else 1))
    if rng >= 180.0:
        thetas = np.radians(window.angle_center_deg + np.arange(n_t) * 360.0 / n_t - 180.0)
    else:
        thetas = np.radians(window.angle_center_deg + np.linspace(-rng, rng, n_t))
    s_step = 1.6 / max(r_c, 8.0)
    n_s = max(1, math.ceil(math.log(window.scale_hi / window.scale_lo) / s_step) + 1)
    scales = np.exp(np.linspace(math.log(window.scale_lo), math.log(window.scale_hi), n_s))
    cands = _coarse(feat, models, coarse_level, window.box, thetas, scales, keep, starts=starts)
    levels = list(range(coarse_level - 1, final_level - 1, -1)) or [final_level]
    if not cands:
        return []
    top = max(c.coarse for c in cands)
    lead = {c.model for c in cands if not c.extra and c.coarse >= LEAD_SHARE * top}
    seeds = [c for c in cands if not c.extra or c.model in lead]
    if prior is not None:
        lo, hi = _bounds(window)
        p = np.clip([math.radians(prior.angle_deg), prior.scale, prior.x, prior.y], lo, hi)
        seeds += [Candidate(mi, float(p[0]), float(p[1]), float(p[2]), float(p[3]), extra=True,
                            pose_from="taught pose") for mi in sorted(lead)]
    best: dict[int, Candidate] = {}
    for mi in sorted({c.model for c in seeds}):
        model = models[mi]
        mine = [c for c in seeds if c.model == mi]
        multi = len(mine) > 1 and (mi in lead) and (starts > 0 or prior is not None)
        if not multi:
            # single start per position peak, best rank wins (the search of before)
            for cand in mine:
                refined = _verify(feat, model, _refine(feat, model, cand, levels, window), final_level)
                if mi not in best or refined.rank > best[mi].rank:
                    best[mi] = refined
            continue
        # multi-start: coarse levels for every start, group, final level once per group
        rad = model.radius
        groups: list[Candidate] = []
        tags: list[str] = []
        peaks: list[Candidate] = []
        for cand in mine:
            r = _refine(feat, model, cand, levels[:-1], window) if len(levels) > 1 else cand
            if not cand.extra:
                peaks.append(r)
            r.extra, r.pose_from = cand.extra, cand.pose_from
            g = next((k for k, q in enumerate(groups) if _same_pose(q, r, rad, SAME_POSE_DEG, SAME_POSE_SCALE,
                                                                     SAME_POSE_PX)), None)
            if g is None:
                groups.append(r)
                tags.append(cand.pose_from)
            else:
                if cand.pose_from:
                    tags[g] = cand.pose_from
                if r.alignment > groups[g].alignment:
                    groups[g] = r
        done: list[Candidate] = []
        for g, tag in zip(groups, tags):
            f = _verify(feat, model, _refine(feat, model, g, levels[-1:], window), final_level)
            f.pose_from = tag
            # two starts can meet only on the final level: merge those too (keep the better alignment)
            k = next((j for j, q in enumerate(done) if _same_pose(q, f, rad, SAME_POSE_DEG, SAME_POSE_SCALE,
                                                                    SAME_POSE_PX)), None)
            if k is None:
                done.append(f)
            else:
                if f.pose_from:
                    done[k].pose_from = f.pose_from
                if f.alignment > done[k].alignment:
                    f.pose_from = f.pose_from or done[k].pose_from
                    done[k] = f
        # the poses of one drawing compete by the fit the fine search maximises (alignment, continuous): on No.102
        # it separates the right pose by ~0.14 on every picture, where rank (thresholded support + contrast) was
        # flat across three poses (+-0.01) and would still let noise pick
        order = sorted(range(len(done)), key=lambda j: (-done[j].alignment, j))
        chosen = done[order[0]]
        how = "best"
        if prior is not None:
            pc = Candidate(mi, math.radians(prior.angle_deg), prior.scale, prior.x, prior.y)
            near = [j for j in order if _same_pose(done[j], pc, rad, PRIOR_DEG, PRIOR_SCALE, PRIOR_PX)]
            if near and done[near[0]].alignment >= chosen.alignment - PRIOR_MARGIN:
                chosen, how = done[near[0]], "taught pose"
        others = [done[j] for j in order if done[j] is not chosen]
        # the single-start search of before (position peaks, full refine, best rank) - splitting _refine's levels
        # gives the same pose bit for bit. When it ended in the chosen pose, its result is returned: a part with one
        # clear pose locates exactly as before, the multi-start changes the answer only where it found another pose.
        legacy = None
        for p in peaks:
            q = _verify(feat, model, _refine(feat, model, p, levels[-1:], window), final_level)
            if legacy is None or q.rank > legacy.rank:
                legacy = q
        if legacy is not None and _same_pose(legacy, chosen, rad, SAME_POSE_DEG, SAME_POSE_SCALE, SAME_POSE_PX):
            k = done.index(chosen)
            done[k] = chosen = legacy
            order = sorted(range(len(done)), key=lambda j: (-done[j].alignment, j))
        chosen.alt = others[0] if others else None
        chosen.pose_margin = (chosen.alignment - others[0].alignment) if others else None
        chosen.pose_from = how
        chosen.poses = len(done)
        chosen.extra = False
        chosen.groups = [done[j] for j in order]          # every distinct pose, best rank first (diagnostics)
        best[mi] = chosen
    return sorted(best.values(), key=lambda c: -c.rank)
