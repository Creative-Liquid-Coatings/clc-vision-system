"""Regressions found on real cameras (lane HW, 2026-11-25): Cognex CIC-A12-MG-9-G on the built-in GigE Vision
driver, ValueHD PTZ webcam, laptop webcam. Each test reproduces the real behaviour with a fake or the emulator."""
import socket
import time

import numpy as np
import pytest

from clcvision.acquisition.gige import gvsp
from clcvision.acquisition.gige.genapi_port import _port_name
from clcvision.acquisition.gige.gvsp import (
    FMT_LEADER,
    FMT_PAYLOAD,
    FMT_TRAILER,
    Leader,
    StreamReceiver,
    StreamStats,
    encode_header,
    encode_leader,
    encode_trailer,
)
from clcvision.fleet.sources import _gige_checks
from clcvision.runtime.station import _motion_keys

PACKET = 576
W, H = 64, 32


# ------------------------------------------------------------------ GenICam XML: which port is the device
def _xml(ports, uses):
    body = "".join(f'<Port Name="{p}"><ChunkID>{i}</ChunkID></Port>' for i, p in enumerate(ports))
    regs = "".join(f"<IntReg Name=\"R{i}\"><Address>0</Address><Length>4</Length><pPort>{p}</pPort></IntReg>"
                   for i, p in enumerate(uses))
    return f"<RegisterDescription>{body}{regs}</RegisterDescription>"


def test_device_port_is_found_after_event_ports():
    # Cognex CIC: five event ports are declared before "Device"; the first <Port> made every feature unavailable
    xml = _xml(["EventExposureEndPort", "EventFrameStartPort", "Device"], ["Device"] * 3 + ["EventExposureEndPort"])
    assert _port_name(xml) == "Device"


def test_port_without_the_standard_name_is_the_most_used_one():
    xml = _xml(["EventPort", "CamPort", "SparePort"], ["CamPort", "CamPort", "SparePort", "EventPort"])
    assert _port_name(xml) == "CamPort"
    assert _port_name("<RegisterDescription/>") == "Device"


# ------------------------------------------------------------------ PTZ program on a fixed camera
def test_motion_keys_only_for_axes_the_camera_has():
    feats = {"Pan": -2, "Tilt": -12, "Zoom": 2000, "Focus": 14900, "ExposureTime": 31250}
    # GenICam camera without PTZ: unreadable -> None (real Cognex: 8 s wait per trigger before the fix)
    assert _motion_keys(feats, {"Pan": None, "Tilt": None, "Zoom": None, "Focus": None, "ExposureTime": 31250}) == []
    # USB camera without PTZ: reported unsupported
    assert _motion_keys(feats, {"_unsupported": ["Pan", "Tilt", "Zoom", "Focus"], "ExposureTime": 31250}) == []
    # PTZ webcam: every axis reads back
    assert _motion_keys(feats, {"Pan": -2, "Tilt": -12, "Zoom": 2000, "Focus": 14899}) == ["Pan", "Tilt", "Zoom",
                                                                                         "Focus"]
    # no read-back at all (fake / older driver): as before, every requested axis counts
    assert _motion_keys(feats, {}) == ["Pan", "Tilt", "Zoom", "Focus"]
    assert _motion_keys({"ExposureTime": 1}, {"ExposureTime": 1}) == []


# ------------------------------------------------------------------ packet loss is real loss, not reordering
def test_loss_percent_ignores_resend_requests_for_reordered_packets():
    s = StreamStats(packets=43775, resend_packets_requested=151, resent_received=0, missing_packets=0)
    assert s.loss_percent() == 0.0 and s.resend_request_percent() > 0.3
    s = StreamStats(packets=1000, resend_packets_requested=10, resent_received=10, missing_packets=0)
    assert s.loss_percent() == 1.0
    s = StreamStats(packets=990, resend_packets_requested=10, resent_received=0, missing_packets=10)
    assert s.loss_percent() == 1.0
    assert "resend_request_percent" in s.as_dict()


