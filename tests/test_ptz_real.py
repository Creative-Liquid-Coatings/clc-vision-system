"""The PTZ on a simulator configured like the REAL HD Camera (lane PTZ2, 2026-11-25).

The real ValueHD over DirectShow: its Pan/Tilt read-back is an echo of the command on a 5/3-degree grid, the picture
starts moving 0.6-0.9 s after a command, a tilt unit is about 12 % smaller than a pan unit and the longest zoom is too
dark to measure. sim.real_like() builds that; these tests hold the fixes that make calibration, settling and scour
planning work on it as well as on the plain simulator.
"""
from __future__ import annotations

import math
import time
from types import SimpleNamespace
from urllib.parse import quote

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from clcvision.acquisition.registry import DriverRegistry
from clcvision.acquisition.replay import SyntheticDriver
from clcvision.fleet import FleetServiceImpl
from clcvision.ptz import split
from clcvision.ptz.control import FeaturePtz, HandleBackend
from clcvision.ptz.geometry import Grid
from clcvision.ptz.model import (
    PtzModel,
    ZoomPoint,
    calibrate,
    default_model,
    probe_motion,
    time_move,
)
from clcvision.ptz.panorama import ptz_map_for
from clcvision.ptz.scour import choose_detail, plan_scour, run_scour
from clcvision.ptz.sim import PtzSimDriver, SimOptics, real_like
from clcvision.ptz.stitch import phase_shift
from clcvision.web.app import create_app
from clcvision.web.fakes import STATION, build_fake_context

W, H = 480, 270
TS = 8                                   # sim time runs 8x: the 0.75 s motion delay is ~0.094 s of wall time


def _real(ts=TS, w=W, h=H, **over):
    optics, motion = real_like(w, h, noise=1.5, **over)
    drv = PtzSimDriver(time_scale=ts, width=w, height=h, optics=optics, motion=motion, fps=60)
    handle = drv.open("PTZSIM-01")
    return drv, drv.camera("PTZSIM-01"), optics, FeaturePtz("PTZSIM-01", HandleBackend.of(handle))


@pytest.fixture(scope="module")
def real():
    drv, cam, optics, ptz = _real()
    prior = default_model("CAM-X", ptz.ranges(), W, H, name="generic")
    model = calibrate(ptz, prior)
    return SimpleNamespace(drv=drv, cam=cam, optics=optics, ptz=ptz, model=model)


# ------------------------------------------------------------------------------------------------ the simulator
def test_real_like_sim_echoes_the_command_and_moves_late() -> None:
    _drv, cam, optics, ptz = _real(ts=2)
    ptz.command(pan=21, tilt=-23)
    rep = ptz.pose()
    assert rep["pan"] == 20 and rep["tilt"] == -22          # the 5/3-degree echo, immediately
    assert abs(cam.physical()["pan"] - (-2)) < 0.5          # ... while the head has not started yet
    assert optics.brightness(16384) < 0.1 and optics.brightness(8000) == 1.0


# ------------------------------------------------------------------------------------------------ settling
def test_move_settles_by_picture_after_the_delay_with_an_echo_readback() -> None:
    _drv, cam, optics, ptz = _real(ts=4)
    for pan, tilt in ((20, -10), (-15, 12), (5, 0)):
        res = ptz.move(pan=pan, tilt=tilt, zoom=4000, timeout_s=10)
        truth = res.frame.meta["sim_truth"]
        assert res.settled, res
        # the frame the move returns shows the target (not the view before the late start)
        assert abs(truth["pan"] - pan) < 0.6 and abs(truth["tilt"] - tilt * optics.tilt_unit) < 0.6, truth
        assert not cam.moving()
    assert ptz.readback == "echo" and ptz.stats["timeouts"] == 0
    assert ptz.stats["early_frames"] > 0                    # frames from before the head could move were ignored


