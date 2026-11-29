"""One-click builder: put the hole checks of a close-up on the holes themselves (lane LABEL, 2026-11-28).

Why: on the live RH arch panel (build c20261128-152614, No.102 'auto, label') every mounting-hole window sat 45-80 px
beside its hole, on flat plastic: the drawing's pose from identify was 25-35 px off on the overview for the lower rail
("the drawing fits the part in two places about equally"), and refine_site only searches 3 radii. The open-area check
then measured sensor noise round a threshold equal to the plastic's grey (26 vs 28.5): 36-61 % on a good part, 4 of 20
good triggers NG for hole 3 - and a blocked hole would not have been caught either.

refine_holes moves ALL hole sites of a close-up together first (one translation, the drawing's pose error is common to
them), then each one locally, onto the position that looks most like a hole of its size:

    hole score = |mean grey of the inner disc (0.6 r) - mean grey of the ring (1.3-1.9 r)| / (sd ring + sd disc + 4)

A real opening is a uniform disc inside a uniform ring of a different grey; an edge or a texture has a ring that is not
uniform, so it scores low (an unnormalised contrast picks the rail's edge against the filter instead). Validated on the
live pictures: the new build's sites move by (-76, -13) px onto the five holes; the old No.102's hand-checked sites move
by (2, -3) px. A hole whose best score stays below HOLE_MIN_SCORE is not seen in the close-up: its check is left out
with the reason rather than measuring nothing (hole_window_ok also refuses a window whose inside and ring have the same
grey: no opening to judge).
"""
from __future__ import annotations

import math
from typing import Any

import cv2
import numpy as np

HOLE_MIN_SCORE = 0.45        # live: refined holes 0.61-2.57, flat plastic 0.07-0.43
SCALE_GAIN = 1.1            # a fitted pattern scale must beat the unscaled fit by this factor
FIT_RATIO = 1.2             # ... and its own next-best move by this factor (live 19:xx build: 1.25 vs 1.02)
SCALES = tuple(round(1.0 + 0.01 * i, 2) for i in range(-8, 13))   # pattern size 0.92-1.12 of the prediction
PEAK_RATIO = 1.3             # the common move is taken only when it beats every other candidate move by this factor
MOVE_MIN_MEDIAN = 0.6        # ... and its median hole score reaches this (live: true moves 1.07-1.21, aliases <= 0.91)
# (live 2026-11-28 15:47 build: the windows were already near the holes and the filter's pleat grid behind the rail
# offered a move of (59, 61) px scoring 4.59 against 4.00 for the next one - ambiguous, so not taken; the first build's
# true move (-76, -13) scored 5.37 against 3.80)
HOLE_MIN_CONTRAST = 8.0      # grey levels between the inside and the ring of a hole window (live bad window: 30 vs 27)
SEARCH_FRACTION = 0.065      # joint search: +- this share of the picture width (125 px at 1920), at least 4 radii


def _disk(r: float) -> np.ndarray:
    k = int(math.ceil(r))
    y, x = np.ogrid[-k:k + 1, -k:k + 1]
    m = (x * x + y * y <= r * r).astype(np.float32)
    return m / max(m.sum(), 1.0)


def _ring(r1: float, r2: float) -> np.ndarray:
    k = int(math.ceil(r2))
    y, x = np.ogrid[-k:k + 1, -k:k + 1]
    d2 = x * x + y * y
    m = ((d2 >= r1 * r1) & (d2 <= r2 * r2)).astype(np.float32)
    return m / max(m.sum(), 1.0)


def hole_score_map(gray: np.ndarray, r: float) -> np.ndarray:
    """Hole score (module text) at every pixel for holes of radius r px."""
    g = gray.astype(np.float32)
    g2 = g * g
    kd, kr = _disk(max(1.0, 0.6 * r)), _ring(1.3 * r, 1.9 * r)
    a = cv2.filter2D(g, -1, kd, borderType=cv2.BORDER_REPLICATE)
    b = cv2.filter2D(g, -1, kr, borderType=cv2.BORDER_REPLICATE)
    sd_in = np.sqrt(np.maximum(cv2.filter2D(g2, -1, kd, borderType=cv2.BORDER_REPLICATE) - a * a, 0.0))
    sd_ring = np.sqrt(np.maximum(cv2.filter2D(g2, -1, kr, borderType=cv2.BORDER_REPLICATE) - b * b, 0.0))
    return np.abs(a - b) / (sd_ring + sd_in + 4.0)


