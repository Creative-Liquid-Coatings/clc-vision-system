"""UVC (DirectShow) driver: bounded discovery, weak identity, safe profile order, fail-closed reads."""
import hashlib
import threading
import time

import cv2
import numpy as np
import pytest

from clcvision.acquisition.base import FrameStatus
from clcvision.acquisition.common import CameraNotFoundError
from clcvision.acquisition.uvc import UVCDriver, apply_uvc_profile
from clcvision.model.camera import CameraProfile, IdentityStrength

WB_DEFAULT = 4600.0


class FakeCapture:
    """DirectShow-like capture: logs writes, resets WB temperature when auto-WB is switched off."""

    released = []

    def __init__(self, index, opened=True, props=None, ignore=(), unsupported=()):
        self.index = index
        self.opened = opened
        self.log = []
        self.ignore = set(ignore)
        self.unsupported = set(unsupported)
        self.props = {cv2.CAP_PROP_FRAME_WIDTH: 640.0, cv2.CAP_PROP_FRAME_HEIGHT: 480.0,
                      cv2.CAP_PROP_FOURCC: float(cv2.VideoWriter_fourcc(*"YUY2")), cv2.CAP_PROP_AUTO_EXPOSURE: 1.0,
                      cv2.CAP_PROP_EXPOSURE: -6.0, cv2.CAP_PROP_AUTO_WB: 1.0, cv2.CAP_PROP_WB_TEMPERATURE: WB_DEFAULT,
                      cv2.CAP_PROP_GAIN: 1.0, cv2.CAP_PROP_AUTOFOCUS: 1.0, cv2.CAP_PROP_FOCUS: 0.0}
        self.props.update(props or {})
        self.read_ok = True

    def isOpened(self):
        return self.opened

    def getBackendName(self):
        return "DSHOW"

    def get(self, prop):
        return -1.0 if prop in self.unsupported else self.props.get(prop, -1.0)

    def set(self, prop, value):
        self.log.append((prop, value))
        if prop in self.unsupported or prop in self.ignore:
            return False
        if prop == cv2.CAP_PROP_AUTO_WB and value == 0.0:
            self.props[cv2.CAP_PROP_WB_TEMPERATURE] = WB_DEFAULT     # the DirectShow quirk
        self.props[prop] = float(value)
        return True

    def read(self):
        if not self.read_ok:
            return False, None
        return True, np.full((int(self.props[cv2.CAP_PROP_FRAME_HEIGHT]), int(self.props[cv2.CAP_PROP_FRAME_WIDTH]), 3),
                             50, np.uint8)

    def release(self):
        FakeCapture.released.append(self.index)


def factory_with(camera_index=1, **kwargs):
    made = {}

    def factory(index):
        cap = FakeCapture(index, opened=index == camera_index, **kwargs)
        made.setdefault(index, []).append(cap)
        return cap
    return factory, made


def test_real_discovery_is_bounded_and_weak():
    start = time.monotonic()
    cams = UVCDriver().discover()
    assert time.monotonic() - start < 3.5
    for cam in cams:                      # this machine may or may not have a webcam
        assert cam.identity.serial.startswith("UVC-") and len(cam.identity.serial) == 14
        assert cam.identity.strength == IdentityStrength.WEAK and cam.identity.production_allowed is False


def test_discovery_can_be_disabled(monkeypatch):
    monkeypatch.setenv("CLCV_UVC", "0")
    factory, made = factory_with()
    driver = UVCDriver(capture_factory=factory)
    assert driver.discover() == [] and made == {}
    assert driver.info().ready is False and "CLCV_UVC=0" in driver.info().notes


