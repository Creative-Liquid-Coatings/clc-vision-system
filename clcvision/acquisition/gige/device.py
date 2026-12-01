"""One opened GigE Vision camera: control privilege, keep-alive, GenApi node map, stream channel, acquisition.

Lifecycle (GigE Vision 2.x "Control Channel" and "Stream Channel" chapters):
1. CCP (0x0A00) := control access. ACCESS_DENIED means another program (vendor viewer, old app) holds the camera.
2. Heartbeat: the device drops control when it hears nothing for GevHeartbeatTimeout (0x0938, set to heartbeat_ms);
   a keep-alive thread reads CCP whenever the channel has been idle for a third of that time. A read that shows
   the privilege gone, or silence longer than the timeout, marks the camera "control lost" (the handle then fails
   closed and the fleet reopens it).
3. GenICam XML from the URL register -> genicam NodeMap over GvcpPort.
4. Stream channel 0: SCDA := this PC's interface address, SCP := the receiver's UDP port, SCPS := packet size
   (default 1440 bytes, always safe on a 1500-byte MTU; jumbo frames are offered by negotiate_packet_size()).
   When the device reports its source port (SCSP 0x0D1C), one datagram is sent to it from the stream socket so
   a stateful host firewall lets the stream in.
5. Acquisition mode for a vision station, chosen when acquisition starts:
   * "software" (default): TriggerSelector FrameStart, TriggerMode On, TriggerSource Software, AcquisitionMode
     Continuous, AcquisitionStart once, TriggerSoftware per grab;
   * "single": cameras without TriggerSoftware: AcquisitionMode SingleFrame, AcquisitionStart per grab;
   * "hardware": the profile sets TriggerMode On with another TriggerSource (Line1...): frames are delivered in
     order, each once, a missing block id is a SEQUENCE_GAP;
   * "freerun": the profile sets TriggerMode Off: the first frame that starts after grab() was called.
   Fresh frames only: in software/single/freerun mode every block that had started before the trigger is dropped,
   and a block id older than the one expected for this trigger is discarded as stale. After a timeout the
   acquisition is restarted before the next trigger so a late frame cannot be mistaken for the next one.
6. close(): AcquisitionStop, TLParamsLocked 0, SCP 0, CCP 0 (release), stop threads, close sockets - each step
   guarded, so a vanished camera never leaves the PC side half-open.
"""
from __future__ import annotations

import ipaddress
import logging
import struct
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .discovery import GigEDevice
from .genapi_port import GenApiNodes, build_nodemap, fetch_xml, make_port
from .gvcp import (
    CAP_PACKETRESEND,
    CCP_CONTROL,
    CCP_EXCLUSIVE,
    FLAG_EXTENDED_ID,
    SCPS_DONT_FRAGMENT,
    SCPS_FIRE_TEST,
    STATUS_ACCESS_DENIED,
    Cmd,
    GvcpClient,
    GvcpError,
    Reg,
    packetresend_payload,
)
from .gvsp import DEFAULT_RCVBUF, Block, StreamReceiver, block_newer, next_block
from .pacing import Pacer, plan

# stream_options read by the camera itself (the rest go to the GVSP receiver)
DEVICE_OPTIONS = frozenset({"force_resend", "no_resend", "pacing", "auto_packet", "mtu", "speed_mbps", "live_fps"})
from .pixels import payload_bytes

MODES = ("software", "single", "hardware", "freerun")
_log = logging.getLogger(__name__)


