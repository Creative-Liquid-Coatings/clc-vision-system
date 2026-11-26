"""PTZ routes: listing, roles, refusals (station busy, production, running job), jobs, audit (lane PTZ, 2026-11-25)."""
from __future__ import annotations

from types import SimpleNamespace
from urllib.parse import quote

import numpy as np
import pytest
from fastapi.testclient import TestClient

from clcvision.acquisition.registry import DriverRegistry
from clcvision.acquisition.replay import SyntheticDriver
from clcvision.fleet import FleetServiceImpl
from clcvision.inspect import get_captures, get_jobs
from clcvision.ptz.service import get_ptz
from clcvision.ptz.sim import PtzSimDriver, SimOptics
from clcvision.web.app import create_app
from clcvision.web.fakes import STATION, build_fake_context

SER = "PTZSIM-01"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CLCV_DEV_CAMERAS", "1")
    settings = SimpleNamespace(data_dir=tmp_path / "fleet", station_id=STATION, allow_weak_production=False)
    drv = PtzSimDriver(time_scale=25, width=320, height=180, fps=60, optics=SimOptics(width=320, height=180))
    reg = DriverRegistry(settings, drivers=[drv, SyntheticDriver()])
    ctx = build_fake_context(data_dir=tmp_path / "app")
    fleet = FleetServiceImpl(settings, reg, audit=ctx.audit)
    ctx.fleet = fleet
    fleet.discover()
    client = TestClient(create_app(ctx, version="test"))
    yield SimpleNamespace(ctx=ctx, client=client, drv=drv, fleet=fleet)
    fleet.close_all()


def as_(env, role: str) -> TestClient:
    env.client.cookies.set("clcv_user", quote(f"{role.title()}|{role}", safe=""))
    return env.client


def forbidden(r) -> bool:
    return r.status_code >= 400 and r.json()["error"] == "forbidden"


def _bind(env, monkeypatch, serial=SER):
    real = env.fleet.bindings
    monkeypatch.setattr(env.fleet, "bindings", lambda *a, **k: list(real(*a, **k)) + [
        SimpleNamespace(serial=serial, station=STATION, role="top")])


def test_cameras_list_and_describe(env) -> None:
    c = as_(env, "operator")
    cams = {x["serial"]: x for x in c.get("/api/ptz/cameras").json()}
    assert cams[SER]["ptz"] is True and cams[SER]["calibrated"] is False
    synth = [s for s in cams if s != SER]
    assert synth and cams[synth[0]]["ptz"] is False
    d = c.get(f"/api/ptz/{SER}").json()
    assert d["ptz"] and d["pose"]["pan"] == -2 and d["ranges"]["zoom"]["max"] == 16384
    assert d["hfov"] > 30 and len(d["fov"]["az_el"]) == 16 and d["can_move"] is True
    assert d["model"]["calibrated"] is None and "Not calibrated" in d["model"]["notes"][0]
    assert c.get(f"/api/ptz/{synth[0]}").json()["ptz"] is False
    assert c.get("/api/ptz/NOPE").status_code == 404


def test_roles(env) -> None:
    c = as_(env, "operator")
    assert forbidden(c.post(f"/api/ptz/{SER}/move", json={"dpan": 1}))
    assert forbidden(c.post(f"/api/ptz/{SER}/home", json={}))
    assert forbidden(c.post(f"/api/ptz/{SER}/panorama", json={}))
    assert forbidden(c.post("/api/inspect/scour", json={"serial": SER, "capture_id": "x", "polygon": [[0, 0]]}))
    c = as_(env, "technician")
    r = c.post(f"/api/ptz/{SER}/move", json={"pan": 5, "wait": True})
    assert r.status_code == 200 and r.json()["pose"]["pan"] == 5
    assert forbidden(c.post(f"/api/ptz/{SER}/calibrate", json={"levels": 2}))
    r = c.post(f"/api/ptz/{SER}/move", json={})
    assert r.status_code == 422 and r.json()["error"] == "bad-move"


