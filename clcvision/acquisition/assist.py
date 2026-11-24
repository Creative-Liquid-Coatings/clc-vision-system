"""Setup helpers for mounting and focusing a camera: focus score and exposure statistics of a live frame.

Why here and not in the browser: the live view shows a downscaled JPEG (a few hundred kB per frame instead of a
4K raw image), and a focus score measured on a downscaled, re-compressed picture hides exactly the fine detail the
technician is trying to bring into focus. The score is measured on the full-resolution pixels of the focus box;
the histogram only needs a coarse copy.

focus_score: Tenengrad (mean squared Sobel gradient) of the grey focus box, the same measure the fleet health
check uses as its focus baseline, so the number seen while focusing is the number the health check compares later.
Larger is sharper; the number depends on the scene, so the live view shows it against its own peak (peak hold).
"""
from __future__ import annotations

import math
import time
from typing import Any

import cv2
import numpy as np

CLIP_HIGH = 250
"""Grey levels at or above this count as clipped highlights (8-bit)."""
CLIP_LOW = 5
"""Grey levels at or below this count as crushed shadows (8-bit)."""
HIST_BINS = 64
FOCUS_MAX_PIXELS = 4_000_000
"""A larger focus box is halved before measuring (keeps one assist request under ~30 ms on a 4K frame)."""
STATS_WIDTH = 640
DEFAULT_BOX = (0.35, 0.35, 0.30, 0.30)
"""Centre focus box (x, y, w, h as fractions of the image)."""


def _gray8(image: np.ndarray) -> np.ndarray:
    if image.ndim == 3:
        image = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    if image.dtype == np.uint16:
        image = (image >> 8).astype(np.uint8)
    return image


def clamp_box(box: tuple[float, float, float, float] | None) -> tuple[float, float, float, float]:
    """A focus box in image fractions, clamped inside the image and at least 2 % wide and high."""
    if box is None:
        return DEFAULT_BOX
    vals = []
    for v in box:
        try:
            f = float(v)
        except (TypeError, ValueError):
            f = 0.0
        vals.append(f if math.isfinite(f) else 0.0)
    x, y, w, h = vals
    w, h = min(max(w, 0.02), 1.0), min(max(h, 0.02), 1.0)
    x, y = min(max(x, 0.0), 1.0 - w), min(max(y, 0.0), 1.0 - h)
    return x, y, w, h


def box_pixels(shape: tuple[int, ...], box: tuple[float, float, float, float]) -> tuple[int, int, int, int]:
    """(x, y, w, h) in pixels of a fractional box on an image of the given shape."""
    height, width = int(shape[0]), int(shape[1])
    x, y, w, h = clamp_box(box)
    x0, y0 = int(round(x * width)), int(round(y * height))
    x1, y1 = max(x0 + 2, int(round((x + w) * width))), max(y0 + 2, int(round((y + h) * height)))
    return x0, y0, min(x1, width) - x0, min(y1, height) - y0


def focus_score(image: np.ndarray, box: tuple[float, float, float, float] | None = None) -> float:
    """Tenengrad sharpness of the focus box on full-resolution pixels (0 for an empty or flat box)."""
    if image is None or image.size == 0:
        return 0.0
    x, y, w, h = box_pixels(image.shape, clamp_box(box))
    crop = _gray8(image[y:y + h, x:x + w])
    if crop.size == 0:
        return 0.0
    if crop.size > FOCUS_MAX_PIXELS:
        crop = cv2.resize(crop, (crop.shape[1] // 2, crop.shape[0] // 2), interpolation=cv2.INTER_AREA)
    gray = crop.astype(np.float32)
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    return float(np.mean(gx * gx + gy * gy))


def exposure_stats(image: np.ndarray, bins: int = HIST_BINS) -> dict[str, Any]:
    """Grey histogram (normalised to its highest bin), clipped highlights and shadows in %, mean and percentiles."""
    if image is None or image.size == 0:
        return {"histogram": [0.0] * bins, "clipped_high_pct": 0.0, "clipped_low_pct": 0.0, "mean": 0.0,
                "p1": 0, "p99": 0}
    gray = _gray8(image)
    if gray.shape[1] > STATS_WIDTH:
        scale = STATS_WIDTH / gray.shape[1]
        gray = cv2.resize(gray, (STATS_WIDTH, max(1, int(round(gray.shape[0] * scale)))),
                          interpolation=cv2.INTER_NEAREST)       # nearest: clipped pixels stay clipped
    counts = cv2.calcHist([np.ascontiguousarray(gray)], [0], None, [256], [0, 256]).ravel()
    total = float(counts.sum()) or 1.0
    coarse = counts.reshape(bins, 256 // bins).sum(axis=1)
    peak = float(coarse.max()) or 1.0
    cum = np.cumsum(counts) / total
    return {"histogram": [round(float(c) / peak, 4) for c in coarse],
            "clipped_high_pct": round(float(counts[CLIP_HIGH:].sum()) * 100.0 / total, 2),
            "clipped_low_pct": round(float(counts[:CLIP_LOW + 1].sum()) * 100.0 / total, 2),
            "mean": round(float(np.dot(np.arange(256), counts) / total), 1),
            "p1": int(np.searchsorted(cum, 0.01)), "p99": int(min(255, np.searchsorted(cum, 0.99)))}


def exposure_hint(stats: dict[str, Any]) -> str:
    """One short instruction for the technician (empty when the exposure looks fine)."""
    high, low = float(stats.get("clipped_high_pct", 0)), float(stats.get("clipped_low_pct", 0))
    if high > 2.0:
        return "Too bright: lower exposure or gain"
    if low > 10.0 and float(stats.get("mean", 0)) < 60:
        return "Too dark: raise exposure or add light"
    if float(stats.get("p99", 255)) < 150:
        return "Dim: raise exposure a little"
    return ""


def assist(image: np.ndarray, box: tuple[float, float, float, float] | None = None) -> dict[str, Any]:
    """Everything the live view's setup helpers show for one frame."""
    t0 = time.perf_counter()
    box = clamp_box(box)
    stats = exposure_stats(image)
    out: dict[str, Any] = {"focus": round(focus_score(image, box), 1), "box": [round(v, 4) for v in box],
                           "box_px": list(box_pixels(image.shape, box)) if image is not None and image.size else None,
                           **stats, "hint": exposure_hint(stats)}
    out["compute_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
    return out
