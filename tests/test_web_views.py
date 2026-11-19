"""Unit tests of the web view layer: fail-closed station status, JSON conversion, overlay drawing."""
from __future__ import annotations

import math

import numpy as np

from clcvision.model.results import Overlay
from clcvision.web.routes._imaging import BytesLRU, circle_params, draw_overlays, thumbnail, to_bgr8
from clcvision.web.routes._views import cycle_stats, jsonable, overlay_dict, station_view
from clcvision.web.fakes import build_fake_context


def test_station_view_fails_closed() -> None:
    assert station_view({})["state"] == "NOT_READY" and station_view({})["ready"] is False
    assert station_view({"state": "READY", "ready": True})["ready"] is True
    v = station_view({"state": "READY", "ready": True, "not_ready": ["Light off"]})
    assert v["ready"] is False and v["state"] == "NOT_READY" and v["not_ready"][0]["text"] == "Light off"
    v = station_view({"state": "READY", "faults": [{"code": 2201, "message": "dark", "corrective_action": "check light"}]})
    assert v["state"] == "FAULT" and v["faults"][0]["action"] == "check light"
    assert station_view({"state": "ready", "ready": "yes"})["ready"] is False        # only a real True counts
    assert station_view(None)["not_ready"][0]["code"] == "status_unknown"


def test_station_view_derives_conditions_and_yield() -> None:
    v = station_view({"state": "NOT_READY", "reasons": [{"code": "plc", "text": "PLC lost", "action": "check"}],
                      "counters": {"ok": 98, "ng": 2}})
    assert v["conditions"] == [{"id": "plc", "label": "PLC lost", "ok": False, "reason": "PLC lost", "action": "check"}]
    assert v["counters"]["yield_pct"] == 98.0


def test_jsonable_handles_nan_numpy_and_enums() -> None:
    from clcvision.model.status import TotalStatus
    out = jsonable({"a": float("nan"), "b": np.float32(1.5), "c": np.arange(3), "d": TotalStatus.NG, "e": b"x"})
    assert out == {"a": None, "b": 1.5, "c": [0, 1, 2], "d": 2, "e": None}


def test_overlay_dict_drops_bad_points() -> None:
    d = overlay_dict(Overlay("polygon", [[0, 0], [1, float("inf")], [2, 2]], "x", "bogus"))
    assert d == {"kind": "polygon", "points": [[0.0, 0.0], [2.0, 2.0]], "label": "x", "style": "info"}
    assert overlay_dict({"kind": ""}) is None


def test_circle_conventions() -> None:
    assert circle_params([[10, 10, 5]]) == (10, 10, 5)
    assert circle_params([[10, 10], [7]]) == (10, 10, 7)
    c = circle_params([[0, 0], [3, 4]])
    assert c is not None and math.isclose(c[2], 5.0)
    assert circle_params([[1, 1]]) is None


def test_draw_overlays_marks_pixels() -> None:
    img = np.zeros((100, 100), np.uint8)
    out = draw_overlays(img, [{"kind": "polygon", "points": [[10, 10], [90, 10], [90, 90], [10, 90]], "style": "ng", "label": "x"},
                              {"kind": "circle", "points": [[50, 50, 20]], "style": "ok"},
                              {"kind": "point", "points": [[50, 50]], "style": "info"}])
    assert out.shape == (100, 100, 3) and out[10, 50].tolist() != [0, 0, 0] and img.max() == 0


def test_image_helpers() -> None:
    assert to_bgr8(np.full((4, 4), 4095, np.uint16)).dtype == np.uint8
    assert max(thumbnail(np.zeros((1000, 500, 3), np.uint8)).shape[:2]) == 320
    lru = BytesLRU(2)
    lru.put("a", b"1"); lru.put("b", b"2"); lru.get("a"); lru.put("c", b"3")
    assert lru.get("b") is None and lru.get("a") == b"1"


def test_cycle_stats_excludes_tests_and_challenges() -> None:
    ctx = build_fake_context()
    rows = ctx.station.results(limit=500)
    stats = cycle_stats(rows)
    prod = [r for r in rows if not r.is_test and r.challenge_part is None]
    assert stats["n"] == len(prod) and stats["p50"] <= stats["p95"] <= stats["max"]
