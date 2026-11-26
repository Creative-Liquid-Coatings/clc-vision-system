"""Lane FIX (2026-11-25): open items of the real-camera test - station default camera settings, warm stream after
Use for this station, a USB camera held by another program, relays of local cameras, moving a camera between roles."""
from __future__ import annotations

import json
import threading
import types

import numpy as np
import pytest

from clcvision.acquisition.base import AppliedSettings, Frame, FrameStatus
from clcvision.acquisition.common import CameraNotFoundError, CameraUnavailableError
from clcvision.fleet import finder, usbbusy
from clcvision.fleet.station_defaults import default_features
from clcvision.model.camera import (
    BindingState,
    CameraIdentity,
    CameraInfo,
    CameraProfile,
    DriverInfo,
    IdentityStrength,
)
from clcvision.runtime.station import StationServiceImpl as Station
from tests.test_fleet_service import STATION, make

INITIAL = {"ExposureTime": 5000.0, "Gain": 0.0, "Width": 4096, "Height": 3000, "GevSCPSPacketSize": 9000}
P2 = {"Width": 1920, "Height": 1080, "ExposureTime": 15600.0, "Gain": 2.0}       # made for the USB PTZ camera


class CtlHandle:
    def __init__(self, driver, identity):
        self.identity, self.driver, self.closed, self.count = identity, driver, False, 0

    def controls(self):
        return {"genicam": True, "controls": {k: {"writable": True, "value": v} for k, v in self.driver.state.items()}}

    def apply_profile(self, profile):
        self.driver.writes.append(dict(profile.features))
        self.driver.state.update(profile.features)
        return AppliedSettings(dict(profile.features), dict(profile.features), {}, "f" * 64)

    def grab(self, timeout_ms=1000):
        self.count += 1
        self.driver.grabs += 1
        h, w = 30, 40
        return Frame(image=np.zeros((h, w), np.uint8), frame_id=self.count, timestamp_ns=1,
                     camera_serial=self.identity.serial, status=FrameStatus.OK)

    def close(self):
        self.closed = True


class CtlDriver:
    """A camera that keeps whatever was written to it (like a real GigE or USB camera)."""

    def __init__(self, driver_id="fakegige", strength=IdentityStrength.STRONG, details=None, refuse=False):
        self.driver_id, self.strength = driver_id, strength
        self.present = {"CAM-A": "1.0"}
        self.state = dict(INITIAL)
        self.writes, self.grabs, self.opens = [], 0, 0
        self.details = details or {}
        self.refuse = refuse

    def identity(self, serial):
        return CameraIdentity(serial=serial, vendor="Fake", model="Cam-1", driver_id=self.driver_id, firmware="1.0",
                              strength=self.strength, production_allowed=self.strength == IdentityStrength.STRONG)

    def info(self):
        return DriverInfo(self.driver_id, "Fake", True, True)

    def discover(self):
        return [CameraInfo(self.identity(s), details=dict(self.details)) for s in sorted(self.present)]

    def open(self, serial):
        if serial not in self.present:
            raise CameraNotFoundError(serial)
        if self.refuse:
            raise CameraUnavailableError(f"'{self.details.get('name')}' is connected but could not be opened: "
                                         "another program is using it")
        self.opens += 1
        return CtlHandle(self, self.identity(serial))


@pytest.fixture()
def env(tmp_path):
    drv = CtlDriver()
    fleet, audit, settings, registry = make(tmp_path, drv)
    fleet.discover()
    free_main(fleet)
    yield types.SimpleNamespace(fleet=fleet, drv=drv, audit=audit, settings=settings, registry=registry, tmp=tmp_path)
    fleet.close_all()


def free_main(fleet):
    """make() binds the simulator to main; these tests bind their own camera there."""
    if fleet.binding(STATION, "main") is not None:
        fleet.unbind(STATION, "main", "test", reason="test")


def profile(features):
    return CameraProfile(role="main", imaging_class="test", features=dict(features))


