"""scan_features: the auto-detect pipeline (pixel maps -> candidates -> scores -> images)."""
from __future__ import annotations

import time
from typing import Any

import numpy as np

from .detect import find_blobs, find_codes, find_colours, find_labels, group_slots
from .edges import find_edges
from .locator import find_locator
from .maps import compute_maps, to_bgr8
from .render import render_heat, render_overlay
from .score import cap, finish, measure, score_of, suppress
from .types import ScanOptions, ScanResult, parse_region


def _best_groups(groups: list) -> list:
    """Overlapping slot groups (two scales, or bars vs slots): keep the one with the most members."""
    def box(g):
        x, y, w, h = g.box
        return x, y, x + w, y + h

    def overlap(a, b) -> bool:
        ax0, ay0, ax1, ay1 = box(a)
        bx0, by0, bx1, by1 = box(b)
        ix, iy = max(0, min(ax1, bx1) - max(ax0, bx0)), max(0, min(ay1, by1) - max(ay0, by0))
        return ix * iy > 0.3 * min((ax1 - ax0) * (ay1 - ay0), (bx1 - bx0) * (by1 - by0))

    kept: list = []
    for g in sorted(groups, key=lambda g: (-g.metrics["count"], -g.strength)):
        if not any(overlap(g, o) for o in kept):
            kept.append(g)
    return kept


def _kind_wanted(kind: str, polarity: str, kinds: tuple[str, ...]) -> bool:
    if kind == "slot":
        return (polarity + "_blob") in kinds or "slot_group" in kinds
    return kind in kinds


def scan_features(images: list[np.ndarray] | np.ndarray, *, region: Any = None, options: Any = None) -> ScanResult:
    """Full pixel-by-pixel feature scan of one part.

    images: one or more BGR (or grey) frames of the same good part at the same position; several frames give
    per-pixel noise and stability. region: None (whole image), {x, y, w, h} or a polygon {points: [[x, y], ...]}
    in image px; only features inside it (and on the segmented part) are reported. options: ScanOptions or a dict
    of its fields. Raises ValueError for unusable input."""
    t0 = time.perf_counter()
    timing: dict[str, float] = {}
    opts = ScanOptions.from_any(options)
    if isinstance(images, np.ndarray):
        images = [images]
    frames = [to_bgr8(i) for i in (images or []) if i is not None]
    if not frames:
        raise ValueError("no images to scan")
    warnings: list[str] = []
    first = frames[0].shape
    same = [f for f in frames if f.shape == first]
    if len(same) < len(frames):
        warnings.append(f"{len(frames) - len(same)} frame(s) differ in size from the first and were ignored")
    frames = same[:opts.max_frames]
    if len(same) > opts.max_frames:
        warnings.append(f"only the first {opts.max_frames} frames were used")
    H, W = first[:2]
    if len(frames) > 1:
        acc = np.zeros(first, np.float32)
        for f in frames:
            acc += f
        mean = np.clip(acc / len(frames) + 0.5, 0, 255).astype(np.uint8)
    else:
        mean = frames[0].copy()
    reg = parse_region(region, W, H)
    timing["prepare"] = (time.perf_counter() - t0) * 1000
    t = time.perf_counter()
    maps = compute_maps(frames, mean, reg, opts)
    warnings += maps.notes
    timing["pixel_maps"] = (time.perf_counter() - t) * 1000
    t = time.perf_counter()
    kinds = opts.kinds
    raws = []
    blobs = find_blobs(maps, opts)
    groups, used_ids = [], set()
    if "slot_group" in kinds:
        for scale in ("small", "mid"):          # group per scale: one slot seen at two scales must not count twice
            members = [b for b in blobs if b.metrics.get("scale") == scale and b.kind != "circle"
                       and b.metrics["elong"] >= 1.6]
            found, used = group_slots(members)
            groups += found
            used_ids |= {id(members[i]) for i in used}
        groups = _best_groups(groups)
    raws += [b for b in blobs if id(b) not in used_ids and _kind_wanted(b.kind, b.polarity, kinds)]
    raws += groups
    labels = find_labels(maps, opts) if ("label" in kinds or "code" in kinds) else []
    if "label" in kinds:
        raws += labels
    if "code" in kinds:
        raws += find_codes(maps, labels)
    if "colour" in kinds:
        raws += find_colours(maps, opts)
    if "edge" in kinds or "edge_pair" in kinds:
        raws += [e for e in find_edges(maps, opts) if e.kind in kinds]
    if "locator" in kinds:
        loc = find_locator(maps, (W, H))
        if loc is not None:
            raws.append(loc)
    timing["candidates"] = (time.perf_counter() - t) * 1000
    t = time.perf_counter()
    k = maps.scales["mid"]
    a_min = max(10.0, (k / 7.0) ** 2)
    items = []
    for raw in raws:
        st = measure(raw, maps, opts)
        if st is None:
            continue
        items.append({"raw": raw, "stats": st, "score": 1.0 if raw.kind == "locator" else
                      score_of(raw.kind, st, raw.area, a_min)})
    items = cap(suppress(items), opts.max_candidates)
    candidates = finish(items, maps)
    timing["scoring"] = (time.perf_counter() - t) * 1000
    t = time.perf_counter()
    strength = np.zeros((H, W), np.float32)
    part = np.zeros((H, W), np.uint8)
    hh, ww = maps.shape
    strength[maps.y0:maps.y0 + hh, maps.x0:maps.x0 + ww] = maps.strength
    part[maps.y0:maps.y0 + hh, maps.x0:maps.x0 + ww] = maps.part
    heat = render_heat(mean, strength, reg)
    overlay = render_overlay(mean, candidates, reg)
    timing["render"] = (time.perf_counter() - t) * 1000
    timing["total"] = (time.perf_counter() - t0) * 1000
    noise = {"single_frame": maps.noise, "frames": float(len(frames))}
    if maps.scales.get("temporal_noise_x1000", -1) >= 0:
        noise["temporal_median"] = maps.scales["temporal_noise_x1000"] / 1000.0
    scales = {key: int(maps.scales[key]) for key in ("small", "mid", "large")}
    return ScanResult(image_size=(W, H), region=reg, frames=len(frames), noise=noise, candidates=candidates,
                      base=mean, heat=heat, overlay=overlay, strength=strength, part_mask=part, timing_ms=timing,
                      scales=scales, warnings=warnings)
