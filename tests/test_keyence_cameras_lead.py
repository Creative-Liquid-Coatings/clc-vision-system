"""Lead integration of the camera lanes (2026-11-25): per-camera grab budget (In-Sight, watch folder) and GigE
diagnostics through the fleet's open handle."""
from __future__ import annotations

import threading
from types import SimpleNamespace

import numpy as np

from clcvision.acquisition.base import Frame
from clcvision.acquisition.folder import DEFAULT_WAIT_MS, WatchFolderHandle
from clcvision.acquisition.insight import InSightHandle
from clcvision.fleet.service import FleetServiceImpl, _min_grab_ms
from clcvision.fleet.sources import CameraSourcesMixin, _accepts
from clcvision.runtime.station import StationServiceImpl


class SlowHandle:
    min_grab_timeout_ms = 6000

    def __init__(self):
        self.asked = []

    def grab(self, timeout_ms=1000):
        self.asked.append(timeout_ms)
        return Frame(np.zeros((2, 2), np.uint8), 1, 0, "CAM-1")


def bare_fleet(handle):
    f = FleetServiceImpl.__new__(FleetServiceImpl)
    binding = SimpleNamespace(serial="CAM-1", key="s1/main")
    f._require_binding = lambda station, role: binding
    f._open_serial = lambda serial, key: handle
    f._serial_lock = lambda serial: threading.RLock()
    f._remember = lambda key, frame: None
    f._lock = threading.Lock()
    f._handles = {"CAM-1": handle}
    return f


def test_a_slow_camera_gets_its_own_grab_budget():
    h = SlowHandle()
    f = bare_fleet(h)
    assert FleetServiceImpl.grab(f, "s1", "main", timeout_ms=1000).camera_serial == "CAM-1"
    assert FleetServiceImpl.grab(f, "s1", "main", timeout_ms=9000).camera_serial == "CAM-1"
    assert h.asked == [6000, 9000]
    assert FleetServiceImpl.grab_budget_ms(f, "s1", "main", 1000) == 6000
    assert _min_grab_ms(object()) == 0 and _min_grab_ms(SimpleNamespace(min_grab_timeout_ms="x")) == 0


def test_the_station_hang_guard_follows_the_budget():
    budgets = {"main": 1000, "insight": 6000}
    st = SimpleNamespace(_fleet=SimpleNamespace(grab_budget_ms=lambda station, role, t: budgets[role]), _station_id="s1")
    assert StationServiceImpl._grab_wait_s(st, "main", 1000) == 6.0               # unchanged: time + 5 s
    assert StationServiceImpl._grab_wait_s(st, "insight", 1000) == 17.0           # twice its budget + 5 s
    plain = SimpleNamespace(_fleet=SimpleNamespace(), _station_id="s1")
    assert StationServiceImpl._grab_wait_s(plain, "main", 2500) == 7.5


def test_in_sight_and_watch_folders_declare_their_budget():
    assert InSightHandle.min_grab_timeout_ms >= 5000
    h = WatchFolderHandle.__new__(WatchFolderHandle)
    h._cfg = {"wait_ms": 12000}
    assert h.min_grab_timeout_ms == 12000
    h._cfg = {}
    assert h.min_grab_timeout_ms == DEFAULT_WAIT_MS


def test_gige_diagnostics_use_the_open_handle_under_the_camera_lock():
    calls = []
    lock = threading.RLock()

    class Drv:
        def diagnose(self, serial, *, frames=5, timeout_ms=2000, jumbo=True, handle=None):
            calls.append((serial, frames, jumbo, handle, lock._is_owned()))
            return {"verdicts": []}

    handle = object()
    rec = SimpleNamespace(identity=SimpleNamespace(driver_id="gige", model="m", vendor="v", serial="S1"), details={})
    f = SimpleNamespace(_lock=threading.Lock(), _require_record=lambda s: rec, _handles={"S1": handle},
                        _state=SimpleNamespace(bindings={}), _registry=SimpleNamespace(driver=lambda d: Drv()),
                        _checks=lambda *a: [], _presence=lambda s, i: True, _serial_lock=lambda s: lock)
    out = CameraSourcesMixin.diagnostics(f, "S1")
    assert calls == [("S1", 3, False, handle, True)] and out["open"] is True
    assert _accepts(Drv().diagnose, "handle") and not _accepts(lambda serial: None, "handle")


# ---------------------------------------------------------------------------------------------- QA lane findings
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402

from clcvision.fleet.sources import plain_error  # noqa: E402
from clcvision.runtime.services import ServiceError  # noqa: E402
from tests.test_cams_fleet import STATION, make_fleet, world  # noqa: E402,F401 (fixture)


def test_adding_an_existing_camera_asks_before_replacing_it(world):  # noqa: F811
    fleet, audit = make_fleet(world)
    first = fleet.add_ip_camera(world.rtsp.url, "Line cam", 5, "tech", station=STATION, cam_user="op", password="pw")
    with pytest.raises(ServiceError) as exc:
        fleet.add_ip_camera(world.rtsp.url, "Other name", 5, "tech", station=STATION, cam_user="x", password="y")
    assert exc.value.code == "camera-exists" and "Line cam" in exc.value.message and "y" not in exc.value.message.split()
    again = fleet.add_ip_camera(world.rtsp.url, "Other name", 5, "tech", station=STATION, cam_user="op",
                                password="pw", replace=True)
    assert again["camera"]["name"] == "Other name" and again["camera"]["serial"] == first["camera"]["serial"]
    fleet.add_insight_camera("127.0.0.1", "admin", "", "", "tech", station=STATION, port=world.insight.port)
    with pytest.raises(ServiceError) as exc:
        fleet.add_insight_camera("127.0.0.1", "admin", "", "", "tech", station=STATION, port=world.insight.port)
    assert exc.value.code == "camera-exists" and "In-Sight at 127.0.0.1" in exc.value.message
    out = fleet.add_insight_camera("127.0.0.1", "admin", "", "renamed", "tech", station=STATION,
                                   port=world.insight.port, replace=True)
    assert out["camera"]["name"] == "renamed"
    fleet.close_all()


def test_camera_errors_are_plain_words():
    assert "did not answer" in plain_error(TimeoutError("timed out"))
    assert "refused the connection" in plain_error(ConnectionRefusedError(10061, "actively refused it"))
    assert "no route" in plain_error(OSError("[WinError 10065] A socket operation was attempted to an unreachable host"))
    assert plain_error(OSError("[WinError 10054] An existing connection was forcibly closed")) == "the camera closed the connection."
    assert plain_error(ValueError("ValueError: odd reply from the camera")) == "odd reply from the camera"
    assert "user name or password" in plain_error(RuntimeError("SOAP fault ter:NotAuthorized"))


def test_cameras_page_asks_before_replacing_an_existing_camera():
    js = (Path(__file__).resolve().parents[1] / "clcvision/web/static/js/page-cameras-add.js").read_text(encoding="utf-8")
    assert 'err.code === "camera-exists"' in js and "replace: true" in js
    assert 'sendOrReplace("/api/cameras/add/ip"' in js and 'sendOrReplace("/api/cameras/add/insight"' in js

