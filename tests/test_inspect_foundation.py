"""Inspect workspace foundation (2026-11-25): capture store, background jobs and their routes."""
from __future__ import annotations

import threading
import time

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from clcvision.inspect import CaptureError, CaptureNotFound, CaptureStore, JobManager, get_captures, get_jobs
from clcvision.runtime.services import ServiceError
from clcvision.web.app import create_app
from clcvision.web.fakes import build_fake_context

TECH = {"Cookie": "clcv_user=Tina%7Ctechnician"}
ENG = {"Cookie": "clcv_user=Eve%7Cengineer"}
OPS = {"Cookie": "clcv_user=Op%7Coperator"}


def pic(h=120, w=200, c=3, dtype=np.uint8):
    rng = np.random.default_rng(1)
    hi = 255 if dtype == np.uint8 else 65535
    shape = (h, w, c) if c else (h, w)
    return rng.integers(0, hi, shape, dtype=dtype)


# ------------------------------------------------------------------------------------------------ store
def test_capture_store_round_trip(tmp_path):
    s = CaptureStore(tmp_path)
    img = pic()
    m = s.create(img, kind="frame", user="eve", source={"camera": "C1"}, title="first", px_per_mm=4.5)
    assert m["width"] == 200 and m["height"] == 120 and m["channels"] == 3 and m["px_per_mm"] == 4.5
    assert np.array_equal(s.image(m["id"]), img) and s.meta(m["id"])["source"] == {"camera": "C1"}
    s._images.clear()                                               # from disk too
    assert np.array_equal(s.image(m["id"]), img)
    jpg = cv2.imdecode(np.frombuffer(s.preview_jpeg(m["id"], 64), np.uint8), cv2.IMREAD_COLOR)
    assert max(jpg.shape[:2]) == 64
    g16 = s.create(pic(c=0, dtype=np.uint16), kind="mosaic", parent=m["id"])
    assert s.image(g16["id"]).dtype == np.uint16 and g16["parent"] == m["id"]
    assert [x["id"] for x in s.list()] == [g16["id"], m["id"]] and [x["id"] for x in s.list(kind="mosaic")] == [g16["id"]]


def test_artifacts_update_and_delete(tmp_path):
    s = CaptureStore(tmp_path)
    cid = s.create(pic())["id"]
    s.save_json(cid, "partmap", {"features": [{"type": "clip", "score": np.float32(0.5)}]})
    s.save_image(cid, "overlay", pic(c=3))
    assert s.load_json(cid, "partmap")["features"][0]["score"] == 0.5 and s.load_image(cid, "overlay").shape == (120, 200, 3)
    assert s.meta(cid)["artifacts"] == ["partmap.json", "overlay.png"]
    assert s.artifact_path(cid, "partmap.json").is_file() and s.load_json(cid, "missing") is None
    for bad in ("../x", "Bad", "a" * 50):
        with pytest.raises(CaptureError):
            s.save_json(cid, bad, {})
    with pytest.raises(CaptureError):
        s.artifact_path(cid, "partmap.txt")
    m = s.update(cid, title="renamed", px_per_mm=2.0, pinned=True, extra={"note": 1})
    assert m["title"] == "renamed" and m["pinned"] and m["extra"] == {"note": 1}
    s.delete(cid)
    assert not s.exists(cid)
    with pytest.raises(CaptureNotFound):
        s.meta(cid)


def test_ids_pictures_and_pruning_are_checked(tmp_path):
    s = CaptureStore(tmp_path, keep=3)
    for bad in ("..\\etc", "c1", "c20261125-104501-XYZXYZ"):
        with pytest.raises(CaptureError):
            s.meta(bad)
    with pytest.raises(CaptureError):
        s.create(np.zeros((4, 4), np.float32))
    with pytest.raises(CaptureError):
        s.create(pic(), kind="Bad Kind")
    first = s.create(pic())["id"]
    s.update(first, pinned=True)
    ids = [s.create(pic())["id"] for _ in range(4)]
    names = {p.name for p in tmp_path.iterdir()}
    assert first in names and len(names) == 3 and ids[-1] in names     # pinned kept, oldest unpinned removed


