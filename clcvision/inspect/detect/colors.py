"""Colour regions of the part, named with the station's paint catalogue where it knows the colour.

The part (labels and codes left out) is clustered in L*a*b* (k-means on a sample of a small copy); clusters that
cover at least MIN_SHARE of the part become colour regions. Each gets a plain colour word (black, white, grey, red,
...) and, when a catalogue paint is within its tolerance (CIEDE2000), the paint's name: "Midnight (1AW)". Untaught
catalogue entries are only nominal swatches, so the map then says "close to" instead of naming the paint outright.
"""
from __future__ import annotations

from typing import Any

import cv2
import numpy as np

from ...tools.colorimetry import ciede2000
from ...tools.paint import PaintEntry, default_catalogue, parse_catalogue
from .base import SMALL_SIDE, Scene, bgr_to_lab, colour_word, contour_polygon, feature

MIN_SHARE = 0.05
K = 4
MERGE_DE = 7.0


def catalogue(options: dict[str, Any]) -> list[PaintEntry]:
    raw = options.get("paints")
    if raw:
        try:
            return parse_catalogue(raw)
        except ValueError:
            pass
    return default_catalogue()


def name_colour(lab: Any, entries: list[PaintEntry]) -> dict[str, Any] | None:
    """Nearest catalogue paint within its tolerance: {name, code, de, taught} or None."""
    best = None
    lab = np.asarray(lab, np.float64).reshape(1, 3)
    for e in entries:
        if e.kind != "paint" or not e.refs:
            continue
        de = float(np.min(ciede2000(lab, np.asarray(e.refs, np.float64))))
        if de <= e.tolerance and (best is None or de < best["de"]):
            best = {"name": e.name, "code": e.code, "de": round(de, 2), "taught": bool(e.taught)}
    return best


def _hex(bgr: np.ndarray) -> str:
    b, g, r = (int(v) for v in np.clip(np.round(bgr), 0, 255))
    return f"#{r:02x}{g:02x}{b:02x}"


def detect_colors(scene: Scene) -> list[dict[str, Any]]:
    if not scene.is_color:
        return []
    crop = scene.crop_bgr
    h, w = crop.shape[:2]
    k = min(1.0, SMALL_SIDE / float(max(h, w)))
    size = (max(8, int(round(w * k))), max(8, int(round(h * k))))
    small = cv2.resize(crop, size, interpolation=cv2.INTER_AREA)
    keep = cv2.resize(scene.part_or_region(), size, interpolation=cv2.INTER_NEAREST) > 0
    keep &= cv2.resize(scene.exclusion_work(grow=0.3), size, interpolation=cv2.INTER_NEAREST) == 0
    keep = cv2.erode(keep.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    keep &= small.max(axis=2) < 250                     # glare carries no colour
    n = int(keep.sum())
    if n < 50:
        return []
    lab = bgr_to_lab(small)
    pix = lab[keep].astype(np.float32)
    rng = np.random.default_rng(7)
    sample = pix[rng.choice(n, size=min(n, 6000), replace=False)] if n > 6000 else pix
    kk = int(min(K, max(1, len(sample) // 50)))
    crit = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.5)
    cv2.setRNGSeed(7)
    _, _, centres = cv2.kmeans(sample, kk, None, crit, 2, cv2.KMEANS_PP_CENTERS)
    centres = _merge(centres.astype(np.float64))
    d = ((pix[:, None, :] - centres[None, :, :].astype(np.float32)) ** 2).sum(axis=2)
    assign = np.argmin(d, axis=1)
    lab_map = np.full(keep.shape, -1, np.int32)
    lab_map[keep] = assign
    entries = catalogue(scene.options)
    out = []
    for ci in range(len(centres)):
        share = float(np.mean(assign == ci))
        if share < MIN_SHARE:
            continue
        m = (lab_map == ci).astype(np.uint8) * 255
        m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        contours, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        if not contours:
            continue
        cont = max(contours, key=cv2.contourArea)
        if cv2.contourArea(cont) < 12:
            continue
        poly = (contour_polygon(cont, max_points=60, eps_frac=0.004) + 0.5) / k - 0.5 + np.array(scene.box[:2])
        med = np.median(pix[assign == ci], axis=0)
        bgr = np.median(small[lab_map == ci].reshape(-1, 3), axis=0)
        word = colour_word(med)
        paint = name_colour(med, entries)
        if paint and paint["taught"]:
            content = f"{paint['name']} ({paint['code']})" if paint["code"] else paint["name"]
        elif paint:
            content = f"{word} (close to {paint['name']}{' ' + paint['code'] if paint['code'] else ''})"
        else:
            content = word
        out.append(feature(scene, "color", poly, subtype=word, content=content,
                           confidence=0.5 + 0.45 * min(1.0, share / 0.5),
                           details={"lab": [round(float(v), 2) for v in med], "hex": _hex(bgr),
                                    "share_pct": round(100.0 * share, 1), "paint": paint, "word": word}))
    out.sort(key=lambda f: -f["details"]["share_pct"])
    if out:
        out[0]["details"]["main"] = True
    return out


def _merge(centres: np.ndarray) -> np.ndarray:
    cs = [c for c in centres]
    merged = True
    while merged and len(cs) > 1:
        merged = False
        for i in range(len(cs)):
            for j in range(i + 1, len(cs)):
                if float(ciede2000(cs[i].reshape(1, 3), cs[j].reshape(1, 3))[0]) < MERGE_DE:
                    cs[i] = (cs[i] + cs[j]) / 2.0
                    cs.pop(j)
                    merged = True
                    break
            if merged:
                break
    return np.array(cs)
