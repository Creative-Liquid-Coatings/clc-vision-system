"""Rotation-tolerant normalised cross-correlation (NCC) pattern matcher, coarse to fine.

Design (lane 04 s4.2, mirroring Keyence's documented pattern-search stages and HALCON NCC):

1. Gaussian pyramids of the template (with its support mask) and of the search image.
2. Top level: exhaustive masked cv2.matchTemplate(TM_CCOEFF_NORMED) for every rotation in the range.
   The angle step follows the chord rule: the template's outermost pixel moves <= 1 px between
   neighbouring angles. Rotated templates are masked so the empty rotation corners never count.
3. Lower levels: each candidate is re-scored at angle a and a +/- step(level) in a +/-2 px window. Here
   the small *image patch* is de-rotated into the template frame instead of rotating the template, so the
   template stays axis-aligned and OpenCV's fast unmasked path applies (rectangular templates).
4. Level 0: hill-climb on the angle, parabolic interpolation of the score over angle, then parabolic
   sub-pixel position in x and y.

Conventions: pixel-centred image coordinates, angles in degrees clockwise-positive on screen (y down).
A match reports where the template *reference point* (the part origin) lies and the template rotation,
so callers get a part pose directly. cv2.pyrDown samples even pixels, so level-l coordinates map to
level 0 by the pure factor 2**l (no half-pixel shift).

Speed (lane SPEED, 2026-11-25): the angles of the top level, the candidates tracked down the pyramid and the
candidates refined at level 0 are independent of each other, so they are scored side by side on a small thread pool
(cv2.matchTemplate runs outside the GIL; parallel.pmap). Each piece is computed exactly as before and the pieces are put
together in the same order, so the matches are identical.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np

from .parallel import pmap

CHORD_PX = 1.0            # max displacement of the outermost template pixel between tested angles
MIN_TOP_SIDE = 16         # smallest template side (px) allowed at the top pyramid level
MAX_LEVELS = 5
TOP_PEAKS_PER_ANGLE = 4
MAX_CANDIDATES = 6
FINAL_CANDIDATES = 3
LOCAL_RADIUS = 2
CANDIDATE_DROP = 0.25     # candidates scoring this much below the best are dropped while tracking
FAST_MAX_PIXELS = 1_000_000   # fast mode: refine on the first pyramid level whose template has at most this many px
FAST_LOCAL_RADIUS = 2     # fast mode: the full-size look around the refined pose (px; one NCC map, its cost is the
                          # template's size, not the radius - a wider map rarely needs a second, re-centred look)


@dataclass(frozen=True)
class Match:
    x: float              # image px of the template reference point
    y: float
    angle_deg: float      # template rotation, clockwise-positive
    score: float          # NCC in [-1, 1]


class KeypointModel:
    """Masked, rotation-invariant pattern with a single robust similarity fit for the part pose."""

    _resize = 0.6
    _min_matches = 12

    def __init__(self, template: np.ndarray, mask: np.ndarray | None, ref: tuple[float, float]) -> None:
        self.ref = np.asarray(ref, np.float64)
        self.size = (template.shape[1], template.shape[0])
        self.points, self.descriptors = self._features(template, mask)

    @classmethod
    def _features(cls, image: np.ndarray, mask: np.ndarray | None = None):
        small = cv2.resize(image, None, fx=cls._resize, fy=cls._resize, interpolation=cv2.INTER_AREA)
        support = None if mask is None else cv2.resize(mask, small.shape[::-1], interpolation=cv2.INTER_NEAREST)
        keypoints, descriptors = cv2.SIFT_create(nfeatures=1800, contrastThreshold=0.02).detectAndCompute(small, support)
        points = (np.asarray([kp.pt for kp in keypoints], dtype=np.float32).reshape(-1, 2) + 0.5) / cls._resize - 0.5
        return points, descriptors

    def find(self, image: np.ndarray) -> tuple[Match, float] | None:
        if self.descriptors is None or len(self.points) < self._min_matches:
            return None
        observed, descriptors = self._features(image)
        if descriptors is None or len(observed) < 2:
            return None
        pairs = cv2.BFMatcher(cv2.NORM_L2).knnMatch(self.descriptors, descriptors, k=2)
        by_target = {}
        for near, far in pairs:
            old = by_target.get(near.trainIdx)
            if near.distance < 0.7 * far.distance and (old is None or near.distance < old.distance):
                by_target[near.trainIdx] = near
        good = list(by_target.values())
        if len(good) < self._min_matches:
            return None
        src = self.points[[m.queryIdx for m in good]]
        dst = observed[[m.trainIdx for m in good]]
        transform, inliers = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC, ransacReprojThreshold=4.0)
        if transform is None or inliers is None:
            return None
        kept = inliers.ravel().astype(bool)
        if kept.sum() < self._min_matches or np.any(np.ptp(src[kept], axis=0) < 0.15 * np.asarray(self.size)):
            return None   # a small patch of repeated texture cannot establish the pose of the entire part
        linear = transform[:, :2]
        scale = float(np.hypot(linear[0, 0], linear[1, 0]))
        if not 0.94 <= scale <= 1.06:
            return None
        x, y = linear @ self.ref + transform[:, 2]
        angle = math.degrees(math.atan2(linear[1, 0], linear[0, 0]))
        return Match(float(x), float(y), angle, float(kept.mean())), scale


@dataclass(frozen=True)
class _Rotated:
    templ: np.ndarray
    mask: np.ndarray | None          # uint8 0/255, None = full support (fast path)
    offset: np.ndarray               # reference point relative to the canvas top-left


def chord_step_deg(radius_px: float, chord_px: float = CHORD_PX) -> float:
    if radius_px <= chord_px:
        return 30.0
    return math.degrees(math.acos(1.0 - chord_px * chord_px / (2.0 * radius_px * radius_px)))


def _rot(angle_deg: float) -> np.ndarray:
    a = math.radians(angle_deg)
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, -s], [s, c]])


def ncc(image: np.ndarray, templ: np.ndarray, mask: np.ndarray | None) -> np.ndarray:
    """TM_CCOEFF_NORMED; undefined windows (flat image) score -1 so they never win."""
    if mask is None:
        res = cv2.matchTemplate(image, templ, cv2.TM_CCOEFF_NORMED)
    else:
        res = cv2.matchTemplate(image, templ, cv2.TM_CCOEFF_NORMED, mask=mask)
    res = np.nan_to_num(res, nan=-1.0, posinf=-1.0, neginf=-1.0)
    return np.clip(res, -1.0, 1.0, out=res)


def _parabola(a: float, b: float, c: float) -> float:
    """Vertex offset of the parabola through (-1, a), (0, b), (1, c); 0 when b is not a maximum."""
    denom = a - 2.0 * b + c
    if denom >= 0.0:
        return 0.0
    return float(np.clip(0.5 * (a - c) / denom, -0.5, 0.5))


class _Level:
    def __init__(self, templ: np.ndarray, support: np.ndarray, ref: np.ndarray) -> None:
        self.templ = templ
        self.support = support
        self.ref = ref
        h, w = templ.shape
        self.centre = np.array([(w - 1) / 2.0, (h - 1) / 2.0])
        self.radius = 0.5 * math.hypot(w, h)
        self.step_deg = chord_step_deg(self.radius)
        valid = support >= 0.999
        self.mask = None if bool(valid.all()) else valid.astype(np.uint8) * 255

    def rotated(self, angle_deg: float) -> _Rotated:
        """Template rotated about its centre onto a canvas that holds it completely."""
        h, w = self.templ.shape
        r = _rot(angle_deg)
        cw = int(math.ceil(abs(w * r[0, 0]) + abs(h * r[0, 1]) - 1e-9))
        ch = int(math.ceil(abs(w * r[1, 0]) + abs(h * r[1, 1]) - 1e-9))
        centre_canvas = np.array([(cw - 1) / 2.0, (ch - 1) / 2.0])
        m = np.hstack([r, (centre_canvas - r @ self.centre)[:, None]])
        templ = cv2.warpAffine(self.templ, m, (cw, ch), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)
        support = cv2.warpAffine(self.support, m, (cw, ch), flags=cv2.INTER_LINEAR,
                                 borderMode=cv2.BORDER_CONSTANT)
        valid = support >= 0.999
        mask = None if bool(valid.all()) else valid.astype(np.uint8) * 255
        return _Rotated(templ, mask, centre_canvas + r @ (self.ref - self.centre))

    def score_at(self, image: np.ndarray, origin: np.ndarray, angle_deg: float, radius: int,
                 subpixel: bool = False) -> tuple[np.ndarray, float] | None:
        """Best (origin, score) within +/-radius px of origin at a fixed angle (level coordinates).

        The image patch is de-rotated into the template frame: patch(q) = I(origin + R(q - ref)) for
        template coordinates q extended by radius, so the axis-aligned template slides over it."""
        res, r = self.response(image, origin, angle_deg, radius)
        return self.peak(res, r, origin, radius, subpixel)

    def response(self, image: np.ndarray, origin: np.ndarray, angle_deg: float,
                 radius: int) -> tuple[np.ndarray, np.ndarray]:
        """The NCC map of score_at (and the rotation it used)."""
        h, w = self.templ.shape
        r = _rot(angle_deg)
        t = origin - r @ (self.ref + radius)
        m = np.hstack([r, t[:, None]])
        patch = cv2.warpAffine(image, m, (w + 2 * radius, h + 2 * radius),
                               flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_REPLICATE)
        return ncc(patch, self.templ, self.mask), r

    @staticmethod
    def peak(res: np.ndarray, r: np.ndarray, origin: np.ndarray, radius: int,
             subpixel: bool = False) -> tuple[np.ndarray, float]:
        """score_at's result from its NCC map."""
        iy, ix = np.unravel_index(int(np.argmax(res)), res.shape)
        dx = dy = 0.0
        if subpixel:
            if 0 < ix < res.shape[1] - 1:
                dx = _parabola(res[iy, ix - 1], res[iy, ix], res[iy, ix + 1])
            if 0 < iy < res.shape[0] - 1:
                dy = _parabola(res[iy - 1, ix], res[iy, ix], res[iy + 1, ix])
        delta = np.array([ix - radius + dx, iy - radius + dy])
        return origin + r @ delta, float(res[iy, ix])


