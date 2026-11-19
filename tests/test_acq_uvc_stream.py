"""USB stream handle: fresh frames, self-healing reconnect after an unplug or a busy camera, settings restored."""
import time

import numpy as np
import pytest

from clcvision.acquisition import uvc
from clcvision.acquisition.base import FrameStatus
from clcvision.model.camera import CameraIdentity, CameraProfile, IdentityStrength


class FakeCap:
    def __init__(self, frames_ok=10**9, opened=True):
        self.n = 0
        self.frames_ok = frames_ok
        self.opened = opened
        self.released = False
        self.props = {}

    def isOpened(self):
        return self.opened and not self.released

    def read(self):
        time.sleep(0.005)
        if self.released or not self.opened or self.n >= self.frames_ok:
            return False, None
        self.n += 1
        return True, np.full((10, 12, 3), self.n % 250, np.uint8)

    def set(self, prop, value):
        self.props[prop] = value
        return True

    def get(self, prop):
        return float(self.props.get(prop, 0.0))

    def release(self):
        self.released = True


IDENT = CameraIdentity(serial="UVC-00000000aa", vendor="ELP", model="HD USB Camera", driver_id="uvc",
                       strength=IdentityStrength.WEAK, production_allowed=False)


@pytest.fixture()
def restored(monkeypatch):
    monkeypatch.setattr(uvc.UVCStreamHandle, "START_GRACE_S", 0.0)
    monkeypatch.setattr(uvc.UVCStreamHandle, "RECONNECT_AFTER_S", 0.2)
    monkeypatch.setattr(uvc.UVCStreamHandle, "FIRST_BACKOFF_S", 0.05)
    monkeypatch.setattr(uvc.UVCStreamHandle, "MAX_BACKOFF_S", 0.2)
    monkeypatch.setattr(uvc.dshow, "get_controls", lambda path: {})
    writes = []
    monkeypatch.setattr(uvc.dshow, "set_controls", lambda path, values: writes.append(dict(values)) or {})
    return writes


def _wait(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


def test_grab_returns_a_frame_exposed_after_the_call(restored):
    h = uvc.UVCStreamHandle(IDENT, FakeCap(), 0, "usb#path", "HD USB Camera")
    try:
        first = h.grab(2000)
        second = h.grab(2000)
        assert first.status == FrameStatus.NON_PRODUCTION and second.frame_id >= first.frame_id + 2
        assert h.latest(100) is not None
    finally:
        h.close()


def test_reconnects_after_unplug_and_restores_settings(restored, monkeypatch):
    calls = {"n": 0}

    def device_index(path):
        calls["n"] += 1
        return 0 if calls["n"] >= 3 else None          # unplugged for two attempts, then plugged back in

    monkeypatch.setattr(uvc.dshow, "device_index", device_index)
    new_caps = []

    def factory(index):
        cap = FakeCap()
        new_caps.append(cap)
        return cap

    first = FakeCap(frames_ok=3)                       # three frames, then the cable is pulled
    h = uvc.UVCStreamHandle(IDENT, first, 0, "usb#path", "HD USB Camera", factory=factory,
                            open_format={"Width": 12, "Height": 10})
    try:
        h.apply_profile(CameraProfile("main", "uvc", {"Brightness": 40}))   # remembered for the reconnect
        assert _wait(lambda: "not connected" in (h.controls()["error"] or "") or bool(new_caps))
        assert _wait(lambda: h.controls()["reconnects"] == 1)
        assert first.released and len(new_caps) == 1 and calls["n"] >= 3
        frame = h.grab(2000)
        assert frame.status == FrameStatus.NON_PRODUCTION and frame.image.shape == (10, 12, 3)
        assert restored.count({"Brightness": 40}) >= 2                    # applied, then written again
        assert h.controls()["error"] == ""
    finally:
        h.close()


def test_busy_camera_names_the_other_program_and_keeps_trying(restored, monkeypatch):
    monkeypatch.setattr(uvc.dshow, "device_index", lambda path: 0)
    opened = {"n": 0}

    def factory(index):
        opened["n"] += 1
        return FakeCap(opened=opened["n"] >= 3)        # busy twice, then the other program lets go

    h = uvc.UVCStreamHandle(IDENT, FakeCap(frames_ok=0), 0, "usb#path", "HD USB Camera", factory=factory)
    try:
        assert _wait(lambda: "another program" in (h.controls()["error"] or ""))
        assert _wait(lambda: h.controls()["reconnects"] == 1)
        assert h.grab(2000).status == FrameStatus.NON_PRODUCTION
    finally:
        h.close()


def test_without_factory_there_is_no_reconnect(restored, monkeypatch):
    monkeypatch.setattr(uvc.dshow, "device_index", lambda path: pytest.fail("must not look up the device"))
    h = uvc.UVCStreamHandle(IDENT, FakeCap(frames_ok=1), 0, "usb#path", "HD USB Camera")
    try:
        time.sleep(1.3)                                # > 1 s without frames: the handle says why
        frame = h.grab(200)
        assert frame.status == FrameStatus.TIMEOUT and "stopped delivering" in frame.meta.get("error", "")
    finally:
        h.close()
