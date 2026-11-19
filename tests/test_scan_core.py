"""Auto-detect scan (lane S): pixel stage, candidates and scoring on synthetic parts with known truth and on the
real camera frames of 2026-11-19 (smoke)."""
from __future__ import annotations

import glob
import os

import numpy as np
import pytest

from clcvision.acquisition.synthetic import render_part_with_truth
from clcvision.scan import ScanOptions, parse_region, scan_features

REAL_DIR = r"C:\Users\W4-E9\code\clc-vision-data\import\real-camera-2026-11-19"
REAL_REGION = {"x": 380, "y": 560, "w": 1100, "h": 520}
TRUTH_MM = {"clip_1": (40.0, -24.0), "clip_2": (40.0, 24.0), "hole": (-34.0, 24.0), "label": (-34.0, -10.0),
            "panel": (4.0, 0.0)}


def noisy_frames(img: np.ndarray, n: int = 4, sigma: float = 2.0, seed: int = 1) -> list[np.ndarray]:
    rng = np.random.default_rng(seed)
    return [np.clip(img.astype(np.float32) + rng.normal(0, sigma, img.shape), 0, 255).astype(np.uint8)
            for _ in range(n)]


def truth_px(truth) -> dict[str, np.ndarray]:
    return {k: truth.pose.apply(np.array([v], float))[0] for k, v in TRUTH_MM.items()}


def centre(c) -> np.ndarray:
    s = c.shape
    if s["shape"] == "polygon":
        return np.asarray(s["points"], float).mean(axis=0)
    return np.array([s["cx"], s["cy"]], float)


def near(cands, pt, kinds, tol_px):
    return [c for c in cands if c.kind in kinds and np.hypot(*(centre(c) - pt)) <= tol_px]


@pytest.fixture(scope="module")
def synthetic_scans():
    out = {}
    for seed in (3, 7):
        img, truth = render_part_with_truth(seed)
        out[seed] = (scan_features(noisy_frames(img)), truth)
    return out


@pytest.mark.parametrize("seed", [3, 7])
def test_synthetic_truth_is_found(synthetic_scans, seed):
    scan, truth = synthetic_scans[seed]
    px = truth_px(truth)
    cands = scan.candidates
    assert near(cands, px["clip_1"], ("bright_blob",), 16), "clip 1 not found"
    assert near(cands, px["clip_2"], ("bright_blob",), 16), "clip 2 not found"
    assert near(cands, px["hole"], ("circle", "bright_blob", "dark_blob"), 16), "hole / plug not found"
    assert near(cands, px["label"], ("label",), 24), "label not found"
    codes = near(cands, px["label"], ("code",), 32)
    assert codes and codes[0].metrics["text"] == truth.label_text
    colour = [c for c in cands if c.kind == "colour" and c.metrics.get("role") == "part"]
    assert colour and np.hypot(*(centre(colour[0]) - px["panel"])) <= 8 * 4, "part colour not on the colour panel"
    loc = [c for c in cands if c.kind == "locator"]
    assert len(loc) == 1 and cands[0].kind == "locator"
    x, y, w, h = loc[0].bbox
    for k in ("clip_1", "clip_2", "hole", "label"):
        assert x <= px[k][0] <= x + w and y <= px[k][1] <= y + h
    assert scan.timing_ms["total"] < 3000
    assert len(cands) <= 60 and [c.id for c in cands] == [f"c{i}" for i in range(1, len(cands) + 1)]
    assert len({c.name for c in cands}) == len(cands)


def test_scores_and_images(synthetic_scans):
    scan, _ = synthetic_scans[7]
    w, h = scan.image_size
    for img in (scan.heat, scan.overlay, scan.base):
        assert img.shape == (h, w, 3) and img.dtype == np.uint8
    assert scan.strength.shape == (h, w) and 0.0 <= float(scan.strength.min()) and float(scan.strength.max()) <= 1.0
    assert all(0.0 <= c.score <= 1.0 and c.snr > 0 for c in scan.candidates)
    clips = [c for c in scan.candidates if c.kind == "bright_blob" and c.name.startswith("Clip")]
    assert clips and all(c.stability > 0.9 and c.snr > 20 for c in clips)
    d = scan.to_dict()
    assert d["image_size"] == {"w": w, "h": h} and len(d["candidates"]) == len(scan.candidates)
    assert d["noise"]["temporal_median"] > 0.5      # four noisy frames: per-pixel temporal noise was measured


