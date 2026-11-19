"""Measure the raw candidates on every frame, score them, remove duplicates and name them.

Score (0..1) = SNR^0.4 * size^0.15 * stability^0.25 * distinctness^0.2 with
  SNR          1 - exp(-snr / 10), snr = |feature - surround| / single-frame noise (median in the ROI),
  size         log of the area over the smallest detectable blob, saturating at 100 x,
  stability    share of frames where the feature passes the detection threshold, reduced by the frame-to-frame
               variation of its contrast (exposure drift, flicker, vibration),
  distinctness contrast against contrast plus the texture of the surround (a clip on a smooth panel beats a
               speck on carpet).
The tool-relevant measurements (presence thresholds, area shares, slot counts, colours) are taken here, per frame,
so proposals (scan.propose) are a pure function of the candidates and the program scale.
"""
from __future__ import annotations

import math
from typing import Any

import cv2
import numpy as np
import zxingcpp

from .detect import Raw, _format_name
from .edges import _profile
from .maps import Maps
from .types import Candidate, ScanOptions

BASE_NAMES = {"bright_blob": "Clip", "dark_blob": "Hole", "slot_group": "Vent", "edge": "Edge", "edge_pair": "Width",
              "code": "Code", "label": "Label", "colour": "Colour region", "locator": "Part locator"}
KIND_CAPS = {"edge": 4, "edge_pair": 3, "colour": 4, "circle": 12, "code": 6, "label": 6, "slot_group": 12}


def _clip_box(x0: float, y0: float, x1: float, y1: float, shape: tuple[int, int]) -> tuple[int, int, int, int]:
    h, w = shape
    return (int(max(0, math.floor(x0))), int(max(0, math.floor(y0))), int(min(w, math.ceil(x1))),
            int(min(h, math.ceil(y1))))


def rect_mask(shape_px: dict[str, Any], box: tuple[int, int, int, int]) -> np.ndarray:
    """bool mask of a (rotated) rect / circle shape over box (x0, y0, x1, y1), same pixel-centre convention."""
    x0, y0, x1, y1 = box
    yy, xx = np.mgrid[y0:y1, x0:x1].astype(np.float32)
    if shape_px["shape"] == "circle":
        return (xx - shape_px["cx"]) ** 2 + (yy - shape_px["cy"]) ** 2 <= shape_px["r"] ** 2
    t = math.radians(shape_px.get("angle_deg", 0.0))
    dx, dy = xx - shape_px["cx"], yy - shape_px["cy"]
    u, v = dx * math.cos(t) + dy * math.sin(t), -dx * math.sin(t) + dy * math.cos(t)
    return (np.abs(u) <= shape_px["w"] / 2.0) & (np.abs(v) <= shape_px["h"] / 2.0)


def shape_box(s: dict[str, Any]) -> tuple[float, float, float, float]:
    if s["shape"] == "circle":
        return s["cx"] - s["r"], s["cy"] - s["r"], s["cx"] + s["r"], s["cy"] + s["r"]
    if s["shape"] == "polygon":
        p = np.asarray(s["points"], float)
        return float(p[:, 0].min()), float(p[:, 1].min()), float(p[:, 0].max()), float(p[:, 1].max())
    t = math.radians(s.get("angle_deg", 0.0))
    ex = abs(s["w"] / 2 * math.cos(t)) + abs(s["h"] / 2 * math.sin(t))
    ey = abs(s["w"] / 2 * math.sin(t)) + abs(s["h"] / 2 * math.cos(t))
    return s["cx"] - ex, s["cy"] - ey, s["cx"] + ex, s["cy"] + ey


def _stability(per: np.ndarray, contrast: float, thr: float) -> tuple[float, float]:
    if per.size <= 1:
        return 1.0, 1.0
    sign = 1.0 if contrast >= 0 else -1.0
    rate = float(np.mean((per * sign) >= thr))
    cv = float(np.std(per)) / max(abs(float(np.mean(per))), 1e-6)
    return rate * float(np.clip(1.0 - 2.5 * cv, 0.0, 1.0)), rate


