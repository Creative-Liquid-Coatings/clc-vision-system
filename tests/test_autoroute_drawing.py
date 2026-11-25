"""Drawing compare fixes (2026-11-25, lane AUTO helper): QA2 #6, #19, #24-#28 and the PTZREAL part map / A-B side
rules. Synthetic and fast; the real fascia CAD archives are used only when present (skipped otherwise)."""
from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from clcvision.cad.model import load_model
from clcvision.cad.render import CameraPose, silhouette_mask
from clcvision.inspect.drawing import DrawingStore, cad3d, compare, render_overlay
from clcvision.inspect.drawing.cad3d import (
    _border_share,
    _outside_polygon,
    compare_cad,
    grow_area,
    hand_hint,
    partmap_outline_confident,
    plain_name,
    short_list,
)
from clcvision.inspect.drawing.picture import read_picture
from clcvision.web.app import create_app
from clcvision.web.fakes import build_fake_context
from tests.fixtures.drawings import synth
from tests.test_drawing_cad import SITES, archive

ENG = {"Cookie": "clcv_user=Eve%7Cengineer"}
FASCIA = Path(r"C:\Users\W4-E9\.openclaw\workspace\research\machine-vision\keyence-2026-11-25\drawings"
              r"\neo-quarter-fascia\cad_part_models")
SIZE = (800, 600)


@pytest.fixture(scope="module")
def brackets(tmp_path_factory):
    """The LH / RH test bracket of test_drawing_cad as stored 3D drawings, and a rendered LH picture."""
    s = DrawingStore(tmp_path_factory.mktemp("dw") / "drawings")
    lh = archive("BRK-1", "LH", False)
    rh = archive("BRK-2", "RH", True)
    a = s.create_bundle([("BRK-1.npz", lh[0]), ("BRK-1.json", lh[1]), ("cad_feature_sites.json", SITES)])
    b = s.create_bundle([("BRK-2.npz", rh[0]), ("BRK-2.json", rh[1]), ("cad_feature_sites.json", SITES)])
    m_lh, m_rh = s.cad_model(a["id"]), s.cad_model(b["id"])
    rv = cv2.Rodrigues(cv2.Rodrigues(np.array([0.5, -0.35, 0.2]))[0])[0].ravel()
    pose = CameraPose(tuple(float(x) for x in rv), (0.0, 0.0, 460.0), 600.0)
    mask = silhouette_mask(m_lh, pose, SIZE)
    rng = np.random.default_rng(5)
    img = np.clip(200 + rng.normal(0, 3, (SIZE[1], SIZE[0])), 0, 255).astype(np.uint8)
    img[mask > 0] = 45
    return {"store": s, "lh": m_lh, "rh": m_rh, "img": cv2.cvtColor(img, cv2.COLOR_GRAY2BGR), "mask": mask,
            "pose": pose}


def _outline(mask: np.ndarray) -> np.ndarray:
    cs, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    return max(cs, key=cv2.contourArea).reshape(-1, 2).astype(np.float64)


def _tight_and_loose(mask: np.ndarray) -> tuple[list, list]:
    """A tight polygon drawn ON the part edge (it cuts corners off the part) and a loose rectangle round it."""
    er = cv2.erode(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (13, 13)))
    tight = cv2.approxPolyDP(_outline(er).astype(np.float32).reshape(-1, 1, 2), 6.0, True).reshape(-1, 2)
    x, y, w, h = cv2.boundingRect(mask)
    mx, my = int(0.15 * w), int(0.15 * h)
    loose = [[x - mx, y - my], [x + w + mx, y - my], [x + w + mx, y + h + my], [x - mx, y + h + my]]
    return tight.tolist(), loose


def _outline_square(x0, y0, x1, y1):
    n = 20
    t = np.linspace(0, 1, n, endpoint=False)
    pts = np.vstack([np.column_stack([x0 + (x1 - x0) * t, np.full(n, y0)]),
                     np.column_stack([np.full(n, x1), y0 + (y1 - y0) * t]),
                     np.column_stack([x1 - (x1 - x0) * t, np.full(n, y1)]),
                     np.column_stack([np.full(n, x0), y1 - (y1 - y0) * t])])
    return pts.round(1).tolist()


