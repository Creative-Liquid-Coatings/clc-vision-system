"""Network interfaces of this PC (IPv4 address, mask, state) without third-party packages.

Why: GigE Vision discovery must be sent on every IPv4 interface (cameras usually sit on a dedicated NIC with a
169.254 link-local or a static address), and the subnet of each interface decides whether a camera is reachable.
On Windows the adapters come from GetAdaptersAddresses (read-only), on macOS from ifconfig,
and on Linux from iproute2. Other systems fall back to hostname lookup. Adapters that are up but have no IPv4 address
are reported with a reason, so the camera page can say "Ethernet 4 has no IPv4 address".
"""
from __future__ import annotations

import ctypes
import ipaddress
import json
import re
import socket
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

IF_TYPE_LOOPBACK = 24
IF_TYPE_TUNNEL = 131
IF_TYPE_WIFI = 71
IF_TYPE_ETHERNET = 6
OPER_UP = 1


@dataclass(frozen=True)
class NetInterface:
    name: str           # friendly name ("Ethernet 2")
    description: str    # adapter description
    ip: str             # IPv4 address ("" when the adapter has none)
    mask: str           # IPv4 netmask ("" when unknown)
    mac: str = ""
    up: bool = True
    kind: str = "other"     # "ethernet" | "wifi" | "loopback" | "tunnel" | "other"
    mtu: int = 0
    speed_bps: int = 0      # receive link speed (0 = unknown)

    @property
    def network(self) -> ipaddress.IPv4Network | None:
        if not self.ip or not self.mask:
            return None
        return ipaddress.IPv4Network(f"{self.ip}/{self.mask}", strict=False)

    @property
    def link_local(self) -> bool:
        return bool(self.ip) and ipaddress.IPv4Address(self.ip).is_link_local

    @property
    def broadcast(self) -> str | None:
        net = self.network
        if net is None or net.prefixlen >= 31:
            return None
        return str(net.broadcast_address)

    def describe(self) -> str:
        if not self.ip:
            return f"{self.name}: no IPv4 address"
        net = self.network
        return f"{self.name} {self.ip}/{net.prefixlen if net else '?'}" + (" (link-local)" if self.link_local else "")


def loopback() -> NetInterface:
    return NetInterface("Loopback", "Software loopback", "127.0.0.1", "255.0.0.0", kind="loopback")


def _prefix_mask(prefix: int) -> str:
    return str(ipaddress.IPv4Network(f"0.0.0.0/{prefix}").netmask)


# ------------------------------------------------------------------------------------------- Windows

if sys.platform == "win32":  # pragma: no branch - platform specific
    from ctypes import wintypes

    class _SockAddr(ctypes.Structure):
        _fields_ = [("family", ctypes.c_ushort), ("data", ctypes.c_ubyte * 14)]

    class _SocketAddress(ctypes.Structure):
        _fields_ = [("lpSockaddr", ctypes.POINTER(_SockAddr)), ("iSockaddrLength", ctypes.c_int)]

    class _Unicast(ctypes.Structure):
        pass

    _Unicast._fields_ = [
        ("Length", ctypes.c_ulong), ("Flags", wintypes.DWORD), ("Next", ctypes.POINTER(_Unicast)),
        ("Address", _SocketAddress), ("PrefixOrigin", ctypes.c_int), ("SuffixOrigin", ctypes.c_int),
        ("DadState", ctypes.c_int), ("ValidLifetime", ctypes.c_ulong), ("PreferredLifetime", ctypes.c_ulong),
        ("LeaseLifetime", ctypes.c_ulong), ("OnLinkPrefixLength", ctypes.c_ubyte)]

    class _Adapter(ctypes.Structure):
        pass

    _Adapter._fields_ = [
        ("Length", ctypes.c_ulong), ("IfIndex", wintypes.DWORD), ("Next", ctypes.POINTER(_Adapter)),
        ("AdapterName", ctypes.c_char_p), ("FirstUnicastAddress", ctypes.POINTER(_Unicast)),
        ("FirstAnycastAddress", ctypes.c_void_p), ("FirstMulticastAddress", ctypes.c_void_p),
        ("FirstDnsServerAddress", ctypes.c_void_p), ("DnsSuffix", ctypes.c_wchar_p),
        ("Description", ctypes.c_wchar_p), ("FriendlyName", ctypes.c_wchar_p),
        ("PhysicalAddress", ctypes.c_ubyte * 8), ("PhysicalAddressLength", ctypes.c_ulong),
        ("Flags", ctypes.c_ulong), ("Mtu", ctypes.c_ulong), ("IfType", wintypes.DWORD), ("OperStatus", ctypes.c_int),
        ("Ipv6IfIndex", wintypes.DWORD), ("ZoneIndices", wintypes.DWORD * 16), ("FirstPrefix", ctypes.c_void_p),
        ("TransmitLinkSpeed", ctypes.c_ulonglong), ("ReceiveLinkSpeed", ctypes.c_ulonglong)]

    def _windows_interfaces() -> list[NetInterface]:
        iphlpapi = ctypes.WinDLL("iphlpapi")
        flags = 0x2 | 0x4 | 0x8          # skip anycast, multicast, DNS servers
        size = ctypes.c_ulong(16 * 1024)
        for _ in range(4):
            buf = ctypes.create_string_buffer(size.value)
            rc = iphlpapi.GetAdaptersAddresses(0, flags, None, buf, ctypes.byref(size))   # AF_UNSPEC
            if rc == 0:
                break
            if rc != 111:                    # ERROR_BUFFER_OVERFLOW: size was updated, retry
                raise OSError(f"GetAdaptersAddresses failed with error {rc}")
        else:
            raise OSError("GetAdaptersAddresses: buffer kept growing")
        out: list[NetInterface] = []
        ptr = ctypes.cast(buf, ctypes.POINTER(_Adapter))
        while ptr:
            ad = ptr.contents
            kind = {IF_TYPE_LOOPBACK: "loopback", IF_TYPE_TUNNEL: "tunnel", IF_TYPE_WIFI: "wifi",
                    IF_TYPE_ETHERNET: "ethernet"}.get(int(ad.IfType), "other")
            mac = ":".join(f"{ad.PhysicalAddress[i]:02X}" for i in range(min(int(ad.PhysicalAddressLength), 8)))
            speed = int(ad.ReceiveLinkSpeed) if int(ad.Length) >= ctypes.sizeof(_Adapter) else 0
            common = {"name": ad.FriendlyName or "", "description": ad.Description or "", "mac": mac,
                      "up": int(ad.OperStatus) == OPER_UP, "kind": kind, "mtu": int(ad.Mtu),
                      "speed_bps": speed if 0 < speed < (1 << 62) else 0}
            found = False
            u = ad.FirstUnicastAddress
            while u:
                ua = u.contents
                sa = ua.Address.lpSockaddr
                if sa and sa.contents.family == socket.AF_INET:
                    raw = bytes(sa.contents.data[2:6])
                    prefix = int(ua.OnLinkPrefixLength)
                    out.append(NetInterface(ip=socket.inet_ntoa(raw),
                                            mask=_prefix_mask(prefix if 0 <= prefix <= 32 else 32), **common))
                    found = True
                u = ua.Next
            if not found:
                out.append(NetInterface(ip="", mask="", **common))
            ptr = ad.Next
        return out