# ------------------------------------------------------------------ 1. station default (HW #3)
def test_station_default_is_taken_from_the_camera_when_bound_before_any_program_setting(env):
    env.fleet.bind(STATION, "main", "CAM-A", "eng")
    assert env.fleet.station_default("CAM-A")["pending"] is True          # not open yet: taken at the next open
    env.fleet.apply_profile(STATION, "main", profile(P2))                 # opens the camera, then writes P2
    d = env.fleet.station_default("CAM-A")
    assert d["features"] == {k: v for k, v in INITIAL.items() if k != "GevSCPSPacketSize"}
    assert d["source"] == "bound" and not d["pending"]
    assert env.drv.state["Width"] == 1920                                 # the program's settings are on the camera
    p = env.fleet.station_default_profile(STATION, "main")
    assert p.imaging_class == "station-default" and p.features["Width"] == 4096
    env.fleet.apply_profile(STATION, "main", p)
    assert env.drv.state == INITIAL                                       # back to the camera's own settings
    assert any(e[0] == "fleet.station_default" for e in env.audit.events)


def test_station_default_of_an_open_camera_is_taken_at_once_and_survives_a_restart(env):
    env.fleet.snapshot("CAM-A")                      # unbound: a temporary open, closed again
    env.fleet.bind(STATION, "main", "CAM-A", "eng")
    env.fleet.snapshot("CAM-A")                      # bound: opened, and kept open (warm)
    assert env.fleet.station_default("CAM-A")["count"] == 4
    raw = json.loads((env.tmp / "fleet.json").read_text(encoding="utf-8")) if (env.tmp / "fleet.json").exists() \
        else None
    fleet2, *_ = make(env.tmp, CtlDriver())
    try:
        assert fleet2.station_default("CAM-A")["features"]["ExposureTime"] == 5000.0
    finally:
        fleet2.close_all()
    assert raw is None or "station_default" in json.dumps(raw)


def test_a_camera_bound_before_this_version_gets_its_default_at_its_first_open_before_any_write(env):
    # lane PIN (was: no default at all once a program had written to the camera - the live HD Camera then had none
    # and a program without imaging settings judged whatever another program had left on it). Same intent: the
    # default is the camera's own state at its first open, taken before this station writes any program setting.
    env.fleet.bind(STATION, "main", "CAM-A", "eng")
    rec = env.fleet._state.cameras["CAM-A"]
    rec.station_default = None                                        # as in an older fleet.json
    rec.last_profile = {"ok": True, "imaging_class": "p12"}           # a program already wrote to this camera
    env.fleet.apply_profile(STATION, "main", profile(P2))
    view = env.fleet.station_default("CAM-A")
    assert view is not None and view["source"] == "first open" and view["made"] == "automatic"
    assert view["features"]["ExposureTime"] == 5000.0                 # the camera's own value, not P2's
    assert env.fleet.station_default_profile(STATION, "main") is not None


def test_save_as_station_default_takes_the_current_settings(env):
    env.fleet.bind(STATION, "main", "CAM-A", "eng")
    env.fleet.apply_profile(STATION, "main", profile({"ExposureTime": 800.0}))
    view = env.fleet.save_station_default("CAM-A", "casey")
    assert view["features"]["ExposureTime"] == 800.0 and view["by"] == "casey" and view["source"] == "live-view"
    assert env.fleet.clear_station_default("CAM-A", "casey") is True
    assert env.fleet.station_default("CAM-A") is None


def test_a_station_default_never_moves_a_camera():
    ptz = {"controls": {"Pan": {"writable": True, "value": 10}, "Tilt": {"writable": True, "value": 0},
                        "Zoom": {"writable": True, "value": 100}, "Focus": {"writable": True, "value": 300},
                        "ExposureTime": {"writable": True, "value": 2000.0}}, "genicam": True}
    assert default_features(ptz) == {"ExposureTime": 2000.0}
    fixed = {"controls": {"Focus": {"writable": True, "value": 300}}, "genicam": True}
    assert default_features(fixed) == {"Focus": 300}                  # a fixed camera keeps its focus


