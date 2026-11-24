"""Night 2 lane SETUP (2026-11-23): fixed-camera quick setup for the RH arch liner - readability check, the arch
liner recipe (clcvision.setup) and the quick-setup API (web/routes/quick_setup.py).

The scenes are built here: a dark (Midnight) or light (Glacier White) part on a wood-grain background, with the real
Data Matrix label and CLC date sticker cut out of zoom-14000 close-ups (tests/fixtures/night2_setup, 0.6 scale) pasted at
a chosen Data Matrix module size, and two spring clips. OCR checks skip without Tesseract. The lane folder's 4K
synthetic pictures (see its make_synthetic.py) are used when present.
"""
from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from clcvision.engine import execute
from clcvision.model.status import TotalStatus
from clcvision.setup import arch_liner as A
from clcvision.setup import readability as R
from clcvision.tools import text as T
from clcvision.web.app import create_app
from clcvision.web.fakes import build_fake_context

DATA = Path(__file__).parent / "fixtures" / "night2_setup"
LANE = Path(r"C:\Users\W4-E9\.openclaw\workspace\research\machine-vision\night2-2026-11-23\lane-setup\data\synthetic")
OCR = T.find_tesseract() is not None
needs_ocr = pytest.mark.skipif(not OCR, reason="Tesseract OCR not installed")
ASSET_MODULE = {"label_1aw.png": 7.19 * 0.6, "label_2aw.png": 7.02 * 0.6}
TEXT_1AW = "26241A63034581AW000039"
TEXT_2AW = "26233A63034582AW000050"
REGION = {"x": 250, "y": 150, "w": 1300, "h": 1050}
CLIPS = [(1430.0, 300.0), (1430.0, 560.0)]
DARK, LIGHT = (40, 34, 46), (196, 198, 202)


def _asset(name: str) -> tuple[np.ndarray, np.ndarray]:
    img = cv2.imread(str(DATA / name), cv2.IMREAD_UNCHANGED)
    assert img is not None and img.shape[2] == 4, name
    return img[:, :, :3], img[:, :, 3].astype(np.float32) / 255.0


def _paste(scene: np.ndarray, name: str, factor: float, centre: tuple[float, float]) -> None:
    crop, alpha = _asset(name)
    small = cv2.resize(crop, None, fx=factor, fy=factor, interpolation=cv2.INTER_AREA)
    a = cv2.resize(alpha, (small.shape[1], small.shape[0]), interpolation=cv2.INTER_AREA)
    a = cv2.GaussianBlur(a, (0, 0), 0.8)[:, :, None]
    h, w = small.shape[:2]
    x0, y0 = int(round(centre[0] - w / 2)), int(round(centre[1] - h / 2))
    view = scene[y0:y0 + h, x0:x0 + w].astype(np.float32)
    scene[y0:y0 + h, x0:x0 + w] = np.clip(view * (1 - a) + small * a, 0, 255).astype(np.uint8)


def scene(module_px: float = 4.0, *, white: bool = False, sticker: bool = True, sticker_shift=(0, 0),
          clips=(True, True), seed: int = 1, shift=(0, 0)) -> np.ndarray:
    """A 1800 x 1300 picture of an arch liner in its holder seen by a fixed camera."""
    rng = np.random.default_rng(seed)
    h, w = 1300, 1800
    yy, xx = np.mgrid[0:h, 0:w]
    grain = 12 * np.sin(yy / 7.0 + 3 * np.sin(xx / 150.0)) + rng.normal(0, 4, (h, w))
    img = np.dstack([60 + grain, 95 + grain, 140 + grain]).clip(0, 255).astype(np.uint8)
    sx, sy = shift
    part = np.array([(300, 200), (1500, 200), (1500, 640), (900, 640), (900, 1150), (300, 1150)]) + [sx, sy]
    colour = LIGHT if white else DARK
    cv2.fillPoly(img, [part.astype(np.int32)], colour)
    rib = tuple(int(c * 1.25 if not white else c * 0.9) for c in colour)
    for x in range(380, 860, 120):
        cv2.line(img, (x + sx, 260 + sy), (x + sx, 1090 + sy), rib, 6)
    for cx, cy in ((1000, 300), (1150, 300), (1300, 300), (420, 1060)):
        cv2.circle(img, (cx + sx, cy + sy), 22, (60, 95, 140), -1)
    noise = rng.normal(0, 2.0, img.shape)
    img = np.clip(img.astype(np.float32) + noise, 0, 255).astype(np.uint8)
    label = "label_2aw.png" if white else "label_1aw.png"
    f = module_px / ASSET_MODULE[label]
    _paste(img, label, f, (620 + sx, 900 + sy))
    if sticker:
        _paste(img, "sticker_1aw.png", f / 0.6 * 0.6, (1220 + sx + sticker_shift[0], 430 + sy + sticker_shift[1]))
    for (cx, cy), fitted in zip(CLIPS, clips):
        cx, cy = int(cx + sx), int(cy + sy)
        if fitted:
            cv2.rectangle(img, (cx - 30, cy - 22), (cx + 30, cy + 22), (176, 178, 182), -1)
            cv2.ellipse(img, (cx + 4, cy), (12, 12), 0, -90, 90, (70, 70, 74), -1)
            cv2.rectangle(img, (cx - 14, cy - 12), (cx + 4, cy + 12), (70, 70, 74), -1)
        else:
            cv2.rectangle(img, (cx - 30, cy - 22), (cx + 30, cy + 22), tuple(int(c * 0.8) for c in colour), -1)
    return img