def test_hanging_probe_respects_budget_and_is_not_stacked():
    release = threading.Event()
    calls = []

    def stuck(index):
        calls.append(index)
        release.wait(10)
        return FakeCapture(index, opened=False)

    driver = UVCDriver(budget_s=0.3, capture_factory=stuck)
    try:
        start = time.monotonic()
        assert driver.discover() == []
        assert time.monotonic() - start < 1.0
        start = time.monotonic()
        assert driver.discover() == []                 # previous probe still stuck: no second probe
        assert time.monotonic() - start < 0.2 and calls == [0]
    finally:
        release.set()


def test_identity_is_hash_of_backend_index_resolution_and_captures_released():
    FakeCapture.released.clear()
    factory, made = factory_with(camera_index=1)
    cams = UVCDriver(capture_factory=factory).discover()
    assert len(cams) == 1
    expected = "UVC-" + hashlib.sha1(b"DSHOW|1|640x480").hexdigest()[:10]
    ident = cams[0].identity
    assert ident.serial == expected and ident.driver_id == "uvc" and ident.interface == "dshow:1"
    assert cams[0].details["fourcc"] == "YUY2" and cams[0].status == "weak-identity"
    assert sorted(FakeCapture.released) == list(range(6))          # every probe released, found or not


def test_profile_safe_order_and_white_balance_quirk():
    cap = FakeCapture(0)
    features = {"Gain": 10, "Focus": 30, "WhiteBalanceTemperature": 5000, "ExposureTime": 15625.0, "Width": 1280,
                "Height": 720}
    applied = apply_uvc_profile(cap, features)
    assert applied.ok, applied.mismatches
    props = [p for p, _ in cap.log]
    order = [cv2.CAP_PROP_FRAME_WIDTH, cv2.CAP_PROP_FRAME_HEIGHT, cv2.CAP_PROP_AUTO_EXPOSURE, cv2.CAP_PROP_EXPOSURE,
             cv2.CAP_PROP_AUTO_WB, cv2.CAP_PROP_WB_TEMPERATURE, cv2.CAP_PROP_GAIN, cv2.CAP_PROP_AUTOFOCUS,
             cv2.CAP_PROP_FOCUS]
    assert props == order
    assert (cv2.CAP_PROP_AUTO_WB, 0.0) in cap.log and (cv2.CAP_PROP_EXPOSURE, -6.0) in cap.log
    assert applied.read_back["WhiteBalanceTemperature"] == 5000.0        # not reset by the auto-WB switch
    assert applied.read_back["ExposureTime"] == pytest.approx(15625.0)
    assert len(applied.settings_sha256) == 64


def test_profile_mismatches_are_reported():
    cap = FakeCapture(0, ignore={cv2.CAP_PROP_GAIN}, unsupported={cv2.CAP_PROP_AUTOFOCUS})
    applied = apply_uvc_profile(cap, {"Gain": 10, "FocusAuto": "Off", "Zoom2": 3, "ExposureTime": "fast",
                                      "Width": 800})
    assert set(applied.mismatches) == {"Gain", "FocusAuto", "Zoom2", "ExposureTime"}
    assert applied.mismatches["FocusAuto"] == ("Off", None) and applied.read_back["Zoom2"] is None
    assert not applied.ok


def test_handle_grab_fails_closed_and_releases():
    FakeCapture.released.clear()
    factory, made = factory_with(camera_index=2)
    driver = UVCDriver(capture_factory=factory)
    serial = driver.discover()[0].identity.serial
    handle = driver.open(serial)
    frame = handle.grab()
    assert frame.status == FrameStatus.NON_PRODUCTION and frame.image.shape == (480, 640, 3)
    handle.apply_profile(CameraProfile("dev", "uvc", {"Gain": 4}))
    made[2][-1].read_ok = False
    bad = handle.grab()
    assert bad.status == FrameStatus.INCOMPLETE and bad.image.size == 0 and bad.settings_hash
    handle.close()
    handle.close()
    assert FakeCapture.released.count(2) == 2            # probe + handle, each exactly once
    with pytest.raises(RuntimeError):
        handle.grab()
    with pytest.raises(CameraNotFoundError):
        driver.open("UVC-0000000000")
