"""GigE Vision Control Protocol (GVCP, UDP port 3956): packet codec and a client with retries.

Why hand-written: the protocol is small and fully specified (GigE Vision 2.x, chapter "GVCP"), and doing it in
Python removes every vendor runtime from the station. The codec functions are pure (byte-exact tests); GvcpClient
adds what makes it reliable on a real network:

* one outstanding command at a time per device (a lock), a fresh non-zero req_id per command, the same req_id for
  its retransmissions, stale or foreign acknowledgements ignored;
* per-attempt timeout (default 0.5 s) and retry count (default 3), PENDING_ACK extends the deadline by the time the
  device announces (GigE Vision 2.0);
* READMEM/WRITEMEM split into <= 536-byte, 4-byte-aligned chunks; unaligned accesses widened (read) or done as
  read-modify-write (write); 4-byte aligned single registers use READREG/WRITEREG;
* device status codes become GvcpError with the spec name ("GEV_STATUS_ACCESS_DENIED") and the address;
* Windows reports an ICMP "port unreachable" as ConnectionResetError on the next recv: treated as "no answer".
"""
from __future__ import annotations

import ipaddress
import socket
import struct
import threading
import time
from dataclasses import dataclass, field
from enum import IntEnum

from . import netif

GVCP_PORT = 3956
GVCP_KEY = 0x42
FLAG_ACK_REQUIRED = 0x01
FLAG_BROADCAST_ACK = 0x10     # DISCOVERY_CMD, GigE Vision 2.0: the device may broadcast its acknowledge
FLAG_EXTENDED_ID = 0x10       # PACKETRESEND_CMD, GigE Vision 2.0: 64-bit block id / 32-bit packet id
HEADER = struct.Struct(">BBHHH")      # command: key, flags, command, length, req_id
ACK_HEADER = struct.Struct(">HHHH")   # acknowledge: status, answer, length, ack_id
MAX_PAYLOAD = 540                     # GVCP payload limit (576-byte IP datagram minus headers)
MAX_MEM = 536                         # READMEM/WRITEMEM data per command
MAX_READREG = 135
MAX_WRITEREG = 67
DISCOVERY_ACK_SIZE = 0xF8


class Cmd(IntEnum):
    DISCOVERY = 0x0002
    DISCOVERY_ACK = 0x0003
    FORCEIP = 0x0004
    FORCEIP_ACK = 0x0005
    PACKETRESEND = 0x0040
    READREG = 0x0080
    READREG_ACK = 0x0081
    WRITEREG = 0x0082
    WRITEREG_ACK = 0x0083
    READMEM = 0x0084
    READMEM_ACK = 0x0085
    WRITEMEM = 0x0086
    WRITEMEM_ACK = 0x0087
    PENDING_ACK = 0x0089


class Reg(IntEnum):
    """Bootstrap registers (GigE Vision 2.x, table "Bootstrap Registers")."""
    VERSION = 0x0000
    DEVICE_MODE = 0x0004
    MAC_HIGH = 0x0008
    MAC_LOW = 0x000C
    IP_CONFIG_OPTIONS = 0x0010
    IP_CONFIG_CURRENT = 0x0014
    CURRENT_IP = 0x0024
    CURRENT_SUBNET = 0x0034
    CURRENT_GATEWAY = 0x0044
    MANUFACTURER_NAME = 0x0048      # 32 bytes
    MODEL_NAME = 0x0068             # 32 bytes
    DEVICE_VERSION = 0x0088         # 32 bytes
    MANUFACTURER_INFO = 0x00A8      # 48 bytes
    SERIAL_NUMBER = 0x00D8          # 16 bytes
    USER_NAME = 0x00E8              # 16 bytes
    FIRST_URL = 0x0200              # 512 bytes
    SECOND_URL = 0x0400             # 512 bytes
    NUM_INTERFACES = 0x0600
    PERSISTENT_IP = 0x064C
    PERSISTENT_SUBNET = 0x065C
    PERSISTENT_GATEWAY = 0x066C
    NUM_MESSAGE_CHANNELS = 0x0900
    NUM_STREAM_CHANNELS = 0x0904
    GVCP_CAPABILITY = 0x0934
    HEARTBEAT_TIMEOUT = 0x0938
    TIMESTAMP_FREQ_HIGH = 0x093C
    TIMESTAMP_FREQ_LOW = 0x0940
    TIMESTAMP_CONTROL = 0x0944      # bit 30 (0x2) latch, bit 31 (0x1) reset
    TIMESTAMP_VALUE_HIGH = 0x0948
    TIMESTAMP_VALUE_LOW = 0x094C
    GVCP_CONFIGURATION = 0x0954
    CCP = 0x0A00                    # control channel privilege
    SCP0 = 0x0D00                   # stream channel port (host port in bits 16-31)
    SCPS0 = 0x0D04                  # stream channel packet size
    SCPD0 = 0x0D08                  # stream channel packet delay
    SCDA0 = 0x0D18                  # stream channel destination address
    SCSP0 = 0x0D1C                  # stream channel source port (GigE Vision 1.1+)
    SCC0 = 0x0D20                   # stream channel capability
    SCCFG0 = 0x0D24                 # stream channel configuration


