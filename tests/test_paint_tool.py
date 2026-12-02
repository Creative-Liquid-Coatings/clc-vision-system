"""color.paint (lane PAINT-OCR 2026-11-21): identification, decisions, glare, bare plastic, lighting correction, label
cross-check, teaching, and the original station's real Half Dome captures."""
from __future__ import annotations

import glob
import json
import math
import os

import cv2
import numpy as np
import pytest

from clcvision import engine
from clcvision.engine.teach import teach_tool
from clcvision.engine.teach_core import TeachError
from clcvision.model.results import ToolResult
from clcvision.model.status import ToolStatus, TotalStatus
from clcvision.testing.programs import (
    context,
    program,
    roi_rect,
    run_tool,
    tool,
    with_outcome,
)
from clcvision.tools import paint as P
from clcvision.tools.base import create
from clcvision.tools.colorimetry import bgr_to_lab

HALF_DOME = (112, 116, 124)      # BGR of the synthetic parts
FOREST = (40, 88, 77)
SILVER = (166, 170, 169)
BARE = (48, 47, 46)
WHITE = (205, 205, 205)
SAMPLES = r"C:\Users\W4-E9\code\neo-assets\samples\2026-11-09_21-30-44_IMAGE-C517FB34F8_REC"


def lab(bgr) -> list[float]:
    return [float(v) for v in bgr_to_lab(np.array([[bgr]], np.uint8))[0, 0]]


def catalogue(*extra: dict, tol: float = 5.0) -> dict:
    entries = [{"name": "Half Dome", "code": "A9E", "refs": [lab(HALF_DOME)], "tolerance": tol, "taught": True},
               {"name": "Forest Green", "code": "5AW", "refs": [lab(FOREST)], "tolerance": tol, "taught": True},
               {"name": "Esker Silver", "code": "A7E", "refs": [lab(SILVER)], "tolerance": tol, "taught": True},
               *extra]
    return {"version": 1, "entries": entries}


BARE_ENTRY = {"name": "Bare plastic", "kind": "substrate", "refs": [lab(BARE)], "tolerance": 5.0}


def scene(paint=HALF_DOME, seed: int = 1, white: bool = True) -> np.ndarray:
    """300 x 400 BGR: dark background, painted part at x 100-300 / y 50-250, a white tile at x 320-380 / y 20-80."""
    rng = np.random.default_rng(seed)
    img = np.full((300, 400, 3), 30, np.float32)
    img[50:250, 100:300] = paint
    if white:
        img[20:80, 320:380] = WHITE
    return np.clip(img + rng.normal(0, 2.0, img.shape), 0, 255).astype(np.uint8)


PART = roi_rect(199.5, 149.5, 180, 180)


def run(img, *, resources=None, **params):
    spec = tool("paint", "color.paint", PART, params=params)
    return run_tool(img, spec, px_per_mm=1.0, resources={"paints": catalogue()} if resources is None else resources)


def shift(img: np.ndarray, gains) -> np.ndarray:
    lin = P.linear_bgr(img) * np.asarray(gains, np.float32)
    srgb = np.where(lin <= 0.0031308, 12.92 * lin, 1.055 * np.power(np.clip(lin, 0, 1), 1 / 2.4) - 0.055)
    return np.clip(srgb * 255.0 + 0.5, 0, 255).astype(np.uint8)


# ------------------------------------------------------------------ identification and decisions
def test_names_the_nearest_paint_with_confidence_and_margin():
    res = run(scene())
    v = res.values
    assert res.status == ToolStatus.OK and v["paint"] == "Half Dome" and v["code"] == "A9E"
    assert v["de"] < 1.0 and v["margin"] > 10 and v["confidence"] > 0.95 and v["agreement"] == 1.0
    assert v["spots_used"] == 9 and v["decision"] == "identified" and v["second"]


def test_must_be_expected_by_name_or_code():
    assert run(scene(), expected="A9E").status == ToolStatus.OK
    wrong = run(scene(FOREST), expected="Half Dome")
    assert wrong.status == ToolStatus.NG and wrong.reason == P.R_WRONG and "Forest Green" in wrong.message