def test_echo_one_grid_step_off_is_accepted_after_a_resend_not_a_timeout() -> None:
    _drv, cam, _optics, ptz = _real(ts=4)
    ptz.set_motion({"delay_s": 0.25})                       # delay known, read-back kind not
    res = ptz.move(pan=21, timeout_s=6)                     # echo reads 20: one grid step off, forever
    assert res.settled and res.settle_ms < 5000 and ptz.readback == "echo"
    assert abs(cam.physical()["pan"] - 21) < 0.6


def test_probe_measures_delay_settle_and_readback_kind() -> None:
    _drv, _cam, _optics, ptz = _real(ts=2)                     # 0.75 s sim delay = 0.375 s of wall time
    ptz.move(pan=0, tilt=0, zoom=0, timeout_s=10)
    res = probe_motion(ptz, 0.0, 0.0, 6.0, 6.0)
    assert res["readback"] == "echo"
    assert 0.25 < res["delay_median_s"] < 0.65, res
    assert res["settle_s"] > res["delay_median_s"]
    assert ptz.readback == "echo" and ptz.delay_s == res["delay_s"]
    # a live read-back (the plain simulator) is recognised as live
    o = SimOptics(width=320, height=180)
    d2 = PtzSimDriver(width=320, height=180, optics=o, fps=60, time_scale=4)
    p2 = FeaturePtz("PTZSIM-01", HandleBackend.of(d2.open("PTZSIM-01")))
    p2.move(pan=0, tilt=0, timeout_s=10)
    m = time_move(p2, pan=8)
    assert m["readback"] == "live", m


def test_probe_ignores_a_start_hidden_by_a_stalled_call() -> None:
    """Live HD Camera (lane LIVE1): one DirectShow call stalled 4 s during the motion probe, so the first frame after it
    already showed the moved picture; that 4.05 s 'delay' became the wait of every later move and aimed shot."""
    _drv, _cam, _optics, ptz = _real(ts=2)                     # 0.75 s sim delay = 0.375 s of wall time
    ptz.move(pan=0, tilt=0, zoom=0, timeout_s=10)
    real_command = ptz.command
    calls = {"n": 0}

    def stalling_command(**kw):
        out = real_command(**kw)
        calls["n"] += 1
        if calls["n"] == 3:                                    # the third probe move: the call returns 1.6 s late
            time.sleep(1.6)
        return out

    ptz.command = stalling_command
    res = probe_motion(ptz, 0.0, 0.0, 6.0, 6.0)
    stalled = res["moves"][2]
    assert stalled["delay_s"] > 1.2 and stalled["delay_window_s"] > 1.2, stalled     # only an upper bound
    assert res["delay_s"] < 0.9, res                           # not the stalled call's 1.6 s
    assert 0.25 < res["delay_median_s"] < 0.65, res
    assert ptz.delay_s == res["delay_s"]


def test_a_weak_level_whose_pan_and_tilt_disagree_is_not_a_level() -> None:
    from clcvision.ptz.model import weak_axes_disagree
    assert weak_axes_disagree(0.109, 0.073, 12323.0, 10702.0)          # live HD Camera, zoom 12288 (lane LIVE1)
    assert not weak_axes_disagree(0.109, 0.073, 10600.0, 10702.0)      # weak but consistent: kept
    assert not weak_axes_disagree(0.157, 0.816, 12000.0, 10500.0)      # one strong match: the existing pan/tilt rule
    assert not weak_axes_disagree(0.56, 0.62, 4655.0, 4765.0)          # strong level


