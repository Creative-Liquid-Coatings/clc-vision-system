"""Plane geometry for engineering drawings (2026-11-25, lane DRAW): arcs, bulges, loops, circles, slots.

All points are N x 2 float64 arrays in "view" coordinates: x to the right, y DOWN (as the drawing is seen on paper and
as a camera sees it). Parsers convert CAD y-up coordinates once, on import.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np

TWO_PI = 2.0 * math.pi


def arc_steps(radius: float, sweep: float, tol: float) -> int:
    """Number of chords so that the chord error stays below tol (at least 8 per half turn, at most 720)."""
    r = abs(float(radius))
    sweep = abs(float(sweep))
    if r <= 0 or sweep <= 0:
        return 1
    tol = max(1e-6, min(tol, r * 0.5))
    step = 2.0 * math.acos(max(-1.0, min(1.0, 1.0 - tol / r)))
    n = int(math.ceil(sweep / max(step, 1e-3)))
    return int(min(720, max(2, n, int(math.ceil(sweep / (math.pi / 16))))))


def arc_points(cx: float, cy: float, r: float, a0: float, a1: float, tol: float, *, ccw: bool = True) -> np.ndarray:
    """Points of a circular arc from angle a0 to a1 (radians, math convention in the coordinates given)."""
    if ccw:
        while a1 <= a0:
            a1 += TWO_PI
    else:
        while a1 >= a0:
            a1 -= TWO_PI
    n = arc_steps(r, a1 - a0, tol)
    t = np.linspace(a0, a1, n + 1)
    return np.column_stack([cx + r * np.cos(t), cy + r * np.sin(t)])


def circle_points(cx: float, cy: float, r: float, tol: float) -> np.ndarray:
    """Closed circle, first point not repeated."""
    n = max(16, arc_steps(r, TWO_PI, tol))
    t = np.linspace(0.0, TWO_PI, n, endpoint=False)
    return np.column_stack([cx + r * np.cos(t), cy + r * np.sin(t)])


def bulge_points(p1: np.ndarray, p2: np.ndarray, bulge: float, tol: float) -> np.ndarray:
    """Arc between p1 and p2 given a DXF bulge (tan(sweep/4), positive = counter-clockwise in the coordinates given).
    Returns the points from p1 to p2 inclusive."""
    p1 = np.asarray(p1, np.float64)
    p2 = np.asarray(p2, np.float64)
    if abs(bulge) < 1e-9:
        return np.vstack([p1, p2])
    chord = p2 - p1
    c = float(np.hypot(*chord))
    if c < 1e-12:
        return np.vstack([p1, p2])
    theta = 4.0 * math.atan(bulge)                  # signed sweep, |theta| < 2 pi
    r = c / (2.0 * math.sin(abs(theta) / 2.0))
    mid = (p1 + p2) / 2.0
    # centre: on the chord's perpendicular; for a ccw arc of less than half a turn it lies left of p1->p2
    d = r * math.cos(theta / 2.0)                   # signed: negative when |theta| > pi
    left = np.array([-chord[1], chord[0]]) / c
    centre = mid + left * d * (1.0 if theta > 0 else -1.0)
    a0 = math.atan2(p1[1] - centre[1], p1[0] - centre[0])
    n = arc_steps(r, abs(theta), tol)
    t = a0 + np.linspace(0.0, theta, n + 1)
    pts = np.column_stack([centre[0] + r * np.cos(t), centre[1] + r * np.sin(t)])
    pts[0], pts[-1] = p1, p2
    return pts


def signed_area(pts: np.ndarray) -> float:
    p = np.asarray(pts, np.float64)
    if len(p) < 3:
        return 0.0
    x, y = p[:, 0], p[:, 1]
    return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))


def polygon_area(pts: np.ndarray) -> float:
    return abs(signed_area(pts))


def centroid(pts: np.ndarray) -> np.ndarray:
    p = np.asarray(pts, np.float64)
    a = signed_area(p)
    if abs(a) < 1e-12:
        return p.mean(axis=0)
    x, y = p[:, 0], p[:, 1]
    xn, yn = np.roll(x, -1), np.roll(y, -1)
    cross = x * yn - xn * y
    return np.array([float(((x + xn) * cross).sum()) / (6 * a), float(((y + yn) * cross).sum()) / (6 * a)])


def perimeter(pts: np.ndarray, closed: bool = True) -> float:
    p = np.asarray(pts, np.float64)
    if len(p) < 2:
        return 0.0
    d = np.diff(np.vstack([p, p[:1]]) if closed else p, axis=0)
    return float(np.hypot(d[:, 0], d[:, 1]).sum())


def inside(pts: np.ndarray, poly: np.ndarray) -> np.ndarray:
    """Boolean: which points lie inside the closed polygon (even-odd, vectorised in chunks)."""
    p = np.asarray(pts, np.float64).reshape(-1, 2)
    q = np.asarray(poly, np.float64).reshape(-1, 2)
    out = np.zeros(len(p), bool)
    if len(q) < 3 or len(p) == 0:
        return out
    x1, y1 = q[:, 0][None, :], q[:, 1][None, :]
    x2, y2 = np.roll(q[:, 0], -1)[None, :], np.roll(q[:, 1], -1)[None, :]
    chunk = max(1, 2_000_000 // max(1, len(q)))
    for i in range(0, len(p), chunk):
        x, y = p[i:i + chunk, 0][:, None], p[i:i + chunk, 1][:, None]
        with np.errstate(divide="ignore", invalid="ignore"):
            cond = ((y1 > y) != (y2 > y)) & (x < (x2 - x1) * (y - y1) / (y2 - y1) + x1)
        out[i:i + chunk] = (cond.sum(axis=1) % 2) == 1
    return out


def fit_circle(pts: np.ndarray) -> tuple[float, float, float, float]:
    """Least-squares circle (Kasa): (cx, cy, r, rms residual)."""
    p = np.asarray(pts, np.float64)
    if len(p) < 3:
        return float("nan"), float("nan"), float("nan"), float("inf")
    x, y = p[:, 0], p[:, 1]
    a = np.column_stack([x, y, np.ones_like(x)])
    b = x * x + y * y
    try:
        sol, *_ = np.linalg.lstsq(a, b, rcond=None)
    except np.linalg.LinAlgError:
        return float("nan"), float("nan"), float("nan"), float("inf")
    cx, cy = sol[0] / 2.0, sol[1] / 2.0
    r2 = sol[2] + cx * cx + cy * cy
    if r2 <= 0:
        return float("nan"), float("nan"), float("nan"), float("inf")
    r = math.sqrt(r2)
    res = np.hypot(x - cx, y - cy) - r
    return float(cx), float(cy), float(r), float(np.sqrt(np.mean(res * res)))


def resample(pts: np.ndarray, step: float, closed: bool = True) -> tuple[np.ndarray, np.ndarray]:
    """Points every 'step' along the polyline; also returns, per new point, the source edge index it lies on."""
    p = np.asarray(pts, np.float64)
    if len(p) < 2:
        return p.copy(), np.zeros(len(p), np.int64)
    q = np.vstack([p, p[:1]]) if closed else p
    seg = np.diff(q, axis=0)
    lens = np.hypot(seg[:, 0], seg[:, 1])
    cum = np.concatenate([[0.0], np.cumsum(lens)])
    total = cum[-1]
    if total <= 0:
        return p[:1].copy(), np.zeros(1, np.int64)
    n = max(2 if not closed else 3, int(math.ceil(total / max(step, 1e-9))))
    n = min(n, 200_000)
    s = np.linspace(0.0, total, n, endpoint=not closed)
    idx = np.clip(np.searchsorted(cum, s, side="right") - 1, 0, len(lens) - 1)
    safe = np.where(lens[idx] > 0, lens[idx], 1.0)
    t = np.where(lens[idx] > 0, (s - cum[idx]) / safe, 0.0)
    out = q[idx] + seg[idx] * t[:, None]
    return out, idx


def min_area_rect(pts: np.ndarray) -> tuple[np.ndarray, float, float, float]:
    """(centre, long side, short side, angle of the long side in degrees, -90..90)."""
    (cx, cy), (w, h), ang = cv2.minAreaRect(np.asarray(pts, np.float32).reshape(-1, 1, 2))
    if w < h:
        w, h = h, w
        ang += 90.0
    while ang > 90:
        ang -= 180
    while ang <= -90:
        ang += 180
    return np.array([cx, cy]), float(w), float(h), float(ang)


def classify_closed(pts: np.ndarray, *, loose: bool = False) -> dict[str, Any]:
    """What a closed inner contour looks like: circle (hole), slot (obround or long rectangle), rect or other.

    Returns {"shape": "circle"|"slot"|"rect"|"other", "area", "center", ...}: circle: diameter, roundness_rms;
    slot / rect: length, width, angle (deg, long axis, view coordinates). loose=True accepts traced (pixel) contours."""
    p = np.asarray(pts, np.float64)
    area = polygon_area(p)
    per = perimeter(p)
    out: dict[str, Any] = {"shape": "other", "area": area, "center": centroid(p).tolist()}
    if len(p) < 3 or area <= 0:
        return out
    k = 3.0 if loose else 1.0
    cx, cy, r, rms = fit_circle(p)
    if math.isfinite(r) and r > 0:
        circ_area = math.pi * r * r
        if rms < max(0.02 * k * r, 0.35 if loose else 1e-6) and abs(area - circ_area) < 0.06 * k * circ_area:
            out.update(shape="circle", center=[cx, cy], diameter=2 * r, roundness_rms=rms)
            return out
    c, length, width, ang = min_area_rect(p)
    if width <= 0:
        return out
    obround = (length - width) * width + math.pi * width * width / 4.0
    rect = length * width
    if length > 1.25 * width:
        if abs(area - obround) < 0.06 * k * obround and abs(per - (2 * (length - width) + math.pi * width)) < 0.06 * k * per:
            out.update(shape="slot", center=c.tolist(), length=length, width=width, angle=ang, ends="round")
            return out
        if abs(area - rect) < 0.04 * k * rect:
            out.update(shape="slot", center=c.tolist(), length=length, width=width, angle=ang, ends="square")
            return out
    if abs(area - rect) < 0.04 * k * rect:
        out.update(shape="rect", center=c.tolist(), length=length, width=width, angle=ang)
    return out


# ------------------------------------------------------------------------------------------------ primitives -> loops
@dataclass
class Primitive:
    """A drawn piece of geometry, already tessellated, in view coordinates (mm or px)."""
    points: np.ndarray
    closed: bool = False
    kind: str = "line"                       # line | arc | circle | poly | spline | ellipse | path
    layer: str = "0"
    circle: tuple[float, float, float] | None = None     # (cx, cy, r) when this is an exact full circle
    breaks: list[int] = field(default_factory=list)       # local vertex indices where a new segment starts
    kinds: list[str] = field(default_factory=list)        # kind of each segment (len(breaks)+1) when known
    radius: list[float | None] = field(default_factory=list)


@dataclass
class Loop:
    points: np.ndarray
    segments: list[dict[str, Any]]
    layer: str = "0"
    circle: tuple[float, float, float] | None = None


def _seg_pieces(points: np.ndarray, prim: Primitive) -> list[tuple[int, int, str, float | None]]:
    """(start, end, kind, radius) local index ranges (end inclusive) of a primitive's segments."""
    n = len(points)
    starts = sorted({0, *[b for b in prim.breaks if 0 < b < n - 1]})
    out = []
    for i, s in enumerate(starts):
        e = starts[i + 1] if i + 1 < len(starts) else n - 1
        kind = prim.kinds[i] if i < len(prim.kinds) else prim.kind
        rad = prim.radius[i] if i < len(prim.radius) else None
        out.append((s, e, kind, rad))
    return out