def test_require_taught_rejects_nominal_reference_even_without_label():
    nominal = catalogue()
    nominal["entries"][0]["taught"] = False
    assert run(scene(), resources={"paints": nominal}, expected="A9E").status == ToolStatus.OK
    result = run(scene(), resources={"paints": nominal}, expected="A9E", require_taught=True)
    assert result.status == ToolStatus.ERROR and result.reason == 94


def test_report_mode_never_fails_on_the_paint():
    res = run(scene(FOREST), expected="Half Dome", check="report")
    assert res.status == ToolStatus.OK and res.values["paint"] == "Forest Green"
    far = run(scene((200, 40, 200)), check="report")
    assert far.status == ToolStatus.OK and far.values["decision"] == "unknown"


def test_unknown_and_ambiguous_paints_are_ng_not_guessed():
    far = run(scene((200, 40, 200)))
    assert far.status == ToolStatus.NG and far.reason == P.R_UNKNOWN and far.values["paint"] == "unknown"
    twin = {"name": "Half Dome II", "code": "X1", "refs": [[lab(HALF_DOME)[0] + 1.2, *lab(HALF_DOME)[1:]]],
            "tolerance": 5.0}
    close = run(scene(), resources={"paints": catalogue(twin)})
    assert close.status == ToolStatus.NG and close.reason == P.R_AMBIGUOUS and close.values["margin"] < 2.0


def test_spot_votes_resist_one_spot_on_a_label():
    img = scene()
    img[60:110, 110:170] = (235, 235, 235)                       # a white label over the top-left grid cell
    res = run(img)
    assert res.values["paint"] == "Half Dome" and res.values["de"] < 1.5 and res.values["agreement"] >= 0.85


def test_listed_spots_follow_the_fixture_in_part_mm():
    res = run(scene(), spots=[150, 100, 250, 200, 150, 200], spot_radius_mm=8)
    assert res.status == ToolStatus.OK and res.values["spots_used"] == 3
    odd = run(scene(), spots=[150, 100, 250])
    assert odd.status == ToolStatus.ERROR and odd.reason == 93


# ------------------------------------------------------------------ glare, bare plastic, lighting
def test_clipped_glare_and_specular_highlights_are_dropped():
    img = scene()
    rng = np.random.default_rng(4)
    ys, xs = rng.integers(50, 250, 6000), rng.integers(100, 300, 6000)
    img[ys, xs] = (255, 255, 255)                                 # clipped sparkle
    img[ys[:2000], xs[:2000]] = (205, 206, 207)                   # bright, colourless sheen (unclipped)
    res = run(img)
    assert res.values["paint"] == "Half Dome" and res.values["de"] < 1.5 and res.values["glare_pct"] > 5


def test_a_fully_blown_out_part_is_an_error_not_a_colour():
    res = run(scene((255, 255, 255)))
    assert res.status == ToolStatus.ERROR and res.reason == P.R_PIXELS


def test_bare_plastic_never_votes_for_a_paint():
    img = scene()
    img[50:250, 100:180] = BARE                                   # left third unpainted
    res = run(img, resources={"paints": catalogue(BARE_ENTRY)})
    assert res.values["paint"] == "Half Dome" and res.values["bare_spots"] == 3
    bare = run(scene(BARE), resources={"paints": catalogue(BARE_ENTRY)})
    assert bare.status == ToolStatus.NG and bare.reason == P.R_BARE and bare.values["paint"] == "bare plastic"
    no_rule = run(scene(BARE))                                     # without a substrate entry it is just unknown
    assert no_rule.reason in (P.R_UNKNOWN, P.R_AMBIGUOUS)


@pytest.mark.parametrize("gains", [(0.8, 0.8, 0.8), (1.2, 1.2, 1.2), (1.15, 1.0, 0.87), (0.87, 1.0, 1.15)])
def test_white_reference_cancels_brightness_and_colour_temperature(gains):
    white_lab = lab(WHITE)
    params = {"white_roi": [349.5, 49.5, 50, 50], "white_lab": white_lab}
    plain = run(shift(scene(), gains))
    fixed = run(shift(scene(), gains), **params)
    assert fixed.status == ToolStatus.OK and fixed.values["paint"] == "Half Dome"
    assert fixed.values["de"] < 1.0 < plain.values["de"]
    if len(set(gains)) == 1:                                       # brightness: the mean gain shows it
        assert fixed.values["white_gain"] == pytest.approx(1.0 / gains[0], rel=0.05)   # gains are linear light


