"""Part map on real pictures (lane MAP). The pictures are copies of live evidence and of the original app's
reference photo kept in the lane folder (customer parts with readable serials stay out of the repo); the tests skip
when the folder is not on this machine."""
from __future__ import annotations

import glob
import os
from pathlib import Path

import cv2
import numpy as np
import pytest

from clcvision.inspect.identify import cad_entries, cad_library, identify, program_entry
from clcvision.inspect.partmap import analyze

LANE = Path(os.environ.get("CLCV_MAP_LANE", r"C:\Users\W4-E9\.openclaw\workspace\research\machine-vision"
                                            r"\keyence-2026-11-25\lane-map"))
FASCIA = LANE.parent / "drawings" / "neo-quarter-fascia"


def _first(collection):
    files = sorted(glob.glob(str(LANE / "real" / collection / "*.png")))
    if not files:
        pytest.skip(f"real pictures of {collection} are not on this machine")
    return cv2.imread(files[0], cv2.IMREAD_COLOR)


def _near(pm, kind, xy, tol):
    return [f for f in pm["features"] if f["type"] == kind
            and np.hypot(f["center"][0] - xy[0], f["center"][1] - xy[1]) <= tol]


def test_arch_liner_overview_label_and_clips():
    img = _first("midnight-fixture")
    pm = analyze(img, region=[[980, 250], [1370, 250], [1370, 930], [420, 930], [420, 780]])
    assert _near(pm, "label", (1141, 409), 25)              # the date label (its code is 1 px per module here)
    assert _near(pm, "clip", (1285, 393), 25) and _near(pm, "clip", (1229, 629), 25)   # the two metal clips
    assert pm["summary"]["part_colour"]["word"] == "black"
    assert pm["timings_ms"]["total"] < 2000


def test_arch_liner_close_up_reads_the_label():
    img = _first("midnight-fixture-closeups")
    pm = analyze(img)
    codes = [f for f in pm["features"] if f["type"] == "code" and f["content"]]
    assert [c["content"] for c in codes] == ["26241A63034581AW000039"]
    assert codes[0]["details"]["parsed"]["fields"]["Paint code"] == "1AW"
    label = [f for f in pm["features"] if f["type"] == "label"]
    assert label and label[0]["details"]["codes"][0]["content"] == "26241A63034581AW000039"
    if label[0]["content"]:
        assert "MIDNIGH" in label[0]["content"].upper()
    db = LANE / "db" / "clcvision.db"
    if db.exists():                                      # the live programs (copy): No.12 is the Midnight liner
        from clcvision.store.db import Store
        lib = [program_entry(p) for p in Store(str(db)).program_latest_all()]
        res = identify(pm, lib)
        assert res["candidates"][0]["number"] == 12 and not res["unknown"]


def test_quarter_fascia_reference_photo():
    path = FASCIA / "reference_view" / "reference.jpg"
    if not path.exists():
        pytest.skip("the fascia reference photo is not on this machine")
    img = cv2.imread(str(path), cv2.IMREAD_COLOR)
    reg = [[int(x * 1.6), int(y * 1.6)] for x, y in [[300, 110], [450, 110], [480, 330], [760, 335], [800, 540],
                                                      [450, 580], [290, 190]]]
    pm = analyze(img, region=reg)
    assert _near(pm, "label", (1086, 667), 20)
    assert _near(pm, "clip", (1133, 806), 25) and _near(pm, "clip", (930, 826), 25)   # the two clip retainers
    holes = [f for f in pm["features"] if f["type"] == "hole" and f["details"].get("through")]
    assert len(holes) >= 3
    lib = cad_library(folder=FASCIA / "cad_part_models")
    res = identify(pm, cad_entries(lib), cad=lib)
    assert min(res["cad_fits"].values()) >= 0.75
    assert {c["part_numbers"][0] for c in res["candidates"]} == {"PT01356768", "PT01356769"}
