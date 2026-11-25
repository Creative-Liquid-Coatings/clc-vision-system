"""GigE Vision camera emulator: GVCP + GVSP on 127.0.0.1 with a small GenICam XML (tests, demos, training).

What it implements (enough to exercise every path of the built-in driver without hardware):
* GVCP: DISCOVERY (bootstrap 0x0000-0x00F7), FORCEIP (temporary IP when the MAC matches), READREG/WRITEREG (up to
  the GVCP limits), READMEM/WRITEMEM (4-byte aligned, <= 536 bytes), PACKETRESEND, PENDING_ACK (optional, on
  AcquisitionStart), status codes (INVALID_ADDRESS, BAD_ALIGNMENT, ACCESS_DENIED, WRITE_PROTECT);
* control privilege: one controlling application (IP and port); writes from others are ACCESS_DENIED; the heartbeat
  timeout (0x0938) drops control and stops acquisition when the controller goes silent;
* stream channel 0 (SCP, SCPS with the "fire test packet" bit, SCPD, SCDA, SCSP), GVSP leader/payload/trailer in
  standard or extended-id format, block ids 1..65535 wrapping to 1, packet resend with status PACKET_RESEND;
* GenICam XML (zipped by default) in device memory, referenced by "Local:clcv_emulator.zip;100000;<len>": Width,
  Height, OffsetX/Y (pIsLocked by TLParamsLocked, WidthMax/HeightMax as IntSwissKnife), PixelFormat, ExposureTime
  (Float through a Converter, raw unit 0.1 us), Gain (Converter, 0.01 dB), ResultingFrameRate (SwissKnife),
  ExposureAuto/GainAuto, TriggerSelector/Mode/Source/Activation, TriggerSoftware, AcquisitionMode/Start/Stop,
  TLParamsLocked, PayloadSize, GevSCPSPacketSize (MaskedIntReg), GevSCPD, GevHeartbeatTimeout, DeviceVendorName,
  DeviceModelName, DeviceVersion, DeviceManufacturerInfo, DeviceSerialNumber, DeviceUserID;
* deterministic test patterns (mono ramps, colour bars sampled into any Bayer pattern) so tests can compare the
  received image bit-exactly (expected_values / expected_payload);
* fault injection: packet loss (first transmission only, so resend recovers it), reordering, dropped leader or
  trailer, disabled resend (or "packet unavailable" answers), blocked stream (firewall), test-packet MTU limit.

The device reports manufacturer info "CLCV-EMULATOR ..." so the driver gives it WEAK identity (never production).
"""
from __future__ import annotations

import collections
import io
import random
import socket
import struct
import threading
import time
import zipfile
from dataclasses import dataclass
from typing import Any, Self

import numpy as np

from .discovery import EMULATOR_MARKER
from .gvcp import (
    CCP_CONTROL,
    CCP_EXCLUSIVE,
    DISCOVERY_ACK_SIZE,
    FLAG_EXTENDED_ID,
    MAX_MEM,
    SCPS_FIRE_TEST,
    STATUS_ACCESS_DENIED,
    Cmd,
    Reg,
    decode_command,
    encode_ack,
    ip_bytes,
    mac_bytes,
    parse_forceip_payload,
    parse_packetresend_payload,
)
from .gvsp import (
    FMT_LEADER,
    FMT_PAYLOAD,
    FMT_TRAILER,
    STATUS_RESEND,
    Leader,
    encode_header,
    encode_leader,
    encode_trailer,
)
from .pixels import BY_NAME, encode, lookup, mosaic

XML_ADDR = 0x00100000
DEV = 0x00020000
ADDR = {name: DEV + 4 * i for i, name in enumerate((
    "Width", "Height", "OffsetX", "OffsetY", "PixelFormat", "ExposureTimeRaw", "GainRaw", "TriggerSelector",
    "TriggerMode", "TriggerSource", "TriggerSoftware", "AcquisitionMode", "AcquisitionStart", "AcquisitionStop",
    "PayloadSize", "SensorWidth", "SensorHeight", "ExposureAuto", "GainAuto", "TLParamsLocked", "TriggerActivation"))}
LOCKED_REGS = {ADDR[n] for n in ("Width", "Height", "OffsetX", "OffsetY", "PixelFormat")}
STATUS_INVALID_ADDRESS = 0x8003
STATUS_WRITE_PROTECT = 0x8004
STATUS_BAD_ALIGNMENT = 0x8005
STATUS_INVALID_PARAMETER = 0x8002
STATUS_NOT_IMPLEMENTED = 0x8001
TRIGGER_SOURCES = {"Software": 0, "Line1": 1}
MONO_FORMATS = ("Mono8", "Mono10", "Mono12", "Mono16", "Mono10Packed", "Mono12Packed", "Mono10p", "Mono12p")


def _colour_formats(pattern: str) -> tuple[str, ...]:
    p = pattern
    return (f"Bayer{p}8", f"Bayer{p}10", f"Bayer{p}12", f"Bayer{p}12Packed", f"Bayer{p}10p", f"Bayer{p}12p",
            "RGB8", "BGR8", "YUV422_8_UYVY", "Mono8")


