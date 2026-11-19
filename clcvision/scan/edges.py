"""Straight edges and parallel edge pairs (widths) for the auto-detect scan.

LSD line segments on the smoothed mean image are merged when collinear, kept when long (>= 2 x the detection
scale), inside the allowed area and with a consistent step across the line (sampled on both sides at several
points). Pairs of parallel, overlapping edges with opposite step direction become width candidates (strips,
flanges, tabs). Geometry is in crop px.
"""
from __future__ import annotations

import math

import cv2
import numpy as np

from .detect import Raw
from .maps import Maps
from .types import ScanOptions


def sample(img: np.ndarray, xs: np.ndarray, ys: np.ndarray) -> np.ndarray:
    mx = np.asarray(xs, np.float32).reshape(1, -1)
    my = np.asarray(ys, np.float32).reshape(1, -1)
    return cv2.remap(img, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE).ravel()


def _segments(maps: Maps) -> list[list[float]]:
    g8 = np.clip(cv2.GaussianBlur(maps.gray, (0, 0), 1.0) + 0.5, 0, 255).astype(np.uint8)
    try:
        lines = cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD).detect(g8)[0]
    except cv2.error:
        return []
    if lines is None:
        return []
    return [list(map(float, l)) for l in lines.reshape(-1, 4)]


def _merge(segs: list[list[float]], tol_px: float = 2.5, tol_deg: float = 3.0) -> list[list[float]]:
    """Greedy merge of collinear segments (longest first); returns [x1, y1, x2, y2]."""
    segs = sorted(segs, key=lambda s: -math.hypot(s[2] - s[0], s[3] - s[1]))
    out: list[list[float]] = []
    for s in segs:
        x1, y1, x2, y2 = s
        L = math.hypot(x2 - x1, y2 - y1)
        if L < 4:
            continue
        a = math.degrees(math.atan2(y2 - y1, x2 - x1))
        done = False
        for m in out:
            mx1, my1, mx2, my2 = m
            ML = math.hypot(mx2 - mx1, my2 - my1)
            ma = math.degrees(math.atan2(my2 - my1, mx2 - mx1))
            if abs((a - ma + 90.0) % 180.0 - 90.0) > tol_deg:
                continue
            tx, ty = (mx2 - mx1) / ML, (my2 - my1) / ML
            d1 = abs(-(x1 - mx1) * ty + (y1 - my1) * tx)
            d2 = abs(-(x2 - mx1) * ty + (y2 - my1) * tx)
            if max(d1, d2) > tol_px:
                continue
            u1, u2 = (x1 - mx1) * tx + (y1 - my1) * ty, (x2 - mx1) * tx + (y2 - my1) * ty
            lo, hi = min(u1, u2), max(u1, u2)
            if lo > ML + max(8.0, 0.1 * ML) or hi < -max(8.0, 0.1 * ML):
                continue
            nlo, nhi = min(0.0, lo), max(ML, hi)
            m[:] = [mx1 + tx * nlo, my1 + ty * nlo, mx1 + tx * nhi, my1 + ty * nhi]
            done = True
            break
        if not done:
            out.append([x1, y1, x2, y2])
    return out


def _profile(maps: Maps, seg: list[float], frames: bool = False) -> dict[str, float] | None:
    x1, y1, x2, y2 = seg
    L = math.hypot(x2 - x1, y2 - y1)
    tx, ty = (x2 - x1) / L, (y2 - y1) / L
    nx, ny = -ty, tx
    ts = np.linspace(0.12, 0.88, 11)
    px, py = x1 + (x2 - x1) * ts, y1 + (y2 - y1) * ts
    inside = maps.allowed[np.clip(py.astype(int), 0, maps.shape[0] - 1), np.clip(px.astype(int), 0, maps.shape[1] - 1)]
    if inside.mean() < 0.7:
        return None
    d = 3.0
    a = sample(maps.gray, px - d * nx, py - d * ny)
    b = sample(maps.gray, px + d * nx, py + d * ny)
    steps = b - a
    sign = 1.0 if np.median(steps) >= 0 else -1.0
    consistent = float(np.mean(np.sign(steps) == sign))
    out = {"contrast": float(abs(np.median(steps))), "sign": sign, "consistent": consistent, "length": L,
           "nx": nx, "ny": ny, "tx": tx, "ty": ty}
    if frames:
        per = [float(np.median(sample(f, px + d * nx, py + d * ny) - sample(f, px - d * nx, py - d * ny)))
               for f in maps.frames]
        out["per_frame"] = per
    return out


