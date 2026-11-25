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
    """Lane MAP2: the fascia on the original app's reference photo is identified as PT01356769 RH by the 3D
    registration (the clip towers face the camera - for the LH twin they would face away), and the drawing's two clip
    sites are found at the two clip retainers."""
    path = FASCIA / "reference_view" / "reference.jpg"
    if not path.exists():
        pytest.skip("the fascia reference photo is not on this machine")
    img = cv2.imread(str(path), cv2.IMREAD_COLOR)
    reg = [[int(x * 1.6), int(y * 1.6)] for x, y in [[300, 110], [450, 110], [480, 330], [760, 335], [800, 540],
                                                      [450, 580], [290, 190]]]
    pm = analyze(img, region=reg)
    assert _near(pm, "label", (1086, 667), 20)
    assert _near(pm, "clip", (1133, 806), 25)                          # one retainer is seen without the drawing
    holes = [f for f in pm["features"] if f["type"] == "hole" and f["details"].get("through")]
    assert len(holes) >= 3
    lib = cad_library(folder=FASCIA / "cad_part_models")
    res = identify(pm, cad_entries(lib), cad=lib, image=img)
    assert min(res["cad_fits"].values()) >= 0.75
    best = res["candidates"][0]
    assert best["part_numbers"] == ["PT01356769"] and best["hand"] == "RH" and not res["unknown"]
    assert best["score"] - res["candidates"][1]["score"] >= 0.3
    reg3d = res["cad_registration"]
    assert reg3d["decided"] and reg3d["best"] == "PT01356769"
    rh = reg3d["candidates"]["PT01356769"]
    assert rh["iou"] >= 0.9 and rh["holes_seen"] >= 3
    assert any("faces the camera and a clip is there" in e for e in best["evidence"])
    assert any("would face away" in a for a in res["candidates"][1]["against"])
    pm2 = analyze(img, region=reg, options={"clip_sites": res["clip_sites"], "read_text": False})
    assert [s["status"] for s in pm2["clip_sites"]] == ["found", "found"]
    for xy in ((1133, 806), (930, 826)):                               # the two clip retainers
        hit = _near(pm2, "clip", xy, 25)
        assert hit and hit[0]["subtype"] == "site" and hit[0]["details"]["site"] in ("clip_1", "clip_2")
    assert "Clip sites of the drawing: 2 found." in pm2["summary"]["text"]


FRAMES = LANE.parent / "lane-hw" / "frames"
# HD Camera (PTZ) close-ups of the fascia lying on carpet: area drawn round the part, the two clip towers marked by hand
TOWER_CASES = [
    ("part-clip-tower-1-pan-21-tilt-49-zoom12288.png", [[520, 150], [1920, 120], [1920, 1080], [600, 1080], [380, 700]],
     [(850, 520), (1800, 620)]),
    ("part-clip-metal-pan-21-tilt-51-zoom12288.png", [[480, 0], [1920, 0], [1920, 1080], [120, 1080], [700, 420]],
     [(850, 200), (1770, 280)]),
    ("part-label-a-pan-20-tilt-50-zoom8000.png", [[700, 300], [1500, 300], [1900, 500], [1900, 1000], [480, 1000],
                                                  [480, 870], [860, 600]], [(880, 460), (1320, 510)]),
    ("part-label-a-close-pan-20-tilt-50-zoom12288.png", [[400, 0], [1920, 0], [1920, 1080], [300, 1080], [520, 600],
                                                         [280, 420]], [(730, 350), (1680, 430)]),
]


@pytest.mark.parametrize("name,area,towers", TOWER_CASES, ids=[c[0][5:20] for c in TOWER_CASES])
def test_fascia_ptz_close_ups_two_clip_towers_no_clutter(name, area, towers):
    path = FRAMES / name
    if not path.exists():
        pytest.skip("the HD Camera fascia frames are not on this machine")
    img = cv2.imread(str(path), cv2.IMREAD_COLOR)
    pm = analyze(img, region=area, options={"read_text": False})
    clips = [f for f in pm["features"] if f["type"] == "clip" and f["subtype"] != "possible"]
    assert len(clips) == 2, [(f["center"], f["subtype"]) for f in clips]
    for x, y in towers:
        assert any(np.hypot(f["center"][0] - x, f["center"][1] - y) <= 140 for f in clips)
    assert len([f for f in pm["features"] if f["type"] == "clip"]) <= 4        # at most two "possible" besides
