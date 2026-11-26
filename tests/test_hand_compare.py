"""Lane HAND: Drawing compare on the real black RH arch panel - the right hand, and limits that pass the good part and
still catch a cut corner (QA4: the good RH part was 'Hand: LH' and 'Short shot 19.1 %, Flash 8.6 %'; on the
simulator's good RH reference 'Short shot 5.2 %')."""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest

from clcvision.cad.model import CadLibrary
from clcvision.inspect.drawing.cad3d import compare_cad
from clcvision.testing.cad import LH, RH, cut_corner, image, make_library, poses

HERE = Path(__file__).resolve().parent / "fixtures" / "hand"


@pytest.fixture(scope="module")
def lib(tmp_path_factory):
    return CadLibrary(make_library(tmp_path_factory.mktemp("hand_compare") / "cad"))


def _area(name: str) -> tuple[np.ndarray, list]:
    p = np.asarray(poses()[name]["part_polygon_pct"]) * [19.2, 10.8]
    c = p.mean(axis=0)
    return p, ((p - c) * 1.15 + c).tolist()


def test_the_good_rh_reference_is_rh_and_ok(lib):
    _p, area = _area("rh_good")
    rep = compare_cad(image("rh_good"), lib.get(RH), region=area, twin=lib.get(LH), focal=1180.0)
    assert rep["hand"]["found"] == "RH" and rep["hand"]["confident"] and not rep["hand"]["wrong_hand"]
    assert rep["verdict"] == "OK", (rep["reasons"], rep["judged"])
    assert rep["silhouette"]["missing_pct"] > rep["judged"]["missing_pct"]      # edge bands / side walls not judged
    assert any("Not judged: thin bands along the edge" in w for w in rep["warnings"])


def test_a_cut_corner_is_still_a_short_shot(lib):
    p, area = _area("rh_good")
    img, _far = cut_corner(image("rh_good"), p, 110)
    rep = compare_cad(img, lib.get(RH), region=area, twin=lib.get(LH), focal=1180.0)
    assert rep["verdict"] == "NG" and any(r.startswith("Short shot") for r in rep["reasons"]), rep["judged"]
    assert rep["hand"]["found"] == "RH"


def test_the_live_rh_panel_is_rh_and_ok(lib):
    img = cv2.imread(str(HERE / "live_rh_overview_960.jpg"))
    box = (np.asarray([[516, 286], [1326, 286], [1326, 1006], [516, 1006]]) / 2.0).tolist()
    rep = compare_cad(img, lib.get(RH), region=box, twin=lib.get(LH), focal=1604.3735922678952 / 2.0)
    assert rep["hand"]["found"] == "RH" and rep["hand"]["confident"] and not rep["hand"]["wrong_hand"]
    assert rep["verdict"] == "OK", (rep["reasons"], rep["judged"])


def test_the_lh_part_against_the_rh_drawing_is_the_wrong_hand(lib):
    _p, area = _area("lh_good")
    rep = compare_cad(image("lh_good"), lib.get(RH), region=area, twin=lib.get(LH), focal=1180.0)
    assert rep["hand"]["found"] == "LH" and rep["hand"]["wrong_hand"] and rep["reasons"][0].startswith("Wrong hand")
