"""Locator choice for the auto-detect scan.

Candidate windows: the whole part (bounding box of the part mask) and a grid of large windows over it. Each is
rated by gradient energy (structure to lock on to, in units of noise), uniqueness measured by self-NCC (1 minus
the best normalised correlation of the window against the scan area away from its own position, i.e. how far the
nearest look-alike is) and size (bigger = more robust and better at angles). The whole part wins unless a window
is clearly better. All windows keep a margin to the image border so the part may move in production without
the template leaving the image. Geometry in crop px.
"""
from __future__ import annotations

import math

import cv2
import numpy as np

from .detect import Raw
from .maps import Maps


def _uniqueness(small: np.ndarray, box: tuple[int, int, int, int], excl: float) -> float:
    x, y, w, h = box
    templ = small[y:y + h, x:x + w]
    if templ.size < 64 or float(templ.std()) < 1.0:
        return 0.0
    res = cv2.matchTemplate(small, templ, cv2.TM_CCOEFF_NORMED)
    yy, xx = np.mgrid[0:res.shape[0], 0:res.shape[1]]
    far = np.hypot(xx - x, yy - y) > excl
    if not far.any():
        return 1.0                                 # nowhere to be confused with inside the scan area
    second = float(res[far].max())
    return float(np.clip(1.0 - max(0.0, second), 0.0, 1.0))


def find_locator(maps: Maps, image_wh: tuple[int, int]) -> Raw | None:
    W, H = image_wh
    part = maps.part > 0
    if part.sum() < 400:
        return None
    ys, xs = np.nonzero(part)
    px0, py0, px1, py1 = int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1
    border = int(max(12, 0.03 * min(W, H)))
    # crop limits that keep the window >= border px inside the image
    lx0, ly0 = max(0, border - maps.x0), max(0, border - maps.y0)
    lx1, ly1 = min(maps.shape[1], W - border - maps.x0), min(maps.shape[0], H - border - maps.y0)
    f = max(1, int(math.ceil(max(maps.shape) / 320.0)))
    small = cv2.resize(maps.gray, (max(8, maps.shape[1] // f), max(8, maps.shape[0] // f)), interpolation=cv2.INTER_AREA)
    grad = maps.grad
    noise = maps.noise

    def rate(x0: int, y0: int, x1: int, y1: int, source: str) -> dict | None:
        x0, y0, x1, y1 = max(x0, lx0), max(y0, ly0), min(x1, lx1), min(y1, ly1)
        if x1 - x0 < 24 or y1 - y0 < 24:
            return None
        sub = part[y0:y1, x0:x1]
        cover = float(sub.mean())
        if cover < 0.35:
            return None
        g = grad[y0:y1, x0:x1]
        energy = float(np.mean(np.minimum(g, 20.0 * noise))) / max(noise, 0.5)
        sbox = (x0 // f, y0 // f, max(4, (x1 - x0) // f), max(4, (y1 - y0) // f))
        uniq = _uniqueness(small, sbox, 0.25 * min(sbox[2], sbox[3]))
        size = math.sqrt(((x1 - x0) * (y1 - y0)) / float(max(1, (px1 - px0) * (py1 - py0))))
        score = (1.0 - math.exp(-energy / 2.0)) * uniq * (0.55 + 0.45 * min(1.0, size))
        return {"box": (x0, y0, x1, y1), "energy": energy, "uniqueness": uniq, "size": size, "cover": cover,
                "score": score, "source": source}

    pad = max(2, maps.scales["small"] // 2)
    rated = [r for r in [rate(px0 - pad, py0 - pad, px1 + pad, py1 + pad, "part")] if r]
    bw, bh = px1 - px0, py1 - py0
    for frac in (0.6, 0.4):
        ww, hh = int(bw * frac), int(bh * frac)
        for fy in np.linspace(0, 1, 4):
            for fx in np.linspace(0, 1, 4):
                x0 = int(px0 + fx * (bw - ww))
                y0 = int(py0 + fy * (bh - hh))
                r = rate(x0, y0, x0 + ww, y0 + hh, "window")
                if r:
                    rated.append(r)
    if not rated:
        return None
    best = max(rated, key=lambda r: r["score"])
    whole = next((r for r in rated if r["source"] == "part"), None)
    if whole is not None and whole["score"] >= 0.85 * best["score"]:
        best = whole
    x0, y0, x1, y1 = best["box"]
    # edges on integer coordinates (between pixel centres): the taught template then has full support and
    # locate.pattern keeps OpenCV's fast unmasked matching path (a ragged mask makes it ~10x slower)
    shape = {"shape": "rect", "cx": (x0 + x1) / 2.0, "cy": (y0 + y1) / 2.0, "w": float(x1 - x0),
             "h": float(y1 - y0), "angle_deg": 0.0}
    m = {k: best[k] for k in ("energy", "uniqueness", "size", "cover", "source")}
    m["alternatives"] = len(rated)
    return Raw("locator", "none", shape, (x0, y0, x1 - x0, y1 - y0), None, float((x1 - x0) * (y1 - y0)),
               best["score"], m)