def measure_masked(raw: Raw, maps: Maps, thr: float) -> dict[str, Any]:
    """Feature vs surround statistics of a masked candidate, on the mean image and per frame."""
    x, y, w, h = raw.box
    pad = int(max(3, min(0.5 * min(w, h), maps.scales["mid"]), maps.scales["small"] / 2))
    X0, Y0, X1, Y1 = _clip_box(x - pad, y - pad, x + w + pad, y + h + pad, maps.shape)
    fm = np.zeros((Y1 - Y0, X1 - X0), np.uint8)
    fm[y - Y0:y - Y0 + h, x - X0:x - X0 + w] = raw.mask
    near = cv2.dilate(fm, np.ones((5, 5), np.uint8)) > 0
    far = cv2.dilate(fm, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * pad + 1, 2 * pad + 1))) > 0
    ring = far & ~near & maps.allowed[Y0:Y1, X0:X1]
    if ring.sum() < 8:
        ring = far & ~near
    feat = fm > 0
    g = maps.gray[Y0:Y1, X0:X1]
    fmean, bmean = float(g[feat].mean()), float(g[ring].mean()) if ring.any() else float(g.mean())
    per = np.array([float(f[Y0:Y1, X0:X1][feat].mean() - (f[Y0:Y1, X0:X1][ring].mean() if ring.any() else 0.0))
                    for f in maps.frames])
    contrast = fmean - bmean
    noise = float(np.median(maps.noise_map[Y0:Y1, X0:X1]))
    tex = float(g[ring].std()) if ring.sum() > 3 else 0.0
    stab, rate = _stability(per, contrast, thr)
    return {"contrast": contrast, "feature_mean": fmean, "surround_mean": bmean, "noise": noise,
            "snr": abs(contrast) / max(noise, 1e-6), "distinct": abs(contrast) / (abs(contrast) + 2.0 * tex + 1e-6),
            "stability": stab, "detect_rate": rate}


def presence_stats(maps: Maps, shape: dict[str, Any], threshold: float, bright: bool) -> dict[str, float]:
    """Share (%) of ROI pixels on the feature side of the threshold, per frame - what presence.area measures."""
    X0, Y0, X1, Y1 = _clip_box(*shape_box(shape), maps.shape)
    inside = rect_mask(shape, (X0, Y0, X1, Y1))
    n = max(1, int(inside.sum()))
    pcts = []
    for f, off in zip(maps.frames, maps.offsets):
        g = np.clip(f[Y0:Y1, X0:X1] + off, 0, 255)
        hit = (g >= threshold) if bright else (g < threshold)
        pcts.append(100.0 * float(np.count_nonzero(hit & inside)) / n)
    a = np.array(pcts)
    return {"pct_mean": float(a.mean()), "pct_std": float(a.std()), "pct_min": float(a.min()),
            "pct_max": float(a.max()), "roi_px": float(n)}


def count_stats(maps: Maps, shape: dict[str, Any], threshold: float, bright: bool, a_lo: float,
                a_hi: float) -> dict[str, float]:
    """Blobs with area in [a_lo, a_hi] px on the feature side of a fixed threshold, per frame (blob_count)."""
    X0, Y0, X1, Y1 = _clip_box(*shape_box(shape), maps.shape)
    inside = rect_mask(shape, (X0, Y0, X1, Y1))
    counts = []
    for f, off in zip(maps.frames, maps.offsets):
        g = np.clip(f[Y0:Y1, X0:X1] + off, 0, 255)
        hit = ((g >= threshold) if bright else (g < threshold)) & inside
        n, _, stats, _ = cv2.connectedComponentsWithStats(hit.astype(np.uint8), connectivity=8)
        areas = stats[1:, cv2.CC_STAT_AREA] if n > 1 else np.array([])
        counts.append(int(np.count_nonzero((areas >= a_lo) & (areas <= a_hi))))
    return {"count_mean": float(np.mean(counts)), "count_min": int(min(counts)), "count_max": int(max(counts))}