def find_edges(maps: Maps, opts: ScanOptions, max_edges: int = 10, max_pairs: int = 8) -> list[Raw]:
    k = maps.scales["mid"]
    thr = max(opts.min_contrast, opts.min_snr * maps.noise)
    L_min = max(24.0, 2.0 * k)
    merged = _merge(_segments(maps))
    lines = []
    for seg in merged:
        L = math.hypot(seg[2] - seg[0], seg[3] - seg[1])
        if L < 0.6 * L_min:
            continue
        prof = _profile(maps, seg)
        if prof is None or prof["consistent"] < 0.8 or prof["contrast"] < thr:
            continue
        lines.append((seg, prof))
    out: list[Raw] = []
    singles = sorted([l for l in lines if l[1]["length"] >= L_min],
                     key=lambda l: -l[1]["contrast"] * math.sqrt(l[1]["length"]))
    for seg, prof in singles[:max_edges]:
        x1, y1, x2, y2 = seg
        L = prof["length"]
        cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        ang = math.degrees(math.atan2(prof["ny"], prof["nx"]))
        if prof["sign"] < 0:                              # scan towards the bright side: rising edge
            ang = (ang + 180.0) % 360.0
        ang = (ang + 180.0) % 360.0 - 180.0
        w = float(max(16.0, min(0.15 * L, 1.5 * k)))
        shape = {"shape": "rect", "cx": cx, "cy": cy, "w": w, "h": float(min(0.5 * L, 4.0 * k)), "angle_deg": ang}
        box = (int(min(x1, x2)), int(min(y1, y2)), int(abs(x2 - x1)) + 1, int(abs(y2 - y1)) + 1)
        out.append(Raw("edge", "none", shape, box, None, L, prof["contrast"],
                       {"segment": [x1, y1, x2, y2], "length_px": L, "contrast": prof["contrast"],
                        "polarity": "rising", "consistent": prof["consistent"]}))
    pairs = []
    for i in range(len(lines)):
        sa, pa = lines[i]
        for j in range(i + 1, len(lines)):
            sb, pb = lines[j]
            aa = math.degrees(math.atan2(pa["ty"], pa["tx"]))
            ab = math.degrees(math.atan2(pb["ty"], pb["tx"]))
            if abs((aa - ab + 90.0) % 180.0 - 90.0) > 4.0:
                continue
            tx, ty, nx, ny = pa["tx"], pa["ty"], pa["nx"], pa["ny"]
            ox, oy = sa[0], sa[1]
            ub = sorted([(sb[0] - ox) * tx + (sb[1] - oy) * ty, (sb[2] - ox) * tx + (sb[3] - oy) * ty])
            lo, hi = max(0.0, ub[0]), min(pa["length"], ub[1])
            overlap = hi - lo
            if overlap < 0.5 * min(pa["length"], pb["length"]) or overlap < 0.6 * L_min:
                continue
            mid_b = ((sb[0] + sb[2]) / 2 - ox, (sb[1] + sb[3]) / 2 - oy)
            sep = mid_b[0] * nx + mid_b[1] * ny                 # signed distance of b from a along a's normal
            if not 4.0 <= abs(sep) <= 2.0 * k:
                continue
            sgn_b = pb["sign"] * (1.0 if pb["nx"] * nx + pb["ny"] * ny > 0 else -1.0)  # b's step along a's normal
            if sgn_b == pa["sign"]:
                continue                                         # same step direction: not a strip
            u = (lo + hi) / 2.0
            ax, ay = ox + tx * u, oy + ty * u
            cx, cy = ax + nx * sep / 2.0, ay + ny * sep / 2.0
            dirx, diry = (nx, ny) if sep > 0 else (-nx, -ny)
            first = pa["sign"] * (1.0 if sep > 0 else -1.0)      # step of the first edge along the scan direction
            ang = math.degrees(math.atan2(diry, dirx))
            margin = max(4.0, min(0.5 * abs(sep), 8.0))
            shape = {"shape": "rect", "cx": cx, "cy": cy, "w": abs(sep) + 2 * margin,
                     "h": float(min(0.5 * overlap, 4.0 * k)), "angle_deg": ang}
            xs = [sa[0], sa[2], sb[0], sb[2]]
            ys = [sa[1], sa[3], sb[1], sb[3]]
            box = (int(min(xs)), int(min(ys)), int(max(xs) - min(xs)) + 1, int(max(ys) - min(ys)) + 1)
            contrast = min(pa["contrast"], pb["contrast"])
            pairs.append(Raw("edge_pair", "bright" if first > 0 else "dark", shape, box, None, abs(sep) * overlap,
                             contrast, {"width_px": abs(sep), "overlap_px": overlap, "contrast": contrast,
                                        "polarity_start": "rising" if first > 0 else "falling",
                                        "polarity_end": "falling" if first > 0 else "rising",
                                        "segments": [sa, sb]}))
    pairs.sort(key=lambda p: -p.strength * math.sqrt(p.metrics["overlap_px"]))
    kept: list[Raw] = []
    for p in pairs:
        if any(abs(p.shape["cx"] - q.shape["cx"]) < 0.5 * q.shape["h"] and abs(p.shape["cy"] - q.shape["cy"]) <
               0.5 * q.shape["h"] for q in kept):
            continue
        kept.append(p)
        if len(kept) >= max_pairs:
            break
    return out + kept