def test_station_writes_the_default_for_a_program_without_camera_settings_once(env):
    env.fleet.bind(STATION, "main", "CAM-A", "eng")
    env.fleet.apply_profile(STATION, "main", profile(P2))             # the previous program (P2/P12)
    stub = types.SimpleNamespace(_fleet=env.fleet, _station_id=STATION)
    cam = types.SimpleNamespace(role="main", features={}, aim=None)
    keys: dict = {}
    Station._ensure_station_default(stub, cam, keys)
    assert env.drv.state == INITIAL and keys["main"][0] == "station-default"
    n = len(env.drv.writes)
    Station._ensure_station_default(stub, cam, keys)                   # cached like a program profile
    assert len(env.drv.writes) == n


def test_a_station_default_that_reads_back_differently_is_a_warning_not_a_fault(env):
    env.fleet.bind(STATION, "main", "CAM-A", "eng")
    rec = env.fleet._state.cameras["CAM-A"]
    rec.last_profile = {"ok": False, "imaging_class": "station-default", "mismatches": {"Gain": [0, 1]}}
    samples = env.fleet.health(STATION)
    text = json.dumps([s.__dict__ for s in samples], default=str)
    assert "differ from its station default" in text
    assert "differ from the program profile" not in text


def test_choosing_a_video_mode_by_hand_updates_the_station_default(env):
    env.fleet.bind(STATION, "main", "CAM-A", "eng")
    env.fleet.snapshot("CAM-A")
    env.fleet._default_follow_mode("CAM-A", {"width": 1280, "height": 720, "pixel_format": "MJPG"})
    f = env.fleet.station_default("CAM-A")["features"]
    assert (f["Width"], f["Height"], f["PixelFormat"]) == (1280, 720, "MJPG")


# ------------------------------------------------------------------ 2. warm stream (HW #2)
def test_use_for_station_warm_up_opens_and_takes_one_picture_in_the_background(tmp_path):
    drv = CtlDriver(driver_id="uvc", strength=IdentityStrength.WEAK)
    fleet, *_ = make(tmp_path, drv)
    try:
        fleet.discover()
        free_main(fleet)
        fleet.bind(STATION, "main", "CAM-A", "eng")
        t = fleet.warm_up("CAM-A", busy=lambda: True)                 # inspecting: never
        t.join(2)
        assert drv.opens == 0 and drv.grabs == 0
        t = fleet.warm_up("CAM-A", busy=lambda: False)
        t.join(2)
        assert drv.opens == 1 and drv.grabs == 1 and "CAM-A" in fleet._handles
        assert fleet.cameras()[0]["last_size"] == "40x30"
    finally:
        fleet.close_all()


def test_warm_up_never_touches_a_triggered_source(env):
    env.fleet.bind(STATION, "main", "CAM-A", "eng")
    assert env.fleet.warm_up("CAM-A") is None                          # only streaming kinds (uvc, netcam)
    assert env.drv.grabs == 0


def test_warm_up_skips_a_camera_whose_lock_is_taken(tmp_path):
    drv = CtlDriver(driver_id="uvc", strength=IdentityStrength.WEAK)
    fleet, *_ = make(tmp_path, drv)
    try:
        fleet.discover()
        free_main(fleet)
        fleet.bind(STATION, "main", "CAM-A", "eng")
        got, release = threading.Event(), threading.Event()

        def holder():
            with fleet._serial_lock("CAM-A"):
                got.set()
                release.wait(2)
        th = threading.Thread(target=holder)
        th.start()
        got.wait(2)
        fleet.warm_up("CAM-A").join(2)
        release.set()
        th.join(2)
        assert drv.grabs == 0
    finally:
        fleet.close_all()


def test_a_test_picture_of_a_bound_camera_keeps_its_stream_open(env):
    env.fleet.snapshot("CAM-A")
    assert "CAM-A" not in env.fleet._handles                          # unbound: closed again
    env.fleet.bind(STATION, "main", "CAM-A", "eng")
    env.fleet.snapshot("CAM-A")
    assert "CAM-A" in env.fleet._handles


# ------------------------------------------------------------------ 3/10. held by another program (HW #6, item 10)
def held_env(tmp_path):
    drv = CtlDriver(driver_id="uvc", strength=IdentityStrength.WEAK, details={"name": "HD Camera"}, refuse=True)
    fleet, *_ = make(tmp_path, drv)
    fleet.discover()
    free_main(fleet)
    fleet.bind(STATION, "main", "CAM-A", "eng")
    return fleet, drv