def _fallback_interfaces() -> list[NetInterface]:
    """Best effort without iphlpapi: addresses of the host name, masks assumed /24 (/16 for link-local)."""
    ips: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(str(info[4][0]))
    except OSError:
        pass
    out = []
    for ip in sorted(ips):
        if ip.startswith("127."):
            continue
        mask = "255.255.0.0" if ipaddress.IPv4Address(ip).is_link_local else "255.255.255.0"
        out.append(NetInterface(name=ip, description="(mask assumed)", ip=ip, mask=mask, kind="other"))
    return out


def _darwin_interfaces() -> list[NetInterface]:
    result = subprocess.run(["/sbin/ifconfig", "-a"], capture_output=True, text=True, check=True, timeout=1.0)
    return _parse_darwin_interfaces(result.stdout)


def _parse_darwin_interfaces(text: str) -> list[NetInterface]:
    out = []
    for block in re.split(r"(?m)^(?=[^\s])", text):
        head = re.match(r"([^:]+): flags=\d+<([^>]*)> mtu (\d+)", block)
        if not head:
            continue
        name, flags, mtu = head.groups()
        flags = set(flags.split(","))
        if "LOOPBACK" in flags or "POINTOPOINT" in flags or not re.fullmatch(r"en\d+", name):
            continue
        mac = re.search(r"(?m)^\s+ether ([0-9a-f:]+)", block)
        media = re.search(r"\b(\d+)base", block)
        up = "UP" in flags and not re.search(r"(?m)^\s+status: inactive\s*$", block)
        addresses = re.findall(r"(?m)^\s+inet (\d+\.\d+\.\d+\.\d+) netmask (0x[0-9a-f]+)", block)
        for ip, mask in addresses or [("", "")]:
            out.append(NetInterface(name, name, ip, str(ipaddress.IPv4Address(int(mask, 16))) if mask else "",
                                    mac.group(1) if mac else "", up=up, kind="ethernet", mtu=int(mtu),
                                    speed_bps=int(media.group(1)) * 1_000_000 if media else 0))
    return out


def _linux_interfaces() -> list[NetInterface]:
    """Read every IPv4 adapter, including a dedicated 169.254 camera NIC.

    Hostname lookup cannot enumerate a second NIC: it normally returns only the
    management address, leaving a directly connected GigE camera invisible.
    """
    result = subprocess.run(["ip", "-j", "-4", "address", "show"], capture_output=True, text=True,
                            check=True, timeout=2.0)
    return _parse_linux_interfaces(json.loads(result.stdout))


