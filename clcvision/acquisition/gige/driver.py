"""Built-in GigE Vision driver ("gige"): any GigE Vision camera, no vendor software.

Contract (acquisition/base.py and the lane GIGE/CAMS contract):
* info(): always installed (pure Python); ready when the genicam package (GenApi) imports. The notes list the
  IPv4 interfaces discovery uses and adapters that cannot carry GigE Vision (no IPv4, no link).
* discover(): one GVCP discovery broadcast per interface (read-only). Every camera with a serial (or MAC) becomes a
  CameraInfo with strong identity (driver_id "gige", vendor/model/serial/MAC/IP/firmware). Cameras on a foreign
  subnet are listed with reachable=False, status "wrong-subnet" and details.suggested_ip (Fix IP in the UI).
  The built-in emulator is listed with WEAK identity and production_allowed False.
* open(serial): rediscovers when needed, takes control (CCP), loads the GenICam XML and returns a GigEHandle.
* GigEHandle.apply_profile(): stops acquisition, applies the SFNC features with genicam_profile.apply_features (same
  order, read-back and hash as pylon/GenTL); GigEHandle.grab(): software trigger by default (see device.py),
  fail-closed frames (TIMEOUT, INCOMPLETE, SEQUENCE_GAP, CONFIG_MISMATCH) with the reason and an action in meta.
* diagnose(serial): subnet and link facts, control channel, packet size and jumbo test, a short stream test with
  packet loss %, frame time and fps, and a firewall verdict.
"""
from __future__ import annotations

import importlib.metadata
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ...model.camera import (
    CameraIdentity,
    CameraInfo,
    CameraProfile,
    DriverInfo,
    IdentityStrength,
)
from ..base import AppliedSettings, Frame, FrameStatus
from ..common import CameraNotFoundError, CameraUnavailableError, failed_frame
from ..genicam_profile import apply_features, controls_view
from . import addresses, discovery, netif, nicinfo
from .device import ControlLost, GigECamera, GigEError, GrabOutcome
from .gvcp import GVCP_PORT, STATUS_ACCESS_DENIED, GvcpError
from .gvsp import DEFAULT_RCVBUF
from .pixels import PixelFormatError, convert, name_of

LABEL = "GigE Vision cameras (built-in, any maker)"
FIREWALL_MESSAGE = ("Windows Firewall blocks the image stream: allow the vision program for private networks "
                    "(IT, admin rights).")


def identity_for(dev: discovery.GigEDevice) -> CameraIdentity:
    weak = dev.emulated
    return CameraIdentity(serial=dev.key_serial, vendor=dev.vendor, model=dev.model, driver_id="gige", mac=dev.mac,
                          firmware=dev.device_version or None, user_id=dev.user_name or None, ip=dev.ip,
                          interface=f"{dev.interface_name} ({dev.interface_ip})" if dev.interface_name
                          else dev.interface_ip or None,
                          strength=IdentityStrength.WEAK if weak else IdentityStrength.STRONG,
                          production_allowed=not weak)


def camera_info(dev: discovery.GigEDevice) -> CameraInfo:
    status = dev.status
    if dev.emulated and status == "ok":
        status = "weak-identity"
    details = {k: v for k, v in dev.to_dict().items() if k not in ("vendor", "model", "serial")}
    details["transport"] = "GigE Vision"
    return CameraInfo(identity=identity_for(dev), reachable=dev.reachable, status=status, details=details)


