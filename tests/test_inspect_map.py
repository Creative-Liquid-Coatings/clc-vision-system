"""Part map, identification and "make a program" (lane MAP, Inspect workspace 2026-11-25).

Synthetic parts (tests/fixtures/inspect/synth.py): a dark part with two see-through holes, four look-alike clips, a
white label with a QR code (zxing-cpp's writer) and printed text, and a scratch, on a textured background."""
from __future__ import annotations

import json
import time

import cv2
import numpy as np
import pytest

from clcvision.engine import execute
from clcvision.inspect.autoprogram import code_pattern, make_program, plan
from clcvision.inspect.detect import defects as defects_mod
from clcvision.inspect.detect.codes import parse_code
from clcvision.inspect.identify import (
    cad_entries,
    identify,
    part_reference,
    program_entry,
)
from clcvision.inspect.partmap import KINDS, PartMapError, analyze, render_overlay
from clcvision.model.status import TotalStatus
from clcvision.tools.text import find_tesseract
from tests.fixtures.inspect import synth


def _near(features, kind, xy, tol=30.0, subtype=None):
    return [f for f in features if f["type"] == kind and (subtype is None or f["subtype"] == subtype)
            and np.hypot(f["center"][0] - xy[0], f["center"][1] - xy[1]) <= tol]


@pytest.fixture(scope="module")
def part():
    img = synth.make_part(0)
    return img, analyze(img, region=synth.region())


def test_schema_ids_and_json(part):
    img, pm = part
    assert pm["version"] == 1 and pm["region"] and pm["outline"] and pm["identify"] is None
    ids = [f["id"] for f in pm["features"]]
    assert ids == [f"F{i:03d}" for i in range(1, len(ids) + 1)]
    for f in pm["features"]:
        assert set(f) == {"id", "type", "subtype", "polygon", "center", "size_px", "size_mm", "angle", "content",
                          "confidence", "details"}
        assert 0.0 <= f["confidence"] <= 1.0 and f["size_mm"] is None
    json.dumps(pm)                                    # plain JSON (the capture artifact)
    for name in ("prepare", "outline", "codes", "labels", "holes", "clips", "colors", "edges", "total"):
        assert name in pm["timings_ms"]
    assert render_overlay(img, pm).shape == img.shape


def test_code_label_and_text_found_in_place(part):
    _, pm = part
    codes = [f for f in pm["features"] if f["type"] == "code"]
    assert len(codes) == 1 and codes[0]["content"] == "PN:CLC-12345 SN:000777" and codes[0]["subtype"] == "QRCode"
    lx, ly, lw, lh = synth.LABEL
    assert lx < codes[0]["center"][0] < lx + lw and ly < codes[0]["center"][1] < ly + lh
    parsed = codes[0]["details"]["parsed"]
    assert parsed["fields"]["Part number"] == "CLC-12345" and parsed["fields"]["Serial number"] == "000777"
    labels = _near(pm["features"], "label", (lx + lw / 2, ly + lh / 2), tol=20)
    assert len(labels) == 1 and labels[0]["details"]["paper"] == "white"
    assert labels[0]["details"]["codes"][0]["content"] == "PN:CLC-12345 SN:000777"
    texts = [f for f in pm["features"] if f["type"] == "text"]
    assert len(texts) >= 2 and all(lx < t["center"][0] < lx + lw for t in texts)
    if find_tesseract():
        assert any("4471" in (t["content"] or "") for t in texts)
        assert "LOT 4471" in labels[0]["content"]
    assert "1 white label with a QR code (PN:CLC-1...)" in pm["summary"]["text"]
    assert "CLC-12345" in pm["summary"]["part_numbers"]


def test_clips_holes_outline_and_colour(part):
    _, pm = part
    feats = pm["features"]
    for c in synth.CLIPS:
        assert _near(feats, "clip", (c[0] - 4, c[1] + 2), tol=25, subtype="repeated"), c
    assert len([f for f in feats if f["type"] == "clip"]) == 4
    for x, y, r in synth.HOLES:
        h = _near(feats, "hole", (x, y), tol=8, subtype="round")
        assert h and abs(h[0]["details"]["diameter_px"] - 2 * r) < 0.25 * 2 * r and h[0]["details"]["through"]
    o = np.asarray(pm["outline"], np.float32)
    assert abs(cv2.contourArea(o) - cv2.contourArea(synth.PART.astype(np.float32))) < 0.05 * cv2.contourArea(
        synth.PART.astype(np.float32))
    assert pm["summary"]["part_colour"]["word"] == "black"
    assert pm["summary"]["text"].startswith("Black part, 4 clips")
    assert "2 holes" in pm["summary"]["text"]