def emulator_xml(*, model: str, formats: tuple[str, ...], software_trigger: bool = True) -> str:
    """The GenICam description served by the emulator (GenApi schema 1.1)."""
    def intreg(name: str, addr: int, access: str = "RW", cache: str = "WriteThrough") -> str:
        return (f'<IntReg Name="{name}"><Address>0x{addr:X}</Address><Length>4</Length><AccessMode>{access}'
                f'</AccessMode><pPort>Device</pPort><Cachable>{cache}</Cachable><Sign>Unsigned</Sign>'
                f'<Endianess>BigEndian</Endianess></IntReg>')

    def masked(name: str, addr: int, access: str = "RW") -> str:
        return (f'<MaskedIntReg Name="{name}"><Address>0x{addr:X}</Address><Length>4</Length><AccessMode>{access}'
                f'</AccessMode><pPort>Device</pPort><Cachable>NoCache</Cachable><LSB>31</LSB><MSB>16</MSB>'
                f'<Sign>Unsigned</Sign><Endianess>BigEndian</Endianess></MaskedIntReg>')

    def string(name: str, addr: int, length: int, access: str = "RO") -> str:
        return (f'<StringReg Name="{name}" NameSpace="Standard"><Address>0x{addr:X}</Address><Length>{length}'
                f'</Length><AccessMode>{access}</AccessMode><pPort>Device</pPort></StringReg>')

    def enum(name: str, entries: list[tuple[str, int]], reg: str, locked: bool = False) -> str:
        body = "".join(f'<EnumEntry Name="{sym}" NameSpace="Standard"><Value>{val}</Value></EnumEntry>'
                       for sym, val in entries)
        lock = "<pIsLocked>TLParamsLocked</pIsLocked>" if locked else ""
        return f'<Enumeration Name="{name}" NameSpace="Standard">{lock}{body}<pValue>{reg}</pValue></Enumeration>'

    def command(name: str, reg: str) -> str:
        return (f'<Command Name="{name}" NameSpace="Standard"><pValue>{reg}</pValue><CommandValue>1</CommandValue>'
                f'</Command>')

    def integer(name: str, reg: str, extra: str = "", locked: bool = False) -> str:
        lock = "<pIsLocked>TLParamsLocked</pIsLocked>" if locked else ""
        return f'<Integer Name="{name}" NameSpace="Standard">{lock}<pValue>{reg}</pValue>{extra}</Integer>'

    a = ADDR
    pix = [(f, BY_NAME[f].code) for f in formats]
    sources = [("Software", 0), ("Line1", 1)] if software_trigger else [("Line1", 1)]
    trig_cat = "<pFeature>TriggerSoftware</pFeature>" if software_trigger else ""
    parts = [
        '<?xml version="1.0" encoding="utf-8"?>',
        (f'<RegisterDescription ModelName="{model}" VendorName="CLCVision" ToolTip="CLC Vision GigE Vision emulator" '
        'StandardNameSpace="GEV" SchemaMajorVersion="1" SchemaMinorVersion="1" SchemaSubMinorVersion="0" '
        'MajorVersion="1" MinorVersion="0" SubMinorVersion="0" ProductGuid="5D2E5C8A-0B7B-4C59-9E61-1C1A2B3C4D5E" '
        'VersionGuid="5D2E5C8A-0B7B-4C59-9E61-1C1A2B3C4D5F" xmlns="http://www.genicam.org/GenApi/Version_1_1" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xsi:schemaLocation="http://www.genicam.org/GenApi/'
        'Version_1_1 http://www.genicam.org/GenApi/GenApiSchema_Version_1_1.xsd">'),
        ('<Category Name="Root" NameSpace="Standard"><pFeature>DeviceControl</pFeature><pFeature>ImageFormatControl'
        '</pFeature><pFeature>AcquisitionControl</pFeature><pFeature>AnalogControl</pFeature><pFeature>'
        'TransportLayerControl</pFeature></Category>'),
        ('<Category Name="DeviceControl" NameSpace="Standard"><pFeature>DeviceVendorName</pFeature><pFeature>'
        'DeviceModelName</pFeature><pFeature>DeviceVersion</pFeature><pFeature>DeviceManufacturerInfo</pFeature>'
        '<pFeature>DeviceSerialNumber</pFeature><pFeature>DeviceUserID</pFeature></Category>'),
        string("DeviceVendorName", 0x48, 32), string("DeviceModelName", 0x68, 32), string("DeviceVersion", 0x88, 32),
        string("DeviceManufacturerInfo", 0xA8, 48), string("DeviceSerialNumber", 0xD8, 16),
        string("DeviceUserID", 0xE8, 16, "RW"),
        ('<Category Name="ImageFormatControl" NameSpace="Standard"><pFeature>SensorWidth</pFeature><pFeature>'
        'SensorHeight</pFeature><pFeature>WidthMax</pFeature><pFeature>HeightMax</pFeature><pFeature>Width'
        '</pFeature><pFeature>Height</pFeature><pFeature>OffsetX</pFeature><pFeature>OffsetY</pFeature><pFeature>'
        'PixelFormat</pFeature></Category>'),
        integer("SensorWidth", "SensorWidthReg"), intreg("SensorWidthReg", a["SensorWidth"], "RO"),
        integer("SensorHeight", "SensorHeightReg"), intreg("SensorHeightReg", a["SensorHeight"], "RO"),
        ('<IntSwissKnife Name="WidthMax" NameSpace="Standard"><pVariable Name="SW">SensorWidthReg</pVariable>'
        '<pVariable Name="OX">OffsetXReg</pVariable><Formula>SW-OX</Formula></IntSwissKnife>'),
        ('<IntSwissKnife Name="HeightMax" NameSpace="Standard"><pVariable Name="SH">SensorHeightReg</pVariable>'
        '<pVariable Name="OY">OffsetYReg</pVariable><Formula>SH-OY</Formula></IntSwissKnife>'),
        ('<IntSwissKnife Name="OffsetXMax"><pVariable Name="SW">SensorWidthReg</pVariable>'
        '<pVariable Name="W">WidthReg</pVariable><Formula>SW-W</Formula></IntSwissKnife>'),
        ('<IntSwissKnife Name="OffsetYMax"><pVariable Name="SH">SensorHeightReg</pVariable>'
        '<pVariable Name="H">HeightReg</pVariable><Formula>SH-H</Formula></IntSwissKnife>'),
        integer("Width", "WidthReg", "<Min>16</Min><pMax>WidthMax</pMax><Inc>16</Inc>", locked=True),
        intreg("WidthReg", a["Width"]),
        integer("Height", "HeightReg", "<Min>2</Min><pMax>HeightMax</pMax><Inc>2</Inc>", locked=True),
        intreg("HeightReg", a["Height"]),
        integer("OffsetX", "OffsetXReg", "<Min>0</Min><pMax>OffsetXMax</pMax><Inc>16</Inc>", locked=True),
        intreg("OffsetXReg", a["OffsetX"]),
        integer("OffsetY", "OffsetYReg", "<Min>0</Min><pMax>OffsetYMax</pMax><Inc>2</Inc>", locked=True),
        intreg("OffsetYReg", a["OffsetY"]),
        enum("PixelFormat", pix, "PixelFormatReg", locked=True), intreg("PixelFormatReg", a["PixelFormat"]),
        ('<Category Name="AcquisitionControl" NameSpace="Standard"><pFeature>AcquisitionMode</pFeature><pFeature>'
        'AcquisitionStart</pFeature><pFeature>AcquisitionStop</pFeature><pFeature>TriggerSelector</pFeature>'
        f'<pFeature>TriggerMode</pFeature><pFeature>TriggerSource</pFeature>{trig_cat}<pFeature>TriggerActivation'
        '</pFeature><pFeature>ExposureAuto</pFeature><pFeature>ExposureTime</pFeature><pFeature>ResultingFrameRate'
        '</pFeature></Category>'),
        enum("AcquisitionMode", [("Continuous", 0), ("SingleFrame", 1), ("MultiFrame", 2)], "AcquisitionModeReg"),
        intreg("AcquisitionModeReg", a["AcquisitionMode"]),
        command("AcquisitionStart", "AcquisitionStartReg"), intreg("AcquisitionStartReg", a["AcquisitionStart"], "WO"),
        command("AcquisitionStop", "AcquisitionStopReg"), intreg("AcquisitionStopReg", a["AcquisitionStop"], "WO"),
        enum("TriggerSelector", [("FrameStart", 0)], "TriggerSelectorReg"),
        intreg("TriggerSelectorReg", a["TriggerSelector"]),
        enum("TriggerMode", [("Off", 0), ("On", 1)], "TriggerModeReg"), intreg("TriggerModeReg", a["TriggerMode"]),
        enum("TriggerSource", sources, "TriggerSourceReg"), intreg("TriggerSourceReg", a["TriggerSource"]),
        enum("TriggerActivation", [("RisingEdge", 0), ("FallingEdge", 1)], "TriggerActivationReg"),
        intreg("TriggerActivationReg", a["TriggerActivation"]),
    ]
    if software_trigger:
        parts += [command("TriggerSoftware", "TriggerSoftwareReg"),
                  intreg("TriggerSoftwareReg", a["TriggerSoftware"], "WO")]
    parts += [
        enum("ExposureAuto", [("Off", 0), ("Once", 1), ("Continuous", 2)], "ExposureAutoReg"),
        intreg("ExposureAutoReg", a["ExposureAuto"]),
        ('<Float Name="ExposureTime" NameSpace="Standard"><pValue>ExposureTimeConverter</pValue><Min>10</Min>'
        '<Max>1000000</Max><Unit>us</Unit></Float>'),
        ('<Converter Name="ExposureTimeConverter"><FormulaTo>FROM*10</FormulaTo><FormulaFrom>TO/10</FormulaFrom>'
        '<pValue>ExposureTimeRawReg</pValue></Converter>'),
        intreg("ExposureTimeRawReg", a["ExposureTimeRaw"]),
        ('<SwissKnife Name="ResultingFrameRate" NameSpace="Standard"><pVariable Name="ETRAW">ExposureTimeRawReg'
        '</pVariable><Formula>10000000 / (ETRAW + 20000)</Formula></SwissKnife>'),
        ('<Category Name="AnalogControl" NameSpace="Standard"><pFeature>GainAuto</pFeature><pFeature>Gain</pFeature>'
        '</Category>'),
        enum("GainAuto", [("Off", 0), ("Once", 1), ("Continuous", 2)], "GainAutoReg"),
        intreg("GainAutoReg", a["GainAuto"]),
        ('<Float Name="Gain" NameSpace="Standard"><pValue>GainConverter</pValue><Min>0</Min><Max>24</Max>'
        '<Unit>dB</Unit></Float>'),
        ('<Converter Name="GainConverter"><FormulaTo>FROM*100</FormulaTo><FormulaFrom>TO/100</FormulaFrom>'
        '<pValue>GainRawReg</pValue></Converter>'),
        intreg("GainRawReg", a["GainRaw"]),
        ('<Category Name="TransportLayerControl" NameSpace="Standard"><pFeature>PayloadSize</pFeature><pFeature>'
        'TLParamsLocked</pFeature><pFeature>GevSCPSPacketSize</pFeature><pFeature>GevSCPD</pFeature><pFeature>'
        'GevHeartbeatTimeout</pFeature></Category>'),
        integer("PayloadSize", "PayloadSizeReg"), intreg("PayloadSizeReg", a["PayloadSize"], "RO", "NoCache"),
        integer("TLParamsLocked", "TLParamsLockedReg", "<Min>0</Min><Max>1</Max>"),
        intreg("TLParamsLockedReg", a["TLParamsLocked"]),
        integer("GevSCPSPacketSize", "GevSCPSPacketSizeReg", "<Min>576</Min><Max>9000</Max><Inc>4</Inc>"),
        masked("GevSCPSPacketSizeReg", int(Reg.SCPS0)),
        integer("GevSCPD", "GevSCPDReg", "<Min>0</Min><Max>1000000</Max>"), intreg("GevSCPDReg", int(Reg.SCPD0)),
        integer("GevHeartbeatTimeout", "GevHeartbeatTimeoutReg", "<Min>500</Min><Max>60000</Max>"),
        intreg("GevHeartbeatTimeoutReg", int(Reg.HEARTBEAT_TIMEOUT)),
        '<Port Name="Device" NameSpace="Standard"/>',
        '</RegisterDescription>',
    ]
    return "\n".join(parts) + "\n"