def test_white_reference_must_be_taught_and_usable():
    untaught = run(scene(), white_roi=[349.5, 49.5, 50, 50])
    assert untaught.status == ToolStatus.ERROR and untaught.reason == 94
    img = scene()
    img[20:80, 320:380] = 255
    blown = run(img, white_roi=[349.5, 49.5, 50, 50], white_lab=lab(WHITE))
    assert blown.status == ToolStatus.ERROR and blown.reason == P.R_WHITE and "overexposed" in blown.message


# ------------------------------------------------------------------ label cross-check and errors
def label_ctx(img, text: str, *, entries=None, label_status=ToolStatus.OK, **params):
    spec = tool("paint", "color.paint", PART, params={"label_tool": "dm", **params})
    ctx = context(img, spec, px_per_mm=1.0, resources={"paints": catalogue() if entries is None else entries})
    ctx.upstream["dm"] = ToolResult("dm", label_status, {"text": text})
    return create(spec).run(ctx)


def test_label_paint_code_must_agree_with_the_part():
    ok = label_ctx(scene(), "PT01356768 A9E 0042")
    assert ok.status == ToolStatus.OK and ok.values["label_code"] == "A9E"
    bad = label_ctx(scene(), "PT01356768 5AW 0042")
    assert bad.status == ToolStatus.NG and bad.reason == P.R_LABEL and "5AW" in bad.message
    unknown_code = label_ctx(scene(), "PT01356768 2AW 0042")         # not a catalogue code: not recognised as paint
    assert unknown_code.status == ToolStatus.OK and unknown_code.values["label_code"] == ""
    regex_code = label_ctx(scene(), "PT01356768 2AW 0042", label_regex=r"PT\d{8} ([0-9A-Z]{3})")
    assert regex_code.reason == P.R_LABEL and regex_code.values["label_code"] == "2AW"
    packed = label_ctx(scene(), "PT013567685AW0042", label_regex=r"PT\d{8}([0-9A-Z]{3})")
    assert packed.reason == P.R_LABEL and packed.values["label_code"] == "5AW"
    none = label_ctx(scene(), "PT01356768")
    assert none.status == ToolStatus.OK and none.values["label_code"] == ""


def test_strict_cross_check_requires_valid_label_taught_paint_and_enough_spots():
    args = {"require_label_match": True}
    assert label_ctx(scene(), "A9E", **args).status == ToolStatus.OK
    assert label_ctx(scene(), "5AW", **args).reason == P.R_LABEL
    assert label_ctx(scene(), "no code", **args).reason == P.R_LABEL_UNVERIFIED
    assert label_ctx(scene(), "A9E", label_status=ToolStatus.NG, **args).reason == P.R_LABEL_UNVERIFIED
    entries = catalogue()
    entries["entries"][0]["taught"] = False
    assert label_ctx(scene(), "A9E", entries=entries, **args).reason == P.R_NOT_TAUGHT
    assert label_ctx(scene(), "A9E", grid=1, min_spots=2, **args).reason == P.R_AMBIGUOUS


def test_configuration_errors():
    assert run(scene(), resources={}).reason == 94
    assert run(scene(), resources={"paints": [{"name": "x"}]}).reason == 94
    mono = run(cv2.cvtColor(scene(), cv2.COLOR_BGR2GRAY))
    assert mono.status == ToolStatus.ERROR and mono.reason == 92
    spec = tool("paint", "color.paint", PART, params={"label_tool": "ghost"})
    missing = create(spec).run(context(scene(), spec, px_per_mm=1.0, resources={"paints": catalogue()}))
    assert missing.status == ToolStatus.ERROR and "ghost" in missing.message


