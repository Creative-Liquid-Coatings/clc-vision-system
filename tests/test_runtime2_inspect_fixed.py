"""Lane RUNTIME2 helper (2026-11-25): the one-click program for a FIXED camera (per-site checks on the overview
itself, the lens / distance advice for the sites that lack detail), the label's printed text (text.read, only with a
text reader installed) and 'click the label' (autoroute.label_at).

The fixed camera is the PTZ simulator held still at a closer zoom (1920 x 1080, zoom 4000: about 2.3 px/mm on the
part) - the camera never moves while the program is built or run.
"""
from __future__ import annotations

import contextlib
import time

import cv2
import numpy as np
import pytest

from clcvision.cad.model import CadLibrary
from clcvision.inspect import auto_build, autoroute
from clcvision.ptz.control import FeaturePtz, HandleBackend
from clcvision.ptz.model import default_model
from clcvision.ptz.sim import PtzSimDriver
from clcvision.testing.cad import LH, RH
from clcvision.tools.text import find_tesseract
from tests.fixtures.autoroute.scene import HOME, cad_library, fascia_scene

W, H, ZOOM = 1920, 1080, 4000.0
QUICKER = 0.55          # detail factor: clips (2.2 px/mm) and holes (1.65) pass on this overview, the label (3.3) not
TIMES: dict[str, float] = {}


def _overview(variant: str = "good") -> np.ndarray:
    scene, _truth = fascia_scene(variant)
    drv = PtzSimDriver(scene=scene, width=W, height=H, time_scale=8.0)
    h = drv.open("PTZSIM-01")
    ptz = FeaturePtz("PTZSIM-01", HandleBackend(lambda: contextlib.nullcontext(h)))
    ptz.move(pan=HOME["pan"], tilt=HOME["tilt"], zoom=ZOOM, autofocus=True, wait=True)
    return ptz.grab().image


@pytest.fixture(scope="module")
def seen():
    over = _overview()
    t0 = time.perf_counter()
    model = default_model("PTZSIM-01", {"pan": {"min": -170, "max": 170}, "tilt": {"min": -90, "max": 90},
                                        "zoom": {"min": 0, "max": 16384}}, W, H, name="fixed")
    lib = CadLibrary(cad_library())
    ident = autoroute.identify(over, lib, focal=model.f(ZOOM))
    TIMES["identify_s"] = time.perf_counter() - t0
    part = lib.get(ident["part_number"])
    label = autoroute.find_label(over, ident, part)
    twin = next(a["part_number"] for a in ident["alternatives"] if a["part_number"] != ident["part_number"])
    return {"over": over, "ident": ident, "part": part, "label": label, "twin": twin}


def _build(seen, over, detail, *, text_reader=None):
    sites = autoroute.plan_sites(seen["ident"], seen["part"], label=seen["label"], detail=detail)
    plan = autoroute.plan_route(sites, model=None, home=None, image_size=(W, H))
    t0 = time.perf_counter()
    with pytest.MonkeyPatch.context() as mp:
        if text_reader is not None:
            mp.setattr(auto_build, "text_reader_available", lambda: text_reader)
        prog, rep = auto_build.build_program(
            overview=over, ident=seen["ident"], plan=plan, sites=[s for s in plan["sites"] if s.get("enabled")],
            shots={}, ptz_model=None, cad_folder=str(cad_library()), name="FIXED test", number=902,
            twin=seen["twin"], source="a fixed camera")
    TIMES[f"build_{detail}_s"] = time.perf_counter() - t0
    return {"prog": prog, "rep": rep, "plan": plan}


@pytest.fixture(scope="module")
def fixed(seen):
    return _build(seen, seen["over"], QUICKER, text_reader=False)


def test_identified_on_the_fixed_overview(seen):
    assert seen["ident"]["part_number"] == RH and seen["ident"]["side"] == "B"
    assert seen["label"] is not None