# ------------------------------------------------------------------------------------------------ QA2 #6
def test_verdict_does_not_depend_on_how_tightly_the_area_is_drawn(brackets):
    img, lh, mask = brackets["img"], brackets["lh"], brackets["mask"]
    tight, loose = _tight_and_loose(mask)
    tm = np.zeros_like(mask)
    cv2.fillPoly(tm, [np.int32(tight).reshape(-1, 1, 2)], 255)
    assert ((mask > 0) & (tm == 0)).sum() > 0.03 * (mask > 0).sum()       # the tight area really cuts the part
    a = compare_cad(img, lh, region=tight, tolerance_mm=2.0, focal=600.0)
    b = compare_cad(img, lh, region=loose, tolerance_mm=2.0, focal=600.0)
    assert a["verdict"] == b["verdict"] == "OK", (a["reasons"], b["reasons"])
    assert a["transform"]["iou"] > 0.9 and b["transform"]["iou"] > 0.9
    assert abs(a["silhouette"]["missing_pct"] - b["silhouette"]["missing_pct"]) < 1.0
    assert a["area"]["cuts_part"] and a["warnings"][0].startswith("The area cuts the part: draw it a little wider")
    assert not b["area"]["cuts_part"] and not any("cuts the part" in w for w in b["warnings"])


def test_area_helpers():
    sq = [[100, 100], [300, 100], [300, 200], [100, 200]]
    g = grow_area(sq, (800, 600), 0.10)                       # 10 % of 200 px = 20 px all round
    assert g[:, 0].min() == pytest.approx(80, abs=2) and g[:, 0].max() == pytest.approx(320, abs=2)
    assert g[:, 1].min() == pytest.approx(80, abs=2) and g[:, 1].max() == pytest.approx(220, abs=2)
    edge = grow_area([[0, 0], [790, 0], [790, 590], [0, 590]], (800, 600), 0.2)
    assert edge.min() >= 0 and edge[:, 0].max() <= 799 and edge[:, 1].max() <= 599   # clipped to the picture
    out = np.zeros((600, 800), np.uint8)
    poly = np.round(_outside_polygon(np.asarray(sq, float), (800, 600))).astype(np.int32).reshape(-1, 1, 2)
    cv2.fillPoly(out, [poly], 255)
    assert out[150, 200] == 0 and out[50, 50] == 255 and out[550, 750] == 255 and out[150, 350] == 255
    ring = np.array([[100, 100], [300, 100], [300, 200], [100, 200]], float)
    assert _border_share(ring, np.asarray(sq, float)) > 0.9
    assert _border_share(ring * 0.5 + 100, np.asarray([[0, 0], [600, 0], [600, 500], [0, 500]], float)) == 0.0


# ------------------------------------------------------------------------------------------------ PTZREAL part map
def test_partmap_outline_confidence():
    reg = [[100, 50], [700, 50], [700, 550], [100, 550]]
    assert partmap_outline_confident({"outline": _outline_square(200, 150, 500, 400), "region": reg}, (800, 600))[0]
    assert not partmap_outline_confident({"outline": None}, (800, 600))[0]
    assert not partmap_outline_confident({"outline": _outline_square(10, 10, 12, 12)}, (800, 600))[0]
    ok, why = partmap_outline_confident({"outline": _outline_square(101, 51, 698, 548), "region": reg}, (800, 600))
    assert not ok and ("border" in why or "whole" in why)
    assert not partmap_outline_confident({"outline": _outline_square(0, 0, 799, 599)}, (800, 600))[0]


def test_mosaic_uses_the_part_map_outline_by_default(brackets):
    img, lh, mask = brackets["img"], brackets["lh"], brackets["mask"]
    pm = {"version": 1, "outline": _outline(mask)[::3].round(1).tolist(), "features": [], "region": None}
    rep = compare_cad(img, lh, partmap=pm, capture_kind="mosaic", tolerance_mm=2.0, focal=600.0)
    assert rep["part"]["source"] == "part map" and rep["part"]["partmap"]["used"] and rep["verdict"] == "OK"
    off = compare_cad(img, lh, partmap=pm, capture_kind="mosaic", use_partmap=False, tolerance_mm=2.0, focal=600.0)
    assert off["part"]["source"] == "segmentation" and not off["part"]["partmap"]["used"]
    bad = dict(pm, outline=_outline_square(1, 1, 798, 598))      # the whole picture: not a part outline
    rep2 = compare_cad(img, lh, partmap=bad, capture_kind="mosaic", tolerance_mm=2.0, focal=600.0)
    assert rep2["part"]["source"] == "segmentation"
    assert any("part map outline was not used" in w for w in rep2["warnings"])


