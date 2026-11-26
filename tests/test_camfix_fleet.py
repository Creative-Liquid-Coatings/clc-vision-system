"""Lane CAMFIX: a look never marks a bound camera absent while it is open and delivering frames.

Live station 2026-11-26 02:18: Find cameras (POST /api/cameras/discover) answered after 3.25 s with no USB camera,
and the fleet marked every USB camera absent - the bound, open, streaming main HD Camera too - so the station was
NOT READY 2001 and Health yellow until the next Find. In Production that stops the line. A look that fails, or lists
no camera of a driver while one of its cameras streams, is a failed look: logged, the list kept, said plainly. A real
unplug (the frames stop) is still noticed.
"""
from __future__ import annotations

import json
import types

import numpy as np
import pytest

from clcvision.acquisition.base import AppliedSettings, Frame, FrameStatus
from clcvision.acquisition.common import CameraNotFoundError
from clcvision.acquisition.registry import DriverRegistry
from clcvision.acquisition.replay import ReplayDriver, SyntheticDriver
from clcvision.fleet import FleetServiceImpl
from clcvision.model.camera import (
    CameraIdentity,
    CameraInfo,
    CameraProfile,
    DriverInfo,
    IdentityStrength,
)

STATION = "station-1"


class Handle:
    def __init__(self, driver, identity):
        self.identity = identity
        self.driver = driver
        self.closed = False
        self.age = 0.05            # seconds since the newest frame (a 30 fps stream)
        self.error = None

    def liveness(self):
        return {"fps": 30.0, "last_frame_age_s": self.age, "error": self.error, "reconnects": 0,
                "control_lost": None, "streaming": not self.closed}

    def apply_profile(self, profile):
        mism = {k: (v, None) for k, v in profile.features.items() if k in self.driver.lacks}
        read_back = {k: v for k, v in profile.features.items() if k not in self.driver.lacks}
        return AppliedSettings(dict(profile.features), read_back, mism, "f" * 64)

    def grab(self, timeout_ms=1000):
        return Frame(image=np.full((48, 64, 3), 90, np.uint8), frame_id=1, timestamp_ns=1,
                     camera_serial=self.identity.serial, status=FrameStatus.OK)

    def close(self):
        self.closed = True


class Usb:
    """A USB-like driver ("uvc"): its look can fail, run out of time or list nothing."""

    driver_id = "uvc"

    def __init__(self):
        self.present = {"UVC-HD": "HD Camera", "UVC-WEB": "Integrated Webcam"}
        self.look = "ok"            # ok | empty | error
        self.handles = {}
        self.lacks: set[str] = set()

    def identity(self, serial):
        return CameraIdentity(serial=serial, vendor="USB", model=self.present.get(serial, serial),
                              driver_id="uvc", strength=IdentityStrength.STRONG, production_allowed=True)

    def info(self):
        return DriverInfo("uvc", "USB cameras", True, True)

    def discover(self):
        if self.look == "error":
            raise TimeoutError("the USB camera list did not answer within 3.0 s (busy PC)")
        if self.look == "empty":
            return []
        return [CameraInfo(self.identity(s), details={"name": n}) for s, n in sorted(self.present.items())]

    def open(self, serial):
        if serial not in self.present:
            raise CameraNotFoundError(serial)
        h = Handle(self, self.identity(serial))
        self.handles[serial] = h
        return h


class Audit:
    def __init__(self):
        self.events = []

    def log(self, event, user, details=None):
        json.dumps(details)
        self.events.append((event, user, details))


@pytest.fixture()
def env(tmp_path):
    usb = Usb()
    settings = types.SimpleNamespace(data_dir=tmp_path, station_id=STATION)
    registry = DriverRegistry(settings, drivers=[SyntheticDriver(), ReplayDriver(tmp_path), usb])
    audit = Audit()
    fleet = FleetServiceImpl(settings, registry, audit)
    fleet.discover()
    fleet.bind(STATION, "side", "UVC-HD", "eng")
    assert fleet.grab(STATION, "side").image is not None            # open and streaming
    yield types.SimpleNamespace(fleet=fleet, usb=usb, audit=audit, registry=registry)
    fleet.close_all()