# ------------------------------------------------------------------ block ids restart after a new stream setup
def _packets(block_id, payload):
    dpp = gvsp.data_per_packet(PACKET)
    n = -(-len(payload) // dpp)
    out = [encode_header(0, block_id, FMT_LEADER, 0) + encode_leader(Leader(1, 123, 0x01080001, W, H, 0, 0, 0, 0))]
    out += [encode_header(0, block_id, FMT_PAYLOAD, pid) + payload[(pid - 1) * dpp:pid * dpp] for pid in range(1, n + 1)]
    out.append(encode_header(0, block_id, FMT_TRAILER, n + 1) + encode_trailer(1, H))
    return out


@pytest.fixture
def rx():
    r = StreamReceiver("127.0.0.1", resend=None, block_timeout_s=0.2)
    r.configure(W * H, PACKET)
    r.start()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    yield r, sock
    r.stop()
    sock.close()


def _send(sock, rx, block_id, payload):
    for pkt in _packets(block_id, payload):
        sock.sendto(pkt, ("127.0.0.1", rx.port))


def test_frames_numbered_from_one_again_after_a_new_acquisition_are_accepted(rx):
    r, sock = rx
    payload = np.arange(W * H, dtype=np.uint8).tobytes()
    for bid in (1, 2, 3):
        _send(sock, r, bid, payload)
        assert r.take(0, 2.0) is not None
    # without the reset the camera's new block 1 is taken for a late packet of the old block 1 (real Cognex after
    # GevSCPSPacketSize was written: every later frame dropped, late_packets climbing)
    _send(sock, r, 1, payload)
    assert r.take(0, 0.5) is None and r.stats.late_packets > 0
    r.new_acquisition()
    _send(sock, r, 1, payload)
    block = r.take(0, 2.0)
    assert block is not None and block.complete and block.block_id == 1 and bytes(block.data) == payload


# ------------------------------------------------------------------ diagnostics checks from the real driver report
REAL_REPORT = {
    "found": True, "control": "ok", "packet_size": 1440, "firewall": "ok", "packet_loss_percent": 0.0,
    "resend_request_percent": 0.35, "fps": 8.4, "link_local": True,
    "frames": {"statuses": ["OK", "OK", "OK"], "frame_ms_avg": 115.6, "fps": 8.4},
    "link": {"interface": "Ethernet 2", "speed_mbps": 1000, "mtu": 1500},
    "verdicts": ["Camera uses a link-local 169.254.x.x address: fine on a direct cable; give it a fixed address for "
                 "production.", "Camera link OK."],
}


def test_gige_checks_read_the_keys_the_driver_reports():
    c = {x["label"]: x for x in _gige_checks(REAL_REPORT)}
    assert c["Firewall"]["verdict"] == "ok" and c["Packet loss"]["verdict"] == "ok"
    assert "0 %" in c["Packet loss"]["text"] and "0.35" in c["Packet loss"]["text"]
    assert c["Test frames"]["verdict"] == "ok" and "8.4 fps" in c["Test frames"]["text"]
    assert c["Packet size"]["verdict"] == "ok" and c["Network card"]["text"].startswith("Ethernet 2, 1 Gbit/s")
    assert not any("Not reported" in x["text"] for x in c.values())


def test_gige_checks_blocked_stream_names_the_firewall_fix():
    report = dict(REAL_REPORT, firewall="blocked", packet_loss_percent=0.0,
                  frames={"statuses": ["TIMEOUT"] * 3, "frame_ms_avg": 2000, "fps": 0.5})
    c = {x["label"]: x for x in _gige_checks(report)}
    assert c["Firewall"]["verdict"] == "bad" and "inbound UDP" in c["Firewall"]["text"]
    assert c["Test frames"]["verdict"] == "bad"
    assert _gige_checks({"error": "timeout"})[0]["verdict"] == "bad"


def test_mtu_hint_names_the_packet_size_problem():
    from clcvision.acquisition.gige import driver as drv

    class Cam:
        packet_size = 9000
        device = type("D", (), {"interface_ip": "10.0.0.1"})()

    h = drv.GigEHandle.__new__(drv.GigEHandle)
    h.camera = Cam()
    h._mtu = 1500
    hint = h._mtu_hint()
    assert "9000" in hint and "MTU 1500" in hint and "1440" in hint
    Cam.packet_size = 1440
    assert h._mtu_hint() == ""


def test_incomplete_software_frame_is_taken_once_more_with_a_new_trigger():
    from clcvision.acquisition.base import Frame, FrameStatus
    from clcvision.acquisition.common import failed_frame
    from clcvision.acquisition.gige import driver as drv

    good = Frame(np.zeros((4, 4), np.uint8), 2, 0, "SER", FrameStatus.OK, None, {"mode": "software", "grab_ms": 110.0})
    bad = failed_frame("SER", FrameStatus.INCOMPLETE, "incomplete frame 1: 2440 of 8755 packets missing",
                       code="incomplete", mode="software", grab_ms=120.0)
    h = drv.GigEHandle.__new__(drv.GigEHandle)
    h._closed = False
    h.camera = type("C", (), {"closed": False})()
    calls = iter([bad, good])
    h._grab_once = lambda timeout_ms: next(calls)
    f = h.grab(3000)
    assert f.status == FrameStatus.OK and "2440" in f.meta["retried"]["error"]
    # hardware trigger: no new exposure can be made by the PC -> the failure is reported as is
    hw = failed_frame("SER", FrameStatus.INCOMPLETE, "incomplete", code="incomplete", mode="hardware", grab_ms=1.0)
    h._grab_once = lambda timeout_ms: hw
    assert h.grab(3000) is hw
    # not enough time left for a second frame
    calls = iter([bad, good])
    h._grab_once = lambda timeout_ms: next(calls)
    assert h.grab(150).status == FrameStatus.INCOMPLETE



# ------------------------------------------------------------------ station messages with real cameras
def test_production_without_program_still_names_the_camera_problem(tmp_path):
    from tests.test_runtime_fakes import Rig

    rig = Rig(tmp_path, mode="run", activate=False)
    try:
        rig.fleet.cams[0]["identity"]["production_allowed"] = False     # a USB webcam bound to main
        codes = [(r["code"], r["text"]) for r in rig.station.status()["not_ready_reasons"]]
        assert codes[0][0] == 3001
        assert any(c == 2003 and "development" in t for c, t in codes)
    finally:
        rig.close()


def test_empty_frame_reports_the_drivers_reason_not_the_trigger_led(tmp_path):
    from clcvision.acquisition.base import FrameStatus
    from clcvision.acquisition.common import failed_frame
    from tests.test_runtime_fakes import Rig

    rig = Rig(tmp_path, mode="setup")
    try:
        held = ("'HD Camera' is connected but could not be opened: another program is using it (Windows lets one "
                "program stream from a USB camera at a time).")
        rig.fleet.grab = lambda station, role, timeout_ms=1000: failed_frame(
            "SN0001", FrameStatus.TIMEOUT, held, code="camera-unavailable", action="Close that program, then retry.")
        r = rig.station.trigger()
        msg = r.tools[0].message
        assert "another program is using it" in msg and "trigger LED" not in msg
        assert "Close that program" in (r.tools[0].values.get("action") or r.tools[0].message + str(r.tools[0].values))
    finally:
        rig.close()
