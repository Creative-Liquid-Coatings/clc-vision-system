"""Lane CAMS: Find cameras (every kind in parallel, cards), manual add, Fix IP and diagnostics in the fleet service."""
from __future__ import annotations

import json
import time
import types

import pytest

from clcvision.acquisition import emulators as E
from clcvision.acquisition import gige_adapter, usbscan
from clcvision.acquisition.folder import WatchFolderDriver
from clcvision.acquisition.insight import InSightDriver
from clcvision.acquisition.netcam import NetCamDriver
from clcvision.acquisition.registry import DriverRegistry
from clcvision.fleet import FleetServiceImpl, finder
from clcvision.model.camera import BindingState, CameraIdentity, CameraInfo, DriverInfo, IdentityStrength
from clcvision.runtime.services import ServiceError

STATION = "st1"
CIC = {"vendor": "Cognex", "model": "CIC-5000-20G", "serial": "1A9900001", "mac": "00:d0:24:00:00:01",
       "ip": "169.254.10.7", "subnet": "255.255.0.0", "interface_ip": "192.168.10.1", "interface_mask": "255.255.255.0"}
BASLER = {"vendor": "Basler", "model": "acA2440-20gm", "serial": "40112233", "mac": "00:30:53:12:34:56",
          "ip": "192.168.10.21", "subnet": "255.255.255.0", "interface_ip": "192.168.10.1",
          "interface_mask": "255.255.255.0"}
DAHENG_ROW = {"instance_id": r"USB\VID_2BA2&PID_4D55\FCS22050123", "name": "MER2-503-36U3M",
              "hardware_ids": [r"USB\VID_2BA2&PID_4D55"], "compatible_ids": [r"USB\Class_EF&SubClass_05&Prot_00"],
              "service": "", "problem": 28}


class Audit:
    def __init__(self, refuse=()):
        self.events, self.refuse = [], set(refuse)

    def log(self, event, user, details):
        if event in self.refuse:
            raise RuntimeError("audit store full")
        self.events.append((event, user, details))


class SlowDriver:
    driver_id = "pylon"

    def info(self):
        return DriverInfo(driver_id="pylon", label="slow", installed=True, ready=True)

    def discover(self):
        time.sleep(10)
        return []

    def open(self, serial):
        raise AssertionError


class TwinDriver:
    """A GenTL producer that sees the same Basler camera as the GigE driver (one card, two drivers)."""
    driver_id = "gentl"

    def info(self):
        return DriverInfo(driver_id="gentl", label="GenTL producers", installed=True, ready=True)

    def discover(self):
        ident = CameraIdentity(serial="40112233", vendor="Basler", model="acA2440-20gm", driver_id="gentl",
                               mac="00:30:53:12:34:56", ip="192.168.10.21", strength=IdentityStrength.STRONG,
                               production_allowed=True)
        return [CameraInfo(identity=ident, reachable=True, status="ok", details={"tl_type": "GEV"})]

    def open(self, serial):
        raise AssertionError


@pytest.fixture()
def world(tmp_path, monkeypatch):
    gige = E.FakeGigEDiscovery([dict(CIC), dict(BASLER)])
    gige_adapter.set_discovery_module(gige)
    monkeypatch.setattr(usbscan, "_setupapi_rows", lambda: [dict(DAHENG_ROW)])
    monkeypatch.setenv("CLCV_GENTL_SEARCH", "0")
    rtsp = E.FakeRtspServer(user="op", password="pw").start()
    cam = E.FakeOnvifCamera(rtsp_url=rtsp.url, host="127.0.0.2").start()
    ins = E.FakeInSightServer().start()
    w = types.SimpleNamespace(gige=gige, rtsp=rtsp, onvif=cam, insight=ins, tmp=tmp_path)
    yield w
    gige_adapter.set_discovery_module(None)
    rtsp.stop()
    cam.stop()
    ins.stop()


