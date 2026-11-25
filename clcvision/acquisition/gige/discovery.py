"""GigE Vision device discovery, unicast probe and temporary IP assignment (FORCEIP).

Discovery is read-only: one DISCOVERY_CMD per interface (limited broadcast 255.255.255.255 plus the subnet's
directed broadcast, both sent from a socket bound to that interface's address so the packet leaves through it),
with the GigE Vision 2.0 "broadcast acknowledge" flag so a camera on a foreign subnet can still answer. Every
acknowledge is decoded into a GigEDevice that also says whether the camera is reachable from the interface it was
seen on (same IPv4 subnet) and, when it is not, which address would fit (suggested_ip).

FORCEIP_CMD (force_ip) changes a camera's IP address until its next power cycle. It is never sent by discovery and
is meant for an explicit operator action ("Fix IP"); a persistent address is written later through the camera's
own registers once it is reachable.
"""
from __future__ import annotations

import ipaddress
import select
import socket
import time
from dataclasses import asdict, dataclass, field
from typing import Any

from . import netif
from .gvcp import (
    FLAG_ACK_REQUIRED,
    FLAG_BROADCAST_ACK,
    GVCP_PORT,
    Cmd,
    DiscoveryInfo,
    decode_ack,
    encode_command,
    forceip_payload,
    parse_discovery_ack,
)

EMULATOR_MARKER = "CLCV-EMULATOR"
"""Manufacturer-info prefix of the built-in emulator: such devices never get production identity."""


@dataclass
class GigEDevice:
    vendor: str
    model: str
    serial: str
    user_name: str
    mac: str
    ip: str
    subnet: str
    gateway: str
    ip_config: dict[str, bool]
    interface_ip: str
    interface_mask: str
    reachable: bool
    suggested_ip: str | None
    spec_version: str
    device_version: str
    status: str                       # "ok" | "wrong-subnet" | "in-use" | "unknown"
    # extras beyond the lane contract
    interface_name: str = ""
    manufacturer_info: str = ""
    ip_options: dict[str, bool] = field(default_factory=dict)
    device_class: int = 0
    gvcp_port: int = GVCP_PORT
    link_local: bool = False
    emulated: bool = False
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def key_serial(self) -> str:
        """The identity serial: the GenICam serial number, or the MAC when a device reports none."""
        return self.serial or "MAC-" + self.mac.replace(":", "")


def _in_net(ip: str, ip_if: str, mask: str) -> bool:
    try:
        net = ipaddress.IPv4Network(f"{ip_if}/{mask}", strict=False)
        return ipaddress.IPv4Address(ip) in net
    except ValueError:
        return False


def suggest_ip(interface_ip: str, mask: str, taken: set[str] | None = None, seed: int = 0) -> str | None:
    """A free-looking host address in the interface's subnet: same /24 as the PC where possible, high host numbers
    (2xx) first, avoiding the PC, the network/broadcast addresses and addresses already seen on the network.
    No packet is sent (a later FORCEIP is acknowledged only if the address is accepted)."""
    try:
        net = ipaddress.IPv4Network(f"{interface_ip}/{mask}", strict=False)
    except ValueError:
        return None
    if net.prefixlen > 30:
        return None
    taken = set(taken or ()) | {interface_ip}
    host = int(ipaddress.IPv4Address(interface_ip))
    base = host & ~0xFF if net.prefixlen <= 24 else int(net.network_address)
    span = 256 if net.prefixlen <= 24 else net.num_addresses
    start = 200 + (seed % 50) if span == 256 else span // 2
    order = [(start + i) % span for i in range(span)]
    for offset in order:
        cand = ipaddress.IPv4Address(base + offset)
        if cand not in net or cand in (net.network_address, net.broadcast_address):
            continue
        if net.network_address.is_link_local and not (ipaddress.IPv4Address("169.254.1.0") <= cand
                                                      <= ipaddress.IPv4Address("169.254.254.255")):
            continue
        if offset in (0, 255) or str(cand) in taken:
            continue
        return str(cand)
    return None