CCP_EXCLUSIVE = 0x1
CCP_CONTROL = 0x2
SCPS_FIRE_TEST = 0x80000000
SCPS_DONT_FRAGMENT = 0x40000000
CAP_MULTIPLE_READ = 0x1
CAP_WRITEMEM = 0x2
CAP_PACKETRESEND = 0x4
CAP_PENDING_ACK = 0x20
IP_PERSISTENT = 0x1
IP_DHCP = 0x2
IP_LLA = 0x4

STATUS_NAMES: dict[int, str] = {
    0x0000: "SUCCESS", 0x0100: "PACKET_RESEND", 0x8001: "NOT_IMPLEMENTED", 0x8002: "INVALID_PARAMETER",
    0x8003: "INVALID_ADDRESS", 0x8004: "WRITE_PROTECT", 0x8005: "BAD_ALIGNMENT", 0x8006: "ACCESS_DENIED",
    0x8007: "BUSY", 0x8008: "LOCAL_PROBLEM", 0x8009: "MSG_MISMATCH", 0x800A: "INVALID_PROTOCOL",
    0x800B: "NO_MSG", 0x800C: "PACKET_UNAVAILABLE", 0x800D: "DATA_OVERRUN", 0x800E: "INVALID_HEADER",
    0x800F: "WRONG_CONFIG", 0x8010: "PACKET_NOT_YET_AVAILABLE", 0x8011: "PACKET_AND_PREV_REMOVED_FROM_MEMORY",
    0x8012: "PACKET_REMOVED_FROM_MEMORY", 0x8013: "NO_REF_TIME", 0x8014: "PACKET_TEMPORARILY_UNAVAILABLE",
    0x8015: "OVERFLOW", 0x8016: "ACTION_LATE", 0x8017: "LEADER_TRAILER_OVERFLOW", 0x8FFF: "ERROR",
}
STATUS_ACCESS_DENIED = 0x8006
STATUS_PACKET_UNAVAILABLE = 0x800C


def status_name(status: int) -> str:
    return "GEV_STATUS_" + STATUS_NAMES.get(int(status), f"0x{int(status):04X}")


class GvcpError(RuntimeError):
    """The device answered with a non-success status."""

    def __init__(self, status: int, command: str, address: int | None = None, detail: str = "") -> None:
        self.status = int(status)
        self.command = command
        self.address = address
        where = f" at 0x{address:08X}" if address is not None else ""
        hint = {STATUS_ACCESS_DENIED: " (another program controls the camera, or this PC does not hold control)",
                0x8004: " (register is read-only, or locked while the camera is acquiring)",
                0x8003: " (the camera does not implement this register)"}.get(self.status, "")
        super().__init__(f"{command}{where}: {status_name(status)}{hint}{(': ' + detail) if detail else ''}")


class GvcpTimeout(TimeoutError):
    """No valid acknowledge after all retries."""


# --------------------------------------------------------------------------------------------- codec

