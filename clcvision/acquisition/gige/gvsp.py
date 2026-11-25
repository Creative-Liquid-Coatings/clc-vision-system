"""GigE Vision Streaming Protocol (GVSP) receiver: packets -> complete image blocks, with packet resend.

Packet layout (GigE Vision 2.x, chapter "GVSP"): an 8-byte header (status, 16-bit block id, packet format, 24-bit
packet id) or, with the EI flag, a 20-byte extended header (64-bit block id, 32-bit packet id). Each block (one
image) is a leader (packet id 0: payload type, timestamp, pixel format, size, offset, padding), data packets
1..N (each carries packet_size - 28 - header bytes, the last one shorter) and a trailer (packet id N+1).

Why the receiver is written like this:
* One thread, one socket with a large receive buffer (32 MB requested) and recv_into a fixed buffer: a 1 GbE
  stream at 1440-byte packets is ~87 000 packets/s, so per-packet work is a header unpack and one memcpy.
* Data is placed by packet id, so reordered packets need no special handling and duplicates are harmless.
* Gaps are re-requested with PACKETRESEND_CMD after a short hold-off (reordering usually fills them within
  microseconds), the tail (lost last packets or trailer) after packet_timeout without traffic, at most
  max_resend_rounds times; resent packets carry status PACKET_RESEND, "unavailable" answers stop the requests.
* A block is finished when leader, every data packet and trailer are present (complete) or when nothing arrived
  for block_timeout (incomplete, with the missing count). Late packets of a finished block are ignored.
* Every block gets an arrival sequence number, so the caller can demand frames that started after a trigger.
"""
from __future__ import annotations

import collections
import logging
import select
import socket
import struct
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .pixels import payload_bytes

FMT_LEADER = 1
FMT_TRAILER = 2
FMT_PAYLOAD = 3
FMT_ALL_IN = 4
STATUS_RESEND = 0x0100
PAYLOAD_IMAGE = 0x0001
IP_UDP_OVERHEAD = 28
HDR = struct.Struct(">HHI")
HDR_EXT = struct.Struct(">HHIQI")
LEADER_IMAGE = struct.Struct(">HHQIIIIIHH")
TRAILER = struct.Struct(">HHI")
DEFAULT_RCVBUF = 32 * 1024 * 1024
_log = logging.getLogger(__name__)


def data_per_packet(packet_size: int, extended: bool = False) -> int:
    """Image bytes carried by one data packet for a GevSCPSPacketSize (IP + UDP + GVSP headers included)."""
    return int(packet_size) - IP_UDP_OVERHEAD - (20 if extended else 8)


def block_newer(a: int, b: int, extended: bool = False) -> bool:
    """True when block id a comes after b (16-bit ids wrap 65535 -> 1 and skip 0)."""
    if extended:
        return a > b
    diff = (a - b) & 0xFFFF
    return 0 < diff < 0x8000


def next_block(a: int, extended: bool = False) -> int:
    if extended:
        return a + 1
    return 1 if a >= 0xFFFF else a + 1


