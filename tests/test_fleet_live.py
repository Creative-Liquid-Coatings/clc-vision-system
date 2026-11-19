"""Fleet live view and manual settings: shared streaming handle, controls, audit, release rules."""
import json
import time
import types

import numpy as np
import pytest

from clcvision.acquisition.base import AppliedSettings, Frame, FrameStatus
from clcvision.acquisition.registry import DriverRegistry
from clcvision.fleet import FleetServiceImpl
from clcvision.model.camera import CameraIdentity, CameraInfo, DriverInfo, IdentityStrength
from clcvision.runtime.services import ServiceError

SERIAL = "UVC-0123456789"


class StreamHandle:
    def __init__(self, identity):
        self.identity = identity
        self.closed = False
        self.applied = []
        self.seq = 0

    def latest(self, max_wait_ms=2000):
        self.seq += 1
        return Frame(image=np.full((20, 30, 3), 7, np.uint8), frame_id=self.seq, timestamp_ns=time.time_ns(),
                     camera_serial=self.identity.serial, status=FrameStatus.NON_PRODUCTION)

    def grab(self, timeout_ms=1000):
        return self.latest()

    def controls(self):
        return {"controls": {"Gain": {"min": 0, "max": 10, "step": 1, "default": 0, "value": 3, "auto": False,
                                      "auto_capable": False, "manual_capable": True}},
                "format": {"width": 30, "height": 20}}

    def apply_profile(self, profile):
        self.applied.append(dict(profile.features))
        return AppliedSettings(dict(profile.features), dict(profile.features), {}, "a" * 64)

    def close(self):
        self.closed = True


class StreamDriver:
    driver_id = "fakeusb"

    def __init__(self):
        self.handles = []

    def ident(self):
        return CameraIdentity(serial=SERIAL, vendor="ELP", model="HD USB Camera", driver_id=self.driver_id,
                              strength=IdentityStrength.WEAK, production_allowed=False)

    def info(self):
        return DriverInfo(self.driver_id, "Fake USB", True, True, production=False)

    def discover(self):
        return [CameraInfo(self.ident(), status="weak-identity")]

    def open(self, serial):
        handle = StreamHandle(self.ident())
        self.handles.append(handle)
        return handle


class Audit:
    def __init__(self):
        self.events = []

    def log(self, event, user, details=None):
        json.dumps(details)
        self.events.append((event, user, details))


def make(tmp_path):
    settings = types.SimpleNamespace(data_dir=tmp_path, station_id="station-1")
    driver = StreamDriver()
    audit = Audit()
    fleet = FleetServiceImpl(settings, DriverRegistry(settings, drivers=[driver]), audit)
    fleet.discover()
    return fleet, driver, audit


def test_preview_controls_set_and_release(tmp_path):
    fleet, driver, audit = make(tmp_path)
    first, second = fleet.preview(SERIAL), fleet.preview(SERIAL)
    assert first.image.shape == (20, 30, 3) and second.frame_id > first.frame_id
    assert len(driver.handles) == 1                                   # one open camera, reused
    info = fleet.controls(SERIAL)
    assert info["serial"] == SERIAL and info["model"] == "HD USB Camera" and info["controls"]["Gain"]["value"] == 3
    applied = fleet.set_controls(SERIAL, {"Gain": 5}, "tech")
    assert applied.ok and driver.handles[0].applied == [{"Gain": 5}]
    assert any(e[0] == "fleet.set_controls" and e[1] == "tech" for e in audit.events)
    assert fleet.release(SERIAL) is True and driver.handles[0].closed


def test_bound_camera_shares_its_handle_and_is_not_released(tmp_path):
    fleet, driver, audit = make(tmp_path)
    fleet.bind("station-1", "top", SERIAL, "tech")
    fleet.preview(SERIAL)
    frame = fleet.grab("station-1", "top")
    assert frame.status == FrameStatus.NON_PRODUCTION and len(driver.handles) == 1
    assert fleet.release(SERIAL) is False and not driver.handles[0].closed


def test_forget_removes_unbound_cameras_and_refuses_bound_ones(tmp_path):
    fleet, driver, audit = make(tmp_path)
    fleet.preview(SERIAL)
    assert fleet.forget(SERIAL, "tech") is True
    assert SERIAL not in fleet._state.cameras and driver.handles[0].closed
    assert any(e[0] == "fleet.forget" and e[1] == "tech" for e in audit.events)
    assert fleet.forget(SERIAL, "tech") is False
    fleet.discover()                                                  # still connected: it comes back
    fleet.bind("station-1", "top", SERIAL, "tech")
    with pytest.raises(ServiceError):
        fleet.forget(SERIAL, "tech")


def test_unknown_camera_is_a_service_error(tmp_path):
    fleet, driver, audit = make(tmp_path)
    with pytest.raises(ServiceError):
        fleet.preview("UVC-ffffffffff")