def fit_count(raw: Raw, maps: Maps, st: dict[str, Any], bright: bool) -> bool:
    """ROI and fixed threshold for presence.blob_count that give the group's slot count on every frame. The ROI
    may be shortened along the slots (cut slot ends still count) and trimmed across them, so a dark outline or
    shadow joining the slot ends stays outside. False -> no exact combination: propose presence.area instead."""
    m = raw.metrics
    n = int(m["count"])
    f, b = st["feature_mean"], st["surround_mean"]
    a_lo, a_hi = 0.25 * m["slot_area_min_px"], 2.5 * m["slot_area_max_px"]
    bar = max(1.0, m["pitch_px"] - m["slot_short_px"])
    for along in (0.0, -0.15, -0.3):
        for across in (0.25 * bar, 0.0, -0.25 * m["slot_short_px"]):
            roi = _pad_shape(raw.shape, along * m["slot_long_px"], across)
            for t in (0.5, 0.35, 0.65):
                thr = f + t * (b - f)
                cs = count_stats(maps, roi, thr, bright, a_lo, a_hi)
                if cs["count_min"] == cs["count_max"] == n:
                    st.update({"roi": roi, "threshold": thr, "area_lo_px": a_lo, "area_hi_px": a_hi, "count_ok": True,
                               **cs})
                    pres = _pad_shape(raw.shape, 0.0, 0.25 * bar)          # presence fallback (alt proposal)
                    st.update(presence_stats(maps, pres, thr, bright))
                    st["presence_roi"] = pres
                    return True
    roi = _pad_shape(raw.shape, 0.0, 0.25 * bar)
    thr = 0.5 * (f + b)
    st.update({"roi": roi, "threshold": thr, "count_ok": False, **presence_stats(maps, roi, thr, bright)})
    return False


def _pad_shape(shape: dict[str, Any], pad_w: float, pad_h: float | None = None) -> dict[str, Any]:
    s = dict(shape)
    if s["shape"] == "circle":
        s["r"] = s["r"] + pad_w
    elif s["shape"] == "rect":
        s["w"] = s["w"] + 2 * pad_w
        s["h"] = s["h"] + 2 * (pad_w if pad_h is None else pad_h)
    return s


