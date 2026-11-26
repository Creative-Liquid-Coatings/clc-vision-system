"""Lane HAND: the one-click wizard's Identify on the REAL live picture (QA4, 2026-11-26 02:02: the black RH arch panel
PT01356769 on the filter, Casey's loose box) - the right hand by the inside of the part, and a pick always used.

The pictures are 960 x 540 copies of the live HD Camera overviews c20261126-020209-2c98e9 and -003711-0f071a; the
twin drawings are the test library's (RH fixture + mirrored LH, as the station's pair is drawn)."""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest

from clcvision.cad.model import CadLibrary
from clcvision.inspect import autoroute
from clcvision.testing.cad import LH, RH, make_library

HERE = Path(__file__).resolve().parent / "fixtures" / "hand"
FOCAL = 1604.3735922678952 / 2.0                                   # the HD Camera's focal at half size
BOX = (np.asarray([[516, 286], [1326, 286], [1326, 1006], [516, 1006]]) / 2.0).tolist()   # Casey's area


@pytest.fixture(scope="module")
def lib(tmp_path_factory):
    return CadLibrary(make_library(tmp_path_factory.mktemp("hand") / "cad"))


def _img(name: str) -> np.ndarray:
    img = cv2.imread(str(HERE / name))
    assert img is not None, name
    return img


@pytest.mark.parametrize("name", ["live_rh_overview_960.jpg", "live_rh_overview2_960.jpg"])
def test_the_live_rh_panel_is_rh_by_its_inside(lib, name):
    r = autoroute.identify(_img(name), lib, focal=FOCAL, region=BOX)
    assert (r["part_number"], r["hand"], r["decided_by"], r["confident"]) == (RH, "RH", "structure", True), \
        r["evidence"]
    hyp = {h["part_number"]: h for h in r["hypotheses"]}
    assert hyp[RH]["structure"] > hyp[LH]["structure"] + 0.15        # live: 0.32 against 0.04-0.09
    assert r["mask"] and not r["mask"]["loose"] and not r["picked"]


def test_a_pick_is_always_used(lib):
    img = _img("live_rh_overview_960.jpg")
    r = autoroute.identify(img, lib, focal=FOCAL, region=BOX, part_number=RH, picked_by="Casey")
    assert (r["part_number"], r["hand"], r["picked"], r["decided_by"]) == (RH, "RH", True, "pick")
    assert r["evidence"][1].startswith("Picked by Casey: PT01356769 RH")
    # picking the other hand is used too - and the station says what it would have answered
    r = autoroute.identify(img, lib, focal=FOCAL, region=BOX, part_number=LH)
    assert (r["part_number"], r["hand"], r["picked"]) == (LH, "LH", True)
    assert r["station"]["part_number"] == RH and any("would have said PT01356769 RH" in e for e in r["evidence"])


def test_the_mirrored_picture_is_the_other_hand(lib):
    img = cv2.flip(_img("live_rh_overview_960.jpg"), 1)                 # an LH panel seen the same way
    box = [[960.0 - x, y] for x, y in BOX]
    r = autoroute.identify(img, lib, focal=FOCAL, region=box)
    assert (r["part_number"], r["hand"], r["decided_by"], r["confident"]) == (LH, "LH", "structure", True), \
        r["evidence"]


def test_an_area_drawn_round_most_of_the_picture_is_said_plainly(lib):
    img = _img("live_rh_overview_960.jpg")
    with pytest.raises(autoroute.AutoRouteError) as exc:
        autoroute.identify(img, lib, focal=FOCAL, region=[[2, 2], [957, 2], [957, 537], [2, 537]])
    assert "Draw the area round the part" in str(exc.value)
