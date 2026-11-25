"""Holes and slots (dark or see-through openings), clips (repeated small bright structures, counted by
self-similarity) and fasteners (round bright heads) on the part.

Scale: the morphology element follows the part's size (8 % of the part's short side at work scale, 9-61 px), so a
hole on a big panel and a pin hole on a bracket are both "small features". Contrast threshold: a multiple of the
picture's own noise (Immerkaer), lower with a higher sensitivity.
Holes: black-hat blobs darker than the part's own surface, plus see-through openings (filled-in holes of the
silhouette, or bright blobs enclosed by the part that look like the background behind it).
Clips: every bright candidate is cut out and compared with every other (normalised correlation of 24 x 24 copies,
also turned 180 degrees, sizes within 0.6-1.6 x); candidates that look alike form a group - repeated structures
are what clips, studs and towers are. Labels are NOT excluded here: a "label" that has a look-alike is a clip
(partmap.resolve_labels_and_clips settles it). A bright structure without a twin is a "possible clip".
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np

from .base import Scene, contour_polygon, feature, noise_sigma, odd

PATCH = 24
MAX_CANDIDATES = 60
MAX_MARKS = 12


@dataclass
class Blob:
    cont: np.ndarray        # contour, work px
    x: int
    y: int
    mask: np.ndarray        # local 0/1 mask (bbox)

    @property
    def bbox(self) -> tuple[int, int, int, int]:
        return self.x, self.y, self.mask.shape[1], self.mask.shape[0]

    def values(self, img: np.ndarray) -> np.ndarray:
        h, w = self.mask.shape
        return img[self.y:self.y + h, self.x:self.x + w][self.mask > 0]


def _scale(scene: Scene) -> tuple[np.ndarray, float, float]:
    part = scene.part_or_region()
    ys, xs = np.nonzero(part)
    if xs.size == 0:
        return part, 1.0, 1.0
    short = float(min(np.ptp(xs) + 1, np.ptp(ys) + 1))
    return part, short, float(xs.size)


def _threshold(scene: Scene, part: np.ndarray) -> float:
    s = scene.sensitivity
    noise = noise_sigma(scene.work_gray, part)
    return max(18.0 - 10.0 * s, (8.0 - 5.0 * s) * noise)


def _enclosed(part: np.ndarray, b: Blob) -> bool:
    pad = 4
    x0, y0 = max(0, b.x - pad), max(0, b.y - pad)
    h, w = b.mask.shape
    x1, y1 = min(part.shape[1], b.x + w + pad), min(part.shape[0], b.y + h + pad)
    m = np.zeros((y1 - y0, x1 - x0), np.uint8)
    m[b.y - y0:b.y - y0 + h, b.x - x0:b.x - x0 + w] = b.mask
    ring = (cv2.dilate(m, np.ones((7, 7), np.uint8)) > 0) & (m == 0)
    return bool(ring.any() and np.mean(part[y0:y1, x0:x1][ring] > 0) >= 0.9)


def _light_hole(scene: Scene, part: np.ndarray, b: Blob, part_med: float, thr: float) -> bool:
    """A small round opening much brighter than a dark part (a bright backdrop showing through)."""
    sh = _shape(b.cont)
    if sh["circ"] < 0.65 or sh["aspect"] > 1.6 or part_med > 110:
        return False
    vals = b.values(scene.work_gray).astype(np.float32)
    med = float(np.median(vals))
    if med < part_med + 3.0 * thr:
        return False
    core = cv2.erode(b.mask, np.ones((3, 3), np.uint8))
    h, w = b.mask.shape
    inner = scene.work_gray[b.y:b.y + h, b.x:b.x + w][core > 0].astype(np.float32) if core.any() else vals
    if float(np.percentile(inner, 10)) < part_med + 0.5 * (med - part_med):
        return False                       # dark detail inside: a clip or a pad, not an opening
    return _enclosed(part, b)


def _shape(cont: np.ndarray) -> dict[str, float]:
    area = float(cv2.contourArea(cont))
    peri = float(cv2.arcLength(cont, True))
    (cx, cy), (rw, rh), ang = cv2.minAreaRect(cont)
    long_, short = max(rw, rh), max(1e-6, min(rw, rh))
    return {"area": area, "circ": 4 * math.pi * area / max(1e-6, peri * peri), "aspect": long_ / short,
            "fill": area / max(1e-6, rw * rh), "long": long_, "short": short, "angle": ang if rw >= rh else ang + 90}


def _components(binary: np.ndarray, a_min: float, a_max: float) -> list[Blob]:
    n, labels, stats, _ = cv2.connectedComponentsWithStats(binary, connectivity=8)
    out = []
    for i in range(1, n):
        a = stats[i, cv2.CC_STAT_AREA]
        if not a_min <= a <= a_max:
            continue
        x, y, w, h = (int(v) for v in stats[i, :4])
        sub = (labels[y:y + h, x:x + w] == i).astype(np.uint8)
        contours, _ = cv2.findContours(sub, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        cont = max(contours, key=cv2.contourArea) + np.array([[[x, y]]])
        out.append(Blob(cont, x, y, sub))
    return out


def _background(scene: Scene, part: np.ndarray) -> tuple[float, float] | None:
    """Median and spread of the region's background (outside the silhouette): what a see-through hole shows."""
    if scene.part_mask is None:
        return None
    bgm = (scene.work_mask > 0) & (cv2.dilate(part, np.ones((15, 15), np.uint8)) == 0)
    if np.count_nonzero(bgm) < 400:
        return None
    vals = scene.work_gray[bgm].astype(np.float32)
    med = float(np.median(vals))
    return med, float(np.median(np.abs(vals - med))) * 1.4826


