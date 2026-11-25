"""Drawing import (2026-11-25, lane DRAW): DXF, SVG and pictures of drawings -> one model in mm (y down)."""
from __future__ import annotations

import math

import cv2
import numpy as np
import pytest

from clcvision.inspect.drawing import DrawingError, parse_drawing
from clcvision.inspect.drawing.model import inner_features, main_outline
from tests.fixtures.drawings import synth


def corner(model):
    return np.asarray(main_outline(model)["points"]).min(axis=0)


def rel(model, f):
    return (np.asarray(f["shape"]["center"]) - corner(model)).tolist()


def holes_of(model):
    return sorted(round(f["shape"]["diameter"], 2) for f in inner_features(model) if f["role"] == "hole")


def test_dxf_lines_arcs_circles_bulges_text_and_dimension():
    m = parse_drawing("plate.dxf", synth.dxf(synth.plate()))
    s = m["summary"]
    assert m["format"] == "dxf" and m["units"] == "mm" and "millimetres" in m["unit_note"]
    assert s["outline_size"] == [120.0, 80.0] and s["holes"] == 2 and s["slots"] == 1 and s["outlines"] == 1
    assert holes_of(m) == [6.0, 10.0]
    slot = next(f for f in inner_features(m) if f["role"] == "slot")
    assert slot["shape"]["length"] == pytest.approx(24.0, abs=0.05) and slot["shape"]["width"] == pytest.approx(8.0, abs=0.05)
    assert rel(m, slot) == pytest.approx([62.0, 28.0], abs=0.05)
    out = main_outline(m)
    # y down (CAD y up is flipped): the 10 mm hole sits 22 mm below the top edge, 25 mm from the left
    hole10 = next(f for f in inner_features(m) if f["role"] == "hole" and f["shape"]["diameter"] > 8)
    assert rel(m, hole10) == pytest.approx([25.0, 22.0], abs=1e-3)
    # area: rectangle minus the R15 corner, the chamfer and the notch
    area = 120 * 80 - (15 * 15 - math.pi * 15 * 15 / 4) - 50 - 25 * 12
    assert out["area"] == pytest.approx(area, rel=1e-3)
    kinds = [sg["kind"] for sg in out["segments"]]
    assert "arc" in kinds and kinds.count("line") >= 8
    arc = next(sg for sg in out["segments"] if sg["kind"] == "arc")
    assert arc["radius"] == pytest.approx(15.0) and arc["length"] == pytest.approx(math.pi * 15 / 2, rel=1e-3)
    texts = [n["text"] for n in m["notes"]]
    assert "PLATE A-100 \u00d810 HOLES" in texts and "MATERIAL\nPP 3 mm" in texts
    assert m["dimensions"][0]["value"] == pytest.approx(120.0) and m["dimensions"][0]["text"] == "120.00"


def test_dxf_units_blocks_and_override():
    inch = parse_drawing("plate_in.dxf", synth.dxf(synth.plate(), insunits=1, scale=1 / 25.4, use_block=True))
    assert inch["summary"]["outline_size"] == pytest.approx([120.0, 80.0], abs=1e-3)
    assert holes_of(inch) == [6.0, 10.0] and inch["summary"]["slots"] == 1        # holes came from an INSERT
    bare = parse_drawing("plate.dxf", synth.dxf(synth.plate(), insunits=None))
    assert any("millimetres were assumed" in w for w in bare["warnings"])
    over = parse_drawing("plate.dxf", synth.dxf(synth.plate(), insunits=None, scale=1 / 25.4), units="inch")
    assert over["summary"]["outline_size"] == pytest.approx([120.0, 80.0], abs=1e-3) and "user" in over["unit_note"]


def test_dxf_polyline_spline_ellipse_hidden_and_frame():
    extra = "\n".join([
        # an ellipse hole (rx 6, ry 3) and a closed POLYLINE/VERTEX triangle hole, inside the plate (y up: 80 - y)
        "0", "ELLIPSE", "8", "HOLES", "10", "40", "20", "20", "11", "6", "21", "0", "40", "0.5", "41", "0", "42", "6.283185307",
        "0", "POLYLINE", "8", "HOLES", "66", "1", "70", "1",
        "0", "VERTEX", "10", "85", "20", "40", "0", "VERTEX", "10", "95", "20", "40", "0", "VERTEX", "10", "90", "20", "48",
        "0", "SEQEND",
        # a dashed (hidden) closed square: never a part feature
        "0", "LWPOLYLINE", "8", "0", "6", "DASHED", "90", "4", "70", "1", "10", "100", "20", "70", "10", "110", "20", "70",
        "10", "110", "20", "75", "10", "100", "20", "75",
        # a clamped cubic spline closing a small loop with a line
        "0", "SPLINE", "8", "HOLES", "70", "8", "71", "3", "72", "8", "73", "4",
        "40", "0", "40", "0", "40", "0", "40", "0", "40", "1", "40", "1", "40", "1", "40", "1",
        "10", "10", "20", "50", "10", "10", "20", "56", "10", "16", "20", "56", "10", "16", "20", "50",
        "0", "LINE", "8", "HOLES", "10", "16", "20", "50", "11", "10", "21", "50",
        # sheet border round everything with a title text inside it
        "0", "LWPOLYLINE", "8", "BORDER", "90", "4", "70", "1", "10", "-20", "20", "-40", "10", "160", "20", "-40",
        "10", "160", "20", "110", "10", "-20", "20", "110",
        "0", "TEXT", "8", "TITLE", "10", "100", "20", "-30", "40", "4", "1", "TITLE BLOCK"])
    m = parse_drawing("x.dxf", synth.dxf(synth.plate(), extra=extra))
    roles = [lp["role"] for lp in m["loops"]]
    assert roles.count("frame") == 1 and any("sheet border" in w for w in m["warnings"])
    feats = inner_features(m)
    assert len(feats) == 6                    # 2 holes + slot + ellipse + triangle + spline loop; dashed square excluded
    ell = min(feats, key=lambda f: abs(rel(m, f)[0] - 40) + abs(rel(m, f)[1] - 60))
    assert ell["area"] == pytest.approx(math.pi * 6 * 3, rel=0.01) and ell["role"] in ("cutout", "slot")
    tri = min(feats, key=lambda f: abs(rel(m, f)[0] - 90) + abs(rel(m, f)[1] - 37.33))
    assert tri["area"] == pytest.approx(40.0, rel=1e-3) and tri["role"] == "cutout"
    assert any(p.get("hidden") for p in m["paths"])
    assert m["summary"]["outline_size"] == [120.0, 80.0]


