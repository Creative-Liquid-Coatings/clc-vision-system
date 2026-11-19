"""Simulated defects on real images, for setting up a new part before real defective parts exist.

Why: Teach needs NG examples and a regression set needs escapes it must catch, but on the first day there is often
only one good part. These helpers make clearly labelled stand-ins from a real good image: a feature removed
(inpainted from its surroundings, like a missing clip), a feature covered, the part shifted or rotated in the nest,
the image darkened or blurred (lighting / focus problems). They never replace real red-rabbit parts: the challenge
(IATF 16949 10.2.4) must use physical parts. Every helper returns (image, description) and never modifies its input.
"""
from __future__ import annotations

from typing import Any

import cv2
import numpy as np


def _rect(img: np.ndarray, x: float, y: float, w: float, h: float, pad: float = 0.0) -> tuple[int, int, int, int]:
    H, W = img.shape[:2]
    x0 = int(max(0, np.floor(x - pad)))
    y0 = int(max(0, np.floor(y - pad)))
    x1 = int(min(W, np.ceil(x + w + pad)))
    y1 = int(min(H, np.ceil(y + h + pad)))
    if x1 <= x0 or y1 <= y0:
        raise ValueError("region is outside the image")
    return x0, y0, x1, y1


def remove_feature(img: np.ndarray, x: float, y: float, w: float, h: float, *, pad: float = 3.0,
                   radius: int = 7) -> tuple[np.ndarray, dict[str, Any]]:
    """Fill a rectangle (px) from its surroundings (Telea inpainting): a missing clip, plug, label or pin."""
    x0, y0, x1, y1 = _rect(img, x, y, w, h, pad)
    mask = np.zeros(img.shape[:2], np.uint8)
    mask[y0:y1, x0:x1] = 255
    out = cv2.inpaint(img, mask, radius, cv2.INPAINT_TELEA)
    return out, {"defect": "removed", "rect_px": [x0, y0, x1 - x0, y1 - y0], "method": "inpaint (Telea)"}


def cover_feature(img: np.ndarray, x: float, y: float, w: float, h: float, *,
                  color: tuple[int, int, int] | None = None) -> tuple[np.ndarray, dict[str, Any]]:
    """Paint a rectangle with one colour (default: median of a ring around it): a covered or wrong feature."""
    x0, y0, x1, y1 = _rect(img, x, y, w, h)
    out = img.copy()
    if color is None:
        ring = img[max(0, y0 - 6):y1 + 6, max(0, x0 - 6):x1 + 6].reshape(-1, img.shape[2] if img.ndim == 3 else 1)
        color = tuple(int(v) for v in np.median(ring, axis=0))
    out[y0:y1, x0:x1] = color if img.ndim == 3 else color[0]
    return out, {"defect": "covered", "rect_px": [x0, y0, x1 - x0, y1 - y0], "color": list(color)}


def shift_part(img: np.ndarray, dx: float = 0.0, dy: float = 0.0, angle_deg: float = 0.0,
               center: tuple[float, float] | None = None) -> tuple[np.ndarray, dict[str, Any]]:
    """Move and rotate the whole picture (a part placed off-centre or rotated in the nest)."""
    H, W = img.shape[:2]
    c = center or ((W - 1) / 2.0, (H - 1) / 2.0)
    m = cv2.getRotationMatrix2D(c, angle_deg, 1.0)
    m[0, 2] += dx
    m[1, 2] += dy
    out = cv2.warpAffine(img, m, (W, H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    return out, {"defect": "shifted", "dx_px": dx, "dy_px": dy, "angle_deg": angle_deg}


def darken(img: np.ndarray, factor: float = 0.35) -> tuple[np.ndarray, dict[str, Any]]:
    """Scale brightness (a failed light or wrong exposure)."""
    out = np.clip(img.astype(np.float32) * float(factor), 0, 255).astype(img.dtype)
    return out, {"defect": "darkened", "factor": factor}


def blur(img: np.ndarray, sigma: float = 4.0) -> tuple[np.ndarray, dict[str, Any]]:
    """Gaussian blur (camera bumped out of focus, dirty lens)."""
    out = cv2.GaussianBlur(img, (0, 0), float(sigma))
    return out, {"defect": "blurred", "sigma": sigma}
