"""Pixel stage of the auto-detect scan: frame statistics and per-pixel feature maps.

Every map covers the CROP = user-region bounding box + a margin (offset x0, y0 in image px) at full resolution:

* mean image of all frames and the per-pixel temporal noise (after removing each frame's global exposure offset);
  one frame -> Immerkaer's single-image noise estimate,
* white / black top-hat at three structuring-element sizes (bright resp. dark features smaller than the element:
  clips, pins, plugs / holes, slots); the middle size drives detection, the maximum drives the heat map,
* gradient magnitude (edges), local standard deviation (texture), L*a*b* of the mean image (colour distinctness),
* the part (foreground) mask inside the region: GrabCut seeded by the region (outside = background), cleaned
  with morphology; falls back to the whole region when the segmentation is implausible.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import cv2
import numpy as np

from ..tools.colorimetry import bgr_to_lab
from .types import Region, ScanOptions


def to_bgr8(img: np.ndarray) -> np.ndarray:
    """Any grey / BGR / BGRA, 8/16-bit or float image -> contiguous BGR uint8."""
    a = np.asarray(img)
    if a.dtype != np.uint8:
        if np.issubdtype(a.dtype, np.floating):
            a = np.nan_to_num(a.astype(np.float32))
            a = a * 255.0 if float(a.max(initial=0.0)) <= 1.5 else a
            a = np.clip(a + 0.5, 0, 255).astype(np.uint8)
        else:
            top = float(a.max(initial=0))
            bits = max(8, int(math.ceil(math.log2(top + 1.0)))) if top > 0 else 8
            a = np.clip(a.astype(np.float64) * (255.0 / (2 ** bits - 1)) + 0.5, 0, 255).astype(np.uint8)
    if a.ndim == 2:
        a = cv2.cvtColor(a, cv2.COLOR_GRAY2BGR)
    elif a.ndim == 3 and a.shape[2] == 1:
        a = cv2.cvtColor(a[:, :, 0], cv2.COLOR_GRAY2BGR)
    elif a.ndim == 3 and a.shape[2] == 4:
        a = cv2.cvtColor(a, cv2.COLOR_BGRA2BGR)
    elif not (a.ndim == 3 and a.shape[2] == 3):
        raise ValueError(f"unsupported image shape {a.shape}")
    return np.ascontiguousarray(a)


def odd(v: float, lo: int = 3) -> int:
    k = max(lo, int(round(v)))
    return k if k % 2 else k + 1


def immerkaer_sigma(gray: np.ndarray, mask: np.ndarray | None = None) -> float:
    """Single-image Gaussian noise estimate (Immerkaer 1996), robust to edges via a median-based scale."""
    k = np.array([[1, -2, 1], [-2, 4, -2], [1, -2, 1]], np.float32)
    r = np.abs(cv2.filter2D(gray.astype(np.float32), -1, k, borderType=cv2.BORDER_REFLECT))[1:-1, 1:-1]
    if mask is not None:
        vals = r[mask[1:-1, 1:-1] > 0]
        r = vals if vals.size > 100 else r.ravel()
    # mean |r| = sigma * 6 * sqrt(2/pi) for pure noise; the median of a half-normal is 0.6745 sigma_r
    return float(np.median(r) / 0.6745 / 6.0)


@dataclass
class Maps:
    x0: int
    y0: int
    gray: np.ndarray                       # mean grey of the crop (float32)
    frames: list[np.ndarray]               # per-frame grey crops (float32, exposure offset removed)
    offsets: list[float]                   # per-frame global grey offset vs the mean (exposure drift)
    bgr: np.ndarray                        # mean BGR crop (uint8)
    noise: float                           # robust single-frame noise sigma (grey levels)
    noise_map: np.ndarray                  # per-pixel single-frame sigma (float32)
    tophat: np.ndarray                     # detection-scale white top-hat
    blackhat: np.ndarray                   # detection-scale black top-hat
    tophat_large: np.ndarray               # large-scale white top-hat (labels, big bright parts)
    tophat_small: np.ndarray               # small-scale hats: narrow features next to large dark/bright areas
    blackhat_small: np.ndarray
    blackhat_large: np.ndarray
    hat_max: np.ndarray                    # max over all scales of both hats (heat map)
    grad: np.ndarray                       # gradient magnitude, grey levels per px
    local_std: np.ndarray                  # local standard deviation (texture)
    lab: np.ndarray                        # L*a*b* of the mean crop
    region: np.ndarray                     # uint8 0/255 user region inside the crop
    part: np.ndarray                       # uint8 0/255 part mask inside the crop
    allowed: np.ndarray                    # bool: where candidates may lie (region & dilated part)
    part_lab: np.ndarray                   # median L*a*b* of the part
    colour_de: np.ndarray                  # CIE76 distance of each pixel to the part colour
    strength: np.ndarray                   # float32 0..1 feature strength
    scales: dict[str, int] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    @property
    def shape(self) -> tuple[int, int]:
        return self.gray.shape[:2]


def hats(gray: np.ndarray, k: int, max_direct: int = 17) -> tuple[np.ndarray, np.ndarray]:
    """White and black top-hat with an elliptical element of diameter k px. Large elements run on a reduced image
    (area interpolation) and are scaled back, which keeps every scale in the same few milliseconds."""
    h, w = gray.shape[:2]
    f = 1
    while k / f > max_direct:
        f *= 2
    src = gray if f == 1 else cv2.resize(gray, (max(8, w // f), max(8, h // f)), interpolation=cv2.INTER_AREA)
    kk = odd(k / f)
    se = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (kk, kk))
    top = cv2.morphologyEx(src, cv2.MORPH_TOPHAT, se, borderType=cv2.BORDER_REPLICATE)
    black = cv2.morphologyEx(src, cv2.MORPH_BLACKHAT, se, borderType=cv2.BORDER_REPLICATE)
    if f > 1:
        top = cv2.resize(top, (w, h), interpolation=cv2.INTER_LINEAR)
        black = cv2.resize(black, (w, h), interpolation=cv2.INTER_LINEAR)
    return top, black


def scales_for(region: Region, opts: ScanOptions) -> dict[str, int]:
    x0, y0, x1, y1 = region.box
    base = min(x1 - x0, y1 - y0)
    mid = odd(opts.feature_px * 1.6) if opts.feature_px else odd(min(81, max(9, base / 18.0)))
    return {"small": odd(max(5, mid // 2)), "mid": mid, "large": odd(min(161, mid * 2 + 1)),
            "margin": int(max(8, min(64, mid)))}


def _preseed(small: np.ndarray, gc: np.ndarray) -> None:
    """Without context outside the region, most 'probably foreground' pixels are background and GrabCut's
    foreground model starts polluted. Pre-label pixels close in colour to the border band as probable
    background (k-means model of the band), when that leaves a plausible foreground."""
    lab = cv2.cvtColor(small, cv2.COLOR_BGR2LAB).reshape(-1, 3).astype(np.float32)
    flat = gc.reshape(-1)
    bg = lab[flat == cv2.GC_BGD]
    if bg.shape[0] < 30:
        return
    k = 3 if bg.shape[0] >= 90 else 1
    crit = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 20, 0.5)
    _, _, centres = cv2.kmeans(bg, k, None, crit, 2, cv2.KMEANS_PP_CENTERS)
    d = np.min(np.linalg.norm(lab[:, None, :] - centres[None, :, :], axis=2), axis=1)
    db = np.min(np.linalg.norm(bg[:, None, :] - centres[None, :, :], axis=2), axis=1)
    t = max(12.0, 1.5 * float(np.percentile(db, 95)))
    cand = (flat == cv2.GC_PR_FGD)
    fg = cand & (d > t)
    if 0.02 * cand.sum() <= fg.sum() <= 0.9 * cand.sum():
        flat[cand & ~fg] = cv2.GC_PR_BGD


def part_mask(bgr: np.ndarray, region: np.ndarray, k_small: int) -> tuple[np.ndarray, str | None]:
    """GrabCut foreground inside the region (outside the region = background). Returns (mask, note)."""
    h, w = region.shape
    f = max(1, int(math.ceil(max(h, w) / 200.0)))
    sw, sh = max(16, w // f), max(16, h // f)
    small = cv2.resize(bgr, (sw, sh), interpolation=cv2.INTER_AREA)
    rs = cv2.resize(region, (sw, sh), interpolation=cv2.INTER_NEAREST)
    gc = np.full((sh, sw), cv2.GC_BGD, np.uint8)
    gc[rs > 0] = cv2.GC_PR_FGD
    cv2.setRNGSeed(20261119)                                         # GrabCut / k-means: reproducible scans
    if np.count_nonzero(gc == cv2.GC_BGD) < 0.03 * gc.size:      # region fills the crop: the image border is
        b = max(2, int(0.05 * min(sh, sw)))                         # background (parts are framed with a margin)
        band = np.zeros_like(rs)
        band[:b, :] = band[-b:, :] = 1
        band[:, :b] = band[:, -b:] = 1
        gc[(band > 0) & (rs > 0)] = cv2.GC_BGD
        _preseed(small, gc)
    try:
        bgd, fgd = np.zeros((1, 65), np.float64), np.zeros((1, 65), np.float64)
        cv2.grabCut(small, gc, None, bgd, fgd, 3, cv2.GC_INIT_WITH_MASK)
    except cv2.error:
        return region.copy(), "part segmentation failed; using the whole region"
    fg = np.where((gc == cv2.GC_FGD) | (gc == cv2.GC_PR_FGD), 255, 0).astype(np.uint8)
    fg = cv2.resize(fg, (w, h), interpolation=cv2.INTER_LINEAR)
    fg = np.where(fg > 127, 255, 0).astype(np.uint8)
    se = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (odd(k_small / 2), odd(k_small / 2)))
    fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, se)
    fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_small, k_small)))
    fg &= region
    n, labels, stats, _ = cv2.connectedComponentsWithStats(fg, connectivity=8)
    if n > 1:
        areas = stats[1:, cv2.CC_STAT_AREA]
        keep = np.flatnonzero(areas >= max(0.04 * areas.max(), 64)) + 1
        fg = np.where(np.isin(labels, keep), 255, 0).astype(np.uint8)
    frac = np.count_nonzero(fg) / max(1, np.count_nonzero(region))
    if frac < 0.08 or frac > 0.995:
        return region.copy(), f"part segmentation covered {frac:.0%} of the region; using the whole region"
    return fg, None


def compute_maps(frames: list[np.ndarray], mean_bgr: np.ndarray, region: Region, opts: ScanOptions) -> Maps:
    """frames: BGR uint8 full images (>= 1); mean_bgr: their mean (BGR uint8, full image)."""
    H, W = mean_bgr.shape[:2]
    sc = scales_for(region, opts)
    rx0, ry0, rx1, ry1 = region.box
    m = sc["margin"]
    x0, y0, x1, y1 = max(0, rx0 - m), max(0, ry0 - m), min(W, rx1 + m), min(H, ry1 + m)
    region_full = region.mask(W, H)
    reg = np.ascontiguousarray(region_full[y0:y1, x0:x1])
    grays = [cv2.cvtColor(f[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY).astype(np.float32) for f in frames]
    n = len(grays)
    gray = np.mean(np.stack(grays), axis=0) if n > 1 else grays[0].copy()
    sel = reg > 0
    offsets = [float(np.mean(g[sel] - gray[sel])) if n > 1 else 0.0 for g in grays]
    if n > 1:
        grays = [g - o for g, o in zip(grays, offsets)]
    single = immerkaer_sigma(grays[0], reg)
    if n >= 3:
        stack = np.stack(grays)
        var = stack.var(axis=0) * (n / (n - 1.0))
        temporal = float(np.sqrt(np.median(var[sel])))
        noise = max(0.5, temporal)
        local = np.sqrt(cv2.blur(var, (7, 7)))
        noise_map = np.clip(local, 0.5 * noise, 8.0 * noise).astype(np.float32)
    else:
        temporal = float("nan")
        noise = max(1.0, single)          # compressed video smooths spatial noise: never trust < 1 grey level
        noise_map = np.full(gray.shape, noise, np.float32)
    smooth = cv2.GaussianBlur(gray, (0, 0), 0.8)
    top, black = hats(smooth, sc["mid"])
    hat_max = np.maximum(top, black)
    top_small, black_small = hats(smooth, sc["small"])
    hat_max = np.maximum(hat_max, np.maximum(top_small, black_small))
    top_large, black_large = hats(smooth, sc["large"])
    hat_max = np.maximum(hat_max, 0.6 * np.maximum(top_large, black_large))
    g1 = cv2.GaussianBlur(gray, (0, 0), 1.0)
    gx = cv2.Sobel(g1, cv2.CV_32F, 1, 0, ksize=3) / 8.0
    gy = cv2.Sobel(g1, cv2.CV_32F, 0, 1, ksize=3) / 8.0
    grad = cv2.magnitude(gx, gy)
    ks = sc["small"]
    mu = cv2.blur(gray, (ks, ks))
    local_std = np.sqrt(np.maximum(cv2.blur(gray * gray, (ks, ks)) - mu * mu, 0.0)).astype(np.float32)
    bgr = np.ascontiguousarray(mean_bgr[y0:y1, x0:x1])
    lab = bgr_to_lab(cv2.GaussianBlur(bgr, (0, 0), 1.0))
    notes: list[str] = []
    if opts.use_part_mask:
        part, note = part_mask(bgr, reg, sc["small"])
        if note:
            notes.append(note)
    else:
        part = reg.copy()
    dil = cv2.dilate(part, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (ks, ks)))
    allowed = (dil > 0) & sel
    flat = (part > 0) & (hat_max < max(opts.min_contrast, opts.min_snr * noise))
    pick = lab[flat] if np.count_nonzero(flat) > 200 else lab[part > 0] if np.count_nonzero(part) else lab.reshape(-1, 3)
    part_lab = np.median(pick.reshape(-1, 3), axis=0).astype(np.float32)
    colour_de = np.linalg.norm(lab - part_lab[None, None, :], axis=2).astype(np.float32)
    chroma_de = np.linalg.norm(lab[:, :, 1:] - part_lab[None, None, 1:], axis=2)
    s_hat = hat_max / (2.0 * max(opts.min_contrast, opts.min_snr * noise))
    s_grad = 0.45 * grad / max(6.0, 3.0 * noise)
    s_col = chroma_de / 25.0
    strength = np.clip(np.maximum(np.maximum(s_hat, s_grad), s_col), 0.0, 1.0).astype(np.float32)
    strength *= np.where(sel, np.where(dil > 0, 1.0, 0.35), 0.0).astype(np.float32)
    return Maps(x0=x0, y0=y0, gray=gray, frames=grays, offsets=offsets, bgr=bgr, noise=noise,
                noise_map=noise_map, tophat=top, blackhat=black, tophat_large=top_large, tophat_small=top_small,
                blackhat_small=black_small, blackhat_large=black_large, hat_max=hat_max, grad=grad,
                local_std=local_std, lab=lab, region=reg, part=part, allowed=allowed, part_lab=part_lab,
                colour_de=colour_de, strength=strength,
                scales={**sc, "single_noise_x1000": int(single * 1000),
                        "temporal_noise_x1000": -1 if math.isnan(temporal) else int(temporal * 1000)},
                notes=notes)
