"""Lane MAP2 (2026-11-25): robust clips, drawing clip sites, 3D hand evidence, smart zoom ("Zoom in and read")."""
from __future__ import annotations

import json
import math
from types import SimpleNamespace
from urllib.parse import quote

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from clcvision.inspect import get_captures, get_jobs
from clcvision.inspect.detect import zoomread
from clcvision.inspect.detect.cadfit import project_sites, twin_pose
from clcvision.inspect.partmap import analyze, clear_surface
from tests.fixtures.inspect import synth


# ------------------------------------------------------------------------------------------------ clips
def _fascia_like(seed=0):
    """A black panel on carpet-like texture: two grey clip towers, glints on its glossy edge, a row of small teeth."""
    rng = np.random.default_rng(seed)
    h, w = 1080, 1920
    carpet = (120 + rng.normal(0, 22, (h, w))).clip(0, 255).astype(np.uint8)
    carpet = cv2.GaussianBlur(carpet, (3, 3), 0)
    img = cv2.cvtColor(carpet, cv2.COLOR_GRAY2BGR)
    part = np.array([[300, 150], [1750, 120], [1800, 950], [260, 980]], np.int32)
    cv2.fillPoly(img, [part], (22, 22, 24))
    img = (img.astype(np.float32) + rng.normal(0, 2, img.shape)).clip(0, 255).astype(np.uint8)
    towers = [(700, 520), (1350, 560)]
    for x, y in towers:                                   # grey towers ~190 x 150 px, a darker slot in each
        cv2.rectangle(img, (x - 95, y - 75), (x + 95, y + 75), (96, 98, 100), -1)
        cv2.rectangle(img, (x - 30, y - 15), (x + 30, y + 15), (60, 60, 62), -1)
    for x, y in [(450, 300), (1000, 260), (1520, 300), (980, 820)]:   # glints: small, saturated, ragged
        for k in range(5):
            cv2.circle(img, (x + 9 * k, y + int(6 * math.sin(k))), 4, (255, 255, 255), -1)
    for i in range(8):                                    # small teeth along the top edge
        cv2.rectangle(img, (520 + 110 * i, 200), (536 + 110 * i, 214), (80, 80, 80), -1)
    return img, part, towers


def test_clip_finder_keeps_the_towers_and_drops_glints_and_teeth():
    img, part, towers = _fascia_like()
    area = (part + np.array([[-60, -60], [60, -60], [60, 60], [-60, 60]])).tolist()
    pm = analyze(img, region=area, options={"read_text": False, "kinds": ["outline", "codes", "labels", "clips"]})
    clips = [f for f in pm["features"] if f["type"] == "clip" and f["subtype"] != "possible"]
    assert len(clips) == 2, [(f["center"], f["subtype"]) for f in clips]
    for x, y in towers:
        assert any(math.hypot(f["center"][0] - x, f["center"][1] - y) < 40 for f in clips)
    assert all(f["details"]["group"] == clips[0]["details"]["group"] for f in clips)
    assert len([f for f in pm["features"] if f["type"] == "clip"]) <= 3


def test_clip_sites_found_missing_and_off_site_clips_demoted():
    img = synth.make_part(0)
    sites = [{"id": "clip_a", "center": list(synth.CLIPS[0]), "radius": 40.0, "visible": True, "in_view": True},
             {"id": "clip_b", "center": list(synth.CLIPS[2]), "radius": 40.0, "visible": True, "in_view": True},
             {"id": "clip_c", "center": [700.0, 760.0], "radius": 40.0, "visible": True, "in_view": True},
             {"id": "clip_d", "center": [900.0, 500.0], "radius": 40.0, "visible": False, "in_view": True}]
    pm = analyze(img, region=synth.region(), options={"read_text": False, "clip_sites": sites})
    status = {s["id"]: s["status"] for s in pm["clip_sites"]}
    assert status == {"clip_a": "found", "clip_b": "found", "clip_c": "missing", "clip_d": "hidden"}
    by_site = {f["details"].get("site"): f for f in pm["features"] if f["type"] == "clip"}
    assert by_site["clip_a"]["subtype"] == "site" and by_site["clip_a"]["confidence"] >= 0.8
    off = [f for f in pm["features"] if f["type"] == "clip" and not f["details"].get("site")]
    assert off and all(f["subtype"] == "possible" for f in off)       # the drawing says where the clips are
    assert "Clip sites of the drawing: 2 found, 1 missing, 1 hidden." in pm["summary"]["text"]