def _png(img: np.ndarray) -> bytes:
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return buf.tobytes()


# ---------------------------------------------------------------------------------------------------- readability
def test_readability_verdicts_follow_the_code_module_size():
    good = R.check(scene(4.0), REGION)
    assert good["code"]["read"] and good["code"]["text"] == TEXT_1AW
    assert good["code"]["verdict"] == "good" and 3.6 <= good["code"]["module_px"] <= 4.4
    assert good["sticker"]["verdict"] in ("good", "marginal") and good["sticker"]["print_px"] >= 12
    assert good["focus"]["verdict"] in ("sharp", "soft") and good["exposure"]["verdict"] == "ok"
    assert good["can_work"] and good["code"]["message"].startswith("Code: ")

    marginal = R.check(scene(2.5), REGION)
    assert marginal["code"]["verdict"] == "marginal" and 2.0 <= marginal["code"]["module_px"] < 3.0

    small = R.check(scene(1.0), REGION)
    assert small["code"]["verdict"] == "too_small" and small["code"]["estimated"] and not small["code"]["read"]
    assert "Move the camera closer or use a higher-resolution camera" in small["code"]["message"]
    assert small["sticker"]["verdict"] in ("too_small", "not_found") and not small["can_work"]
    assert small["overall"] == "poor"


def test_readability_thresholds_and_exposure_words():
    assert (R.DM_GOOD, R.DM_MARGINAL, R.PRINT_GOOD, R.PRINT_MARGINAL) == (3.0, 2.0, 15.0, 9.0)
    assert R._verdict(3.0, 3, 2) == "good" and R._verdict(2.4, 3, 2) == "marginal" and R._verdict(1.9, 3, 2) == "too_small"
    bright = cv2.convertScaleAbs(scene(4.0), alpha=2.6, beta=40)
    ex = R.check(bright, REGION)["exposure"]
    assert ex["verdict"] == "too_bright" and "Lower the exposure" in ex["message"]
    dark = (scene(4.0) * 0.25).astype(np.uint8)
    assert R.check(dark, REGION)["exposure"]["verdict"] == "too_dark"
    blurred = cv2.GaussianBlur(scene(4.0), (0, 0), 3.0)
    assert R.check(blurred, REGION)["focus"]["verdict"] in ("soft", "blurred")
    with pytest.raises(ValueError):
        R.region_box({"x": 0, "y": 0, "w": 10, "h": 10}, (100, 100))


# ---------------------------------------------------------------------------------------------------- recipe
@pytest.fixture(scope="module")
def black():
    masters = [scene(4.0, seed=1), scene(4.0, seed=2, shift=(2, 1))]
    clips = [{"x": x, "y": y, "w": 64, "h": 48} for x, y in CLIPS]
    program, report = A.propose(masters, region=REGION, clips=clips, number=77)
    return masters, program, report


