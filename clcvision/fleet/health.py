"""Imaging-health metrics computed from grabbed frames (lane 14 section 4.5, camera-plan section 6).

Why: a camera can keep delivering frames while it is slowly going wrong (lens ring turned, window dirty, light
ageing). Comparing every frame's focus and brightness with the installation baseline turns that drift into a
visible warning or fault before it turns into escapes.
"""
from __future__ import annotations

import cv2
import numpy as np

from ..model.camera import HealthBaseline

FOCUS_DROP_FAULT = 0.30
"""Focus (Tenengrad) more than 30 % below the baseline is a fault: the inspection can no longer be trusted."""

BRIGHTNESS_DRIFT_WARN = 0.15
"""Mean brightness more than 15 % away from the baseline is a warning (light ageing, exposure change)."""

SATURATION_WARN_PCT = 0.5
"""More than 0.5 % clipped pixels is a warning: clipped colour and edge measurements are biased."""


def gray_float(image: np.ndarray) -> np.ndarray:
    """Grey image as float32 on a 0..255 scale regardless of bit depth or channel count."""
    if image.ndim == 3:
        image = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    gray = image.astype(np.float32)
    if image.dtype == np.uint16:
        gray *= np.float32(255.0 / 65535.0)
    return gray


def image_metrics(image: np.ndarray) -> dict[str, float]:
    """Mean brightness (0..255), saturated pixel percentage and Tenengrad focus of a frame image."""
    if image.size == 0:
        raise ValueError("cannot measure an empty image")
    top = 65534 if image.dtype == np.uint16 else 254
    raw = image if image.ndim == 2 else image.max(axis=2)
    saturated = float(np.count_nonzero(raw >= top)) * 100.0 / float(raw.size)
    gray = gray_float(image)
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    tenengrad = float(np.mean(gx * gx + gy * gy))
    return {"mean": float(gray.mean()), "saturated_pct": saturated, "focus_tenengrad": tenengrad,
            "width": float(image.shape[1]), "height": float(image.shape[0])}


def evaluate(metrics: dict[str, float], baseline: HealthBaseline | None) -> tuple[list[str], list[str], dict[str, float]]:
    """(warnings, faults, derived metrics) of one sample against the optional baseline."""
    warnings: list[str] = []
    faults: list[str] = []
    derived: dict[str, float] = {}
    if metrics["saturated_pct"] > SATURATION_WARN_PCT:
        warnings.append(f"{metrics['saturated_pct']:.2f} % of pixels saturated (limit {SATURATION_WARN_PCT} %): "
                        "reduce exposure or light")
    if baseline is None:
        return warnings, faults, derived
    if baseline.focus_tenengrad:
        ratio = metrics["focus_tenengrad"] / baseline.focus_tenengrad
        derived["focus_ratio"] = ratio
        if ratio < 1.0 - FOCUS_DROP_FAULT:
            faults.append(f"focus {ratio * 100:.0f} % of baseline (fault below {100 - FOCUS_DROP_FAULT * 100:.0f} %): "
                          "check lens focus ring, window cleanliness and part seating")
    if baseline.tile_mean:
        drift = (metrics["mean"] - baseline.tile_mean) / baseline.tile_mean
        derived["brightness_drift_pct"] = drift * 100.0
        if abs(drift) > BRIGHTNESS_DRIFT_WARN:
            warnings.append(f"brightness {drift * 100:+.0f} % vs baseline (limit +-{BRIGHTNESS_DRIFT_WARN * 100:.0f} %): "
                            "check light, exposure and ambient light")
    return warnings, faults, derived
