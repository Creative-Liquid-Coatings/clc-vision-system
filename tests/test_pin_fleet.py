"""Lane PIN, fleet side: reopen detection, the cheap imaging read-back and the write-back of changed settings, and a
station default for every bound camera (2026-11-25)."""
from __future__ import annotations

import types

import pytest

from clcvision.acquisition.base import AppliedSettings
from clcvision.fleet.service import ServiceError
from tests.test_fix_fleet import INITIAL, CtlDriver, CtlHandle, free_main, profile
from tests.test_fleet_service import STATION, make


class PinHandle(CtlHandle):
    """A camera handle with the USB handle's lane PIN calls (uvc.UVCStreamHandle)."""

    reconnects = 0
    fail = False

    def imaging_readback(self):
        return {"features": dict(self.driver.state), "controls": {}}

    def restore_controls(self, features):
        if self.fail:
            raise OSError("The device is not connected")
        self.driver.restored.append(dict(features))
        self.driver.state.update(features)
        return AppliedSettings(dict(features), dict(features), {}, "e" * 64)


class PinDriver(CtlDriver):
    def __init__(self):
        super().__init__()
        self.restored = []

    def open(self, serial):
        self.opens += 1
        return PinHandle(self, self.identity(serial))


@pytest.fixture()
def env(tmp_path):
    drv = PinDriver()
    fleet, audit, settings, registry = make(tmp_path, drv)
    fleet.discover()
    free_main(fleet)
    fleet.bind(STATION, "main", "CAM-A", "eng")
    yield types.SimpleNamespace(fleet=fleet, drv=drv, audit=audit)
    fleet.close_all()


def test_the_epoch_changes_whenever_the_camera_is_reopened(env):
    f = env.fleet
    assert f.camera_epoch("CAM-A") is None                      # not open: unknown
    f.apply_profile(STATION, "main", profile({"Gain": 1.0}))
    first = f.camera_epoch("CAM-A")
    assert first == (1, 0)
    f.apply_profile(STATION, "main", profile({"Gain": 2.0}))
    assert f.camera_epoch("CAM-A") == first                     # same handle
    handle = f._handles["CAM-A"]
    f._drop_handle("CAM-A", handle)                             # what a grab failure / the keeper does
    f.apply_profile(STATION, "main", profile({"Gain": 2.0}))
    assert f.camera_epoch("CAM-A") == (2, 0)
    f._handles["CAM-A"].reconnects = 3                          # the driver reopened it itself
    assert f.camera_epoch("CAM-A") == (2, 3)


def test_imaging_read_back_uses_the_open_handle_and_opens_only_when_asked(env):
    f = env.fleet
    assert f.imaging_readback("CAM-A") is None                  # never opens a camera for the per-trigger check
    got = f.imaging_readback("CAM-A", open=True)                # before a full write: look at it as found
    assert got["features"]["ExposureTime"] == INITIAL["ExposureTime"]
    assert env.drv.opens == 1
    assert f.imaging_readback("NOPE", open=True) is None


def test_restore_writes_through_the_handle_without_replacing_its_profile(env):
    f = env.fleet
    f.apply_profile(STATION, "main", profile({"Gain": 1.0}))
    applied = f.restore_imaging(STATION, "main", {"ExposureTime": 5000.0})
    assert applied.ok and env.drv.restored == [{"ExposureTime": 5000.0}]
    last = f._state.cameras["CAM-A"].last_profile
    assert last is not None and last.get("imaging_class") == "test"   # the fleet's last-profile record is kept


def test_a_failed_restore_drops_the_handle_and_says_so(env):
    f = env.fleet
    f.apply_profile(STATION, "main", profile({"Gain": 1.0}))
    f._handles["CAM-A"].fail = True
    with pytest.raises(ServiceError):
        f.restore_imaging(STATION, "main", {"ExposureTime": 5000.0})
    assert "CAM-A" not in f._handles                            # reopened (and written in full) next time


def test_a_driver_without_write_back_returns_none(tmp_path):
    drv = CtlDriver()
    fleet, *_ = make(tmp_path, drv)
    fleet.discover()
    free_main(fleet)
    fleet.bind(STATION, "main", "CAM-A", "eng")
    fleet.apply_profile(STATION, "main", profile({"Gain": 1.0}))
    assert fleet.imaging_readback("CAM-A") is None
    assert fleet.restore_imaging(STATION, "main", {"Gain": 1.0}) is None
    fleet.close_all()


def test_every_bound_camera_gets_a_station_default_at_its_first_open(env):
    rec = env.fleet._state.cameras["CAM-A"]
    rec.station_default = None                                  # an older fleet.json
    rec.last_profile = {"ok": True}                             # No.102 had written its pan / tilt / zoom to it
    env.fleet.apply_profile(STATION, "main", profile({"Pan": 10}))
    d = env.fleet.station_default("CAM-A")
    assert d["count"] >= 1 and d["features"]["ExposureTime"] == INITIAL["ExposureTime"]
    assert "Pan" not in d["features"]