def make_fleet(w, *, extra=(), audit=None):
    settings = types.SimpleNamespace(data_dir=w.tmp, station_id=STATION, allow_weak_production=False)
    fleet_dir = w.tmp / "fleet"
    drivers = [E.FakeGigEDriver(w.gige), NetCamDriver(fleet_dir / "network_cameras.json"),
               InSightDriver(fleet_dir / "insight_cameras.json"), WatchFolderDriver(fleet_dir / "watch_folders.json"),
               *extra]
    audit = audit or Audit()
    fleet = FleetServiceImpl(settings, DriverRegistry(settings, drivers=drivers), audit=audit)
    fleet.find_options = {"onvif_target": ("127.0.0.2", w.onvif.discovery_port)}
    return fleet, audit


def by_status(result):
    out = {}
    for c in result["cards"]:
        out.setdefault(c["status"], []).append(c)
    return out


def test_find_returns_one_card_per_camera_of_every_kind_within_3_s(world):
    fleet, _ = make_fleet(world, extra=[TwinDriver()])
    t0 = time.monotonic()
    res = fleet.find_cameras(STATION)
    assert time.monotonic() - t0 < 3.8
    st = by_status(res)
    cic = st["wrong-subnet"][0]
    assert cic["serial"] == "1A9900001" and cic["actions"] == ["fix-ip"]
    assert cic["fix_ip"]["suggested_ip"].startswith("192.168.10.") and cic["fix_ip"]["current_ip"] == "169.254.10.7"
    basler = [c for c in res["cards"] if c["serial"] == "40112233"]
    assert len(basler) == 1 and basler[0]["driver"] == "gentl" and basler[0]["also_seen_by"]   # maker path preferred
    assert basler[0]["kind"] == "gige" and basler[0]["status"] == "ready" and "use" in basler[0]["actions"]
    onv = st["needs-login"][0]
    assert onv["kind"] == "onvif" and onv["onvif"]["xaddr"] == world.onvif.xaddr and onv["actions"] == ["add-onvif"]
    usb = st["needs-driver"][0]
    assert usb["vendor"] == "Daheng Imaging" and "Install" in usb["install"]["steps"][0] and usb["install"]["link"]
    assert res["gige"]["available"] is True and res["summary"]["attention"] >= 3
    assert {d["driver_id"] for d in res["drivers"]} >= {"gige", "netcam", "insight", "folder", "gentl"}


def test_a_slow_driver_does_not_hold_up_find(world):
    fleet, _ = make_fleet(world, extra=[SlowDriver()])
    t0 = time.monotonic()
    res = fleet.find_cameras(STATION)
    assert time.monotonic() - t0 < 4.2
    slow = next(d for d in res["drivers"] if d["driver_id"] == "pylon")
    assert slow["ok"] is False and any(c["serial"] == "40112233" for c in res["cards"])


def test_fix_ip_validates_audits_first_and_the_camera_becomes_ready(world):
    fleet, audit = make_fleet(world)
    fleet.find_cameras(STATION)
    with pytest.raises(ServiceError) as exc:
        fleet.force_gige_ip(CIC["mac"], "10.0.0.5", "255.255.255.0", "eng")
    assert exc.value.code == "bad-ip" and world.gige.force_calls == []
    with pytest.raises(ServiceError):
        fleet.force_gige_ip(CIC["mac"], "192.168.10.21", "255.255.255.0", "eng")      # taken by the Basler
    with pytest.raises(ServiceError):
        fleet.force_gige_ip(CIC["mac"], "192.168.10.1", "255.255.255.0", "eng")       # the PC itself
    out = fleet.force_gige_ip(CIC["mac"], "192.168.10.200", "255.255.255.0", "eng")
    assert out["ok"] is True and out["temporary"] is True
    assert world.gige.force_calls == [{"mac": CIC["mac"], "ip": "192.168.10.200", "subnet": "255.255.255.0",
                                       "gateway": "0.0.0.0", "interface_ip": "192.168.10.1"}]
    names = [e[0] for e in audit.events]
    assert names.index("fleet.gige_force_ip") < names.index("fleet.gige_force_ip_result")
    cic = next(c for c in fleet.find_cameras(STATION)["cards"] if c["serial"] == CIC["serial"])
    assert cic["status"] == "ready"