# ------------------------------------------------------------------------------------------------ jobs
def test_job_runs_with_progress_partials_and_log():
    mgr = JobManager(workers=1)

    def work(jc):
        for i in range(3):
            jc.partial({"tile": i})
            jc.progress((i + 1) / 3, f"tile {i + 1}")
            jc.log(f"tile {i}")
        return {"answer": 42}

    job = mgr.submit("demo", work, user="eve", params={"n": 3})
    mgr.wait(job.id, 5)
    v = job.view(partial_since=1)
    assert v["state"] == "done" and v["result"] == {"answer": 42} and v["progress"] == 1.0
    assert v["partial"] == [{"tile": 1}, {"tile": 2}] and v["partial_next"] == 3 and len(v["log"]) == 3
    assert mgr.list()[0]["id"] == job.id and "partial" not in mgr.list()[0] and not mgr.busy()


def test_job_failures_keep_code_message_and_action():
    mgr = JobManager(workers=1)
    a = mgr.submit("x", lambda jc: (_ for _ in ()).throw(ServiceError("ptz-busy", "The camera is moving.", "Wait.")))
    b = mgr.submit("x", lambda jc: 1 / 0)
    mgr.wait(a.id, 5)
    mgr.wait(b.id, 5)
    assert a.state == "failed" and a.error["code"] == "ptz-busy" and a.error["action"] == "Wait."
    assert b.state == "failed" and b.error["code"] == "job-failed" and "ZeroDivisionError" in b.error["message"]


def test_cancel_running_and_queued_jobs():
    mgr = JobManager(workers=1)
    started = threading.Event()

    def slow(jc):
        started.set()
        for _ in range(500):
            jc.check()
            time.sleep(0.01)
        return "finished"

    running = mgr.submit("slow", slow)
    queued = mgr.submit("slow", slow)
    assert started.wait(5)
    assert mgr.cancel(queued.id) and queued.state == "cancelled"
    assert mgr.cancel(running.id)
    mgr.wait(running.id, 5)
    assert running.state == "cancelled" and running.result is None and not mgr.cancel(running.id)


# ------------------------------------------------------------------------------------------------ routes
@pytest.fixture()
def app_ctx(tmp_path):
    ctx = build_fake_context(data_dir=tmp_path)
    return TestClient(create_app(ctx, version="test")), ctx


def test_upload_preview_image_and_roles(app_ctx):
    c, ctx = app_ctx
    ok, png = cv2.imencode(".png", pic())
    files = {"file": ("part.png", png.tobytes(), "image/png")}
    assert c.post("/api/inspect/captures/upload", files=files, headers=OPS).status_code >= 400
    r = c.post("/api/inspect/captures/upload", files=files, data={"title": "Part A"}, headers=TECH)
    assert r.status_code == 200, r.text
    m = r.json()
    assert m["kind"] == "upload" and m["title"] == "Part A" and m["source"] == {"file": "part.png"}
    assert c.get(f"/api/inspect/captures/{m['id']}", headers=OPS).json()["id"] == m["id"]
    img = cv2.imdecode(np.frombuffer(c.get(f"/api/inspect/captures/{m['id']}/image.png").content, np.uint8),
                       cv2.IMREAD_UNCHANGED)
    assert img.shape == (120, 200, 3)
    prev = c.get(f"/api/inspect/captures/{m['id']}/preview.jpg?w=100")
    assert prev.headers["content-type"] == "image/jpeg"
    bad = c.post("/api/inspect/captures/upload", files={"file": ("x.png", b"not a picture", "image/png")}, headers=TECH)
    assert bad.status_code == 400
    assert c.get("/api/inspect/captures/c20990101-000000-abcdef").status_code == 404
    assert c.get("/api/inspect/captures/nonsense").status_code == 400
    assert [x["id"] for x in c.get("/api/inspect/captures").json()["items"]] == [m["id"]]
    assert c.delete(f"/api/inspect/captures/{m['id']}", headers=TECH).status_code >= 400
    assert c.delete(f"/api/inspect/captures/{m['id']}", headers=ENG).json() == {"deleted": m["id"]}