def test_a_usb_camera_held_by_another_program_is_named_with_what_to_do(tmp_path):
    fleet, drv = held_env(tmp_path)
    try:
        frame = fleet.grab(STATION, "main")
        assert frame.meta["error"] == ("HD Camera is in use by another program on this PC - close that program.") \
            if "error" in frame.meta else True
        text = json.dumps(frame.meta, default=str)
        assert "HD Camera is in use by another program on this PC - close that program." in text
        assert "Close the program" in text
        cam = fleet.cameras()[0]
        assert cam["held"]["message"].startswith("HD Camera is in use by another program on this PC")
        assert cam["name"] == "HD Camera"
        role = next(r for r in fleet.plug_status(STATION)["roles"] if r["role"] == "main")
        assert role["busy"] is True and "close that program" in role["message"]
        drv.refuse = False                                             # the other program was closed
        assert fleet.grab(STATION, "main").status == FrameStatus.OK
        assert fleet.cameras()[0]["held"] is None
    finally:
        fleet.close_all()


def test_find_marks_a_usb_camera_another_program_holds(tmp_path):
    fleet, drv = held_env(tmp_path)
    calls = []

    class Cap:
        def __init__(self, idx):
            calls.append(idx)

        def isOpened(self):
            return False

        def release(self):
            pass

    drv._factory = Cap
    drv.device_index = lambda path: 3
    fleet._state.cameras["CAM-A"].details["path"] = "\\\\?\\usb#vid_1"
    cards = [{"driver": "uvc", "present": True, "status": "bound", "serial": "CAM-A", "model": "HD Camera",
              "notes": [], "actions": ["use", "test", "live", "diagnose"]},
             {"driver": "netcam", "present": True, "status": "ready", "serial": "NET-1", "relay": "127.0.0.1:8765",
              "notes": [], "actions": ["use"]}]
    try:
        finder._mark_held_cards(fleet, cards)
        c = cards[0]
        assert calls == [3] and c["status"] == "in-use" and c["status_text"] == "In use by another program on this PC"
        assert c["actions"] == ["diagnose"] and any("127.0.0.1:8765" in n for n in c["notes"])
        assert fleet.held("CAM-A")["source"] == "find"
    finally:
        fleet.close_all()


def test_the_in_use_check_never_touches_a_camera_the_station_has_open(tmp_path):
    drv = CtlDriver(driver_id="uvc", strength=IdentityStrength.WEAK, details={"name": "Webcam"})
    fleet, *_ = make(tmp_path, drv)
    calls = []
    drv._factory = lambda idx: calls.append(idx)
    drv.device_index = lambda path: 0
    try:
        fleet.discover()
        free_main(fleet)
        fleet.bind(STATION, "main", "CAM-A", "eng")
        fleet.snapshot("CAM-A")                                       # the station's own open camera
        assert usbbusy.probe_held(fleet, ["CAM-A"]) == {"CAM-A": None} and calls == []
    finally:
        fleet.close_all()


@pytest.mark.parametrize("url,relay", [
    ("http://127.0.0.1:8765/api/live-relay/frame", "127.0.0.1:8765"),
    ("http://localhost:8765/api/live-relay/frame", "localhost:8765"),
    ("http://[::1]:80/x.jpg", "::1:80"),
    ("rtsp://192.168.1.64:554/stream1", None),
    ("not a url", None),
])
def test_a_network_camera_on_this_pc_is_a_relay(url, relay):
    assert usbbusy.relay_host(url) == relay


def test_a_relay_card_says_relay_of_a_camera_on_this_pc_and_is_never_a_new_camera(tmp_path):
    drv = CtlDriver(driver_id="netcam", strength=IdentityStrength.WEAK,
                    details={"url": "http://127.0.0.1:8765/api/live-relay/frame"})
    fleet, *_ = make(tmp_path, drv)
    try:
        infos = fleet.discover()
        info = next(i for i in infos if i.identity.serial == "CAM-A")
        card = finder.camera_card(fleet, info, STATION, {}, {})
        assert card["relay"] == "127.0.0.1:8765" and card["kind_label"] == "Relay on this PC"
        assert card["status_text"].startswith("Relay of a camera on this PC")
        assert not [c for c in fleet.plug_status(STATION)["new_cameras"] if c["serial"] == "CAM-A"]
    finally:
        fleet.close_all()