def test_surface_marks_on_holes_clips_and_sites_are_not_defects():
    hole = {"type": "hole", "polygon": [[90, 90], [110, 90], [110, 110], [90, 110]], "center": [100, 100]}
    found = [{"type": "spot", "center": [100, 100]}, {"type": "spot", "center": [300, 300]},
             {"type": "scratch", "center": [500, 500]}]
    out = clear_surface(found, {"holes": [hole]}, [{"id": "s", "center": [505, 497], "radius": 20}])
    assert [d["center"] for d in out] == [[300, 300]]


# ------------------------------------------------------------------------------------------------ 3D hand evidence
class _Tower:
    """A 200 x 100 mm plate (z 0..4) with a 20 mm tower on its +z face; the clip site is the tower's top."""
    def __init__(self):
        xs, ys = np.meshgrid(np.arange(-100, 101, 4.0), np.arange(-50, 51, 4.0))
        plate = [np.c_[xs.ravel(), ys.ravel(), np.full(xs.size, z)] for z in (0.0, 4.0)]
        tx, ty, tz = np.meshgrid(np.arange(30, 51, 2.0), np.arange(-10, 11, 2.0), np.arange(4, 25, 2.0))
        tower = np.c_[tx.ravel(), ty.ravel(), tz.ravel()]
        self.vertices = np.concatenate(plate + [tower])
        self.sites = {"clip_1": (40.0, 0.0, 24.0)}
        self.holes = []


def test_clip_site_faces_the_camera_or_hides_behind_the_panel():
    from clcvision.cad.render import CameraPose
    m = _Tower()
    seen_from_top = CameraPose((math.pi, 0.0, 0.0), (0.0, 0.0, 600.0), 1000.0)     # looks at the tower side
    seen_from_back = CameraPose((0.0, 0.0, 0.0), (0.0, 0.0, 600.0), 1000.0)        # looks at the plain side
    top = project_sites(m, seen_from_top, (1280, 720), 30.0)[0]
    back = project_sites(m, seen_from_back, (1280, 720), 30.0)[0]
    assert top["visible"] and top["in_view"] and not back["visible"] and back["behind_mm"] > 10
    assert abs(top["center"][0] - back["center"][0]) < 10                    # same place (perspective aside)
    twin = twin_pose(seen_from_top, m, 1)               # the other hand's pose with the same outline: flipped over
    flipped = np.asarray(cv2.Rodrigues(np.asarray(twin.rvec, np.float64))[0])
    assert abs(np.linalg.det(flipped) - 1.0) < 1e-6
    v = np.array([40.0, 0.0, 24.0])
    d = np.diag([1.0, -1.0, 1.0])                       # the twin's tower point is the mirror of ours
    z_ours = (seen_from_top.rotation() @ v)[2]
    z_twin = (flipped @ (d @ v))[2]
    assert z_ours < 0 < z_twin                          # ours stands towards the camera, the twin's away from it


# ------------------------------------------------------------------------------------------------ smart zoom
class _Zoom:
    """A PTZ model stand-in: focal length 1000 px x exp(zoom / 8000), zoom 0..16384."""
    def f(self, z):
        return 1000.0 * math.exp(float(z or 0) / 8000.0)

    def ppd(self, z=None):
        return self.f(z) * math.pi / 180.0

    def zrange(self):
        return (0.0, 16384.0)

    def zoom_for_ppd(self, ppd):
        return float(np.clip(8000.0 * math.log(ppd / (1000.0 * math.pi / 180.0)), 0.0, 16384.0))