# ------------------------------------------------------------------ teach
def test_teach_from_ok_images_then_identify():
    prog = program(tool("paint", "color.paint", PART, params={"expected": "Half Dome"}), px_per_mm=1.0)
    oks = [{"main": shift(scene(seed=s), (g, g, g))} for s, g in ((1, 1.0), (2, 1.03), (3, 0.97), (4, 1.0))]
    out = teach_tool(prog, "paint", oks)
    entries = {e["name"]: e for e in out.resources["paints"]["entries"]}
    assert entries["Half Dome"]["taught"] and entries["Half Dome"]["n"] == 4 and len(entries) == 9
    assert any("Not yet taught" in w for w in out.report["warnings"])
    taught = with_outcome(prog, out)
    assert TotalStatus(engine.execute(taught, {"main": scene(seed=9)}).total) == TotalStatus.OK
    wrong = engine.execute(taught, {"main": scene(FOREST, seed=9)})
    assert TotalStatus(wrong.total) == TotalStatus.NG


def test_teach_learns_the_white_reference_and_needs_a_paint_name():
    prog = program(tool("paint", "color.paint", PART, params={"expected": "A9E", "white_roi": [349.5, 49.5, 50, 50]}),
                   px_per_mm=1.0)
    out = teach_tool(prog, "paint", [{"main": scene(seed=s)} for s in (1, 2, 3)])
    assert out.spec.params["white_lab"] is not None
    taught = with_outcome(prog, out)
    warm = engine.execute(taught, {"main": shift(scene(seed=7), (0.87, 1.0, 1.15))})
    assert TotalStatus(warm.total) == TotalStatus.OK and warm.tools[0].values["de"] < 1.0
    nameless = program(tool("paint", "color.paint", PART), px_per_mm=1.0)
    with pytest.raises(TeachError):
        teach_tool(nameless, "paint", [{"main": scene()}])


# ------------------------------------------------------------------ the original station's real captures
def recorded_spots(jf: str, w: int, h: int) -> tuple[list[float], float]:
    with open(jf, encoding="utf-8") as fh:
        adv = json.loads(json.load(fh)["advanced_inspection_json"])
    flat, radii = [], []
    for poly in adv["color"]["regions_pct"]:
        p = np.asarray(poly, np.float64) * [w / 100.0, h / 100.0]
        flat += [float(p[:, 0].mean()), float(p[:, 1].mean())]
        radii.append(max(3.0, math.sqrt(abs(float(cv2.contourArea(p.astype(np.float32)))) / math.pi)))
    return flat, float(np.median(radii))


@pytest.mark.skipif(not os.path.isdir(SAMPLES), reason="original station samples not available")
def test_half_dome_good_captures_identify_as_half_dome_leave_one_out():
    """Each good capture of the Half Dome recipe, with Half Dome taught from the other good captures (the original's
    recorded paint spots stand in for fixtured spots). The over-exposed capture must not be named at all."""
    caps = []
    for jf in sorted(glob.glob(os.path.join(SAMPLES, "good", "*.json"))):
        img = cv2.imread(jf[:-5] + ".jpg")
        caps.append((os.path.basename(jf)[:8], img, *recorded_spots(jf, img.shape[1], img.shape[0])))

    def measure(img, flat, radius, cat):
        xs, ys = flat[0::2], flat[1::2]
        roi = roi_rect((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, max(xs) - min(xs) + 2 * radius + 8,
                       max(ys) - min(ys) + 2 * radius + 8)
        spec = tool("p", "color.paint", roi, params={"spots": flat, "spot_radius_mm": radius, "check": "report",
                                                     "min_spots": 1})
        return run_tool(img, spec, px_per_mm=1.0, resources={"paints": cat}).values

    nominal = P.catalogue_json(P.default_catalogue())
    labs = {cid: [measure(img, f, r, nominal)[k] for k in ("L", "a", "b")] for cid, img, f, r in caps}
    named = {}
    for cid, img, flat, radius in caps:
        others = np.array([v for k, v in labs.items() if k != cid])
        entries, _ = P.teach_entry(P.default_catalogue(), "Half Dome", others, "A9E")
        named[cid] = measure(img, flat, radius, P.catalogue_json(entries))["paint"]
    assert sum(v == "Half Dome" for v in named.values()) >= len(caps) - 1, named
    assert named.get("72559abf") in ("Half Dome", "unknown")                 # over-exposed: never another paint
    assert all(v in ("Half Dome", "unknown") for v in named.values())