def _close_primitive(pr: Primitive, tol: float) -> Loop:
    pts = np.asarray(pr.points, np.float64)
    if len(pts) > 2 and float(np.hypot(*(pts[0] - pts[-1]))) <= tol:
        pts = pts[:-1]
    if pr.circle is not None:
        segs = [{"start": 0, "end": len(pts), "kind": "circle", "radius": pr.circle[2]}]
    else:
        ring = np.vstack([pts, pts[:1]])
        segs = [{"start": s, "end": e, "kind": k, "radius": r} for s, e, k, r in _seg_pieces(ring, pr)]
    return Loop(pts, segs, pr.layer, pr.circle)


def chain_loops(prims: list[Primitive], tol: float) -> tuple[list[Loop], list[Primitive]]:
    """Join open primitives end to end into closed loops (endpoint snapping within tol).

    Returns (closed loops, open leftovers). Closed primitives become loops directly."""
    loops: list[Loop] = []
    opened: list[Primitive] = []
    for pr in prims:
        if len(pr.points) < 2:
            continue
        if pr.closed or (len(pr.points) > 3 and float(np.hypot(*(pr.points[0] - pr.points[-1]))) <= tol):
            if len(pr.points) >= 3:
                loops.append(_close_primitive(pr, tol))
        else:
            opened.append(pr)
    if not opened:
        return loops, []
    cell = max(tol * 4, 1e-9)

    def key(p: np.ndarray) -> tuple[int, int]:
        return int(math.floor(p[0] / cell)), int(math.floor(p[1] / cell))

    grid: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for i, pr in enumerate(opened):
        for end in (0, 1):
            p = pr.points[0] if end == 0 else pr.points[-1]
            grid.setdefault(key(p), []).append((i, end))
    used = [False] * len(opened)

    def find(p: np.ndarray) -> tuple[int, int] | None:
        kx, ky = key(p)
        best, bd = None, tol
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for i, end in grid.get((kx + dx, ky + dy), ()):
                    if used[i]:
                        continue
                    q = opened[i].points[0] if end == 0 else opened[i].points[-1]
                    d = float(np.hypot(*(q - p)))
                    if d <= bd:
                        best, bd = (i, end), d
        return best

    def close_enough(a: np.ndarray, b: np.ndarray) -> bool:
        return float(np.hypot(*(a - b))) <= tol

    leftovers: list[Primitive] = []
    for i0, pr0 in enumerate(opened):
        if used[i0]:
            continue
        used[i0] = True
        chain: list[tuple[Primitive, bool]] = [(pr0, False)]
        start = pr0.points[0]
        tail = pr0.points[-1]
        closed = False
        while True:
            if len(chain) > 1 and close_enough(tail, start):
                closed = True
                break
            nxt = find(tail)
            if nxt is None:
                break
            i, end = nxt
            used[i] = True
            rev = end == 1
            chain.append((opened[i], rev))
            tail = opened[i].points[0] if rev else opened[i].points[-1]
        if not closed:
            head = start
            head_chain: list[tuple[Primitive, bool]] = []
            while True:
                nxt = find(head)
                if nxt is None:
                    break
                i, end = nxt
                used[i] = True
                rev = end == 0                # the piece must END at head
                head_chain.append((opened[i], rev))
                head = opened[i].points[-1] if rev else opened[i].points[0]
                if close_enough(head, tail):
                    closed = True
                    break
            chain = list(reversed(head_chain)) + chain
        if not closed:
            for pr, rev in chain:
                leftovers.append(pr if not rev else Primitive(pr.points[::-1].copy(), False, pr.kind, pr.layer))
            continue
        pts_list: list[np.ndarray] = []
        segs: list[dict[str, Any]] = []
        count = 0
        for pr, rev in chain:
            pts = pr.points[::-1] if rev else pr.points
            pieces = _seg_pieces(pr.points, pr)
            if rev:
                n = len(pr.points)
                pieces = [(n - 1 - e, n - 1 - s, k, r) for s, e, k, r in reversed(pieces)]
            for s, e, k, r in pieces:
                segs.append({"start": count + s, "end": count + e, "kind": k, "radius": r})
            pts_list.append(pts[:-1])         # the last point is the next piece's first
            count += len(pts) - 1
        pts = np.vstack(pts_list)
        loops.append(Loop(pts, segs, chain[0][0].layer, None))
    return loops, leftovers


