"""Lane TIDYB: ONVIF login (QA3 #12) and In-Sight addresses on this station's own ports.

QA3 #12 "the right ONVIF login is refused": the client's WS-Security UsernameToken matches the ONVIF spec's worked
example and the emulator checks it the same way; QA3's ONVIF stand-in had the login admin/secret while op/pw belonged
to its RTSP stand-in (lane FIX2 found the same). These tests pin the digest, the Created form, the clock offset and a
right login after a wrong one, so a real fault would show here."""
from __future__ import annotations

import base64
import json
import re
import socket

import pytest

from clcvision.acquisition import emulators as E
from clcvision.acquisition import onvif
from clcvision.acquisition.insight import InSightDriver
from clcvision.acquisition.onvif import OnvifClient, OnvifError, password_digest


def test_password_digest_is_the_onvif_spec_worked_example():
    # ONVIF Application Programmer's Guide 6.1.1.3: nonce, created, password -> digest
    nonce = base64.b64decode("LKqI6G/AikKCQrN0zqZFlg==")
    assert password_digest(nonce, "2010-09-16T07:50:45Z", "userpassword") == "tuOSpGlFlIXsozq4HFNeeGeFLEI="


def test_each_request_has_a_fresh_nonce_and_a_spec_form_created():
    h1 = onvif._security_header("op", "pw")
    h2 = onvif._security_header("op", "pw")
    n1 = re.search(r"<wsse:Nonce[^>]*>([^<]+)<", h1).group(1)
    n2 = re.search(r"<wsse:Nonce[^>]*>([^<]+)<", h2).group(1)
    assert n1 != n2 and len(base64.b64decode(n1)) == 16
    created = re.search(r"<wsu:Created>([^<]+)<", h1).group(1)
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", created)
    digest = re.search(r"<wsse:Password[^>]*>([^<]+)<", h1).group(1)
    assert digest == password_digest(base64.b64decode(n1), created, "pw")


def test_right_login_after_a_wrong_one_on_the_emulator():
    with E.FakeOnvifCamera(user="op", password="pw") as cam:
        with pytest.raises(OnvifError) as err:
            OnvifClient(cam.xaddr, "op", "wrong").describe()
        assert err.value.auth
        desc = OnvifClient(cam.xaddr, "op", "pw").describe()
        assert desc["device"]["serial"] == "FV200-0001" and desc["best"]["stream_uri"]


@pytest.mark.parametrize("offset", [3600.0, -3600.0])
def test_a_camera_clock_an_hour_off_is_corrected_from_get_system_date_and_time(offset):
    with E.FakeOnvifCamera(user="admin", password="secret", clock_offset_s=offset) as cam:
        c = OnvifClient(cam.xaddr, "admin", "secret")
        with pytest.raises(OnvifError) as err:          # without the offset the camera calls the token stale
            c.device_information()
        assert err.value.auth
        assert abs(c.sync_clock() - offset) < 5
        assert c.device_information()["model"] == "FV-IP200"
        assert OnvifClient(cam.xaddr, "admin", "secret").describe()["clock_offset_s"] == pytest.approx(offset, abs=5)


def test_find_service_never_asks_this_stations_own_port(monkeypatch):
    with E.FakeOnvifCamera() as cam:
        monkeypatch.setenv("CLCV_MODBUS_PORT", str(cam.port))     # pretend the camera's port is the PLC port
        assert onvif.find_service([cam.xaddr]) is None
        assert onvif.find_service([cam.xaddr, "http://127.0.0.1:9/onvif/device_service"]) == \
            "http://127.0.0.1:9/onvif/device_service"
        assert cam.requests == []                                  # not one request reached it


def _listener():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(4)
    s.settimeout(0.4)
    return s


def test_an_insight_on_an_own_port_is_refused_and_never_connected(tmp_path, monkeypatch):
    lst = _listener()
    port = lst.getsockname()[1]
    try:
        monkeypatch.setenv("CLCV_MODBUS_PORT", str(port))
        drv = InSightDriver(tmp_path / "insight.json")
        with pytest.raises(ValueError, match="PLC \\(Modbus\\) port, not a camera"):
            drv.add("127.0.0.1", "admin", "", "Typo", port=port)
        (tmp_path / "insight.json").write_text(json.dumps([{"host": "127.0.0.1", "port": port, "serial": "X1",
                                                              "user": "admin", "password": ""}]), encoding="utf-8")
        info = drv.discover()[0]
        assert not info.reachable and "PLC (Modbus) port, not a camera" in info.details["error"]
        with pytest.raises(socket.timeout):
            lst.accept()                                           # nothing connected to the own port
    finally:
        lst.close()


def test_an_insight_on_another_port_is_still_tried(tmp_path, monkeypatch):
    monkeypatch.setenv("CLCV_MODBUS_PORT", "1")
    with E.FakeInSightServer() as srv:
        drv = InSightDriver(tmp_path / "insight.json")
        entry = drv.add("127.0.0.1", "admin", "", "Cell 1", port=srv.port)
        assert entry["serial"]
        assert drv.discover()[0].reachable