@pytest.mark.parametrize("payload, words", [
    (b"AutoCAD Binary DXF\r\n\x1a\x00rest", "binary DXF"),
    (b"%PDF-1.7 ...", "PDF"),
    (b"0\nSECTION\n2\nENTITIES\n0\nENDSEC\n0\nEOF\n", "no lines"),
    (b"0\nSECTION\n2\nENTITIES\n0\nLINE\n10\n0\n20\n0\n11\n5\n21\n0\n0\nENDSEC\n0\nEOF\n", "No closed outline"),
])
def test_unreadable_drawings_say_what_to_do(payload, words):
    name = "a.pdf" if payload.startswith(b"%PDF") else "a.dxf"
    with pytest.raises(DrawingError) as exc:
        parse_drawing(name, payload)
    assert words in str(exc.value) and exc.value.action


def test_svg_paths_units_transforms_and_text():
    m = parse_drawing("plate.svg", synth.svg(synth.plate()))
    assert m["format"] == "svg" and m["summary"]["outline_size"] == pytest.approx([120.0, 80.0], abs=1e-3)
    assert holes_of(m) == [6.0, 10.0] and m["summary"]["slots"] == 1
    assert main_outline(m)["area"] == pytest.approx(120 * 80 - (225 - math.pi * 225 / 4) - 50 - 300, rel=2e-3)
    assert m["notes"][0]["text"] == "PLATE A-100"
    # a group transform (rotate + scale 2) and px units without real size: the model follows the transform
    t = parse_drawing("t.svg", synth.svg(synth.plate(), units="none", group_transform="rotate(90) scale(2)"))
    assert t["summary"]["outline_size"] == pytest.approx([160.0, 240.0], abs=1e-3)
    assert holes_of(t) == [12.0, 20.0] and any("1 drawing unit = 1 mm" in w for w in t["warnings"])
    with pytest.raises(DrawingError):
        parse_drawing("evil.svg", b'<?xml version="1.0"?><!DOCTYPE s [<!ENTITY a "aaaa">]><svg>&a;</svg>')


def _drawing_picture(filled: bool) -> bytes:
    """A 10 px/mm picture of the plate: filled silhouette or a 3 px line drawing, with text and a sheet border."""
    p = synth.plate()
    img = np.full((1000, 1400), 255, np.uint8)
    off = np.array([100.0, 100.0])

    def P(pts):
        return np.round((np.asarray(pts) * 10 + off) * 16).astype(np.int32).reshape(-1, 1, 2)

    if filled:
        cv2.fillPoly(img, [P(p["outline"])], 0, cv2.LINE_8, 4)
        for h in p["holes"]:
            cv2.fillPoly(img, [P(synth.hole_pts(h))], 255, cv2.LINE_8, 4)
    else:
        cv2.polylines(img, [P(p["outline"])], True, 0, 3, cv2.LINE_8, 4)
        for h in p["holes"]:
            cv2.polylines(img, [P(synth.hole_pts(h))], True, 0, 3, cv2.LINE_8, 4)
        cv2.putText(img, "A-100", (500, 600), cv2.FONT_HERSHEY_SIMPLEX, 1.0, 0, 2)
    cv2.rectangle(img, (20, 20), (1380, 980), 0, 3)
    cv2.putText(img, "TITLE", (1150, 950), cv2.FONT_HERSHEY_SIMPLEX, 0.8, 0, 2)
    return cv2.imencode(".png", img)[1].tobytes()


@pytest.mark.parametrize("filled", [True, False])
def test_picture_of_a_drawing(filled):
    m = parse_drawing("scan.png", _drawing_picture(filled), mm_per_px=0.1)
    assert m["format"] == "picture" and m["units"] == "mm" and m["info"]["sheet_border"]
    assert m["info"]["mode"] == ("silhouette" if filled else "line drawing")
    assert m["summary"]["outline_size"] == pytest.approx([120.0, 80.0], abs=0.6)
    assert holes_of(m) == pytest.approx([6.0, 10.0], abs=0.4) and m["summary"]["slots"] == 1
    free = parse_drawing("scan.png", _drawing_picture(filled))
    assert free["units"] == "px" and not free["scale_known"] and free["summary"]["outline_size"][0] == pytest.approx(1200, abs=6)
