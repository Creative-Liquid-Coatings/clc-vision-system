"""Lane FLASH2: one odd good picture must not open the taught good outline (flash / short-shot check) for every part.

Proven on the LIVE-taught No.102 (lane-flash2 REPORT.md): the limits were already safe (from 10 pictures on the worst
leave-one-out value is a one-off and the limit rests on the second worst: flash_mm2 / short_mm2 <= 189.5 mm2 = the
margin, 0.2 % of the part's area), but the taught ENVELOPE was the union of all good silhouettes and the core their
intersection, so one odd picture widened them for every part at its place. The stored outline is now trimmed: from 10
pictures on, material (or a gap) seen on ONE good picture only is not good part - unless that picture's own excursion is
over half the limit (it would fail on its own outline): then it is kept and named in the notes (No.102: #1004's shadow
at the upper-left tip, which recurs on 3 of 39 later good parts). Synthetic scenes; blob sizes are No.102's 110 x 70 px
flash / 60 x 40 px short shot as the same SHARE of the part's area.
"""
from __future__ import annotations

import math

import cv2
import numpy as np
import pytest

from clcvision.engine import execute, teach_tool
from clcvision.inspect import auto_limits as al
from clcvision.model.status import ToolStatus
from clcvision.testing.cad import cad_program, image, make_library
from clcvision.testing.programs import with_outcome

PART = (45.0, 42.0, 48.0)
BACK = (170.0, 160.0, 150.0)
LIVE_PX_PER_MM = 1.4477          # No.102's overview (locator pose of result #1047)
LIVE_AREA_MM2 = 94762.1          # No.102's taught good area


def _half_px(w, h):
    return math.pi * (w / 2) * (h / 2) / 2


def _scene(outline, seed, odd=None, shape=(1080, 1920, 3)):
    """A synthetic good part (the drawing's outline with ~1 px corner noise, dark on light); odd = (centre, axes,
    angle): a part-coloured strip glued to the edge there (a shadow taken for part on a GOOD part)."""
    rng = np.random.default_rng(seed)
    poly = outline + rng.normal(0, 1.0, outline.shape)
    m = np.zeros(shape[:2], np.uint8)
    cv2.fillPoly(m, [np.round(poly * 16).astype(np.int32)], 255, cv2.LINE_AA, 4)
    if odd is not None:
        (cx, cy), axes, ang = odd
        cv2.ellipse(m, (int(cx), int(cy)), axes, ang, 0, 360, 255, -1, cv2.LINE_AA)
    a = cv2.GaussianBlur(m.astype(np.float32) / 255, (0, 0), 1.0)[..., None]
    img = np.full(shape, BACK, np.float32) * (1 - a) + np.array(PART, np.float32) * a
    img += rng.normal(0, 4.0, img.shape)
    return np.clip(img, 0, 255).astype(np.uint8)


def _edge(outline, which):
    i = {"left": np.argmin(outline[:, 0]), "top": np.argmin(outline[:, 1]), "bottom": np.argmax(outline[:, 1])}[which]
    t = outline[(i + 1) % len(outline)] - outline[i - 1]
    return outline[i], math.degrees(math.atan2(t[1], t[0]))


def _straight(outline, rank):
    """Middle of the rank-th longest straight edge of the outline (0 = longest) and its direction."""
    seg = np.roll(outline, -1, axis=0) - outline
    i = int(np.argsort(-np.hypot(seg[:, 0], seg[:, 1]))[rank])
    return outline[i] + seg[i] / 2, math.degrees(math.atan2(seg[i, 1], seg[i, 0]))


def _blob(img, outline, centre, axes, angle, kind):
    """A half-ellipse on the edge: flash (part colour, outside the part) or short shot (background colour, inside)."""
    m = np.zeros(img.shape[:2], np.uint8)
    cv2.fillPoly(m, [np.round(outline * 16).astype(np.int32)], 255, cv2.LINE_AA, 4)
    e = np.zeros(img.shape[:2], np.uint8)
    cv2.ellipse(e, (int(centre[0]), int(centre[1])), axes, angle, 0, 360, 255, -1, cv2.LINE_AA)
    sel = (e > 127) & ((m > 127) if kind == "short" else (m <= 127))
    out = img.copy()
    out[sel] = np.array(PART if kind == "flash" else BACK, np.uint8)
    return out, int(sel.sum())


def _in_envelope(prog, pose, point_px):
    """Is this picture point (px) inside the taught envelope (part mm polygons)?"""
    ref = next(iter(prog.resources["good_outline"]["sil"].values()))
    q = pose.inverse_apply(np.asarray([point_px], np.float64))[0]
    return any(cv2.pointPolygonTest(np.asarray(p, np.float32).reshape(-1, 1, 2), (float(q[0]), float(q[1])), False) >= 0
               for p in ref["envelope"])


@pytest.fixture(scope="module")
def setup(tmp_path_factory):
    lib = make_library(tmp_path_factory.mktemp("flash2lib"))
    cad = {t.tool_id: t for t in execute(cad_program(lib), {"main": image("rh_good")}).tools}["cad"]
    outline = np.array(next(o.points for o in cad.overlays if o.kind == "polygon" and o.style != "info"))
    p, ang = _edge(outline, "left")
    small, big = (p, (5, 16), ang), (p, (11, 28), ang)            # a thin and a #1004-like strip on the left edge
    clean = [_scene(outline, s) for s in range(10)]
    prog = cad_program(lib)

    def taught(odd):
        goods = clean if odd is None else clean[:3] + [_scene(outline, 3, odd=odd)] + clean[4:]
        out = teach_tool(prog, "sil", [{"main": g} for g in goods])
        return with_outcome(prog, out), out, goods

    return {"outline": outline, "pose": cad.pose, "edge": p, "small": small, "big": big,
            "clean": taught(None), "with_small": taught(small), "with_big": taught(big)}


