"""Lane COMPARE (2026-11-26): the pieces of the drawing compare's fix, on synthetic data (fast)."""
from __future__ import annotations

import math

import cv2
import numpy as np
import pytest

from clcvision.cad.model import CadLibrary
from clcvision.cad.render import CameraPose
from clcvision.inspect.drawing import cad3d
from clcvision.testing.cad import LH, RH, make_library, poses


def _pose(f=1604.0):
    return CameraPose(rvec=(0.0, 0.0, 0.0), tvec=(0.0, 0.0, 1000.0), f=f)


def test_focal_length_given_then_identify_then_any_start_then_assumed():
    ident = (_pose(1604.0), "the pose Identify found")
    other = (_pose(1500.0), "the pose an earlier compare found")
    first = (_pose(900.0), "the first fit in the drawn area")
    assert cad3d._resolve_focal(1234.0, {"a": ident}, 1920) == (1234.0, "given")
    assert cad3d._resolve_focal(None, {"a": other, "b": ident}, 1920) == (1604.0, "start pose")
    assert cad3d._resolve_focal(None, {"a": other}, 1920) == (1500.0, "start pose")
    # a pose from the compare's own first pass carries the assumed focal length: it is not evidence of the lens
    f, src = cad3d._resolve_focal(None, {"a": first}, 1920)
    assert src == "assumed" and f == pytest.approx(cad3d.ASSUMED_FOCAL * 1920)
    assert cad3d._resolve_focal(0, {}, 1920)[1] == "assumed"


def test_umeyama_recovers_a_similarity():
    rng = np.random.default_rng(1)
    a = rng.uniform(0, 500, (200, 2))
    k, th, t = 1.07, math.radians(3.0), np.array([12.0, -7.0])
    rot = np.array([[math.cos(th), -math.sin(th)], [math.sin(th), math.cos(th)]])
    b = k * a @ rot.T + t
    m = cad3d._umeyama2d(a, b)
    assert np.allclose(m[:, :2], k * rot, atol=1e-6) and np.allclose(m[:, 2], t, atol=1e-4)


def _rect(x0, y0, x1, y1, step=1.0):
    pts = []
    for (ax, ay), (bx, by) in zip([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], [(x1, y0), (x1, y1), (x0, y1), (x0, y0)]):
        n = int(max(abs(bx - ax), abs(by - ay)) / step)
        pts += [(ax + (bx - ax) * i / n, ay + (by - ay) * i / n) for i in range(n)]
    return np.asarray(pts, float)


def test_refit_2d_is_not_pulled_into_a_missing_corner():
    """The part = the drawing with a corner bitten away (a short shot): the trimmed 2D refit keeps the size (a plain
    least-squares fit would shrink the drawing into the bite and hide it)."""
    poly = _rect(100, 100, 700, 500)
    mask = np.zeros((600, 800), np.uint8)
    cv2.fillPoly(mask, [np.int32(poly)], 1)
    cv2.circle(mask, (700, 100), 110, 0, -1)
    cs, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    outer = max(cs, key=cv2.contourArea).reshape(-1, 2).astype(float)
    r = cad3d._refit_2d(poly, outer, 1.44)
    assert r is not None and abs(r["scale"] - 1.0) < 0.01 and max(map(abs, r["shift_px"])) < 3.0
    # the drawing drawn 4 % too big and 6 px off: the refit lines it up
    big = (poly - 400.0) * 1.04 + 400.0 + [6.0, 0.0]
    full = _rect(100, 100, 700, 500)
    r2 = cad3d._refit_2d(big, full, 1.44)
    assert r2 is not None and r2["scale"] == pytest.approx(1 / 1.04, abs=0.01)
    # implausible: the part is half the size
    assert cad3d._refit_2d(poly, (full - 400.0) * 0.5 + 400.0, 1.44) is None
    assert cad3d._refit_2d(poly, None, 1.44) is None