def test_recipe_builds_a_complete_fixed_camera_program(black):
    masters, program, report = black
    ids = [t.id for t in program.tools]
    for tid in ("image_quality", "locator", "dm_find", "dm_code", "part_colour", "sticker_date", "clip_1", "clip_2",
                "clip_tpl_1", "clip_tpl_2"):
        assert tid in ids, tid
    assert [c.role for c in program.cameras] == ["main"] and program.cameras[0].aim is None
    assert program.cameras[0].features == {} and all(t.camera_role == "main" for t in program.tools)
    facts = report["facts"]
    assert facts["dm_text"] == TEXT_1AW and facts["paint_code"] == "1AW" and facts["paint"] == "Midnight"
    dm = program.tool("dm_code")
    assert dm.params["expected_regex"] == r"\d{5}[A-Z]6303458" + "1AW" + r"\d{6}"
    assert dm.params["upscale_3x"] is True and dm.params["search"] == "anywhere" and dm.fixture == "dm_find"
    assert program.tool("dm_find").params["kinds"] == "labels" and program.tool("dm_find").fixture == "locator"
    paint = program.tool("part_colour")
    assert paint.params["expected"] == "Midnight" and paint.params["label_tool"] == "dm_code"
    assert "Midnight" in (program.resources.get("paints") or {}).get("entries", {}) or program.resources.get("paints")
    st = program.tool("sticker_date")
    assert st.params["search"] == "labels" and st.params["confirm"] == 2 and st.params["date_max_future_days"] == 1.0
    assert st.params["all_labels_read"] is True and st.params["pattern"] == "date"
    assert facts["sticker_mode"] in ("finder", "fixed_area")
    if facts["sticker_mode"] == "finder":
        assert st.fixture == "sticker_find" and program.tool("sticker_find").params["exclude_tools"] == ["dm_find"]
    else:
        assert st.fixture == "locator" and program.tool("sticker_find") is None
    for i in (1, 2):
        assert program.tool(f"clip_{i}").params["model"] == "clip_tpl_1, clip_tpl_2"
        assert program.tool(f"clip_tpl_{i}").enabled is False
        assert f"clip_tpl_{i}" in program.resources["templates"]
    assert "locator" in program.resources["templates"]
    loc = program.tool("locator")
    assert {"score", "x_px", "y_px", "angle_deg"} <= set(loc.limits)
    assert report["readability"][0]["code"]["verdict"] == "good"


def test_recipe_masters_pass_and_bad_parts_fail(black):
    masters, program, report = black
    by = {t["id"]: t for t in report["tools"]}
    for tid in ("image_quality", "locator", "dm_find", "dm_code", "part_colour", "clip_1", "clip_2"):
        assert by[tid]["ok"] == 2, (tid, by[tid])
    assert by["dm_code"]["values"]["text"] == TEXT_1AW
    if OCR:
        assert by["sticker_date"]["ok"] == 2, by["sticker_date"]
        assert report["all_ok"] and all(m["ok"] for m in report["masters"])
    missing = A.run_image(program, scene(4.0, seed=5, clips=(True, False)))
    assert not missing["ok"] and any(t["id"] == "clip_2" and t["status"] == "NG" for t in missing["tools"])
    if OCR:
        no_sticker = A.run_image(program, scene(4.0, seed=6, sticker=False))
        assert not no_sticker["ok"] and no_sticker["first_fail"]["id"] in ("sticker_find", "sticker_date")
        moved = A.run_image(program, scene(4.0, seed=7, sticker_shift=(-40, 30)))
        assert moved["ok"], moved["first_fail"]


def test_wrong_paint_label_and_paint_choice(black):
    masters, program, report = black
    white = scene(4.0, white=True, seed=3)
    res = A.run_image(program, white)
    assert not res["ok"]
    assert A.normalise_paint("white") == "2AW" and A.normalise_paint("Midnight") == "1AW" and A.normalise_paint("auto") is None
    with pytest.raises(A.RecipeError):
        A.normalise_paint("purple")
    assert A.paint_code_of(TEXT_2AW) == "2AW" and A.paint_code_of("garbage") is None
    assert A.dm_regex(None) == r"\d{5}[A-Z]6303458(?:1AW|2AW)\d{6}"


def test_white_part_uses_labels_mode_without_paper_only():
    masters = [scene(4.0, white=True, seed=11), scene(4.0, white=True, seed=12)]
    program, report = A.propose(masters, region=REGION, paint="auto")
    facts = report["facts"]
    assert facts["paint_code"] == "2AW" and facts["paint"] == "Glacier White" and facts["dark_part"] is False
    assert program.tool("dm_code").params["expected_regex"] == r"\d{5}[A-Z]6303458" + "2AW" + r"\d{6}"
    assert program.tool("part_colour").params["expected"] == "Glacier White"
    st = program.tool("sticker_date")
    assert program.tool("sticker_find") is None and st.fixture == "locator"
    assert st.params["search"] == "labels" and st.params["paper_only"] is False and st.params["all_labels_read"] is False
    assert st.params["confirm"] == 2 and st.params["date_max_future_days"] == 1.0
    by = {t["id"]: t for t in report["tools"]}
    assert by["dm_code"]["ok"] == 2 and by["part_colour"]["ok"] == 2 and by["locator"]["ok"] == 2
    assert not [t for t in program.tools if t.id.startswith("clip")]