def refine_holes(img: np.ndarray, holes: dict[str, tuple[float, float, float]], search_px: float | None = None,
                 centre: tuple[float, float] | None = None) -> tuple[dict[str, dict[str, Any]], tuple[int, int]]:
    """holes: id -> (x, y, r px) predicted in the close-up. Returns ({id: {x, y, score, score_before, found}},
    (dx, dy) of the common move). The common move is taken only when it is clear (its median hole score reaches
    MOVE_MIN_MEDIAN, beats the prediction by 20 % and every other candidate move by PEAK_RATIO); otherwise (0, 0) and
    each window only looks within 1.5 radii of its prediction."""
    if not holes:
        return {}, (0, 0)
    g = img if img.ndim == 2 else cv2.cvtColor(img[..., :3], cv2.COLOR_BGR2GRAY)
    g = cv2.GaussianBlur(g.astype(np.float32), (0, 0), 1.0)
    h, w = g.shape
    rmax = max(r for _x, _y, r in holes.values())
    s = int(round(max(4.0 * rmax, search_px if search_px is not None else SEARCH_FRACTION * w)))
    maps = {k: hole_score_map(g, r) for k, (_x, _y, r) in holes.items()}
    pads = {k: cv2.copyMakeBorder(maps[k], s, s, s, s, cv2.BORDER_CONSTANT, value=0) for k in holes}
    ccx, ccy = centre if centre is not None else ((w - 1) / 2.0, (h - 1) / 2.0)   # the zoom's centre (crops: pass it)
    # lane LABEL (2026-11-28 19:xx): the drawing's hole pattern can also be the wrong SIZE in the close-up (the PTZ model's
    # magnification is off: live zoom 3905, holes 5 -> 4 predicted 379 px apart, 405 px in the picture) - then no single
    # move fits all holes. The common fit searches the scale about the picture centre (SCALES) as well as the move.
    best_fit: tuple[float, float, int, int, np.ndarray] | None = None
    unit_fit: tuple[float, float, int, int, np.ndarray] | None = None
    for sc in SCALES:
        patches = []
        for k, (x, y, _r) in holes.items():
            xi, yi = int(round(ccx + sc * (x - ccx))), int(round(ccy + sc * (y - ccy)))
            if not (0 <= xi < w and 0 <= yi < h):
                continue
            patches.append(pads[k][yi:yi + 2 * s + 1, xi:xi + 2 * s + 1])
        if not patches:
            continue
        # the MEDIAN hole score of all windows at each common move: one strong hole (or one bright pleat of the
        # filter) cannot carry a move the other holes do not agree with (a sum let a single hole win, live 16:22)
        acc_s = np.median(np.stack(patches), axis=0).astype(np.float32)
        iy, ix = np.unravel_index(int(np.argmax(acc_s)), acc_s.shape)
        if sc == 1.0:
            unit_fit = (float(acc_s[iy, ix]), 1.0, int(ix), int(iy), acc_s)
        if best_fit is None or float(acc_s[iy, ix]) > best_fit[0] + 1e-6 or \
                (abs(float(acc_s[iy, ix]) - best_fit[0]) <= 1e-6 and abs(sc - 1.0) < abs(best_fit[1] - 1.0)):
            best_fit = (float(acc_s[iy, ix]), float(sc), int(ix), int(iy), acc_s)
    if best_fit is None:
        return {}, (0, 0)
    def _clear(fit: tuple[float, float, int, int, np.ndarray], ratio: float) -> bool:
        v, _sc, jx, jy, a = fit
        r2 = a.copy()
        cv2.circle(r2, (int(jx), int(jy)), int(max(15.0, rmax)), -1.0, -1)
        return v >= MOVE_MIN_MEDIAN and v >= ratio * float(r2.max()) and v >= 1.2 * float(a[s, s]) + 1e-6
    if unit_fit is not None and (best_fit[1] == 1.0 or _clear(unit_fit, PEAK_RATIO)
                                 or best_fit[0] < SCALE_GAIN * unit_fit[0]):
        best_fit = unit_fit            # the plain move when it is clear; a scale only when it fits clearly better
    best, scale, ix, iy, acc = best_fit
    dx, dy = int(ix - s), int(iy - s)
    rest = acc.copy()
    cv2.circle(rest, (int(ix), int(iy)), int(max(15.0, rmax)), -1.0, -1)
    second = float(rest.max())
    at0 = float(acc[s, s])
    if best < MOVE_MIN_MEDIAN or best < (PEAK_RATIO if scale == 1.0 else FIT_RATIO) * second or best < 1.2 * at0 + 1e-6:
        dx, dy, scale = 0, 0, 1.0                     # no clear common fit: each window only looks round itself
    holes_in = holes
    holes = {k: (ccx + scale * (x - ccx), ccy + scale * (y - ccy), r) for k, (x, y, r) in holes_in.items()}
    if scale != 1.0:
        mx = float(np.mean([holes[k][0] - holes_in[k][0] for k in holes])) + dx
        my = float(np.mean([holes[k][1] - holes_in[k][1] for k in holes])) + dy
        move_report = (int(round(mx)), int(round(my)))
    else:
        move_report = (dx, dy)
    out: dict[str, dict[str, Any]] = {}
    for k, (x, y, r) in holes.items():
        m = maps[k]
        cx, cy = x + dx, y + dy
        rr = int(math.ceil(1.5 * r))
        x0, y0 = int(max(0, cx - rr)), int(max(0, cy - rr))
        x1, y1 = int(min(w, cx + rr + 1)), int(min(h, cy + rr + 1))
        xi, yi = int(min(max(round(x), 0), w - 1)), int(min(max(round(y), 0), h - 1))
        before = float(m[yi, xi])
        if x1 - x0 < 2 or y1 - y0 < 2:
            out[k] = {"x": x, "y": y, "score": before, "score_before": before, "found": before >= HOLE_MIN_SCORE}
            continue
        sub = m[y0:y1, x0:x1]
        jy, jx = np.unravel_index(int(np.argmax(sub)), sub.shape)
        sc = float(sub[jy, jx])
        out[k] = {"x": float(x0 + jx), "y": float(y0 + jy), "score": round(sc, 3), "score_before": round(before, 3),
                  "found": sc >= HOLE_MIN_SCORE, "scale": round(scale, 3)}
    return out, move_report


def hole_window_ok(inside_grey: float, ring_grey: float) -> bool:
    """Does a hole window show an opening at all (inside and ring differ by HOLE_MIN_CONTRAST grey levels)?"""
    return abs(float(inside_grey) - float(ring_grey)) >= HOLE_MIN_CONTRAST
