"""Lane FIX item 11 (Casey 2026-11-25: "make it easy to flip between devices - test it"): the one-click camera switcher
with fakes - flip A->B->A ten times through POST /api/cameras/switch, every grab carries the chosen camera's serial,
no stale settings (each camera gets its own station default) and no stale stream (the camera switched away from is
closed), Production refuses with the reason."""
from __future__ import annotations

import types
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from clcvision.acquisition.registry import DriverRegistry
from clcvision.fleet import FleetServiceImpl
from clcvision.runtime.station import StationServiceImpl as Station
from clcvision.web.app import create_app
from clcvision.web.fakes import STATION, build_fake_context
from tests.test_fix_fleet import CtlDriver


@pytest.fixture()
def rig(tmp_path):
    settings = types.SimpleNamespace(data_dir=tmp_path, station_id=STATION, allow_weak_production=False)
    a = CtlDriver(driver_id="fakegige", details={"name": "Cognex CIC"})
    b = CtlDriver(driver_id="fakeusb", details={"name": "Laptop webcam"})
    b.present = {"CAM-B": "1.0"}
    b.state = {"ExposureTime": 33000.0, "Gain": 8.0, "Width": 1920, "Height": 1080}
    ctx = build_fake_context(data_dir=tmp_path / "app")
    fleet = FleetServiceImpl(settings, DriverRegistry(settings, drivers=[a, b]), audit=ctx.audit)
    fleet.discover()
    ctx.fleet = fleet
    forgets = []
    ctx.station.forget_camera_settings = lambda: forgets.append(1)
    client = TestClient(create_app(ctx, version="test"))
    client.cookies.set("clcv_user", quote("lane.fix|engineer", safe=""))
    yield types.SimpleNamespace(client=client, ctx=ctx, fleet=fleet, a=a, b=b, forgets=forgets)
    fleet.close_all()


def set_mode(rig, mode):
    rig.ctx.station.status = (lambda orig: (lambda: {**orig(), "mode": mode}))(type(rig.ctx.station).status.__get__(
        rig.ctx.station))


def test_production_refuses_a_camera_switch_with_the_reason(rig):
    set_mode(rig, "production")
    r = rig.client.post("/api/cameras/switch", json={"serial": "CAM-A", "role": "main"})
    body = r.json()
    assert r.status_code >= 400 and body["error"] == "switch-refused"
    assert "Production" in body["message"] and "Test mode" in body["action"]


def test_devices_lists_the_role_camera_and_present_cameras_first(rig):
    set_mode(rig, "test")
    rig.client.post("/api/cameras/switch", json={"serial": "CAM-A", "role": "main"})
    rig.b.present = {}
    rig.fleet.discover()
    d = rig.client.get("/api/cameras/devices").json()
    main = next(x for x in d["roles"] if x["role"] == "main")
    assert main["serial"] == "CAM-A" and main["name"] == "Cognex CIC" and main["status"] == "bound"
    serials = [x["serial"] for x in d["devices"]]
    assert serials.index("CAM-A") < serials.index("CAM-B")
    assert next(x for x in d["devices"] if x["serial"] == "CAM-B")["status"] == "absent"
    assert d["mode"] == "test"


def test_flip_between_two_cameras_ten_times_without_stale_stream_or_settings(rig):
    set_mode(rig, "test")
    stub = types.SimpleNamespace(_fleet=rig.fleet, _station_id=STATION)
    cam = types.SimpleNamespace(role="main", features={}, aim=None)
    keys: dict = {}
    seen = []
    for i in range(10):
        for serial, other in (("CAM-B", "CAM-A"), ("CAM-A", "CAM-B")):
            r = rig.client.post("/api/cameras/switch", json={"serial": serial, "role": "main"})
            assert r.status_code == 200, r.json()
            assert r.json()["serial"] == serial and r.json()["state"] == "PENDING"
            keys.clear()                                   # what forget_camera_settings() does on the station
            Station._ensure_station_default(stub, cam, keys)   # the next inspection: this camera's own settings
            frame = rig.fleet.grab(STATION, "main")
            assert frame.camera_serial == serial            # the evidence carries the chosen camera
            assert other not in rig.fleet._handles          # the camera switched away from is closed (no stale stream)
            seen.append(serial)
    assert rig.b.state["ExposureTime"] == 33000.0 and rig.a.state["ExposureTime"] == 5000.0   # nothing crossed over
    assert all("Width" not in w or w["Width"] == 4096 for w in rig.a.writes)
    assert all("Width" not in w or w["Width"] == 1920 for w in rig.b.writes)
    assert len(rig.forgets) == 20 and len(seen) == 20
    again = rig.client.post("/api/cameras/switch", json={"serial": "CAM-A", "role": "main"}).json()
    assert again["unchanged"] is True and len(rig.forgets) == 20


def test_a_switch_needs_an_engineer(rig):
    set_mode(rig, "test")
    rig.client.cookies.set("clcv_user", quote("lane.fix|technician", safe=""))
    assert rig.client.post("/api/cameras/switch", json={"serial": "CAM-A"}).json()["error"] == "forbidden"
    assert rig.client.get("/api/cameras/devices").status_code == 200
