"""Candidate stage of the auto-detect scan: raw feature candidates from the pixel maps.

All geometry here is in CROP pixels (Maps.x0 / Maps.y0 offset); score.py measures, scores and converts to image px.

* blobs: connected components of the detection-scale white (bright) / black (dark) top-hat above
  max(min_contrast, min_snr * noise), with a seed peak of 1.6 x that (hysteresis); oriented extents from second
  moments; compact blobs, slots (elongated, well filled) and circles (round, large enough) are told apart,
* slot groups: parallel slots of similar length side by side (vents, grilles) -> one candidate,
* labels: bright, low-chroma, rectangular regions of the large-scale top-hat with some inner texture,
* codes: zxing-cpp on the region (and 3x enlarged on label candidates),
* colours: chromatically distinct regions, plus the part's own colour on its largest flat area.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np
import zxingcpp

from .maps import Maps, odd
from .types import ScanOptions


@dataclass
class Raw:
    kind: str
    polarity: str                               # bright | dark | none
    shape: dict[str, Any]                       # pixel geometry (crop px)
    box: tuple[int, int, int, int]              # x, y, w, h of the feature (crop px)
    mask: np.ndarray | None                     # bool feature pixels inside box
    area: float
    strength: float                             # detector response, for pre-ranking only
    metrics: dict[str, Any] = field(default_factory=dict)
    members: list["Raw"] = field(default_factory=list)


def oriented(sub: np.ndarray, x: int, y: int) -> dict[str, float]:
    """Principal-axis extents of a pixel set: centre, long/short size, axis angle (deg, image frame)."""
    ys, xs = np.nonzero(sub)
    px, py = xs.astype(np.float64) + x, ys.astype(np.float64) + y
    mx, my = px.mean(), py.mean()
    dx, dy = px - mx, py - my
    mu20, mu02, mu11 = float((dx * dx).mean()), float((dy * dy).mean()), float((dx * dy).mean())
    theta = 0.5 * math.atan2(2.0 * mu11, mu20 - mu02)
    c, s = math.cos(theta), math.sin(theta)
    u, v = dx * c + dy * s, -dx * s + dy * c
    lu, hu, lv, hv = u.min() - 0.5, u.max() + 0.5, v.min() - 0.5, v.max() + 0.5
    mu_, mv_ = (lu + hu) / 2.0, (lv + hv) / 2.0
    return {"cx": mx + c * mu_ - s * mv_, "cy": my + s * mu_ + c * mv_, "long": hu - lu, "short": hv - lv,
            "axis_deg": math.degrees(theta), "mx": mx, "my": my}


def circularity(sub: np.ndarray) -> tuple[float, float]:
    """(4 pi A / P^2 of the outer contour, filled contour area)."""
    cs, _ = cv2.findContours(sub.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not cs:
        return 0.0, 0.0
    c = max(cs, key=cv2.contourArea)
    a = cv2.contourArea(c) + 0.5 * cv2.arcLength(c, True)      # pixel-centre contour: add half a pixel rim
    p = max(cv2.arcLength(c, True) + math.pi, 1.0)
    return float(min(1.0, 4.0 * math.pi * a / (p * p))), float(a)


def rect_shape(o: dict[str, float], pad: float = 0.0, axis_aligned: bool = False) -> dict[str, Any]:
    ang = 0.0 if axis_aligned else float(o["axis_deg"])
    return {"shape": "rect", "cx": float(o["cx"]), "cy": float(o["cy"]), "w": float(o["long"] + 2 * pad),
            "h": float(o["short"] + 2 * pad), "angle_deg": ang}


def _components(hat: np.ndarray, allowed: np.ndarray, thr: float, seed: float, a_min: float, a_max: float):
    binm = np.where((hat >= thr) & allowed, 1, 0).astype(np.uint8)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(binm, connectivity=8)
    out = []
    for i in range(1, n):
        x, y, w, h, area = (int(v) for v in stats[i])
        if area < a_min or area > a_max:
            continue
        sub = labels[y:y + h, x:x + w] == i
        vals = hat[y:y + h, x:x + w][sub]
        peak = float(vals.max())
        if peak < seed:
            continue
        out.append((x, y, w, h, area, sub, peak, float(vals.mean())))
    return out


def find_blobs(maps: Maps, opts: ScanOptions) -> list[Raw]:
    """Bright and dark compact blobs, slots and circles from the small- and detection-scale top-hats (the small
    scale separates narrow features that touch a large dark / bright area at the detection scale)."""
    thr = max(opts.min_contrast, opts.min_snr * maps.noise)
    out: list[Raw] = []
    for scale, k, top, black in (("small", maps.scales["small"], maps.tophat_small, maps.blackhat_small),
                                 ("mid", maps.scales["mid"], maps.tophat, maps.blackhat)):
        out += _blobs_at(maps, scale, k, top, black, thr)
    # large scale: only compact, well-filled features too big for the detection scale (a clip in a small region)
    km = maps.scales["mid"]
    for b in _blobs_at(maps, "large", maps.scales["large"], maps.tophat_large, maps.blackhat_large, thr):
        if b.kind != "slot" and b.area > 1.3 * km * km and b.metrics["fill"] >= 0.6 and b.metrics["elong"] < 2.0:
            out.append(b)
    return out


def _blobs_at(maps: Maps, scale: str, k: int, top: np.ndarray, black: np.ndarray, thr: float) -> list[Raw]:
    a_min, a_max = max(8.0, (k / 7.0) ** 2), 1.3 * k * k
    min_circle_d = max(12.0, 0.5 * maps.scales["mid"])
    out: list[Raw] = []
    for polarity, hat in (("bright", top), ("dark", black)):
        for x, y, w, h, area, sub, peak, mean in _components(hat, maps.allowed, thr, 1.6 * thr, a_min,
                                                              a_max * 1.8):
            if x <= 0 or y <= 0 or x + w >= maps.shape[1] or y + h >= maps.shape[0]:
                continue                                     # cut by the crop: not a whole feature
            o = oriented(sub, x, y)
            long_, short = max(o["long"], 1.0), max(o["short"], 1.0)
            elong, fill = long_ / short, area / (long_ * short)
            circ, filled = circularity(sub)
            m = {"elong": elong, "fill": fill, "circularity": circ, "peak": peak, "hat_mean": mean,
                 "long_px": long_, "short_px": short, "axis_deg": o["axis_deg"], "scale": scale}
            if elong >= 2.5 and fill >= 0.45 and short <= 0.9 * k:
                out.append(Raw("slot", polarity, rect_shape(o), (x, y, w, h), sub, area, mean, m))
            elif elong < 2.5 and fill >= 0.35 and area <= a_max:
                d = 2.0 * math.sqrt(max(filled, area) / math.pi)
                if circ >= 0.8 and elong <= 1.3 and d >= min_circle_d:
                    shape = {"shape": "circle", "cx": o["mx"], "cy": o["my"], "r": d / 2.0}
                    out.append(Raw("circle", polarity, shape, (x, y, w, h), sub, area, mean, {**m, "d_px": d}))
                else:
                    out.append(Raw(polarity + "_blob", polarity, rect_shape(o, axis_aligned=elong < 1.3),
                                   (x, y, w, h), sub, area, mean, m))
    return out


# ------------------------------------------------------------------------------------------------- slot groups
def _angle_diff(a: float, b: float) -> float:
    return abs((a - b + 90.0) % 180.0 - 90.0)


def group_slots(slots: list[Raw], min_members: int = 3) -> tuple[list[Raw], set[int]]:
    """Union parallel slots of similar length that sit side by side; groups of >= min_members become one
    slot_group candidate. Returns (groups, indexes of the grouped slots)."""
    n = len(slots)
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(n):
        a = slots[i]
        for j in range(i + 1, n):
            b = slots[j]
            if a.polarity != b.polarity or _angle_diff(a.metrics["axis_deg"], b.metrics["axis_deg"]) > 12.0:
                continue
            la, lb = a.metrics["long_px"], b.metrics["long_px"]
            if max(la, lb) / min(la, lb) > 1.7:
                continue
            t = math.radians(a.metrics["axis_deg"])
            dx, dy = b.shape["cx"] - a.shape["cx"], b.shape["cy"] - a.shape["cy"]
            u, v = dx * math.cos(t) + dy * math.sin(t), -dx * math.sin(t) + dy * math.cos(t)
            if abs(u) > 0.5 * max(la, lb):
                continue
            if abs(v) > max(3.5 * max(a.metrics["short_px"], b.metrics["short_px"]), 0.9 * min(la, lb)):
                continue
            parent[find(i)] = find(j)
    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    out, used = [], set()
    for idx in groups.values():
        if len(idx) < min_members:
            continue
        members = [slots[i] for i in idx]
        used.update(idx)
        x0 = min(s.box[0] for s in members)
        y0 = min(s.box[1] for s in members)
        x1 = max(s.box[0] + s.box[2] for s in members)
        y1 = max(s.box[1] + s.box[3] for s in members)
        sub = np.zeros((y1 - y0, x1 - x0), bool)
        for s in members:
            bx, by, bw, bh = s.box
            sub[by - y0:by - y0 + bh, bx - x0:bx - x0 + bw] |= s.mask
        o = oriented(sub, x0, y0)
        axis = float(np.median([s.metrics["axis_deg"] for s in members]))
        o["axis_deg"] = axis                      # align the box with the slots, not the group
        t = math.radians(axis)
        ys, xs = np.nonzero(sub)
        px, py = xs + x0 - o["mx"], ys + y0 - o["my"]
        u, v = px * math.cos(t) + py * math.sin(t), -px * math.sin(t) + py * math.cos(t)
        lu, hu, lv, hv = u.min() - 0.5, u.max() + 0.5, v.min() - 0.5, v.max() + 0.5
        o["cx"] = o["mx"] + math.cos(t) * (lu + hu) / 2 - math.sin(t) * (lv + hv) / 2
        o["cy"] = o["my"] + math.sin(t) * (lu + hu) / 2 + math.cos(t) * (lv + hv) / 2
        o["long"], o["short"] = hu - lu, hv - lv
        vs = sorted(-(s.shape["cx"] - o["cx"]) * math.sin(t) + (s.shape["cy"] - o["cy"]) * math.cos(t)
                    for s in members)
        pitch = float(np.median(np.diff(vs))) if len(vs) > 1 else 0.0
        areas = [s.area for s in members]
        m = {"count": len(members), "pitch_px": pitch, "slot_area_px": float(np.median(areas)),
             "slot_area_min_px": float(min(areas)), "slot_area_max_px": float(max(areas)),
             "slot_long_px": float(np.median([s.metrics["long_px"] for s in members])),
             "slot_short_px": float(np.median([s.metrics["short_px"] for s in members])), "axis_deg": axis}
        out.append(Raw("slot_group", members[0].polarity, rect_shape(o), (x0, y0, x1 - x0, y1 - y0), sub,
                       float(sub.sum()), float(np.mean([s.strength for s in members])), m, members))
    return out, used


# ------------------------------------------------------------------------------------------------- labels
def find_labels(maps: Maps, opts: ScanOptions) -> list[Raw]:
    """Bright, near-neutral, rectangular regions with inner texture (printed labels, stickers)."""
    k = maps.scales["mid"]
    thr = max(30.0, 8.0 * maps.noise, opts.min_contrast * 2)
    binm = np.where((maps.tophat_large >= thr) & maps.allowed, 255, 0).astype(np.uint8)
    kc = odd(max(3, maps.scales["small"] / 4))
    binm = cv2.morphologyEx(binm, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (kc, kc)))
    region_area = float(np.count_nonzero(maps.region))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(binm, connectivity=8)
    out = []
    for i in range(1, n):
        x, y, w, h, area = (int(v) for v in stats[i])
        if area < max(120.0, 0.36 * k * k) or area > 0.08 * region_area:
            continue
        if x <= 0 or y <= 0 or x + w >= maps.shape[1] or y + h >= maps.shape[0]:
            continue
        sub = labels[y:y + h, x:x + w] == i
        cs, _ = cv2.findContours(sub.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        filled = np.zeros_like(sub, np.uint8)
        cv2.drawContours(filled, cs, -1, 1, thickness=-1)
        fsub = filled > 0
        o = oriented(fsub, x, y)
        long_, short = max(o["long"], 1.0), max(o["short"], 1.0)
        (_, _), (rw, rh), _ = cv2.minAreaRect(max(cs, key=cv2.contourArea))
        rectangularity = float(fsub.sum()) / max(1.0, (rw + 1.0) * (rh + 1.0))
        if rectangularity < 0.7 or long_ / short > 5.0 or short < 6 or long_ < 1.2 * k:
            continue
        lab = maps.lab[y:y + h, x:x + w][fsub]
        chroma = float(np.median(np.hypot(lab[:, 1], lab[:, 2])))
        g = maps.gray[y:y + h, x:x + w]
        inner = cv2.erode(filled, np.ones((3, 3), np.uint8), iterations=max(1, int(short // 8))) > 0
        if inner.sum() < 20 or chroma > 18.0:
            continue
        vals = g[inner]
        hi = float(np.percentile(vals, 90))
        dark = (g < hi - max(12.0, 5.0 * maps.noise)) & inner
        nl, dlab, dstats, _ = cv2.connectedComponentsWithStats(dark.astype(np.uint8), connectivity=8)
        nd = nl
        texture = float(np.std(vals))
        dark_frac = float(dark.sum()) / float(inner.sum())
        surround = float(np.median(g[~fsub])) if (~fsub).any() else float(vals.min())
        textured = nd - 1 >= 3 and 0.03 <= dark_frac <= 0.75
        if textured:
            # a clip / latch: one dominant elongated slot in the middle (plus rim specks) - not print
            j = 1 + int(np.argmax(dstats[1:, cv2.CC_STAT_AREA]))
            share = float(dstats[j, cv2.CC_STAT_AREA]) / max(1.0, float(dstats[1:, cv2.CC_STAT_AREA].sum()))
            od = oriented(dlab == j, x, y)
            off = math.hypot(od["mx"] - o["mx"], od["my"] - o["my"])
            if share >= 0.5 and od["long"] / max(od["short"], 1.0) >= 2.5 and off <= 0.2 * long_:
                textured = False
        white = float(np.mean(vals >= hi - max(25.0, 6.0 * maps.noise)))
        if not textured or white < 0.3 or hi < surround + max(40.0, 10.0 * maps.noise):
            continue
        m = {"rectangularity": rectangularity, "chroma": chroma, "texture": texture, "dark_parts": nd - 1,
             "dark_frac": dark_frac, "long_px": long_, "short_px": short, "axis_deg": o["axis_deg"],
             "white": hi}
        out.append(Raw("label", "bright", rect_shape(o), (x, y, w, h), fsub, float(fsub.sum()),
                       float(maps.tophat_large[y:y + h, x:x + w][fsub].mean()), m))
    return out


# ------------------------------------------------------------------------------------------------- codes
def _format_name(fmt: Any) -> str:
    name = getattr(fmt, "name", None)
    return str(name) if name else str(fmt).split(".")[-1]


def _decode(gray8: np.ndarray, scale: float, ox: float, oy: float) -> list[tuple[str, str, np.ndarray]]:
    try:
        found = zxingcpp.read_barcodes(gray8)
    except Exception:          # noqa: BLE001 - a decoder hiccup must not abort the scan
        return []
    out = []
    for b in found:
        if not getattr(b, "valid", True) or not b.text:
            continue
        p = b.position
        pts = np.array([[p.top_left.x, p.top_left.y], [p.top_right.x, p.top_right.y],
                        [p.bottom_right.x, p.bottom_right.y], [p.bottom_left.x, p.bottom_left.y]], np.float64)
        out.append((b.text, _format_name(b.format), pts / scale + np.array([ox, oy])))
    return out


def find_codes(maps: Maps, labels: list[Raw]) -> list[Raw]:
    g8 = np.clip(maps.gray + 0.5, 0, 255).astype(np.uint8)
    ys, xs = np.nonzero(maps.region)
    rx0, ry0, rx1, ry1 = int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1
    hits = _decode(np.ascontiguousarray(g8[ry0:ry1, rx0:rx1]), 1.0, rx0, ry0)
    for lab in labels:
        x, y, w, h = lab.box
        if any(x <= pts[:, 0].mean() <= x + w and y <= pts[:, 1].mean() <= y + h for _, _, pts in hits):
            continue
        p = int(0.3 * max(w, h)) + 4
        X0, Y0 = max(0, x - p), max(0, y - p)
        X1, Y1 = min(g8.shape[1], x + w + p), min(g8.shape[0], y + h + p)
        crop = g8[Y0:Y1, X0:X1]
        if crop.size == 0:
            continue
        f = 3.0 if max(crop.shape) < 400 else 1.0
        big = cv2.resize(crop, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC) if f > 1 else crop
        hits += _decode(np.ascontiguousarray(big), f, X0, Y0)
    out, seen = [], []
    for text, fmt, pts in hits:
        c = pts.mean(axis=0)
        if any(np.hypot(*(c - s)) < 8 for s in seen):
            continue
        seen.append(c)
        rect = cv2.minAreaRect(pts.astype(np.float32))
        (cx, cy), (rw, rh), ang = rect
        x0, y0 = np.floor(pts.min(axis=0)).astype(int)
        x1, y1 = np.ceil(pts.max(axis=0)).astype(int)
        side = max(rw, rh)
        module = side / 18.0 if fmt in ("DataMatrix", "QRCode", "Aztec", "MicroQRCode") else 0.0
        box = (int(x0), int(y0), int(max(1, x1 - x0)), int(max(1, y1 - y0)))
        shape = {"shape": "polygon", "points": [[float(a), float(b)] for a, b in pts]}
        out.append(Raw("code", "none", shape, box, None, float(max(rw, 1) * max(rh, 1)), 100.0,
                       {"text": text, "format": fmt, "side_px": float(side), "module_px_est": module,
                        "rect": [float(cx), float(cy), float(rw), float(rh), float(ang)]}))
    return out


# ------------------------------------------------------------------------------------------------- colours
def _inscribed(mask: np.ndarray) -> tuple[float, float, float]:
    """Centre and radius of the largest inscribed circle of a binary mask (distance transform)."""
    dt = cv2.distanceTransform(np.pad(mask.astype(np.uint8), 1), cv2.DIST_L2, 5)[1:-1, 1:-1]
    idx = int(np.argmax(dt))
    y, x = divmod(idx, dt.shape[1])
    return float(x), float(y), float(dt[y, x])


def find_colours(maps: Maps, opts: ScanOptions) -> list[Raw]:
    """The part colour on its largest flat area, and chromatically distinct regions."""
    k = maps.scales["mid"]
    thr = max(opts.min_contrast, opts.min_snr * maps.noise)
    part = maps.part > 0
    flat = part & (maps.hat_max < 0.6 * thr) & (maps.grad < max(3.0, 2.5 * maps.noise))
    flat = cv2.erode(flat.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    out: list[Raw] = []
    unclipped = maps.bgr.max(axis=2) < 250
    if flat.sum() > 400:
        usable = flat & unclipped
        x, y, r = _inscribed(usable)
        # prefer a flat pad enclosed by features (a panel inside a groove) when it is nearly as large
        n, lab_img, stats, _ = cv2.connectedComponentsWithStats(usable.astype(np.uint8), connectivity=8)
        edge = cv2.dilate(np.where(part, 0, 255).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
        best = None
        for i in range(1, n):
            bx, by, bw, bh, area = (int(v) for v in stats[i])
            if area < 0.3 * np.pi * (0.5 * r) ** 2:
                continue
            comp = lab_img[by:by + bh, bx:bx + bw] == i
            if np.any(comp & edge[by:by + bh, bx:bx + bw]):
                continue
            ex, ey, er = _inscribed(comp)
            compact = math.pi * er * er / float(area)         # ~0.8-0.9 for a square / round pad
            if er >= 0.45 * r and compact >= 0.5 and (best is None or er > best[2]):
                best = (ex + bx, ey + by, er)
        if best is not None:
            x, y, r = best
        if r >= max(4.0, 0.12 * k):
            side = 1.3 * r
            lab = maps.lab[int(y), int(x)]
            shape = {"shape": "rect", "cx": x, "cy": y, "w": side, "h": side, "angle_deg": 0.0}
            box = (int(x - side / 2), int(y - side / 2), int(math.ceil(side)), int(math.ceil(side)))
            out.append(Raw("colour", "none", shape, box, None, side * side, r,
                           {"role": "part", "radius_px": r, "lab": [float(v) for v in maps.part_lab],
                            "chroma": float(math.hypot(lab[1], lab[2]))}))
    chroma_de = np.linalg.norm(maps.lab[:, :, 1:] - maps.part_lab[None, None, 1:], axis=2)
    inside = cv2.erode(maps.part, np.ones((5, 5), np.uint8), iterations=2) > 0
    distinct = ((chroma_de >= 12.0) & inside & (maps.grad < max(6.0, 4.0 * maps.noise))).astype(np.uint8)
    distinct = cv2.morphologyEx(distinct, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(distinct, connectivity=8)
    region_area = float(np.count_nonzero(maps.region))
    for i in range(1, n):
        x, y, w, h, area = (int(v) for v in stats[i])
        if area < max(150.0, 0.002 * region_area):
            continue
        sub = labels[y:y + h, x:x + w] == i
        cx, cy, r = _inscribed(sub)
        if r < 4.0:
            continue
        cx, cy = cx + x, cy + y
        side = 1.3 * r
        lab = maps.lab[y:y + h, x:x + w][sub].mean(axis=0)
        shape = {"shape": "rect", "cx": cx, "cy": cy, "w": side, "h": side, "angle_deg": 0.0}
        out.append(Raw("colour", "none", shape, (x, y, w, h), sub, float(area),
                       float(chroma_de[y:y + h, x:x + w][sub].mean()),
                       {"role": "distinct", "radius_px": r, "lab": [float(v) for v in lab],
                        "chroma": float(math.hypot(lab[1], lab[2]))}))
    return out