def encode_command(command: int, req_id: int, payload: bytes = b"", flags: int = FLAG_ACK_REQUIRED) -> bytes:
    if len(payload) > MAX_PAYLOAD or len(payload) % 4:
        raise ValueError(f"GVCP payload must be a multiple of 4 bytes and <= {MAX_PAYLOAD} (got {len(payload)})")
    if not 0 < req_id <= 0xFFFF:
        raise ValueError("req_id must be 1..65535")
    return HEADER.pack(GVCP_KEY, flags & 0xFF, int(command), len(payload), req_id) + payload


@dataclass(frozen=True)
class Command:
    flags: int
    command: int
    req_id: int
    payload: bytes


def decode_command(data: bytes) -> Command:
    if len(data) < HEADER.size:
        raise ValueError("GVCP command shorter than its header")
    key, flags, command, length, req_id = HEADER.unpack_from(data)
    if key != GVCP_KEY:
        raise ValueError(f"not a GVCP command (key 0x{key:02X})")
    payload = bytes(data[HEADER.size:HEADER.size + length])
    if len(payload) != length:
        raise ValueError("GVCP command payload truncated")
    return Command(flags, command, req_id, payload)


@dataclass(frozen=True)
class Ack:
    status: int
    answer: int
    ack_id: int
    payload: bytes


def encode_ack(status: int, answer: int, ack_id: int, payload: bytes = b"") -> bytes:
    return ACK_HEADER.pack(int(status) & 0xFFFF, int(answer), len(payload), ack_id) + payload


def decode_ack(data: bytes) -> Ack:
    if len(data) < ACK_HEADER.size:
        raise ValueError("GVCP acknowledge shorter than its header")
    status, answer, length, ack_id = ACK_HEADER.unpack_from(data)
    payload = bytes(data[ACK_HEADER.size:ACK_HEADER.size + length])
    if len(payload) != length:
        raise ValueError("GVCP acknowledge payload truncated")
    return Ack(status, answer, ack_id, payload)


def readreg_payload(addresses: list[int]) -> bytes:
    for a in addresses:
        if a % 4:
            raise ValueError(f"register address 0x{a:X} is not 4-byte aligned")
    return b"".join(struct.pack(">I", a) for a in addresses)


def writereg_payload(pairs: list[tuple[int, int]]) -> bytes:
    for a, _ in pairs:
        if a % 4:
            raise ValueError(f"register address 0x{a:X} is not 4-byte aligned")
    return b"".join(struct.pack(">II", a, v & 0xFFFFFFFF) for a, v in pairs)


def readmem_payload(address: int, count: int) -> bytes:
    if address % 4 or count % 4 or not 0 < count <= MAX_MEM:
        raise ValueError(f"READMEM needs a 4-byte aligned address and count <= {MAX_MEM} (0x{address:X}, {count})")
    return struct.pack(">IHH", address, 0, count)


def writemem_payload(address: int, data: bytes) -> bytes:
    if address % 4 or len(data) % 4 or not 0 < len(data) <= MAX_MEM:
        raise ValueError(f"WRITEMEM needs a 4-byte aligned address and <= {MAX_MEM} bytes in multiples of 4")
    return struct.pack(">I", address) + bytes(data)


def mac_bytes(mac: str) -> bytes:
    parts = mac.replace("-", ":").split(":")
    if len(parts) != 6:
        raise ValueError(f"invalid MAC address {mac!r}")
    try:
        return bytes(int(p, 16) for p in parts)
    except ValueError as exc:
        raise ValueError(f"invalid MAC address {mac!r}") from exc


def mac_text(raw: bytes) -> str:
    return ":".join(f"{b:02X}" for b in raw)


def ip_bytes(ip: str) -> bytes:
    return ipaddress.IPv4Address(ip).packed


def forceip_payload(mac: str, ip: str, subnet: str, gateway: str = "0.0.0.0") -> bytes:
    """FORCEIP_CMD payload (56 bytes): MAC at 0x02, IP at 0x14, subnet at 0x24, gateway at 0x34."""
    m = mac_bytes(mac)
    out = bytearray(0x38)
    out[2:8] = m
    out[0x14:0x18] = ip_bytes(ip)
    out[0x24:0x28] = ip_bytes(subnet)
    out[0x34:0x38] = ip_bytes(gateway)
    return bytes(out)


