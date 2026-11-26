"""Lane FLASH: inspect.silhouette judges flash / short shots against the TAUGHT GOOD PART, not only the drawing.

The live case: No.102's drawing and real part differ all round (a 6-7 % band of "extra" on the GOOD part), so the
drawing limits must be loose and a 110 x 70 px moulding flash passed. Teaching now also learns the part's own outline
from the good pictures (locator frame, lined up, stacked); a part is compared with it after lining it up, and the
limits come from leave-one-out runs over the good pictures."""
from __future__ import annotations

import math

import cv2
import numpy as np
import pytest

from clcvision.engine import execute, teach_tool
from clcvision.inspect import auto_limits as al
from clcvision.model.status import ToolStatus
from clcvision.testing.cad import cad_program, cut_corner, image, make_library
from clcvision.testing.programs import with_outcome
from clcvision.tools import cad_tools as ct


PART = (45.0, 42.0, 48.0)
BACK = (170.0, 160.0, 150.0)


def drawing_outline(lib_dir):
    """The RH drawing's outline where the CAD locator puts it on the recorded picture (full-resolution px)."""
    cad = {t.tool_id: t for t in execute(cad_program(lib_dir), {"main": image("rh_good")}).tools}["cad"]
    return np.array(next(o.points for o in cad.overlays if o.kind == "polygon" and o.style != "info"))


def make_scene(outline, seed, jitter=1.0, shape=(1080, 1920, 3)):
    """A synthetic good part: the drawing's outline with ~1 px noise on every corner (the moulding and the
    segmentation vary), filled dark on a light background, soft edge, sensor noise. (The recorded test picture is
    not stable enough for this: moving it by 2 px makes the segmentation flip 2600 px at the crate, lower left.)"""
    rng = np.random.default_rng(seed)
    poly = outline + rng.normal(0, jitter, outline.shape)
    m = np.zeros(shape[:2], np.uint8)
    cv2.fillPoly(m, [np.round(poly * 16).astype(np.int32)], 255, cv2.LINE_AA, 4)
    a = cv2.GaussianBlur(m.astype(np.float32) / 255, (0, 0), 1.0)[..., None]
    img = np.full(shape, BACK, np.float32) * (1 - a) + np.array(PART, np.float32) * a
    img += rng.normal(0, 4.0, img.shape)
    return np.clip(img, 0, 255).astype(np.uint8)


@pytest.fixture(scope="module")
def lib_dir(tmp_path_factory):
    return make_library(tmp_path_factory.mktemp("flashlib"))


@pytest.fixture(scope="module")
def outline(lib_dir):
    return drawing_outline(lib_dir)


@pytest.fixture(scope="module")
def rh_img(outline):
    return make_scene(outline, 0)


@pytest.fixture(scope="module")
def goods(outline):
    """Five synthetic good parts (outline with noise)."""
    return [make_scene(outline, s) for s in range(5)]


@pytest.fixture(scope="module")
def taught(lib_dir, goods):
    prog = cad_program(lib_dir)
    out = teach_tool(prog, "sil", [{"main": g} for g in goods])
    return with_outcome(prog, out), out


def _sil(prog, img):
    return {t.tool_id: t for t in execute(prog, {"main": img}).tools}["sil"]


def _good_polygon(res):
    return np.array(next(o.points for o in res.overlays if o.kind == "polygon" and o.label == "good part"))


def _paste(img, centre, axes, colour):
    out = img.copy()
    cv2.ellipse(out, (int(centre[0]), int(centre[1])), axes, 0, 0, 360, [float(c) for c in colour], -1, cv2.LINE_AA)
    return out


def test_teach_learns_the_good_outline_and_its_limits(taught):
    prog, out = taught
    ref = prog.resources["good_outline"]["sil"]
    assert len(ref) == 1
    part, r = next(iter(ref.items()))
    assert r["version"] == ct.GOOD_VERSION and r["mean"] and r["envelope"] and r["core"] and r["area_mm2"] > 0
    lim = prog.tool("sil").limits
    assert lim["flash_mm2"].hi > 0 and lim["short_mm2"].hi > 0
    rep = out.report["good_outline"]
    assert rep["pictures"] == 5 and len(rep["leave_one_out"]) == 5 and part in rep["parts"]
    assert len(str(ref)) < 40_000                                             # compact: polygons, not pictures


def test_good_parts_pass_and_read_small(taught, outline):
    prog, _ = taught
    lim = prog.tool("sil").limits
    for img in (make_scene(outline, 99), make_scene(outline, 98), make_scene(outline, 97, jitter=1.5)):
        sil = _sil(prog, img)
        assert sil.status == ToolStatus.OK, sil.message
        assert sil.values["flash_mm2"] <= lim["flash_mm2"].hi and sil.values["short_mm2"] <= lim["short_mm2"].hi
        assert sil.values["good_fit_mm"] < 3.0


