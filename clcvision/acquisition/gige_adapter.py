"""Import-guarded adapter to the built-in GigE Vision package (clcvision.acquisition.gige, owned by lane GIGE).

Why an adapter: the Cameras page needs the raw GigE Vision discovery (every camera that answers, including the ones
on the wrong subnet that cannot be opened yet), unicast discovery of a camera by IP and the temporary FORCEIP. The
gige package provides them (contract in CAMERA-BRIEF.md: gige.discovery.discover / discover_ip / force_ip and
GigEDevice.to_dict()). Until that package is present in this build the adapter reports "not available" and every
call returns nothing; tests and the demo server plug in a stand-in module with set_discovery_module().

This module never sends anything itself; it only calls the gige package.
"""
from __future__ import annotations

import dataclasses
import importlib
import ipaddress
import re
import threading
from typing import Any

_override: Any = None
_lock = threading.Lock()
_reason = ""
MAC_RE = re.compile(r"^([0-9a-f]{2}:){5}[0-9a-f]{2}$")


def set_discovery_module(module: Any) -> None:
    """Use this module instead of clcvision.acquisition.gige.discovery (tests, demo server). None restores it."""
    global _override
    with _lock:
        _override = module


def discovery_module() -> Any:
    global _reason
    with _lock:
        if _override is not None:
            return _override
    try:
        module = importlib.import_module("clcvision.acquisition.gige.discovery")
    except Exception as exc:  # noqa: BLE001 - ImportError until lane GIGE is merged
        _reason = f"{type(exc).__name__}: {exc}"
        return None
    _reason = ""
    return module


def available() -> tuple[bool, str]:
    module = discovery_module()
    if module is None:
        return False, ("The built-in GigE Vision driver is not part of this build yet. " + (_reason or "")).strip()
    return True, ""


def _as_dict(device: Any) -> dict[str, Any]:
    if device is None:
        return {}
    if hasattr(device, "to_dict"):
        data = dict(device.to_dict())
    elif dataclasses.is_dataclass(device):
        data = dataclasses.asdict(device)
    elif isinstance(device, dict):
        data = dict(device)
    else:
        data = {k: getattr(device, k) for k in dir(device) if not k.startswith("_") and not callable(getattr(device, k))}
    if data.get("mac"):
        data["mac"] = str(data["mac"]).lower().replace("-", ":")
    return data


def scan(timeout_s: float = 0.8) -> list[dict[str, Any]]:
    """Every GigE Vision device that answers the discovery broadcast (read-only)."""
    module = discovery_module()
    if module is None:
        return []
    return [_as_dict(d) for d in module.discover(timeout_s=timeout_s) or []]


def scan_ip(ip: str, timeout_s: float = 0.8) -> dict[str, Any] | None:
    """Unicast discovery of one address (a camera behind a router or on a subnet without broadcast)."""
    module = discovery_module()
    if module is None:
        return None
    found = module.discover_ip(ip, timeout_s=timeout_s)
    return _as_dict(found) if found is not None else None


def force_ip(mac: str, ip: str, subnet: str, gateway: str = "0.0.0.0", interface_ip: str | None = None) -> bool:
    module = discovery_module()
    if module is None:
        raise RuntimeError("the built-in GigE Vision driver is not available")
    return bool(module.force_ip(mac, ip, subnet, gateway, interface_ip=interface_ip))


def check_new_ip(ip: str, subnet: str, interface_ip: str | None, interface_mask: str | None,
                 taken: set[str] | None = None) -> list[str]:
    """Problems with a proposed camera address (empty list = fine)."""
    problems: list[str] = []
    try:
        addr = ipaddress.IPv4Address(ip)
        mask = ipaddress.IPv4Network(f"0.0.0.0/{subnet}").netmask
    except ValueError:
        return ["Enter an IPv4 address and subnet mask such as 192.168.10.20 and 255.255.255.0."]
    if addr.is_multicast or addr.is_loopback or addr.is_unspecified or str(addr).endswith(".255"):
        problems.append(f"{ip} cannot be a camera address.")
    if interface_ip and interface_mask:
        try:
            net = ipaddress.IPv4Network(f"{interface_ip}/{interface_mask}", strict=False)
        except ValueError:
            net = None
        if net is not None:
            if addr not in net:
                problems.append(f"{ip} is not in this PC's camera network {net} (network card {interface_ip}).")
            if addr == net.network_address or addr == net.broadcast_address:
                problems.append(f"{ip} is the network or broadcast address of {net}.")
            if str(mask) != str(net.netmask):
                problems.append(f"Use the network card's subnet mask {net.netmask}.")
        if ip == interface_ip:
            problems.append(f"{ip} is the address of this PC's network card.")
    if taken and ip in taken:
        problems.append(f"{ip} is already used by another device that answered.")
    return problems