def parse_forceip_payload(payload: bytes) -> tuple[str, str, str, str]:
    if len(payload) < 0x38:
        raise ValueError("FORCEIP payload too short")
    ip = lambda o: str(ipaddress.IPv4Address(bytes(payload[o:o + 4])))
    return mac_text(payload[2:8]), ip(0x14), ip(0x24), ip(0x34)


def packetresend_payload(channel: int, block_id: int, first: int, last: int, extended: bool = False) -> bytes:
    """PACKETRESEND_CMD payload: standard (16-bit block id, 24-bit packet ids) or extended (64-bit block id)."""
    if extended:
        return struct.pack(">HHIIII", channel, 0, first, last, (block_id >> 32) & 0xFFFFFFFF, block_id & 0xFFFFFFFF)
    return struct.pack(">HHII", channel, block_id & 0xFFFF, first & 0xFFFFFF, last & 0xFFFFFF)


def parse_packetresend_payload(payload: bytes, extended: bool) -> tuple[int, int, int, int]:
    """-> (channel, block_id, first_packet_id, last_packet_id)."""
    if extended:
        channel, _, first, last, hi, lo = struct.unpack_from(">HHIIII", payload)
        return channel, (hi << 32) | lo, first, last
    channel, block, first, last = struct.unpack_from(">HHII", payload)
    return channel, block, first & 0xFFFFFF, last & 0xFFFFFF


# --------------------------------------------------------------------------------------------- discovery ack

def _text(raw: bytes) -> str:
    return bytes(raw).split(b"\x00", 1)[0].decode("utf-8", errors="replace").strip()


def _put_text(buf: bytearray, offset: int, size: int, text: str) -> None:
    data = text.encode("utf-8")[: size - 1]
    buf[offset:offset + size] = data + b"\x00" * (size - len(data))


@dataclass(frozen=True)
class DiscoveryInfo:
    spec_major: int
    spec_minor: int
    device_mode: int
    mac: str
    ip_options: int
    ip_current: int
    ip: str
    subnet: str
    gateway: str
    manufacturer: str
    model: str
    device_version: str
    manufacturer_info: str
    serial: str
    user_name: str

    @property
    def big_endian(self) -> bool:
        return bool(self.device_mode >> 31 & 1)

    @property
    def device_class(self) -> int:
        """0 transmitter (camera), 1 receiver, 2 transceiver, 3 peripheral."""
        return self.device_mode >> 28 & 0x7

    @property
    def charset(self) -> int:
        return self.device_mode & 0xFF

    def ip_config(self, current: bool = True) -> dict[str, bool]:
        value = self.ip_current if current else self.ip_options
        return {"persistent": bool(value & IP_PERSISTENT), "dhcp": bool(value & IP_DHCP), "lla": bool(value & IP_LLA)}


def parse_discovery_ack(payload: bytes) -> DiscoveryInfo:
    """Decode a DISCOVERY_ACK payload (the first 0xF8 bytes of the bootstrap registers)."""
    if len(payload) < DISCOVERY_ACK_SIZE:
        raise ValueError(f"DISCOVERY_ACK payload has {len(payload)} bytes, expected {DISCOVERY_ACK_SIZE}")
    major, minor, mode = struct.unpack_from(">HHI", payload, 0)
    mac = mac_text(payload[0x0A:0x10])
    options, current = struct.unpack_from(">II", payload, 0x10)
    ip = lambda o: str(ipaddress.IPv4Address(bytes(payload[o:o + 4])))
    return DiscoveryInfo(
        spec_major=major, spec_minor=minor, device_mode=mode, mac=mac, ip_options=options, ip_current=current,
        ip=ip(0x24), subnet=ip(0x34), gateway=ip(0x44), manufacturer=_text(payload[0x48:0x68]),
        model=_text(payload[0x68:0x88]), device_version=_text(payload[0x88:0xA8]),
        manufacturer_info=_text(payload[0xA8:0xD8]), serial=_text(payload[0xD8:0xE8]),
        user_name=_text(payload[0xE8:0xF8]))