def test_relative_move_aim_and_capture_with_pose(env) -> None:
    c = as_(env, "technician")
    r = c.post(f"/api/ptz/{SER}/move", json={"dpan": 4, "dtilt": -3, "wait": True}).json()
    assert r["pose"]["pan"] == 2 and r["pose"]["tilt"] == -15
    cap = c.post(f"/api/ptz/{SER}/capture", json={}).json()
    assert cap["kind"] == "frame" and cap["extra"]["ptz_pose"]["pan"] == 2
    assert cap["source"]["frame_meta"]["ptz"]["tilt"] == -15
    # aim at the right edge of that picture: the camera turns right by about half the field of view
    r = c.post(f"/api/ptz/{SER}/aim", json={"capture_id": cap["id"], "x": cap["width"] - 1,
                                             "y": cap["height"] / 2, "wait": True}).json()
    hfov = c.get(f"/api/ptz/{SER}").json()["model"]["hfov_wide"]
    assert r["reachable"] and abs((r["pose"]["pan"] - 2) - hfov * 0.43) < 6
    r = c.post(f"/api/ptz/{SER}/aim", json={"fx": 0.5, "fy": 0.5}).json()
    assert abs(r["az"] - r["pose"]["pan"]) < 3
    synth = [x["serial"] for x in c.get("/api/ptz/cameras").json() if not x["ptz"]][0]
    r = c.post(f"/api/ptz/{synth}/move", json={"pan": 1})
    assert r.status_code == 409 and r.json()["error"] == "not-ptz"


def test_refusals_station_busy_and_production(env, monkeypatch) -> None:
    c = as_(env, "technician")
    _bind(env, monkeypatch)
    st = env.ctx.station
    monkeypatch.setattr(st, "_mode", "production", raising=False)
    r = c.post(f"/api/ptz/{SER}/move", json={"dpan": 1})
    assert r.status_code == 409 and r.json()["error"] == "production-camera"
    assert c.get(f"/api/ptz/{SER}").json()["can_move"] is False
    monkeypatch.setattr(st, "_mode", "test", raising=False)
    monkeypatch.setattr(type(st), "busy", property(lambda self: True), raising=False)
    r = c.post(f"/api/ptz/{SER}/move", json={"dpan": 1})
    assert r.status_code == 409 and r.json()["error"] == "station-busy"
    monkeypatch.setattr(type(st), "busy", property(lambda self: False), raising=False)
    assert c.post(f"/api/ptz/{SER}/move", json={"dpan": 1}).status_code == 200


def test_job_waits_for_station_then_refuses(env, monkeypatch) -> None:
    svc = get_ptz(env.ctx)
    _bind(env, monkeypatch)
    st = env.ctx.station
    monkeypatch.setattr(st, "_mode", "test", raising=False)
    monkeypatch.setattr(type(st), "busy", property(lambda self: True), raising=False)
    monkeypatch.setattr("clcvision.ptz.service.STATION_WAIT_S", 0.2)
    jc = SimpleNamespace(job_id="j-x", check=lambda: None)
    with pytest.raises(Exception, match="inspecting"):
        svc.job_guard(SER, jc)()


