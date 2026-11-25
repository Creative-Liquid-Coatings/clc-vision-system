"""Lane FIX (2026-11-25): the web side of the real-camera open items - move a camera between roles, Save as station
default, held cameras on the Run screen, the top bar TIME, the PTZ panorama area and the fake app's engine."""
from __future__ import annotations

import types
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from clcvision.acquisition.registry import DriverRegistry
from clcvision.fleet import FleetServiceImpl
from clcvision.ptz.model import (
    PtzModel,
    ZoomPoint,
    apply_known_usable,
    around_view,
    default_model,
    usable_range,
)
from clcvision.ptz.panorama import plan_panorama
from clcvision.web.app import create_app
from clcvision.web.fakes import STATION, build_fake_context
from clcvision.web.routes._views import station_view
from tests.test_fix_fleet import CtlDriver

RANGES = {"pan": {"min": -170.0, "max": 170.0, "step": 1.0, "default": 0.0},
          "tilt": {"min": -90.0, "max": 90.0, "step": 1.0, "default": 0.0},
          "zoom": {"min": 0.0, "max": 16384.0, "step": 1.0, "default": 0.0}}


@pytest.fixture()
def app(tmp_path):
    settings = types.SimpleNamespace(data_dir=tmp_path, station_id=STATION, allow_weak_production=False)
    drv = CtlDriver(details={"name": "Cognex CIC"})
    ctx = build_fake_context(data_dir=tmp_path / "app")
    fleet = FleetServiceImpl(settings, DriverRegistry(settings, drivers=[drv]), audit=ctx.audit)
    fleet.discover()
    ctx.fleet = fleet
    client = TestClient(create_app(ctx, version="test"))
    yield types.SimpleNamespace(client=client, ctx=ctx, fleet=fleet, drv=drv)
    fleet.close_all()


def as_role(client, role):
    client.cookies.set("clcv_user", quote(f"lane.fix|{role}", safe=""))


def test_use_for_station_offers_to_move_a_camera_bound_to_another_role(app):
    as_role(app.client, "engineer")
    app.fleet.bind(STATION, "aux", "CAM-A", "eng")
    r = app.client.post("/api/cameras/use-for-station", json={"serial": "CAM-A", "role": "main"})
    body = r.json()
    assert r.status_code >= 400 and body["error"] == "camera-in-other-role"
    assert body["action"].startswith("Move it from aux to main")
    r = app.client.post("/api/cameras/use-for-station", json={"serial": "CAM-A", "role": "main", "move": True})
    assert r.status_code == 200 and r.json()["role"] == "main"
    assert app.fleet.binding(STATION, "aux") is None and app.fleet.binding(STATION, "main").serial == "CAM-A"


def test_save_as_station_default_needs_an_engineer_and_shows_on_the_cameras_page(app):
    app.fleet.bind(STATION, "aux", "CAM-A", "eng")
    as_role(app.client, "technician")
    assert app.client.post("/api/cameras/CAM-A/station-default").json()["error"] == "forbidden"
    as_role(app.client, "engineer")
    r = app.client.post("/api/cameras/CAM-A/station-default")
    assert r.status_code == 200 and r.json()["station_default"]["count"] == 4
    assert app.client.get("/api/cameras/CAM-A/station-default").json()["station_default"]["source"] == "live-view"
    row = next(c for c in app.client.get("/api/cameras").json()["cameras"] if c["identity"]["serial"] == "CAM-A")
    assert row["station_default"]["count"] == 4 and row["name"] == "Cognex CIC" and row["held"] is None
    assert app.client.delete("/api/cameras/CAM-A/station-default").json()["cleared"] is True


def test_the_run_screen_names_a_camera_another_program_holds(app):
    app.fleet.bind(STATION, "aux", "CAM-A", "eng")
    app.fleet._mark_held("CAM-A", "Cognex CIC is in use by another program on this PC - close that program.",
                         "Close the program that is showing this camera.", source="open")
    as_role(app.client, "operator")
    held = app.client.get("/api/run").json()["cameras_held"]
    assert held == [{"role": "aux", "serial": "CAM-A",
                     "message": "Cognex CIC is in use by another program on this PC - close that program.",
                     "action": "Close the program that is showing this camera."}]