def test_fixed_camera_gets_per_site_checks_where_the_detail_is_enough(fixed):
    prog, rep, plan = fixed["prog"], fixed["rep"], fixed["plan"]
    ok = {s["id"] for s in plan["sites"] if s["detail_ok"]}
    assert ok == {"clip_1", "clip_2", *(f"mount_hole_{i}" for i in range(1, 6))}
    assert [c.role for c in prog.cameras] == ["main"] and all(c.aim is None for c in prog.cameras)
    for sid in ok:
        t = prog.tool(sid)
        assert t is not None and t.camera_role == "main" and t.fixture == "locator", sid
        assert t.type == ("compare.template" if sid.startswith("clip") else "presence.area")
    assert prog.tool("label") is None and prog.tool("label_text") is None
    # the site without enough detail is listed with the lens / distance advice for the wizard
    out = {s["id"]: s for s in rep["left_out_sites"]}
    assert set(out) == {"label"}
    assert out["label"]["advice"].startswith("needs 1.5x more detail: a lens with 1.5x the focal length")
    assert "of today's distance" in out["label"]["advice"]
    rows = {r["id"]: r for r in rep["rows"]}
    assert rows["label"]["status"] == "left out" and rows["label"]["advice"] == out["label"]["advice"]
    assert any(n.startswith("Label: not checked") for n in rep["notes"])
    assert "fixed camera, 7 site checks on the overview, 1 sites need more detail" in prog.notes


def test_without_a_text_reader_the_build_still_works_and_says_so(fixed):
    rep = fixed["rep"]
    assert rep["text_reader"] is False
    assert any(auto_build.NO_TEXT_READER in n.lower() for n in rep["notes"])


def test_fixed_draft_passes_on_the_good_part(fixed):
    v = fixed["rep"]["verification"]
    assert v["ok"], v
    rows = {r["id"]: r for r in fixed["rep"]["rows"]}
    assert all(rows[f"mount_hole_{i}"]["status"] == "OK" for i in range(1, 6))
    assert rows["clip_1"]["status"] == "OK" and rows["clip_2"]["status"] == "OK"


@pytest.mark.parametrize(("variant", "site"), [("no-clip:clip_1", "clip_1"), ("blocked:mount_hole_3", "mount_hole_3")])
def test_fixed_program_fails_only_the_broken_site(fixed, variant, site):
    v = auto_build.verify(fixed["prog"], {"main": _overview(variant)})
    bad = {k for k, x in v["tools"].items() if x["status"] != "OK"}
    assert v["total"] == "NG" and bad == {site}, v


# ------------------------------------------------------------------------------------------------ click the label
def test_click_on_the_label_finds_its_rectangle(seen):
    lab = seen["label"]
    got = autoroute.label_at(seen["over"], lab["x"] + 25, lab["y"] - 12, seen["ident"], seen["part"])
    assert got["source"] == "clicked" and got["found"] is True
    assert abs(got["x"] - lab["x"]) < 6 and abs(got["y"] - lab["y"]) < 6, (got, lab)
    assert abs(got["size_px"][0] - lab["size_px"][0]) <= 8 and got["clicked"] == [round(lab["x"] + 25, 1),
                                                                                 round(lab["y"] - 12, 1)]
    assert 25.0 < got["radius_mm"] < 50.0


def test_click_beside_any_label_gives_a_plausible_box(seen):
    hole = next(s for s in autoroute.plan_sites(seen["ident"], seen["part"]) if s["id"] == "mount_hole_4")
    x, y = hole["x"] + 40, hole["y"] + 40                       # on the dark moulding
    got = autoroute.label_at(seen["over"], x, y, seen["ident"], seen["part"])
    assert got["found"] is False and got["source"] == "clicked"
    assert (got["x"], got["y"]) == (round(x, 1), round(y, 1))
    ppm = hole["px_per_mm"]
    assert abs(got["size_px"][0] - 70 * ppm) < 0.2 * 70 * ppm and got["size_px"][0] > got["size_px"][1]
    no_model = autoroute.label_at(seen["over"], x, y, seen["ident"])            # without the drawing: still a box
    assert no_model["source"] == "clicked" and no_model["size_px"][0] > 0