def test_flash_on_the_edge_is_caught_with_place_and_box(taught, rh_img):
    prog, _ = taught
    poly = _good_polygon(_sil(prog, rh_img))
    top = poly[np.argmin(poly[:, 1])]
    sil = _sil(prog, _paste(rh_img, top, (55, 35), PART))                   # a 110 x 70 px flash on the top edge
    assert sil.status == ToolStatus.NG and sil.reason in (3, 6, 15), sil.message   # drawing compare keeps its code
    assert sil.values["flash_mm2"] > prog.tool("sil").limits["flash_mm2"].hi
    assert "Extra material (flash?) " in sil.message and "mm2 at the upper" in sil.message
    assert sil.values["flash_where"].startswith("at the upper")
    assert math.hypot(sil.values["flash_x_px"] - top[0], sil.values["flash_y_px"] - top[1]) < 80
    assert any(o.kind == "polygon" and o.label.startswith("Flash?") for o in sil.overlays)


def test_short_shot_is_caught_as_missing_material(taught, rh_img):
    prog, _ = taught
    cad = {t.tool_id: t for t in execute(prog, {"main": rh_img}).tools}["cad"]
    outline = np.array(next(o.points for o in cad.overlays if o.kind == "polygon" and o.style != "info"))
    bad, far = cut_corner(rh_img, outline)
    sil = _sil(prog, bad)
    assert sil.status == ToolStatus.NG, sil.message
    assert sil.values["short_mm2"] > prog.tool("sil").limits["short_mm2"].hi
    assert sil.reason in (2, 4, 16) and "Material missing (short shot?) " in sil.message
    assert math.hypot(sil.values["short_x_px"] - far[0], sil.values["short_y_px"] - far[1]) < 120


def test_without_a_taught_outline_the_tool_works_as_before(taught, rh_img):
    prog, _ = taught
    data = prog.model_dump(mode="json")
    data["resources"].pop("good_outline")
    for t in data["tools"]:
        if t["id"] == "sil":
            for k in ("flash_mm2", "short_mm2"):
                t["limits"].pop(k)
    plain = type(prog).model_validate(data)
    a, b = _sil(prog, rh_img), _sil(plain, rh_img)
    assert b.status == ToolStatus.OK and "flash_mm2" not in b.values and "short_mm2" not in b.values
    for k in ("out_of_view_pct", "missing_pct", "extra_pct", "largest_missing_pct", "largest_extra_pct", "iou"):
        assert a.values[k] == pytest.approx(b.values[k]), k                  # the drawing compare is untouched
    assert not any(o.label == "good part" for o in b.overlays)


def test_the_program_signature_covers_the_good_outline(taught):
    prog, _ = taught
    data = prog.model_dump(mode="json")
    part = next(iter(data["resources"]["good_outline"]["sil"]))
    data["resources"]["good_outline"]["sil"][part]["envelope"][0][0][0] += 0.5
    moved = type(prog).model_validate(data)
    assert moved.content_sha256() != prog.content_sha256()
    assert moved.plc_signature() != prog.plc_signature()


def test_limits_rule_worst_good_plus_margin_and_one_offs():
    refs = {"P": {"area_mm2": 50_000.0}}                                    # margin = 0.2 % = 100 mm2
    few = {"refs": refs, "loo": [{"flash_mm2": v, "short_mm2": 0.0} for v in (0, 10, 40)]}
    lim, notes = al.good_outline_limits(few)
    assert lim["flash_mm2"].hi == pytest.approx(40 * 1.5 + 100) and lim["short_mm2"].hi == pytest.approx(100)
    many = {"refs": refs, "loo": [{"flash_mm2": v, "short_mm2": 0.0} for v in [0.0] * 10 + [30.0, 400.0]]}
    lim, notes = al.good_outline_limits(many)
    assert lim["flash_mm2"].hi == pytest.approx(30 * 1.5 + 100)          # the one-off 400 is covered by the envelope
    assert any("one-off" in n for n in notes)
    lim, notes = al.good_outline_limits({"refs": refs, "loo": []})
    assert lim["flash_mm2"].hi == pytest.approx(100) and notes
    assert al.kind_of("inspect.silhouette", "flash_mm2") is None             # "limits from results" keeps them


def _shape():
    m = np.zeros((220, 260), np.uint8)
    cv2.ellipse(m, (130, 110), (90, 60), 15, 0, 360, 255, -1)
    cv2.rectangle(m, (60, 40), (110, 180), 255, -1)
    return m


def test_line_up_recovers_a_small_move_and_ignores_a_blob():
    src = _shape()
    pts = ct._contour_pts(src).astype(np.float64)
    t_true = cv2.getRotationMatrix2D((130, 110), 1.5, 1.02)
    t_true[:, 2] += (3.0, -2.0)
    dst = cv2.warpAffine(src, t_true, (260, 220), flags=cv2.INTER_NEAREST)
    for blob in (False, True):
        target = dst.copy()
        if blob:
            cv2.ellipse(target, (230, 110), (28, 18), 0, 0, 360, 255, -1)  # "flash" stuck to the right edge
        t, resid = ct.align_outline(pts, ct._sdf(target), 260.0)
        err = np.abs(ct._apply(t, pts) - ct._apply(t_true, pts)).max()
        assert err < 1.5, (blob, err)
        assert resid < 1.0