def test_quick_fixes_move_a_box_and_change_limits(black):
    masters, program, report = black
    boxes = A.rois_on_image(program, masters[0])
    old = boxes["part_colour"]
    new_box = {"x": old["x"] + 40, "y": old["y"] + 20, "w": old["w"] * 1.2, "h": old["h"]}
    moved = A.set_roi(program, "part_colour", new_box, masters[0])
    got = A.rois_on_image(moved, masters[0])["part_colour"]
    for k in ("x", "y", "w", "h"):
        assert abs(got[k] - new_box[k]) < 2.0, (k, got, new_box)
    resized = A.set_roi(program, "dm_code", {"x": 0, "y": 0, "w": 500, "h": 300}, masters[0])
    assert resized.tool("dm_code").roi.cx == 0 and resized.tool("dm_code").roi.w == 500
    limited = A.set_limits(program, "clip_1", {"count": {"lo": 1, "hi": 1}})
    assert limited.tool("clip_1").limits["count"].hi == 1.0
    with pytest.raises(A.RecipeError):
        A.set_limits(program, "clip_1", {"count": {"lo": 3, "hi": 1}})
    with pytest.raises(A.RecipeError):
        A.set_roi(program, "nope", new_box, masters[0])
    assert A.overlay_jpeg(program, masters[0], max_w=800)[:2] == b"\xff\xd8"


def test_recipe_refuses_bad_input():
    with pytest.raises(A.RecipeError):
        A.propose([])
    img = scene(4.0)
    with pytest.raises(A.RecipeError):
        A.propose([img, img[:-10]])
    with pytest.raises(A.RecipeError):
        A.propose([img], region={"x": 0, "y": 0, "w": 5, "h": 5})
    with pytest.raises(A.RecipeError):
        A.clean_clips([{"x": 5, "y": 5}], (100, 100, 900, 900), img.shape)


# ---------------------------------------------------------------------------------------------------- lane pictures
@pytest.mark.skipif(not (LANE / "black_master_1.png").exists(), reason="lane SETUP synthetic pictures not present")
def test_lane_synthetic_4k_and_plain_1080p():
    m = cv2.imread(str(LANE / "black_master_1.png"))
    r4k = R.check(m, {"x": 800, "y": 450, "w": 2000, "h": 1500})
    assert r4k["code"]["read"] and r4k["code"]["text"] == TEXT_1AW and 2.7 <= r4k["code"]["module_px"] <= 3.3
    assert r4k["sticker"]["verdict"] == "marginal" and r4k["can_work"]
    hd = R.check(cv2.imread(str(LANE / "black_1080_overview.png")))
    assert hd["code"]["verdict"] == "too_small" and "Move the camera closer" in hd["code"]["message"]
    assert hd["sticker"]["verdict"] == "too_small" and not hd["can_work"]


# ---------------------------------------------------------------------------------------------------- API
def _client(ctx, role="engineer", name="e.ng"):
    client = TestClient(create_app(ctx, version="test"))
    client.cookies.set("clcv_user", quote(f"{name}|{role}", safe=""))
    return client


@pytest.fixture(scope="module")
def api(tmp_path_factory):
    ctx = build_fake_context(data_dir=tmp_path_factory.mktemp("quick-setup"))
    ids = {}
    for key, img in (("m1", scene(4.0, seed=21)), ("m2", scene(4.0, seed=22, shift=(1, 2))),
                     ("ng", scene(4.0, seed=23, clips=(False, True))), ("hd", cv2.resize(scene(4.0), (900, 650)))):
        ids[key] = ctx.library.add(_png(img), f"{key}.png", "quick-setup-test", "ok", "e.ng")["id"]
    client = _client(ctx)
    r = client.post("/api/quick-setup", json={"image_ids": [ids["m1"], ids["m2"]], "region": REGION, "paint": "auto",
                                              "clips": [{"x": x, "y": y, "w": 64, "h": 48} for x, y in CLIPS]})
    assert r.status_code == 200, r.text
    return ctx, client, ids, r.json()


def test_api_readability_in_plain_words(api):
    ctx, client, ids, _ = api
    r = client.post("/api/quick-setup/readability", json={"image_ids": [ids["m1"], ids["hd"]], "region": None})
    assert r.status_code == 200, r.text
    a, b = r.json()["items"]
    assert a["image_id"] == ids["m1"] and a["code"]["verdict"] == "good" and a["code"]["message"]
    assert b["code"]["verdict"] in ("marginal", "too_small")
    for key in ("code", "sticker", "focus", "exposure"):
        assert isinstance(a[key]["message"], str) and a[key]["message"]