def test_plan_sites_accepts_a_label_given_only_as_a_point(seen):
    sites = autoroute.plan_sites(seen["ident"], seen["part"], label={"x": 900.0, "y": 600.0})
    lab = next(s for s in sites if s["kind"] == "label")
    assert lab["source"] == "clicked" and lab["enabled"] and (lab["x"], lab["y"]) == (900.0, 600.0)


# ------------------------------------------------------------------------------------------------ label text
def _print_label(img: np.ndarray, label: dict, words: tuple[str, str], ppm: float = 2.27,
                 spin_deg: float = 8.0) -> np.ndarray:
    """Large print on the label's left part (the scene's own print is too small to read at this zoom), turned with
    the label (the scene lays the 70 x 34 mm label at the part's spin); the code on the right stays."""
    pw, ph = int(70 * ppm), int(34 * ppm)
    paper = np.full((ph, pw), 236, np.uint8)
    cv2.putText(paper, words[0], (int(0.06 * pw), int(0.40 * ph)), cv2.FONT_HERSHEY_SIMPLEX, 0.6, 20, 2, cv2.LINE_AA)
    cv2.putText(paper, words[1], (int(0.06 * pw), int(0.80 * ph)), cv2.FONT_HERSHEY_SIMPLEX, 0.42, 20, 1,
                cv2.LINE_AA)
    keep = np.zeros_like(paper)
    keep[2:-2, 2:int(0.68 * pw)] = 255
    mat = cv2.getRotationMatrix2D((pw / 2.0, ph / 2.0), -spin_deg, 1.0)
    mat[:, 2] += [label["x"] - pw / 2.0, label["y"] - ph / 2.0]
    h, w = img.shape[:2]
    warped = cv2.warpAffine(paper, mat, (w, h), flags=cv2.INTER_LINEAR, borderValue=0)
    mask = cv2.warpAffine(keep, mat, (w, h), flags=cv2.INTER_NEAREST, borderValue=0) > 0
    out = img.copy()
    out[mask] = warped[mask][:, None]
    return out


@pytest.mark.skipif(find_tesseract() is None, reason="no text reader installed on this PC")
def test_label_text_is_read_taught_and_checked(seen):
    good = _print_label(seen["over"], seen["label"], ("RH", RH))
    b = _build(seen, good, 0.35, text_reader=True)            # 0.35: the label has enough detail here too
    prog, rep = b["prog"], b["rep"]
    # lane LABEL: one label.read reads the print (and a code) and judges the fields taught from the good part
    t = prog.tool("label")
    assert t is not None and t.type == "label.read" and t.camera_role == "main" and t.fixture == "locator", \
        (rep["dropped"], rep["notes"])
    # taught from what was read: the hand word always, the part number when it reads (the small second line of this
    # picture is at the reader's limit)
    assert "hand=RH" in t.params["expected"], t.params
    assert rep["verification"]["ok"], rep["verification"]
    assert any("RH" in x for x in rep["label_texts"]), rep["label_texts"]
    assert rep["hand_check"]["agrees"] is True and rep["hand_check"]["says"] == RH, rep["hand_check"]
    # the other hand's label on the same part: the text check fails
    wrong = _print_label(seen["over"], seen["label"], ("LH", LH))
    v = auto_build.verify(prog, {"main": wrong})
    assert v["tools"]["label"]["status"] != "OK" and v["total"] != "OK", v
    # the label text read is identify evidence: the other hand's label is reported as disagreeing
    chk = auto_build.hand_check(seen["ident"], [LH], {RH: "RH", LH: "LH"})
    assert chk["agrees"] is False and "check the part" in chk["text"]


def test_timings_are_reported(fixed):
    print({k: round(v, 1) for k, v in TIMES.items()})
    assert TIMES["identify_s"] < 120