def device_from_ack(info: DiscoveryInfo, nif: netif.NetInterface, port: int = GVCP_PORT,
                    taken: set[str] | None = None) -> GigEDevice:
    """Build a GigEDevice from a decoded acknowledge and the interface it arrived on."""
    known_mask = bool(nif.mask)
    reachable = known_mask and _in_net(info.ip, nif.ip, nif.mask) and info.ip not in ("0.0.0.0", nif.ip)
    if nif.kind == "loopback" or nif.ip.startswith("127."):
        reachable = info.ip.startswith("127.")
    notes: list[str] = []
    link_local = info.ip.startswith("169.254.")
    if link_local:
        if (info.ip_config(True) or {}).get("persistent"):
            # the real Cognex has a fixed (persistent) address chosen inside 169.254.x.x (2026-11-25)
            notes.append("The camera's fixed address is a link-local one (169.254.x.x): fine on a direct cable to "
                         "this network card.")
        else:
            notes.append("The camera uses a link-local address (169.254.x.x): no DHCP server answered and no fixed "
                         "address is set.")
    suggested = None
    if not reachable:
        mac_last = int(info.mac.split(":")[-1], 16) if info.mac else 0
        suggested = suggest_ip(nif.ip, nif.mask, taken, seed=mac_last) if known_mask else None
        notes.append(f"Camera {info.ip}/{info.subnet} is not in the subnet of {nif.name or nif.ip} "
                     f"({nif.ip}/{nif.mask}): use Fix IP" + (f" (suggested {suggested})." if suggested else "."))
    status = "ok" if reachable else ("wrong-subnet" if known_mask else "unknown")
    return GigEDevice(
        vendor=info.manufacturer, model=info.model, serial=info.serial, user_name=info.user_name, mac=info.mac,
        ip=info.ip, subnet=info.subnet, gateway=info.gateway, ip_config=info.ip_config(True),
        interface_ip=nif.ip, interface_mask=nif.mask, reachable=reachable, suggested_ip=suggested,
        spec_version=f"{info.spec_major}.{info.spec_minor}", device_version=info.device_version, status=status,
        interface_name=nif.name, manufacturer_info=info.manufacturer_info, ip_options=info.ip_config(False),
        device_class=info.device_class, gvcp_port=port, link_local=link_local,
        emulated=info.manufacturer_info.startswith(EMULATOR_MARKER), notes=notes)


def _targets(nif: netif.NetInterface) -> list[str]:
    if nif.kind == "loopback" or nif.ip.startswith("127."):
        return [nif.ip]
    out = ["255.255.255.255"]
    if nif.broadcast and nif.broadcast not in out:
        out.append(nif.broadcast)
    return out


def _interfaces(interfaces: list[str] | None) -> list[netif.NetInterface]:
    if interfaces is None:
        return netif.ipv4_interfaces()
    return [netif.resolve(spec) for spec in interfaces]


def _open_socket(ip: str, broadcast: bool) -> socket.socket:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        if broadcast:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.bind((ip, 0))
        s.setblocking(False)
    except OSError:
        s.close()
        raise
    return s