def raise_thread_priority() -> bool:
    """Run the calling thread (the GVSP receive thread) above normal priority. Only this thread of this program
    changes; nothing in Windows is configured. On a PC busy with other programs the receive thread then still empties
    the socket while the frame arrives (the camera of record cannot send lost packets again)."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        k32.GetCurrentThread.restype = ctypes.c_void_p
        k32.SetThreadPriority.argtypes = (ctypes.c_void_p, ctypes.c_int)
        return bool(k32.SetThreadPriority(k32.GetCurrentThread(), 2))       # THREAD_PRIORITY_HIGHEST
    except Exception:  # noqa: BLE001 - priority is an optimisation only
        return False


# --------------------------------------------------------------------------------------------- codec

def encode_header(status: int, block_id: int, fmt: int, packet_id: int, extended: bool = False) -> bytes:
    if extended:
        return HDR_EXT.pack(status, 0, 0x80000000 | (fmt & 0x0F) << 24, block_id, packet_id)
    return HDR.pack(status, block_id & 0xFFFF, (fmt & 0x0F) << 24 | (packet_id & 0xFFFFFF))


def decode_header(data: bytes | memoryview) -> tuple[int, int, int, int, int, bool]:
    """-> (status, block_id, packet_format, packet_id, header_length, extended)."""
    status, block16, word = HDR.unpack_from(data, 0)
    fmt = (word >> 24) & 0x0F
    if word & 0x80000000:
        _, _, _, block, pid = HDR_EXT.unpack_from(data, 0)
        return status, block, fmt, pid, 20, True
    return status, block16, fmt, word & 0xFFFFFF, 8, False


@dataclass(frozen=True)
class Leader:
    payload_type: int
    timestamp: int
    pixel_format: int
    width: int
    height: int
    offset_x: int
    offset_y: int
    padding_x: int
    padding_y: int

    @property
    def is_image(self) -> bool:
        return self.payload_type & 0x3FFF == PAYLOAD_IMAGE


def encode_leader(ld: Leader) -> bytes:
    return LEADER_IMAGE.pack(0, ld.payload_type, ld.timestamp, ld.pixel_format, ld.width, ld.height, ld.offset_x,
                             ld.offset_y, ld.padding_x, ld.padding_y)


def decode_leader(data: bytes | memoryview) -> Leader:
    if len(data) < 12:
        raise ValueError("leader too short")
    _, ptype, ts = struct.unpack_from(">HHQ", data, 0)
    if ptype & 0x3FFF != PAYLOAD_IMAGE or len(data) < LEADER_IMAGE.size:
        return Leader(ptype, ts, 0, 0, 0, 0, 0, 0, 0)
    _, ptype, ts, pf, w, h, ox, oy, px, py = LEADER_IMAGE.unpack_from(data, 0)
    return Leader(ptype, ts, pf, w, h, ox, oy, px, py)


def _packets_for(leader: Leader, dpp: int, bound: int) -> int | None:
    """Data packets an image of the leader's geometry needs (None when the pixel format is unknown)."""
    if not leader.is_image:
        return None
    try:
        size = payload_bytes(leader.pixel_format, leader.width, leader.height)
    except ValueError:
        return None
    size += leader.padding_x * leader.height + leader.padding_y
    return min(bound, max(1, -(-size // max(1, dpp))))


def encode_trailer(payload_type: int, size_y: int) -> bytes:
    return TRAILER.pack(0, payload_type, size_y)


def decode_trailer(data: bytes | memoryview) -> tuple[int, int]:
    if len(data) < 8:
        return 0, 0
    _, ptype, size_y = TRAILER.unpack_from(data, 0)
    return ptype, size_y


# --------------------------------------------------------------------------------------------- blocks

@dataclass
class Block:
    """A finished image block (complete or not)."""
    block_id: int
    seq: int
    extended: bool
    leader: Leader | None
    data: bytearray
    data_bytes: int
    complete: bool
    total_packets: int
    missing_packets: int
    resend_requested: int
    resent_received: int
    first_t: float
    last_t: float
    trailer_size_y: int | None = None
    reason: str = ""
    leader_status: int = 0

    @property
    def transfer_ms(self) -> float:
        return (self.last_t - self.first_t) * 1000.0


class _Active:
    __slots__ = (
        "block_id",
        "buf",
        "data_bytes",
        "dpp",
        "extended",
        "first_t",
        "gap",
        "gap_rounds",
        "gap_t",
        "count_at_request",
        "got",
        "last_request",
        "last_t",
        "leader",
        "leader_status",
        "max_pid",
        "n_data",
        "n_hint",
        "n_max",
        "overflow",
        "recovered",
        "req_upto",
        "requested",
        "resent",
        "rounds",
        "seq",
        "trailer_y",
        "unavailable",
    )

    def __init__(self, block_id: int, seq: int, extended: bool, size: int, dpp: int, now: float) -> None:
        self.block_id = block_id
        self.seq = seq
        self.extended = extended
        self.buf = bytearray(size)
        self.dpp = dpp
        self.n_max = max(1, -(-size // dpp))          # data packets if the full PayloadSize is sent
        self.n_data: int | None = None                # exact count once the trailer tells
        self.n_hint: int | None = None                # estimate from the leader's size and pixel format
        self.got = bytearray(self.n_max + 2)
        self.leader: Leader | None = None
        self.leader_status = 0
        self.trailer_y: int | None = None
        self.max_pid = -1
        self.first_t = now
        self.last_t = now
        self.gap = False
        self.gap_t = now
        self.count_at_request = 0
        self.gap_rounds = 0
        self.rounds = 0
        self.last_request = 0.0
        self.requested = 0
        self.req_upto = -1            # mid-frame gap requests already cover packet ids up to here (asked once each)
        self.recovered = 0
        self.resent = 0
        self.unavailable = 0
        self.data_bytes = 0
        self.overflow = False

    def last_pid(self) -> int:
        """Packet id of the trailer (exact once known, otherwise the PayloadSize bound)."""
        if self.n_data is not None:
            return self.n_data + 1
        return (self.n_hint if self.n_hint is not None else self.n_max) + 1

    def missing(self, upto: int, start: int = 0) -> list[tuple[int, int]]:
        """Ranges of packet ids start..upto not yet received (unavailable ones are marked 2 and skipped)."""
        ranges: list[tuple[int, int]] = []
        got = self.got
        end = min(upto, len(got) - 1)
        pos = max(0, start)
        while pos <= end:
            start = got.find(0, pos, end + 1)
            if start < 0:
                break
            stop = start
            while stop + 1 <= end and got[stop + 1] == 0:
                stop += 1
            ranges.append((start, stop))
            pos = stop + 1
        return ranges

    def complete(self) -> bool:
        if self.n_data is None or self.leader is None or self.trailer_y is None:
            return False
        return self.got.find(0, 0, self.n_data + 2) < 0 and self.got.find(2, 0, self.n_data + 2) < 0


@dataclass
class StreamStats:
    packets: int = 0
    bytes: int = 0
    duplicates: int = 0
    resend_requests: int = 0
    resend_packets_requested: int = 0
    resent_received: int = 0
    recovered_packets: int = 0
    unavailable: int = 0
    late_packets: int = 0
    foreign_packets: int = 0
    frames_complete: int = 0
    frames_incomplete: int = 0
    missing_packets: int = 0
    size_mismatches: int = 0
    test_packets: int = 0
    started: float = field(default_factory=time.perf_counter)

    def loss_percent(self) -> float:
        """Packets really lost on the link, in % of all packets: the ones that only arrived through a resend plus
        the ones that never arrived (0 on a healthy link).

        A resend request alone is not a loss: on Windows a large frame often arrives slightly out of order (NIC
        receive queues), the receiver asks for the gap and the original packet comes a moment later. The first real
        camera (Cognex CIC, 12 MP, 2026-11-25) showed 151 requested / 0 resent / 0 missing in 5 frames: counting
        requests reported 0.35 % "loss" on a perfect link. Requests are reported as resend_request_percent."""
        total = self.packets + self.missing_packets
        lost = min(self.resend_packets_requested, self.resent_received + self.recovered_packets) + self.missing_packets
        return round(100.0 * lost / total, 3) if total else 0.0

    def recovered_percent(self) -> float:
        """Packets that came only after this PC asked again, in % of all packets (lane CAM2: the Cognex CIC re-sends
        with a plain status, not the PACKET_RESEND status, so resent_received stays 0 for it)."""
        total = self.packets + self.missing_packets
        return round(100.0 * (self.resent_received + self.recovered_packets) / total, 3) if total else 0.0

    def resend_request_percent(self) -> float:
        """Packets this PC asked the camera to send again (reordered or lost), in % of all packets."""
        total = self.packets + self.missing_packets
        return round(100.0 * self.resend_packets_requested / total, 3) if total else 0.0

    def as_dict(self) -> dict[str, Any]:
        d = {k: getattr(self, k) for k in self.__dataclass_fields__ if k != "started"}
        d["loss_percent"] = self.loss_percent()
        d["resend_request_percent"] = self.resend_request_percent()
        d["recovered_percent"] = self.recovered_percent()
        return d


ResendFn = Callable[[int, int, int, bool], None]


class StreamReceiver:
    """Receives one GVSP stream channel on a local UDP port (start() before the camera streams to it)."""

    def __init__(self, local_ip: str = "0.0.0.0", *, port: int = 0, rcvbuf: int = DEFAULT_RCVBUF,
                 resend: ResendFn | None = None, packet_timeout_s: float = 0.02, resend_holdoff_s: float = 0.002,
                 resend_interval_s: float = 0.025, max_resend_rounds: int = 4, block_timeout_s: float = 0.4,
                 keep_blocks: int = 8, gap_requests: bool = False, max_tail_rounds: int = 20,
                 round_packets: int = 1024) -> None:
        self.local_ip = local_ip
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, int(rcvbuf))
        except OSError:
            pass
        self._sock.bind((local_ip, port))
        self.rcvbuf = int(self._sock.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF))
        self.port = int(self._sock.getsockname()[1])
        self.resend = resend
        self.packet_timeout_s = packet_timeout_s
        self.resend_holdoff_s = resend_holdoff_s
        self.resend_interval_s = resend_interval_s
        self.max_resend_rounds = max_resend_rounds
        self.block_timeout_s = block_timeout_s
        # lane CAM2: no requests while the frame is still arriving (on the real Cognex they doubled the inbound load
        # exactly when the network card was dropping packets); after the frame, rounds of at most round_packets go on
        # while each round brings packets back (at least max_resend_rounds, at most max_tail_rounds)
        self.gap_requests = bool(gap_requests)
        self.max_tail_rounds = max(int(max_tail_rounds), int(max_resend_rounds))
        self.round_packets = max(1, int(round_packets))
        self.stats = StreamStats()
        self._payload_size = 0
        self._packet_size = 0
        self._active: dict[int, _Active] = {}
        self._finished: collections.deque[int] = collections.deque(maxlen=64)
        self._finished_set: set[int] = set()
        self._done: collections.deque[Block] = collections.deque(maxlen=max(1, keep_blocks))
        self._cond = threading.Condition()
        self._seq = 0
        self._drop_upto = 0
        self._running = False
        self._thread: threading.Thread | None = None
        self._test_mode = False
        self._test_event = threading.Event()
        self._test_len = 0
        self.last_packet_t = 0.0
        self.source: tuple[str, int] | None = None
        self._reset_ids = False
        self.priority_raised = False
        self.resend_ignored = False       # set when a camera never answers resend requests (see _finish)

    # -- control ----------------------------------------------------------------------------------
    def configure(self, payload_size: int, packet_size: int) -> None:
        """Set the expected PayloadSize and GevSCPSPacketSize before the camera starts streaming."""
        self._payload_size = max(1, int(payload_size))
        self._packet_size = int(packet_size)

    def new_acquisition(self) -> None:
        """Forget the block ids of the previous acquisition (call before AcquisitionStart).

        A camera may number its blocks from 1 again when the stream channel is set up anew: the Cognex CIC does after
        GevSCPSPacketSize is written (2026-11-25). The ids of the blocks finished before were then taken for late
        packets of old frames and every new frame was dropped ("no frame within 2000 ms", late_packets climbing)
        until the camera's numbering passed the remembered ids. The receive thread applies it (it owns that state)."""
        self._reset_ids = True

    @property
    def packet_size(self) -> int:
        return self._packet_size

    def start(self) -> StreamReceiver:
        if self._thread is None:
            self._running = True
            self._thread = threading.Thread(target=self._run, name=f"clcv-gvsp-{self.port}", daemon=True)
            self._thread.start()
        return self

    def stop(self) -> None:
        self._running = False
        try:
            self._sock.close()
        except OSError:
            pass
        if self._thread is not None:
            self._thread.join(2.0)
            self._thread = None
        with self._cond:
            self._cond.notify_all()

    def send_from(self, data: bytes, address: tuple[str, int]) -> None:
        """Send a datagram from the stream socket (opens a host firewall pinhole for the camera's source port)."""
        self._sock.sendto(data, address)

    def current_seq(self) -> int:
        return self._seq

    def flush(self) -> int:
        """Forget finished blocks and every block that has started so far; returns the current sequence."""
        with self._cond:
            self._done.clear()
            self._drop_upto = self._seq
            return self._seq

    def take(self, min_seq: int, timeout_s: float, *, oldest: bool = True) -> Block | None:
        """The first (or newest) finished block whose sequence is > min_seq; older finished blocks are dropped."""
        deadline = time.perf_counter() + max(0.0, timeout_s)
        with self._cond:
            while True:
                while self._done and self._done[0].seq <= min_seq:
                    self._done.popleft()
                if self._done:
                    if oldest:
                        return self._done.popleft()
                    block = self._done.pop()
                    self._done.clear()
                    return block
                remaining = deadline - time.perf_counter()
                if remaining <= 0 or not self._running:
                    return None
                self._cond.wait(min(remaining, 0.05))

    def in_progress(self, min_seq: int) -> list[dict[str, Any]]:
        """Blocks still being received that started after min_seq (for timeout diagnostics)."""
        for _ in range(3):
            try:
                items = list(self._active.values())
                break
            except RuntimeError:
                continue
        else:
            items = []
        out = []
        for a in items:
            if a.seq > min_seq:
                upto = a.last_pid()
                missing = sum(e - s + 1 for s, e in a.missing(upto))
                out.append({"block_id": a.block_id, "missing": missing, "packets": upto + 1})
        return out

    # -- test packets (jumbo frame check) -----------------------------------------------------------
    def arm_test(self) -> None:
        self._test_event.clear()
        self._test_len = 0
        self._test_mode = True

    def wait_test(self, timeout_s: float) -> int:
        """Length of the test datagram received after arm_test() (0 when none arrived)."""
        self._test_event.wait(timeout_s)
        self._test_mode = False
        return self._test_len

    # -- receive loop -------------------------------------------------------------------------------
    def _run(self) -> None:
        """Drain the socket without a timeout per packet (non-blocking recv, select only when it is empty).

        Lane CAM2 (real Cognex CIC, 12 MP = 8755 packets, 2026-11-25): with a busy PC the thread fell behind the wire
        (transfer 240-330 ms for a 100 ms burst) and the old loop judged blocks while their packets were still waiting
        in the socket buffer: gap requests used up the resend rounds and the block was finished "incomplete" mid-frame
        (thousands of late packets afterwards; 11 of 30 pictures lost on an idle PC, 24 of 30 loaded). Now a block is
        only judged incomplete when the socket is empty (everything that arrived has been placed) and its data stopped
        coming, and the thread runs at raised priority so other work on the PC does not starve it."""
        self.priority_raised = raise_thread_priority()
        sock = self._sock
        try:
            sock.setblocking(False)
        except OSError:
            return
        buf = bytearray(65536)
        view = memoryview(buf)
        recv_into = sock.recvfrom_into
        perf = time.perf_counter
        packet = self._packet
        tick = self._tick
        wait = select.select
        stats = self.stats
        last_tick = perf()
        src: Any = None
        while self._running:
            try:
                n, addr = recv_into(buf)
            except BlockingIOError:
                now = perf()
                tick(now, True)               # the socket is empty: gaps are real now
                last_tick = now
                try:
                    wait((sock,), (), (), 0.002 if self._active else 0.05)
                except (OSError, ValueError):
                    if not self._running:
                        break
                    time.sleep(0.002)
                continue
            except ConnectionResetError:
                continue
            except OSError:
                break
            now = perf()
            self.last_packet_t = now
            if addr != src:
                src = addr
                self.source = (str(addr[0]), int(addr[1]))
            if self._test_mode:
                self._test_len = n
                stats.test_packets += 1
                self._test_event.set()
                self._test_mode = False
                continue
            try:
                packet(view, n, now)
            except (struct.error, ValueError, IndexError):
                stats.foreign_packets += 1
            if now - last_tick >= 0.005:
                last_tick = now
                tick(now, False)              # packets still queued: early gap requests only, never give up
        with self._cond:
            self._running = False
            self._cond.notify_all()

    def _packet(self, view: memoryview, n: int, now: float) -> None:
        if n < 8 or self._payload_size <= 0:
            self.stats.foreign_packets += 1
            return
        status, block16, word = HDR.unpack_from(view, 0)
        fmt = (word >> 24) & 0x0F
        if word & 0x80000000:
            if n < 20:
                self.stats.foreign_packets += 1
                return
            _, _, _, block_id, pid = HDR_EXT.unpack_from(view, 0)
            hl, ext = 20, True
        else:
            block_id, pid, hl, ext = block16, word & 0xFFFFFF, 8, False
        if fmt not in (FMT_LEADER, FMT_TRAILER, FMT_PAYLOAD):
            self.stats.foreign_packets += 1
            return
        stats = self.stats
        stats.packets += 1
        stats.bytes += n
        if self._reset_ids:                 # a new acquisition: the camera may count its blocks from 1 again
            self._reset_ids = False
            self._finished.clear()
            self._finished_set.clear()
            self._active.clear()
        blk = self._active.get(block_id)
        if blk is None:
            if block_id in self._finished_set or (not ext and block_id == 0):
                stats.late_packets += 1
                return
            self._seq += 1
            dpp = data_per_packet(self._packet_size, ext) if self._packet_size else n - hl
            blk = _Active(block_id, self._seq, ext, self._payload_size, max(1, dpp), now)
            self._active[block_id] = blk
        blk.last_t = now
        if status & 0x8000:
            # error status: the device cannot (re)send this packet
            if pid < len(blk.got) and blk.got[pid] == 0:
                blk.got[pid] = 2
                blk.unavailable += 1
                stats.unavailable += 1
            if fmt == FMT_LEADER and pid == 0:
                blk.leader_status = status
            return
        if pid >= len(blk.got):
            blk.overflow = True
            return
        if blk.got[pid]:
            stats.duplicates += 1
            return
        if status == STATUS_RESEND:
            blk.resent += 1
            stats.resent_received += 1
        elif pid <= blk.req_upto or (blk.rounds and pid < blk.max_pid):
            blk.recovered += 1                 # a packet this PC asked for again (camera resent it or it came late)
            stats.recovered_packets += 1
        if pid > blk.max_pid + 1 and not blk.gap:
            blk.gap = True
            blk.gap_t = now
        blk.max_pid = max(blk.max_pid, pid)
        if fmt == FMT_PAYLOAD:
            size = n - hl
            dpp = blk.dpp
            if size > dpp:
                stats.size_mismatches += 1
                blk.overflow = True
                blk.got[pid] = 1
                return
            off = (pid - 1) * dpp
            end = off + size
            if end > len(blk.buf):
                blk.overflow = True
                end = len(blk.buf)
            blk.buf[off:end] = view[hl:hl + (end - off)]
            blk.data_bytes += end - off
            blk.got[pid] = 1
        elif fmt == FMT_LEADER:
            blk.leader = decode_leader(view[hl:n])
            blk.leader_status = status if status != STATUS_RESEND else 0
            blk.got[pid] = 1
            blk.n_hint = _packets_for(blk.leader, blk.dpp, blk.n_max)
        else:   # trailer
            _, size_y = decode_trailer(view[hl:n])
            blk.trailer_y = size_y
            blk.n_data = pid - 1
            blk.got[pid] = 1
        if blk.n_data is not None and blk.leader is not None and blk.trailer_y is not None and blk.complete():
            self._finish(blk, True, now)

    def _tick(self, now: float, drained: bool = True) -> None:
        """Finish complete blocks; ask for missing packets; judge a block incomplete only when drained (the socket is
        empty) and its data stopped: packets still waiting in the socket buffer are never counted as lost."""
        if not self._active:
            return
        resend = None if self.resend_ignored else self.resend
        for blk in list(self._active.values()):
            if blk.complete():
                self._finish(blk, True, now)
                continue
            if not drained:
                if resend is None or not self.gap_requests or not blk.gap \
                        or blk.gap_rounds >= 2 * self.max_resend_rounds \
                        or now - blk.gap_t < self.resend_holdoff_s or now - blk.last_request < self.resend_interval_s:
                    continue
                self._request(blk, blk.max_pid - 1 if blk.max_pid > 0 else 0, now, tail=False)
                continue
            idle = now - blk.last_t
            if idle >= self.block_timeout_s:
                self._finish(blk, False, now)
                continue
            more = blk.rounds < self.max_resend_rounds or \
                (blk.rounds < self.max_tail_rounds and blk.data_bytes > blk.count_at_request)
            exhausted = resend is None or not more
            quiet = idle >= self.packet_timeout_s and \
                now - blk.last_request >= max(self.resend_interval_s * 2, self.packet_timeout_s)
            if exhausted and quiet and (blk.n_data is not None or blk.rounds >= self.max_resend_rounds):
                self._finish(blk, False, now)
                continue
            if resend is None or now - blk.last_request < self.resend_interval_s:
                continue
            if idle >= self.packet_timeout_s:
                if more:
                    self._request(blk, blk.last_pid(), now, tail=True)       # tail and trailer included
            elif self.gap_requests and blk.gap and now - blk.gap_t >= self.resend_holdoff_s \
                    and blk.gap_rounds < 2 * self.max_resend_rounds:
                self._request(blk, blk.max_pid - 1 if blk.max_pid > 0 else 0, now, tail=False)

    def _request(self, blk: _Active, upto: int, now: float, *, tail: bool) -> None:
        """Ask the camera for missing packets. Mid-frame (gap) requests ask each packet once (a storm of repeated
        requests made the real Cognex re-send so much that the PC's network card dropped even more); a tail round,
        after the data stopped, asks again for everything still missing."""
        ranges = blk.missing(upto) if tail else blk.missing(upto, blk.req_upto + 1)
        if not tail:
            blk.req_upto = max(blk.req_upto, upto)
        if not ranges:
            blk.gap = False
            return
        if tail:
            blk.rounds += 1
        else:
            blk.gap_rounds += 1
        blk.last_request = now
        blk.count_at_request = blk.data_bytes      # progress check of the next round
        resend = self.resend
        if resend is None:
            return
        budget = self.round_packets
        for first, last in ranges[:64]:
            if budget <= 0:
                break
            last = min(last, first + budget - 1)
            budget -= last - first + 1
            try:
                resend(blk.block_id, first, last, blk.extended)
            except Exception:  # noqa: BLE001 - a failed request is just a lost chance
                _log.debug("PACKETRESEND request failed", exc_info=True)
            count = last - first + 1
            blk.requested += count
            self.stats.resend_requests += 1
            self.stats.resend_packets_requested += count

    def _finish(self, blk: _Active, complete: bool, now: float) -> None:
        self._active.pop(blk.block_id, None)
        if len(self._finished) == self._finished.maxlen:
            self._finished_set.discard(self._finished[0])
        self._finished.append(blk.block_id)
        self._finished_set.add(blk.block_id)
        upto = blk.last_pid()
        missing = sum(e - s + 1 for s, e in blk.missing(upto)) + blk.unavailable
        reason = ""
        if blk.overflow:
            complete = False
            reason = "packets larger than the configured packet size or payload (packet size mismatch)"
        elif not complete:
            parts = []
            if blk.leader is None:
                parts.append("leader")
            if blk.trailer_y is None:
                parts.append("trailer")
            reason = f"{missing} of {upto + 1} packets missing" + (f" (incl. {', '.join(parts)})" if parts else "")
        elif blk.leader_status:
            complete = False
            reason = f"leader status 0x{blk.leader_status:04X}"
        if complete:
            self.stats.frames_complete += 1
        else:
            self.stats.frames_incomplete += 1
            self.stats.missing_packets += missing
        st = self.stats
        if not self.resend_ignored and st.resend_packets_requested >= 5000 and st.resent_received == 0 \
                and st.recovered_packets == 0 and st.unavailable == 0:
            self.resend_ignored = True         # the camera never answers: stop asking (CPU and link stay free)
            _log.info("GVSP: the camera answered none of %d re-requested packets; no more resend requests",
                      st.resend_packets_requested)
        block = Block(block_id=blk.block_id, seq=blk.seq, extended=blk.extended, leader=blk.leader, data=blk.buf,
                      data_bytes=blk.data_bytes, complete=complete, total_packets=upto + 1,
                      missing_packets=0 if complete else missing, resend_requested=blk.requested,
                      resent_received=blk.resent + blk.recovered, first_t=blk.first_t, last_t=blk.last_t,
                      trailer_size_y=blk.trailer_y, reason=reason, leader_status=blk.leader_status)
        with self._cond:
            if blk.seq > self._drop_upto:
                self._done.append(block)
                self._cond.notify_all()