def test_fix_ip_is_not_sent_when_the_audit_refuses(world):
    fleet, _ = make_fleet(world, audit=Audit(refuse={"fleet.gige_force_ip"}))
    fleet.find_cameras(STATION)
    with pytest.raises((ServiceError, RuntimeError)):
        fleet.force_gige_ip(CIC["mac"], "192.168.10.200", "255.255.255.0", "eng")
    assert world.gige.force_calls == []


def test_manual_adds_never_return_or_audit_a_password(world):
    fleet, audit = make_fleet(world)
    ip = fleet.add_ip_camera(world.rtsp.url, "rtsp", 5, "tech", station=STATION, cam_user="op", password="pw")
    assert ip["reachable"] is True and ip["card"]["status"] == "ready" and ip["card"]["kind"] == "ip"
    # the ONVIF stand-in streams from the same RTSP server: adding that address again is refused (QA 2026-11-25)
    fleet._registry.driver("netcam").remove(ip["camera"]["serial"])
    onv = fleet.add_onvif_camera(world.onvif.xaddr, "admin", "secret", "", "tech", station=STATION)
    assert onv["camera"]["onvif"]["manufacturer"] == "FakeVision" and onv["profiles"][0]["token"] == "main"
    ins = fleet.add_insight_camera("127.0.0.1", "admin", "", "", "tech", station=STATION, port=world.insight.port)
    assert ins["card"]["unproven"] is True and ins["card"]["production"] is False
    folder = world.tmp / "drop"
    folder.mkdir()
    fo = fleet.add_watch_folder(str(folder), "*.png", "drop", "eng", station=STATION)
    assert fo["card"]["kind"] == "folder" and fo["card"]["identity"] == "weak"
    blob = json.dumps([ip, onv, ins, fo, fleet.find_cameras(STATION), fleet.cameras()], default=str) + \
        json.dumps(audit.events, default=str)
    assert '"pw"' not in blob and "secret" not in blob
    with pytest.raises(ServiceError) as exc:
        fleet.add_onvif_camera(world.onvif.xaddr, "admin", "bad", "", "tech")
    assert exc.value.code == "onvif-login"
    with pytest.raises(ServiceError) as exc:
        fleet.add_insight_camera("127.0.0.1", "admin", "bad", "", "tech", port=world.insight.port, replace=True)
    assert exc.value.code == "insight-login"
    fleet.close_all()


def test_gige_by_ip_and_unknown_address(world):
    fleet, _ = make_fleet(world)
    assert fleet.probe_gige_ip("192.168.10.21")["serial"] == "40112233"
    assert finder.load_gige_ips(world.tmp) == []
    out = fleet.add_gige_by_ip("192.168.10.21", "tech", station=STATION)
    assert out["device"]["serial"] == "40112233" and finder.load_gige_ips(world.tmp) == ["192.168.10.21"]
    with pytest.raises(ServiceError) as exc:
        fleet.add_gige_by_ip("192.168.10.99", "tech")
    assert exc.value.code == "gige-no-answer"
    with pytest.raises(ServiceError):
        fleet.add_gige_by_ip("not-an-ip", "tech")


