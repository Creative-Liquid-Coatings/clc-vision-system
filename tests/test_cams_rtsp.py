"""Lane CAMS: RTSP cameras (newest-frame reader, fresh frame after the trigger, reconnect with backoff, credentials
kept apart from the URL), including real OpenCV FFMPEG against the RTSP emulator (MJPEG over RTP, TCP interleaved)."""
from __future__ import annotations

import json
import time

import numpy as np

from clcvision.acquisition import rtsp
from clcvision.acquisition.base import FrameStatus
from clcvision.acquisition.emulators import FakeRtspServer, jpeg_parts
from clcvision.acquisition.netcam import NetCamDriver, public, split_credentials
from clcvision.model.camera import CameraIdentity, IdentityStrength


class Cap:
    """cv2.VideoCapture stand-in: numbered frames at a given rate; fails after 'limit' frames."""

    def __init__(self, fps=50.0, limit=None, opened=True):
        self.n, self.period, self.limit, self.opened = 0, 1.0 / fps, limit, opened

    def isOpened(self):
        return self.opened

    def read(self):
        time.sleep(self.period)
        if self.limit is not None and self.n >= self.limit:
            return False, None
        self.n += 1
        return True, np.full((24, 32, 3), self.n % 255, np.uint8)

    def release(self):
        self.opened = False


IDENT = CameraIdentity(serial="NET-test", vendor="Network", model="cam", driver_id="netcam",
                       strength=IdentityStrength.WEAK, production_allowed=False)


def test_credentials_are_inserted_only_in_memory_and_redacted_everywhere():
    url = rtsp.with_credentials("rtsp://10.0.0.5:554/stream1", "op", "p@ss:/1")
    assert url == "rtsp://op:p%40ss%3A%2F1@10.0.0.5:554/stream1"
    assert rtsp.redact(url) == "rtsp://op:***@10.0.0.5:554/stream1"
    assert rtsp.redact("rtsp://10.0.0.5/x") == "rtsp://10.0.0.5/x"
    assert split_credentials("rtsp://op:secret@10.0.0.5:554/s") == ("rtsp://10.0.0.5:554/s", "op", "secret")
    assert rtsp.is_rtsp("RTSP://x/y") and not rtsp.is_rtsp("http://x/y")


def test_grab_returns_a_frame_decoded_after_the_call():
    h = rtsp.RtspHandle(IDENT, "rtsp://cam/x", "cam", capture_factory=lambda u, t: Cap(fps=40))
    assert h.latest(2000) is not None
    _, seq_before, _ = h._reader.newest()
    f = h.grab(1000)
    assert f.status == FrameStatus.NON_PRODUCTION and f.frame_id > seq_before and f.meta["fresh"] is True
    assert f.meta["trigger_to_frame_ms"] >= 0
    h.close()


def test_settle_time_skips_frames_that_arrive_too_soon():
    h = rtsp.RtspHandle(IDENT, "rtsp://cam/x", "cam", settle_ms=150, capture_factory=lambda u, t: Cap(fps=50))
    h.latest(2000)
    f = h.grab(1000)
    assert f.meta["trigger_to_frame_ms"] >= 140 and f.meta["settle_ms"] == 150
    h.close()


def test_reader_reconnects_with_backoff_and_counts_it(monkeypatch):
    monkeypatch.setattr(rtsp, "BACKOFF_START_S", 0.05)
    opens = []

    def factory(url, transport):
        opens.append(transport)
        if len(opens) == 1:
            return Cap(opened=False)                 # camera not up yet
        return Cap(fps=50, limit=5 if len(opens) == 2 else None)   # then the stream drops once

    h = rtsp.RtspHandle(IDENT, "rtsp://cam/x", "cam", capture_factory=factory)
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and h.diagnostics()["reconnects"] < 1:
        time.sleep(0.05)
    assert h.grab(2000).status == FrameStatus.NON_PRODUCTION
    d = h.diagnostics()
    assert d["reconnects"] >= 1 and set(opens) == {"tcp"} and d["transport"] == "tcp"
    h.close()


def test_no_new_frame_is_a_timeout_with_the_last_error():
    h = rtsp.RtspHandle(IDENT, "rtsp://op:secret@cam/x", "cam", capture_factory=lambda u, t: Cap(opened=False))
    f = h.grab(300)
    assert f.status == FrameStatus.TIMEOUT and f.meta["code"] == "rtsp-timeout" and "secret" not in json.dumps(f.meta)
    assert "secret" not in json.dumps(h.diagnostics())
    h.close()


def test_netcam_keeps_rtsp_login_apart_and_never_returns_it(tmp_path):
    drv = NetCamDriver(tmp_path / "net.json", rtsp_factory=lambda u, t: Cap(fps=30))
    entry = drv.add("rtsp://op:secret@10.0.0.5:554/stream1", "dock", transport="udp", settle_ms=100)
    assert entry["url"] == "rtsp://10.0.0.5:554/stream1" and "password" not in entry and entry["has_password"]
    assert entry["kind"] == "rtsp" and entry["transport"] == "udp" and entry["settle_ms"] == 100
    raw = json.loads((tmp_path / "net.json").read_text())
    assert raw[0]["user"] == "op" and raw[0]["password"] == "secret" and "secret" not in raw[0]["url"]
    # editing the name without a password keeps the stored one
    drv.add("rtsp://10.0.0.5:554/stream1", "dock 2", user="op")
    assert json.loads((tmp_path / "net.json").read_text())[0]["password"] == "secret"
    info = drv.discover()[0]
    assert info.reachable and "secret" not in json.dumps(info.details) and info.details["kind"] == "rtsp"
    assert all("secret" not in json.dumps(public(i)) for i in drv.configured())
    h = drv.open(entry["serial"])
    assert isinstance(h, rtsp.RtspHandle) and h.grab(1000).status == FrameStatus.NON_PRODUCTION
    h.close()


def test_rtp_jpeg_packetiser_keeps_the_scan_intact():
    import cv2
    img = np.random.default_rng(1).integers(0, 255, (240, 320, 3), np.uint8)
    ok, jpg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_SAMPLING_FACTOR, cv2.IMWRITE_JPEG_SAMPLING_FACTOR_420])
    w, h, tables, scan = jpeg_parts(jpg.tobytes())
    assert (w, h) == (320, 240) and len(tables) == 2 and all(len(t) == 64 for t in tables) and len(scan) > 1000


def test_real_ffmpeg_reads_the_rtsp_emulator_with_login_over_tcp(tmp_path):
    srv = FakeRtspServer(user="op", password="pw", size=(320, 240), fps=20).start()
    try:
        drv = NetCamDriver(tmp_path / "net.json")
        entry = drv.add(srv.url, "emulated", user="op", password="pw")
        h = drv.open(entry["serial"])
        f = h.grab(8000)
        assert f.status == FrameStatus.NON_PRODUCTION and f.image.shape[:2] == (240, 320)
        f2 = h.grab(3000)
        assert f2.frame_id > f.frame_id
        srv.drop_clients()                                   # network glitch: the reader reconnects by itself
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and h.diagnostics()["reconnects"] < 1:
            time.sleep(0.1)
        assert h.diagnostics()["reconnects"] >= 1 and h.grab(8000).status == FrameStatus.NON_PRODUCTION
        h.close()
        wrong = NetCamDriver(tmp_path / "net2.json")
        bad = wrong.add(srv.url, "wrong", user="op", password="nope")
        assert wrong.discover()[0].reachable is False and "nope" not in json.dumps(wrong.discover()[0].details)
        assert srv.stats["unauthorised"] >= 1 and bad["has_password"]
    finally:
        srv.stop()
