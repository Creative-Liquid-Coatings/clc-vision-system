"""Measured drawings (2026-11-25, lane DRAW): a part mapped into DXF (R12) and SVG, read back by the importer."""
from __future__ import annotations

import numpy as np
import pytest

from clcvision.inspect.drawing import parse_drawing, reverse, to_dxf, to_svg
from clcvision.inspect.drawing.model import inner_features
from tests.fixtures.drawings import synth


def picture(scale=5.0):
    m = synth.transform(scale, 0.0, False, 0, 0)
    m[:, 2] = np.array([640.0, 480.0]) - m[:, :2] @ np.array([60.0, 40.0])
    return synth.render(synth.plate(), m), m


def test_reverse_dxf_parses_back_to_the_same_geometry():
    img, _m = picture()
    meas = reverse(img, px_per_mm=5.0, title="plate")
    assert meas["units"] == "mm" and meas["overall"]["width"] == pytest.approx(120.0, abs=0.3)
    assert meas["overall"]["height"] == pytest.approx(80.0, abs=0.3)
    assert sorted(round(h["diameter"], 1) for h in meas["holes"]) == [6.0, 10.0] and len(meas["slots"]) == 1
    dxf = to_dxf(meas)
    assert "AC1009" in dxf and dxf.rstrip().endswith("EOF") and "\r\n" in dxf
    back = parse_drawing("measured.dxf", dxf.encode("ascii"))
    s = back["summary"]
    assert s["outline_size"] == pytest.approx([120.0, 80.0], abs=0.3) and s["holes"] == 2 and s["slots"] == 1
    assert s["hole_diameters"] == pytest.approx([6.0, 10.0], abs=0.15)
    slot = next(f for f in inner_features(back) if f["role"] == "slot")
    assert slot["shape"]["length"] == pytest.approx(24.0, abs=0.3) and slot["shape"]["width"] == pytest.approx(8.0, abs=0.3)
    # hole positions relative to the outline's corner survive the round trip (DXF is y up, the model y down)
    out = np.asarray(next(lp for lp in back["loops"] if lp["role"] == "outline")["points"])
    corner = out.min(axis=0)
    big = next(f for f in inner_features(back) if f["role"] == "hole" and f["shape"]["diameter"] > 8)
    assert np.asarray(big["shape"]["center"]) - corner == pytest.approx([25.0, 22.0], abs=0.3)
    assert any("Measured from" in n["text"] for n in back["notes"])
    svg = to_svg(meas)
    sback = parse_drawing("measured.svg", svg.encode("utf-8"))
    assert sback["summary"]["outline_size"] == pytest.approx([120.0, 80.0], abs=0.3)
    assert sback["summary"]["holes"] == 2 and 'width="' in svg and "mm" in svg


def test_reverse_from_part_map_with_marks_and_without_scale():
    img, m = picture(4.0)
    p = synth.plate()

    def to_px(pts):
        return (np.asarray(pts) @ m[:, :2].T + m[:, 2]).tolist()

    pm = {"outline": to_px(p["outline"]), "px_per_mm": None,
          "features": [{"id": "F001", "type": "hole", "polygon": to_px(synth.hole_pts(p["holes"][0])),
                        "center": to_px([p["holes"][0]["center"]])[0]},
                       {"id": "F002", "type": "label", "subtype": "sticker", "content": "PT-100 | 7",
                        "polygon": to_px([[70, 50], [90, 50], [90, 60], [70, 60]]), "center": to_px([[80, 55]])[0]},
                       {"id": "F003", "type": "clip", "polygon": [], "center": to_px([[10, 70]])[0]}]}
    meas = reverse(None, partmap=pm)
    assert meas["units"] == "px" and not meas["scale_known"] and meas["source"] == "part map"
    assert meas["overall"]["width"] == pytest.approx(480.0, abs=1.5) and len(meas["holes"]) == 1
    assert [mk["type"] for mk in meas["marks"]] == ["label", "clip"] and meas["marks"][0]["content"] == "PT-100 | 7"
    dxf = to_dxf(meas)
    assert "F002 label (sticker): PT-100 | 7" in dxf and "DASHED" in dxf
    back = parse_drawing("m.dxf", dxf.encode("ascii"))
    assert back["summary"]["holes"] == 1 and back["summary"]["cutouts"] == 0      # dashed mark boxes are not openings
    meas2 = reverse(None, partmap=pm, px_per_mm=4.0)
    assert meas2["units"] == "mm" and meas2["overall"]["width"] == pytest.approx(120.0, abs=0.4)