def test_use_test_picture_and_diagnostics_for_an_in_sight(world):
    fleet, _ = make_fleet(world)
    serial = fleet.add_insight_camera("127.0.0.1", "admin", "", "", "tech", port=world.insight.port)["camera"]["serial"]
    b = fleet.use_for_station(STATION, "main", serial, "eng")
    assert b.state == BindingState.PENDING
    frame = fleet.grab(STATION, "main", 2000)
    assert frame.image.size and frame.meta["fresh"] is True
    d = fleet.diagnostics(serial)
    checks = {c["label"]: c["verdict"] for c in d["checks"]}
    assert checks["Login"] == "ok" and checks["Online"] == "ok" and checks["Proven"] == "warn"
    card = next(c for c in fleet.find_cameras(STATION)["cards"] if c["serial"] == serial)
    assert card["status"] == "bound" and "remove" not in card["actions"]
    with pytest.raises(ServiceError) as exc:
        fleet.remove_source(serial, "tech")
    assert exc.value.code == "camera-bound"
    fleet.close_all()


def test_diagnostics_per_kind(world):
    fleet, _ = make_fleet(world)
    fleet.find_cameras(STATION)
    g = {c["label"]: c for c in fleet.diagnostics(BASLER["serial"])["checks"]}
    assert g["Subnet"]["verdict"] == "ok" and g["Firewall"]["verdict"] == "ok" and "Packet loss" in g
    ip = fleet.add_ip_camera(world.rtsp.url, "rtsp", 5, "tech", cam_user="op", password="pw")["camera"]["serial"]
    labels = {c["label"] for c in fleet.diagnostics(ip)["checks"]}
    assert {"Connection", "Connect + first picture", "Identity"} <= labels
    folder = world.tmp / "drop"
    folder.mkdir()
    fo = fleet.add_watch_folder(str(folder), "*.png", "drop", "eng")["camera"]["serial"]
    f = {c["label"]: c["verdict"] for c in fleet.diagnostics(fo)["checks"]}
    assert f["Folder"] == "ok" and f["Last file"] == "unknown"
    assert fleet.remove_source(fo, "tech") is True and fleet.remove_source(ip, "tech") is True
    with pytest.raises(ServiceError):
        fleet.remove_source(BASLER["serial"], "tech")            # found, not added by hand
    fleet.close_all()


def test_gige_adapter_without_the_gige_package(world, monkeypatch):
    gige_adapter.set_discovery_module(None)
    monkeypatch.setattr(gige_adapter.importlib, "import_module", lambda name: (_ for _ in ()).throw(ImportError("x")))
    ok, reason = gige_adapter.available()
    assert ok is False and "not part of this build" in reason
    assert gige_adapter.scan() == [] and gige_adapter.scan_ip("1.2.3.4") is None
    fleet, _ = make_fleet(world)
    with pytest.raises(ServiceError) as exc:
        fleet.add_gige_by_ip("192.168.10.21", "tech")
    assert exc.value.code == "gige-unavailable"


def test_check_new_ip_rules():
    ok = gige_adapter.check_new_ip("192.168.10.50", "255.255.255.0", "192.168.10.1", "255.255.255.0", set())
    assert ok == []
    assert gige_adapter.check_new_ip("192.168.10.255", "255.255.255.0", "192.168.10.1", "255.255.255.0")
    assert gige_adapter.check_new_ip("192.168.10.50", "255.255.0.0", "192.168.10.1", "255.255.255.0")
    assert gige_adapter.check_new_ip("x", "255.255.255.0", None, None)


def test_usb_scan_classifies_usb3_vision_without_driver():
    rows = [dict(DAHENG_ROW),
            {"instance_id": r"USB\VID_046D&PID_0825\X", "name": "Logitech webcam", "hardware_ids": [r"USB\VID_046D&PID_0825"],
             "compatible_ids": [r"USB\Class_EF&SubClass_02&Prot_01"], "service": "usbvideo", "problem": 0}]
    found = usbscan.scan_usb(rows)
    assert len(found) == 1 and found[0]["u3v"] and found[0]["needs_driver"] and found[0]["usb_serial"] == "FCS22050123"
    h = usbscan.help_for("Basler", needs_driver=True)
    assert "pylon" in h["software"] and h["link"].startswith("https://")
    assert isinstance(usbscan._setupapi_rows(), list)           # real SetupAPI call: read-only, works on any PC