def test_surface_check_is_guarded(part):
    _, pm = part
    if defects_mod.available():                       # lane DEFECT merged: the scratch is found on the part
        x0, y0 = synth.SCRATCH[0]
        assert any(f["type"] == "scratch" for f in pm["features"])
    else:
        assert any("not available in this build" in h for h in pm["summary"]["hints"])
        assert not any(f["type"] in ("scratch", "spot", "dent", "stain") for f in pm["features"])


def test_kinds_whole_picture_bad_region_and_mm():
    img = synth.make_part(1)
    pm = analyze(img, options={"kinds": ["codes"]}, px_per_mm=4.0)
    assert pm["region"] is None and {f["type"] for f in pm["features"]} == {"code"}
    assert pm["features"][0]["size_mm"][0] == pytest.approx(pm["features"][0]["size_px"][0] / 4.0, abs=0.01)
    with pytest.raises(PartMapError):
        analyze(img, region=[[0, 0], [5, 5]])
    assert set(KINDS) >= {"codes", "labels", "text", "outline", "holes", "clips", "colors", "edges", "defects"}


def test_data_matrix_label_code_is_parsed_and_generalised():
    img = synth.make_part(2, code="26241A63034581AW000039", fmt="DataMatrix")
    pm = analyze(img, region=synth.region(), options={"kinds": ["codes", "labels"]})
    code = next(f for f in pm["features"] if f["type"] == "code")
    assert code["content"] == "26241A63034581AW000039" and code["subtype"] == "DataMatrix"
    f = code["details"]["parsed"]["fields"]
    assert f == {"Date code": "26241", "Plant / maker": "A", "Part": "6303458", "Paint code": "1AW", "Serial": "000039"}
    regex, why = code_pattern(code["content"], code["details"]["parsed"])
    import re
    assert re.fullmatch(regex, "26300B63034581AW000912") and not re.fullmatch(regex, "26241A63034582AW000039")
    assert "paint 1AW" in why
    assert parse_code("(01)09501101530003(21)ABC123")["fields"] == {"GTIN": "09501101530003", "Serial number": "ABC123"}
    assert parse_code("P/N: BRK-7781-A REV C")["part_numbers"][0] == "BRK-7781-A"


def test_1080p_part_map_under_two_seconds(part):
    img, _ = part
    best = 1e9
    for _ in range(2):
        t = time.perf_counter()
        pm = analyze(img, region=synth.region())
        best = min(best, time.perf_counter() - t)
    assert img.shape[:2] == (1080, 1920)
    assert best < 2.0, f"part map took {best:.2f} s"
    assert pm["timings_ms"]["total"] < 2000


# ------------------------------------------------------------------------------------------------ make a program
@pytest.fixture(scope="module")
def made(part):
    img, pm = part
    prog, report = make_program(pm, img, name="Synthetic bracket", number=901, capture_id="c1")
    return prog, report


def test_make_program_draft_runs_ok_on_its_source(part, made):
    img, pm = part
    prog, report = made
    assert prog.state == "draft" and prog.approved_by is None
    assert report["source_run"]["ok"] and report["source_run"]["total"] == "OK"
    assert execute(prog, {"main": img}).total == TotalStatus.OK
    ids = {t.id: t for t in prog.tools}
    assert {"image_quality", "locator", "code_1", "clip_model", "clip_count", "hole_1", "part_colour"} <= set(ids)
    assert ids["code_1"].type == "code.read" and ids["code_1"].params["expected_regex"].startswith("PN:CLC")
    assert ids["clip_count"].limits["count"].lo == ids["clip_count"].limits["count"].hi == 4
    assert ids["clip_model"].enabled is False and ids["clip_model"].gating is False
    assert prog.resources["part_ref"]["codes"] == ["PN:CLC-12345 SN:000777"]
    assert "CLC-12345" in prog.part_numbers
    assert "Made from the part map of capture c1" in prog.notes
    assert all(r["default"] in (True, False) for r in plan(pm))