# ------------------------------------------------------------------------------------------------ calibration
def test_calibration_on_the_real_like_camera(real) -> None:
    m, o = real.model, real.optics
    # tilt scale fitted separately from pan (the real head: a tilt unit is ~12 % smaller)
    assert abs(abs(m.tilt_deg_per_unit) - o.tilt_unit) < 0.02, m.tilt_deg_per_unit
    assert abs(m.pan_deg_per_unit) == 1.0
    # the dark tele end is left out, not extrapolated from noise, and "finest" is unproven
    zooms = [p.zoom for p in m.points]
    assert 16384.0 not in zooms and m.proven_zoom == max(zooms) >= 12000
    assert m.tele_proven() is False and any("unproven" in n for n in m.notes)
    assert m.calibration["skipped"] and m.calibration["skipped"][-1]["zoom"] == 16384.0
    for pt in m.points:
        assert abs(pt.f_px / o.f(pt.zoom) - 1) < 0.03, (pt.zoom, pt.f_px, o.f(pt.zoom))
    v = m.validation
    assert v["ok"] and abs(v["error_pct"]) < 3 and abs(v["tilt_error_pct"]) < 3, v
    # the motion timing is measured and stored
    assert m.motion["readback"] == "echo" and 0.04 < m.motion["delay_s"] < 0.4, m.motion
    assert m.calibration["unsettled_moves"] == 0
    s = m.summary()
    assert s["proven_zoom"] == m.proven_zoom and s["tele_proven"] is False and s["motion"]["readback"] == "echo"
    m2 = PtzModel.from_dict(m.to_dict())
    assert m2.motion == m.motion and m2.proven_zoom == m.proven_zoom


def test_detail_choices_flag_the_unproven_tele(real) -> None:
    m = real.model
    g = Grid.around(-30, 30, -30, 10, m.ppd(0))
    meta = {"width": g.width, "height": g.height, "extra": {"ptz_map": ptz_map_for(g, m, 0, "PTZSIM-01", "panorama")}}
    x, y = g.pixels(np.array([-5.0, 5, 5, -5]), np.array([0.0, 0, -6, -6]))
    poly = [[float(a), float(b)] for a, b in zip(x, y)]
    finest = choose_detail(m, "finest", meta, poly)
    best = choose_detail(m, "best", meta, poly)
    fine = choose_detail(m, "fine", meta, poly)
    assert finest["zoom"] == 16384 and finest["unproven"] and "unproven" in finest["notes"][-1]
    assert best["zoom"] == m.proven_zoom and not best["unproven"]
    assert not fine["unproven"] and fine["zoom"] < best["zoom"]


# ------------------------------------------------------------------------------------------------ scour planning
def _narrow_model() -> PtzModel:
    """A model whose longest zoom sees ~2 x 1.1 deg: tile steps below one pan/tilt unit, so rounding merges tiles."""
    rng = {"pan": {"min": -170, "max": 170, "step": 1}, "tilt": {"min": -90, "max": 90, "step": 1},
           "zoom": {"min": 0, "max": 16384, "step": 1}}
    m = default_model("N", rng, 1920, 1080, name="generic")
    f_hi = 960 / math.tan(math.radians(1.0))
    m.points = [ZoomPoint(0.0, 1764.0, 0.0, 0.0), ZoomPoint(16384.0, f_hi, 0.0, 0.0)]
    m.ranges = rng
    return m


def _true_coverage(m: PtzModel, plan: dict) -> float:
    grid, mask = plan["grid"], plan["mask"]
    cov = np.zeros_like(mask)
    for t in plan["tiles"]:
        v = m.view(t["pan"], t["tilt"], plan["zoom"])
        az, el = v.outline(6)
        gx, gy = grid.pixels(az, el)
        cv2.fillPoly(cov, [np.round(np.stack([gx, gy], 1)).astype(np.int32)], 1)
    return float((cov & mask).sum() / mask.sum())