def _link_facts(interface_ip: str | None) -> dict[str, Any]:
    """Name, speed and MTU of the PC network card that reaches the camera (empty facts when unknown)."""
    try:
        nif = next((n for n in netif.ipv4_interfaces() if n.ip and n.ip == interface_ip), None)
    except Exception:  # noqa: BLE001 - facts only
        nif = None
    if nif is None:
        return {"interface_ip": interface_ip}
    return {"interface": nif.name, "description": nif.description, "interface_ip": nif.ip, "mtu": nif.mtu,
            "speed_mbps": int(nif.speed_bps // 1_000_000) if nif.speed_bps else None, "up": nif.up}


class GigEHandle:
    """An opened GigE Vision camera (thread-safe). close() always releases control of the camera."""

    def __init__(self, camera: GigECamera, identity: CameraIdentity) -> None:
        self.identity = identity
        self.camera = camera
        self._lock = threading.RLock()
        self._closed = False
        self._applied: AppliedSettings | None = None
        self._counter = 0
        self.no_stream_grabs = 0
        self._mtu: int | None = None
        self._live: Frame | None = None           # live view: last picture and when it was taken (latest())
        self._live_t = 0.0

    @property
    def closed(self) -> bool:
        return self._closed or self.camera.closed

    @property
    def nodes(self) -> Any:
        return self.camera.nodes

    def apply_profile(self, profile: CameraProfile) -> AppliedSettings:
        with self._lock:
            self._check_open()
            cam = self.camera
            with cam._lock:
                cam.stop_acquisition()
                nodes = cam.nodes
                if nodes is None:
                    raise CameraUnavailableError(f"camera {self.identity.serial} is closed")
                applied = apply_features(nodes, profile.features)
                cam.set_requested(profile.features)
                cam.refresh_packet_size()     # GevSCPSPacketSize may have been part of the profile
            self._applied = applied
            return applied

    def controls(self) -> dict[str, Any]:
        """Settings panel of the live view: the SFNC features this camera reports (ranges, choices, auto flags)
        plus the stream facts (packet size, receive statistics)."""
        with self._lock:
            self._check_open()
            cam = self.camera
            with cam._lock:
                nodes = cam.nodes
                if nodes is None:
                    raise CameraUnavailableError(f"camera {self.identity.serial} is closed")
                view = controls_view(nodes, device=self.identity.model, path=self.identity.ip or "")
            view["stream"] = {"packet_size": cam.packet_size, "mode": cam.mode, "heartbeat_ms": cam.heartbeat_ms,
                              "live_fps_cap": round(self.live_fps_cap(), 1),
                              **{k: v for k, v in self.stream_stats().items() if k != "gvcp"}}
            return view

    LIVE_FPS_MAX = 8.0

    def live_fps_cap(self) -> float:
        """Live view frame-rate cap: at most LIVE_FPS_MAX and at most 60 % of what the link carries at this frame size
        (12 MP on 1 Gbit/s is ~105 ms on the wire -> about 5.7 fps), so a trigger finds the link free."""
        cam = self.camera
        if cam.stream_options.get("live_fps"):
            return max(0.2, float(cam.stream_options["live_fps"]))
        wire_ms = (cam.pacer.last_plan or {}).get("frame_wire_ms")
        if not wire_ms and cam.receiver is not None and cam.receiver._payload_size > 1:
            speed = (cam.link or {}).get("speed_mbps") or 1000
            wire_ms = cam.receiver._payload_size * 8.0 / (float(speed) * 1000.0)
        cap = self.LIVE_FPS_MAX
        if wire_ms:
            cap = min(cap, 0.6 * 1000.0 / float(wire_ms))
        return max(0.5, cap)

    def latest(self, wait_ms: int = 3000) -> Frame:
        """Live view (fleet preview): the newest picture, at most live_fps_cap() new pictures per second, shared by
        every viewer. A failed grab shows the last good picture for up to 2 s, then the failure with its reason."""
        with self._lock:
            live, live_t = self._live, self._live_t
        if live is not None and time.monotonic() - live_t < 1.0 / self.live_fps_cap():
            return live
        frame = self.grab(max(500, int(wait_ms)))
        with self._lock:
            if frame.image.size:
                self._live, self._live_t = frame, time.monotonic()
                return frame
            if self._live is not None and time.monotonic() - self._live_t < 2.0:
                return self._live
        return frame

    def grab(self, timeout_ms: int = 1000) -> Frame:
        """One frame. A software-triggered frame that lost packets is taken once more with a new trigger when the
        time allows: the camera of record (Cognex CIC, 12 MP, 8755 packets) never answers packet resends, and the
        first frame after opening lost 133-2440 packets in 2 of 4 real opens (2026-11-25). The retry is a new
        exposure, never a repaired old one; meta["retried"] keeps the first failure for the evidence."""
        t0 = time.monotonic()
        frame = self._grab_once(timeout_ms)
        if frame.status == FrameStatus.INCOMPLETE and frame.meta.get("code") == "incomplete" \
                and frame.meta.get("mode") in ("software", "single") and not self.closed:
            left_ms = timeout_ms - (time.monotonic() - t0) * 1000.0
            if left_ms >= max(200.0, float(frame.meta.get("grab_ms") or 0.0)):
                second = self._grab_once(int(left_ms))
                second.meta["retried"] = {"error": frame.meta.get("error"), "grab_ms": frame.meta.get("grab_ms")}
                return second
        return frame

    def _grab_once(self, timeout_ms: int) -> Frame:
        with self._lock:
            self._check_open()
            serial = self.identity.serial
            settings_hash = self._applied.settings_sha256 if self._applied else None
            try:
                outcome = self.camera.grab_block(timeout_ms)
            except ControlLost as exc:
                self.close()
                return failed_frame(serial, FrameStatus.TIMEOUT, str(exc), code=exc.code, action=exc.action,
                                    settings_hash=settings_hash, source="gige")
            except GigEError as exc:
                return failed_frame(serial, FrameStatus.INCOMPLETE, str(exc), code=exc.code, action=exc.action,
                                    settings_hash=settings_hash, source="gige")
            except TimeoutError as exc:
                return failed_frame(serial, FrameStatus.TIMEOUT, f"camera control timed out: {exc}",
                                    code="control-timeout", action="Check cable and power.",
                                    settings_hash=settings_hash, source="gige")
            except GvcpError as exc:
                if exc.status == STATUS_ACCESS_DENIED:     # the camera no longer accepts this PC as controller
                    self.close()
                    return failed_frame(serial, FrameStatus.TIMEOUT, f"control of the camera was lost: {exc}",
                                        code="control-lost", action="The camera is reopened on the next trigger.",
                                        settings_hash=settings_hash, source="gige")
                return failed_frame(serial, FrameStatus.INCOMPLETE, str(exc), code="camera-error",
                                    action="Check the camera settings.", settings_hash=settings_hash, source="gige")
            return self._frame(outcome, timeout_ms, settings_hash)

    def _frame(self, out: GrabOutcome, timeout_ms: int, settings_hash: str | None) -> Frame:
        serial = self.identity.serial
        receiver = self.camera.receiver
        base: dict[str, Any] = {"source": "gige", "mode": out.mode, "grab_ms": round(out.grab_ms, 2),
                                "stale_dropped": out.stale_dropped}
        block = out.block
        if block is None:
            if out.in_progress:
                missing = sum(b["missing"] for b in out.in_progress)
                return failed_frame(serial, FrameStatus.INCOMPLETE,
                                    f"frame still incomplete after {timeout_ms} ms ({missing} packets missing)",
                                    code="incomplete", action=self._mtu_hint() or "Packet loss on the camera link: "
                                    "check the cable, use a dedicated NIC, enable jumbo frames or raise the packet "
                                    "delay.",
                                    settings_hash=settings_hash, blocks=out.in_progress, **base)
            exposure_ms = self._exposure_ms()
            if exposure_ms is not None and exposure_ms + 50.0 >= timeout_ms:
                return failed_frame(serial, FrameStatus.TIMEOUT, f"no frame within {timeout_ms} ms",
                                    code="timeout", action=f"The exposure time ({exposure_ms:.0f} ms) is not shorter "
                                    "than the grab timeout: raise the timeout or shorten the exposure.",
                                    settings_hash=settings_hash, **base)
            stream_dead = receiver is not None and receiver.stats.packets == 0
            if stream_dead and out.mode != "hardware":
                self.no_stream_grabs += 1
                return failed_frame(serial, FrameStatus.TIMEOUT, f"no image packets within {timeout_ms} ms although "
                                    "the camera answers on the control channel", code="no-stream",
                                    action=FIREWALL_MESSAGE, settings_hash=settings_hash, **base)
            action = "Waiting for the hardware trigger (Line1)." if out.mode == "hardware" else \
                "Check the trigger settings, exposure time and the camera link."
            return failed_frame(serial, FrameStatus.TIMEOUT, f"no frame within {timeout_ms} ms", code="timeout",
                                action=action, settings_hash=settings_hash, **base)
        meta = dict(base)
        meta.update(block_id=block.block_id, packets=block.total_packets, resend_requested=block.resend_requested,
                    resent=block.resent_received, transfer_ms=round(block.transfer_ms, 2))
        if not block.complete:
            return failed_frame(serial, FrameStatus.INCOMPLETE, f"incomplete frame {block.block_id}: {block.reason}",
                                code="incomplete", action=self._mtu_hint() or "Packet loss on the camera link: check "
                                "the cable, use a dedicated NIC, enable jumbo frames or raise the packet delay (GevSCPD).",
                                settings_hash=settings_hash, missing_packets=block.missing_packets, **meta)
        leader = block.leader
        assert leader is not None
        if not leader.is_image:
            return failed_frame(serial, FrameStatus.INCOMPLETE, f"payload type 0x{leader.payload_type:04X} is not an "
                                "image (chunk or multi-part mode)", code="payload-type",
                                action="Switch chunk mode off in the camera.", settings_hash=settings_hash, **meta)
        try:
            image, depth = convert(memoryview(block.data)[:max(block.data_bytes, 0) or len(block.data)],
                                   leader.width, leader.height, leader.pixel_format, leader.padding_x)
        except PixelFormatError as exc:
            return failed_frame(serial, FrameStatus.INCOMPLETE, str(exc), code="pixel-format",
                                action="Choose Mono8, Mono12, BayerRG8 or another supported PixelFormat.",
                                settings_hash=settings_hash, **meta)
        self._counter += 1
        status = FrameStatus.OK
        meta.update(pixel_format=name_of(leader.pixel_format), width=leader.width, height=leader.height,
                    offset_x=leader.offset_x, offset_y=leader.offset_y, camera_timestamp=leader.timestamp,
                    bit_depth=depth, defect=None)
        if out.sequence_gap is not None:
            status = FrameStatus.SEQUENCE_GAP
            meta["expected_block_id"] = out.sequence_gap
        elif self._applied is not None and not self._applied.ok:
            status = FrameStatus.CONFIG_MISMATCH
            meta["mismatches"] = sorted(self._applied.mismatches)
        elif not self.identity.production_allowed:
            status = FrameStatus.NON_PRODUCTION        # the built-in emulator: never passes production
        return Frame(image=image, frame_id=block.block_id, timestamp_ns=time.time_ns(), camera_serial=serial,
                     status=status, settings_hash=settings_hash, meta=meta)

    def _mtu_hint(self) -> str:
        """An action when the packet size is larger than the PC network card carries (jumbo frames off): the
        camera's big packets never arrive. Real case 2026-11-25: GevSCPSPacketSize 9000 on a 1500-byte NIC."""
        if self._mtu is None:
            link = _link_facts(getattr(self.camera.device, "interface_ip", None))
            self._mtu = int(link.get("mtu") or 0)
        size = int(self.camera.packet_size or 0)
        if self._mtu and size > self._mtu - 28:
            return (f"The packet size {size} is larger than this PC's network card carries (MTU {self._mtu}): set "
                    f"GevSCPSPacketSize to {max(576, (self._mtu - 28) // 4 * 4 - 32)} or less, or ask IT to enable "
                    "jumbo frames on that network card.")
        return ""

    def _exposure_ms(self) -> float | None:
        cam = self.camera
        with cam._lock:
            nodes = cam.nodes
            value = nodes.try_read("ExposureTime") if nodes is not None else None
            if value is None and nodes is not None:
                value = nodes.try_read("ExposureTimeAbs")
        return float(value) / 1000.0 if isinstance(value, (int, float)) else None

    def stream_stats(self) -> dict[str, Any]:
        receiver = self.camera.receiver
        stats = receiver.stats.as_dict() if receiver is not None else {}
        if receiver is not None:
            stats["receive_thread_priority_raised"] = bool(receiver.priority_raised)
            stats["resend_ignored"] = bool(receiver.resend_ignored)
        stats["pacing"] = dict(self.camera.pacing or {})
        if self.camera.packet_note:
            stats["packet_note"] = self.camera.packet_note
        client = self.camera.client
        if client is not None:
            stats["gvcp"] = dict(vars(client.stats))
        return stats

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self.camera.close()

    def _check_open(self) -> None:
        if self.closed:
            raise RuntimeError(f"camera handle {self.identity.serial} is closed")


class GigEVisionDriver:
    """GigE Vision cameras of any maker through the built-in GVCP/GVSP stack (no vendor runtime)."""

    driver_id = "gige"

    def __init__(self, data_dir: Path | None = None, *, interfaces: list[str] | None = None,
                 gvcp_port: int = GVCP_PORT, discovery_timeout_s: float = 0.8, packet_size: int = 1440,
                 heartbeat_ms: int = 3000, control_timeout_s: float = 0.5, retries: int = 3,
                 rcvbuf: int = DEFAULT_RCVBUF, stream_options: Mapping[str, Any] | None = None) -> None:
        self.data_dir = Path(data_dir) if data_dir is not None else None
        self.interfaces = list(interfaces) if interfaces is not None else None
        self.gvcp_port = int(gvcp_port)
        self.discovery_timeout_s = float(discovery_timeout_s)
        self.packet_size = int(packet_size)
        self.heartbeat_ms = int(heartbeat_ms)
        self.control_timeout_s = float(control_timeout_s)
        self.retries = int(retries)
        self.rcvbuf = int(rcvbuf)
        self.stream_options = dict(stream_options or {})
        self._lock = threading.Lock()
        self._devices: dict[str, discovery.GigEDevice] = {}
        self.last_errors: list[str] = []

    # -- contract ----------------------------------------------------------------------------------
    def info(self) -> DriverInfo:
        notes: list[str] = []
        try:
            import genicam  # noqa: F401
            version = f"built-in GVCP/GVSP, genicam {importlib.metadata.version('genicam')}"
            ready = True
        except Exception as exc:  # noqa: BLE001
            version = "built-in GVCP/GVSP"
            ready = False
            notes.append(f"GenApi (Python package 'genicam') is not usable: {exc}. Camera features cannot be set.")
        try:
            nifs = netif.ipv4_interfaces() if self.interfaces is None else \
                [netif.resolve(spec) for spec in self.interfaces]
            if nifs:
                notes.append("Interfaces: " + "; ".join(n.describe() for n in nifs) + ".")
            else:
                notes.append("No IPv4 network interface is up: connect the camera NIC.")
            if self.interfaces is None:
                notes.extend(netif.interface_notes())
        except Exception as exc:  # noqa: BLE001
            notes.append(f"Network interfaces could not be listed: {exc}")
        notes.append("Any GigE Vision camera; no vendor software needed. Cameras are opened by serial number only.")
        return DriverInfo(driver_id=self.driver_id, label=LABEL, installed=True, ready=ready, version=version,
                          notes=" ".join(notes), production=True)

    def discover(self) -> list[CameraInfo]:
        devices = self.discover_devices()
        return [camera_info(d) for d in devices]

    def discover_devices(self) -> list[discovery.GigEDevice]:
        errors: list[str] = []
        remembered = addresses.load(self.data_dir) if self.data_dir is not None else []
        devices = discovery.discover(self.discovery_timeout_s, self.interfaces, port=self.gvcp_port, errors=errors,
                                     addresses=remembered)
        with self._lock:
            self.last_errors = errors
            for d in devices:
                self._devices[d.key_serial] = d
        return devices

    def device(self, serial: str) -> discovery.GigEDevice | None:
        with self._lock:
            return self._devices.get(serial)

    def open(self, serial: str) -> GigEHandle:
        if not serial:
            raise CameraNotFoundError("empty serial")
        dev = self._fresh_device(serial)
        camera = GigECamera(dev, packet_size=self.packet_size, heartbeat_ms=self.heartbeat_ms,
                            control_timeout_s=self.control_timeout_s, retries=self.retries, rcvbuf=self.rcvbuf,
                            xml_cache_dir=(self.data_dir / "gige" / "xml_cache") if self.data_dir else None,
                            stream_options=self.stream_options)
        try:
            camera.open()
        except GigEError as exc:
            raise CameraUnavailableError(f"{exc}. {exc.action}".strip()) from exc
        except TimeoutError as exc:
            raise CameraUnavailableError(f"GigE camera {serial} at {dev.ip} stopped answering while opening: {exc}") \
                from exc
        except Exception as exc:
            raise CameraUnavailableError(f"GigE camera {serial} could not be opened: {type(exc).__name__}: {exc}") \
                from exc
        return GigEHandle(camera, identity_for(dev))

    def _fresh_device(self, serial: str) -> discovery.GigEDevice:
        dev = self.device(serial)
        if dev is not None:
            again = discovery.discover_ip(dev.ip, min(0.5, self.discovery_timeout_s), port=dev.gvcp_port,
                                          interface_ip=dev.interface_ip or None) \
                if dev.reachable else None
            if again is not None and again.key_serial == serial:
                again.interface_name = again.interface_name or dev.interface_name
                if not again.interface_mask:
                    again.interface_mask = dev.interface_mask
                return again
        for d in self.discover_devices():
            if d.key_serial == serial:
                if not d.reachable:
                    raise CameraUnavailableError(
                        f"GigE camera {serial} ({d.vendor} {d.model}) is at {d.ip}, outside the subnet of "
                        f"{d.interface_name or d.interface_ip} ({d.interface_ip}/{d.interface_mask}). "
                        f"Use Fix IP" + (f" (suggested {d.suggested_ip})." if d.suggested_ip else "."))
                return d
        raise CameraNotFoundError(f"GigE camera {serial} not found (no answer to discovery)")

    # -- diagnostics --------------------------------------------------------------------------------
    def diagnose(self, serial: str, *, frames: int = 5, timeout_ms: int = 2000, jumbo: bool = True,
                 handle: GigEHandle | None = None) -> dict[str, Any]:
        """Facts and verdicts for the camera page. Opens the camera unless an open handle is passed."""
        report: dict[str, Any] = {"serial": serial, "verdicts": []}
        verdicts: list[str] = report["verdicts"]
        dev = self.device(serial)
        if dev is None:
            for d in self.discover_devices():
                if d.key_serial == serial:
                    dev = d
        if dev is None:
            report["found"] = False
            verdicts.append("Camera not found by discovery: check cable, power (PoE) and the NIC link.")
            return report
        report.update(found=True, device=dev.to_dict(), reachable=dev.reachable, suggested_ip=dev.suggested_ip,
                      link_local=dev.link_local)
        report["link"] = _link_facts(dev.interface_ip)
        speed = report["link"].get("speed_mbps")
        if speed and speed < 1000:
            verdicts.append(f"The camera network card runs at {speed} Mbit/s: GigE Vision needs 1 Gbit/s (cable, "
                            "switch port or network card).")
        if dev.link_local:
            verdicts.append("Camera uses a link-local 169.254.x.x address: fine on a direct cable; give it a fixed "
                            "address for production.")
        if not dev.reachable:
            verdicts.append(f"Subnet mismatch: camera {dev.ip}/{dev.subnet}, PC {dev.interface_ip}/"
                            f"{dev.interface_mask}. Fix IP" + (f" to {dev.suggested_ip}." if dev.suggested_ip else "."))
            report["firewall"] = "unknown"
            return report
        own = handle is None
        try:
            if own:
                handle = self.open(serial)
        except CameraUnavailableError as exc:
            report["control"] = f"failed: {exc}"
            verdicts.append(str(exc))
            return report
        assert handle is not None
        cam = handle.camera
        try:
            report["control"] = "ok"
            report["packet_size"] = cam.packet_size
            report["heartbeat_ms"] = cam.heartbeat_ms
            report["xml"] = dict(cam.xml_info)
            report["scsp"] = cam.scsp
            report["pinhole_sent"] = cam.pinhole_sent
            report["receive_buffer_bytes"] = cam.receiver.rcvbuf if cam.receiver else 0
            if jumbo:
                try:
                    cam.stop_acquisition()
                    report["jumbo"] = cam.negotiate_packet_size()
                    cam.set_packet_size(cam.packet_size)
                except Exception as exc:  # noqa: BLE001
                    report["jumbo"] = {"error": str(exc)}
            nic_name = (report.get("link") or {}).get("interface")
            if nic_name:
                nicinfo.prefetch(nic_name)          # adapter settings (PowerShell) while the frames run
            nic_before = nicinfo.counters(nic_name) if nic_name else None
            stats_before = handle.stream_stats()
            times: list[float] = []
            statuses: list[str] = []
            t_start = time.perf_counter()
            for _ in range(max(1, frames)):
                frame = handle.grab(timeout_ms)
                statuses.append(frame.status.name)
                times.append(float(frame.meta.get("grab_ms", 0.0)))
            elapsed = time.perf_counter() - t_start
            stats = handle.stream_stats()
            report["stream"] = stats
            report["frames"] = {"statuses": statuses, "grab_ms": [round(t, 1) for t in times],
                                "frame_ms_avg": round(sum(times) / len(times), 1) if times else None,
                                "fps": round(len(times) / elapsed, 2) if elapsed > 0 else None}
            report["fps"] = report["frames"]["fps"]
            report["packet_loss_percent"] = stats.get("loss_percent", 0.0)
            report["resend_request_percent"] = stats.get("resend_request_percent", 0.0)
            if stats.get("packets", 0) == 0:
                report["firewall"] = "blocked"
                verdicts.append(FIREWALL_MESSAGE)
            else:
                report["firewall"] = "ok"
            report["pacing"] = stats.get("pacing")
            nic_after = nicinfo.counters(nic_name) if nic_name else None
            packets = int(stats.get("packets", 0)) - int(stats_before.get("packets", 0))
            dropped = (nic_after["discarded"] - nic_before["discarded"]) if nic_before and nic_after else None
            adv = nicinfo.advanced_cached(nic_name, 1.5) if nic_name else {}
            lost = sum(1 for s in statuses if s not in ("OK", "CONFIG_MISMATCH", "NON_PRODUCTION"))
            report["nic"] = {"name": nic_name, "dropped_during_test": dropped, "packets_during_test": packets,
                             "settings": adv}
            advice = nicinfo.advice(nic_name or "the camera network card", adv, discarded=dropped, packets=packets,
                                    recovered_percent=float(stats.get("recovered_percent") or 0.0), lost_frames=lost,
                                    frames=len(statuses), packet_size=int(cam.packet_size or 0))
            verdicts.extend(advice)
            if stats.get("loss_percent", 0.0) > 1.0 and not advice:
                verdicts.append(f"Packet loss {stats['loss_percent']} %: use a dedicated NIC, check the cable, "
                                "raise GevSCPD (packet delay) or enable jumbo frames.")
            if all(s in ("OK", "CONFIG_MISMATCH", "NON_PRODUCTION") for s in statuses) and report["firewall"] == "ok":
                verdicts.append("Camera link OK.")
        finally:
            if own:
                handle.close()
        return report
