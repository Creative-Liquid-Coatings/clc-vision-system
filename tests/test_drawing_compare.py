"""Compare a part with its drawing (2026-11-25, lane DRAW): alignment, deviations, missing / extra features."""
from __future__ import annotations

import math

import numpy as np
import pytest

from clcvision.inspect.drawing import compare, parse_drawing, render_overlay
from tests.fixtures.drawings import synth

CENTRE = np.array([60.0, 40.0])


@pytest.fixture(scope="module")
def drawing():
    return parse_drawing("plate.dxf", synth.dxf(synth.plate()))


def placed(scale, angle, mirror, size=(1280, 960)):
    m = synth.transform(scale, angle, mirror, 0, 0)
    m[:, 2] = np.array(size, float) / 2 - m[:, :2] @ CENTRE
    return m


def by_status(rep):
    out = {}
    for f in rep["features"]:
        out.setdefault(f["status"], []).append(f)
    return out


@pytest.mark.parametrize("scale, angle, mirror", [(4.2, 23.0, False), (3.3, -137.0, True), (5.5, 90.0, False)])
def test_transform_recovered_without_scale(drawing, scale, angle, mirror):
    img = synth.render(synth.plate(), placed(scale, angle, mirror))
    rep = compare(img, drawing, tolerance_mm=0.5)
    t = rep["transform"]
    assert t["scale_px_per_unit"] == pytest.approx(scale, rel=0.01)
    d = (t["angle_deg"] - angle + 180) % 360 - 180
    assert abs(d) < 0.5 and t["mirrored"] is mirror
    assert rep["scale"]["source"] == "alignment" and any("Scale taken from the alignment" in w for w in rep["warnings"])
    assert rep["verdict"] == "OK" and rep["outline"]["max_dev"] < 0.4 and rep["summary"]["found"] == 3


def test_known_scale_and_good_part(drawing):
    img = synth.render(synth.plate(), placed(5.0, 10.0, False))
    rep = compare(img, drawing, px_per_mm=5.0, tolerance_mm=0.5, scale_source="capture")
    assert rep["verdict"] == "OK" and rep["scale"] == {**rep["scale"], "px_per_mm": 5.0, "source": "capture"}
    holes = [f for f in rep["features"] if f["type"] == "hole"]
    assert sorted(round(f["measured"]["diameter"], 1) for f in holes) == [6.0, 10.0]
    assert all(f["measured"]["offset"] < 0.15 for f in holes)
    assert rep["timings_ms"]["total_ms"] < 5000
    ov = render_overlay(img, rep)
    assert ov.shape == img.shape and ov.dtype == np.uint8


def test_removed_hole_is_reported_missing(drawing):
    img = synth.render(synth.plate(), placed(5.0, 95.0, False), drop_hole=1)       # the 6 mm hole
    rep = compare(img, drawing, px_per_mm=5.0, tolerance_mm=0.5)
    st = by_status(rep)
    assert rep["verdict"] == "NG" and len(st.get("missing", [])) == 1
    miss = st["missing"][0]
    assert miss["type"] == "hole" and miss["drawing"]["diameter"] == pytest.approx(6.0)
    assert any("missing" in r for r in rep["reasons"]) and not rep["material"]["extra"]


def test_moved_edge_is_measured(drawing):
    img = synth.render(synth.plate(move_edge_mm=1.5), placed(5.0, 10.0, False))
    rep = compare(img, drawing, px_per_mm=5.0, tolerance_mm=0.5)
    right = [s for s in rep["outline"]["segments_list"] if s["kind"] == "line" and s["length"] == pytest.approx(55.0)]
    assert len(right) == 1
    assert right[0]["signed_max"] == pytest.approx(1.5, abs=0.3) and right[0]["status"] == "out"
    assert right[0]["mean_dev"] == pytest.approx(1.5, abs=0.3)
    # the rest of the part still lines up: the left edge and the notch are within tolerance
    ok = [s for s in rep["outline"]["segments_list"] if s["status"] == "ok"]
    assert len(ok) >= 6 and rep["verdict"] == "NG" and rep["material"]["extra"]


def test_extra_hole_and_mirror_off(drawing):
    img = synth.render(synth.plate(), placed(4.0, 0.0, False), extra_hole=(80.0, 15.0, 5.0))
    rep = compare(img, drawing, px_per_mm=4.0, tolerance_mm=0.5, mirror="no")
    extra = by_status(rep)["extra"]
    assert len(extra) == 1 and extra[0]["measured"]["diameter"] == pytest.approx(5.0, abs=0.25)
    assert rep["verdict"] == "NG" and len(rep["transform"]["candidates"]) == 2


def test_part_map_outline_is_used(drawing):
    m = placed(5.0, 30.0, False)
    img = synth.render(synth.plate(), m)
    p = synth.plate()

    def to_px(pts):
        return (np.asarray(pts) @ m[:, :2].T + m[:, 2]).tolist()

    pm = {"version": 1, "px_per_mm": 5.0, "region": None, "outline": to_px(p["outline"]),
          "features": [{"id": f"F{i:03d}", "type": "hole" if h["kind"] == "circle" else "slot",
                        "polygon": to_px(synth.hole_pts(h)), "center": to_px([h["center"]])[0]}
                       for i, h in enumerate(p["holes"])]}
    rep = compare(img, drawing, partmap=pm, tolerance_mm=0.5)
    assert rep["part"]["source"] == "part map" and rep["scale"]["source"] == "part map"
    assert rep["verdict"] == "OK" and rep["summary"]["found"] == 3
    assert abs((rep["transform"]["angle_deg"] - 30.0 + 180) % 360 - 180) < 0.5


def test_part_out_of_view_is_said(drawing):
    m = placed(5.0, 0.0, False)
    m[0, 2] += 450                     # push the part off the right side of the picture
    img = synth.render(synth.plate(), m)
    rep = compare(img, drawing, px_per_mm=5.0, tolerance_mm=0.5)
    assert any("outside the picture" in w for w in rep["warnings"])


def test_bad_tolerance_refused(drawing):
    from clcvision.inspect.drawing import DrawingError
    with pytest.raises(DrawingError):
        compare(np.zeros((50, 50, 3), np.uint8), drawing, tolerance_mm=0)
    assert math.isfinite(1.0)