def test_zoom_need_plan_advice_and_merge():
    pm = {"features": [
        {"id": "F001", "type": "code", "subtype": "unread", "content": None, "size_px": [40.0, 40.0],
         "center": [500, 300], "polygon": [[480, 280], [520, 280], [520, 320], [480, 320]], "details": {},
         "confidence": 0.4},
        {"id": "F002", "type": "label", "subtype": "white", "content": None, "size_px": [120.0, 60.0],
         "center": [800, 300], "polygon": [[740, 270], [860, 270], [860, 330], [740, 330]], "details": {},
         "confidence": 0.8},
        {"id": "F003", "type": "text", "subtype": "printed", "content": None, "size_px": [60.0, 7.0],
         "center": [800, 300], "polygon": [[770, 296], [830, 296], [830, 304], [770, 304]],
         "details": {"char_px": 7.0, "read": False}, "confidence": 0.45}],
        "summary": {"codes": [], "texts": []}}
    need = zoomread.feature_need(pm, pm["features"][0])
    assert need["kind"] == "code" and need["now_px"] == 2.0 and need["factor"] == 2.0 and not need["readable_now"]
    lab = zoomread.feature_need(pm, pm["features"][1])
    # lane LABEL: label.read needs 18 px letters (live close-ups 2026-11-28): 7 px letters -> 2.57x
    assert lab["kind"] == "text" and lab["now_px"] == 7.0 and lab["factor"] == 2.57
    plan = zoomread.plan_ptz_zoom(_Zoom(), 0.0, need["factor"], 40.0, 1920)
    assert plan["enough"] and 2.0 <= plan["factor"] <= 2.4 and plan["limited_by"] is None
    far = zoomread.plan_ptz_zoom(_Zoom(), 0.0, 30.0, 40.0, 1920)
    assert not far["enough"] and far["limited_by"] == "zoom range" and far["zoom"] == 16384.0
    big = zoomread.plan_ptz_zoom(_Zoom(), 0.0, 4.0, 600.0, 1920)
    assert big["limited_by"] == "fit" and big["factor"] < 4.0
    adv = zoomread.fixed_advice(lab)
    assert "2.6x closer" in adv and "12 mm -> 31 mm" in adv
    reading = {"codes": [{"content": "PT01356769|7", "format": "DataMatrix", "module_px": 4.6}], "texts": [],
               "part_numbers": ["PT01356769"], "read": True, "text": "PT01356769|7"}
    zoomread.merge_reading(pm, "F001", reading, {"capture_id": "c2", "factor": 2.2, "zoom": 6300})
    f = pm["features"][0]
    assert f["content"] == "PT01356769|7" and f["details"]["zoom_read"]["capture_id"] == "c2"
    assert pm["summary"]["codes"] == ["PT01356769|7"] and pm["summary"]["part_numbers"] == ["PT01356769"]
    assert "Zoomed in on F001: read 'PT01356769|7'." in pm["summary"]["zoom_reads"]


SER = "PTZSIM-01"


@pytest.fixture()
def ptz_env(tmp_path, monkeypatch):
    from clcvision.acquisition.registry import DriverRegistry
    from clcvision.acquisition.replay import SyntheticDriver
    from clcvision.fleet import FleetServiceImpl
    from clcvision.ptz.sim import PtzSimDriver, SimOptics
    from clcvision.web.app import create_app
    from clcvision.web.fakes import STATION, build_fake_context
    monkeypatch.setenv("CLCV_DEV_CAMERAS", "1")
    settings = SimpleNamespace(data_dir=tmp_path / "fleet", station_id=STATION, allow_weak_production=False)
    drv = PtzSimDriver(time_scale=25, width=640, height=360, fps=60, optics=SimOptics(width=640, height=360))
    reg = DriverRegistry(settings, drivers=[drv, SyntheticDriver()])
    ctx = build_fake_context(data_dir=tmp_path / "app")
    fleet = FleetServiceImpl(settings, reg, audit=ctx.audit)
    ctx.fleet = fleet
    fleet.discover()
    client = TestClient(create_app(ctx, version="test"))
    client.cookies.set("clcv_user", quote("Technician|technician", safe=""))
    yield SimpleNamespace(ctx=ctx, client=client)
    fleet.close_all()


def _wait(ctx, job_id):
    job = get_jobs(ctx).get(job_id)
    for _ in range(600):
        if job.view()["state"] in ("done", "error", "cancelled"):
            break
        import time
        time.sleep(0.05)
    return job.view()