def build_discovery_ack(info: DiscoveryInfo) -> bytes:
    """Inverse of parse_discovery_ack (emulator and tests)."""
    buf = bytearray(DISCOVERY_ACK_SIZE)
    struct.pack_into(">HHI", buf, 0, info.spec_major, info.spec_minor, info.device_mode)
    buf[0x0A:0x10] = mac_bytes(info.mac)
    struct.pack_into(">II", buf, 0x10, info.ip_options, info.ip_current)
    buf[0x24:0x28] = ip_bytes(info.ip)
    buf[0x34:0x38] = ip_bytes(info.subnet)
    buf[0x44:0x48] = ip_bytes(info.gateway)
    for offset, size, text in ((0x48, 32, info.manufacturer), (0x68, 32, info.model), (0x88, 32, info.device_version),
                               (0xA8, 48, info.manufacturer_info), (0xD8, 16, info.serial),
                               (0xE8, 16, info.user_name)):
        _put_text(buf, offset, size, text)
    return bytes(buf)


# --------------------------------------------------------------------------------------------- client

@dataclass
class ClientStats:
    commands: int = 0
    retries: int = 0
    timeouts: int = 0
    pending_acks: int = 0
    errors: int = 0
    stale_acks: int = 0
    last_ok: float = field(default=0.0)