def test_plan_snaps_tiles_and_refills_what_rounding_merged() -> None:
    m = _narrow_model()
    poly = np.array([[2.3, -7.1], [6.9, -7.4], [7.2, -10.6], [2.1, -10.2]])
    plan = plan_scour(m, poly, 16384.0, 0.25)
    poses = [(t["pan"], t["tilt"]) for t in plan["tiles"]]
    assert len(poses) == len(set(poses))                                    # no two tiles at one pose
    assert all(float(p).is_integer() and float(t).is_integer() for p, t in poses)
    assert plan["merged"] > 0 and plan["added"] > 0
    assert plan["planned_coverage"] >= 0.99
    assert _true_coverage(m, plan) >= 0.99
    grid_only = dict(plan, tiles=[t for t in plan["tiles"] if t["planned"] == "grid"])
    assert _true_coverage(m, grid_only) < 0.99                              # what the old plan would have shot
    rows = [t["row"] for t in plan["tiles"]]
    assert rows == sorted(rows)                                             # still visited row by row


def test_scour_on_the_real_like_camera_covers_the_area(real) -> None:
    m, ptz, cam = real.model, real.ptz, real.cam
    g = Grid.around(-40, 20, -30, 10, m.ppd(0))
    meta = {"width": g.width, "height": g.height, "extra": {"ptz_map": ptz_map_for(g, m, 0, "PTZSIM-01", "panorama")}}
    xs, ys = g.pixels(np.array([-30.0, -8, -4, -30]), np.array([-9.0, -9, -24, -22]))
    poly = [[float(a), float(b)] for a, b in zip(xs, ys)]
    res = run_scour(ptz, m, meta, poly, detail={"px_per_deg": 40.0})
    assert res["coverage"] >= 0.99, res["coverage"]
    mp = res["ptz_map"]
    mg = Grid(mp["az_at_x0"], mp["el_at_y0"], mp["px_per_deg"], res["image"].shape[1], res["image"].shape[0])
    truth = cam.scene.truth(mg)
    dx, dy, _ = phase_shift(truth, res["image"], 2048)
    # placed right although tilt units are not degrees: the fitted tilt scale is within ~0.6 % (a few px at 24 deg
    # down, 40 px/deg); with the tilt unit taken as a degree it would be ~12 % = ~2 deg = ~80 px off
    assert math.hypot(dx, dy) < 8.0, (dx, dy)


# ------------------------------------------------------------------------------------------------ routes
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
    yield SimpleNamespace(ctx=ctx, client=client, drv=drv, fleet=fleet, data=tmp_path / "app")
    fleet.close_all()


def as_(env, role: str) -> TestClient:
    env.client.cookies.set("clcv_user", quote(f"{role.title()}|{role}", safe=""))
    return env.client


def _folder(env):
    from clcvision.ptz.service import get_ptz
    return get_ptz(env.ctx).folder


def _audits(env, action: str) -> list:
    return [e for e in env.ctx.audit.recent(10000) if e.get("event") == action]


def test_aim_at_a_missing_picture_is_a_plain_404(env) -> None:
    c = as_(env, "technician")
    r = c.post(f"/api/ptz/{SER}/aim", json={"capture_id": "c-nope", "x": 10, "y": 10})
    assert r.status_code == 404, r.text
    assert "404:" not in r.text and "not found" in r.text


def test_busy_status_names_the_job_and_pose_comes_from_the_job(env, monkeypatch) -> None:
    from clcvision.ptz.service import get_ptz
    c = as_(env, "operator")
    assert c.get(f"/api/ptz/{SER}").status_code == 200
    svc = get_ptz(env.ctx)
    monkeypatch.setattr(svc, "active_job", lambda serial: ("j-1", "ptz-calibrate"))
    d = c.get(f"/api/ptz/{SER}").json()
    assert d["why_not"] == "The camera is busy: calibration running." and d["job"]["label"] == "calibration"
    assert d["pose"].get("from_job") is True                # no camera read queued behind the job
    monkeypatch.setattr(svc, "active_job", lambda serial: None)
    d = c.get(f"/api/ptz/{SER}").json()
    assert not d.get("why_not") and not d["pose"].get("from_job")