def test_missing_clip_is_not_proposed():
    img, truth = render_part_with_truth(7, defect="missing_clip")
    scan = scan_features(noisy_frames(img, 3))
    px = truth_px(truth)
    missing = "clip_1" if truth.missing_clip in (1, "clip_1", None) else "clip_2"
    other = "clip_2" if missing == "clip_1" else "clip_1"
    assert not near(scan.candidates, px[missing], ("bright_blob",), 12)
    assert near(scan.candidates, px[other], ("bright_blob",), 16)


def test_single_frame_and_region():
    img, truth = render_part_with_truth(3)
    px = truth_px(truth)
    x_split = int(px["panel"][0])
    scan = scan_features(img, region={"x": x_split, "y": 0, "w": img.shape[1] - x_split, "h": img.shape[0]})
    assert scan.frames == 1 and "temporal_median" not in scan.noise
    for c in scan.candidates:
        x, y, w, h = c.bbox
        assert x + w >= x_split - 2, f"{c.name} lies left of the region"
    assert near(scan.candidates, px["clip_1"], ("bright_blob",), 16)
    assert not near(scan.candidates, px["label"], ("label", "code"), 40)


def test_options_and_parse_region():
    img, _ = render_part_with_truth(3)
    scan = scan_features([img], options={"max_candidates": 5, "kinds": ["locator", "bright_blob"]})
    assert len(scan.candidates) <= 5 and {c.kind for c in scan.candidates} <= {"locator", "bright_blob"}
    assert ScanOptions.from_any({"min_snr": 1000000}).min_snr == 1000.0
    r = parse_region({"points": [[10, 10], [200, 15], [120, 160]]}, 640, 480)
    assert r.kind == "polygon" and r.box == (10, 10, 201, 161)
    assert parse_region([100, 100, -50, 60], 640, 480).box == (50, 100, 100, 160)
    assert parse_region(None, 640, 480).kind == "image"
    for bad in ({"x": 0, "y": 0, "w": 10, "h": 10}, {"x": 700, "y": 0, "w": 50, "h": 50}, {"points": [[0, 0], [5, 5]]},
                {"x": "a", "y": 0, "w": 1, "h": 1}):
        with pytest.raises(ValueError):
            parse_region(bad, 640, 480)
    with pytest.raises(ValueError):
        scan_features([])


# ------------------------------------------------------------------------------------------------- real frames
def _real_frames():
    files = sorted(glob.glob(os.path.join(REAL_DIR, "part1_frame*.png")))
    if len(files) < 3:
        pytest.skip("real camera frames are not on this machine")
    import cv2
    return [cv2.imread(f, cv2.IMREAD_COLOR) for f in files]


@pytest.fixture(scope="module")
def real_scan():
    return scan_features(_real_frames()[:6], region=REAL_REGION)


def test_real_frames_smoke(real_scan):
    scan = real_scan
    cands = scan.candidates
    x0, y0 = REAL_REGION["x"], REAL_REGION["y"]
    x1, y1 = x0 + REAL_REGION["w"], y0 + REAL_REGION["h"]
    for c in cands:                                   # nothing from the office around the region
        cx, cy = centre(c)
        assert x0 - 2 <= cx <= x1 + 2 and y0 - 2 <= cy <= y1 + 2, c.name
    clips = [c for c in cands if c.kind == "bright_blob" and c.name.startswith("Clip")]
    assert len(clips) >= 8, "the white-tipped clips"
    vents = [c for c in cands if c.kind == "slot_group"]
    for pt in ((907, 982), (896, 810), (1037, 820)):  # 6-slot vent below the ring, both vents inside the ring
        assert any(np.hypot(*(centre(v) - np.array(pt))) < 40 for v in vents), f"vent near {pt}"
    assert any(c.kind == "label" and np.hypot(*(centre(c) - np.array((694, 1027)))) < 25 for c in cands), "label"
    loc = cands[0]
    assert loc.kind == "locator" and loc.metrics["source"] == "part" and loc.bbox[2] > 800
    assert scan.timing_ms["total"] < 4000             # target < 3 s per 1920 x 1080 scan; measured ~1.2 s