def _judged(regions, **kw):
    j = {"missing_pct": 1.0, "largest_missing_pct": 0.5, "largest_missing_mm2": 500.0, "extra_pct": 0.2,
         "largest_extra_pct": 0.2, "largest_extra_mm2": 200.0, "limits": dict(cad3d.JUDGE_LIMITS),
         "region_limits": {k: dict(v) for k, v in cad3d.REGION_LIMITS.items()}, "area_mm2": 110000.0,
         "px_per_mm": 1.44, "regions": regions}
    j.update(kw)
    return j


def _reg(kind, mm2, thick):
    return {"kind": kind, "mm2": mm2, "pct": mm2 / 1100.0, "thick_mm": thick, "judged": thick > cad3d.BAND_MM,
            "center_px": [600.0, 700.0], "box_px": [580, 680, 40, 40]}


def test_one_compact_area_is_judged_by_size_and_thickness():
    # what a good part leaves (measured on the live pictures): long bands, at most ~20 mm thick / ~1300 mm2 missing,
    # ~500 mm2 extra at the part's left tip
    good = [_reg("missing", 1328, 13), _reg("missing", 896, 20), _reg("extra", 491, 19)]
    assert cad3d._material_reasons(_judged(good)) == []
    short = cad3d._material_reasons(_judged(good + [_reg("missing", 2022, 34)]))
    assert len(short) == 1 and short[0].startswith("Short shot: one area of 2022 mm")
    assert "limit: 1000 mm" in short[0]
    flash = cad3d._material_reasons(_judged(good + [_reg("extra", 919, 18)]))
    assert len(flash) == 1 and flash[0].startswith("Flash: one area of 919 mm")
    # the share limits still apply (and name their limit)
    many = cad3d._material_reasons(_judged(good, missing_pct=4.5))
    assert many and "limit 4 %" in many[0]


def test_limits_explained_in_plain_words_at_the_pictures_scale():
    e = cad3d._explain(_judged([]))
    can = e["can_see"]
    assert "1.44 px/mm" in can and "0.7 mm per pixel" in can
    assert "22 mm across (32 px)" in can and "1000 mm\u00b2" in can and "800 mm\u00b2" in can
    assert "Not judged" in e["not_judged"] and "10 mm" in e["not_judged"]
    assert cad3d._explain({"px_per_mm": 0, "area_mm2": 0}) == {}


@pytest.fixture(scope="module")
def lib(tmp_path_factory):
    return CadLibrary(make_library(tmp_path_factory.mktemp("cadlib")))


def test_start_box_cuts_the_part_out_round_the_pose_found_before(lib):
    rec = poses()["rh_good"]["cad_pose"]
    pose = CameraPose.from_dict(rec) if isinstance(rec, dict) else rec
    models = [lib.get(RH), lib.get(LH)]
    box = cad3d._pose_box(models[0], pose, (1920, 1080))
    assert box is not None
    x0, y0, x1, y1, _a = box
    wide = [[0, 0], [1919, 0], [1919, 1079], [0, 1079]]
    sb = cad3d._start_box({RH: (pose, "the pose Identify found")}, {RH: {"iou": 0.9}}, models, (1920, 1080), wide)
    assert sb is not None
    bx0, by0, bx1, by1 = sb["box"]
    assert bx0 < x0 and by0 < y0 and bx1 > x1 and by1 > y1                 # round the drawing ...
    assert (bx1 - bx0) < 1.5 * (x1 - x0) and (by1 - by0) < 1.5 * (y1 - y0)  # ... not the whole picture
    assert sb["drawn_to_part"] > 1.5
    # a poor pose (overlap below START_BOX_MIN_IOU), or one outside the drawn area, places nothing
    assert cad3d._start_box({RH: (pose, "x")}, {RH: {"iou": 0.5}}, models, (1920, 1080), wide) is None
    far = [[0, 0], [60, 0], [60, 60], [0, 60]]
    assert cad3d._start_box({RH: (pose, "x")}, {RH: {"iou": 0.9}}, models, (1920, 1080), far) is None
    assert cad3d._start_box({}, None, models, (1920, 1080), wide) is None