def seg_length(loop_pts: np.ndarray, seg: dict[str, Any]) -> float:
    return perimeter(seg_points(loop_pts, seg), closed=False)


def merge_segments(loop_pts: np.ndarray, segments: list[dict[str, Any]], cap: int = 48) -> list[dict[str, Any]]:
    """At most 'cap' segments per loop: tiny pieces (curves exported as many short lines) are merged."""
    segs = [dict(s) for s in segments if s["end"] > s["start"]]
    if len(segs) <= cap:
        return segs
    lens = [seg_length(loop_pts, s) for s in segs]
    target = (sum(lens) or 1.0) / cap
    out: list[dict[str, Any]] = []
    acc: dict[str, Any] | None = None
    acc_len = 0.0
    for s, ln in zip(segs, lens):
        if acc is None:
            acc, acc_len = dict(s), ln
        elif acc_len + ln <= target * 1.5:
            acc["end"] = s["end"]
            if acc["kind"] != s["kind"] or acc.get("radius") != s.get("radius"):
                acc["kind"] = "curve"
                acc["radius"] = None
            acc_len += ln
        else:
            out.append(acc)
            acc, acc_len = dict(s), ln
        if acc_len >= target:
            out.append(acc)
            acc, acc_len = None, 0.0
    if acc is not None:
        out.append(acc)
    return out


