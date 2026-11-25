"""Read-only facts about the PC network card a GigE camera uses (Windows): receive counters and the advanced settings
that decide whether a full-resolution frame arrives in one piece. Nothing is changed here; the Diagnostics page turns
the facts into plain advice for IT.

Real case (lane CAM2, 2026-11-25): the Cognex CIC 12 MP on 'Ethernet 2' (Intel I219-LM, Jumbo Packet off, Receive
Buffers 256, Energy Efficient Ethernet on): the card's ReceivedDiscardedPackets counter equalled the camera packets
that went missing; on a busy PC up to a quarter of the packets of a frame were dropped by the card and had to be sent
again by the camera.
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from typing import Any

_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
CACHE_S = 600.0             # adapter settings change only when IT changes them
ADVANCED = {"*JumboPacket": "jumbo", "*ReceiveBuffers": "receive_buffers", "EEELinkAdvertisement": "eee",
            "*EEE": "eee", "*InterruptModeration": "interrupt_moderation", "ITR": "interrupt_rate",
            "*FlowControl": "flow_control"}


def _powershell(script: str, timeout_s: float = 8.0) -> Any:
    if sys.platform != "win32":
        return None
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                             text=True, timeout=timeout_s, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return json.loads(out.stdout) if out.stdout.strip() else None
    except Exception:  # noqa: BLE001 - facts only
        return None


def _q(name: str) -> str:
    return "'" + str(name).replace("'", "''") + "'"


def _if_row2(name: str) -> Any:
    """MIB_IF_ROW2 of the adapter by its alias (iphlpapi GetIfEntry2: microseconds, no PowerShell)."""
    import ctypes
    from ctypes import wintypes

    class MIB_IF_ROW2(ctypes.Structure):          # noqa: N801 - Windows name
        _fields_ = [("InterfaceLuid", ctypes.c_uint64), ("InterfaceIndex", wintypes.ULONG),
                    ("InterfaceGuid", ctypes.c_ubyte * 16), ("Alias", ctypes.c_wchar * 257),
                    ("Description", ctypes.c_wchar * 257), ("PhysicalAddressLength", wintypes.ULONG),
                    ("PhysicalAddress", ctypes.c_ubyte * 32), ("PermanentPhysicalAddress", ctypes.c_ubyte * 32),
                    ("Mtu", wintypes.ULONG), ("Type", wintypes.ULONG), ("TunnelType", ctypes.c_int),
                    ("MediaType", ctypes.c_int), ("PhysicalMediumType", ctypes.c_int), ("AccessType", ctypes.c_int),
                    ("DirectionType", ctypes.c_int), ("InterfaceAndOperStatusFlags", ctypes.c_ubyte),
                    ("OperStatus", ctypes.c_int), ("AdminStatus", ctypes.c_int), ("MediaConnectState", ctypes.c_int),
                    ("NetworkGuid", ctypes.c_ubyte * 16), ("ConnectionType", ctypes.c_int),
                    ("TransmitLinkSpeed", ctypes.c_uint64), ("ReceiveLinkSpeed", ctypes.c_uint64),
                    ("InOctets", ctypes.c_uint64), ("InUcastPkts", ctypes.c_uint64), ("InNUcastPkts", ctypes.c_uint64),
                    ("InDiscards", ctypes.c_uint64), ("InErrors", ctypes.c_uint64),
                    ("InUnknownProtos", ctypes.c_uint64), ("InUcastOctets", ctypes.c_uint64),
                    ("InMulticastOctets", ctypes.c_uint64), ("InBroadcastOctets", ctypes.c_uint64),
                    ("OutOctets", ctypes.c_uint64), ("OutUcastPkts", ctypes.c_uint64),
                    ("OutNUcastPkts", ctypes.c_uint64), ("OutDiscards", ctypes.c_uint64),
                    ("OutErrors", ctypes.c_uint64), ("OutUcastOctets", ctypes.c_uint64),
                    ("OutMulticastOctets", ctypes.c_uint64), ("OutBroadcastOctets", ctypes.c_uint64),
                    ("OutQLen", ctypes.c_uint64)]

    ip = ctypes.WinDLL("iphlpapi")
    luid = ctypes.c_uint64(0)
    if ip.ConvertInterfaceAliasToLuid(ctypes.c_wchar_p(name), ctypes.byref(luid)) != 0:
        return None
    row = MIB_IF_ROW2()
    row.InterfaceLuid = luid.value
    if ip.GetIfEntry2(ctypes.byref(row)) != 0:
        return None
    return row


def counters(name: str) -> dict[str, int] | None:
    """Receive counters of the adapter (None when unknown)."""
    if sys.platform == "win32":
        try:
            row = _if_row2(name)
            if row is not None:
                return {"discarded": int(row.InDiscards), "errors": int(row.InErrors),
                        "received": int(row.InUcastPkts)}
        except Exception:  # noqa: BLE001 - fall back to PowerShell
            pass
    data = _powershell(f"Get-NetAdapterStatistics -Name {_q(name)} | Select-Object ReceivedDiscardedPackets,"
                       "ReceivedPacketErrors,ReceivedUnicastPackets | ConvertTo-Json -Compress")
    if not isinstance(data, dict):
        return None
    return {"discarded": int(data.get("ReceivedDiscardedPackets") or 0),
            "errors": int(data.get("ReceivedPacketErrors") or 0),
            "received": int(data.get("ReceivedUnicastPackets") or 0)}


def prefetch(name: str) -> None:
    """Read the advanced settings in the background (PowerShell takes 1-3 s on a busy PC) while the stream test runs."""
    hit = _CACHE.get(name)
    if hit is not None and time.monotonic() - hit[0] < CACHE_S:
        return
    import threading
    threading.Thread(target=advanced, args=(name,), name="nicinfo-prefetch", daemon=True).start()


def advanced_cached(name: str, wait_s: float = 2.0) -> dict[str, Any]:
    """The prefetched settings, waiting at most wait_s for them (empty when not ready)."""
    deadline = time.monotonic() + max(0.0, wait_s)
    while True:
        hit = _CACHE.get(name)
        if hit is not None:
            return dict(hit[1])
        if time.monotonic() >= deadline:
            return {}
        time.sleep(0.05)


def advanced(name: str) -> dict[str, Any]:
    """Jumbo Packet, Receive Buffers, Energy Efficient Ethernet, interrupt moderation (display values; cached)."""
    hit = _CACHE.get(name)
    if hit is not None and time.monotonic() - hit[0] < CACHE_S:
        return dict(hit[1])
    data = _powershell(f"Get-NetAdapterAdvancedProperty -Name {_q(name)} | Select-Object RegistryKeyword,"
                       "DisplayName,DisplayValue | ConvertTo-Json -Compress")
    rows = data if isinstance(data, list) else ([data] if isinstance(data, dict) else [])
    out: dict[str, Any] = {}
    for row in rows:
        key = ADVANCED.get(str(row.get("RegistryKeyword") or ""))
        if key and key not in out:
            out[key] = str(row.get("DisplayValue") or "")
            out[key + "_name"] = str(row.get("DisplayName") or "")
    _CACHE[name] = (time.monotonic(), dict(out))
    return out


def _int(text: Any) -> int | None:
    digits = "".join(ch for ch in str(text or "") if ch.isdigit())
    return int(digits) if digits else None


def advice(name: str, adv: dict[str, Any], *, discarded: int | None, packets: int, recovered_percent: float,
           lost_frames: int, frames: int, packet_size: int) -> list[str]:
    """Plain sentences for the Diagnostics page (empty when the link needs nothing)."""
    out: list[str] = []
    dropped = discarded or 0
    if dropped > 0 and packets:
        pct = 100.0 * dropped / max(1, packets + dropped)
        out.append(f"The network card '{name}' dropped {dropped} image packets during the test ({pct:.1f} %): its "
                   "receive buffers ran full. The camera sent them again" +
                   (f" ({recovered_percent:g} % of packets)" if recovered_percent else "") +
                   (", so every picture arrived." if not lost_frames else f", but {lost_frames} of {frames} pictures "
                    "still arrived incomplete."))
    if dropped > 0 or lost_frames or recovered_percent > 1.0:
        asks: list[str] = []
        jumbo = _int(adv.get("jumbo"))
        if adv.get("jumbo") is not None and (jumbo is None or jumbo < 9000) and packet_size < 8000:
            asks.append(f"set Jumbo Packet to 9014 Bytes (now {adv.get('jumbo') or 'off'}): the camera then sends "
                        "9000-byte packets, six times fewer")
        buffers = _int(adv.get("receive_buffers"))
        if buffers is not None and buffers < 1024:
            asks.append(f"raise Receive Buffers to 2048 (now {buffers})")
        if str(adv.get("eee") or "").strip().lower() in ("on", "enabled", "1"):
            asks.append("switch Energy Efficient Ethernet off")
        if asks:
            out.append(f"Ask IT to change these settings of the network card '{name}' (Device Manager > Network "
                       "adapters > Properties > Advanced; admin rights): " + "; ".join(asks) + ".")
        elif adv:
            out.append(f"The settings of '{name}' are already tuned: use a network card only for the camera and a "
                       "shorter / better cable, or a smaller picture area (ROI).")
        else:
            out.append(f"Ask IT to enable Jumbo Packet (9014) and raise Receive Buffers on the network card '{name}'.")
    return out
