"""Lane CAM2 item 1: dependable full-frame GigE streams (real Cognex CIC 12 MP: the network card drops packets when the
PC is busy; the camera re-sends them with a plain status). Receiver judgement, resend rounds, pacing, packet size,
live-view cap and the Diagnostics advice."""
from __future__ import annotations

import socket
import sys
import time

import numpy as np
import pytest

from clcvision.acquisition.gige import gvsp, nicinfo
from clcvision.acquisition.gige.driver import GigEVisionDriver
from clcvision.acquisition.gige.emulator import GigEEmulator
from clcvision.acquisition.gige.gvsp import (
    FMT_LEADER,
    FMT_PAYLOAD,
    FMT_TRAILER,
    Leader,
    StreamReceiver,
    encode_header,
    encode_leader,
    encode_trailer,
)
from clcvision.acquisition.gige.pacing import MIN_SHARE, SHARES, Pacer, packets_per_frame, plan
from clcvision.model.camera import CameraProfile

PACKET = 576
W, H = 100, 100


def _packets(block_id, payload, status=0):
    dpp = gvsp.data_per_packet(PACKET, False)
    n = -(-len(payload) // dpp)
    out = {0: encode_header(status, block_id, FMT_LEADER, 0, False) + encode_leader(Leader(1, 1, 0x01080001, W, H, 0, 0,
                                                                                            0, 0))}
    for pid in range(1, n + 1):
        out[pid] = encode_header(status, block_id, FMT_PAYLOAD, pid, False) + payload[(pid - 1) * dpp:pid * dpp]
    out[n + 1] = encode_header(status, block_id, FMT_TRAILER, n + 1, False) + encode_trailer(1, H)
    return out


def _payload(seed):
    return np.random.default_rng(seed).integers(0, 256, W * H, dtype=np.uint8).tobytes()


class _Camera:
    """Answers resend requests like the real Cognex: plain status (no PACKET_RESEND flag); optionally only the first
    'per_request' packets of each request arrive (the rest dropped by a busy network card)."""

    def __init__(self, per_request=None):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.frames = {}
        self.requests = []
        self.per_request = per_request
        self.dest = None

    def resend(self, block_id, first, last, ext):
        self.requests.append((block_id, first, last))
        sent = 0
        for pid in range(first, last + 1):
            if self.per_request is not None and sent >= self.per_request:
                break
            if pid in self.frames.get(block_id, {}):
                self.sock.sendto(self.frames[block_id][pid], self.dest)
                sent += 1

    def send(self, block_id, payload, drop=()):
        self.frames[block_id] = _packets(block_id, payload)
        for pid in sorted(self.frames[block_id]):
            if pid not in drop:
                self.sock.sendto(self.frames[block_id][pid], self.dest)


def _link(cam, **kw):
    rx = StreamReceiver("127.0.0.1", resend=cam.resend if cam else None, **kw)
    rx.configure(W * H, PACKET)
    if cam:
        cam.dest = ("127.0.0.1", rx.port)
    return rx


def _feed(rx, packets, skip=(), t=0.0):
    """Place packets without the receive thread (deterministic judgement tests)."""
    for pid in sorted(packets):
        if pid in skip:
            continue
        buf = bytearray(packets[pid])
        rx._packet(memoryview(buf), len(buf), t)


def test_queued_packets_are_never_judged_lost():
    rx = _link(None, block_timeout_s=0.4)
    try:
        pk = _packets(5, _payload(1))
        _feed(rx, pk, skip={4}, t=10.0)
        # the old loop finished the block here: rounds used up / idle measured while packets still waited in the socket
        rx._tick(10.5, False)
        assert len(rx._active) == 1 and rx.stats.frames_incomplete == 0
        late = bytearray(pk[4])
        rx._packet(memoryview(late), len(late), 10.5)          # the "lost" packet was only queued
        rx._tick(10.5, False)
        assert rx.stats.frames_complete == 1 and rx.stats.missing_packets == 0
    finally:
        rx.stop()


def test_a_real_gap_ends_incomplete_once_drained_and_quiet():
    rx = _link(None, block_timeout_s=0.4)
    try:
        _feed(rx, _packets(6, _payload(2)), skip={4}, t=20.0)
        rx._tick(20.005, True)                    # drained but the data only just stopped
        assert len(rx._active) == 1
        rx._tick(20.05, True)                     # drained, trailer seen, quiet for the packet timeout: really lost
        assert rx.stats.frames_incomplete == 1 and rx.stats.missing_packets == 1
    finally:
        rx.stop()


def test_no_requests_while_the_frame_is_still_arriving_by_default():
    asked = []
    for gap in (False, True):
        rx = StreamReceiver("127.0.0.1", resend=lambda *a: asked.append((gap, a)), gap_requests=gap)
        rx.configure(W * H, PACKET)
        try:
            pk = _packets(7, _payload(3))
            _feed(rx, {k: v for k, v in pk.items() if k < 10}, skip={4}, t=30.0)
            rx._tick(30.01, False)
        finally:
            rx.stop()
    assert [g for g, _ in asked] == [True]


def test_plain_status_resends_are_counted_as_recovered():
    cam = _Camera()
    rx = _link(cam)
    rx.start()
    try:
        payload = _payload(4)
        cam.send(8, payload, drop={5, 6, 11})
        block = rx.take(0, 2.0)
        assert block is not None and block.complete and bytes(block.data) == payload
        assert rx.stats.resent_received == 0 and rx.stats.recovered_packets == 3 and block.resent_received == 3
        assert rx.stats.loss_percent() > 0 and rx.stats.as_dict()["recovered_percent"] > 0
    finally:
        rx.stop()
        cam.sock.close()


def test_rounds_go_on_while_they_bring_packets_back():
    cam = _Camera(per_request=1)                  # each request: one packet gets through
    rx = _link(cam, block_timeout_s=1.0)
    rx.start()
    try:
        payload = _payload(5)
        cam.send(9, payload, drop=set(range(2, 11)))          # 9 packets, more than max_resend_rounds (4)
        block = rx.take(0, 3.0)
        assert block is not None and block.complete and bytes(block.data) == payload
        assert len(cam.requests) >= 9
    finally:
        rx.stop()
        cam.sock.close()


def test_a_round_asks_for_at_most_round_packets():
    cam = _Camera()
    rx = _link(cam, round_packets=3)
    rx.start()
    try:
        cam.send(10, _payload(6), drop=set(range(2, 10)))
        block = rx.take(0, 3.0)
        assert block is not None and block.complete
        assert cam.requests[0] == (10, 2, 4)
    finally:
        rx.stop()
        cam.sock.close()


def test_receive_thread_priority():
    raised = gvsp.raise_thread_priority()
    assert raised is (sys.platform == "win32") or raised is False


# ------------------------------------------------------------------------------------------------------- pacing
def test_plan_for_the_cognex_full_frame():
    p = plan(link_mbps=1000, packet_size=1440, payload_size=12_288_000, tick_hz=125e6, share=0.95)
    assert p["packets"] == packets_per_frame(12_288_000, 1440) == 8755
    assert 100 < p["frame_ms_full_rate"] < 106
    assert 70 <= p["ticks"] <= 85 and p["frame_wire_ms"] > p["frame_ms_full_rate"]
    slow = plan(link_mbps=1000, packet_size=1440, payload_size=12_288_000, tick_hz=125e6, share=MIN_SHARE)
    assert slow["ticks"] > p["ticks"] and slow["target_mbps"] < p["target_mbps"]
    assert plan(link_mbps=None, packet_size=1440, payload_size=1000, tick_hz=125e6)["ticks"] is None
    # a frame larger than half the socket buffer and a slow receiver: the queue is kept within the buffer
    tight = plan(link_mbps=1000, packet_size=1440, payload_size=12_288_000, tick_hz=125e6, rcvbuf=4 << 20,
                 receiver_mbps=400)
    assert tight["target_mbps"] < 500 and "receiver" in tight["reason"]


def test_pacer_steps_down_on_bad_frames_and_back_up_on_clean_ones():
    pc = Pacer()
    assert pc.observe(complete=False, packets=8755, recovered=0, missing=30) and pc.share == SHARES[1]
    assert not pc.observe(complete=True, packets=8755, recovered=500)          # one bad frame: wait
    assert pc.observe(complete=True, packets=8755, recovered=500) and pc.share == SHARES[2]
    for _ in range(29):
        assert not pc.observe(complete=True, packets=8755, recovered=10)
    assert pc.observe(complete=True, packets=8755, recovered=10) and pc.share == SHARES[1]
    pc.locked = True
    assert not pc.observe(complete=False, packets=10, recovered=0, missing=5)
    assert pc.view()["mode"] == "profile"


def _open(emu, **kw):
    drv = GigEVisionDriver(interfaces=["127.0.0.1"], gvcp_port=emu.gvcp_port, discovery_timeout_s=0.3, **kw)
    drv.discover()
    return drv.open(emu.serial)


def test_emulator_auto_packet_size_and_pacing():
    with GigEEmulator(width=640, height=480, link_mtu=1500) as emu:
        handle = _open(emu, stream_options={"mtu": 1500, "speed_mbps": 1000})
        try:
            assert handle.camera.packet_size == 1500 and "1440 -> 1500" in handle.camera.packet_note
            frame = handle.grab(2000)
            assert frame.image.size and np.array_equal(frame.image, emu.expected_values(frame.frame_id))
            pacing = handle.stream_stats()["pacing"]
            assert pacing["mode"] == "auto" and pacing["share"] == SHARES[0]
            applied = handle.apply_profile(CameraProfile(role="r", imaging_class="c", features={"GevSCPD": 0}))
            assert applied.ok
            handle.grab(2000)
            assert handle.stream_stats()["pacing"]["mode"] == "profile"
        finally:
            handle.close()


def test_emulator_jumbo_test_packet_that_does_not_arrive_keeps_the_packet_size():
    with GigEEmulator(width=320, height=240, link_mtu=1500) as emu:
        handle = _open(emu, stream_options={"mtu": 9000})
        try:
            assert handle.camera.packet_size == 1440 and "did not arrive" in handle.camera.packet_note
            assert handle.grab(2000).image.size
        finally:
            handle.close()


def test_live_view_is_capped_and_shared():
    with GigEEmulator(width=320, height=240) as emu:
        handle = _open(emu, stream_options={"live_fps": 2})
        try:
            assert handle.live_fps_cap() == 2.0
            a = handle.latest(2000)
            b = handle.latest(2000)
            assert a is b and a.image.size
            time.sleep(0.55)
            c = handle.latest(2000)
            assert c.frame_id != a.frame_id
            assert handle.controls()["stream"]["live_fps_cap"] == 2.0
        finally:
            handle.close()


def test_default_live_cap_for_a_12mp_frame_on_gigabit():
    with GigEEmulator(width=320, height=240) as emu:
        handle = _open(emu)
        try:
            handle.camera.pacer.last_plan = {"frame_wire_ms": 109.0}
            assert 5.0 < handle.live_fps_cap() < 6.0
            handle.camera.pacer.last_plan = {"frame_wire_ms": 5.0}
            assert handle.live_fps_cap() == handle.LIVE_FPS_MAX
        finally:
            handle.close()


# ------------------------------------------------------------------------------------------------- diagnostics
def test_advice_names_the_card_and_the_settings_to_change():
    adv = {"jumbo": "Disabled", "receive_buffers": "256", "eee": "On"}
    out = nicinfo.advice("Ethernet 2", adv, discarded=174591, packets=343067, recovered_percent=33.7, lost_frames=0,
                         frames=5, packet_size=1500)
    text = " ".join(out)
    assert "network card 'Ethernet 2' dropped 174591 image packets" in text and "every picture arrived" in text
    assert "Ask IT" in text and "Jumbo Packet to 9014 Bytes (now Disabled)" in text
    assert "Receive Buffers to 2048 (now 256)" in text and "Energy Efficient Ethernet off" in text
    lost = nicinfo.advice("Ethernet 2", adv, discarded=10, packets=1000, recovered_percent=0.0, lost_frames=2,
                          frames=5, packet_size=1500)
    assert "2 of 5 pictures still arrived incomplete" in " ".join(lost)
    assert nicinfo.advice("Ethernet 2", adv, discarded=0, packets=1000, recovered_percent=0.0, lost_frames=0,
                          frames=5, packet_size=1500) == []
    tuned = nicinfo.advice("Ethernet 2", {"jumbo": "9014 Bytes", "receive_buffers": "2048", "eee": "Off"},
                           discarded=50, packets=1000, recovered_percent=5.0, lost_frames=0, frames=5,
                           packet_size=9000)
    assert "already tuned" in " ".join(tuned)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows adapter facts")
def test_adapter_facts_are_read_only_and_tolerate_unknown_names():
    assert nicinfo.counters("no such adapter") is None
    assert nicinfo.advanced("no such adapter") == {}