def _parse_linux_interfaces(rows: list[dict], sys_root: Path = Path("/sys")) -> list[NetInterface]:
    out: list[NetInterface] = []
    for row in rows:
        name = str(row.get("ifname") or "")
        if not name:
            continue
        flags = set(row.get("flags") or ())
        base = sys_root / "class" / "net" / name
        if "LOOPBACK" in flags:
            kind = "loopback"
        elif name.startswith(("veth", "docker", "br-", "virbr", "tun", "tap", "wg")) or "POINTOPOINT" in flags:
            kind = "tunnel"
        elif (base / "wireless").exists() or name.startswith(("wl", "wlan")):
            kind = "wifi"
        elif "BROADCAST" in flags:
            kind = "ethernet"
        else:
            kind = "other"
        up = "UP" in flags and str(row.get("operstate") or "").upper() not in ("DOWN", "LOWERLAYERDOWN")
        try:
            mac = (base / "address").read_text().strip()
        except OSError:
            mac = ""
        try:
            speed = int((base / "speed").read_text().strip()) * 1_000_000
        except (OSError, ValueError):
            speed = 0
        common = {"name": name, "description": name, "mac": mac, "up": up, "kind": kind,
                  "mtu": int(row.get("mtu") or 0), "speed_bps": speed if 0 < speed < (1 << 62) else 0}
        addresses = [item for item in row.get("addr_info") or () if item.get("family") == "inet"
                     and item.get("local")]
        for item in addresses or [None]:
            ip = str(item.get("local") or "") if item else ""
            prefix = int(item.get("prefixlen") or 0) if item else 0
            out.append(NetInterface(ip=ip, mask=_prefix_mask(prefix) if ip else "", **common))
    return out


def bind_interface(sock: socket.socket, name: str) -> None:
    """On macOS, scope traffic to the selected adapter even when multiple NICs share a subnet."""
    if sys.platform == "darwin" and re.fullmatch(r"en\d+", name):
        sock.setsockopt(socket.IPPROTO_IP, getattr(socket, "IP_BOUND_IF", 25), socket.if_nametoindex(name))


def all_interfaces() -> list[NetInterface]:
    """Every adapter with its IPv4 addresses (one entry per address; ip "" for adapters without IPv4)."""
    if sys.platform == "win32":
        try:
            return _windows_interfaces()
        except (OSError, AttributeError, ValueError):
            pass
    if sys.platform == "darwin":
        try:
            return _darwin_interfaces()
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    if sys.platform.startswith("linux"):
        try:
            return _linux_interfaces()
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return _fallback_interfaces()


def ipv4_interfaces(*, include_loopback: bool = False) -> list[NetInterface]:
    """Up adapters with an IPv4 address that discovery should use (no tunnels; loopback only on request)."""
    out = []
    for nif in all_interfaces():
        if not nif.ip or not nif.up or nif.kind == "tunnel" or nif.mask == "255.255.255.255":
            continue        # /32 adapters (VPN point-to-point) cannot have a camera on their link
        if nif.kind == "loopback" or nif.ip.startswith("127."):
            if include_loopback:
                out.append(nif)
            continue
        out.append(nif)
    return out


_VIRTUAL_WORDS = ("virtual", "vpn", "bluetooth", "wi-fi direct", "hyper-v", "vmware", "virtualbox", "tap-", "wan miniport")


def is_physical(nif: NetInterface) -> bool:
    """True for real Ethernet / Wi-Fi adapters (not VPN, Bluetooth PAN, Wi-Fi Direct or hypervisor switches)."""
    text = f"{nif.description} {nif.name}".lower()
    return nif.kind in ("ethernet", "wifi") and not any(word in text for word in _VIRTUAL_WORDS)


def interface_notes() -> list[str]:
    """Human-readable lines about physical adapters that cannot carry GigE Vision right now."""
    notes = []
    seen = set()
    for nif in all_interfaces():
        if not is_physical(nif) or nif.name in seen:
            continue
        seen.add(nif.name)
        if nif.up and not nif.ip:
            notes.append(f"{nif.name} has no IPv4 address: GigE Vision needs IPv4 (enable IPv4 on that adapter).")
        elif not nif.up and nif.kind == "ethernet":
            notes.append(f"{nif.name} ({nif.description}) has no link: no cable or the camera is not powered.")
    return notes


def resolve(spec: str) -> NetInterface:
    """An interface by IPv4 address or friendly name ("127.0.0.1" and "loopback" give the loopback interface)."""
    text = spec.strip()
    if text.lower() in ("loopback", "lo") or text.startswith("127."):
        return NetInterface("Loopback", "Software loopback", text if text.startswith("127.") else "127.0.0.1",
                            "255.0.0.0", kind="loopback")
    for nif in all_interfaces():
        if nif.ip and (nif.ip == text or nif.name.lower() == text.lower()):
            return nif
    try:
        ipaddress.IPv4Address(text)
    except ValueError as exc:
        raise ValueError(f"no IPv4 interface named or addressed {spec!r}") from exc
    return NetInterface(text, "(not found among adapters)", text, "255.255.255.0")


def route_source(ip: str) -> str | None:
    """The local IPv4 address the OS would use to reach ip (no packet is sent: UDP connect only)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((ip, 9))
        return str(s.getsockname()[0])
    except OSError:
        return None
    finally:
        s.close()