# ------------------------------------------------------------------------------------------------ side before hand
def _fake_side(result):
    def fn(image, candidates, mask=None, texts=None):
        assert {c["hand"] for c in candidates} == {"LH", "RH"}
        assert all("pose" in c and "model" in c for c in candidates)
        return dict(result)
    return lambda: fn


def test_unsure_side_never_calls_wrong_hand(brackets, monkeypatch):
    img, lh, rh = brackets["img"], brackets["lh"], brackets["rh"]
    monkeypatch.setattr(cad3d, "_side_and_hand_fn", _fake_side(
        {"side": "B", "hand": "LH", "part_number": "BRK-1", "confident": False, "scores": [], "evidence": ["unsure"]}))
    rep = compare_cad(img, rh, twin=lh, tolerance_mm=2.0, focal=600.0)      # the silhouette alone says LH
    assert not rep["hand"]["wrong_hand"] and not any("Wrong hand" in r for r in rep["reasons"])
    assert rep["warnings"][0].startswith("RH or LH cannot be told from this view (seen from the B side)")
    assert rep["verdict"] == "OK" and rep["hand"]["confident"] is False and rep["hand"]["side"] == "B"
    assert rep["hand"]["found"] == "LH"                                      # the best guess is still shown
    # an outline-only decision is never a confident hand, even when a side module calls it confident (lead
    # decision RUNTIME2: mirror twins have mirror outlines)
    monkeypatch.setattr(cad3d, "_side_and_hand_fn", _fake_side(
        {"side": "A", "hand": "LH", "confident": True, "decided_by": "outline", "scores": [], "evidence": []}))
    rep = compare_cad(img, rh, twin=lh, tolerance_mm=2.0, focal=600.0)
    assert not rep["hand"]["wrong_hand"] and rep["hand"]["confident"] is False
    assert any("cannot be told from the outline alone" in w for w in rep["warnings"])
    # a confident side + structure decision is: Wrong hand
    monkeypatch.setattr(cad3d, "_side_and_hand_fn", _fake_side(
        {"side": "A", "hand": "LH", "confident": True, "decided_by": "structure", "scores": [{"x": np.float64(0.5)}],
         "evidence": ["ribs match LH from the A side"]}))
    rep = compare_cad(img, rh, twin=lh, tolerance_mm=2.0, focal=600.0)
    assert rep["hand"]["wrong_hand"] and rep["verdict"] == "NG" and rep["reasons"][0].startswith("Wrong hand")
    json.dumps(rep, allow_nan=False)                                         # plain JSON (scores sanitised)


def test_text_on_the_part_is_hand_evidence(brackets, monkeypatch):
    img, lh, rh = brackets["img"], brackets["lh"], brackets["rh"]
    monkeypatch.setattr(cad3d, "_side_and_hand_fn", lambda: None)            # without the side module
    pm_rh = {"outline": None, "features": [{"type": "text", "content": "RH MIDNIGHT Prod Date 26241"}]}
    rep = compare_cad(img, rh, twin=lh, partmap=pm_rh, tolerance_mm=2.0, focal=600.0)
    assert not rep["hand"]["wrong_hand"] and rep["hand"]["method"] == "text on the part"
    assert any("reads 'RH'" in e for e in rep["hand"]["evidence"])
    plain = compare_cad(img, rh, twin=lh, tolerance_mm=2.0, focal=600.0)     # without any text: outline only
    assert not plain["hand"]["wrong_hand"] and not any("Wrong hand" in r for r in plain["reasons"])
    assert any("cannot be told from the outline alone" in w for w in plain["warnings"])


def test_hand_hint_words_and_part_numbers(brackets):
    lh, rh = brackets["lh"], brackets["rh"]
    assert hand_hint(["RH MIDNIGHT", "Item # PT01216409-B-002"], rh, lh)["hand"] == "RH"
    assert hand_hint(["lot BRK-1 ok"], rh, lh)["hand"] == "LH"
    assert hand_hint(["BRK-12"], rh, lh) is None                         # another number that starts the same
    assert hand_hint(["RH", "LH"], rh, lh) is None and hand_hint([], rh, lh) is None
    assert hand_hint(["THRESHOLD"], rh, lh) is None                       # 'RH' inside a word does not count