def discover(timeout_s: float = 0.8, interfaces: list[str] | None = None, *, port: int = GVCP_PORT,
             errors: list[str] | None = None) -> list[GigEDevice]:
    """Find GigE Vision devices on every IPv4 interface (or the given interface addresses/names).

    Returns one entry per MAC (the reachable sighting wins when a camera answers on several interfaces), sorted by
    reachability and IP. Socket problems on one interface are appended to errors (when given) and never raise.
    """
    sockets: dict[socket.socket, tuple[netif.NetInterface, int]] = {}
    for nif in _interfaces(interfaces):
        try:
            s = _open_socket(nif.ip, broadcast=nif.kind != "loopback")
        except OSError as exc:
            if errors is not None:
                errors.append(f"{nif.describe()}: cannot open a socket ({exc})")
            continue
        req_id = (int(time.monotonic_ns() // 1000) + len(sockets)) % 0xFFFE + 1
        packet = encode_command(Cmd.DISCOVERY, req_id, b"", flags=FLAG_ACK_REQUIRED | FLAG_BROADCAST_ACK)
        sent = False
        for target in _targets(nif):
            try:
                s.sendto(packet, (target, port))
                sent = True
            except OSError as exc:
                if errors is not None:
                    errors.append(f"{nif.describe()}: discovery to {target} failed ({exc})")
        if sent:
            sockets[s] = (nif, req_id)
        else:
            s.close()
    acks: list[tuple[DiscoveryInfo, netif.NetInterface]] = []
    deadline = time.perf_counter() + max(0.05, float(timeout_s))
    try:
        while sockets:
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                break
            ready, _, _ = select.select(list(sockets), [], [], min(remaining, 0.1))
            for s in ready:
                nif, req_id = sockets[s]
                while True:
                    try:
                        data, _addr = s.recvfrom(2048)
                    except (BlockingIOError, ConnectionResetError):
                        break
                    except OSError:
                        break
                    try:
                        ack = decode_ack(data)
                        if ack.answer != Cmd.DISCOVERY_ACK or ack.status != 0 or ack.ack_id != req_id:
                            continue
                        acks.append((parse_discovery_ack(ack.payload), nif))
                    except ValueError:
                        continue
    finally:
        for s in sockets:
            s.close()
    taken = {info.ip for info, _ in acks}
    by_mac: dict[str, GigEDevice] = {}
    for info, nif in acks:
        dev = device_from_ack(info, nif, port, taken)
        old = by_mac.get(dev.mac)
        if old is None or (dev.reachable and not old.reachable):
            by_mac[dev.mac] = dev
    return sorted(by_mac.values(), key=lambda d: (not d.reachable, tuple(int(p) for p in d.ip.split(".")), d.mac))


def _interface_for(ip: str) -> netif.NetInterface:
    if ip.startswith("127."):
        return netif.loopback()
    for nif in netif.ipv4_interfaces():
        if _in_net(ip, nif.ip, nif.mask):
            return nif
    src = netif.route_source(ip)
    if src:
        for nif in netif.all_interfaces():
            if nif.ip == src:
                return nif
        return netif.NetInterface(src, "(routed)", src, "")
    return netif.NetInterface("", "(no route)", "0.0.0.0", "")


def discover_ip(ip: str, timeout_s: float = 0.8, *, port: int = GVCP_PORT) -> GigEDevice | None:
    """Unicast DISCOVERY_CMD to one address (cameras behind a router, or a quick presence check)."""
    ipaddress.IPv4Address(ip)
    nif = _interface_for(ip)
    s = _open_socket(nif.ip if nif.ip else "0.0.0.0", broadcast=False)
    try:
        req_id = int(time.monotonic_ns() // 1000) % 0xFFFE + 1
        packet = encode_command(Cmd.DISCOVERY, req_id, b"", flags=FLAG_ACK_REQUIRED)
        deadline = time.perf_counter() + max(0.05, float(timeout_s))
        next_send = 0.0
        while True:
            now = time.perf_counter()
            if now >= deadline:
                return None
            if now >= next_send:
                try:
                    s.sendto(packet, (ip, port))
                except OSError:
                    return None
                next_send = now + max(0.05, float(timeout_s) / 3)
            ready, _, _ = select.select([s], [], [], max(0.0, min(deadline, next_send) - time.perf_counter()))
            if not ready:
                continue
            try:
                data, _ = s.recvfrom(2048)
                ack = decode_ack(data)
            except (BlockingIOError, ConnectionResetError, ValueError):
                continue
            except OSError:
                return None
            if ack.answer == Cmd.DISCOVERY_ACK and ack.status == 0 and ack.ack_id == req_id:
                info = parse_discovery_ack(ack.payload)
                if nif.ip and not nif.mask and info.subnet:
                    nif = netif.NetInterface(nif.name, nif.description, nif.ip, info.subnet, kind=nif.kind)
                return device_from_ack(info, nif, port)
    finally:
        s.close()


def validate_ip_settings(ip: str, subnet: str, gateway: str = "0.0.0.0") -> None:
    """Raise ValueError for an address a camera must not get (network/broadcast, multicast, bad mask...)."""
    addr = ipaddress.IPv4Address(ip)
    mask = ipaddress.IPv4Address(subnet)
    inverted = ~int(mask) & 0xFFFFFFFF
    if int(mask) == 0 or inverted & (inverted + 1):
        raise ValueError(f"{subnet} is not a valid subnet mask")
    net = ipaddress.IPv4Network(f"{ip}/{subnet}", strict=False)
    if addr.is_multicast or addr.is_unspecified or addr == ipaddress.IPv4Address("255.255.255.255"):
        raise ValueError(f"{ip} cannot be a camera address")
    if net.prefixlen <= 30 and addr in (net.network_address, net.broadcast_address):
        raise ValueError(f"{ip} is the network or broadcast address of {net}")
    gw = ipaddress.IPv4Address(gateway)
    if not gw.is_unspecified and gw not in net:
        raise ValueError(f"gateway {gateway} is outside {net}")


def force_ip(mac: str, ip: str, subnet: str, gateway: str = "0.0.0.0", interface_ip: str | None = None,
             timeout_s: float = 2.0, *, port: int = GVCP_PORT) -> bool:
    """Give the camera with this MAC a temporary IP address (FORCEIP_CMD, broadcast on the interface).

    Returns True when the camera acknowledged. The address lasts until the camera is power-cycled. Only call this for
    an explicit operator action: it interrupts any application currently using the camera.
    """
    validate_ip_settings(ip, subnet, gateway)
    payload = forceip_payload(mac, ip, subnet, gateway)
    nifs = [netif.resolve(interface_ip)] if interface_ip else netif.ipv4_interfaces()
    sockets: dict[socket.socket, list[str]] = {}
    for nif in nifs:
        try:
            sockets[_open_socket(nif.ip, broadcast=nif.kind != "loopback")] = _targets(nif)
        except OSError:
            continue
    if not sockets:
        return False
    req_id = int(time.monotonic_ns() // 1000) % 0xFFFE + 1
    packet = encode_command(Cmd.FORCEIP, req_id, payload, flags=FLAG_ACK_REQUIRED)
    deadline = time.perf_counter() + max(0.1, float(timeout_s))
    interval = max(0.1, float(timeout_s) / 3)
    next_send = 0.0
    try:
        while True:
            now = time.perf_counter()
            if now >= deadline:
                return False
            if now >= next_send:
                for s, targets in sockets.items():
                    for target in targets:
                        try:
                            s.sendto(packet, (target, port))
                        except OSError:
                            pass
                next_send = now + interval
            ready, _, _ = select.select(list(sockets), [], [], max(0.0, min(deadline, next_send) - time.perf_counter()))
            for s in ready:
                try:
                    data, _ = s.recvfrom(2048)
                    ack = decode_ack(data)
                except (BlockingIOError, ConnectionResetError, ValueError):
                    continue
                except OSError:
                    continue
                if ack.answer == Cmd.FORCEIP_ACK and ack.ack_id == req_id:
                    return ack.status == 0
    finally:
        for s in sockets:
            s.close()


def summarize(devices: list[GigEDevice]) -> list[str]:
    """One line per device for logs and reports."""
    lines = []
    for d in devices:
        lines.append(f"{d.vendor} {d.model} serial {d.serial or '?'} MAC {d.mac} IP {d.ip}/{d.subnet} via "
                     f"{d.interface_name or d.interface_ip}: {d.status}"
                     + (f", suggested {d.suggested_ip}" if d.suggested_ip else ""))
    return lines


__all__ = [
    "EMULATOR_MARKER",
    "GigEDevice",
    "device_from_ack",
    "discover",
    "discover_ip",
    "force_ip",
    "suggest_ip",
    "summarize",
    "validate_ip_settings",
]