def test_capture_from_camera_and_from_result(app_ctx):
    c, ctx = app_ctx
    serial = next(cam["identity"]["serial"] for cam in ctx.fleet.cameras() if cam.get("identity"))
    m = c.post("/api/inspect/captures/from-camera", json={"serial": serial}, headers=TECH).json()
    assert m["kind"] == "frame" and m["source"]["camera"] == serial and m["width"] > 0
    newest = c.get("/api/results?limit=20", headers=ENG).json()["items"]
    one = next(r for r in newest if r.get("roles"))
    r = c.post("/api/inspect/captures/from-result", json={"inspection_id": one["id"]}, headers=TECH).json()
    assert r["kind"] == "result" and r["source"]["inspection_id"] == one["id"] and r["source"]["role"] == one["roles"][0]
    get_captures(ctx).save_json(r["id"], "partmap", {"ok": True})
    assert c.get(f"/api/inspect/captures/{r['id']}/artifact/partmap.json").json() == {"ok": True}
    assert c.post(f"/api/inspect/captures/{r['id']}/update", json={"pinned": True}, headers=TECH).json()["pinned"]


def test_job_routes(app_ctx):
    c, ctx = app_ctx
    mgr = get_jobs(ctx)
    gate = threading.Event()

    def work(jc):
        jc.partial({"step": 1})
        gate.wait(5)
        jc.check()
        return {"capture": None, "n": 1}

    job = mgr.submit("demo", work, user="Tina")
    v = c.get(f"/api/jobs/{job.id}").json()
    assert v["kind"] == "demo" and v["state"] in ("queued", "running")
    assert c.post(f"/api/jobs/{job.id}/cancel", headers=OPS).status_code >= 400
    gate.set()
    mgr.wait(job.id, 5)
    v = c.get(f"/api/jobs/{job.id}?partial_since=0").json()
    assert v["state"] == "done" and v["result"] == {"capture": None, "n": 1} and v["partial"] == [{"step": 1}]
    assert c.get("/api/jobs").json()["items"][0]["id"] == job.id
    assert c.get("/api/jobs/jnope").status_code == 404
    assert c.post(f"/api/jobs/{job.id}/cancel", headers=TECH).json()["cancelled"] is False


def test_learned_surface_is_teachable_and_scans_teach_it():
    from clcvision.engine.teach import TEACHERS
    from clcvision.scan.build import NEEDS_TEACH
    assert "surface.variation" in TEACHERS and callable(TEACHERS["surface.variation"])
    assert "surface.variation" in NEEDS_TEACH


def test_camera_pictures_carry_the_ptz_pose(app_ctx, monkeypatch):
    c, ctx = app_ctx
    import clcvision.ptz.service as svc

    class Ctl:
        def pose(self):
            return {"pan": 12, "tilt": -20, "zoom": 4000, "focus": 300, "autofocus": False, "extra": [1]}

    monkeypatch.setattr(svc, "get_ptz", lambda ctx_: type("S", (), {"control": lambda self, s: Ctl()})())
    serial = next(cam["identity"]["serial"] for cam in ctx.fleet.cameras() if cam.get("identity"))
    m = c.post("/api/inspect/captures/from-camera", json={"serial": serial}, headers=TECH).json()
    assert m["source"]["frame_meta"]["ptz"] == {"pan": 12, "tilt": -20, "zoom": 4000, "focus": 300, "autofocus": False}
    monkeypatch.setattr(svc, "get_ptz", lambda ctx_: (_ for _ in ()).throw(RuntimeError("no ptz")))
    m = c.post("/api/inspect/captures/from-camera", json={"serial": serial}, headers=TECH).json()
    assert "ptz" not in m["source"]["frame_meta"]