def measure(raw: Raw, maps: Maps, opts: ScanOptions) -> dict[str, Any] | None:
    """Statistics + tool-relevant measurements for one raw candidate (crop px). None = drop it."""
    thr = max(opts.min_contrast, opts.min_snr * maps.noise)
    k = maps.scales["mid"]
    if raw.kind in ("bright_blob", "dark_blob", "slot", "circle", "slot_group", "label"):
        st = measure_masked(raw, maps, thr)
        if st["snr"] < opts.min_snr or abs(st["contrast"]) < opts.min_contrast:
            return None
        bright = st["contrast"] > 0
        if raw.polarity in ("bright", "dark") and bright != (raw.polarity == "bright"):
            return None                       # a hat artefact next to a stronger opposite feature
        threshold = 0.5 * (st["feature_mean"] + st["surround_mean"])
        st["threshold"] = threshold
        if raw.kind == "circle":
            st["roi"] = dict(raw.shape)
            st["edge_contrast"] = abs(st["contrast"])
            pres = _pad_shape(raw.shape, max(3.0, 0.4 * raw.shape["r"]))   # presence fallback (alt proposal)
            st.update(presence_stats(maps, pres, threshold, bright))
            st["presence_roi"] = pres
        elif raw.kind == "slot_group":
            if not fit_count(raw, maps, st, bright):
                st["stability"] *= 0.6
        else:
            short = raw.shape["h"] if raw.shape["shape"] == "rect" else 2 * raw.shape.get("r", 4)
            pad = max(3.0, 0.35 * short, 0.15 * k)
            roi = _pad_shape(raw.shape, pad)
            st.update(presence_stats(maps, roi, threshold, bright))
            st["roi"] = roi
            if st["pct_mean"] < 2.0:
                return None
            # the share at a fixed threshold must not swing with exposure drift, or teach opens wide limits
            st["stability"] *= float(np.clip(1.0 - 2.0 * st["pct_std"] / max(st["pct_mean"], 1.0), 0.0, 1.0))
        return st
    if raw.kind in ("edge", "edge_pair"):
        if not verify_edges(raw, maps):
            return None                       # the edge tool would lock on to another edge in this ROI
        segs = [raw.metrics["segment"]] if raw.kind == "edge" else raw.metrics["segments"]
        profs = [_profile(maps, s, frames=True) for s in segs]
        if any(p is None for p in profs):
            return None
        per = np.min(np.abs(np.array([p["per_frame"] for p in profs])), axis=0)
        contrast = float(min(p["contrast"] for p in profs))
        noise = float(maps.noise)
        stab, rate = _stability(per, contrast, thr)
        return {"contrast": contrast, "noise": noise, "snr": contrast / noise, "stability": stab,
                "detect_rate": rate, "distinct": float(min(p["consistent"] for p in profs)), "roi": dict(raw.shape)}
    if raw.kind == "code":
        x, y, w, h = raw.box
        p = int(0.25 * max(w, h)) + 4
        X0, Y0, X1, Y1 = _clip_box(x - p, y - p, x + w + p, y + h + p, maps.shape)
        g = maps.gray[Y0:Y1, X0:X1]
        lo, hi = np.percentile(g, [10, 90])
        hits = 0
        frames = maps.frames[:6]
        for f, off in zip(frames, maps.offsets):
            crop = np.clip(f[Y0:Y1, X0:X1] + off + 0.5, 0, 255).astype(np.uint8)
            fct = 3.0 if max(crop.shape) < 300 else 1.0
            if fct > 1:
                crop = cv2.resize(crop, None, fx=fct, fy=fct, interpolation=cv2.INTER_CUBIC)
            try:
                found = [b for b in zxingcpp.read_barcodes(np.ascontiguousarray(crop)) if b.valid and b.text]
            except Exception:      # noqa: BLE001
                found = []
            hits += any(b.text == raw.metrics["text"] for b in found)
        rate = hits / max(1, len(frames))
        roi = {"shape": "rect", "cx": (X0 + X1 - 1) / 2.0, "cy": (Y0 + Y1 - 1) / 2.0, "w": float(X1 - X0),
               "h": float(Y1 - Y0), "angle_deg": 0.0}
        noise = float(maps.noise)
        return {"contrast": float(hi - lo), "noise": noise, "snr": float(hi - lo) / noise, "stability": rate,
                "detect_rate": rate, "distinct": 1.0, "roi": roi}
    if raw.kind == "colour":
        X0, Y0, X1, Y1 = _clip_box(*shape_box(raw.shape), maps.shape)
        inside = rect_mask(raw.shape, (X0, Y0, X1, Y1))
        if inside.sum() < 25:
            return None
        lab = maps.lab[Y0:Y1, X0:X1][inside].mean(axis=0)
        g = maps.gray[Y0:Y1, X0:X1][inside]
        lvals = [float(np.mean(np.clip(f[Y0:Y1, X0:X1][inside] + off, 0, 255))) for f, off in zip(maps.frames, maps.offsets)]
        drift = float(np.std(lvals)) / 2.55                          # grey std -> approx. L* units
        stab = float(np.clip(1.0 - drift / 3.0, 0.0, 1.0))
        chroma_de = float(np.linalg.norm(lab[1:] - maps.part_lab[1:]))
        distinct = 0.6 if raw.metrics.get("role") == "part" else chroma_de / (chroma_de + 10.0)
        noise = float(maps.noise)
        uniform = float(np.std(g))
        return {"contrast": chroma_de, "noise": noise, "snr": 10.0 if raw.metrics.get("role") == "part" else
                chroma_de / max(1.0, uniform / 2.55), "stability": stab, "detect_rate": 1.0, "distinct": distinct,
                "roi": dict(raw.shape), "lab": [float(v) for v in lab], "uniform_grey_std": uniform,
                "bgr_max": float(maps.bgr[Y0:Y1, X0:X1][inside].max())}
    if raw.kind == "locator":
        x, y, w, h = raw.box
        t = maps.gray[y:y + h, x:x + w]
        nccs = []
        for f in maps.frames[:8]:
            r = cv2.matchTemplate(f[y:y + h, x:x + w], t, cv2.TM_CCOEFF_NORMED)
            nccs.append(float(r.max()))
        stab = float(np.clip((min(nccs) - 0.8) / 0.2, 0.0, 1.0)) if nccs else 1.0
        return {"contrast": raw.metrics["energy"] * maps.noise, "noise": float(maps.noise),
                "snr": raw.metrics["energy"], "stability": stab, "detect_rate": 1.0,
                "distinct": raw.metrics["uniqueness"], "roi": dict(raw.shape), "ncc_min": min(nccs) if nccs else 1.0}
    return None


