"""Image encoding for the web layer: evidence/library images, thumbnails and burned-in overlays.

Why here and not in the browser only: the SVG overlay in the browser is the interactive view, but exports, links
in e-mails and the results CSV need a self-contained JPEG with the judgement drawn on it. Drawing follows the
geometry contract: image px, pixel-centred, which is also OpenCV's convention (so no half-pixel shift here; the
browser adds 0.5 px because SVG pixels are edge-anchored).
"""
from __future__ import annotations

import math
import threading
from collections import OrderedDict
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import cv2
import numpy as np

IMAGE_SUFFIXES = {".png", ".bmp", ".tif", ".tiff", ".jpg", ".jpeg", ".pgm", ".ppm"}
STYLE_BGR: dict[str, tuple[int, int, int]] = {
    "ok": (59, 138, 31), "ng": (40, 40, 198), "warn": (0, 106, 178), "info": (192, 101, 21),
}
_SHIFT = 4                       # cv2 sub-pixel drawing: coordinates x 16
_SCALE = float(1 << _SHIFT)


def to_bgr8(img: np.ndarray) -> np.ndarray:
    """Any frame (mono8, mono16, BGR, BGRA) as 8-bit BGR for display. 16-bit is scaled by its actual range so a
    12-bit camera in a 16-bit container is not displayed almost black."""
    a = np.asarray(img)
    if a.dtype != np.uint8:
        f = a.astype(np.float32)
        lo, hi = float(f.min()) if f.size else 0.0, float(f.max()) if f.size else 1.0
        f = (f - lo) * (255.0 / (hi - lo)) if hi > lo else np.zeros_like(f)
        a = np.clip(f, 0, 255).astype(np.uint8)
    if a.ndim == 2:
        return cv2.cvtColor(a, cv2.COLOR_GRAY2BGR)
    if a.ndim == 3 and a.shape[2] == 1:
        return cv2.cvtColor(a[:, :, 0], cv2.COLOR_GRAY2BGR)
    if a.ndim == 3 and a.shape[2] == 4:
        return cv2.cvtColor(a, cv2.COLOR_BGRA2BGR)
    if a.ndim == 3 and a.shape[2] == 3:
        return np.ascontiguousarray(a)
    raise ValueError(f"unsupported image shape {a.shape}")


def encode_png(img: np.ndarray) -> bytes:
    """Lossless PNG; mono and 16-bit images are kept as they are (evidence must not be altered)."""
    a = np.asarray(img)
    ok, buf = cv2.imencode(".png", a if a.dtype in (np.uint8, np.uint16) else to_bgr8(a))
    if not ok:
        raise ValueError("PNG encoding failed")
    return buf.tobytes()