def test_panel_locks_calibrate_and_clears_stale_status() -> None:
    from pathlib import Path
    js = (Path(__file__).resolve().parents[1] / "clcvision/web/static/js/ptz-panel.js").read_text(encoding="utf-8")
    cal = js[js.index('const calBtn = button("Calibrate"'):]
    assert 'needRole("engineer")' in cal[:600] and "disabled: !ENG()" in cal[:600]
    assert "S.stateMsg" in js and "export async function openPtzLink" in js
    page = (Path(__file__).resolve().parents[1] / "clcvision/web/static/js/page-cameras.js").read_text(encoding="utf-8")
    assert '"PTZ link..."' in page and "openPtzLink" in page


def test_link_routes_save_list_and_roles(env) -> None:
    synth = next(x["serial"] for x in as_(env, "operator").get("/api/ptz/cameras").json() if x["serial"] != SER)
    c = as_(env, "technician")
    r = c.post(f"/api/ptz/{SER}/link", json={"picture": synth, "via": "camera", "controls": SER})
    assert r.status_code == 403 or r.json().get("error") == "forbidden"
    c = as_(env, "engineer")
    info = c.get("/api/ptz/links").json()
    assert {x["serial"] for x in info["cameras"]} >= {SER, synth} and info["links"] == {}
    r = c.post(f"/api/ptz/{SER}/link", json={"picture": synth, "via": "camera", "controls": SER, "settle_s": 0.4,
                                            "reason": "pictures from the copy"})
    assert r.status_code == 200, r.text
    assert r.json()["link"] == {"via": "camera", "controls": SER, "settle_s": 0.4}
    assert split.load_links(_folder(env))[synth]["controls"] == SER
    info = c.get("/api/ptz/links").json()
    assert next(x for x in info["cameras"] if x["serial"] == SER)["moves"] == synth
    # a USB link needs a USB camera; VISCA needs a port
    bad = c.post(f"/api/ptz/{SER}/link", json={"picture": synth, "via": "dshow", "controls": SER})
    assert bad.status_code == 422 and "USB" in bad.text
    assert c.post(f"/api/ptz/{SER}/link", json={"via": "visca", "port": "nope"}).status_code == 422
    # removing: "own controls"
    r = c.post(f"/api/ptz/{SER}/link", json={"picture": synth, "via": "own"})
    assert r.status_code == 200 and r.json()["link"] is None and synth not in split.load_links(_folder(env))
    assert len(_audits(env, "ptz.link")) == 2


def test_link_test_moves_a_little_and_back(env, monkeypatch) -> None:
    from clcvision.ptz.service import get_ptz
    c = as_(env, "engineer")
    start = c.get(f"/api/ptz/{SER}").json()["pose"]
    r = c.post(f"/api/ptz/{SER}/link/test", json={"via": "own", "step": 4})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["verdict"] == "ok" and abs(d["shift_px"][0]) > 3 and d["back_px"] < 4, d
    assert d["before"].startswith("data:image/jpeg;base64,") and d["after"] and d["back"]
    end = c.get(f"/api/ptz/{SER}").json()["pose"]
    assert end["pan"] == start["pan"] and end["tilt"] == start["tilt"]
    # pictures from a camera that does not move with these motors: the picture does not follow
    synth = next(x["serial"] for x in c.get("/api/ptz/cameras").json() if x["serial"] != SER)
    svc = get_ptz(env.ctx)
    guard = svc.guard
    monkeypatch.setattr(svc, "guard", lambda serial, *a, **k: None if serial == synth else guard(serial, *a, **k))
    r = c.post(f"/api/ptz/{SER}/link/test", json={"picture": synth, "via": "camera", "controls": SER})
    assert r.status_code == 200, r.text
    assert r.json()["verdict"] == "ng"
    assert split.load_links(_folder(env)) == {}                 # the test never saves
    assert len(_audits(env, "ptz.link_test")) == 2
    r = as_(env, "technician").post(f"/api/ptz/{SER}/link/test", json={"via": "own"})
    assert r.status_code >= 400 and r.json()["error"] == "forbidden"