class GvcpClient:
    """Control-channel client for one device (thread-safe; one outstanding command at a time)."""

    def __init__(self, device_ip: str, port: int = GVCP_PORT, *, local_ip: str = "0.0.0.0",
                 timeout_s: float = 0.5, retries: int = 3, interface: str = "") -> None:
        self.device_ip = str(device_ip)
        self.port = int(port)
        self.timeout_s = float(timeout_s)
        self.retries = max(1, int(retries))
        self.stats = ClientStats()
        self._lock = threading.Lock()
        self._id_lock = threading.Lock()
        self._req_id = int(time.monotonic_ns() // 1000) % 0xFFFE + 1
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            netif.bind_interface(self._sock, interface)
            self._sock.bind((local_ip, 0))
            self._sock.connect((self.device_ip, self.port))   # only this device's answers reach us
        except OSError:
            self._sock.close()
            raise
        self._closed = False

    @property
    def local_address(self) -> tuple[str, int]:
        host, port = self._sock.getsockname()[:2]
        return str(host), int(port)

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
                self._sock.close()

    def next_req_id(self) -> int:
        with self._id_lock:
            self._req_id = self._req_id + 1 if self._req_id < 0xFFFF else 1
            return self._req_id

    # -- transport --------------------------------------------------------------------------------
    def transaction(self, command: int, payload: bytes, *, name: str = "", address: int | None = None,
                    timeout_s: float | None = None, retries: int | None = None) -> Ack:
        """Send a command and return its successful acknowledge (raises GvcpError / GvcpTimeout)."""
        label = name or Cmd(command).name
        attempt_timeout = self.timeout_s if timeout_s is None else float(timeout_s)
        attempts = self.retries if retries is None else max(1, int(retries))
        with self._lock:
            if self._closed:
                raise ConnectionError(f"GVCP channel to {self.device_ip} is closed")
            req_id = self.next_req_id()
            packet = encode_command(command, req_id, payload)
            self.stats.commands += 1
            for attempt in range(attempts):
                if attempt:
                    self.stats.retries += 1
                try:
                    self._sock.send(packet)
                except OSError as exc:
                    self.stats.errors += 1
                    raise ConnectionError(f"{label}: cannot send to {self.device_ip}:{self.port}: {exc}") from exc
                ack = self._wait_ack(command + 1, req_id, attempt_timeout)
                if ack is None:
                    continue
                if ack.status != 0:
                    self.stats.errors += 1
                    raise GvcpError(ack.status, label, address)
                self.stats.last_ok = time.perf_counter()
                return ack
            self.stats.timeouts += 1
            raise GvcpTimeout(f"{label}: no answer from {self.device_ip} after {attempts} tries of "
                              f"{attempt_timeout:.2f} s" + (f" (address 0x{address:08X})" if address is not None
                                                            else ""))

    def _wait_ack(self, answer: int, req_id: int, timeout_s: float) -> Ack | None:
        deadline = time.perf_counter() + timeout_s
        while True:
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                return None
            self._sock.settimeout(remaining)
            try:
                data = self._sock.recv(2048)
            except TimeoutError:
                return None
            except ConnectionResetError:      # Windows: ICMP port unreachable from an earlier send
                time.sleep(min(0.02, max(0.0, deadline - time.perf_counter())))
                continue
            except OSError:
                return None
            try:
                ack = decode_ack(data)
            except ValueError:
                continue
            if ack.ack_id != req_id:
                self.stats.stale_acks += 1
                continue
            if ack.answer == Cmd.PENDING_ACK:
                self.stats.pending_acks += 1
                extra_ms = struct.unpack_from(">HH", ack.payload)[1] if len(ack.payload) >= 4 else 0
                deadline = time.perf_counter() + extra_ms / 1000.0 + timeout_s
                continue
            if ack.answer != answer:
                self.stats.stale_acks += 1
                continue
            return ack

    def send_no_ack(self, command: int, payload: bytes, flags: int = 0) -> None:
        """Fire-and-forget command (PACKETRESEND_CMD). Safe to call from the stream thread."""
        packet = encode_command(command, self.next_req_id(), payload, flags=flags)
        try:
            self._sock.send(packet)
        except OSError:
            pass

    # -- registers --------------------------------------------------------------------------------
    def read_regs(self, addresses: list[int]) -> list[int]:
        out: list[int] = []
        for i in range(0, len(addresses), MAX_READREG):
            chunk = addresses[i:i + MAX_READREG]
            ack = self.transaction(Cmd.READREG, readreg_payload(chunk), address=chunk[0])
            if len(ack.payload) < 4 * len(chunk):
                raise GvcpError(0x8FFF, "READREG", chunk[0], "short answer")
            out.extend(struct.unpack_from(f">{len(chunk)}I", ack.payload))
        return out

    def read_reg(self, address: int) -> int:
        return self.read_regs([address])[0]

    def write_regs(self, pairs: list[tuple[int, int]]) -> None:
        for i in range(0, len(pairs), MAX_WRITEREG):
            chunk = pairs[i:i + MAX_WRITEREG]
            self.transaction(Cmd.WRITEREG, writereg_payload(chunk), address=chunk[0][0])

    def write_reg(self, address: int, value: int) -> None:
        self.write_regs([(address, value)])

    # -- memory -----------------------------------------------------------------------------------
    def read_mem(self, address: int, size: int) -> bytes:
        if size <= 0:
            return b""
        start = address & ~3
        end = (address + size + 3) & ~3
        out = bytearray()
        pos = start
        while pos < end:
            count = min(MAX_MEM, end - pos)
            ack = self.transaction(Cmd.READMEM, readmem_payload(pos, count), address=pos)
            data = ack.payload[4:4 + count]
            if len(data) != count:
                raise GvcpError(0x8FFF, "READMEM", pos, f"answer has {len(data)} of {count} bytes")
            out += data
            pos += count
        skip = address - start
        return bytes(out[skip:skip + size])

    def write_mem(self, address: int, data: bytes) -> None:
        data = bytes(data)
        if not data:
            return
        start = address & ~3
        end = (address + len(data) + 3) & ~3
        if start != address or end != address + len(data):
            block = bytearray(self.read_mem(start, end - start))     # read-modify-write for unaligned edges
            block[address - start:address - start + len(data)] = data
            address, data = start, bytes(block)
        for pos in range(0, len(data), MAX_MEM):
            chunk = data[pos:pos + MAX_MEM]
            self.transaction(Cmd.WRITEMEM, writemem_payload(address + pos, chunk), address=address + pos)

    def read_string(self, address: int, size: int) -> str:
        return _text(self.read_mem(address, size))

    # -- GenApi-style access (used by the GenApi port) ------------------------------------------------
    def read(self, address: int, length: int) -> bytes:
        if length == 4 and address % 4 == 0:
            return struct.pack(">I", self.read_reg(address))
        return self.read_mem(address, length)

    def write(self, address: int, data: bytes) -> None:
        if len(data) == 4 and address % 4 == 0:
            self.write_reg(address, struct.unpack(">I", bytes(data))[0])
        else:
            self.write_mem(address, data)