def present(fleet, serial):
    return next(c for c in fleet.cameras() if c["serial"] == serial)["present"]


def test_a_usb_look_that_lists_nothing_while_the_main_camera_streams_is_a_failed_look(env):
    env.usb.look = "empty"                    # the live failure: the look ran out of time and listed nothing
    env.fleet.discover()
    assert present(env.fleet, "UVC-HD") is True
    assert present(env.fleet, "UVC-WEB") is True                      # kept as it was too: nothing was looked at
    notes = env.fleet.look_notes()
    assert notes and notes[0]["failed"] and "no camera was marked unplugged" in notes[0]["text"]
    env.usb.look = "ok"
    env.fleet.discover()
    assert env.fleet.look_notes() == []                               # a good look clears the note


def test_a_usb_look_that_fails_keeps_every_camera(env):
    env.usb.look = "error"
    env.fleet.discover()
    assert present(env.fleet, "UVC-HD") is True and present(env.fleet, "UVC-WEB") is True
    assert "did not answer" in env.fleet.look_notes()[0]["text"]


def test_ten_finds_in_a_row_with_slow_looks_never_lose_the_main_camera(env):
    for i in range(10):
        env.usb.look = ("empty", "error", "ok")[i % 3]
        env.fleet.discover()
        assert present(env.fleet, "UVC-HD") is True, i


def test_a_look_that_misses_only_the_streaming_camera_keeps_it_and_says_so(env):
    del env.usb.present["UVC-HD"]             # the look lists the webcam but not the open, streaming main camera
    env.fleet.discover()
    assert present(env.fleet, "UVC-HD") is True
    assert "kept as connected" in env.fleet.look_notes()[0]["text"]


def test_a_real_unplug_is_still_noticed(env):
    h = env.usb.handles["UVC-HD"]
    del env.usb.present["UVC-HD"]
    h.age, h.error = 4.0, "the camera stopped delivering frames"     # unplugged: the frames stop
    env.fleet.discover()
    assert present(env.fleet, "UVC-HD") is False
    assert present(env.fleet, "UVC-WEB") is True


def test_an_unplug_of_the_only_usb_camera_is_noticed_when_its_frames_stop(env):
    env.usb.present = {}
    h = env.usb.handles["UVC-HD"]
    h.age, h.error = 3.0, "the camera stopped delivering frames"
    env.fleet.discover()
    assert present(env.fleet, "UVC-HD") is False


def test_the_plug_watch_finds_an_unplugged_idle_camera(env):
    del env.usb.present["UVC-WEB"]            # not open: a look that does not list it means unplugged
    env.fleet.discover()
    assert present(env.fleet, "UVC-WEB") is False


def test_a_camera_that_opens_or_gives_a_picture_is_present(env, tmp_path):
    env.usb.look = "empty"
    env.fleet.close_all()
    env.fleet._present.discard("UVC-HD")      # an older look said it is gone ...
    assert present(env.fleet, "UVC-HD") is False
    env.fleet.grab(STATION, "side")           # ... but it opens and streams: present, so the switcher takes it
    assert present(env.fleet, "UVC-HD") is True


def test_apply_profile_is_audited_once_per_change_of_state(env):
    env.usb.lacks = {"Hue", "Saturation"}
    prof = CameraProfile(role="side", imaging_class="p102", features={"Hue": 0, "Saturation": 64, "Gain": 2})
    for _ in range(12):                       # the station's 5 s readiness retry for a minute
        env.fleet.apply_profile(STATION, "side", prof)
    rows = [e for e in env.audit.events if e[0] == "fleet.apply_profile"]
    assert len(rows) == 1 and rows[0][2]["ok"] is False
    env.usb.lacks = set()                     # the state changed: one more row
    env.fleet.apply_profile(STATION, "side", prof)
    env.fleet.apply_profile(STATION, "side", prof)
    assert len([e for e in env.audit.events if e[0] == "fleet.apply_profile"]) == 2
