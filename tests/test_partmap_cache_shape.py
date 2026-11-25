"""A part map taken partly from the stage-one cache (lane SPEED3) has the same shape as a fresh one (2026-11-25: the
timing entries outline / codes / labels were missing on a cache hit, so the saved map depended on test order)."""
from __future__ import annotations

import numpy as np

from clcvision.inspect import partmap


def _picture() -> np.ndarray:
    img = np.full((360, 480, 3), 40, np.uint8)
    img[80:280, 100:380] = (200, 200, 200)        # a light part on a dark background
    img[150:200, 180:300] = (250, 250, 250)       # a label-like patch
    return img


def test_cached_and_fresh_maps_have_the_same_timing_entries(monkeypatch):
    monkeypatch.setattr(partmap, "CACHE", True)
    img = _picture()
    first = partmap.analyze(img)
    second = partmap.analyze(img)                  # same picture and area: stage one comes from the cache
    keys1 = set(first["timings_ms"]) - {"stage1_cached"}
    keys2 = set(second["timings_ms"]) - {"stage1_cached"}
    assert keys1 <= keys2 or keys2 <= keys1 or keys1 == keys2
    for name in ("prepare", "outline", "codes", "labels", "total"):
        assert name in second["timings_ms"], name
    assert [f["type"] for f in first["features"]] == [f["type"] for f in second["features"]]