# ------------------------------------------------------------------------------------------------ QA2 #24 / #25
def test_plain_feature_names_and_out_of_view(brackets):
    assert plain_name("mount_hole_5") == "Mounting hole 5" and plain_name("clip_1") == "Clip 1"
    assert plain_name("rib-12") == "Rib 12" and plain_name("datum") == "Datum"
    img, lh = brackets["img"], brackets["lh"]
    rep = compare_cad(img, lh, tolerance_mm=2.0, focal=600.0)
    names = {f["id"]: f["name"] for f in rep["features"]}
    assert names["mount_hole_1"] == "Mounting hole 1" and names["clip_1"] == "Clip 1"
    # features out of view: no position on the picture; the overlay draws nothing for them (no pile at the top-left)
    base = render_overlay(img, rep)
    rep["features"] += [{"id": "mount_hole_9", "name": "Mounting hole 9", "type": "hole", "status": "out of view",
                         "center_px": None, "polygon_px": []},
                        {"id": "clip_7", "name": "Clip 7", "type": "clip site", "status": "not seen",
                         "center_px": [float("nan"), 3.0], "polygon_px": []},
                        {"id": "clip_8", "name": "Clip 8", "type": "clip site", "status": "not seen",
                         "center_px": [-40.0, -12.0], "polygon_px": []}]
    assert np.array_equal(render_overlay(img, rep), base)


def test_long_reason_lists_are_capped():
    assert short_list([f"X{i:02d}" for i in range(1, 32)]) == "X01, X02, X03 and 28 more"
    assert short_list(["A", "B", "C", "D"]) == "A, B, C, D"
    m = synth.transform(4.0, 0.0, False, 0, 0)
    m[:, 2] = np.array([400.0, 300.0]) - m[:, :2] @ np.array([60.0, 40.0])
    img = synth.render(synth.plate(), m, size=SIZE)
    for cx, cy in [(10, 40), (12, 60), (40, 8), (50, 50), (80, 12), (105, 32), (110, 62), (35, 45)]:
        q = m[:, :2] @ np.array([cx, cy], float) + m[:, 2]
        cv2.circle(img, (int(q[0]), int(q[1])), 7, (205, 205, 205), -1, cv2.LINE_AA)
    from clcvision.inspect.drawing.svg import read_svg
    rep = compare(img, read_svg(synth.svg(synth.plate())), px_per_mm=4.0, tolerance_mm=1.0)
    extra = [r for r in rep["reasons"] if "extra (not in the drawing)" in r]
    assert extra and extra[0].endswith("more.") and extra[0].count("X0") == 3, rep["reasons"]


# ------------------------------------------------------------------------------------------------ QA2 #19
@pytest.mark.parametrize("thick", [1, 2, 3, 5])
def test_picture_drawing_holes_measured_at_the_stroke_centre(thick):
    p = synth.plate()
    m = synth.transform(10.0, 0, False, 100, 100)
    img = np.full((1000, 1400), 255, np.uint8)

    def P(q):
        return np.round(q @ m[:, :2].T + m[:, 2]).astype(np.int32).reshape(-1, 1, 2)

    cv2.polylines(img, [P(p["outline"])], True, 0, thick)
    for h in p["holes"]:
        cv2.polylines(img, [P(synth.hole_pts(h))], True, 0, thick)
    md = read_picture(cv2.imencode(".png", img)[1].tobytes(), mm_per_px=0.1)
    holes = sorted(lp["shape"]["diameter"] for lp in md["loops"] if lp["role"] == "hole")
    slots = [lp["shape"] for lp in md["loops"] if lp["role"] == "slot"]
    assert holes == [pytest.approx(6.0, abs=0.08), pytest.approx(10.0, abs=0.08)]   # was 6.17 / 10.17 (+1.7 %)
    assert slots and slots[0]["length"] == pytest.approx(24.0, abs=0.06)
    assert slots[0]["width"] == pytest.approx(8.0, abs=0.06)
    assert md["summary"]["outline_size"] == [pytest.approx(120.0, abs=0.05), pytest.approx(80.0, abs=0.05)]


