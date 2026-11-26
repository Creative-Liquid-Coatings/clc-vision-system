"""Lane FIX2: camera-side QA3 items - own ports never probed, relay text only for a relay that answered, plain
reconnect texts, the station default's origin, ONVIF ports, MJPG bandwidth, the PTZ simulator's kind, liveness()."""
from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from clcvision.acquisition import emulators as E
from clcvision.acquisition import onvif
from clcvision.acquisition.netcam import NetCamDriver
from clcvision.fleet import finder, reconnect, usbbusy
from clcvision.fleet.station_defaults import default_view
from clcvision.ops import health


class _Snap(BaseHTTPRequestHandler):
    hits = 0

    def log_message(self, *args):
        pass

    def do_GET(self):
        _Snap.hits += 1
        ok, buf = cv2.imencode(".jpg", np.full((48, 64, 3), 90, np.uint8))
        data = buf.tobytes()
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture()
def server():
    _Snap.hits = 0
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Snap)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()
    srv.server_close()


def _fleet():
    return SimpleNamespace(_production_allowed=lambda ident: False)


# ------------------------------------------------------------------ 1. the station's own ports are never probed
def test_own_ports_come_from_the_station_settings(monkeypatch):
    monkeypatch.setenv("CLCV_PORT", "8868")
    monkeypatch.setenv("CLCV_MODBUS_PORT", "8869")
    assert usbbusy.own_service("http://127.0.0.1:8869/") == "this station's own PLC (Modbus) port"
    assert usbbusy.own_service("http://localhost:8868/api/live") == "this station's own web page"
    assert usbbusy.own_service("http://127.0.0.1:9/x.jpg") is None
    assert usbbusy.own_service("http://192.0.2.10:8869/x.jpg") is None          # another device: a real camera


def test_find_never_sends_a_request_to_an_own_port(tmp_path, monkeypatch, server):
    monkeypatch.setenv("CLCV_MODBUS_PORT", str(server))                       # pretend it is the Modbus server
    drv = NetCamDriver(tmp_path / "net.json")
    drv.add(f"http://127.0.0.1:{server}/", "Typo")
    hits_before = _Snap.hits
    cams = drv.discover()
    assert _Snap.hits == hits_before                                           # not even one request
    assert not cams[0].reachable and "PLC (Modbus) port" in cams[0].details["error"]
    card = finder.camera_card(_fleet(), cams[0], "s1", {}, {})
    assert card["status"] == "offline" and "not a camera" in card["status_text"]
    assert "Relay" not in card["status_text"] and card["relay"] is None


def test_adding_an_own_port_as_ip_camera_is_refused(monkeypatch):
    from clcvision.fleet.sources import CameraSourcesMixin
    from clcvision.runtime.services import ServiceError
    monkeypatch.setenv("CLCV_PORT", "8780")
    fake = SimpleNamespace(_driver_or_fail=lambda *a: object())
    with pytest.raises(ServiceError) as err:
        CameraSourcesMixin.add_ip_camera(fake, "http://127.0.0.1:8780/", "Me", 5.0, user="eng")
    assert err.value.code == "own-address" and "own web page" in err.value.message


def test_a_web_request_on_the_modbus_port_is_not_a_station_error():
    line = ("Invalid Modbus protocol id: 21536 recv: 0x47 0x45 0x54 0x20 0x2f 0x20 0x48 0x54 0x54 0x50 "
            "old_data:  addr=None")
    assert health._noise({"logger": "pymodbus.logging", "message": line})
    real = "Invalid Modbus protocol id: 7 recv: 0x0 0x1 0x0 0x7 0x0 0x6"
    assert not health._noise({"logger": "pymodbus.logging", "message": real})  # a real Modbus client: still an error


# ------------------------------------------------------------------ 6. relay text only for a relay that answered
def test_a_dead_address_on_this_pc_is_not_called_a_relay(tmp_path):
    drv = NetCamDriver(tmp_path / "net.json")
    drv.add("http://127.0.0.1:9/api/live-relay/frame", "Wrong port")
    info = drv.discover()[0]
    card = finder.camera_card(_fleet(), info, "s1", {}, {})
    assert card["status"] == "offline" and "Relay" not in card["status_text"]
    assert "close that program" not in " ".join(card["notes"]).lower()
    # lane CAMFIX: the cause-specific text says what to check (TIDYB); the generic note is only for an unknown cause
    assert "check the port" in card["status_text"].lower()
    assert not any("check the port, the path and the user / password" in n for n in card["notes"])
    assert card.get("kind_label") != "Relay on this PC" and card["relay"] is None
    assert not card["status_text"].startswith(("ConnectionError", "URLError", "OSError", "<urlopen"))
    assert "WinError" not in card["status_text"] and "Errno" not in card["status_text"]


def test_a_relay_that_answers_is_still_named(tmp_path, server):
    drv = NetCamDriver(tmp_path / "net.json")
    drv.add(f"http://127.0.0.1:{server}/api/live-relay/frame", "Old app relay")
    info = drv.discover()[0]
    card = finder.camera_card(_fleet(), info, "s1", {}, {})
    assert card["status"] == "ready" and card["status_text"].startswith("Relay of a camera on this PC")
    assert card["kind_label"] == "Relay on this PC"


def test_the_ptz_simulator_is_a_test_camera_not_genicam():
    assert finder.kind_of("ptzsim", {}) == "test"


