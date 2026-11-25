"""Lane CAMS: the Add camera API (roles, confirmation, no password in any answer)."""
from __future__ import annotations

import json
import types
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from clcvision.acquisition import emulators as E
from clcvision.acquisition import gige_adapter
from clcvision.acquisition.folder import WatchFolderDriver
from clcvision.acquisition.insight import InSightDriver
from clcvision.acquisition.netcam import NetCamDriver
from clcvision.acquisition.registry import DriverRegistry
from clcvision.fleet import FleetServiceImpl
from clcvision.web.app import create_app
from clcvision.web.fakes import STATION, build_fake_context

CIC = {"vendor": "Cognex", "model": "CIC-5000-20G", "serial": "1A9900001", "mac": "00:d0:24:00:00:01",
       "ip": "169.254.10.7", "subnet": "255.255.0.0", "interface_ip": "192.168.10.1", "interface_mask": "255.255.255.0"}


@pytest.fixture()
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("CLCV_GENTL_SEARCH", "0")
    gige = E.FakeGigEDiscovery([dict(CIC)])
    gige_adapter.set_discovery_module(gige)
    ins = E.FakeInSightServer(users={"admin": "s3cret"}).start()
    settings = types.SimpleNamespace(data_dir=tmp_path, station_id=STATION, allow_weak_production=False)
    fd = tmp_path / "fleet"
    reg = DriverRegistry(settings, drivers=[E.FakeGigEDriver(gige), NetCamDriver(fd / "network_cameras.json"),
                                            InSightDriver(fd / "insight_cameras.json"),
                                            WatchFolderDriver(fd / "watch_folders.json")])
    ctx = build_fake_context(data_dir=tmp_path / "app")
    fleet = FleetServiceImpl(settings, reg, audit=ctx.audit)
    fleet.find_options = {"onvif": False, "usb": False}
    ctx.fleet = fleet
    client = TestClient(create_app(ctx, version="test"))
    yield types.SimpleNamespace(client=client, ctx=ctx, fleet=fleet, gige=gige, insight=ins, tmp=tmp_path)
    fleet.close_all()
    ins.stop()
    gige_adapter.set_discovery_module(None)


def as_role(client, role):
    client.cookies.set("clcv_user", quote(f"lane.cams|{role}", safe=""))


def test_find_needs_technician_and_returns_cards(app):
    as_role(app.client, "operator")
    r = app.client.post("/api/cameras/find")
    assert r.status_code >= 400 and r.json()["error"] == "forbidden"
    as_role(app.client, "technician")
    r = app.client.post("/api/cameras/find")
    assert r.status_code == 200
    card = next(c for c in r.json()["cards"] if c["serial"] == CIC["serial"])
    assert card["status"] == "wrong-subnet" and card["fix_ip"]["suggested_ip"]
    assert app.client.get("/api/cameras/producers").json() == {"items": []}


def test_fix_ip_needs_engineer_and_explicit_confirmation(app):
    as_role(app.client, "technician")
    app.client.post("/api/cameras/find")
    body = {"mac": CIC["mac"], "ip": "192.168.10.200", "subnet": "255.255.255.0"}
    assert app.client.post("/api/cameras/gige/force-ip", json={**body, "confirm": True}).json()["error"] == "forbidden"
    as_role(app.client, "engineer")
    r = app.client.post("/api/cameras/gige/force-ip", json=body)
    assert r.status_code >= 400 and r.json()["error"] == "confirm-required" and app.gige.force_calls == []
    r = app.client.post("/api/cameras/gige/force-ip", json={**body, "confirm": True})
    assert r.status_code == 200 and r.json()["ok"] is True and len(app.gige.force_calls) == 1
    r = app.client.post("/api/cameras/gige/force-ip", json={**body, "ip": "10.1.1.1", "confirm": True})
    assert r.status_code >= 400 and r.json()["error"] == "bad-ip"


def test_in_sight_add_never_echoes_the_password(app):
    as_role(app.client, "technician")
    r = app.client.post("/api/cameras/add/insight", json={"host": "127.0.0.1", "port": app.insight.port,
                                                           "user": "admin", "password": "s3cret"})
    assert r.status_code == 200 and "s3cret" not in r.text and r.json()["camera"]["has_password"] is True
    serial = r.json()["camera"]["serial"]
    for path in ("/api/cameras", "/api/cameras/" + serial + "/diagnostics"):
        assert "s3cret" not in app.client.get(path).text
    assert "s3cret" not in app.client.post("/api/cameras/find").text
    bad = app.client.post("/api/cameras/add/insight", json={"host": "127.0.0.1", "port": app.insight.port,
                                                            "password": "wrong", "replace": True})
    assert bad.status_code >= 400 and bad.json()["error"] == "insight-login" and "wrong" not in bad.text
    assert app.client.delete("/api/cameras/source/" + serial).json() == {"removed": True}


def test_ip_camera_add_keeps_the_login_out_of_answers(app):
    as_role(app.client, "technician")
    r = app.client.post("/api/cameras/add/ip", json={"url": "rtsp://cam.invalid:554/s", "user": "op",
                                                     "password": "hunter2", "transport": "tcp"})
    assert r.status_code == 200 and "hunter2" not in r.text and r.json()["camera"]["url"] == "rtsp://cam.invalid:554/s"
    assert "hunter2" not in app.client.get("/api/cameras").text
    r = app.client.post("/api/cameras/add/ip", json={"url": "ftp://x/y"})
    assert r.status_code >= 400 and r.json()["error"] == "bad-url"


def test_watch_folder_needs_engineer(app):
    folder = app.tmp / "drop"
    folder.mkdir()
    as_role(app.client, "technician")
    assert app.client.post("/api/cameras/add/folder", json={"path": str(folder)}).json()["error"] == "forbidden"
    as_role(app.client, "engineer")
    r = app.client.post("/api/cameras/add/folder", json={"path": str(folder), "pattern": "*.png"})
    assert r.status_code == 200 and r.json()["card"]["kind"] == "folder"
    r = app.client.post("/api/cameras/add/folder", json={"path": str(app.tmp / "nope")})
    assert r.status_code >= 400 and r.json()["error"] == "bad-folder"


def test_gige_by_ip_and_diagnostics_route(app):
    as_role(app.client, "technician")
    r = app.client.post("/api/cameras/add/gige", json={"ip": "169.254.10.7"})
    assert r.status_code == 200 and r.json()["device"]["serial"] == CIC["serial"]
    assert r.json()["card"]["status"] == "wrong-subnet"
    assert app.client.post("/api/cameras/add/gige", json={"ip": "10.9.9.9"}).json()["error"] == "gige-no-answer"
    d = app.client.get("/api/cameras/nope/diagnostics")
    assert d.status_code >= 400


def test_find_falls_back_on_an_older_fleet_service(tmp_path):
    client = TestClient(create_app(build_fake_context(data_dir=tmp_path), version="test"))
    as_role(client, "technician")
    r = client.post("/api/cameras/find")
    assert r.status_code == 200 and r.json()["basic"] is True and isinstance(r.json()["cards"], list)
    assert json.dumps(r.json())