def test_calibrate_panorama_scour_jobs_and_audit(env) -> None:
    c = as_(env, "engineer")
    jobs = get_jobs(env.ctx)
    j = c.post(f"/api/ptz/{SER}/calibrate", json={"levels": 3}).json()
    # a second job / a manual move on the same camera is refused while it runs
    r = c.post(f"/api/ptz/{SER}/move", json={"dpan": 1})
    assert r.status_code == 409 and r.json()["error"] == "ptz-job-running"
    job = jobs.wait(j["job_id"], 120)
    assert job.state == "done", job.error
    assert job.result["model"]["calibrated"] and len(job.result["levels"]) == 3
    d = c.get(f"/api/ptz/{SER}").json()
    assert d["model"]["calibrated"] and d["can_move"]
    j = c.post(f"/api/ptz/{SER}/panorama", json={"pan_range": [-30, 30], "tilt_range": [-25, 0]}).json()
    job = jobs.wait(j["job_id"], 120)
    assert job.state == "done", job.error
    pid = job.result["capture_id"]
    meta = get_captures(env.ctx).meta(pid)
    assert meta["kind"] == "panorama" and meta["extra"]["ptz_map"]["projection"] == "equirect"
    d = c.get(f"/api/ptz/{SER}").json()
    assert d["panorama"]["capture_id"] == pid and len(d["fov"]["panorama"]) == 16
    body = {"serial": SER, "capture_id": pid, "polygon": [[100, 60], [180, 60], [180, 110], [100, 110]],
            "detail": "fine"}
    plan = c.post("/api/inspect/scour/plan", json=body).json()
    assert plan["tiles"] >= 1 and plan["seconds"] > 0 and len(plan["outlines"]) == plan["tiles"]
    r = c.post("/api/inspect/scour", json=body).json()
    assert r["estimate"]["tiles"] == plan["tiles"]
    job = jobs.wait(r["job_id"], 120)
    assert job.state == "done", job.error
    mos = get_captures(env.ctx).meta(job.result["capture_id"])
    assert mos["kind"] == "mosaic" and mos["parent"] == pid and job.result["coverage"] > 0.98
    assert mos["extra"]["tiles"] and mos["extra"]["ptz_map"]["kind"] == "mosaic"
    assert get_captures(env.ctx).load_json(mos["id"], "scour")["tiles"]
    assert len(job.partial) == job.result["tiles"]
    events = [e["event"] for e in env.ctx.audit.recent(200)]
    assert "ptz.calibrate" in events and "inspect.scour" in events and "inspect.scour_start" in events
    # cancel: a big finest scour stops between tiles
    big = {**body, "polygon": [[20, 20], [400, 20], [400, 200], [20, 200]], "detail": "finest"}
    r = c.post("/api/inspect/scour", json=big).json()
    assert r["estimate"]["tiles"] > 4
    c.post(f"/api/jobs/{r['job_id']}/cancel")
    job = jobs.wait(r["job_id"], 120)
    assert job.state == "cancelled"
    assert c.post(f"/api/ptz/{SER}/move", json={"dpan": 1}).status_code == 200   # the camera is free again


def test_fixed_camera_scour_and_bad_requests(env) -> None:
    c = as_(env, "technician")
    synth = [x["serial"] for x in c.get("/api/ptz/cameras").json() if not x["ptz"]][0]
    cap = c.post("/api/inspect/captures/from-camera", json={"serial": synth}).json()
    body = {"serial": synth, "capture_id": cap["id"], "polygon": [[10, 10], [60, 10], [60, 50]], "detail": "fine"}
    r = c.post("/api/inspect/scour", json=body).json()
    assert r["flags"] == ["no zoom on this camera"]
    job = get_jobs(env.ctx).wait(r["job_id"], 60)
    assert job.state == "done", job.error
    meta = get_captures(env.ctx).meta(job.result["capture_id"])
    assert meta["kind"] == "mosaic" and meta["extra"]["flags"] == ["no zoom on this camera"]
    r = c.post("/api/inspect/scour", json={**body, "polygon": [[1, 1], [2, 2]]})
    assert r.status_code == 422 and r.json()["error"] == "bad-polygon"
    r = c.post("/api/inspect/scour", json={**body, "focus": "magic"})
    assert r.status_code == 422
    r = c.post("/api/inspect/scour", json={**body, "capture_id": "c-missing"})
    assert r.status_code == 404
    # a picture that does not know its pose cannot drive a PTZ scour
    up = get_captures(env.ctx).create(np.zeros((40, 60, 3), np.uint8), kind="upload", user="t")
    r = c.post("/api/inspect/scour", json={"serial": SER, "capture_id": up["id"], "polygon": [[1, 1], [20, 1], [20, 20]]})
    assert r.status_code == 409 and "pointing" in r.json()["message"]


def test_station_sees_ptz_moves_through_fleet_controls(env) -> None:
    """The station re-applies its program's Pan/Tilt/Zoom when fleet.controls() shows the camera moved
    (StationService._camera_still_set); a PTZ move must be visible there."""
    c = as_(env, "technician")
    c.post(f"/api/ptz/{SER}/move", json={"pan": 12, "tilt": -7, "wait": True})
    ctl = env.fleet.controls(SER)["controls"]
    assert ctl["Pan"]["value"] == 12 and ctl["Tilt"]["value"] == -7