def test_api_session_test_fix_and_save(api):
    ctx, client, ids, d = api
    sid = d["setup_id"]
    assert len(sid) == 12 and d["report"]["facts"]["paint"] == "Midnight"
    assert {"locator", "dm_code", "part_colour", "clip_1"} <= set(d["boxes"])
    assert [t["id"] for t in d["program"]["tools"] if t["id"].startswith("clip_tpl")] == []
    again = client.get(f"/api/quick-setup/{sid}").json()
    assert again["setup_id"] == sid and again["image_ids"] == [ids["m1"], ids["m2"]]
    r = client.post(f"/api/quick-setup/{sid}/test", json={"image_ids": [ids["ng"], ids["hd"]]})
    assert r.status_code == 200, r.text
    res = {x["image_id"]: x for x in r.json()["results"]}
    assert res[ids["m1"]]["master"] and not res[ids["ng"]]["master"]
    assert not res[ids["ng"]]["ok"] and res[ids["ng"]]["first_fail"]["id"] == "clip_1"
    assert res[ids["hd"]]["total"] == "NOT_EVALUATED" and "another camera" in res[ids["hd"]]["first_fail"]["message"]
    if OCR:
        assert res[ids["m1"]]["ok"] and res[ids["m2"]]["ok"]
    v = client.get(f"/api/quick-setup/{sid}/view/{ids['m1']}.jpg?w=640")
    assert v.status_code == 200 and v.headers["content-type"] == "image/jpeg" and v.content[:2] == b"\xff\xd8"
    box = d["boxes"]["part_colour"]
    r = client.post(f"/api/quick-setup/{sid}/tool/part_colour",
                    json={"roi": {"x": box["x"] + 20, "y": box["y"], "w": box["w"], "h": box["h"]}})
    assert r.status_code == 200, r.text
    assert abs(r.json()["boxes"]["part_colour"]["x"] - (box["x"] + 20)) < 2
    bad = client.post(f"/api/quick-setup/{sid}/tool/clip_1", json={"limits": {"count": {"lo": 3, "hi": 1}}})
    assert bad.status_code in (400, 409) and "low limit" in bad.text
    off = client.post(f"/api/quick-setup/{sid}/tool/clip_2", json={"enabled": False}).json()
    assert next(t for t in off["program"]["tools"] if t["id"] == "clip_2")["enabled"] is False
    client.post(f"/api/quick-setup/{sid}/tool/clip_2", json={"enabled": True})
    assert client.post(f"/api/quick-setup/{sid}/tool/clip_tpl_1", json={"enabled": False}).status_code == 404
    r = client.post(f"/api/quick-setup/{sid}/save", json={"number": 321, "name": "RH arch liner Midnight test",
                                                         "trial": True})
    assert r.status_code == 200, r.text
    saved = r.json()["saved"]
    assert saved["number"] == 321 and saved["revision"] >= 1 and r.json()["run_url"] == "/run"
    stored = ctx.programs.get(321, saved["revision"])
    assert stored.state == "draft" and stored.tool("dm_code").params["expected_regex"].endswith(r"1AW\d{6}")
    assert stored.cameras[0].aim is None
    assert isinstance(saved["trial"]["set"], bool)
    again = client.post(f"/api/quick-setup/{sid}/save", json={"number": 321, "trial": False})
    assert again.status_code == 200 and again.json()["saved"]["number"] == 321


def test_api_refusals(api):
    ctx, client, ids, d = api
    assert client.post("/api/quick-setup", json={"image_ids": []}).status_code in (400, 409)
    r = client.post("/api/quick-setup", json={"image_ids": [ids["m1"]], "paint": "purple"})
    assert r.status_code in (400, 409) and "unknown paint" in r.text
    assert client.get("/api/quick-setup/zzzzzzzzzzzz").status_code == 404
    assert client.get("/api/quick-setup/0123456789ab").status_code == 404
    tech = _client(ctx, role="technician", name="t.ech")
    denied = tech.post("/api/quick-setup/readability", json={"image_ids": [ids["m1"]]})
    assert denied.status_code in (403, 409) and "forbidden" in denied.text
    taken = min(p.number for p in ctx.programs.list())
    other = client.post(f"/api/quick-setup/{d['setup_id']}/save", json={"number": taken, "trial": False})
    assert other.status_code in (400, 409) and "already exists" in other.text