class GigEError(RuntimeError):
    """A GigE Vision camera problem with an operator-readable message and a suggested action."""

    def __init__(self, message: str, code: str = "gige-error", action: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.action = action


class CameraInUse(GigEError):
    pass


class ControlLost(GigEError):
    pass


@dataclass
class GrabOutcome:
    block: Block | None
    mode: str
    grab_ms: float
    marker: int
    stale_dropped: int = 0
    in_progress: list[dict[str, Any]] = field(default_factory=list)
    sequence_gap: int | None = None     # expected block id when a hardware-triggered frame was skipped


def _requested(features: Mapping[str, Any], name: str) -> Any:
    """A requested value for name, also from "Name[FrameStart]" or {"Name": {"FrameStart": v}} forms."""
    if name in features and not isinstance(features[name], Mapping):
        return features[name]
    qualified = features.get(f"{name}[FrameStart]")
    if qualified is not None:
        return qualified
    value = features.get(name)
    if isinstance(value, Mapping):
        return value.get("FrameStart")
    return None


class GigECamera:
    """Connection to one GigE Vision device (thread-safe; all GenApi access under one lock)."""

    def __init__(self, device: GigEDevice, *, packet_size: int = 1440, heartbeat_ms: int = 3000,
                 control_timeout_s: float = 0.5, retries: int = 3, rcvbuf: int = DEFAULT_RCVBUF,
                 xml_cache_dir: Path | None = None, exclusive: bool = False, stream_options: Mapping[str, Any]
                 | None = None, fresh_timestamps: bool = True) -> None:
        self.device = device
        self.packet_size = int(packet_size)
        self.heartbeat_ms = int(heartbeat_ms)
        self.control_timeout_s = control_timeout_s
        self.retries = retries
        self.rcvbuf = rcvbuf
        self.xml_cache_dir = xml_cache_dir
        self.exclusive = exclusive
        self.stream_options = dict(stream_options or {})
        self.fresh_timestamps = fresh_timestamps
        self.timestamp_latch_supported: bool | None = None
        self.client: GvcpClient | None = None
        self.receiver: StreamReceiver | None = None
        self.nodes: GenApiNodes | None = None
        self.nodemap: Any = None
        self.port: Any = None
        self.xml_info: dict[str, Any] = {}
        self.capability = 0
        self.scsp = 0
        self.pinhole_sent = False
        self.control_lost: str | None = None
        self.mode: str | None = None
        self.requested: dict[str, Any] = {}
        self._lock = threading.RLock()
        self._closed = True
        self._acquiring = False
        self._restart = False
        self._expect: int | None = None
        self._hw_marker = 0
        self._last_block: int | None = None
        self._stop_keepalive = threading.Event()
        self._keepalive: threading.Thread | None = None
        self.keepalive_reads = 0
        self.opened_at = 0.0
        self.pacer = Pacer()                     # automatic packet delay (pacing.py, lane CAM2)
        self.pacing: dict[str, Any] = {}
        self.link: dict[str, Any] | None = None
        self.packet_note = ""

    # ------------------------------------------------------------------------------------- open / close
    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def acquiring(self) -> bool:
        return self._acquiring

    def open(self) -> GigECamera:
        dev = self.device
        if not dev.reachable:
            where = dev.interface_name or dev.interface_ip
            raise GigEError(f"camera {dev.key_serial} at {dev.ip} is not in the subnet of {where} "
                            f"({dev.interface_ip}/{dev.interface_mask})", "wrong-subnet",
                            f"Use Fix IP to give it {dev.suggested_ip or 'an address in that subnet'}.")
        local_ip = dev.interface_ip if dev.interface_ip and not dev.interface_ip.startswith("0.") else "0.0.0.0"
        self.client = GvcpClient(dev.ip, dev.gvcp_port, local_ip=local_ip, timeout_s=self.control_timeout_s,
                                 retries=self.retries, interface=dev.interface_name)
        self._closed = False
        try:
            self._take_control()
            self._check_identity()
            try:
                self.capability = self.client.read_reg(Reg.GVCP_CAPABILITY)
            except GvcpError:
                self.capability = 0
            self._set_heartbeat()
            self._start_keepalive()
            cache_key = f"{dev.vendor}|{dev.model}|{dev.device_version}"
            xml_text, self.xml_info = fetch_xml(self.client, cache_dir=self.xml_cache_dir, cache_key=cache_key)
            self.port = make_port(self.client)
            self.nodemap = build_nodemap(xml_text, self.port)
            self.nodes = GenApiNodes(self.nodemap)
            self._open_stream()
        except BaseException:
            self.close()
            raise
        self.opened_at = time.perf_counter()
        return self

    def _take_control(self) -> None:
        assert self.client is not None
        value = CCP_EXCLUSIVE if self.exclusive else CCP_CONTROL
        try:
            self.client.write_reg(Reg.CCP, value)
        except GvcpError as exc:
            if exc.status == STATUS_ACCESS_DENIED:
                raise CameraInUse(f"camera {self.device.key_serial} at {self.device.ip} is controlled by another "
                                  "program", "in-use", "Close the vendor viewer or the other vision program that "
                                  "uses this camera, then retry.") from exc
            raise
        except TimeoutError as exc:
            raise GigEError(f"camera {self.device.key_serial} at {self.device.ip} does not answer on the control "
                            f"channel ({exc})", "no-answer", "Check cable, PoE power and the camera LED; check that "
                            "the PC's firewall allows this program.") from exc

    def _check_identity(self) -> None:
        assert self.client is not None
        serial = self.client.read_string(Reg.SERIAL_NUMBER, 16)
        high = self.client.read_reg(Reg.MAC_HIGH) & 0xFFFF
        low = self.client.read_reg(Reg.MAC_LOW)
        mac = ":".join(f"{b:02X}" for b in struct.pack(">HI", high, low))
        if (self.device.serial and serial != self.device.serial) or mac != self.device.mac.upper():
            raise GigEError(f"the device at {self.device.ip} is {serial or '?'} / {mac}, expected "
                            f"{self.device.serial} / {self.device.mac}", "identity-mismatch",
                            "Run discovery again: another camera took this address.")

    def _set_heartbeat(self) -> None:
        assert self.client is not None
        try:
            current = self.client.read_reg(Reg.HEARTBEAT_TIMEOUT)
            if current != self.heartbeat_ms:
                self.client.write_reg(Reg.HEARTBEAT_TIMEOUT, self.heartbeat_ms)
                current = self.client.read_reg(Reg.HEARTBEAT_TIMEOUT)
            self.heartbeat_ms = int(current) or self.heartbeat_ms
        except (GvcpError, TimeoutError):
            pass

    def _start_keepalive(self) -> None:
        self._stop_keepalive.clear()
        self._keepalive = threading.Thread(target=self._keepalive_loop, name=f"clcv-gige-hb-{self.device.ip}",
                                           daemon=True)
        self._keepalive.start()

    def _keepalive_loop(self) -> None:
        client = self.client
        if client is None:
            return
        timeout_s = max(0.1, self.heartbeat_ms / 1000.0)
        interval = max(0.03, timeout_s / 3.0)
        while not self._stop_keepalive.wait(min(interval / 2.0, 0.25)):
            if time.perf_counter() - client.stats.last_ok < interval:
                continue
            try:
                value = client.transaction(Cmd.READREG, struct.pack(">I", Reg.CCP), name="heartbeat",
                                           timeout_s=min(self.control_timeout_s, interval), retries=2)
                self.keepalive_reads += 1
                ccp = struct.unpack_from(">I", value.payload)[0] if len(value.payload) >= 4 else 0
                if not ccp & (CCP_CONTROL | CCP_EXCLUSIVE):
                    self.control_lost = "the camera dropped this PC's control privilege (heartbeat expired)"
                    return
            except ConnectionError:
                return
            except Exception:  # noqa: BLE001 - timeouts counted below
                if time.perf_counter() - client.stats.last_ok > timeout_s:
                    self.control_lost = (f"no answer from the camera for more than {timeout_s:.1f} s "
                                         "(cable, power or network)")
                    return

    def _open_stream(self) -> None:
        assert self.client is not None
        dev = self.device
        host_ip = dev.interface_ip if dev.interface_ip and not dev.interface_ip.startswith("0.") else "0.0.0.0"
        resend = self._resend if (self.capability & CAP_PACKETRESEND or self.stream_options.get("force_resend")) \
            and not self.stream_options.get("no_resend") else None
        opts = {k: v for k, v in self.stream_options.items() if k not in DEVICE_OPTIONS}
        self.receiver = StreamReceiver(host_ip, rcvbuf=self.rcvbuf, resend=resend, **opts).start()
        dest = host_ip if host_ip != "0.0.0.0" else (self.client.local_address[0])
        self.client.write_reg(Reg.SCDA0, int(ipaddress.IPv4Address(dest)))
        self.client.write_reg(Reg.SCP0, self.receiver.port & 0xFFFF)
        self.set_packet_size(self.packet_size)
        try:
            self.scsp = self.client.read_reg(Reg.SCSP0) & 0xFFFF
        except (GvcpError, TimeoutError):
            self.scsp = 0
        self.open_pinhole()
        self._auto_packet_size()

    # ------------------------------------------------------------------------------------- link, packet size, pacing
    def link_facts(self) -> dict[str, Any]:
        """Name, MTU and speed of the PC network card that reaches the camera (read-only; cached per open)."""
        if self.link is None:
            facts: dict[str, Any] = {}
            try:
                from . import netif
                nif = next((n for n in netif.ipv4_interfaces() if n.ip and n.ip == self.device.interface_ip), None)
                if nif is not None:
                    facts = {"interface": nif.name, "description": nif.description, "mtu": nif.mtu,
                             "speed_mbps": int(nif.speed_bps // 1_000_000) if nif.speed_bps else None}
            except Exception:  # noqa: BLE001 - facts only
                facts = {}
            for key in ("mtu", "speed_mbps"):
                if self.stream_options.get(key):
                    facts[key] = int(self.stream_options[key])
            self.link = facts
            if facts.get("interface"):
                from . import nicinfo
                nicinfo.prefetch(str(facts["interface"]))   # adapter settings ready for Diagnostics (read-only)
        return self.link

    def _auto_packet_size(self) -> None:
        """Largest packet the PC's network card already carries (read-only check of its MTU, then the camera's own
        test packet with "don't fragment"): 1500 instead of 1440 on a standard card (4 % fewer packets), 9000 when IT
        has enabled Jumbo Packet. Nothing changes when the test packet does not arrive."""
        if not self.stream_options.get("auto_packet", True):
            return
        mtu = int(self.link_facts().get("mtu") or 0)
        candidate = min(mtu, 9000) & ~3
        if candidate <= self.packet_size:
            return
        try:
            if self.test_packet_size(candidate):
                before = self.packet_size
                self.set_packet_size(candidate)
                self.packet_note = f"packet size {before} -> {self.packet_size} (network card MTU {mtu})"
            else:
                self.packet_note = f"a {candidate}-byte test packet did not arrive: packet size stays {self.packet_size}"
        except Exception as exc:  # noqa: BLE001 - keep the safe default
            self.packet_note = f"packet size test failed ({exc}): stays {self.packet_size}"

    def _tick_hz(self) -> float | None:
        nodes = self.nodes
        value = nodes.try_read("GevTimestampTickFrequency") if nodes is not None else None
        if isinstance(value, (int, float)) and value > 0:
            return float(value)
        try:
            high, low = self._client().read_regs([0x093C, 0x0940])
            return float((high << 32) | low) or None
        except Exception:  # noqa: BLE001
            return None

    def _apply_pacing(self, payload: int) -> None:
        """Write the automatic inter-packet delay (GevSCPD) before acquisition starts (pacing.py). A profile that sets
        GevSCPD keeps its own value; stream option pacing="off" leaves the camera as it is."""
        if "GevSCPD" in self.requested:
            self.pacer.locked = True
            self.pacing = {"mode": "profile", "ticks": self.requested.get("GevSCPD")}
            return
        self.pacer.locked = False
        if str(self.stream_options.get("pacing", "auto")).lower() == "off":
            self.pacing = {"mode": "off"}
            return
        p = plan(link_mbps=self.link_facts().get("speed_mbps"), packet_size=self.packet_size, payload_size=payload,
                 tick_hz=self._tick_hz(), rcvbuf=self.receiver.rcvbuf if self.receiver else None,
                 share=self.pacer.share)
        if p["ticks"] is not None:
            try:
                self._client().write_reg(Reg.SCPD0, int(p["ticks"]))
                p["written"] = int(self._client().read_reg(Reg.SCPD0))
            except (GvcpError, TimeoutError) as exc:
                p["error"] = f"GevSCPD not written: {exc}"
        self.pacer.last_plan = p
        self.pacing = self.pacer.view()

    def open_pinhole(self) -> bool:
        """Send one small datagram from the stream socket to the camera's stream source port (firewall state)."""
        if self.receiver is None or not self.scsp:
            return False
        try:
            self.receiver.send_from(b"\x00" * 4, (self.device.ip, self.scsp))
            self.pinhole_sent = True
        except OSError:
            self.pinhole_sent = False
        return self.pinhole_sent

    def _resend(self, block_id: int, first: int, last: int, extended: bool) -> None:
        if self.client is None:
            return
        payload = packetresend_payload(0, block_id, first, last, extended)
        self.client.send_no_ack(Cmd.PACKETRESEND, payload, flags=FLAG_EXTENDED_ID if extended else 0)

    def close(self) -> list[str]:
        """Release everything; returns the steps that failed (for diagnostics), never raises."""
        problems: list[str] = []
        with self._lock:
            if self._closed and self.client is None:
                return problems
            self._closed = True
            if self._acquiring and self.control_lost is None:
                try:
                    self._stop_acquisition()
                except Exception as exc:  # noqa: BLE001
                    problems.append(f"AcquisitionStop: {exc}")
            self._acquiring = False
            self._stop_keepalive.set()
            client = self.client
            if client is not None and self.control_lost is None:
                for reg, name in ((Reg.SCP0, "SCP"), (Reg.CCP, "CCP release")):
                    try:
                        client.transaction(Cmd.WRITEREG, struct.pack(">II", int(reg), 0), name=name,
                                           timeout_s=min(0.3, self.control_timeout_s), retries=2)
                    except Exception as exc:  # noqa: BLE001
                        problems.append(f"{name}: {exc}")
            if self.receiver is not None:
                self.receiver.stop()
            if self._keepalive is not None and self._keepalive is not threading.current_thread():
                self._keepalive.join(2.0)
            self.nodes = None
            if self.nodemap is not None:
                try:
                    self.nodemap.disconnect()
                except Exception:  # noqa: BLE001
                    _log.debug("GenApi disconnect failed", exc_info=True)
            self.nodemap = None
            self.port = None
            if client is not None:
                client.close()
            self.client = None
        return problems

    # ------------------------------------------------------------------------------------- stream settings
    def set_packet_size(self, size: int) -> int:
        """Write GevSCPSPacketSize (bits 16-31 of SCPS), keep the other flags, return the value read back."""
        client = self._client()
        current = client.read_reg(Reg.SCPS0)
        value = (current & ~(SCPS_FIRE_TEST | 0xFFFF)) | (int(size) & 0xFFFC)
        client.write_reg(Reg.SCPS0, value)
        self.packet_size = client.read_reg(Reg.SCPS0) & 0xFFFF
        return self.packet_size

    def refresh_packet_size(self) -> int:
        """Read GevSCPSPacketSize back (a profile or the settings panel may have written it through GenApi)."""
        try:
            self.packet_size = self._client().read_reg(Reg.SCPS0) & 0xFFFF or self.packet_size
        except (GvcpError, TimeoutError, GigEError):
            pass
        return self.packet_size

    def test_packet_size(self, size: int, timeout_s: float = 0.3) -> bool:
        """Ask the camera to fire one test packet of this size with "don't fragment" (GigE Vision SCPS F bit)."""
        with self._lock:
            client = self._client()
            receiver = self.receiver
            if receiver is None or self._acquiring:
                raise GigEError("stop acquisition before testing the packet size", "busy")
            current = client.read_reg(Reg.SCPS0)
            receiver.arm_test()
            try:
                client.write_reg(Reg.SCPS0, SCPS_FIRE_TEST | SCPS_DONT_FRAGMENT | (int(size) & 0xFFFC))
                got = receiver.wait_test(timeout_s)
            finally:
                client.write_reg(Reg.SCPS0, current & ~SCPS_FIRE_TEST)
            return got == (int(size) & 0xFFFC) - 28

    def negotiate_packet_size(self, max_size: int = 9000, min_size: int = 576) -> dict[str, Any]:
        """Largest packet size whose test packet arrives (jumbo frames need the NIC set to 9000 by IT)."""
        with self._lock:
            start = self.packet_size
            tried: dict[int, bool] = {}
            best = None
            if self.test_packet_size(max_size):
                best = max_size & 0xFFFC
                tried[best] = True
            else:
                tried[max_size & 0xFFFC] = False
                lo, hi = min_size, max_size
                if self.test_packet_size(start):
                    lo = start
                    tried[start] = True
                while hi - lo > 64:
                    mid = ((lo + hi) // 2) & 0xFFFC
                    ok = self.test_packet_size(mid)
                    tried[mid] = ok
                    lo, hi = (mid, hi) if ok else (lo, mid)
                best = lo if tried.get(lo) or lo == start else None
            return {"start": start, "best": best, "tried": dict(sorted(tried.items()))}

    # ------------------------------------------------------------------------------------- acquisition
    def set_requested(self, features: Mapping[str, Any]) -> None:
        with self._lock:
            self.requested = dict(features)
            self._restart = True

    def stop_acquisition(self) -> None:
        with self._lock:
            if self._acquiring:
                self._stop_acquisition()

    def _client(self) -> GvcpClient:
        if self.client is None or self._closed:
            raise GigEError(f"camera {self.device.key_serial} is closed", "closed")
        return self.client

    def _nodes(self) -> GenApiNodes:
        if self.nodes is None:
            raise GigEError(f"camera {self.device.key_serial} is closed", "closed")
        return self.nodes

    def _choose_mode(self) -> str:
        n = self._nodes()
        trig = _requested(self.requested, "TriggerMode")
        source = _requested(self.requested, "TriggerSource")
        if trig == "On" and source not in (None, "Software"):
            return "hardware"
        if trig == "Off":
            return "freerun"
        if n.available("TriggerSoftware") and n.available("TriggerMode") and "Software" in n.symbols("TriggerSource"):
            return "software"
        if "SingleFrame" in n.symbols("AcquisitionMode"):
            return "single"
        return "freerun"

    def _configure_mode(self, mode: str) -> None:
        n = self._nodes()
        if n.available("TriggerSelector") and "FrameStart" in n.symbols("TriggerSelector"):
            n.try_write("TriggerSelector", "FrameStart")
        if mode == "software":
            n.try_write("TriggerMode", "On")
            n.try_write("TriggerSource", "Software")
            n.try_write("AcquisitionMode", "Continuous")
            if n.try_read("TriggerMode") != "On" or n.try_read("TriggerSource") != "Software":
                raise GigEError("the camera refused software trigger settings", "trigger-config")
        elif mode == "single":
            n.try_write("TriggerMode", "Off")
            if not n.try_write("AcquisitionMode", "SingleFrame"):
                raise GigEError("the camera refused AcquisitionMode SingleFrame", "trigger-config")
        else:
            n.try_write("AcquisitionMode", "Continuous")

    def _payload_size(self) -> int:
        n = self._nodes()
        size = n.try_read("PayloadSize")
        if isinstance(size, int) and size > 0:
            return size
        w, h, pf = n.try_read("Width"), n.try_read("Height"), n.try_read("PixelFormat")
        return payload_bytes(str(pf), int(w), int(h))

    def _start_acquisition(self) -> None:
        n = self._nodes()
        receiver = self.receiver
        assert receiver is not None
        mode = self._choose_mode()
        self._configure_mode(mode)
        self.mode = mode
        payload = self._payload_size()
        receiver.configure(payload, self.packet_size)
        self._apply_pacing(payload)
        receiver.new_acquisition()
        if n.available("TLParamsLocked"):
            n.try_write("TLParamsLocked", 1)
        receiver.flush()
        if mode != "single":
            n.execute("AcquisitionStart")
        self._acquiring = True
        self._restart = False
        self._expect = None
        self._last_block = None
        self._hw_marker = receiver.current_seq()

    def _stop_acquisition(self) -> None:
        n = self.nodes
        self._acquiring = False
        if n is not None:
            try:
                if n.available("AcquisitionStop"):
                    n.execute("AcquisitionStop")
            finally:
                if n.available("TLParamsLocked"):
                    n.try_write("TLParamsLocked", 0)
        if self.receiver is not None:
            self.receiver.flush()

    def _verify_control(self) -> None:
        """Read CCP before (re)starting acquisition: a privilege the camera dropped is reported as such, not as a
        series of refused feature writes."""
        ccp = self._client().read_reg(Reg.CCP)
        if not ccp & (CCP_CONTROL | CCP_EXCLUSIVE):
            self.control_lost = "the camera no longer grants this PC control (heartbeat expired or taken over)"
            raise ControlLost(f"camera {self.device.key_serial}: {self.control_lost}", "control-lost",
                              "The camera is reopened on the next trigger; check cable and power if this repeats.")

    def _latch_timestamp(self) -> int | None:
        """Latch the device clock (bootstrap Timestamp Control, latch bit) right before triggering.

        Frames whose leader timestamp is older than the latched value were exposed before this trigger and are
        rejected as stale. Returns None (rule skipped) when the camera does not support the latch.
        """
        if not self.fresh_timestamps or self.timestamp_latch_supported is False:
            return None
        client = self._client()
        try:
            client.write_reg(Reg.TIMESTAMP_CONTROL, 0x2)
            high, low = client.read_regs([Reg.TIMESTAMP_VALUE_HIGH, Reg.TIMESTAMP_VALUE_LOW])
        except GvcpError:
            self.timestamp_latch_supported = False
            return None
        value = (high << 32) | low
        self.timestamp_latch_supported = bool(value)
        return value or None

    def grab_block(self, timeout_ms: int) -> GrabOutcome:
        """Acquire one fresh block (see the module docstring for the rules). Raises ControlLost/GigEError."""
        with self._lock:
            if self.control_lost:
                raise ControlLost(f"camera {self.device.key_serial}: {self.control_lost}", "control-lost",
                                  "The camera is reopened on the next trigger; check cable and power if this repeats.")
            receiver = self.receiver
            if receiver is None or self._closed:
                raise GigEError(f"camera {self.device.key_serial} is closed", "closed")
            t0 = time.perf_counter()
            deadline = t0 + max(1, int(timeout_ms)) / 1000.0
            if not self._acquiring or self._restart:
                self._verify_control()
                if self._acquiring:
                    self._stop_acquisition()
                    time.sleep(0.01)          # let packets of an aborted frame drain before the next trigger
                self._start_acquisition()
            mode = self.mode or "software"
            stale = 0
            gap: int | None = None
            latch: int | None = None
            if mode == "hardware":
                marker = self._hw_marker
            else:
                marker = receiver.flush()
                latch = self._latch_timestamp()
                if mode == "software":
                    self._nodes().execute("TriggerSoftware")
                elif mode == "single":
                    self._nodes().execute("AcquisitionStart")
            block: Block | None = None
            try:
                while True:
                    candidate = receiver.take(marker, deadline - time.perf_counter(), oldest=True)
                    if candidate is None:
                        break
                    if latch is not None and candidate.leader is not None and candidate.leader.timestamp < latch:
                        stale += 1                      # exposed before this trigger: a late frame of an earlier one
                        marker = candidate.seq
                        continue
                    if mode in ("software", "single") and self._expect is not None and \
                            block_newer(self._expect, candidate.block_id, candidate.extended):
                        stale += 1
                        marker = candidate.seq
                        continue
                    block = candidate
                    break
            finally:
                if mode == "single":
                    try:
                        self._nodes().execute("AcquisitionStop")
                    except Exception:  # noqa: BLE001 - many cameras stop by themselves after one frame
                        _log.debug("AcquisitionStop after a single frame failed", exc_info=True)
            in_progress: list[dict[str, Any]] = []
            if block is None:
                in_progress = receiver.in_progress(marker)
                if mode != "hardware":          # waiting for a hardware trigger is normal; keep queued frames
                    self._restart = True
            else:
                if mode == "hardware":
                    self._hw_marker = block.seq
                    if self._last_block is not None and block.block_id != next_block(self._last_block,
                                                                                      block.extended):
                        gap = next_block(self._last_block, block.extended)
                    self._last_block = block.block_id
                else:
                    self._expect = next_block(block.block_id, block.extended)
                if self.pacer.observe(complete=block.complete, packets=block.total_packets,
                                      recovered=block.resent_received, missing=block.missing_packets):
                    self._restart = True         # new packet delay: written when acquisition starts again
                    self.pacing = self.pacer.view()
            return GrabOutcome(block=block, mode=mode, grab_ms=(time.perf_counter() - t0) * 1000.0, marker=marker,
                               stale_dropped=stale, in_progress=in_progress, sequence_gap=gap)
