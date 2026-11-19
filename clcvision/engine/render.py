"""Overlay rendering for the operator screen, reports and the image archive.

Colours follow the tool status (OK green, NG red, ERROR magenta, report-only blue, not executed grey);
overlay styles 'warn' (orange: rejected points) and 'info' (cyan: search windows, annuli) keep their own
colour. Geometry is drawn anti-aliased with 4 fractional bits, so pixel-centred sub-pixel coordinates
land where the tools measured them.
"""
from __future__ import annotations

from typing import Any, Iterable

import cv2
import numpy as np

from ..model.results import ToolResult
from ..model.status import ToolStatus, TotalStatus

STATUS_BGR = {
    ToolStatus.OK: (60, 190, 60), ToolStatus.NG: (40, 40, 230), ToolStatus.ERROR: (220, 40, 220),
    ToolStatus.REPORT_ONLY: (230, 140, 40), ToolStatus.NOT_EXECUTED: (150, 150, 150),
    ToolStatus.DISABLED: (110, 110, 110),
}
STYLE_BGR = {"warn": (0, 165, 255), "info": (210, 200, 40)}
TOTAL_BGR = {TotalStatus.OK: (60, 170, 60), TotalStatus.NG: (40, 40, 210), TotalStatus.NOT_EVALUATED: (200, 40, 200),
             TotalStatus.TIMEOUT: (0, 140, 255), TotalStatus.ABORTED: (0, 140, 255),
             TotalStatus.CHALLENGE_PASS: (60, 170, 60), TotalStatus.CHALLENGE_FAIL: (40, 40, 210)}
_SHIFT = 4
_ONE = 1 << _SHIFT


def to_bgr8(image: np.ndarray) -> np.ndarray:
    """BGR uint8 copy of a Mono8 / Mono16 (MSB-aligned) / BGR8 frame."""
    img = np.asarray(image)
    if img.ndim == 3 and img.shape[2] == 1:
        img = img[:, :, 0]
    if img.dtype == np.uint16:
        img = (img.astype(np.float32) / 257.0 + 0.5).astype(np.uint8)
    if img.dtype != np.uint8 or img.ndim not in (2, 3) or (img.ndim == 3 and img.shape[2] != 3):
        raise ValueError(f"cannot render a {img.dtype} {img.shape} image")
    return cv2.cvtColor(img, cv2.COLOR_GRAY2BGR) if img.ndim == 2 else img.copy()


def _fixed(points: np.ndarray) -> np.ndarray:
    return np.round(np.clip(points, -1e5, 1e5) * _ONE).astype(np.int32)


def _draw(canvas: np.ndarray, kind: str, pts: np.ndarray, color: tuple[int, int, int], thick: int) -> None:
    if kind in ("polygon", "polyline") and len(pts) >= 2:
        cv2.polylines(canvas, [_fixed(pts).reshape(-1, 1, 2)], kind == "polygon", color, thick, cv2.LINE_AA, _SHIFT)
    elif kind == "line" and len(pts) >= 2:
        a, b = _fixed(pts[:2])
        cv2.line(canvas, tuple(int(v) for v in a), tuple(int(v) for v in b), color, thick, cv2.LINE_AA, _SHIFT)
    elif kind == "circle" and len(pts) >= 2:
        radius = float(np.hypot(*(pts[1] - pts[0])))
        centre = tuple(int(v) for v in _fixed(pts[0]))
        cv2.circle(canvas, centre, int(round(min(radius, 1e5) * _ONE)), color, thick, cv2.LINE_AA, _SHIFT)
    elif kind == "point":
        size = 3.0 * thick
        for p in pts:
            for d in (np.array([size, 0.0]), np.array([0.0, size])):
                a, b = _fixed(np.stack([p - d, p + d]))
                cv2.line(canvas, tuple(int(v) for v in a), tuple(int(v) for v in b), color, thick, cv2.LINE_AA, _SHIFT)


def _text(canvas: np.ndarray, text: str, at: np.ndarray, color, scale: float, thick: int) -> None:
    x = int(np.clip(at[0], 0, canvas.shape[1] - 1))
    y = int(np.clip(at[1], 12, canvas.shape[0] - 1))
    cv2.putText(canvas, text, (x, y), cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), thick + 2, cv2.LINE_AA)
    cv2.putText(canvas, text, (x, y), cv2.FONT_HERSHEY_SIMPLEX, scale, color, thick, cv2.LINE_AA)


def render_overlays(image: np.ndarray, tool_results: Iterable[ToolResult], total: Any = None) -> np.ndarray:
    """BGR copy of the image with every tool's overlays, labels and (if total is given) a result banner.

    total may be a TotalStatus or an Execution (then first_fail / reason_code are shown too)."""
    canvas = to_bgr8(image)
    h, w = canvas.shape[:2]
    thick = max(1, int(round(min(h, w) / 600)))
    font = 0.45 * thick
    for res in tool_results:
        color = STATUS_BGR.get(res.status, (200, 200, 200))
        anchor = None
        for overlay in res.overlays:
            pts = np.asarray(overlay.points, np.float64).reshape(-1, 2)
            if pts.size == 0 or not np.all(np.isfinite(pts)):
                continue
            ov_color = STYLE_BGR.get(overlay.style, color)
            _draw(canvas, overlay.kind, pts, ov_color, thick)
            if overlay.kind == "text" and overlay.label:
                _text(canvas, overlay.label, pts[0], ov_color, font, thick)
            if anchor is None:
                anchor = pts.min(axis=0)
        if anchor is not None:
            label = f"{res.tool_id} {res.status.name}"
            _text(canvas, label, anchor + np.array([0.0, -4.0 * thick]), color, font, thick)
    if total is not None:
        status = getattr(total, "total", total)
        try:
            status = TotalStatus(status)
        except ValueError:
            status = TotalStatus.NONE
        text = status.name
        if getattr(total, "first_fail", None):
            text += f"  first fail: {total.first_fail} ({total.reason_code})"
        bar = int(28 * thick)
        cv2.rectangle(canvas, (0, 0), (w - 1, bar), TOTAL_BGR.get(status, (120, 120, 120)), -1)
        cv2.putText(canvas, text, (8 * thick, int(bar * 0.75)), cv2.FONT_HERSHEY_SIMPLEX, 0.7 * thick,
                    (255, 255, 255), max(1, thick + 1), cv2.LINE_AA)
    return canvas
