"""Synthetic textured surfaces with drawn defects and exact ground truth (lane DEFECT tests).

make_surface(): noise, illumination gradients / vignetting, grain (isotropic and brushed), broad glossy highlights,
in grey or colour. Defect painters draw scratches (any angle, 1-4 px wide, anti-aliased, light or dark), spots /
contamination (soft discs), stains (colour blobs) and dents (smooth light / dark shading pairs); each returns a
ground-truth mask so detection and false alarms can be counted.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import cv2
import numpy as np


@dataclass
class Truth:
    kind: str
    mask: np.ndarray            # bool, image shape
    info: dict = field(default_factory=dict)


@dataclass
class Scene:
    image: np.ndarray           # uint8 grey or BGR
    truths: list[Truth] = field(default_factory=list)
    mask: np.ndarray | None = None


def make_surface(w: int = 960, h: int = 720, *, seed: int = 0, base: float = 120.0, color: bool = False,
                 tint: tuple[float, float, float] = (1.0, 1.0, 1.0), noise: float = 2.0, gradient: float = 40.0,
                 grain: float = 3.0, brushed: float = 0.0, gloss: float = 0.0) -> np.ndarray:
    """float32 surface (H, W) or (H, W, 3) before quantisation."""
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    img = np.full((h, w), base, np.float32)
    if gradient:
        a = rng.uniform(0, 2 * math.pi)
        ramp = ((xx - w / 2) * math.cos(a) + (yy - h / 2) * math.sin(a)) / max(w, h)
        vign = ((xx - w / 2) ** 2 + (yy - h / 2) ** 2) / (0.25 * (w * w + h * h))
        img += gradient * ramp - 0.5 * gradient * vign
    if grain:
        g = cv2.GaussianBlur(rng.normal(0, 1, (h, w)).astype(np.float32), (0, 0), 1.5)
        img += grain * g / max(float(g.std()), 1e-6)
    if brushed:
        b = cv2.GaussianBlur(rng.normal(0, 1, (h, w)).astype(np.float32), (0, 0), sigmaX=8.0, sigmaY=0.7)
        img += brushed * b / max(float(b.std()), 1e-6)
    if gloss:
        cx, cy = rng.uniform(0.2, 0.8) * w, rng.uniform(0.2, 0.8) * h
        a = rng.uniform(0, math.pi)
        u = (xx - cx) * math.cos(a) + (yy - cy) * math.sin(a)
        v = -(xx - cx) * math.sin(a) + (yy - cy) * math.cos(a)
        img += gloss * np.exp(-(u / (0.35 * w)) ** 2 - (v / (0.08 * h + 30)) ** 2)
    if color:
        img = np.stack([img * tint[0], img * tint[1], img * tint[2]], axis=2)
    if noise:
        img = img + rng.normal(0, noise, img.shape).astype(np.float32)
    return img


def quantize(img: np.ndarray) -> np.ndarray:
    return np.clip(img + 0.5, 0, 255).astype(np.uint8)


def _add(img: np.ndarray, alpha: np.ndarray, delta) -> None:
    if img.ndim == 3:
        img += alpha[:, :, None] * np.asarray(delta, np.float32).reshape(1, 1, -1)
    else:
        img += alpha * float(np.mean(delta) if np.ndim(delta) else delta)


def scratch(img: np.ndarray, x: float, y: float, angle_deg: float, length: float, width: float,
            contrast: float) -> Truth:
    """Straight scratch centred at (x, y): anti-aliased bar with a slightly soft profile."""
    h, w = img.shape[:2]
    a = math.radians(angle_deg)
    dx, dy = math.cos(a), math.sin(a)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    u = (xx - x) * dx + (yy - y) * dy
    v = -(xx - x) * dy + (yy - y) * dx
    along = np.clip(length / 2 + 0.5 - np.abs(u), 0, 1)
    across = np.clip(width / 2 + 0.5 - np.abs(v), 0, 1)
    alpha = cv2.GaussianBlur(along * across, (0, 0), 0.5)
    _add(img, alpha, contrast)
    return Truth("scratch", alpha > 0.25, {"x": x, "y": y, "angle": angle_deg, "length": length, "width": width,
                                           "contrast": contrast})


def spot(img: np.ndarray, x: float, y: float, r: float, contrast) -> Truth:
    h, w = img.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    alpha = np.clip(r + 0.5 - np.hypot(xx - x, yy - y), 0, 1)
    alpha = cv2.GaussianBlur(alpha, (0, 0), 0.7)
    _add(img, alpha, contrast)
    return Truth("spot", alpha > 0.25, {"x": x, "y": y, "r": r, "contrast": contrast})


def stain(img: np.ndarray, x: float, y: float, r: float, bgr_delta: tuple[float, float, float]) -> Truth:
    """Colour stain: soft-edged blob that shifts the colour (BGR deltas)."""
    h, w = img.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    alpha = np.clip((r - np.hypot(xx - x, yy - y)) / (0.35 * r), 0, 1)
    alpha = cv2.GaussianBlur(alpha, (0, 0), 1.5)
    _add(img, alpha, bgr_delta)
    return Truth("stain", alpha > 0.3, {"x": x, "y": y, "r": r, "delta": bgr_delta})


def dent(img: np.ndarray, x: float, y: float, r: float, amplitude: float, light_deg: float = 30.0) -> Truth:
    """Dent under directional light: the derivative of a Gaussian bump along the light direction."""
    h, w = img.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    a = math.radians(light_deg)
    s = r / 2.0
    g = np.exp(-((xx - x) ** 2 + (yy - y) ** 2) / (2 * s * s))
    shade = -((xx - x) * math.cos(a) + (yy - y) * math.sin(a)) / s * g * math.exp(0.5)
    _add(img, shade.astype(np.float32), amplitude)
    return Truth("dent", np.hypot(xx - x, yy - y) <= r, {"x": x, "y": y, "r": r, "amplitude": amplitude})


def overlaps(defect: dict, truth: Truth, grow: int = 3) -> bool:
    """A reported defect hits a truth when its polygon (grown by a few px) covers a truth pixel."""
    pts = np.round(np.asarray(defect["polygon"], np.float64)).astype(np.int32)
    m = np.zeros(truth.mask.shape, np.uint8)
    if len(pts) >= 3:
        cv2.fillPoly(m, [pts], 1)
    cv2.polylines(m, [pts], True, 1, 1)
    if grow:
        m = cv2.dilate(m, np.ones((2 * grow + 1,) * 2, np.uint8))
    return bool((m.astype(bool) & truth.mask).any())


def score(defects: list[dict], truths: list[Truth], kinds: tuple[str, ...] | None = None) -> dict:
    """detected truths (same kind), false alarms (reports that hit no truth at all)."""
    hit = [any(d["type"] == t.kind and overlaps(d, t) for d in defects) for t in truths
           if kinds is None or t.kind in kinds]
    false = [d for d in defects if not any(overlaps(d, t) for t in truths)]
    return {"n": len(hit), "detected": int(sum(hit)), "missed": [i for i, h_ in enumerate(hit) if not h_],
            "false": false}


def random_scene(seed: int, w: int = 960, h: int = 720, *, color: bool = False, n_scratch: int = 4,
                 n_spot: int = 4, n_stain: int = 0, n_dent: int = 0, **surface) -> Scene:
    """A textured surface with non-overlapping random defects (positions kept away from the border)."""
    rng = np.random.default_rng(10_000 + seed)
    img = make_surface(w, h, seed=seed, color=color, **surface)
    truths: list[Truth] = []
    taken = np.zeros((h, w), bool)
    base = float(surface.get("base", 120.0))

    def free(x, y, r):
        x0, x1, y0, y1 = int(max(0, x - r)), int(min(w, x + r)), int(max(0, y - r)), int(min(h, y + r))
        return not taken[y0:y1, x0:x1].any()

    def claim(x, y, r):
        taken[int(max(0, y - r)):int(min(h, y + r)), int(max(0, x - r)):int(min(w, x + r))] = True

    def place(r):
        for _ in range(200):
            x, y = rng.uniform(r + 30, w - r - 30), rng.uniform(r + 30, h - r - 30)
            if free(x, y, r + 20):
                claim(x, y, r + 20)
                return x, y
        raise RuntimeError("no room for another defect")

    for _ in range(n_scratch):
        length = float(rng.uniform(40, 220))
        x, y = place(length / 2)
        sign = rng.choice([-1.0, 1.0])
        contrast = sign * float(rng.uniform(0.15, 0.3)) * base
        truths.append(scratch(img, x, y, float(rng.uniform(0, 180)), length, float(rng.choice([1, 1.5, 2, 3, 4])),
                              contrast))
    for _ in range(n_spot):
        r = float(rng.uniform(2.5, 7.0))
        x, y = place(r)
        contrast = float(rng.choice([-1.0, 1.0])) * float(rng.uniform(0.2, 0.4)) * base
        truths.append(spot(img, x, y, r, contrast))
    for _ in range(n_stain):
        r = float(rng.uniform(14, 35))
        x, y = place(r)
        d = [(-14.0, -4.0, 16.0), (16.0, -6.0, -10.0), (-12.0, 10.0, -6.0)][int(rng.integers(0, 3))]
        truths.append(stain(img, x, y, r, d))
    for _ in range(n_dent):
        r = float(rng.uniform(18, 40))
        x, y = place(r)
        truths.append(dent(img, x, y, r, float(rng.uniform(0.08, 0.14)) * base, float(rng.uniform(0, 360))))
    return Scene(quantize(img), truths)