def encode_jpeg(img: np.ndarray, quality: int = 85) -> bytes:
    ok, buf = cv2.imencode(".jpg", to_bgr8(img), [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    if not ok:
        raise ValueError("JPEG encoding failed")
    return buf.tobytes()


def thumbnail(img: np.ndarray, max_side: int = 320) -> np.ndarray:
    a = to_bgr8(img)
    h, w = a.shape[:2]
    s = max(h, w)
    if s <= max_side:
        return a
    f = max_side / float(s)
    return cv2.resize(a, (max(1, round(w * f)), max(1, round(h * f))), interpolation=cv2.INTER_AREA)


def read_image_file(path: str | Path) -> np.ndarray | None:
    """Read an image file (Unicode-safe on Windows via imdecode). None when missing, not an image type, or unreadable."""
    p = Path(path)
    if p.suffix.lower() not in IMAGE_SUFFIXES or not p.is_file():
        return None
    data = np.fromfile(str(p), dtype=np.uint8)
    if data.size == 0:
        return None
    return cv2.imdecode(data, cv2.IMREAD_UNCHANGED)


def _pts(points: list[list[float]]) -> np.ndarray:
    return np.round(np.asarray([p[:2] for p in points], dtype=np.float64) * _SCALE).astype(np.int32).reshape(-1, 1, 2)


def circle_params(points: list[list[float]]) -> tuple[float, float, float] | None:
    """Circle overlay conventions accepted: [[cx, cy, r]], [[cx, cy], [r]] or [[cx, cy], [x_on_rim, y_on_rim]]."""
    if not points or len(points[0]) < 2:
        return None
    cx, cy = points[0][0], points[0][1]
    if len(points[0]) >= 3:
        r = points[0][2]
    elif len(points) >= 2 and len(points[1]) == 1:
        r = points[1][0]
    elif len(points) >= 2 and len(points[1]) >= 2:
        r = math.hypot(points[1][0] - cx, points[1][1] - cy)
    else:
        return None
    return (cx, cy, abs(r)) if r and math.isfinite(r) else None


def draw_overlays(img: np.ndarray, overlays: Iterable[Mapping[str, Any]]) -> np.ndarray:
    """Burn overlays (dicts from views.overlay_dict) into a BGR copy. Line width scales with the image size."""
    out = to_bgr8(img).copy()
    h, w = out.shape[:2]
    thick = max(1, round(max(h, w) / 500))
    font_scale = max(0.4, max(h, w) / 1400)
    for o in overlays:
        colour = STYLE_BGR.get(str(o.get("style")), STYLE_BGR["info"])
        pts = o.get("points") or []
        kind = o.get("kind")
        label = str(o.get("label") or "")
        anchor: tuple[float, float] | None = (pts[0][0], pts[0][1]) if pts else None
        if kind in ("polygon", "polyline", "line") and len(pts) >= 2:
            cv2.polylines(out, [_pts(pts)], kind == "polygon", colour, thick, cv2.LINE_AA, _SHIFT)
        elif kind == "point":
            arm = 6 * thick
            for p in pts:
                x, y = p[0], p[1]
                cv2.line(out, (round((x - arm) * _SCALE), round(y * _SCALE)), (round((x + arm) * _SCALE), round(y * _SCALE)),
                         colour, thick, cv2.LINE_AA, _SHIFT)
                cv2.line(out, (round(x * _SCALE), round((y - arm) * _SCALE)), (round(x * _SCALE), round((y + arm) * _SCALE)),
                         colour, thick, cv2.LINE_AA, _SHIFT)
        elif kind == "circle":
            c = circle_params(pts)
            if c is not None:
                cv2.circle(out, (round(c[0] * _SCALE), round(c[1] * _SCALE)), round(c[2] * _SCALE), colour, thick,
                           cv2.LINE_AA, _SHIFT)
                anchor = (c[0] - c[2], c[1] - c[2])
        if label and anchor is not None:
            org = (int(max(0, min(w - 10, anchor[0]))), int(max(12, min(h - 4, anchor[1] - 4))))
            cv2.putText(out, label, org, cv2.FONT_HERSHEY_SIMPLEX, font_scale, (0, 0, 0), thick + 2, cv2.LINE_AA)
            cv2.putText(out, label, org, cv2.FONT_HERSHEY_SIMPLEX, font_scale, colour, thick, cv2.LINE_AA)
    return out


class BytesLRU:
    """Small thread-safe LRU for encoded thumbnails (requests are served from the thread pool concurrently)."""

    def __init__(self, capacity: int = 256) -> None:
        self._capacity = capacity
        self._data: OrderedDict[str, bytes] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: str) -> bytes | None:
        with self._lock:
            value = self._data.get(key)
            if value is not None:
                self._data.move_to_end(key)
            return value

    def put(self, key: str, value: bytes) -> None:
        with self._lock:
            self._data[key] = value
            self._data.move_to_end(key)
            while len(self._data) > self._capacity:
                self._data.popitem(last=False)

    def discard(self, key: str) -> None:
        with self._lock:
            self._data.pop(key, None)
