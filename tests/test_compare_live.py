"""Lane COMPARE (2026-11-26): Drawing compare on the live HD Camera picture of the GOOD RH arch panel.

Live failure (build edfe492, capture c20261126-052740-03eeca): Identify said PT01356769 RH (overlap 0.91), Drawing compare
said NG 'Short shot: 4.1 %' on the good part with the script's box, flash 7.3 % with a wide area. Cause: the route passes
no focal length, the compare assumed 0.615 x width (1181 px) while the camera is 1604 px; Identify's pose (f 1604) was
refined at 1181 and dropped, the drawing was lined up with the wrong perspective. A small copy of that picture (JPEG)
and Identify's poses are in tests/fixtures/compare/.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import cv2
import numpy as np
import pytest

from clcvision.cad.model import CadLibrary
from clcvision.inspect import hand
from clcvision.inspect.drawing import cad3d
from clcvision.inspect.drawing.model import DrawingError
from clcvision.testing.cad import LH, RH, cut_corner, make_library

FIX = Path(__file__).parent / "fixtures" / "compare"
BOX = [[516, 286], [1326, 286], [1326, 1006], [516, 1006]]       # the proof script's box = Casey's box
QA4_BIG = [[300, 103], [1648, 103], [1648, 902], [300, 902]]     # lane QA4's wide area


@pytest.fixture(scope="module")
def live(tmp_path_factory):
    lib = CadLibrary(make_library(tmp_path_factory.mktemp("cadlib")))
    doc = json.loads((FIX / "live_03eeca.json").read_text(encoding="utf-8"))
    img = cv2.imread(str(FIX / "live_03eeca.jpg"))
    assert img is not None and img.shape[:2] == (1080, 1920)
    return {"img": img, "rh": lib.get(RH), "lh": lib.get(LH), "doc": doc}


def _box(outline, pad, size=(1920, 1080)):
    o = np.asarray(outline, float)
    (x0, y0), (x1, y1) = o.min(0), o.max(0)
    px, py = pad * (x1 - x0), pad * (y1 - y0)
    x0, y0, x1, y1 = max(0, x0 - px), max(0, y0 - py), min(size[0] - 1, x1 + px), min(size[1] - 1, y1 + py)
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def _compare(live, img=None, region=BOX, model="rh", starts=True, **kw):
    twin = "lh" if model == "rh" else "rh"
    return cad3d.compare_cad(live["img"] if img is None else img, live[model], region=region, twin=live[twin],
                             start_poses=live["doc"]["start_poses"] if starts else None, **kw)


@pytest.mark.parametrize("area", ["script box", "tight", "wide"])
def test_good_rh_part_is_ok_for_any_sensible_area(live, area):
    region = {"script box": BOX, "tight": _box(live["doc"]["outline"], 0.03),
              "wide": _box(live["doc"]["outline"], 0.35)}[area]
    rep = _compare(live, region=region)
    assert rep["verdict"] == "OK", (rep["reasons"], rep["judged"].get("regions"))
    assert rep["hand"]["found"] == "RH" and rep["hand"]["wrong_hand"] is False and rep["hand"]["confident"]
    # the camera's focal length comes from Identify's pose, not the assumed 0.615 x width
    assert rep["judged"]["focal"]["source"] == "start pose"
    assert rep["judged"]["focal"]["focal_px"] == pytest.approx(live["doc"]["focal_px"], abs=1.0)
    assert 1.40 < rep["scale"]["px_per_mm"] < 1.50
    # whatever area is drawn, the part is cut out round the pose Identify found (the same cut-out for every area)
    assert rep["area"]["cut_out"]["source"] == "round the pose found before"
    # the limits in plain words, with the scale
    can = rep["judged"]["can_see"]
    assert "px/mm" in can and "mm\u00b2" in can and any(can in w for w in rep["warnings"])
    assert rep["reasons"][0].startswith("No short shot or flash the compare can see")


def test_lh_drawing_on_the_rh_part_is_the_other_hand(live):
    rep = _compare(live, model="lh")
    assert rep["hand"]["found"] == "RH" and rep["hand"]["wrong_hand"] is True
    assert rep["verdict"] == "NG"


def test_corner_cut_110_px_is_a_short_shot(live):
    o = np.asarray(live["doc"]["outline"], float)
    cut, _far = cut_corner(live["img"], o, 110)
    rep = _compare(live, img=cut)
    assert rep["verdict"] == "NG"
    assert any(r.startswith("Short shot") for r in rep["reasons"]), rep["reasons"]


# lane FLASH's synthetic blobs (lane-flash/flashlib.py): half an ellipse of part colour sticking out of the edge
def _part_colour(img, mask):
    inner = cv2.erode(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (31, 31)))
    return np.median(img[inner > 0], axis=0)


def _edge_place(mask, near):
    sm = cv2.morphologyEx(mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (41, 41)))
    cs, _ = cv2.findContours(sm, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    c = max(cs, key=cv2.contourArea).reshape(-1, 2).astype(np.float64)
    j = int(np.argmin(np.hypot(*(c - np.asarray(near, float)).T)))
    t = c[(j + 10) % len(c)] - c[(j - 10) % len(c)]
    return c[j], t / max(1e-6, float(np.linalg.norm(t)))


def _flash(img, mask, p, t, wh):
    w, h = wh
    alpha = np.zeros(mask.shape, np.float32)
    cv2.ellipse(alpha, (round(float(p[0])), round(float(p[1]))), (w // 2, h // 2), math.degrees(math.atan2(t[1], t[0])),
                0, 360, 1.0, -1, cv2.LINE_AA)
    alpha = cv2.GaussianBlur(alpha * (1 - mask), (0, 0), 1.0)
    fill = np.clip(_part_colour(img, mask).astype(np.float32)[None, None, :] +
                   np.random.default_rng(7).normal(0, 2.0, img.shape), 0, 255)
    return (img.astype(np.float32) * (1 - alpha[..., None]) + fill * alpha[..., None]).astype(np.uint8)


def test_flash_blob_110_by_70_px_is_flash(live):
    m, _ = hand.part_mask(live["img"], np.asarray(BOX, float), fill_holes=True)
    mask = (m > 0).astype(np.uint8)
    p, t = _edge_place(mask, (860, 667))           # the concave middle edge (lane FLASH place P2)
    rep = _compare(live, img=_flash(live["img"], mask, p, t, (110, 70)))
    assert rep["verdict"] == "NG"
    assert any(r.startswith("Flash") for r in rep["reasons"]), rep["reasons"]


def test_wide_area_without_a_pose_is_never_a_verdict_on_furniture(live):
    """No Identify before, an area that holds the filter and the cabinet: the compare either lines the drawing up and
    is sure of the hand, or refuses with plain advice - never an OK / NG on a loose fit (edfe492: 'OK', overlap 0.70,
    hand not sure)."""
    try:
        rep = _compare(live, region=QA4_BIG, starts=False, focal=live["doc"]["focal_px"])
    except DrawingError as exc:          # refused: the message says what to do
        assert str(exc) and exc.action
        return
    assert rep["hand"]["confident"] and rep["transform"]["iou"] >= cad3d.FIT_GOOD
    assert rep["hand"]["found"] == "RH"