# ------------------------------------------------------------------ 3. reconnect texts
@pytest.mark.parametrize("why", ["Camera UVC-1 was never opened from the lane QA3 copy.",
                                 "ConnectionError: the camera does not answer.",
                                 "the camera stopped delivering frames (unplugged, or taken by another program?)"])
def test_lost_text_has_no_doubled_full_stop_or_class_name(why):
    f = SimpleNamespace()
    t = reconnect.tracker(f)
    with t.lock:
        t.cams["UVC-1"] = {"state": "lost", "lost_since": time.time() - 5, "reason": why, "tries": 3}
    text, action = reconnect.lost_reason(f, "UVC-1")
    assert ".." not in text and ". ." not in text and "Error:" not in text
    assert text.endswith("Reconnecting by itself (try 3).")


def test_a_camera_held_by_another_program_gets_the_right_action():
    held = reconnect.lost_action("Camera is in use by another program (Zoom)")
    assert "Close the other program" in held and "cable" not in held
    assert "cable and power" in reconnect.lost_action("the camera does not answer")


def test_health_camera_problem_reads_as_one_sentence():
    assert health.reconnect_words("Camera X was never opened.") == "Camera X was never opened"
    assert "Close the other program" in health.lost_action("held by another program")


# ------------------------------------------------------------------ 2. the station default says how it was made
def test_an_automatic_default_is_not_shown_as_saved_by_a_user():
    v = default_view({"features": {"ExposureTime": 1.0}, "saved_at": "2026-11-25T15:14:16", "by": "CaseyB",
                      "source": "bound"})
    assert v["made"] == "automatic" and "bound" in v["how"] and "CaseyB" not in v["how"]
    v = default_view({"features": {"Gain": 1.0}, "by": "Casey", "source": "first open"})
    assert v["made"] == "automatic" and "first opened" in v["how"]
    v = default_view({"features": {"Gain": 1.0}, "by": "Casey", "source": "live-view"})
    assert v["made"] == "saved" and v["how"] == "saved by Casey"


def test_the_pages_show_how_the_default_was_made():
    from pathlib import Path
    js = Path(__file__).resolve().parents[1] / "clcvision" / "web" / "static" / "js"
    live = (js / "page-cameras-live.js").read_text(encoding="utf-8")
    assert "d.how" in live and '", saved " + (d.saved_at' not in live
    assert "s.made === \"automatic\"" in (js / "page-cameras.js").read_text(encoding="utf-8")


# ------------------------------------------------------------------ 5. ONVIF
def test_onvif_right_login_after_a_wrong_one_and_a_fresh_nonce_each_time():
    cam = E.FakeOnvifCamera(user="op", password="pw").start()
    try:
        with pytest.raises(onvif.OnvifError) as err:
            onvif.OnvifClient(cam.xaddr, "op", "bad").describe()
        assert err.value.auth
        assert onvif.OnvifClient(cam.xaddr, "op", "pw").describe()["profiles"]
        assert onvif.OnvifClient(cam.xaddr, "op", "pw").describe()["profiles"]        # and again
    finally:
        cam.stop()


def test_onvif_bare_address_tries_the_usual_ports():
    assert onvif.service_candidates("10.0.0.5") == [
        "http://10.0.0.5/onvif/device_service", "http://10.0.0.5:8080/onvif/device_service",
        "http://10.0.0.5:8000/onvif/device_service", "http://10.0.0.5:8899/onvif/device_service",
        "http://10.0.0.5:2020/onvif/device_service"]
    assert onvif.service_candidates("10.0.0.5:8081") == ["http://10.0.0.5:8081/onvif/device_service"]
    assert onvif.service_candidates("http://x/onvif/device_service") == ["http://x/onvif/device_service"]


def test_onvif_bare_address_finds_a_camera_on_another_port(monkeypatch):
    cam = E.FakeOnvifCamera().start()
    try:
        port = int(cam.xaddr.split(":")[2].split("/")[0])
        monkeypatch.setattr(onvif, "ONVIF_PORTS", (9, port))
        client = onvif.OnvifClient("127.0.0.1", "admin", "secret")
        assert client.describe()["profiles"] and f":{port}/" in client.xaddr
        monkeypatch.setattr(onvif, "ONVIF_PORTS", (9, 1))
        with pytest.raises(onvif.OnvifError) as err:
            onvif.OnvifClient("127.0.0.1", "admin", "secret").describe()
        assert str(err.value) == "no ONVIF answer from 127.0.0.1 on port 9, 1"
    finally:
        cam.stop()


# ------------------------------------------------------------------ 6. MJPG is compressed
def test_mjpg_webcam_is_not_told_it_needs_usb3():
    from clcvision.fleet import sources
    assert sources._BYTES_PER_PIXEL.get("MJPG", 2.0) < 1.0
    src = (sources.__file__)
    text = open(src, encoding="utf-8").read()
    assert 'fmt.get("pixel_format")' in text


# ------------------------------------------------------------------ 10. liveness() on the USB stream
def test_uvc_stream_handle_has_a_public_liveness():
    from clcvision.acquisition.uvc import UVCStreamHandle
    h = UVCStreamHandle.__new__(UVCStreamHandle)
    h._cond = threading.Condition()
    h._img_ns, h._error, h._reconnects, h._closed = time.time_ns() - 2_000_000_000, "", 1, False
    h._arrivals = []
    lv = reconnect.liveness(h)
    assert lv["streaming"] and 1.5 <= lv["last_frame_age_s"] <= 5 and lv["reconnects"] == 1 and lv["error"] is None