def _see_through(scene: Scene, part: np.ndarray, b: Blob, bg: tuple[float, float] | None) -> bool:
    """A blob enclosed by the part that looks like the background behind it."""
    if bg is None:
        return False
    pad = 4
    x0, y0 = max(0, b.x - pad), max(0, b.y - pad)
    h, w = b.mask.shape
    x1, y1 = min(part.shape[1], b.x + w + pad), min(part.shape[0], b.y + h + pad)
    m = np.zeros((y1 - y0, x1 - x0), np.uint8)
    m[b.y - y0:b.y - y0 + h, b.x - x0:b.x - x0 + w] = b.mask
    ring = (cv2.dilate(m, np.ones((7, 7), np.uint8)) > 0) & (m == 0)
    if not ring.any() or np.mean(part[y0:y1, x0:x1][ring] > 0) < 0.9:
        return False
    return abs(float(np.median(b.values(scene.work_gray))) - bg[0]) <= max(18.0, 2.5 * bg[1])


def detect_holes(scene: Scene, through: np.ndarray | None) -> list[dict[str, Any]]:
    part, short, part_area = _scale(scene)
    if part_area < 100:
        return []
    k = odd(np.clip(0.08 * short, 9, 61))
    gray = scene.work_gray
    bh = _hat(gray, k, cv2.MORPH_CLOSE)
    thr = _threshold(scene, part)
    inner = cv2.erode(part, np.ones((5, 5), np.uint8))
    excl = scene.exclusion_work()
    surface = (inner > 0) & (excl == 0)
    part_med = float(np.median(gray[surface])) if surface.any() else 128.0
    a_min = max(8.0, (0.012 * short) ** 2)
    a_max = 0.05 * part_area
    cand = ((bh >= thr) & surface).astype(np.uint8) * 255
    cand = cv2.morphologyEx(cand, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    thru = np.zeros_like(cand) if through is None else ((through > 0) & (inner > 0)).astype(np.uint8) * 255
    bg = _background(scene, part)
    if bg is not None:                     # light see-through holes (a bright background behind a dark part)
        th = _hat(gray, k, cv2.MORPH_OPEN)
        light = ((th >= thr) & surface).astype(np.uint8) * 255
        seg_holes = thru.copy()
        for b in _components(light, a_min, a_max):
            x, y, w, h = b.bbox
            if _shape(b.cont)["circ"] < 0.5:
                continue                   # a bright strip, not an opening
            if seg_holes[y:y + h, x:x + w][b.mask > 0].any() or _see_through(scene, part, b, bg) \
                    or _light_hole(scene, part, b, part_med, thr):
                cv2.drawContours(thru, [b.cont], -1, 255, -1)
    taken = np.zeros_like(cand)
    items: list[tuple[float, dict[str, Any]]] = []
    marks = 0
    for source, binary in (("through", thru), ("dark", cand)):
        for b in _components(binary, a_min, a_max):
            x, y, w, h = b.bbox
            if source == "dark" and np.count_nonzero(taken[y:y + h, x:x + w][b.mask > 0]) > 0.3 * b.mask.sum():
                continue
            if source == "through" and excl[y:y + h, x:x + w][b.mask > 0].any():
                continue                   # a label or code read as a gap in the silhouette
            vals = b.values(gray)
            med = float(np.median(vals))
            if source == "dark" and med > part_med - 0.5 * thr:
                continue                   # darker than its bright neighbours only, not than the part itself
            taken[y:y + h, x:x + w][b.mask > 0] = 255
            sh = _shape(b.cont)
            contrast = float(np.median(b.values(bh))) if source == "dark" else abs(med - part_med)
            poly = scene.to_image(contour_polygon(b.cont, max_points=40, eps_frac=0.01))
            d = 2.0 * math.sqrt(sh["area"] / math.pi) / scene.f
            conf = 0.35 + 0.45 * min(1.0, contrast / (4.0 * thr)) + (0.15 if source == "through" else 0.0)
            details = {"contrast": round(contrast, 1), "through": source == "through",
                       "circularity": round(sh["circ"], 3), "fill": round(sh["fill"], 3),
                       "inside_grey": round(med, 1), "surface_grey": round(part_med, 1)}
            if sh["circ"] >= 0.72 and sh["aspect"] <= 1.4:
                details["diameter_px"] = round(d, 2)
                if scene.px_per_mm:
                    details["diameter_mm"] = round(d / scene.px_per_mm, 2)
                content = f"diameter {d / scene.px_per_mm:.1f} mm" if scene.px_per_mm else f"diameter {d:.0f} px"
                f = feature(scene, "hole", poly, subtype="round", content=content, confidence=conf, size=(d, d),
                            angle=0.0, details=details)
            elif sh["aspect"] >= 1.8 and sh["fill"] >= 0.6:
                f = feature(scene, "slot", poly, subtype="slot", confidence=conf, details=details)
            elif sh["fill"] >= 0.5 and sh["circ"] >= 0.4:
                f = feature(scene, "hole", poly, subtype="irregular", confidence=conf * 0.85, details=details)
            else:
                if marks >= MAX_MARKS:
                    continue
                marks += 1
                f = feature(scene, "mark", poly, subtype="dark mark", confidence=conf * 0.5, details=details)
            items.append((contrast * math.sqrt(sh["area"]) * (2.0 if source == "through" else 1.0), f))
    items.sort(key=lambda t: -t[0])
    return [f for _, f in items[:40]]


def _hat(gray: np.ndarray, k: int, op: int) -> np.ndarray:
    """Black-hat (op=CLOSE) or top-hat (op=OPEN) with an ellipse of size k; the background estimate runs at half size
    for big elements (4x fewer pixels, half the element: the same answer within a grey level or two, ~6x faster)."""
    if k >= 31 and min(gray.shape) >= 64:
        small = cv2.resize(gray, (gray.shape[1] // 2, gray.shape[0] // 2), interpolation=cv2.INTER_AREA)
        se = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (odd(k / 2), odd(k / 2)))
        base = cv2.resize(cv2.morphologyEx(small, op, se), (gray.shape[1], gray.shape[0]),
                          interpolation=cv2.INTER_LINEAR)
    else:
        base = cv2.morphologyEx(gray, op, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    return cv2.subtract(base, gray) if op == cv2.MORPH_CLOSE else cv2.subtract(gray, base)


def _patch(gray: np.ndarray, bbox: tuple[int, int, int, int]) -> np.ndarray:
    x, y, w, h = bbox
    pad = int(round(0.2 * max(w, h))) + 1
    H, W = gray.shape
    p = gray[max(0, y - pad):min(H, y + h + pad), max(0, x - pad):min(W, x + w + pad)].astype(np.float32)
    p = cv2.resize(p, (PATCH, PATCH), interpolation=cv2.INTER_AREA)
    p -= p.mean()
    n = float(np.linalg.norm(p))
    return p / n if n > 1e-6 else p


def detect_clips(scene: Scene) -> list[dict[str, Any]]:
    part, short, part_area = _scale(scene)
    if part_area < 100:
        return []
    k = odd(np.clip(0.09 * short, 9, 71))
    se = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    gray = scene.work_gray
    th = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, se)
    thr = _threshold(scene, part)
    near = cv2.dilate(part, np.ones((k, k), np.uint8)) & scene.work_mask
    codes_only = Scene.exclusion_work(_CodesOnly(scene), grow=0.3)
    cand = ((th >= thr) & (near > 0) & (codes_only == 0)).astype(np.uint8) * 255
    cand = cv2.morphologyEx(cand, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    cand = cv2.morphologyEx(cand, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    a_min = max(10.0, (0.02 * short) ** 2)
    a_max = 0.04 * part_area
    comps = []
    bg = _background(scene, part)
    for b in _components(cand, a_min, a_max):
        sh = _shape(b.cont)
        if sh["fill"] < 0.25 or _see_through(scene, part, b, bg):
            continue
        if scene.part_mask is not None and _light_hole(scene, part, b, float(np.median(gray[part > 0])), thr):
            continue
        contrast = float(np.median(b.values(th)))
        comps.append({"blob": b, "shape": sh, "contrast": contrast, "patch": _patch(gray, b.bbox)})
    comps.sort(key=lambda c: -c["contrast"] * math.sqrt(c["shape"]["area"]))
    comps = comps[:MAX_CANDIDATES]
    n = len(comps)
    parent = list(range(n))
    sims = np.zeros((n, n), np.float32)

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    need = 0.6 - 0.15 * scene.sensitivity
    for i in range(n):
        for j in range(i + 1, n):
            ai, aj = comps[i]["shape"]["area"], comps[j]["shape"]["area"]
            if not 0.6 <= math.sqrt(ai / aj) <= 1.6:
                continue
            p, q = comps[i]["patch"], comps[j]["patch"]
            s = max(float((p * q).sum()), float((p * q[::-1, ::-1]).sum()))
            sims[i, j] = sims[j, i] = s
            if s >= need:
                parent[find(i)] = find(j)
    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    ordered = sorted(groups.values(), key=lambda g: (-len(g), min(g)))
    out: list[dict[str, Any]] = []
    gnum = 0
    marks = 0
    for g in ordered:
        repeated = len(g) >= 2
        if repeated:
            gnum += 1
        for i in g:
            c = comps[i]
            sh = c["shape"]
            poly = scene.to_image(contour_polygon(c["blob"].cont, max_points=40, eps_frac=0.01))
            sim = float(max((sims[i, j] for j in g if j != i), default=0.0))
            details = {"contrast": round(c["contrast"], 1), "circularity": round(sh["circ"], 3),
                       "group": f"G{gnum}" if repeated else None, "group_size": len(g),
                       "similarity": round(sim, 3)}
            round_head = sh["circ"] >= 0.8 and sh["aspect"] <= 1.25
            if round_head:
                d = 2.0 * math.sqrt(sh["area"] / math.pi) / scene.f
                details["diameter_px"] = round(d, 2)
                out.append(feature(scene, "fastener", poly, subtype="round head",
                                   confidence=(0.45 + 0.3 * sim) if repeated else 0.4, size=(d, d), angle=0.0,
                                   details=details))
            elif sh["aspect"] > 4.0 or (repeated and sh["aspect"] > 2.6):
                if marks < MAX_MARKS:
                    marks += 1
                    out.append(feature(scene, "mark", poly, subtype="bright line", confidence=0.3, details=details))
            elif repeated:
                out.append(feature(scene, "clip", poly, subtype="repeated", confidence=0.5 + 0.45 * min(1.0, sim),
                                   details=details))
            elif c["contrast"] >= 2.0 * thr and sh["fill"] >= 0.45:
                details["note"] = "A bright structure without a look-alike: a single clip, stud or pad?"
                out.append(feature(scene, "clip", poly, subtype="possible", confidence=0.35, details=details))
            elif marks < MAX_MARKS:
                marks += 1
                out.append(feature(scene, "mark", poly, subtype="bright mark", confidence=0.25, details=details))
    return out


class _CodesOnly:
    """The scene seen with its codes but without its labels (clips may have been taken for labels)."""

    def __init__(self, scene: Scene) -> None:
        self.labels: list[dict[str, Any]] = []
        self.codes = scene.codes
        self.work_gray = scene.work_gray
        self.to_work = scene.to_work
