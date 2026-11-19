"""Scan images: the feature-strength heat map and the numbered, colour-coded candidate overlay (BGR uint8)."""
from __future__ import annotations

import math

import cv2
import numpy as np

from .types import KIND_COLOURS, KIND_LABELS, Candidate, Region


def _scale(w: int, h: int) -> float:
    return max(1.0, min(w, h) / 540.0)


def _region_outline(img: np.ndarray, region: Region, colour=(255, 255, 255), t: int = 1) -> None:
    if region.kind == "image":
        return
    if region.kind == "polygon":
        pts = np.round(np.asarray(region.points)).astype(np.int32)
    else:
        x0, y0, x1, y1 = region.box
        pts = np.array([[x0, y0], [x1 - 1, y0], [x1 - 1, y1 - 1], [x0, y1 - 1]], np.int32)
    cv2.polylines(img, [pts], True, colour, t, cv2.LINE_AA)


def render_heat(base: np.ndarray, strength: np.ndarray, region: Region) -> np.ndarray:
    gray = cv2.cvtColor(base, cv2.COLOR_BGR2GRAY)
    dim = cv2.cvtColor((gray.astype(np.float32) * 0.4).astype(np.uint8), cv2.COLOR_GRAY2BGR).astype(np.float32)
    s = np.clip(strength, 0.0, 1.0)
    cm = cv2.applyColorMap((np.sqrt(s) * 255).astype(np.uint8), cv2.COLORMAP_INFERNO).astype(np.float32)
    alpha = np.clip(s * 1.8, 0.0, 0.9)[:, :, None]
    out = np.clip(dim * (1.0 - alpha) + cm * alpha, 0, 255).astype(np.uint8)
    _region_outline(out, region, (200, 200, 200), int(round(_scale(*out.shape[1::-1]))))
    return out


def shape_points(shape: dict) -> np.ndarray:
    if shape["shape"] == "circle":
        a = np.linspace(0, 2 * math.pi, 48, endpoint=False)
        return np.stack([shape["cx"] + shape["r"] * np.cos(a), shape["cy"] + shape["r"] * np.sin(a)], axis=1)
    if shape["shape"] == "polygon":
        return np.asarray(shape["points"], np.float64)
    t = math.radians(shape.get("angle_deg", 0.0))
    c, s = math.cos(t), math.sin(t)
    hw, hh = shape["w"] / 2.0, shape["h"] / 2.0
    loc = np.array([[-hw, -hh], [hw, -hh], [hw, hh], [-hw, hh]])
    return np.stack([shape["cx"] + loc[:, 0] * c - loc[:, 1] * s, shape["cy"] + loc[:, 0] * s + loc[:, 1] * c], axis=1)


def _tag(img: np.ndarray, text: str, x: float, y: float, colour, k: float) -> None:
    font, fs, th = cv2.FONT_HERSHEY_SIMPLEX, 0.42 * k, max(1, int(round(k)))
    (tw, tht), base = cv2.getTextSize(text, font, fs, th)
    x0 = int(np.clip(x, 0, img.shape[1] - tw - 4))
    y0 = int(np.clip(y - tht - 4, 0, img.shape[0] - tht - 4))
    cv2.rectangle(img, (x0, y0), (x0 + tw + 4, y0 + tht + base + 2), colour, -1)
    lum = 0.114 * colour[0] + 0.587 * colour[1] + 0.299 * colour[2]
    cv2.putText(img, text, (x0 + 2, y0 + tht + 1), font, fs, (0, 0, 0) if lum > 110 else (255, 255, 255), th,
                cv2.LINE_AA)


def render_overlay(base: np.ndarray, candidates: list[Candidate], region: Region) -> np.ndarray:
    h, w = base.shape[:2]
    k = _scale(w, h)
    t = max(1, int(round(k)))
    out = base.copy()
    if region.kind != "image":
        m = region.mask(w, h)
        out[m == 0] = (out[m == 0].astype(np.float32) * 0.45).astype(np.uint8)
        _region_outline(out, region, (255, 255, 255), t)
    for c in reversed(candidates):
        col = KIND_COLOURS.get(c.kind, (200, 200, 200))
        thick = 2 * t if c.kind == "locator" else t
        if c.kind == "edge":
            x1, y1, x2, y2 = c.metrics["segment"]
            cv2.line(out, (int(x1), int(y1)), (int(x2), int(y2)), col, 2 * t, cv2.LINE_AA)
        elif c.kind == "edge_pair":
            for x1, y1, x2, y2 in c.metrics["segments"]:
                cv2.line(out, (int(x1), int(y1)), (int(x2), int(y2)), col, 2 * t, cv2.LINE_AA)
        pts = np.round(shape_points(c.shape)).astype(np.int32)
        cv2.polylines(out, [pts], True, col, thick, cv2.LINE_AA)
        top = pts[np.argmin(pts[:, 1])]
        _tag(out, c.id[1:] if c.id.startswith("c") else c.id, top[0] - 4 * k, top[1] - 2, col, k)
    kinds = [kd for kd in KIND_COLOURS if any(c.kind == kd for c in candidates)]
    y = int(8 * k)
    for kd in kinds:
        col = KIND_COLOURS[kd]
        n = sum(c.kind == kd for c in candidates)
        cv2.rectangle(out, (int(8 * k), y), (int(20 * k), y + int(10 * k)), col, -1)
        cv2.putText(out, f"{KIND_LABELS[kd]} ({n})", (int(24 * k), y + int(9 * k)), cv2.FONT_HERSHEY_SIMPLEX,
                    0.4 * k, (0, 0, 0), 3 * t, cv2.LINE_AA)
        cv2.putText(out, f"{KIND_LABELS[kd]} ({n})", (int(24 * k), y + int(9 * k)), cv2.FONT_HERSHEY_SIMPLEX,
                    0.4 * k, (255, 255, 255), t, cv2.LINE_AA)
        y += int(14 * k)
    return out
