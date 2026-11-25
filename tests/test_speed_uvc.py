"""Lane SPEED (2026-11-25): the first grab right after a USB stream (re)opens waits for the starting stream instead
of failing the part as TIMEOUT (lane HW: 2.75 s on the first trigger after switching to the laptop webcam), and it
still returns only frames exposed after the call."""
import time

import pytest

from clcvision.acquisition import uvc
from clcvision.acquisition.base import FrameStatus
from tests.test_acq_uvc_stream import IDENT, FakeCap


class SlowStartCap(FakeCap):
    """DirectShow-like start: the first frame takes start_s."""

    def __init__(self, start_s=1.2, **kw):
        super().__init__(**kw)
        self.start_s = start_s

    def read(self):
        if self.n == 0 and self.start_s:
            time.sleep(self.start_s)
        return super().read()


@pytest.fixture()
def no_controls(monkeypatch):
    monkeypatch.setattr(uvc.dshow, "get_controls", lambda path: {})
    monkeypatch.setattr(uvc.dshow, "set_controls", lambda path, values: {})


def test_first_grab_after_open_waits_for_the_starting_stream(no_controls):
    h = uvc.UVCStreamHandle(IDENT, SlowStartCap(1.2), 0, "usb#path", "HD USB Camera")
    try:
        t0 = time.monotonic()
        frame = h.grab(500)                       # shorter than the stream start
        took = time.monotonic() - t0
        assert frame.status == FrameStatus.NON_PRODUCTION
        assert frame.frame_id >= 2                # fresh: frames delivered after the call
        assert took < 2.5
    finally:
        h.close()


def test_a_stream_that_never_starts_still_times_out(no_controls, monkeypatch):
    monkeypatch.setattr(uvc.UVCStreamHandle, "STARTING_WAIT_S", 0.8)
    h = uvc.UVCStreamHandle(IDENT, FakeCap(frames_ok=0), 0, "usb#path", "HD USB Camera")
    try:
        t0 = time.monotonic()
        frame = h.grab(200)
        assert frame.status == FrameStatus.TIMEOUT
        assert time.monotonic() - t0 < 2.0
    finally:
        h.close()


def test_a_running_stream_keeps_its_short_timeout(no_controls):
    h = uvc.UVCStreamHandle(IDENT, FakeCap(), 0, "usb#path", "HD USB Camera")
    try:
        assert h.grab(2000).status == FrameStatus.NON_PRODUCTION      # started
        t0 = time.monotonic()
        second = h.grab(2000)
        assert second.status == FrameStatus.NON_PRODUCTION and time.monotonic() - t0 < 0.5
    finally:
        h.close()