def _sil(prog, img):
    return {t.tool_id: t for t in execute(prog, {"main": img}).tools}["sil"]


def test_one_odd_good_picture_does_not_loosen_the_limits(setup):
    clean = setup["clean"][0].tool("sil").limits
    for key in ("with_small", "with_big"):
        lim = setup[key][0].tool("sil").limits
        for k in ("flash_mm2", "short_mm2"):
            assert lim[k].hi <= clean[k].hi * 1.1 + 1.0, (key, k, lim[k].hi, clean[k].hi)


def test_one_odd_picture_does_not_widen_the_envelope_for_every_part(setup):
    prog, out, _ = setup["with_small"]
    loo = out.report["good_outline"]["leave_one_out"]
    odd = next(r for r in loo if r["picture"] == 4)
    assert 0 < odd["flash_mm2"] <= 0.5 * prog.tool("sil").limits["flash_mm2"].hi   # small: trimmed
    out_pt = setup["edge"] + np.array([-3.5, 0.0])                                  # inside the thin strip
    assert not _in_envelope(prog, setup["pose"], out_pt)
    ref = next(iter(prog.resources["good_outline"]["sil"].values()))
    assert ref["envelope_min"] == 2 and ref["core_min"] == 9 and ref["kept"] == {"extra": [], "missing": []}


def test_an_odd_picture_that_would_fail_keeps_its_outline_and_is_named(setup):
    prog, out, goods = setup["with_big"]
    loo = out.report["good_outline"]["leave_one_out"]
    worst = max(loo, key=lambda r: r["flash_mm2"])
    assert worst["picture"] == 4 and worst["flash_mm2"] > 0.5 * prog.tool("sil").limits["flash_mm2"].hi
    assert _in_envelope(prog, setup["pose"], setup["edge"] + np.array([-6.0, 0.0]))
    ref = next(iter(prog.resources["good_outline"]["sil"].values()))
    assert ref["kept"]["extra"] == [4]
    assert any(n.startswith("Good picture 4 of 10 measured") and "is kept as good part there" in n
               for n in out.report["good_outline"]["notes"])
    outline = setup["outline"]                      # every taught good, a repeat of the odd one and new goods pass
    for img in goods + [_scene(outline, 42, odd=setup["big"]), _scene(outline, 41), _scene(outline, 40)]:
        sil = _sil(prog, img)
        assert sil.status == ToolStatus.OK, sil.message


@pytest.mark.parametrize("kind,size_px", [("flash", (110, 70)), ("short", (60, 40))])
def test_no102_sized_flash_and_short_shot_are_caught(setup, kind, size_px):
    """No.102's 110 x 70 px flash / 60 x 40 px short shot as the same share of the part's area."""
    prog = setup["with_big"][0]
    ref = next(iter(prog.resources["good_outline"]["sil"].values()))
    scale = setup["pose"].scale
    share = _half_px(*size_px) / LIVE_PX_PER_MM ** 2 / LIVE_AREA_MM2
    k = math.sqrt(share * ref["area_mm2"] * scale ** 2 / _half_px(*size_px))
    axes = (round(size_px[0] * k / 2), round(size_px[1] * k / 2))
    # flash on the 3rd-longest straight edge: on the longest edges the segmentation drops a blob that big (beyond the
    # drawing's band) before any limit sees it - the same 'dropped' class as P1 on the live No.102 (lane-flash2 REPORT)
    p, ang = _straight(setup["outline"], 2 if kind == "flash" else 1)
    img, n_px = _blob(_scene(setup["outline"], 43), setup["outline"], p, axes, ang, kind)
    lim = prog.tool("sil").limits[f"{kind}_mm2"].hi
    assert n_px / scale ** 2 > 2 * lim                            # the blob itself is well over the limit
    sil = _sil(prog, img)
    assert sil.status == ToolStatus.NG, sil.message
    assert sil.values[f"{kind}_mm2"] > lim


def test_live_teaching_numbers_give_the_margin_as_the_limit():
    """No.102 rev 1 as taught on the live station at 03:58 (40 pictures): one picture 372.5 mm2 flash, one 87.6 mm2
    short, all others 0; good area 94,762.1 mm2 -> both limits 189.5 mm2, and a 110 x 70 px flash / 60 x 40 px short
    shot (half outside / inside the edge) at 1.4477 px/mm is far over it."""
    loo = [{"flash_mm2": 0.0, "short_mm2": 0.0} for _ in range(40)]
    loo[17]["flash_mm2"] = 372.5
    loo[21]["short_mm2"] = 87.6
    lim, notes = al.good_outline_limits({"refs": {"PT01356769": {"area_mm2": LIVE_AREA_MM2}}, "loo": loo})
    assert lim["flash_mm2"].hi == pytest.approx(189.5) and lim["short_mm2"].hi == pytest.approx(189.5)
    assert any("one-off" in n for n in notes)
    assert _half_px(110, 70) / LIVE_PX_PER_MM ** 2 > 7 * lim["flash_mm2"].hi      # ~1,443 mm2
    assert _half_px(60, 40) / LIVE_PX_PER_MM ** 2 > 2 * lim["short_mm2"].hi       # ~450 mm2
