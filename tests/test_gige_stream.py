"""Built-in GigE Vision driver: GVSP receiver (ordering, resend, timeouts) and image streams from the emulator."""
import socket
import time

import numpy as np
import pytest

from clcvision.acquisition.base import FrameStatus
from clcvision.acquisition.gige import gvsp
from clcvision.acquisition.gige.driver import FIREWALL_MESSAGE, GigEVisionDriver
from clcvision.acquisition.gige.emulator import GigEEmulator
from clcvision.acquisition.gige.gvsp import (
    FMT_LEADER,
    FMT_PAYLOAD,
    FMT_TRAILER,
    STATUS_RESEND,
    Leader,
    StreamReceiver,
    encode_header,
    encode_leader,
    encode_trailer,
)
from clcvision.acquisition.gige.pixels import convert
from clcvision.model.camera import CameraProfile

GOOD = FrameStatus.NON_PRODUCTION        # emulator frames are complete images that never count as production
PACKET = 576
W, H = 100, 100


def _packets(block_id, payload, *, ext=False, status=0):
    dpp = gvsp.data_per_packet(PACKET, ext)
    n = -(-len(payload) // dpp)
    out = {0: encode_header(status, block_id, FMT_LEADER, 0, ext)
           + encode_leader(Leader(1, 123, 0x01080001, W, H, 0, 0, 0, 0))}
    for pid in range(1, n + 1):
        out[pid] = encode_header(status, block_id, FMT_PAYLOAD, pid, ext) + payload[(pid - 1) * dpp:pid * dpp]
    out[n + 1] = encode_header(status, block_id, FMT_TRAILER, n + 1, ext) + encode_trailer(1, H)
    return out


class _Device:
    """Sends crafted packets to a receiver and answers its resend requests like a camera."""

    def __init__(self, unavailable=False):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.frames = {}
        self.requests = []
        self.unavailable = unavailable
        self.dest = None

    def resend(self, block_id, first, last, ext):
        self.requests.append((block_id, first, last, ext))
        packets = self.frames.get(block_id, {})
        for pid in range(first, last + 1):
            if self.unavailable:
                self.sock.sendto(encode_header(0x800C, block_id, FMT_PAYLOAD, pid, ext), self.dest)
            elif pid in packets:
                pkt = bytearray(packets[pid])
                pkt[0:2] = STATUS_RESEND.to_bytes(2, "big")
                self.sock.sendto(bytes(pkt), self.dest)

    def send(self, block_id, payload, order=None, drop=(), ext=False):
        packets = _packets(block_id, payload, ext=ext)
        self.frames[block_id] = packets
        for pid in order if order is not None else sorted(packets):
            if pid not in drop:
                self.sock.sendto(packets[pid], self.dest)


@pytest.fixture
def link():
    dev = _Device()
    rx = StreamReceiver("127.0.0.1", resend=dev.resend, block_timeout_s=0.3)
    rx.configure(W * H, PACKET)
    dev.dest = ("127.0.0.1", rx.port)
    rx.start()
    yield dev, rx
    rx.stop()
    dev.sock.close()


def _payload(seed):
    return np.random.default_rng(seed).integers(0, 256, W * H, dtype=np.uint8).tobytes()


def test_reordered_and_duplicated_packets_assemble_exactly(link):
    dev, rx = link
    payload = _payload(1)
    order = [0, 2, 1, 4, 3, 3, 5] + list(range(6, 21))
    dev.send(7, payload, order=order)
    block = rx.take(0, 2.0)
    assert block is not None and block.complete and block.block_id == 7
    assert bytes(block.data) == payload and block.leader.width == W and block.trailer_size_y == H
    assert rx.stats.duplicates == 1 and block.total_packets == 21


def test_lost_packets_are_requested_and_recovered(link):
    dev, rx = link
    payload = _payload(2)
    dev.send(8, payload, drop={5, 6, 11})
    block = rx.take(0, 2.0)
    assert block is not None and block.complete and bytes(block.data) == payload
    assert (8, 5, 6, False) in dev.requests and (8, 11, 11, False) in dev.requests
    assert block.resent_received == 3 and rx.stats.resent_received == 3 and rx.stats.loss_percent() > 0


def test_lost_tail_and_trailer_are_requested_after_the_packet_timeout(link):
    dev, rx = link
    payload = _payload(3)
    dev.send(9, payload, drop={19, 20})
    block = rx.take(0, 2.0)
    assert block is not None and block.complete and bytes(block.data) == payload
    assert any(r[1] <= 19 and r[2] >= 20 for r in dev.requests)


def test_lost_leader_is_recovered(link):
    dev, rx = link
    payload = _payload(4)
    dev.send(10, payload, drop={0})
    block = rx.take(0, 2.0)
    assert block is not None and block.complete and block.leader is not None and (10, 0, 0, False) in dev.requests


def test_extended_ids(link):
    dev, rx = link
    payload = _payload(5)
    big = 0x1_0000_0005
    dev.send(big, payload, drop={3}, ext=True)
    block = rx.take(0, 2.0)
    assert block is not None and block.complete and block.extended and block.block_id == big
    assert bytes(block.data) == payload and dev.requests[0] == (big, 3, 3, True)


def test_without_resend_a_gap_gives_an_incomplete_block():
    dev = _Device()
    rx = StreamReceiver("127.0.0.1", resend=None, block_timeout_s=0.15)
    rx.configure(W * H, PACKET)
    dev.dest = ("127.0.0.1", rx.port)
    rx.start()
    try:
        dev.send(11, _payload(6), drop={4})
        block = rx.take(0, 2.0)
        assert block is not None and not block.complete and block.missing_packets == 1
        assert "1 of 21 packets missing" in block.reason and rx.stats.frames_incomplete == 1
    finally:
        rx.stop()
        dev.sock.close()


def test_packet_unavailable_answers_end_the_block_as_incomplete():
    dev = _Device(unavailable=True)
    rx = StreamReceiver("127.0.0.1", resend=dev.resend, block_timeout_s=0.2)
    rx.configure(W * H, PACKET)
    dev.dest = ("127.0.0.1", rx.port)
    rx.start()
    try:
        dev.send(12, _payload(7), drop={4})
        block = rx.take(0, 2.0)
        assert block is not None and not block.complete and rx.stats.unavailable == 1
        assert len(dev.requests) == 1                          # no further requests for an unavailable packet
    finally:
        rx.stop()
        dev.sock.close()


def test_late_packets_and_freshness_markers(link):
    dev, rx = link
    dev.send(13, _payload(8))
    first = rx.take(0, 2.0)
    assert first is not None and first.complete
    dev.sock.sendto(dev.frames[13][3], dev.dest)               # straggler of a finished block
    marker = rx.flush()
    dev.send(14, _payload(9))
    block = rx.take(marker, 2.0)
    assert block is not None and block.block_id == 14 and block.seq > marker
    time.sleep(0.05)
    assert rx.stats.late_packets == 1 and rx.take(block.seq, 0.05) is None


def test_block_id_order_wraps_without_zero():
    assert gvsp.block_newer(1, 0xFFFF) and not gvsp.block_newer(0xFFFF, 1) and gvsp.next_block(0xFFFF) == 1
    assert gvsp.block_newer(2**40, 2**40 - 1, extended=True) and gvsp.next_block(2**40, True) == 2**40 + 1


# ------------------------------------------------------------------------------------------- emulator streams

# Receiver timing for the full-size streams (lane SPEED2, 2026-11-25). The emulator and the receiver are two threads of
# this test process sending a 1080p / 5 MP frame as one burst over loopback; on a loaded PC (80-100 % CPU) the receiver
# thread is starved and its wall-clock limits (20 ms packet timeout, 25 ms between resend rounds, 4 rounds, 0.4 s per
# block) declared packets missing that were still queued in its 32 MB socket buffer: spurious resends (loss 9 % > 5 %)
# and incomplete 5 MP frames. A starved thread is not a lossy link, so these tests give the receiver the patience a
# real station's dedicated NIC gets for free. What they prove is unchanged: the emulator still drops 1-2 % and
# reorders 1 %, every frame must be complete and bit-exact, resends must have happened and the measured loss must stay
# in the same band.
LOADED_PC_STREAM = {"packet_timeout_s": 0.25, "resend_interval_s": 0.25, "max_resend_rounds": 8, "block_timeout_s": 4.0}


def _open(emu, **kw):
    drv = GigEVisionDriver(interfaces=["127.0.0.1"], gvcp_port=emu.gvcp_port, discovery_timeout_s=0.3, **kw)
    drv.discover()
    return drv, drv.open(emu.serial)


def test_mono8_1920x1080_with_loss_and_reordering_is_bit_exact():
    with GigEEmulator(width=1920, height=1080, loss_rate=0.02, reorder_rate=0.01, seed=3) as emu:
        _, handle = _open(emu, stream_options=LOADED_PC_STREAM)
        try:
            for _ in range(3):
                frame = handle.grab(10000)
                assert frame.status == GOOD, frame.meta
                assert frame.image.shape == (1080, 1920) and frame.meta["resent"] > 0
                assert np.array_equal(frame.image, emu.expected_values(frame.frame_id))
            stats = handle.stream_stats()
            assert stats["resend_packets_requested"] >= stats["resent_received"] > 0
            assert 0.5 < stats["loss_percent"] < 5 and stats["frames_incomplete"] == 0
        finally:
            handle.close()


def test_bayer_2448x2048_with_loss_is_bit_exact():
    with GigEEmulator(width=2448, height=2048, sensor="BayerRG", model="GV-EMU-2448C", loss_rate=0.01,
                      seed=5) as emu:
        _, handle = _open(emu, stream_options=LOADED_PC_STREAM)
        try:
            applied = handle.apply_profile(CameraProfile(role="r", imaging_class="c",
                                                         features={"PixelFormat": "BayerRG8"}))
            assert applied.ok
            for _ in range(2):
                frame = handle.grab(10000)
                assert frame.status == GOOD, frame.meta
                assert frame.image.shape == (2048, 2448, 3) and frame.meta["pixel_format"] == "BayerRG8"
                expected, _ = convert(emu.expected_payload(frame.frame_id), 2448, 2048, "BayerRG8")
                assert np.array_equal(frame.image, expected) and frame.meta["resent"] > 0
        finally:
            handle.close()


@pytest.mark.parametrize("fmt", ["Mono12Packed", "Mono16", "Mono10p"])
def test_deep_mono_formats_stream_exactly(fmt):
    with GigEEmulator(width=320, height=240) as emu:
        _, handle = _open(emu)
        try:
            assert handle.apply_profile(CameraProfile(role="r", imaging_class="c", features={"PixelFormat": fmt})).ok
            frame = handle.grab(2000)
            assert frame.status == GOOD and frame.image.dtype == np.uint16
            bits = frame.meta["bit_depth"]
            assert np.array_equal(frame.image >> (16 - bits), emu.expected_values(frame.frame_id))
        finally:
            handle.close()


def test_extended_id_stream_and_lost_leader_trailer():
    with GigEEmulator(width=640, height=480, extended_ids=True) as emu:
        _, handle = _open(emu)
        try:
            emu.drop_next_leader = True
            emu.drop_next_trailer = True
            frame = handle.grab(2000)
            assert frame.status == GOOD and np.array_equal(frame.image, emu.expected_values(frame.frame_id))
        finally:
            handle.close()


def test_block_ids_wrap_from_65535_to_1():
    with GigEEmulator(width=320, height=240, first_block_id=65534) as emu:
        _, handle = _open(emu)
        try:
            ids = [handle.grab(2000).frame_id for _ in range(3)]
            assert ids == [65534, 65535, 1]
        finally:
            handle.close()


def test_resend_disabled_gives_incomplete_frames_never_ok():
    with GigEEmulator(width=640, height=480, loss_rate=0.05, resend_enabled=False, seed=2) as emu:
        _, handle = _open(emu, stream_options={"block_timeout_s": 0.2})
        try:
            frame = handle.grab(2000)
            assert frame.status == FrameStatus.INCOMPLETE and frame.image.size == 0
            assert frame.meta["code"] == "incomplete" and frame.meta["missing_packets"] > 0
            assert "packets missing" in frame.meta["error"] and "cable" in frame.meta["action"]
        finally:
            handle.close()


def test_blocked_stream_is_reported_as_a_firewall_problem():
    with GigEEmulator(width=640, height=480, stream_blocked=True) as emu:
        _, handle = _open(emu)
        try:
            frame = handle.grab(300)
            assert frame.status == FrameStatus.TIMEOUT and frame.meta["code"] == "no-stream"
            assert frame.meta["action"] == FIREWALL_MESSAGE and frame.image.size == 0
            assert emu.pinhole_packets >= 1                    # the PC opened the firewall pinhole to SCSP
        finally:
            handle.close()