class PatternModel:
    """Prepared template (pyramid + top-level rotations). Immutable after construction; thread-safe."""

    def __init__(self, template: np.ndarray, mask: np.ndarray | None, ref_xy: tuple[float, float],
                 angle_range_deg: float, levels: int | None = None, fast: bool = False) -> None:
        templ = np.ascontiguousarray(template, np.float32)
        support = np.ones_like(templ) if mask is None else (np.asarray(mask) > 0).astype(np.float32)
        if templ.ndim != 2 or templ.shape != support.shape:
            raise ValueError("template and mask must be 2-D and the same size")
        if int((support > 0).sum()) < 16 or float(templ[support > 0].std()) < 1.0:
            raise ValueError("template has no contrast (or no support): cannot locate on it")
        if levels is None:
            levels = 0
            while levels < MAX_LEVELS and min(templ.shape) / 2 ** (levels + 1) >= MIN_TOP_SIDE:
                levels += 1
        ref = np.asarray(ref_xy, np.float64)
        self.levels = [_Level(templ, support, ref)]
        for level in range(1, levels + 1):
            templ, support = cv2.pyrDown(templ), cv2.pyrDown(support)
            self.levels.append(_Level(templ, support, ref / 2 ** level))
        self.angle_range = float(angle_range_deg)
        top = self.levels[-1]
        if self.angle_range > 0:
            n = max(1, int(math.ceil(2.0 * self.angle_range / top.step_deg)))
            self.top_angles = [float(a) for a in np.linspace(-self.angle_range, self.angle_range, n + 1)]
        else:
            self.top_angles = [0.0]
        self.top_rotated = [top.rotated(a) for a in self.top_angles]
        self.size = (int(template.shape[1]), int(template.shape[0]))
        # fast (lane SPEED2, program option fast_locator): the level the candidates are refined on. 0 = full size,
        # exactly as before; templates of at most FAST_MAX_PIXELS always refine at full size.
        self.refine_level = 0
        if fast:
            while self.refine_level < self.top_level and self.levels[self.refine_level].templ.size > FAST_MAX_PIXELS:
                self.refine_level += 1

    @property
    def top_level(self) -> int:
        return len(self.levels) - 1

    def find(self, image: np.ndarray, max_matches: int = 1, max_candidates: int = MAX_CANDIDATES,
             drop: float = CANDIDATE_DROP) -> list[Match]:
        """Best matches (sorted by score) of the template anywhere in 'image' (2-D grey). max_candidates bounds
        the copies tracked through the pyramid: raise it to count many copies (presence.pattern_count). drop
        discards candidates scoring that much below the best; counting passes 1.0 (keep all) and applies its own
        absolute floor, because a copy seen at another angle or light scores well below the original."""
        img = np.ascontiguousarray(image, np.float32)
        pyramid = [img]
        for _ in range(self.top_level):
            pyramid.append(cv2.pyrDown(pyramid[-1]))
        cands = self._top_candidates(pyramid[-1], max_candidates, drop)
        for level in range(self.top_level - 1, self.refine_level, -1):
            cands = self._track(pyramid[level], level, cands, max_candidates, drop)
        cands = cands[:FINAL_CANDIDATES] if max_matches == 1 else cands
        if self.refine_level == 0:
            matches = [m for m in pmap(lambda c: self._final(pyramid[0], c), cands) if m is not None]
        else:
            matches = [m for m in pmap(lambda c: self._final_fast(pyramid, c), cands) if m is not None]
        matches.sort(key=lambda m: -m.score)
        kept: list[Match] = []
        for m in matches:
            if all(math.hypot(m.x - k.x, m.y - k.y) > 0.5 * self.levels[0].radius for k in kept):
                kept.append(m)
        return kept[:max_matches]

    # -- stages ------------------------------------------------------------------------------------
    def _clamp(self, angle: float) -> float:
        return float(min(self.angle_range, max(-self.angle_range, angle)))

    def _angles(self, angle: float, step: float) -> list[float]:
        if self.angle_range <= 0:
            return [0.0]
        return sorted({self._clamp(angle - step), self._clamp(angle), self._clamp(angle + step)})

    def _top_candidates(self, top: np.ndarray, limit: int = MAX_CANDIDATES,
                        drop: float = CANDIDATE_DROP) -> list[tuple[float, float, float, float]]:
        factor = 2 ** self.top_level

        def at_angle(item: tuple[float, _Rotated]) -> list[tuple[float, float, float, float]]:
            angle, rot = item
            th, tw = rot.templ.shape
            if th > top.shape[0] or tw > top.shape[1]:
                return []
            res = ncc(top, rot.templ, rot.mask)
            peaks = (res >= cv2.dilate(res, np.ones((3, 3), np.uint8))) & (res > 0.0)
            ys, xs = np.nonzero(peaks)
            if len(xs) == 0:
                return []
            found = []
            order = np.argsort(-res[ys, xs])[:max(TOP_PEAKS_PER_ANGLE, limit)]
            for i in order:
                origin = (np.array([xs[i], ys[i]], np.float64) + rot.offset) * factor
                found.append((float(origin[0]), float(origin[1]), angle, float(res[ys[i], xs[i]])))
            return found

        cands: list[tuple[float, float, float, float]] = []
        for found in pmap(at_angle, zip(self.top_angles, self.top_rotated)):
            cands.extend(found)
        return self._nms(cands, limit, drop)

    def _nms(self, cands: list[tuple[float, float, float, float]], limit: int = MAX_CANDIDATES,
             drop: float = CANDIDATE_DROP) -> list[tuple[float, float, float, float]]:
        cands = sorted(cands, key=lambda c: -c[3])
        if cands:
            cands = [c for c in cands if c[3] >= cands[0][3] - drop]
        min_dist = 0.5 * self.levels[0].radius
        kept: list[tuple[float, float, float, float]] = []
        for c in cands:
            if all(math.hypot(c[0] - k[0], c[1] - k[1]) > min_dist for k in kept):
                kept.append(c)
                if len(kept) == limit:
                    break
        return kept

    def _track(self, image: np.ndarray, level: int, cands, limit: int = MAX_CANDIDATES,
               drop: float = CANDIDATE_DROP):
        lev, factor = self.levels[level], 2 ** level

        def track(cand: tuple[float, float, float, float]) -> tuple[float, float, float, float] | None:
            x, y, angle, _score = cand
            best = None
            angles = list(self._angles(angle, lev.step_deg))
            # the angles are scored side by side (inline when the candidates already are), then taken in order
            hits = pmap(lambda a: lev.score_at(image, np.array([x, y]) / factor, a, LOCAL_RADIUS), angles)
            for a, hit in zip(angles, hits):
                if hit is not None and (best is None or hit[1] > best[3]):
                    best = (float(hit[0][0] * factor), float(hit[0][1] * factor), a, hit[1])
            return best

        out = [best for best in pmap(track, cands) if best is not None]
        return self._nms(out, limit, drop)

    def _final_fast(self, pyramid: list[np.ndarray], cand) -> Match | None:
        """Fast mode: the level-0 refinement done on the refine level, then one sub-pixel look at full size (score and
        position from the full picture, angle from the refine level)."""
        level = self.refine_level
        factor = 2 ** level
        coarse = self._final(pyramid[level], (cand[0] / factor, cand[1] / factor, cand[2]), level)
        if coarse is None:
            return None
        lev = self.levels[0]
        origin = np.array([coarse.x * factor, coarse.y * factor], np.float64)
        angle = coarse.angle_deg
        res, r = lev.response(pyramid[0], origin, angle, FAST_LOCAL_RADIUS)
        iy, ix = np.unravel_index(int(np.argmax(res)), res.shape)
        if 0 < ix < res.shape[1] - 1 and 0 < iy < res.shape[0] - 1:
            hit = lev.peak(res, r, origin, FAST_LOCAL_RADIUS, subpixel=True)
        else:                                  # peak on the map's edge: look again around it
            hit = lev.score_at(pyramid[0], lev.peak(res, r, origin, FAST_LOCAL_RADIUS)[0], angle, FAST_LOCAL_RADIUS,
                               subpixel=True)
        return Match(float(hit[0][0]), float(hit[0][1]), float(angle), float(hit[1]))

    def _final(self, image: np.ndarray, cand, level: int = 0) -> Match | None:
        lev = self.levels[level]
        origin = np.array([cand[0], cand[1]], np.float64)
        angle = cand[2]
        if self.angle_range > 0:
            step = lev.step_deg
            cache: dict[float, tuple[np.ndarray, float]] = {}

            def score(a: float) -> tuple[np.ndarray, float]:
                key = round(a, 9)
                if key not in cache:
                    cache[key] = lev.score_at(image, origin, a, LOCAL_RADIUS)
                return cache[key]

            def prefetch(*angles: float) -> None:
                # the three scores of a hill-climb step are independent: score the missing ones side by side (each
                # exactly as score() would; a key already scored keeps its first value, as in score())
                todo: dict[float, float] = {}
                for a in angles:
                    if round(a, 9) not in cache:
                        todo.setdefault(round(a, 9), a)
                hits = pmap(lambda a: lev.score_at(image, origin, a, LOCAL_RADIUS), list(todo.values()))
                for key, hit in zip(todo, hits):
                    cache.setdefault(key, hit)

            for _ in range(6):                      # hill-climb to the best angle on the level-0 grid
                prefetch(angle - step, angle, angle + step)
                s_minus, s_mid, s_plus = score(angle - step), score(angle), score(angle + step)
                if s_minus[1] > s_mid[1] and s_minus[1] >= s_plus[1] and angle - step >= -self.angle_range:
                    angle -= step
                elif s_plus[1] > s_mid[1] and angle + step <= self.angle_range:
                    angle += step
                else:
                    break
            prefetch(angle - step, angle, angle + step)
            s_minus, s_mid, s_plus = score(angle - step), score(angle), score(angle + step)
            origin = s_mid[0]
            angle = self._clamp(angle + step * _parabola(s_minus[1], s_mid[1], s_plus[1]))
        else:
            angle = 0.0
        res, r = lev.response(image, origin, angle, LOCAL_RADIUS)
        hit = lev.peak(res, r, origin, LOCAL_RADIUS)
        if np.array_equal(hit[0], origin):
            # the peak sits in the window centre, so the second look is at this very origin and angle: the same
            # NCC map (lane SPEED: one level-0 match less per candidate, identical result)
            hit = lev.peak(res, r, origin, LOCAL_RADIUS, subpixel=True)
        else:
            hit = lev.score_at(image, hit[0], angle, LOCAL_RADIUS, subpixel=True)
        return Match(float(hit[0][0]), float(hit[0][1]), float(angle), float(hit[1]))
