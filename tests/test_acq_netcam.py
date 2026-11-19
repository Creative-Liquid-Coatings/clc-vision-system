"""Network (HTTP) camera driver: snapshot and MJPEG sources, fresh frames, weak identity, configuration."""
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2
import numpy as np
import pytest

from clcvision.acquisition.base import FrameStatus
from clcvision.acquisition.netcam import NetCamDriver, serial_for_url
from clcvision.model.camera import CameraProfile, IdentityStrength


def _jpeg(value):
    ok, buf = cv2.imencode(".jpg", np.full((48, 64, 3), value, np.uint8))
    return buf.tobytes()


class Handler(BaseHTTPRequestHandler):
    counter = 0

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path.startswith("/snap"):
            Handler.counter += 1
            data = _jpeg(Handler.counter % 200)
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif self.path.startswith("/stream"):
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()
            try:
                for i in range(40):
                    data = _jpeg(i * 5)
                    self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(len(data)).encode()
                                     + b"\r\n\r\n" + data + b"\r\n")
                    self.wfile.flush()
                    time.sleep(0.05)
            except OSError:
                pass
        else:
            self.send_response(404)
            self.end_headers()


@pytest.fixture()
def server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def test_snapshot_camera_lifecycle(tmp_path, server):
    drv = NetCamDriver(tmp_path / "net.json")
    entry = drv.add(server + "/snap.jpg", "Bench", 10)
    assert entry["serial"] == serial_for_url(server + "/snap.jpg") and len(entry["serial"]) == 14
    cams = drv.discover()
    assert len(cams) == 1 and cams[0].reachable and cams[0].details["max_resolution"] == "64x48"
    ident = cams[0].identity
    assert ident.strength == IdentityStrength.WEAK and ident.production_allowed is False and ident.driver_id == "netcam"
    handle = drv.open(entry["serial"])
    try:
        assert handle.latest(3000) is not None
        asked = time.time_ns()
        frame = handle.grab(3000)
        assert frame.status == FrameStatus.NON_PRODUCTION and frame.image.shape == (48, 64, 3)
        assert frame.timestamp_ns >= asked                       # fetched after the trigger, never a stale image
        applied = handle.apply_profile(CameraProfile("main", "net", {"ExposureTime": 1000}))
        assert not applied.ok and "ExposureTime" in applied.mismatches
        assert handle.controls()["frames"] >= 2
    finally:
        handle.close()
    assert drv.remove(entry["serial"]) and drv.configured() == []


def test_mjpeg_stream(tmp_path, server):
    drv = NetCamDriver(tmp_path / "net.json")
    entry = drv.add(server + "/stream", "Stream", 5)
    handle = drv.open(entry["serial"])
    try:
        frame = handle.grab(3000)
        assert frame.status == FrameStatus.NON_PRODUCTION and frame.image.shape[:2] == (48, 64)
    finally:
        handle.close()


def test_bad_url_and_unreachable_camera(tmp_path):
    drv = NetCamDriver(tmp_path / "net.json")
    with pytest.raises(ValueError):
        drv.add("ftp://example/x.jpg")
    drv.add("http://127.0.0.1:9/none.jpg", "Nothing")
    cams = drv.discover()
    assert cams[0].reachable is False and cams[0].status == "not-detected" and "error" in cams[0].details
    handle = drv.open(cams[0].identity.serial)
    try:
        frame = handle.grab(500)
        assert frame.status == FrameStatus.TIMEOUT and frame.image.size == 0
    finally:
        handle.close()


def test_urls_from_environment(tmp_path, monkeypatch, server):
    monkeypatch.setenv("CLCV_NETCAMS", server + "/snap.jpg;" + server + "/snap.jpg?b")
    assert len(NetCamDriver(tmp_path / "none.json").configured()) == 2
