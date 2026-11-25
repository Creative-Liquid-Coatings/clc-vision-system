"""Find cameras: is a USB camera held by another program on this PC? Is a network camera a relay of a local one?

Windows lets one program stream from a USB camera at a time. Listing a camera (names, modes, controls) works while
another program streams it, so the list alone shows a held camera as "Ready" and "Use for this station" then fails
(real HD Camera, 2026-11-25: held by the old app's live relay). The check here opens each free USB camera for a moment
(DirectShow, the same way the driver does) and closes it again:
* only cameras this station has NOT opened (the station's own open cameras are never touched or disturbed);
* under the fleet's per-camera lock, taken without waiting (a camera in use by the station is skipped), so a trigger or
  a live view never meets a half-open probe;
* in parallel, bounded (PROBE_S); an answer that does not come in time is "unknown" (no label).
A network camera on 127.0.0.1 / localhost / this PC's own address is a relay: another program on this PC serves the
picture of a camera it holds (the old app's /api/live-relay/frame) - it is labelled so, never offered as a new camera.
"""
from __future__ import annotations

import ipaddress
import logging
import socket
import threading
import time
from typing import Any
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

PROBE_S = 2.5
HELD_TEXT = "In use by another program on this PC"
HELD_NOTE = ("Close the other program that shows this camera (a camera app, a video call or the old inspection app's "
             "live view), then press Find cameras again.")
_LOCAL_NAMES = {"localhost", "localhost.localdomain", "ip6-localhost"}
_own_ips: tuple[float, set[str]] = (0.0, set())


def own_addresses() -> set[str]:
    """This PC's own IPv4/IPv6 addresses (cached a minute)."""
    global _own_ips
    now = time.monotonic()
    if now - _own_ips[0] < 60.0:
        return set(_own_ips[1])
    found: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None):
            found.add(str(info[4][0]).split("%")[0])
    except OSError:
        pass
    _own_ips = (now, found)
    return set(found)


def relay_host(url: str) -> str | None:
    """'host:port' when the URL points at this PC (a relay of a local camera), else None."""
    try:
        parts = urlsplit(str(url or ""))
        host = (parts.hostname or "").strip().lower()
        port = parts.port
    except ValueError:
        return None
    if not host:
        return None
    local = host in _LOCAL_NAMES
    if not local:
        try:
            ip = ipaddress.ip_address(host)
            local = ip.is_loopback or ip.is_unspecified or host in own_addresses()
        except ValueError:
            local = False
    if not local:
        return None
    return f"{host}:{port}" if port else host


def own_ports() -> dict[int, str]:
    """The TCP ports this station itself listens on (its web server and its PLC / Modbus server): an IP camera address
    on this PC with one of these ports is the station itself, never a camera, and is never probed (QA3: a probe of the
    Modbus port logged "Invalid Modbus protocol id" as an ERROR and turned Health yellow)."""
    import os
    out: dict[int, str] = {}
    for env, default, what in (("CLCV_PORT", "8780", "this station's own web page"),
                               ("CLCV_MODBUS_PORT", "1502", "this station's own PLC (Modbus) port")):
        try:
            port = int(os.environ.get(env, default) or 0)
        except ValueError:
            continue
        if port > 0:
            out.setdefault(port, what)
    return out


def own_service(url: str) -> str | None:
    """'this station's own web page' / '... PLC (Modbus) port' when the URL points at a port of this station on this
    PC, else None."""
    if not relay_host(url):
        return None
    try:
        parts = urlsplit(str(url or ""))
        port = parts.port or {"http": 80, "https": 443, "rtsp": 554}.get((parts.scheme or "").lower())
    except ValueError:
        return None
    return own_ports().get(int(port)) if port else None


def is_local_relay(driver_id: str | None, details: dict[str, Any] | None) -> str | None:
    if driver_id != "netcam":
        return None
    return relay_host(str((details or {}).get("url") or ""))


def _index_of(driver: Any, details: dict[str, Any]) -> int | None:
    path = details.get("path")
    finder = getattr(driver, "device_index", None)
    try:
        if callable(finder) and path:
            return finder(path)
        if path:
            from ..acquisition import dshow
            return dshow.device_index(path)
    except Exception:  # noqa: BLE001 - unknown index: no probe
        return None
    idx = details.get("index")
    return int(idx) if isinstance(idx, int) else None


def probe_held(fleet: Any, serials: list[str], timeout_s: float = PROBE_S) -> dict[str, bool | None]:
    """serial -> True (held by another program), False (free), None (not checked / no answer in time)."""
    out: dict[str, bool | None] = {s: None for s in serials}
    driver = fleet._registry.driver("uvc")
    factory = getattr(driver, "_factory", None)
    if driver is None or not callable(factory):
        return out

    def one(serial: str) -> None:
        with fleet._lock:
            record = fleet._state.cameras.get(serial)
            ours = serial in fleet._handles
        if record is None or ours:
            return
        lock = fleet._serial_lock(serial)
        if not lock.acquire(blocking=False):
            return                                     # the station is using it right now: not another program
        try:
            index = _index_of(driver, dict(record.details or {}))
            if index is None:
                return
            cap = factory(index)
            try:
                out[serial] = not bool(cap.isOpened())
            finally:
                try:
                    cap.release()
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001 - an open that throws tells nothing certain
            log.debug("USB camera %s: in-use check failed", serial, exc_info=True)
        finally:
            lock.release()

    threads = [threading.Thread(target=one, args=(s,), name=f"clcv-busy-{s}", daemon=True) for s in serials]
    t0 = time.monotonic()
    for t in threads:
        t.start()
    for t in threads:
        t.join(max(0.0, t0 + timeout_s - time.monotonic()))
    return dict(out)
