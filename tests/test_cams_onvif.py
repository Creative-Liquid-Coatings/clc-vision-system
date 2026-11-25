"""Lane CAMS: ONVIF (WS-Discovery probe, UsernameToken digest, profiles and stream / snapshot addresses) against
the ONVIF emulator; nothing is sent to the multicast group in these tests."""
from __future__ import annotations

import base64
import hashlib
import json

import pytest

from clcvision.acquisition import onvif
from clcvision.acquisition.emulators import FakeOnvifCamera
from clcvision.acquisition.netcam import http_opener


@pytest.fixture()
def cam():
    c = FakeOnvifCamera(rtsp_url="rtsp://127.0.0.1:8554/main").start()
    yield c
    c.stop()


def test_password_digest_matches_the_ws_security_formula():
    nonce, created, pw = b"0123456789abcdef", "2026-11-25T10:00:00.000Z", "secret"
    want = base64.b64encode(hashlib.sha1(nonce + created.encode() + pw.encode()).digest()).decode()
    assert onvif.password_digest(nonce, created, pw) == want
    body = onvif.envelope("<tds:GetDeviceInformation/>", "admin", "secret").decode()
    assert "PasswordDigest" in body and "<wsse:Username>admin</wsse:Username>" in body and "secret" not in body


def test_probe_message_and_probe_match_parsing():
    msg = onvif.probe_message("uuid:1").decode()
    assert "NetworkVideoTransmitter" in msg and "uuid:1" in msg
    reply = (b'<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
             b'xmlns:a="http://schemas.xmlsoap.org/ws/2004/08/addressing" '
             b'xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery"><s:Body><d:ProbeMatches><d:ProbeMatch>'
             b'<a:EndpointReference><a:Address>urn:uuid:x</a:Address></a:EndpointReference>'
             b'<d:Scopes>onvif://www.onvif.org/name/Dock_cam onvif://www.onvif.org/hardware/DS-2CD</d:Scopes>'
             b'<d:XAddrs>http://169.254.1.2/onvif/device_service http://10.0.0.9/onvif/device_service</d:XAddrs>'
             b'</d:ProbeMatch></d:ProbeMatches></s:Body></s:Envelope>')
    dev = onvif.parse_probe_match(reply, "10.0.0.9")[0]
    assert dev.ip == "10.0.0.9" and dev.xaddrs[0].startswith("http://10.0.0.9") and dev.name == "Dock cam"
    assert dev.hardware == "DS-2CD" and onvif.parse_probe_match(b"not xml") == []


def test_probe_finds_the_emulator(cam):
    devs = onvif.probe(1.0, target=("127.0.0.1", cam.discovery_port))
    assert len(devs) == 1 and devs[0].xaddrs == [cam.xaddr] and devs[0].name == "Fake IP camera"


def test_describe_reads_device_profiles_and_addresses(cam):
    d = onvif.OnvifClient(cam.xaddr, "admin", "secret").describe()
    assert d["device"]["manufacturer"] == "FakeVision" and d["device"]["serial"] == "FV200-0001"
    assert [p["token"] for p in d["profiles"]] == ["main", "sub"]
    assert d["best"]["token"] == "main" and d["best"]["stream_uri"] == "rtsp://127.0.0.1:8554/main"
    assert d["best"]["snapshot_uri"] == cam.snapshot_url
    assert cam.requests[0] == "GetSystemDateAndTime"
    snap = http_opener(cam.snapshot_url, "admin", "secret").open(cam.snapshot_url, timeout=3).read()
    assert snap[:2] == b"\xff\xd8"


def test_wrong_password_is_reported_as_a_login_problem(cam):
    with pytest.raises(onvif.OnvifError) as exc:
        onvif.OnvifClient(cam.xaddr, "admin", "wrong").describe()
    assert exc.value.auth is True and "wrong" not in str(exc.value)


def test_camera_clock_offset_is_corrected_for_the_digest():
    c = FakeOnvifCamera(clock_offset_s=3 * 3600).start()          # camera 3 h ahead: digests would be stale
    try:
        client = onvif.OnvifClient(c.xaddr, "admin", "secret")
        assert abs(client.sync_clock() - 3 * 3600) < 5
        assert client.device_information()["model"] == "FV-IP200"
    finally:
        c.stop()


def test_unreachable_address_is_a_plain_error():
    with pytest.raises(onvif.OnvifError) as exc:
        onvif.OnvifClient("http://127.0.0.1:9/onvif/device_service", "a", "b", timeout_s=1).device_information()
    assert exc.value.auth is False and "no answer" in str(exc.value)
    assert json.dumps({"ok": True})