def split_by_corners(pts: np.ndarray, angle_deg: float = 30.0, cap: int = 32) -> list[dict[str, Any]]:
    """Segments of a traced closed contour (pictures, part silhouettes): break where the outline turns sharply."""
    p = np.asarray(pts, np.float64)
    n = len(p)
    if n < 6:
        return [{"start": 0, "end": n, "kind": "edge", "radius": None}]
    per = perimeter(p)
    eps = max(per * 0.004, 1e-6)
    approx = cv2.approxPolyDP(p.astype(np.float32).reshape(-1, 1, 2), eps, True).reshape(-1, 2)
    idx = sorted({int(np.argmin(np.hypot(p[:, 0] - v[0], p[:, 1] - v[1]))) for v in approx})
    corners = []
    m = len(idx)
    for j in range(m):
        a, b, c = p[idx[j - 1]], p[idx[j]], p[idx[(j + 1) % m]]
        v1, v2 = b - a, c - b
        n1, n2 = float(np.hypot(*v1)), float(np.hypot(*v2))
        if n1 < 1e-9 or n2 < 1e-9:
            continue
        turn = math.degrees(math.acos(max(-1.0, min(1.0, float(np.dot(v1, v2) / (n1 * n2))))))
        if turn >= angle_deg:
            corners.append(idx[j])
    if len(corners) < 3:
        step = max(1, n // 8)
        corners = list(range(0, n, step))
    corners = sorted(set(corners))
    segs = []
    for j, s in enumerate(corners):
        e = corners[j + 1] if j + 1 < len(corners) else corners[0] + n
        segs.append({"start": s, "end": e, "kind": "edge", "radius": None})
    # very long pieces are split so a local deviation stays local in the report
    out: list[dict[str, Any]] = []
    longest = per / 12.0
    for sg in segs:
        ln = seg_length(p, sg)
        parts = max(1, int(math.ceil(ln / longest)))
        if parts == 1:
            out.append(sg)
            continue
        span = sg["end"] - sg["start"]
        for k in range(parts):
            s = sg["start"] + (span * k) // parts
            e = sg["start"] + (span * (k + 1)) // parts
            out.append({"start": s, "end": e, "kind": "edge", "radius": None})
    if len(out) > cap:
        out = merge_segments(p, out, cap)
    return out


def seg_points(loop_pts: np.ndarray, seg: dict[str, Any]) -> np.ndarray:
    """Points of one segment (start..end inclusive, wrapping round the closed loop)."""
    n = len(loop_pts)
    s, e = int(seg["start"]), int(seg["end"])
    if e < s:
        e += n
    idx = np.arange(s, e + 1) % n
    return loop_pts[idx]


def region_moments(outline: np.ndarray, holes: list[np.ndarray]) -> tuple[float, np.ndarray, float, float]:
    """(area, centroid, orientation angle (radians), elongation 0..1) of a region = outline minus holes."""
    keys = ("m00", "m10", "m01", "m20", "m11", "m02")

    def mom(p: np.ndarray) -> dict[str, float]:
        m = cv2.moments(np.asarray(p, np.float32).reshape(-1, 1, 2))
        sgn = 1.0 if m["m00"] >= 0 else -1.0
        return {k: sgn * m[k] for k in keys}

    tot = mom(outline)
    for h in holes:
        mh = mom(h)
        for k in keys:
            tot[k] -= mh[k]
    a = tot["m00"]
    if a <= 1e-12:
        return 0.0, np.asarray(outline, np.float64).mean(axis=0), 0.0, 0.0
    cx, cy = tot["m10"] / a, tot["m01"] / a
    mu20 = tot["m20"] / a - cx * cx
    mu02 = tot["m02"] / a - cy * cy
    mu11 = tot["m11"] / a - cx * cy
    theta = 0.5 * math.atan2(2 * mu11, mu20 - mu02)
    root = math.sqrt(max(0.0, (mu20 - mu02) ** 2 + 4 * mu11 * mu11))
    l1, l2 = (mu20 + mu02 + root) / 2, (mu20 + mu02 - root) / 2
    elong = 1.0 - (l2 / l1) if l1 > 0 else 0.0
    return float(a), np.array([cx, cy]), float(theta), float(elong)


def affine_apply(m: np.ndarray, pts: np.ndarray) -> np.ndarray:
    p = np.asarray(pts, np.float64).reshape(-1, 2)
    return p @ np.asarray(m, np.float64)[:, :2].T + np.asarray(m, np.float64)[:, 2]