@dataclass
class _Record:
    payload: bytes
    leader: bytes
    trailer: bytes
    packet_size: int
    extended: bool
    values: Any


class GigEEmulator:
    """A GigE Vision camera on the loopback interface. Use as a context manager or call start()/stop()."""

    def __init__(self, *, host: str = "127.0.0.1", gvcp_port: int = 0, serial: str = "EMU0001",
                 vendor: str = "CLC Vision", model: str = "GV-EMU-1920M", sensor: str = "mono",
                 width: int = 1920, height: int = 1080, mac: str = "02:43:4C:00:00:01",
                 reported_ip: str | None = None, subnet: str = "255.0.0.0", gateway: str = "0.0.0.0",
                 fps: float = 20.0, loss_rate: float = 0.0, reorder_rate: float = 0.0, seed: int = 1,
                 resend_enabled: bool = True, resend_unavailable: bool = False, stream_blocked: bool = False,
                 link_mtu: int = 1500, pending_ack_ms: int = 0, extended_ids: bool = False, zipped: bool = True,
                 software_trigger: bool = True, heartbeat_ms: int = 3000, first_block_id: int = 1,
                 keep_frames: int = 6, scsp_supported: bool = True, exposure_delay: bool = True,
                 xml_url: str | None = None, device_version: str = "1.0.0 (emulated)",
                 mark_emulated: bool = True) -> None:
        self.host = host
        self.serial = serial
        self.vendor = vendor
        self.model = model
        self.sensor = sensor
        self.mac = mac.upper()
        self.reported_ip = reported_ip or host
        self.subnet = subnet
        self.gateway = gateway
        self.fps = float(fps)
        self.loss_rate = float(loss_rate)
        self.reorder_rate = float(reorder_rate)
        self.rng = random.Random(seed)
        self.resend_enabled = resend_enabled
        self.resend_unavailable = resend_unavailable
        self.stream_blocked = stream_blocked
        self.link_mtu = int(link_mtu)
        self.pending_ack_ms = int(pending_ack_ms)
        self.extended_ids = extended_ids
        self.scsp_supported = scsp_supported
        self.exposure_delay = exposure_delay
        self.keep_frames = keep_frames
        self.drop_next: set[int] = set()          # packet ids to drop (first transmission) in the next frame
        self.drop_next_leader = False
        self.drop_next_trailer = False
        self.counters: collections.Counter[str] = collections.Counter()
        self.controller: tuple[str, int] | None = None
        self.heartbeat_expired = 0
        formats = MONO_FORMATS if sensor == "mono" else _colour_formats(sensor.replace("Bayer", ""))
        self.formats = formats
        xml = emulator_xml(model=model, formats=formats, software_trigger=software_trigger)
        self.xml_text = xml
        if zipped:
            bio = io.BytesIO()
            with zipfile.ZipFile(bio, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("clcv_emulator.xml", xml)
            blob = bio.getvalue()
            name = "clcv_emulator.zip"
        else:
            blob = xml.encode("utf-8")
            name = "clcv_emulator.xml"
        self.xml_blob = blob
        size = XML_ADDR + ((len(blob) + 3) & ~3) + 0x100
        self.mem = bytearray(size)
        self.mem[XML_ADDR:XML_ADDR + len(blob)] = blob
        self._lock = threading.RLock()
        m = self.mem
        struct.pack_into(">HHI", m, 0, 2, 0, 0x80000001)           # GigE Vision 2.0, big endian, UTF-8
        m[0x0A:0x10] = mac_bytes(self.mac)
        struct.pack_into(">II", m, 0x10, 0x80000007, 0x00000006)    # options P|D|L + pause; current DHCP|LLA
        self._set_ip(self.reported_ip, subnet, gateway)
        for off, sz, text in ((0x48, 32, vendor), (0x68, 32, model), (0x88, 32, device_version),
                              (0xA8, 48, f"{EMULATOR_MARKER} built-in test camera" if mark_emulated
                               else "test double without emulator marker"), (0xD8, 16, serial),
                              (0xE8, 16, "")):
            data = text.encode("utf-8")[: sz - 1]
            m[off:off + sz] = data + b"\x00" * (sz - len(data))
        url = xml_url or f"Local:{name};{XML_ADDR:x};{len(blob):x}"
        m[0x200:0x200 + 512] = url.encode("ascii")[:511].ljust(512, b"\x00")
        struct.pack_into(">I", m, Reg.NUM_INTERFACES, 1)
        struct.pack_into(">I", m, Reg.NUM_STREAM_CHANNELS, 1)
        struct.pack_into(">I", m, Reg.GVCP_CAPABILITY, 0xC0000000 | 0x20 | 0x4 | 0x2 | 0x1)
        struct.pack_into(">I", m, Reg.HEARTBEAT_TIMEOUT, heartbeat_ms)
        struct.pack_into(">II", m, Reg.TIMESTAMP_FREQ_HIGH, 0, 1_000_000_000)
        struct.pack_into(">I", m, Reg.SCPS0, 576)
        self._r("SensorWidth", width)
        self._r("SensorHeight", height)
        self._r("Width", width)
        self._r("Height", height)
        self._r("PixelFormat", BY_NAME[formats[0]].code)
        self._r("ExposureTimeRaw", 10000)          # 1000 us
        self._r("TriggerMode", 0)
        self._r("AcquisitionMode", 0)
        self.acquiring = False
        self._next_block = int(first_block_id)
        self._frames: collections.OrderedDict[int, _Record] = collections.OrderedDict()
        self._jobs: collections.deque[tuple[Any, ...]] = collections.deque()
        self._jobs_cond = threading.Condition()
        self._last_controller_msg = 0.0
        self._running = False
        self._threads: list[threading.Thread] = []
        self._gvcp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._gvcp.bind((host, gvcp_port))
        self._gvcp.settimeout(0.02)
        self._gvsp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._gvsp.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 8 * 1024 * 1024)
        self._gvsp.bind((host, 0))
        if scsp_supported:
            struct.pack_into(">I", m, Reg.SCSP0, self.stream_port)
        self.pinhole_packets = 0
        self._pattern_cache: dict[tuple[int, ...], Any] = {}
        self._t0 = time.perf_counter_ns()

    # ---------------------------------------------------------------------------------- helpers
    @property
    def gvcp_port(self) -> int:
        return int(self._gvcp.getsockname()[1])

    @property
    def stream_port(self) -> int:
        return int(self._gvsp.getsockname()[1])

    def _r(self, name: str, value: int | None = None) -> int:
        addr = ADDR[name]
        if value is not None:
            struct.pack_into(">I", self.mem, addr, int(value) & 0xFFFFFFFF)
        return struct.unpack_from(">I", self.mem, addr)[0]

    def reg(self, addr: int) -> int:
        with self._lock:
            return struct.unpack_from(">I", self.mem, int(addr))[0]

    def _set_ip(self, ip: str, subnet: str, gateway: str) -> None:
        self.mem[0x24:0x28] = ip_bytes(ip)
        self.mem[0x34:0x38] = ip_bytes(subnet)
        self.mem[0x44:0x48] = ip_bytes(gateway)
        self.reported_ip = ip

    def pixel_format(self) -> str:
        code = self._r("PixelFormat")
        return lookup(code).name

    def payload_size(self) -> int:
        pf = lookup(self._r("PixelFormat"))
        return (self._r("Width") * self._r("Height") * pf.bits_per_pixel + 7) // 8

    def __enter__(self) -> Self:
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()

    def start(self) -> GigEEmulator:
        self._running = True
        for target, name in ((self._gvcp_loop, "gvcp"), (self._stream_loop, "gvsp"), (self._pinhole_loop, "pin")):
            t = threading.Thread(target=target, name=f"clcv-emu-{name}-{self.serial}", daemon=True)
            t.start()
            self._threads.append(t)
        return self

    def stop(self) -> None:
        self._running = False
        with self._jobs_cond:
            self._jobs_cond.notify_all()
        for s in (self._gvcp, self._gvsp):
            try:
                s.close()
            except OSError:
                pass
        for t in self._threads:
            t.join(2.0)
        self._threads.clear()

    # ---------------------------------------------------------------------------------- GVCP
    def _gvcp_loop(self) -> None:
        while self._running:
            try:
                data, addr = self._gvcp.recvfrom(2048)
            except (TimeoutError, ConnectionResetError):
                self._check_heartbeat()
                continue
            except OSError:
                break
            try:
                cmd = decode_command(data)
            except ValueError:
                self.counters["bad_packets"] += 1
                continue
            src = (str(addr[0]), int(addr[1]))
            try:
                self._handle(cmd, src)
            except OSError:
                break
            self._check_heartbeat()

    def _send(self, data: bytes, dest: tuple[str, int]) -> None:
        try:
            self._gvcp.sendto(data, dest)
        except OSError:
            pass

    def _check_heartbeat(self) -> None:
        with self._lock:
            if self.controller is None:
                return
            timeout = struct.unpack_from(">I", self.mem, Reg.HEARTBEAT_TIMEOUT)[0] / 1000.0
            if time.perf_counter() - self._last_controller_msg > max(0.1, timeout):
                self.heartbeat_expired += 1
                self.controller = None
                struct.pack_into(">I", self.mem, Reg.CCP, 0)
                struct.pack_into(">I", self.mem, Reg.SCP0, 0)
                self.acquiring = False
                self._r("TLParamsLocked", 0)

    def _handle(self, cmd: Any, src: tuple[str, int]) -> None:
        c = cmd.command
        self.counters[Cmd(c).name if c in Cmd._value2member_map_ else f"0x{c:04X}"] += 1
        with self._lock:
            if self.controller == src:
                self._last_controller_msg = time.perf_counter()
        if c == Cmd.DISCOVERY:
            with self._lock:
                payload = bytes(self.mem[:DISCOVERY_ACK_SIZE])
            self._send(encode_ack(0, Cmd.DISCOVERY_ACK, cmd.req_id, payload), src)
            return
        if c == Cmd.FORCEIP:
            try:
                mac, ip, subnet, gateway = parse_forceip_payload(cmd.payload)
            except ValueError:
                return
            if mac.upper() != self.mac:
                return
            with self._lock:
                self._set_ip(ip, subnet, gateway)
                self.controller = None
                struct.pack_into(">I", self.mem, Reg.CCP, 0)
                struct.pack_into(">II", self.mem, 0x10, 0x80000007, 0x00000006)
            self.counters["forceip_applied"] += 1
            if cmd.flags & 1:
                self._send(encode_ack(0, Cmd.FORCEIP_ACK, cmd.req_id), src)
            return
        if c == Cmd.PACKETRESEND:
            ext = bool(cmd.flags & FLAG_EXTENDED_ID)
            try:
                _, block, first, last = parse_packetresend_payload(cmd.payload, ext)
            except struct.error:
                return
            self.counters["resend_requests"] += 1
            self._job(("resend", block, first, last))
            return
        if c == Cmd.READREG:
            addrs = [struct.unpack_from(">I", cmd.payload, i)[0] for i in range(0, len(cmd.payload), 4)]
            values = []
            for a in addrs:
                status = self._check_addr(a, 4)
                if status:
                    self._send(encode_ack(status, Cmd.READREG_ACK, cmd.req_id), src)
                    return
                values.append(self._read_reg(a, src))
            self._send(encode_ack(0, Cmd.READREG_ACK, cmd.req_id, b"".join(struct.pack(">I", v) for v in values)), src)
            return
        if c == Cmd.WRITEREG:
            done = 0
            pending: list[tuple[int, int]] = []
            for i in range(0, len(cmd.payload), 8):
                a, v = struct.unpack_from(">II", cmd.payload, i)
                status = self._check_addr(a, 4) or self._check_write(a, src)
                if status:
                    self._send(encode_ack(status, Cmd.WRITEREG_ACK, cmd.req_id, struct.pack(">HH", 0, done)), src)
                    return
                if a == ADDR["AcquisitionStart"] and self.pending_ack_ms > 0:
                    pending.append((a, v))
                    continue
                status = self._write_reg(a, v, src)
                if status:
                    self._send(encode_ack(status, Cmd.WRITEREG_ACK, cmd.req_id, struct.pack(">HH", 0, done)), src)
                    return
                done += 1
            if pending:
                self._send(encode_ack(0, Cmd.PENDING_ACK, cmd.req_id, struct.pack(">HH", 0, self.pending_ack_ms)),
                           src)
                self.counters["pending_acks"] += 1

                def finish() -> None:
                    for a, v in pending:
                        self._write_reg(a, v, src)
                    self._send(encode_ack(0, Cmd.WRITEREG_ACK, cmd.req_id, struct.pack(">HH", 0, done + len(pending))),
                               src)
                threading.Timer(self.pending_ack_ms / 1000.0, finish).start()
                return
            self._send(encode_ack(0, Cmd.WRITEREG_ACK, cmd.req_id, struct.pack(">HH", 0, done)), src)
            return
        if c == Cmd.READMEM:
            addr, _, count = struct.unpack_from(">IHH", cmd.payload)
            if addr % 4 or count % 4:
                self._send(encode_ack(STATUS_BAD_ALIGNMENT, Cmd.READMEM_ACK, cmd.req_id), src)
                return
            if count > MAX_MEM or count == 0:
                self._send(encode_ack(STATUS_INVALID_PARAMETER, Cmd.READMEM_ACK, cmd.req_id), src)
                return
            status = self._check_addr(addr, count)
            if status:
                self._send(encode_ack(status, Cmd.READMEM_ACK, cmd.req_id), src)
                return
            with self._lock:
                if addr <= ADDR["PayloadSize"] < addr + count:
                    struct.pack_into(">I", self.mem, ADDR["PayloadSize"], self.payload_size())
                data = bytes(self.mem[addr:addr + count])
            self._send(encode_ack(0, Cmd.READMEM_ACK, cmd.req_id, struct.pack(">I", addr) + data), src)
            return
        if c == Cmd.WRITEMEM:
            addr = struct.unpack_from(">I", cmd.payload)[0]
            data = cmd.payload[4:]
            if addr % 4 or len(data) % 4:
                self._send(encode_ack(STATUS_BAD_ALIGNMENT, Cmd.WRITEMEM_ACK, cmd.req_id), src)
                return
            status = self._check_addr(addr, len(data)) or self._check_write(addr, src)
            if not status:
                with self._lock:
                    if addr < XML_ADDR <= addr + len(data) or XML_ADDR <= addr:
                        status = STATUS_WRITE_PROTECT
                    elif any(addr <= r < addr + len(data) for r in (Reg.CCP, Reg.SCP0, Reg.SCPS0, *ADDR.values())):
                        for i in range(0, len(data), 4):          # registers with side effects
                            status = self._write_reg(addr + i, struct.unpack_from(">I", data, i)[0], src)
                            if status:
                                break
                    elif addr <= 0xE8 < addr + len(data) or addr >= 0xE8 and addr < 0xF8:
                        self.mem[addr:addr + len(data)] = data
                    else:
                        status = STATUS_WRITE_PROTECT
            if status:
                self._send(encode_ack(status, Cmd.WRITEMEM_ACK, cmd.req_id), src)
            else:
                self._send(encode_ack(0, Cmd.WRITEMEM_ACK, cmd.req_id, struct.pack(">HH", 0, len(data))), src)
            return
        self._send(encode_ack(STATUS_NOT_IMPLEMENTED, (c + 1) & 0xFFFF, cmd.req_id), src)

    def _check_addr(self, addr: int, size: int) -> int:
        if addr % 4:
            return STATUS_BAD_ALIGNMENT
        if addr + size > len(self.mem):
            return STATUS_INVALID_ADDRESS
        if not self.scsp_supported and addr <= Reg.SCSP0 < addr + size:
            return STATUS_INVALID_ADDRESS
        return 0

    def _check_write(self, addr: int, src: tuple[str, int]) -> int:
        with self._lock:
            if addr == Reg.CCP:
                return 0 if self.controller in (None, src) else STATUS_ACCESS_DENIED
            if self.controller != src:
                return STATUS_ACCESS_DENIED
            if self._r("TLParamsLocked") and addr in LOCKED_REGS:
                return STATUS_WRITE_PROTECT
        return 0

    def _read_reg(self, addr: int, src: tuple[str, int]) -> int:
        with self._lock:
            if addr == ADDR["PayloadSize"]:
                return self.payload_size()
            if addr == Reg.CCP and self.controller is not None and self.controller != src:
                return struct.unpack_from(">I", self.mem, addr)[0]
            return struct.unpack_from(">I", self.mem, addr)[0]

    def _write_reg(self, addr: int, value: int, src: tuple[str, int]) -> int:
        with self._lock:
            if addr == Reg.CCP:
                if value & (CCP_CONTROL | CCP_EXCLUSIVE):
                    self.controller = src
                    self._last_controller_msg = time.perf_counter()
                else:
                    self.controller = None
                    self.acquiring = False
                struct.pack_into(">I", self.mem, addr, value & 0x7)
                return 0
            if addr in (Reg.VERSION, Reg.DEVICE_MODE, Reg.MAC_HIGH, Reg.MAC_LOW, Reg.GVCP_CAPABILITY,
                        Reg.SCSP0, ADDR["PayloadSize"], ADDR["SensorWidth"], ADDR["SensorHeight"]) or addr < 0x48:
                return STATUS_WRITE_PROTECT
            if addr == Reg.TIMESTAMP_CONTROL:
                if value & 0x1:
                    self._t0 = time.perf_counter_ns()
                if value & 0x2:
                    struct.pack_into(">Q", self.mem, Reg.TIMESTAMP_VALUE_HIGH, self.device_time())
                return 0
            if addr == Reg.SCPS0:
                size = value & 0xFFFF
                if value & SCPS_FIRE_TEST:
                    self._job(("test", size))
                size = max(576, min(9000, size)) & 0xFFFC
                struct.pack_into(">I", self.mem, addr, (value & 0x7FFF0000) | size)
                return 0
            if addr == ADDR["TriggerSoftware"]:
                if value and self.acquiring and self._r("TriggerMode") == 1 and self._r("TriggerSource") == 0:
                    self._job(("frame", time.perf_counter_ns()))
                    self.counters["software_triggers"] += 1
                else:
                    self.counters["ignored_triggers"] += 1
                return 0
            if addr == ADDR["AcquisitionStart"]:
                if value:
                    self.acquiring = True
                    if self._r("TriggerMode") == 0:
                        self._job(("frame", time.perf_counter_ns()) if self._r("AcquisitionMode") == 1 else ("freerun",))
                return 0
            if addr == ADDR["AcquisitionStop"]:
                if value:
                    self.acquiring = False
                return 0
            if addr == ADDR["PixelFormat"] and value not in {BY_NAME[f].code for f in self.formats}:
                return STATUS_INVALID_PARAMETER
            if addr in (ADDR["Width"], ADDR["Height"], ADDR["OffsetX"], ADDR["OffsetY"]):
                w = value if addr == ADDR["Width"] else self._r("Width")
                h = value if addr == ADDR["Height"] else self._r("Height")
                ox = value if addr == ADDR["OffsetX"] else self._r("OffsetX")
                oy = value if addr == ADDR["OffsetY"] else self._r("OffsetY")
                if w + ox > self._r("SensorWidth") or h + oy > self._r("SensorHeight") or w <= 0 or h <= 0:
                    return STATUS_INVALID_PARAMETER
            struct.pack_into(">I", self.mem, addr, value & 0xFFFFFFFF)
            return 0

    # ---------------------------------------------------------------------------------- public controls
    def drop_control(self) -> None:
        """Behave as if the heartbeat expired (the controlling application loses its privilege)."""
        with self._lock:
            self.heartbeat_expired += 1
            self.controller = None
            struct.pack_into(">I", self.mem, Reg.CCP, 0)
            struct.pack_into(">I", self.mem, Reg.SCP0, 0)
            self.acquiring = False
            self._r("TLParamsLocked", 0)

    def fire_line1(self) -> bool:
        """A hardware trigger pulse on Line1 (accepted when TriggerMode On, TriggerSource Line1, acquiring)."""
        with self._lock:
            ok = self.acquiring and self._r("TriggerMode") == 1 and self._r("TriggerSource") == 1
        if ok:
            self._job(("frame", time.perf_counter_ns()))
        return ok

    def expected_values(self, block_id: int) -> Any:
        rec = self._frames.get(block_id)
        return None if rec is None else rec.values

    def expected_payload(self, block_id: int) -> bytes | None:
        rec = self._frames.get(block_id)
        return None if rec is None else rec.payload

    @property
    def last_block_id(self) -> int:
        return next(reversed(self._frames)) if self._frames else 0

    def _job(self, job: tuple[Any, ...]) -> None:
        with self._jobs_cond:
            self._jobs.append(job)
            self._jobs_cond.notify()

    # ---------------------------------------------------------------------------------- GVSP
    def _pinhole_loop(self) -> None:
        """Count datagrams the host sends to the stream source port (firewall pinhole packets)."""
        sock = self._gvsp
        sock.settimeout(0.05)
        while self._running:
            try:
                sock.recvfrom(2048)
                self.pinhole_packets += 1
            except (TimeoutError, ConnectionResetError):
                continue
            except OSError:
                break

    def _stream_loop(self) -> None:
        next_free = 0.0
        while self._running:
            with self._jobs_cond:
                if not self._jobs:
                    wait = 0.05
                    with self._lock:
                        freerun = self.acquiring and self._r("TriggerMode") == 0 and self._r("AcquisitionMode") == 0
                    if freerun:
                        wait = max(0.0, next_free - time.perf_counter())
                        if wait <= 0:
                            self._jobs.append(("frame", time.perf_counter_ns()))
                            next_free = time.perf_counter() + 1.0 / max(0.1, self.fps)
                    if not self._jobs:
                        self._jobs_cond.wait(min(wait, 0.05) if wait > 0 else 0.001)
                        continue
                job = self._jobs.popleft()
            try:
                if job[0] == "frame":
                    self._send_frame(job[1])
                elif job[0] == "freerun":
                    next_free = time.perf_counter()
                elif job[0] == "resend":
                    self._resend(*job[1:])
                elif job[0] == "test":
                    self._test_packet(job[1])
            except OSError:
                if not self._running:
                    break

    def _dest(self) -> tuple[str, int] | None:
        with self._lock:
            port = struct.unpack_from(">I", self.mem, Reg.SCP0)[0] & 0xFFFF
            ip = socket.inet_ntoa(bytes(self.mem[Reg.SCDA0:Reg.SCDA0 + 4]))
        if not port or ip == "0.0.0.0":
            return None
        return ip, port

    def _test_packet(self, size: int) -> None:
        dest = self._dest()
        if dest is None or size > self.link_mtu or self.stream_blocked:
            return
        self._gvsp.sendto(bytes(max(0, size - 28)), dest)
        self.counters["test_packets"] += 1

    def _pattern(self, block_id: int) -> tuple[Any, bytes, int]:
        """Deterministic test image for a block: a cached base pattern rolled by an even number of pixels per block
        (even shifts keep the Bayer phase and the YUV pixel pairs intact)."""
        with self._lock:
            key = (self._r("Width"), self._r("Height"), self._r("OffsetX"), self._r("OffsetY"),
                   self._r("PixelFormat"))
        base = self._pattern_cache.get(key)
        if base is None:
            base = self._base_pattern(*key)
            self._pattern_cache = {key: base}
        pf = lookup(key[4])
        values = np.roll(base, (2 * block_id) % key[0], axis=1)
        return values, encode(values, pf.code), pf.code

    def _base_pattern(self, w: int, h: int, ox: int, oy: int, code: int) -> Any:
        pf = lookup(code)
        yy, xx = np.mgrid[oy:oy + h, ox:ox + w]
        shift = 0
        if pf.storage in ("rgb8", "bgr8", "uyvy", "yuyv") or pf.bayer is not None:
            bgr = np.empty((h, w, 3), np.uint16)
            bar = ((xx + shift) // 64) % 8
            bgr[..., 0] = np.where(bar & 1, 230, 20) + (yy % 16)
            bgr[..., 1] = np.where(bar & 2, 220, 30) + (xx % 16)
            bgr[..., 2] = np.where(bar & 4, 210, 40) + ((xx + yy) % 16)
            if pf.bayer is not None:
                scale = (1 << pf.bits) - 1
                values = (mosaic(bgr, pf.bayer).astype(np.uint32) * scale // 255).astype(np.uint16)
                if pf.bits == 8:
                    values = values.astype(np.uint8)
            else:
                values = bgr.astype(np.uint8)
        else:
            mask = (1 << pf.bits) - 1
            values = ((xx * 7 + yy * 13 + (xx * yy) % 251 + shift) & mask).astype(np.uint16 if pf.bits > 8
                                                                                   else np.uint8)
        return values

    def device_time(self) -> int:
        """The emulated device clock in ns (GevTimestampTickFrequency 1 GHz)."""
        return time.perf_counter_ns() - self._t0

    def _send_frame(self, trigger_ns: int | None = None) -> None:
        dest = self._dest()
        with self._lock:
            if not self.acquiring or dest is None:
                self.counters["frames_not_sent"] += 1
                return
            exposure_us = self._r("ExposureTimeRaw") / 10.0
            packet_size = struct.unpack_from(">I", self.mem, Reg.SCPS0)[0] & 0xFFFF
            single = self._r("AcquisitionMode") == 1 and self._r("TriggerMode") == 0
            block_id = self._next_block
            self._next_block = block_id + 1 if (self.extended_ids or block_id < 0xFFFF) else 1
            w, h = self._r("Width"), self._r("Height")
            ox, oy = self._r("OffsetX"), self._r("OffsetY")
            drop = set(self.drop_next)
            self.drop_next.clear()
            drop_leader, drop_trailer = self.drop_next_leader, self.drop_next_trailer
            self.drop_next_leader = self.drop_next_trailer = False
            if single:
                self.acquiring = False
        if self.exposure_delay and exposure_us > 0:
            time.sleep(min(exposure_us / 1e6, 1.0))
        values, payload, code = self._pattern(block_id)
        stamp = (trigger_ns if trigger_ns is not None else time.perf_counter_ns()) - self._t0   # exposure start
        leader = encode_leader(Leader(0x0001, max(0, stamp), code, w, h, ox, oy, 0, 0))
        rec = _Record(payload, leader, encode_trailer(0x0001, h), packet_size, self.extended_ids, values)
        self._frames[block_id] = rec
        while len(self._frames) > self.keep_frames:
            self._frames.popitem(last=False)
        self.counters["frames"] += 1
        if self.stream_blocked:
            return
        dpp = packet_size - 28 - (20 if self.extended_ids else 8)
        n = max(1, -(-len(payload) // dpp))
        order = list(range(n + 2))
        if self.reorder_rate > 0:
            i = 0
            while i < len(order) - 1:
                if self.rng.random() < self.reorder_rate:
                    order[i], order[i + 1] = order[i + 1], order[i]
                    i += 2
                else:
                    i += 1
        sock = self._gvsp
        for pid in order:
            if pid == 0 and drop_leader or pid == n + 1 and drop_trailer or pid in drop:
                self.counters["packets_dropped"] += 1
                continue
            if 0 < pid <= n and self.loss_rate > 0 and self.rng.random() < self.loss_rate:
                self.counters["packets_dropped"] += 1
                continue
            sock.sendto(self._packet(rec, block_id, pid, n, 0), dest)
            self.counters["packets_sent"] += 1

    def _packet(self, rec: _Record, block_id: int, pid: int, n: int, status: int) -> bytes:
        ext = rec.extended
        if pid == 0:
            return encode_header(status, block_id, FMT_LEADER, 0, ext) + rec.leader
        if pid == n + 1:
            return encode_header(status, block_id, FMT_TRAILER, pid, ext) + rec.trailer
        dpp = rec.packet_size - 28 - (20 if ext else 8)
        return encode_header(status, block_id, FMT_PAYLOAD, pid, ext) + rec.payload[(pid - 1) * dpp:pid * dpp]

    def _resend(self, block_id: int, first: int, last: int) -> None:
        dest = self._dest()
        if dest is None or self.stream_blocked:
            return
        rec = self._frames.get(block_id)
        if rec is None or not self.resend_enabled:
            if self.resend_unavailable:
                for pid in range(first, min(last, first + 4096) + 1):
                    self._gvsp.sendto(encode_header(0x800C, block_id, FMT_PAYLOAD, pid, self.extended_ids), dest)
            return
        dpp = rec.packet_size - 28 - (20 if rec.extended else 8)
        n = max(1, -(-len(rec.payload) // dpp))
        for pid in range(first, min(last, n + 1) + 1):
            self._gvsp.sendto(self._packet(rec, block_id, pid, n, STATUS_RESEND), dest)
            self.counters["packets_resent"] += 1