def roi_profile(gray: np.ndarray, shape: dict[str, Any]) -> tuple[np.ndarray, np.ndarray]:
    """Mean grey profile along a rect ROI's x axis (the edge tools' scan direction): (u px from centre, grey)."""
    t = math.radians(shape.get("angle_deg", 0.0))
    c, s = math.cos(t), math.sin(t)
    nu = max(5, int(round(shape["w"])))
    us = np.linspace(-shape["w"] / 2 + 0.5, shape["w"] / 2 - 0.5, nu)
    vs = np.linspace(-shape["h"] / 2 + 0.5, shape["h"] / 2 - 0.5, int(min(64, max(3, shape["h"]))))
    U, V = np.meshgrid(us, vs)
    X = (shape["cx"] + U * c - V * s).astype(np.float32)
    Y = (shape["cy"] + U * s + V * c).astype(np.float32)
    vals = cv2.remap(gray, X, Y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    return us, vals.mean(axis=0)


def verify_edges(raw: Raw, maps: Maps) -> bool:
    """The strongest steps of the expected polarity in the proposed ROI must be the scanned edge(s): edge at the
    ROI centre (edge.position), start / end edges at -/+ width/2 (edge.width, strongest select)."""
    u, prof = roi_profile(maps.gray, raw.shape)
    k = np.array([0.25, 0.5, 0.25])
    d = np.gradient(np.convolve(np.pad(prof, 1, mode="edge"), k, mode="valid"))
    if raw.kind == "edge":
        return abs(float(u[int(np.argmax(d))])) <= max(2.5, 0.08 * raw.shape["w"])
    m = raw.metrics
    half, tol = m["width_px"] / 2.0, max(2.0, 0.15 * m["width_px"])
    d_start = d if m["polarity_start"] == "rising" else -d
    d_end = d if m["polarity_end"] == "rising" else -d
    i0 = int(np.argmax(d_start))
    i1 = i0 + 1 + int(np.argmax(d_end[i0 + 1:])) if i0 + 1 < len(d) else i0
    return abs(float(u[i0]) + half) <= tol and abs(float(u[i1]) - half) <= tol


def score_of(kind: str, st: dict[str, Any], area: float, a_min: float) -> float:
    s_snr = 1.0 - math.exp(-max(0.0, st["snr"]) / 10.0)
    s_size = float(np.clip(math.log(max(area, 1.0) / a_min) / math.log(100.0), 0.1, 1.0))
    s = (s_snr ** 0.4) * (s_size ** 0.15) * (max(st["stability"], 1e-3) ** 0.25) * (max(st["distinct"], 1e-3) ** 0.2)
    if kind == "code":
        s = 0.6 + 0.4 * st["stability"]
    elif kind in ("slot_group", "label"):
        s = min(1.0, s * 1.08)
    elif kind in ("edge", "edge_pair"):
        s *= 0.8                              # measurements after the presence checks
    return float(np.clip(s, 0.0, 1.0))


# ------------------------------------------------------------------------------------------------- de-duplication
def _box(c: dict[str, Any]) -> tuple[float, float, float, float]:
    x, y, w, h = c["raw"].box
    return float(x), float(y), float(x + w), float(y + h)


def _iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / ua if ua > 0 else 0.0


def _inside(pt: tuple[float, float], b, grow: float = 0.0) -> bool:
    return b[0] - grow <= pt[0] <= b[2] + grow and b[1] - grow <= pt[1] <= b[3] + grow


def _centre(c: dict[str, Any]) -> tuple[float, float]:
    b = _box(c)
    return (b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0


BLOBBY = ("bright_blob", "dark_blob", "slot", "circle")


def _same_line(a: list[float], b: list[float]) -> bool:
    """Nearly parallel segments within 12 px of each other that overlap: the same physical edge."""
    ta = math.atan2(a[3] - a[1], a[2] - a[0])
    tb = math.atan2(b[3] - b[1], b[2] - b[0])
    if abs((math.degrees(ta - tb) + 90.0) % 180.0 - 90.0) > 8.0:
        return False
    ux, uy = math.cos(ta), math.sin(ta)
    mx, my = (b[0] + b[2]) / 2 - a[0], (b[1] + b[3]) / 2 - a[1]
    if abs(-mx * uy + my * ux) > 12.0:
        return False
    la = math.hypot(a[2] - a[0], a[3] - a[1])
    u1, u2 = (b[0] - a[0]) * ux + (b[1] - a[1]) * uy, (b[2] - a[0]) * ux + (b[3] - a[1]) * uy
    return min(la, max(u1, u2)) - max(0.0, min(u1, u2)) > 0.3 * min(la, math.hypot(b[2] - b[0], b[3] - b[1]))


def suppress(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Greedy de-duplication in score order with containment rules (see module doc)."""
    items = sorted(items, key=lambda c: -c["score"])
    big = [c for c in items if c["raw"].kind in ("label", "code", "slot_group")]
    kept: list[dict[str, Any]] = []
    for c in items:
        kind = c["raw"].kind
        bc, cc = _box(c), _centre(c)
        drop = False
        if kind in BLOBBY or kind == "edge_pair":
            # part of a label, code or vent
            drop = any(_inside(cc, _box(o)) for o in big if o is not c)
        for o in kept:
            if drop:
                break
            ok, bo = o["raw"].kind, _box(o)
            if kind in BLOBBY and ok in BLOBBY:
                if _iou(bc, bo) > 0.3 or _inside(cc, bo) or _inside(_centre(o), bc):
                    drop = True                     # same feature at another polarity / scale (tip on a boss)
            elif kind == ok == "edge" and _same_line(c["raw"].metrics["segment"], o["raw"].metrics["segment"]):
                drop = True
            elif kind == ok and _iou(bc, bo) > 0.4:
                drop = True
            elif kind == "colour" and ok in ("label", "code") + BLOBBY and _iou(bc, bo) > 0.2:
                drop = True
        if not drop:
            kept.append(c)
    return kept


PRIORITY = ("locator", "code", "label", "slot_group", "colour")


def cap(items: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """Per-kind caps, then the list limit. The few structural candidates (locator, codes, labels, vents, colours)
    are always kept; the remaining places go to blobs, circles and edges by score."""
    counts: dict[str, int] = {}
    capped = []
    for c in items:
        k = c["raw"].kind
        if counts.get(k, 0) >= KIND_CAPS.get(k, 10 ** 6):
            continue
        counts[k] = counts.get(k, 0) + 1
        capped.append(c)
    limit = max(1, limit)
    keep = [c for c in capped if c["raw"].kind in PRIORITY][:limit]
    rest = [c for c in capped if c["raw"].kind not in PRIORITY][:max(0, limit - len(keep))]
    chosen = {id(c) for c in keep + rest}
    out = [c for c in capped if id(c) in chosen]
    loc = [c for c in out if c["raw"].kind == "locator"]
    return loc + [c for c in out if c["raw"].kind != "locator"]


# ------------------------------------------------------------------------------------------------- naming
def _offset_shape(s: dict[str, Any], dx: float, dy: float) -> dict[str, Any]:
    s = dict(s)
    if s["shape"] == "polygon":
        s["points"] = [[float(x + dx), float(y + dy)] for x, y in s["points"]]
    else:
        s["cx"], s["cy"] = float(s["cx"] + dx), float(s["cy"] + dy)
    return s


def _offset_metrics(m: dict[str, Any], dx: float, dy: float) -> dict[str, Any]:
    m = dict(m)
    if "segment" in m:
        x1, y1, x2, y2 = m["segment"]
        m["segment"] = [x1 + dx, y1 + dy, x2 + dx, y2 + dy]
    if "segments" in m:
        m["segments"] = [[a + dx, b + dy, c + dx, d + dy] for a, b, c, d in m["segments"]]
    if "rect" in m:
        r = list(m["rect"])
        r[0], r[1] = r[0] + dx, r[1] + dy
        m["rect"] = r
    return m


def finish(items: list[dict[str, Any]], maps: Maps) -> list[Candidate]:
    """Crop px -> image px, ids in score order, names numbered per kind in reading order."""
    dx, dy = maps.x0, maps.y0
    out: list[Candidate] = []
    for i, c in enumerate(items, start=1):
        raw, st = c["raw"], c["stats"]
        kind = "dark_blob" if raw.kind == "slot" and raw.polarity == "dark" else \
            "bright_blob" if raw.kind == "slot" else raw.kind
        x, y, w, h = raw.box
        metrics = _offset_metrics(raw.metrics, dx, dy)
        metrics["elongated"] = raw.kind == "slot"
        for key in ("threshold", "pct_mean", "pct_std", "pct_min", "pct_max", "roi_px", "count_mean", "count_min",
                    "count_max", "area_lo_px", "area_hi_px", "feature_mean", "surround_mean", "lab", "edge_contrast",
                    "uniform_grey_std", "bgr_max", "ncc_min", "count_ok"):
            if key in st:
                metrics[key] = st[key]
        metrics["roi_px"] = _offset_shape(st["roi"], dx, dy)
        if "presence_roi" in st:
            metrics["presence_roi_px"] = _offset_shape(st["presence_roi"], dx, dy)
        if st.get("roi_px") is not None:
            metrics["roi_pixels"] = st["roi_px"]
        cand = Candidate(id=f"c{i}", kind=kind, name="", shape=_offset_shape(raw.shape, dx, dy),
                         bbox=(int(x + dx), int(y + dy), int(w), int(h)), score=c["score"], snr=st["snr"],
                         contrast=st["contrast"], noise=st["noise"], area_px=raw.area, stability=st["stability"],
                         distinct=st["distinct"], detect_rate=st["detect_rate"], polarity=raw.polarity,
                         metrics=metrics)
        out.append(cand)
    _name(out)
    return out


def _name(cands: list[Candidate]) -> None:
    groups: dict[str, list[Candidate]] = {}
    for c in cands:
        if c.kind == "bright_blob":
            base = "Tab" if c.metrics.get("elongated") else "Clip"
        elif c.kind == "dark_blob":
            base = "Slot" if c.metrics.get("elongated") else "Hole"
        elif c.kind == "circle":
            base = "Hole" if c.polarity == "dark" else "Plug"
        elif c.kind == "colour":
            base = "Part colour" if c.metrics.get("role") == "part" else "Colour region"
        else:
            base = BASE_NAMES.get(c.kind, c.kind)
        groups.setdefault(base, []).append(c)
    for base, items in groups.items():
        if base in ("Part locator", "Part colour") and len(items) == 1:
            items[0].name = base
            continue
        items.sort(key=lambda c: (round((c.bbox[1] + c.bbox[3] / 2) / 40.0), c.bbox[0] + c.bbox[2] / 2))
        for n, c in enumerate(items, start=1):
            c.name = f"{base} {n}"