def test_made_program_judges_other_parts(made):
    prog, _ = made
    good = synth.make_part(3, code="PN:CLC-12345 SN:000912", shift=(25, -10))
    ex = execute(prog, {"main": good})
    bad = {r.tool_id for r in ex.tools if r.status.name == "NG"}
    assert "code_1" not in bad and "clip_count" not in bad and "hole_1" not in bad
    missing = synth.make_part(4, code="PN:CLC-99999 SN:000912", clip_list=synth.CLIPS[:3])
    ex = execute(prog, {"main": missing})
    bad = {r.tool_id for r in ex.tools if r.status.name == "NG"}
    assert {"code_1", "clip_count"} <= bad and ex.total == TotalStatus.NG


def test_feature_choice_limits_the_tools(part):
    img, pm = part
    code = next(f["id"] for f in pm["features"] if f["type"] == "code")
    prog, report = make_program(pm, img, features=[code], name="Code only", number=902)
    assert [t.id for t in prog.tools] == ["image_quality", "locator", "code_1"]
    assert report["source_run"]["ok"]


# ------------------------------------------------------------------------------------------------ identify
def test_identify_ranks_the_right_program_first(part, made):
    prog, _ = made
    other = synth.make_part(5, code="PN:CLC-55555 SN:000001", part_grey=200, label_text="OTHER PART")
    pm_o = analyze(other, region=synth.region())
    prog_o, _ = make_program(pm_o, other, name="White part", number=902)
    lib = [program_entry(prog), program_entry(prog_o)]
    img2 = synth.make_part(3, code="PN:CLC-12345 SN:000912", shift=(25, -10))
    res = identify(analyze(img2, region=synth.region(shift=(25, -10))), lib)
    assert not res["unknown"] and res["candidates"][0]["number"] == 901
    assert any("matches the code program 901 expects" in e for e in res["candidates"][0]["evidence"])
    assert res["candidates"][1]["against"]
    alone = identify(analyze(img2, region=synth.region(shift=(25, -10))), [program_entry(prog_o)])
    assert alone["unknown"] and alone["message"].startswith("Unknown part")
    ref = part_reference(analyze(other, region=synth.region()))
    assert ref["colour"]["word"] in ("light grey", "white", "grey")


def _plate_model(folder, part_number, hand, poly):
    """A flat plate drawing of a polygon (mm), dense points so the station's view search sees its silhouette."""
    poly = np.asarray(poly, np.float64)
    xs, ys = np.meshgrid(np.arange(poly[:, 0].min(), poly[:, 0].max(), 8.0),
                         np.arange(poly[:, 1].min(), poly[:, 1].max(), 8.0))
    pts = np.stack([xs.ravel(), ys.ravel()], axis=1)
    keep = np.array([cv2.pointPolygonTest(poly.astype(np.float32), (float(x), float(y)), False) >= 0 for x, y in pts])
    pts = pts[keep]
    v = np.concatenate([np.c_[pts, np.zeros(len(pts))], np.c_[pts, np.full(len(pts), 6.0)]])
    v -= v.mean(axis=0)
    faces = np.array([[i, i + 1, i + 2] for i in range(0, len(v) - 2, 3)], np.int32)
    np.savez(folder / f"{part_number}.npz", vertices=v, faces=faces, basis=np.eye(3))
    (folder / f"{part_number}.json").write_text(json.dumps({"part_number": part_number, "hand": hand}),
                                                 encoding="utf-8")


def test_identify_with_drawings_and_part_number_on_the_label(tmp_path):
    from clcvision.cad.model import CadLibrary
    _plate_model(tmp_path, "PT01356769", "RH", synth.PART)
    _plate_model(tmp_path, "PT01356768", "LH", synth.PART * np.array([-1, 1]))
    _plate_model(tmp_path, "PT09999999", "", [[0, 0], [300, 0], [300, 300], [0, 300]])
    lib = CadLibrary(tmp_path)
    img = synth.make_part(6, code="PT01356769|7")
    pm = analyze(img, region=synth.region())
    res = identify(pm, cad_entries(lib), cad=lib)
    best = res["candidates"][0]
    assert not res["unknown"] and best["part_numbers"] == ["PT01356769"] and best["hand"] == "RH"
    assert any("Part number PT01356769" in e for e in best["evidence"])
    assert any("fits drawing PT01356769" in e for e in best["evidence"])
    assert res["cad_fits"]["PT01356769"] >= 0.7 and res["cad_fits"]["PT09999999"] < res["cad_fits"]["PT01356769"]
    square = next(c for c in res["candidates"] if c["part_numbers"] == ["PT09999999"])
    assert square["score"] < best["score"]
