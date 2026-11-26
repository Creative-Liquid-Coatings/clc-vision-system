"""Lane HAND: Inspect > Identify on the real live picture - the program for the RH panel is named (QA4: 'Unknown
part ... 0.33; needs 0.35'), its hand counts (the label's RH, the 3D hand), the twin's drawing stays in the list and the
part's colour is its own (QA4: 'The part looks brown' - the drawer cabinet's colour)."""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest

from clcvision.cad.model import CadLibrary
from clcvision.inspect.identify import UNKNOWN_BELOW, cad_entries, identify, own_parts
from clcvision.testing.cad import LH, RH, make_library

HERE = Path(__file__).resolve().parent / "fixtures" / "hand"
FOCAL = 1604.3735922678952 / 2.0
BOX = (np.asarray([[516, 286], [1326, 286], [1326, 1006], [516, 1006]]) / 2.0).tolist()


@pytest.fixture(scope="module")
def lib(tmp_path_factory):
    return CadLibrary(make_library(tmp_path_factory.mktemp("hand_inspect") / "cad"))


def _program_102() -> dict:
    # what identify.program_entry makes of the live No.102: both twins' drawings kept for the hand check
    return {"kind": "program", "number": 102, "revision": 1, "name": "RH arch panel on filter (auto)", "state": "draft",
            "part_numbers": [RH], "code_patterns": [], "text_words": [], "paints": [], "colour_words": [],
            "clip_count": None, "cad_parts": [RH, LH], "reference": None}


def _pm(texts: list[str]) -> dict:
    # the part map of a too-wide area: its outline is the drawer cabinet, its colour the cabinet's (live QA4)
    return {"version": 1, "region": BOX, "outline": None, "features": [],
            "summary": {"texts": texts, "codes": [], "part_numbers": [],
                        "part_colour": {"word": "brown", "lab": [30.2, 26.0, 14.0]}}}


def test_own_parts_is_the_programs_own_drawing():
    assert own_parts(_program_102()) == [RH]
    assert own_parts({"cad_parts": [LH]}) == [LH]


@pytest.mark.parametrize("texts", [["RH MIDNIGHT Prod Date 26241", "PT01216409-B-002"], []])
def test_the_program_for_the_rh_panel_is_named(lib, texts):
    img = cv2.imread(str(HERE / "live_rh_overview_960.jpg"))
    library = [_program_102(), *cad_entries(lib, {RH})]
    assert {e.get("part_numbers", [None])[0] for e in library} >= {RH, LH}    # the LH drawing is listed again
    res = identify(_pm(texts), library, cad=lib, image=img, focal=FOCAL)
    best = res["candidates"][0]
    assert not res["unknown"] and best["number"] == 102 and best["score"] >= UNKNOWN_BELOW, res["message"]
    assert best["hand"] == "RH" and not res["hand_undecided"]
    reg = res["cad_registration"]
    assert reg["ok"] and reg["decided"] and reg["best"] == RH, reg.get("message")
    lh_entry = next(c for c in res["candidates"] if c["part_numbers"] == [LH])
    assert lh_entry["score"] < best["score"]
    if texts:
        assert any("The label says RH" in e for e in best["evidence"])
    said = " ".join(best["evidence"] + best["against"])
    assert "looks brown" not in said                     # the part's own pixels are measured, not the cabinet's