def _fake_partmap(store, cid, w, h):
    pm = {"version": 1, "capture": cid, "region": None, "px_per_mm": None, "image_size": [w, h], "outline": None,
          "identify": None, "timings_ms": {}, "options": {"kinds": ["codes", "labels", "text"]},
          "features": [{"id": "F001", "type": "label", "subtype": "white", "content": None, "center": [w / 2, h / 2],
                        "polygon": [[w / 2 - 20, h / 2 - 10], [w / 2 + 20, h / 2 - 10], [w / 2 + 20, h / 2 + 10],
                                    [w / 2 - 20, h / 2 + 10]], "size_px": [40.0, 20.0], "angle": 0.0,
                        "confidence": 0.8, "details": {"text_note": "Text found, not read (too small)."}}],
          "summary": {"text": "Part, 1 label.", "codes": [], "texts": []}}
    store.save_json(cid, "partmap", pm)


def test_zoom_read_on_a_fixed_camera_says_how_much_closer(ptz_env):
    store = get_captures(ptz_env.ctx)
    img = np.full((360, 640, 3), 90, np.uint8)
    meta = store.create(img, kind="upload", user="t", title="fixed")
    _fake_partmap(store, meta["id"], 640, 360)
    r = ptz_env.client.post("/api/inspect/zoom-read", json={"capture_id": meta["id"], "feature_id": "F001"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ptz"] is False and body["job_id"] is None and "closer" in body["advice"]
    assert body["need"]["factor"] > 1.0
    r = ptz_env.client.post("/api/inspect/zoom-read", json={"capture_id": meta["id"], "feature_id": "F999"})
    assert r.status_code == 404


def test_zoom_read_on_the_ptz_simulator_aims_zooms_and_merges(ptz_env):
    c = ptz_env.client
    shot = c.post(f"/api/ptz/{SER}/capture", json={"title": "overview"})
    assert shot.status_code == 200, shot.text
    cid = shot.json()["id"]
    store = get_captures(ptz_env.ctx)
    _fake_partmap(store, cid, 640, 360)
    dry = c.post("/api/inspect/zoom-read", json={"capture_id": cid, "feature_id": "F001", "dry_run": True}).json()
    assert dry["ptz"] is True and dry["job_id"] is None and dry["plan"]["zoom"] > 0
    r = c.post("/api/inspect/zoom-read", json={"capture_id": cid, "feature_id": "F001"})
    assert r.status_code == 200, r.text
    view = _wait(ptz_env.ctx, r.json()["job_id"])
    assert view["state"] == "done", view
    res = view["result"]
    close = store.meta(res["closeup_id"])
    assert close["parent"] == cid and close["extra"]["ptz_pose"]["zoom"] == pytest.approx(dry["plan"]["zoom"], abs=200)
    pm = store.load_json(cid, "partmap")
    z = pm["features"][0]["details"]["zoom_read"]
    assert z["capture_id"] == res["closeup_id"] and "reading" in z
    assert pm["summary"]["zoom_reads"] and "Zoomed in on F001" in pm["summary"]["text"]
    assert json.dumps(pm)                                # still plain JSON


def test_zoom_read_on_a_ptz_mosaic_aims_through_its_map(ptz_env):
    """Live HD Camera (lane LIVE1): Zoom in and read on a deep-inspect mosaic answered 'This camera cannot zoom'
    because a mosaic has no single pose; its ptz_map aims and its zoom is the tiles' zoom."""
    from clcvision.ptz.geometry import Grid
    from clcvision.ptz.service import get_ptz
    from clcvision.ptz.panorama import ptz_map_for
    c = ptz_env.client
    shot = c.post(f"/api/ptz/{SER}/capture", json={"title": "overview"})
    assert shot.status_code == 200, shot.text
    store = get_captures(ptz_env.ctx)
    model = get_ptz(ptz_env.ctx).model(SER)
    z = 2000.0
    g = Grid(-8.0, 4.0, float(model.ppd(z)), 640, 360)
    img = store.image(shot.json()["id"])
    meta = store.create(img, kind="mosaic", user="t", title="mosaic", source={"camera": SER, "kind": "mosaic"},
                        extra={"ptz_map": ptz_map_for(g, model, z, SER, "mosaic"), "zoom": z})
    _fake_partmap(store, meta["id"], 640, 360)
    dry = c.post("/api/inspect/zoom-read", json={"capture_id": meta["id"], "feature_id": "F001", "dry_run": True})
    assert dry.status_code == 200, dry.text
    body = dry.json()
    assert body["ptz"] is True and body["plan"]["zoom"] > z, body       # zooms in from the mosaic's own zoom
    r = c.post("/api/inspect/zoom-read", json={"capture_id": meta["id"], "feature_id": "F001"})
    view = _wait(ptz_env.ctx, r.json()["job_id"])
    assert view["state"] == "done", view
    assert store.meta(view["result"]["closeup_id"])["parent"] == meta["id"]


# ------------------------------------------------------------------------------------------------ QA2 / PTZREAL findings
def test_hand_words_and_dark_warm_black():
    from clcvision.inspect.detect.base import colour_word
    from clcvision.inspect.detect.cadfit import hand_word
    assert hand_word("RH MIDNIGHT 1AW Item # PT01216409-B-002") == "RH"
    assert hand_word("LEFT HAND fascia") == "LH" and hand_word("RH / LH kit") is None and hand_word("ARCH") is None
    assert colour_word((24.3, 10.0, 0.0)) == "black"           # black plastic under warm light (was 'red')
    assert colour_word((40.0, 50.0, 10.0)) == "red"


def test_mirror_pair_close_scores_say_the_hand_is_not_told(tmp_path):
    from clcvision.cad.model import CadLibrary
    from clcvision.inspect.identify import cad_entries, identify
    from tests.test_inspect_map import _plate_model
    _plate_model(tmp_path, "PT01356769", "RH", synth.PART)
    _plate_model(tmp_path, "PT01356768", "LH", synth.PART * np.array([-1, 1]))
    lib = CadLibrary(tmp_path)
    img = synth.make_part(6, code="")
    pm = analyze(img, region=synth.region(), options={"read_text": False})
    res = identify(pm, cad_entries(lib), cad=lib)
    a, b = res["candidates"][0], res["candidates"][1]
    if abs(a["score"] - b["score"]) < 0.1:
        assert res["hand_undecided"] and "the hand cannot be told" in res["message"]
        assert "probably" not in res["message"]
    pm["summary"]["texts"] = ["RH 1AW MIDNIGHT"]                  # the label names the hand
    res = identify(pm, cad_entries(lib), cad=lib)
    assert res["candidates"][0]["hand"] == "RH" and any("The label says RH" in e for e in res["candidates"][0]["evidence"])
    assert not res["hand_undecided"]


def test_label_code_is_read_from_a_full_resolution_crop_on_a_big_picture():
    """A 4-module-px Data Matrix on a label in a 9 MP picture: the picture-wide search runs at 6 MP (too coarse for
    it), the label crop reads it at full resolution."""
    rng = np.random.default_rng(3)
    h, w = 2600, 3600
    img = (40 + rng.normal(0, 3, (h, w, 3))).clip(0, 255).astype(np.uint8)
    cv2.rectangle(img, (1500, 1100), (2100, 1500), (235, 236, 236), -1)
    code = synth.code_image("26241A63034581AW000039", "DataMatrix", scale=3)
    ch, cw = code.shape
    img[1200:1200 + ch, 1900 - cw:1900] = np.where(code[..., None] < 128, 20, 235).astype(np.uint8)
    area = [[1000, 700], [2600, 700], [2600, 1900], [1000, 1900]]
    pm = analyze(img, region=area, options={"read_text": False, "kinds": ["codes", "labels"]})
    codes = [f for f in pm["features"] if f["type"] == "code" and f["content"]]
    assert [c["content"] for c in codes] == ["26241A63034581AW000039"]


def test_loose_rectangle_round_the_fascia_still_gives_an_outline():
    path = (__import__("pathlib").Path(r"C:\Users\W4-E9\.openclaw\workspace\research\machine-vision\keyence-2026-11-25")
            / "drawings" / "neo-quarter-fascia" / "reference_view" / "reference.jpg")
    if not path.exists():
        pytest.skip("the fascia reference photo is not on this machine")
    img = cv2.imread(str(path))
    pm = analyze(img, region=[[400, 150], [1350, 150], [1350, 960], [400, 960]], options={"read_text": False})
    assert pm["outline"] is not None                               # QA2: was "97 % of the region" -> no outline
    xs = [p[0] for p in pm["outline"]]
    assert min(xs) < 560 and max(xs) > 1150