def test_top_bar_time_comes_from_the_last_result_when_the_statistics_have_no_last():
    view = station_view({"state": "READY", "ready": True, "cycle_ms": {"n": 3, "p50": 120.0, "p95": 150.0},
                         "last_result": {"id": 9, "cycle_ms": 140.0}})
    assert view["cycle_ms"]["last"] == 140.0
    view = station_view({"state": "READY", "ready": True, "cycle_ms": {"last": 99.0}, "last_result": {"cycle_ms": 1}})
    assert view["cycle_ms"]["last"] == 99.0


def test_diagnostics_page_says_ready_instead_of_no_conditions():
    from pathlib import Path
    js = (Path(__file__).resolve().parents[1] / "clcvision/web/static/js/page-diagnostics.js").read_text(encoding="utf-8")
    assert "Ready to inspect" in js and 'st === "READY" || st === "BUSY"' in js


# ------------------------------------------------------------------ PTZ panorama (lane PTZ #4, #5b)
def test_hd_camera_model_keeps_panoramas_above_its_base():
    m = default_model("UVC-c21475e86b", RANGES, 1920, 1080, name="HD Camera")
    assert m.usable == {"tilt": [-50.0, 90.0]} and usable_range(m, "tilt") == (-50.0, 90.0)
    tilts = {t for _, t in plan_panorama(m, 0.0, None, None)}
    assert min(tilts) >= -50 and max(tilts) <= 90
    generic = default_model("GIGE-1", RANGES, 1920, 1080, name="Other PTZ")
    assert generic.usable == {} and usable_range(generic, "tilt") == (-90.0, 90.0)


def test_a_model_saved_before_the_usable_range_gets_it_from_its_camera_type():
    m = PtzModel(serial="UVC-c21475e86b", width=1920, height=1080, ranges=RANGES, points=[ZoomPoint(0.0, 1770.0)])
    m2 = PtzModel.from_dict({k: v for k, v in m.to_dict().items() if k != "usable"})
    assert m2.usable == {}
    assert apply_known_usable(m2, "HD Camera ").usable == {"tilt": [-50.0, 90.0]}


def test_panorama_around_the_current_view_is_about_three_pictures_wide_and_stays_usable():
    m = default_model("UVC-c21475e86b", RANGES, 1920, 1080, name="HD Camera")
    (pa, pb), (ta, tb) = around_view(m, {"pan": 20.0, "tilt": -40.0}, 0.0)
    # lane FIX2 (QA3-B #6): centres span two picture steps (3 pictures across, 30 % overlap): about 2.4 views wide
    assert pa < 20.0 < pb and abs((pb - pa) - 2 * 0.7 * m.hfov(0.0)) < 1.0
    assert ta == -50.0 and tb > -40.0                                       # clamped at the camera's base
    assert len(plan_panorama(m, 0.0, (pa, pb), (ta, tb))) < len(plan_panorama(m, 0.0, None, None))


def test_panorama_route_accepts_the_around_option():
    from clcvision.web.routes.ptz import PanoramaBody
    assert PanoramaBody(around=True).around is True and PanoramaBody().around is False


# ------------------------------------------------------------------ fake app: Studio palette (lane DEFECT #3)
def test_fake_app_studio_has_the_real_tool_palette(tmp_path):
    ctx = build_fake_context(data_dir=tmp_path)
    assert ctx.engine is not None and len(list(ctx.engine.tool_types())) > 10
    client = TestClient(create_app(ctx, version="test"))
    as_role(client, "engineer")
    r = client.get("/api/studio/tool-types")
    assert r.status_code == 200
    data = r.json()
    assert data["engine"] == {"run": True, "teach": True, "types": True} and len(data["types"]) > 10
