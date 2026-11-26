"""The one-click builder's report never carries pictures (2026-11-25: 5 teaching rounds put 19 pictures into
auto-build.json as pixel lists - 2.4 GB, 333 s to write)."""
from __future__ import annotations

import json

import numpy as np

from clcvision.web.routes.auto_program import _round_summary, strip_pictures


def test_pictures_become_their_size_only():
    img = np.zeros((1080, 1920, 3), np.uint8)
    rep = {"capture": {"elapsed_s": 1.2}, "rows": [{"id": "hole_1", "image": img}],
           "nested": [[img[:10, :20]], {"x": 1}], "text": "ok", "n": 3}
    out = strip_pictures(rep)
    assert out["rows"][0]["image"] == {"picture": [1080, 1920, 3]}
    assert out["nested"][0][0] == {"picture": [10, 20, 3]} and out["nested"][1] == {"x": 1}
    assert out["text"] == "ok" and out["n"] == 3
    assert len(json.dumps(out)) < 500


def test_round_summaries_have_no_pictures():
    img = np.ones((100, 200), np.uint8)
    r = {"round": 2, "overview": img, "overview_info": {"pan": 7, "frame": img}, "shots": [{"image": img}, {"image": img}]}
    s = _round_summary(r)
    assert s == {"round": 2, "shots": 2, "overview": True, "overview_info": {"pan": 7, "frame": {"picture": [100, 200]}}}
    assert _round_summary({"round": 1, "overview": None, "shots": []})["overview"] is False