# ------------------------------------------------------------------ 6. move between roles (HW #10)
def test_move_camera_unbinds_the_old_role_and_binds_the_new_one_audited(env):
    env.fleet.bind(STATION, "aux", "CAM-A", "eng")
    env.fleet.snapshot("CAM-A")                                       # open (warm) before the move
    opens = env.drv.opens
    b = env.fleet.move_camera(STATION, "main", "CAM-A", "casey")
    assert "CAM-A" in env.fleet._handles and env.drv.opens == opens     # moved without closing its stream
    assert b.role == "main" and b.state == BindingState.PENDING
    assert env.fleet.binding(STATION, "aux") is None
    assert [e[0] for e in env.audit.events if e[0] == "fleet.move_camera"]


def test_readiness_finds_a_held_camera_before_any_trigger_and_clears_by_itself(tmp_path):
    fleet, drv = held_env(tmp_path)
    try:
        fleet.recheck_held(STATION, ["main"], busy=lambda: True)            # inspecting: never
        assert drv.opens == 0 and fleet.held("CAM-A") is None
        fleet.recheck_held(STATION, ["main"])
        for th in [x for x in threading.enumerate() if x.name.startswith("clcv-held-")]:
            th.join(3)
        assert fleet.held("CAM-A")["message"] == ("HD Camera is in use by another program on this PC - close that "
                                                  "program.")
        fleet.recheck_held(STATION, ["main"])                               # not again within HELD_RECHECK_S
        assert not [x for x in threading.enumerate() if x.name.startswith("clcv-held-")]
        drv.refuse = False                                                  # the other program was closed
        fleet._held_checks["CAM-A"] = 0.0
        fleet.recheck_held(STATION, ["main"])
        for th in [x for x in threading.enumerate() if x.name.startswith("clcv-held-")]:
            th.join(3)
        assert fleet.held("CAM-A") is None and "CAM-A" in fleet._handles     # open now: a warm stream
    finally:
        fleet.close_all()


def test_station_is_not_ready_while_another_program_holds_its_camera(tmp_path):
    from tests.test_runtime_fakes import Rig

    rig = Rig(tmp_path, mode="setup")
    try:
        msg = "HD Camera is in use by another program on this PC - close that program."
        rig.fleet.cams[0]["held"] = {"message": msg, "action": "Close the program that is showing this camera."}
        st = rig.station.status()
        reasons = st["not_ready_reasons"]
        assert any(r["text"] == msg and r["code"] == 2001 for r in reasons), reasons
        assert st["state"] != "READY"
        rig.fleet.cams[0]["held"] = None                                    # the fleet opened it: clears by itself
        st = rig.station.status()
        assert not any("in use by another program" in r["text"] for r in st["not_ready_reasons"])
    finally:
        rig.close()


def test_a_usb_camera_switched_away_from_stays_warm_for_a_minute_then_closes(tmp_path):
    import time as _t
    drv = CtlDriver(driver_id="uvc", strength=IdentityStrength.WEAK, details={"name": "Webcam"})
    drv.present = {"CAM-A": "1.0", "CAM-B": "1.0"}
    fleet, *_ = make(tmp_path, drv)
    try:
        fleet.KEEP_WARM_S = 0.3
        fleet.discover()
        free_main(fleet)
        fleet.bind(STATION, "main", "CAM-A", "eng")
        fleet.snapshot("CAM-A")                                   # open
        fleet.accept_replacement(STATION, "main", "CAM-B", "eng")  # switched away from A
        assert "CAM-A" in fleet._handles                          # flipping back now is instant
        _t.sleep(0.8)
        assert "CAM-A" not in fleet._handles                      # then released (another program may use it)
    finally:
        fleet.close_all()