def test_filled_picture_drawing_sizes():
    p = synth.plate()
    m = synth.transform(10.0, 0, False, 100, 100)
    img = cv2.cvtColor(synth.render(p, m, size=(1400, 1000), bg=255, fg=0, noise=0.0), cv2.COLOR_BGR2GRAY)
    md = read_picture(cv2.imencode(".png", img)[1].tobytes(), mm_per_px=0.1)
    holes = sorted(lp["shape"]["diameter"] for lp in md["loops"] if lp["role"] == "hole")
    assert holes == [pytest.approx(6.0, abs=0.08), pytest.approx(10.0, abs=0.08)]
    assert md["summary"]["outline_size"] == [pytest.approx(120.0, abs=0.08), pytest.approx(80.0, abs=0.08)]


# ------------------------------------------------------------------------------------------------ QA2 #27 / #28
def test_cad_library_import_notices_a_model_already_there(tmp_path, monkeypatch):
    lib = tmp_path / "cadlib"
    lib.mkdir()
    raw, meta = archive("BRK-1", "LH", False)
    (lib / "BRK-1.npz").write_bytes(raw)
    (lib / "BRK-1.json").write_bytes(meta)
    (lib / "cad_feature_sites.json").write_bytes(SITES)
    monkeypatch.setenv("CLCV_CAD_DIR", str(lib))
    ctx = build_fake_context(data_dir=tmp_path / "data")
    client = TestClient(create_app(ctx, version="test"))
    r = client.get("/api/drawings/cad-library", headers=ENG)
    assert r.json()["folder"] == "CAD library" and "cadlib" not in r.text and ":\\\\" not in r.text
    first = client.post("/api/drawings/import-cad", json={"part_number": "BRK-1"}, headers=ENG).json()
    assert not first.get("already")
    again = client.post("/api/drawings/import-cad", json={"part_number": "BRK-1"}, headers=ENG).json()
    assert again["already"] and again["id"] == first["id"] and "already in the drawings as" in again["message"]
    assert len(client.get("/api/drawings", headers=ENG).json()["items"]) == 1
    items = client.get("/api/drawings/cad-library", headers=ENG).json()["items"]
    assert items == [{"part_number": "BRK-1", "in_drawings": first["title"]}]


def test_viewer_script_contract():
    js = (Path(__file__).resolve().parents[1] / "clcvision" / "web" / "static" / "js" / "page-drawings.js").read_text(
        encoding="utf-8")
    assert "\x60" not in js and "/cancel" in js and "Comparing..." in js and "fmtBytes" in js
    assert 'toast("Compared: ' not in js                       # no toast over the Measurements card
    assert "r.folder" not in js and "featName" in js and '" bytes"' in js


# ------------------------------------------------------------------------------------------------ real fascia
@pytest.mark.skipif(not (FASCIA / "PT01356769.npz").is_file(), reason="fascia CAD archives not on this PC")
def test_fascia_rendered_tight_and_loose():
    rh = load_model(FASCIA / "PT01356769.npz", FASCIA / "PT01356769.json")
    v = rh.vertices[:: max(1, len(rh.vertices) // 20000)]
    c = v.mean(axis=0)
    _u, _s, vt = np.linalg.svd(v - c, full_matrices=False)
    rot = vt.copy()
    if np.linalg.det(rot) < 0:
        rot[2] = -rot[2]
    rv = cv2.Rodrigues(rot)[0].ravel()
    span = float(np.ptp((v - c) @ rot[0]))
    t = -rot @ c + np.array([0.0, 0.0, 1400.0 * span / 600.0])
    pose = CameraPose(tuple(float(x) for x in rv), tuple(float(x) for x in t), 1400.0)
    size = (960, 720)
    mask = silhouette_mask(rh, pose, size)
    assert (mask > 0).sum() > 0.05 * size[0] * size[1]
    img = np.full((size[1], size[0], 3), 190, np.uint8)
    img[mask > 0] = 40
    tight, loose = _tight_and_loose(mask)
    a = compare_cad(img, rh, region=tight, tolerance_mm=2.0, focal=1400.0)
    b = compare_cad(img, rh, region=loose, tolerance_mm=2.0, focal=1400.0)
    assert a["verdict"] == b["verdict"] == "OK", (a["reasons"], b["reasons"])
