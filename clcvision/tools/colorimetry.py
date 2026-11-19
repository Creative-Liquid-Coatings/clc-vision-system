"""Colorimetry helpers: sRGB/BGR -> CIE L*a*b* (D65) and CIEDE2000.

CIEDE2000 follows Sharma, Wu and Dalal, "The CIEDE2000 color-difference formula: implementation notes,
supplementary test data, and mathematical observations", Color Res. Appl. 30(1), 2005, including the
notes that trip most implementations (lane 05 pitfall 12):

* h' = 0 when a' = b' = 0; hue angles in degrees in [0, 360).
* When C'1 * C'2 = 0 the hue difference is 0 and the mean hue is h'1 + h'2 (no averaging).
* The mean hue uses the +/-360 correction only when |h'1 - h'2| > 180.

The functions are vectorised (broadcasting over leading axes) so colour-area tools can evaluate every
ROI pixel against one reference.
"""
from __future__ import annotations

import math

import cv2
import numpy as np

_POW25_7 = 25.0 ** 7


def bgr_to_lab(bgr: np.ndarray) -> np.ndarray:
    """BGR uint8 (..., 3) -> float32 L*a*b* (L 0..100, D65, sRGB transfer curve) via OpenCV float path.

    OpenCV's float conversion takes BGR/255, applies the sRGB gamma and the D65 white point, which gives
    proper L*a*b* scale (the uint8 path rescales L to 0..255 and offsets a/b by 128)."""
    arr = np.asarray(bgr)
    flat = arr.reshape(-1, 1, 3).astype(np.float32) * np.float32(1.0 / 255.0)
    lab = cv2.cvtColor(flat, cv2.COLOR_BGR2Lab)
    return lab.reshape(arr.shape[:-1] + (3,))


def ciede2000(lab1, lab2, k_l: float = 1.0, k_c: float = 1.0, k_h: float = 1.0) -> np.ndarray:
    """CIEDE2000 colour difference between L*a*b* arrays (last axis = L, a, b); broadcasts."""
    a = np.asarray(lab1, np.float64)
    b = np.asarray(lab2, np.float64)
    l1, a1, b1 = a[..., 0], a[..., 1], a[..., 2]
    l2, a2, b2 = b[..., 0], b[..., 1], b[..., 2]

    c1 = np.hypot(a1, b1)
    c2 = np.hypot(a2, b2)
    c_bar7 = ((c1 + c2) / 2.0) ** 7
    g = 0.5 * (1.0 - np.sqrt(c_bar7 / (c_bar7 + _POW25_7)))
    a1p = (1.0 + g) * a1
    a2p = (1.0 + g) * a2
    c1p = np.hypot(a1p, b1)
    c2p = np.hypot(a2p, b2)
    h1p = np.where((a1p == 0) & (b1 == 0), 0.0, np.mod(np.degrees(np.arctan2(b1, a1p)), 360.0))
    h2p = np.where((a2p == 0) & (b2 == 0), 0.0, np.mod(np.degrees(np.arctan2(b2, a2p)), 360.0))

    d_lp = l2 - l1
    d_cp = c2p - c1p
    chroma_zero = (c1p * c2p) == 0
    dh = h2p - h1p
    dh = np.where(dh > 180.0, dh - 360.0, np.where(dh < -180.0, dh + 360.0, dh))
    dh = np.where(chroma_zero, 0.0, dh)
    d_hp = 2.0 * np.sqrt(c1p * c2p) * np.sin(np.radians(dh / 2.0))

    l_bar = (l1 + l2) / 2.0
    c_barp = (c1p + c2p) / 2.0
    h_sum = h1p + h2p
    h_bar = np.where(np.abs(h1p - h2p) <= 180.0, h_sum / 2.0,
                     np.where(h_sum < 360.0, (h_sum + 360.0) / 2.0, (h_sum - 360.0) / 2.0))
    h_bar = np.where(chroma_zero, h_sum, h_bar)

    t = (1.0 - 0.17 * np.cos(np.radians(h_bar - 30.0)) + 0.24 * np.cos(np.radians(2.0 * h_bar))
         + 0.32 * np.cos(np.radians(3.0 * h_bar + 6.0)) - 0.20 * np.cos(np.radians(4.0 * h_bar - 63.0)))
    d_theta = 30.0 * np.exp(-(((h_bar - 275.0) / 25.0) ** 2))
    c_barp7 = c_barp ** 7
    r_c = 2.0 * np.sqrt(c_barp7 / (c_barp7 + _POW25_7))
    l50 = (l_bar - 50.0) ** 2
    s_l = 1.0 + 0.015 * l50 / np.sqrt(20.0 + l50)
    s_c = 1.0 + 0.045 * c_barp
    s_h = 1.0 + 0.015 * c_barp * t
    r_t = -np.sin(np.radians(2.0 * d_theta)) * r_c

    tl = d_lp / (k_l * s_l)
    tc = d_cp / (k_c * s_c)
    th = d_hp / (k_h * s_h)
    return np.sqrt(np.maximum(tl * tl + tc * tc + th * th + r_t * tc * th, 0.0))


def delta_e00(lab1, lab2) -> float:
    """Scalar convenience wrapper around ciede2000."""
    return float(ciede2000(np.asarray(lab1, np.float64), np.asarray(lab2, np.float64)))


def trimmed_lab_mean(lab: np.ndarray, trim_pct: float) -> np.ndarray:
    """Mean L*a*b* after dropping the darkest and brightest trim_pct % of pixels by L* (sparkle, specks)."""
    pixels = np.asarray(lab, np.float64).reshape(-1, 3)
    if pixels.shape[0] == 0:
        raise ValueError("no pixels")
    if trim_pct > 0 and pixels.shape[0] >= 3:
        lo, hi = np.percentile(pixels[:, 0], [trim_pct, 100.0 - trim_pct])
        kept = pixels[(pixels[:, 0] >= lo) & (pixels[:, 0] <= hi)]
        if kept.shape[0] > 0:
            pixels = kept
    mean = pixels.mean(axis=0)
    if not all(math.isfinite(float(v)) for v in mean):
        raise ValueError("non-finite colour")
    return mean
