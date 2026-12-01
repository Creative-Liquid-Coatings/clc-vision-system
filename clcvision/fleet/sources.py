"""Adding cameras of every kind, fixing GigE addresses and per-camera diagnostics (mixed into FleetServiceImpl).

Manual add (each answers with the camera's card, never with a password):
* IP camera: HTTP snapshot, MJPEG or RTSP URL, optional user/password (kept in network_cameras.json next to the URL,
  like netcam has always kept its URLs; never in the URL, the serial, the audit trail or an API answer).
* ONVIF camera: address + user/password; the camera itself tells us its stream and snapshot addresses.
* Cognex In-Sight: IP + user/password; one login proves the address and password and reads the serial number.
* GigE Vision by IP: unicast discovery of one address (remembered in gige_ips.json for the next Find).
* Watch folder: folder path + file pattern.

Fix IP (GigE Vision on the wrong subnet): checks the new address against the PC's network card, audits BEFORE the
change (refused audit = nothing sent), sends the temporary FORCEIP through the gige package and looks again.

Diagnostics: one panel per kind with plain checks (ok / warn / bad / unknown) built from the record, the open
handle's counters and the driver's own diagnose() when it has one (bounded by a timeout).
"""
from __future__ import annotations

import inspect
import ipaddress
import logging
import re
import threading
from typing import Any

from ..acquisition import gige_adapter
from ..acquisition.gige.addresses import remember as remember_gige_ip
from ..runtime.services import ServiceError
from . import finder

DIAGNOSE_TIMEOUT_S = 6.0
_BYTES_PER_PIXEL = {"YUY2": 2.0, "YUYV": 2.0, "UYVY": 2.0, "NV12": 1.5, "I420": 1.5, "RGB24": 3.0, "BGR": 3.0,
                    "RGB32": 4.0, "GRAY": 1.0, "Y800": 1.0, "MJPG": 0.25, "H264": 0.05}


def _timed(fn: Any, timeout_s: float) -> tuple[Any, str]:
    box: dict[str, Any] = {}

    def work() -> None:
        try:
            box["value"] = fn()
        except Exception as exc:  # noqa: BLE001
            box["error"] = f"{type(exc).__name__}: {exc}"

    t = threading.Thread(target=work, daemon=True, name="clcv-diagnose")
    t.start()
    t.join(timeout_s)
    if t.is_alive():
        return None, f"no answer within {timeout_s:g} s"
    return box.get("value"), box.get("error", "")


log = logging.getLogger(__name__)

_PLAIN_ERRORS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("notauthorized", "not authorized", "unauthorized", "invalid password", "access denied", "login failed",
      "invalid user"), "the camera refused the user name or password."),
    (("10060", "timed out", "timeout"), "the camera did not answer in time."),
    (("10061", "refused"), "the camera refused the connection on that port (the service may be switched off)."),
    (("10051", "10065", "unreachable", "no route"),
     "this PC has no route to that address: check the cable, the IP address and this PC's network settings."),
    (("11001", "11004", "getaddrinfo", "name or service not known", "nodename nor servname"),
     "that address or camera name could not be found."),
    (("10054", "connection reset", "forcibly closed"), "the camera closed the connection."),
)


def plain_error(exc: BaseException) -> str:
    """A network or protocol error in plain words (no Windows error codes or fault names); the raw text goes to the
    log only."""
    raw = str(exc) or type(exc).__name__
    low = (raw + " " + type(exc).__name__).lower()
    for keys, text in _PLAIN_ERRORS:
        if any(k in low for k in keys):
            return text
    s = re.sub(r"^\[(WinError|Errno) \d+\]\s*", "", raw.strip())
    s = re.sub(r"^[A-Za-z_.]+(Error|Exception):\s*", "", s)
    return (s.splitlines() or [""])[0][:200] or "unknown error."


def _accepts(fn: Any, name: str) -> bool:
    """True when fn takes a keyword argument called name."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


def _check(label: str, verdict: str, text: str) -> dict[str, str]:
    return {"label": label, "verdict": verdict, "text": text}


class CameraSourcesMixin:
    """Methods for the Cameras page's Add camera flow. Uses FleetServiceImpl internals (same package)."""

    find_options: dict[str, Any] | None = None
    """Find cameras options (tests, demo server): {"onvif": False} or {"onvif_target": (host, port)}, {"usb": False}."""

    # ------------------------------------------------------------------ find
    def find_cameras(self, station: str) -> dict[str, Any]:
        result = finder.find(self, station)
        self._gige_seen = {str(c.get("mac") or "").lower(): c for c in result["cards"]
                           if c["kind"] == "gige" and c.get("mac")}
        return result

    def producers(self) -> list[dict[str, Any]]:
        from ..acquisition.gentl import producer_report
        return producer_report()

    def _driver_or_fail(self, driver_id: str, what: str) -> Any:
        driver = self._registry.driver(driver_id)
        if driver is None or not hasattr(driver, "add"):
            raise ServiceError(f"{driver_id}-unavailable", f"The {what} driver is not available in this build.",
                               "Check the Drivers list on the Cameras page and the station log.")
        return driver

    @staticmethod
    def _refuse_existing(driver: Any, match: Any, what: str, action: str) -> None:
        """A manual add of a camera that is already in the list must not silently replace the working one (QA
        2026-11-25): refuse with its name unless the user chose Replace."""
        configured = getattr(driver, "configured", None)
        if not callable(configured):
            return
        old = next((i for i in configured() if match(i)), None)
        if old is not None:
            label = old.get("name") or old.get("serial") or "?"
            raise ServiceError("camera-exists", f"{what} is already added as \"{label}\" ({old.get('serial', '')}).",
                               action)

    def _card_for(self, driver_id: str, serial: str, station: str) -> dict[str, Any] | None:
        found = self._registry.discover_driver(driver_id)
        report = next((r for r in self._registry.reports() if r.driver_id == driver_id), None)
        if report is None or report.ok:
            self._seen_driver(driver_id, found)
        hit = next((c for c in found if c.identity.serial == serial), None)
        if hit is None:
            return None
        labels = {i.driver_id: i.label for i in self._registry.infos()}
        return finder.camera_card(self, hit, station, finder._bindings(self), labels)

    # ------------------------------------------------------------------ manual add
    def add_ip_camera(self, url: str, name: str, fps: float, user: str, *, station: str = "", cam_user: str = "",
                      password: str | None = None, transport: str = "tcp", settle_ms: float = 0.0,
                      extra: dict[str, Any] | None = None, event: str = "fleet.ipcam_added",
                      replace: bool = False) -> dict[str, Any]:
        driver = self._driver_or_fail("netcam", "IP camera")
        from . import usbbusy
        own = usbbusy.own_service(url)
        if own:
            raise ServiceError("own-address", f"This address is {own}, not a camera.",
                               "Enter the camera's own address (its IP and port), for example "
                               "rtsp://192.168.1.50:554/stream1.")
        if not replace:
            from ..acquisition.netcam import split_credentials
            clean = split_credentials(url)[0]
            self._refuse_existing(driver, lambda i: i.get("url") == clean, "This address",
                                  "Use that camera from the list, or choose Replace to overwrite its name, login and "
                                  "settings.")
        try:
            entry = driver.add(url, name, fps, user=cam_user, password=password, transport=transport,
                               settle_ms=settle_ms, extra=extra)
        except ValueError as exc:
            raise ServiceError("bad-url", str(exc), "Examples: http://192.168.1.50/snapshot.jpg, "
                               "rtsp://192.168.1.50:554/stream1") from exc
        self._audit(event, user, {"serial": entry["serial"], "url": entry["url"], "name": entry["name"],
                                  "kind": entry.get("kind"), "login": bool(entry.get("user"))}, required=False)
        card = self._card_for("netcam", entry["serial"], station)
        return {"camera": entry, "card": card, "reachable": bool(card and card["present"]),
                "error": (card or {}).get("status_text") if card and not card["present"] else ""}

    def add_onvif_camera(self, address: str, cam_user: str, password: str, name: str, user: str, *,
                         station: str = "", profile: str | None = None) -> dict[str, Any]:
        from ..acquisition.onvif import OnvifClient, OnvifError
        address = address.strip()
        if not address:
            raise ServiceError("bad-address", "Enter the camera's IP address or ONVIF address.",
                               "Example: 192.168.1.64 or http://192.168.1.64/onvif/device_service")
        try:
            desc = OnvifClient(address, cam_user, password).describe()
        except OnvifError as exc:
            log.info("ONVIF add %s failed: %s", address, exc)
            if exc.auth:
                raise ServiceError("onvif-login", "The camera refused the user name or password.",
                                   "Check the user name and password (an ONVIF user may have to be created on the "
                                   "camera's web page first).") from exc
            why = plain_error(exc)
            text = (why[:1].upper() + why[1:]) if why.lower().startswith("no onvif answer") else \
                f"No ONVIF answer from {address}: {why}"
            raise ServiceError("onvif-failed", text.rstrip(".") + ".",
                               "Check the address and that ONVIF is switched on in the camera's web page. If the "
                               "camera uses another port, enter the full address http://IP:PORT/onvif/device_service, "
                               "or use Find cameras > Log in and add.") from exc
        profiles = desc["profiles"]
        chosen = next((p for p in profiles if p["token"] == profile), None) if profile else desc["best"]
        if chosen is None or not (chosen.get("stream_uri") or chosen.get("snapshot_uri")):
            raise ServiceError("onvif-no-stream", "The camera reported no stream or snapshot address.",
                               "Open the camera's web page and enable an RTSP stream or snapshots.")
        url = chosen.get("stream_uri") or chosen["snapshot_uri"]
        dev = desc["device"]
        extra = {"source": "onvif", "onvif": {"manufacturer": dev.get("manufacturer"), "model": dev.get("model"),
                                              "serial": dev.get("serial"), "firmware": dev.get("firmware"),
                                              "xaddr": desc["xaddr"], "profile": chosen["token"],
                                              "profile_name": chosen.get("name"), "encoding": chosen.get("encoding"),
                                              "size": f"{chosen.get('width')}x{chosen.get('height')}"}}
        if chosen.get("snapshot_uri"):
            extra["snapshot_url"] = chosen["snapshot_uri"]
        label = name.strip() or " ".join(x for x in (dev.get("manufacturer"), dev.get("model")) if x) or address
        out = self.add_ip_camera(url, label, 5.0, user, station=station, cam_user=cam_user, password=password,
                                 extra=extra, event="fleet.onvif_added")
        from ..acquisition.rtsp import redact
        out["profiles"] = [{k: (redact(v) if k.endswith("_uri") else v) for k, v in p.items()} for p in profiles]
        out["device"] = dev
        return out

    def add_insight_camera(self, host: str, cam_user: str, password: str | None, name: str, user: str, *,
                           station: str = "", port: int = 23, trigger: str = "sw8",
                           replace: bool = False) -> dict[str, Any]:
        from ..acquisition.insight import NativeModeError
        driver = self._driver_or_fail("insight", "Cognex In-Sight")
        if not replace:
            want = (host.strip(), int(port or 23))
            self._refuse_existing(driver, lambda i: (i.get("host"), int(i.get("port", 23) or 23)) == want,
                                  f"The In-Sight at {host.strip()}",
                                  "Use that camera from the list, or choose Replace to log in again with these "
                                  "settings.")
        try:
            entry = driver.add(host, cam_user or "admin", password, name, port=int(port or 23), trigger=trigger)
        except ValueError as exc:
            raise ServiceError("bad-address", str(exc), "Example: 192.168.10.30") from exc
        except NativeModeError as exc:
            log.info("In-Sight add %s failed: %s", host, exc)
            if exc.login:
                raise ServiceError("insight-login", f"The In-Sight at {host.strip()} refused the user name or password.",
                                   "Check the user name and password (default: admin with an empty password).") from exc
            raise ServiceError("insight-failed", f"No Native Mode answer from {host.strip()}: {plain_error(exc)}",
                               "Check the IP address, the cable and that Telnet / Native Mode (port 23) is enabled on "
                               "the camera.") from exc
        self._audit("fleet.insight_added", user, {"serial": entry["serial"], "host": entry["host"],
                                                  "model": entry.get("model"), "user": entry.get("user")},
                    required=False)
        card = self._card_for("insight", entry["serial"], station)
        return {"camera": entry, "card": card, "reachable": bool(card and card["present"])}

    def probe_gige_ip(self, ip: str) -> dict[str, Any]:
        try:
            ipaddress.IPv4Address(ip.strip())
        except ValueError as exc:
            raise ServiceError("bad-address", f"{ip!r} is not an IPv4 address.", "Example: 192.168.10.20") from exc
        ip = ip.strip()
        ok, reason = gige_adapter.available()
        if not ok:
            raise ServiceError("gige-unavailable", reason, "Use pylon or a GenTL producer for now, or update this app.")
        dev = gige_adapter.scan_ip(ip, 1.0)
        if dev is None:
            raise ServiceError("gige-no-answer", f"No GigE Vision camera answered at {ip}.",
                               "Check the address, the cable and that the camera is powered; a firewall may block "
                               "UDP port 3956 answers.")
        return dev

    def add_gige_by_ip(self, ip: str, user: str, *, station: str = "") -> dict[str, Any]:
        dev = self.probe_gige_ip(ip)
        ip = ip.strip()
        remember_gige_ip(self._data_dir, ip)
        ok, reason = gige_adapter.available()
        self._audit("fleet.gige_ip_added", user, {"ip": ip, "mac": dev.get("mac"), "serial": dev.get("serial"),
                                                  "model": dev.get("model")}, required=False)
        serial = dev.get("serial") or "MAC-" + str(dev.get("mac") or "").replace(":", "").upper()
        card = self._card_for("gige", serial, station) if self._registry.driver("gige") else None
        return {"device": dev, "card": card or finder._gige_card(dev, ok, reason), "reachable": bool(dev.get("reachable"))}

    def add_watch_folder(self, path: str, pattern: str, name: str, user: str, *, station: str = "",
                         wait_ms: int = 5000) -> dict[str, Any]:
        driver = self._driver_or_fail("folder", "watch folder")
        try:
            entry = driver.add(path, pattern, name, wait_ms=wait_ms)
        except ValueError as exc:
            raise ServiceError("bad-folder", str(exc), "Use a folder this PC can read, e.g. D:\\vision\\cam1 or "
                               "\\\\server\\share\\cam1.") from exc
        self._audit("fleet.folder_added", user, {"serial": entry["serial"], "path": entry["path"],
                                                 "pattern": entry["pattern"]}, required=False)
        card = self._card_for("folder", entry["serial"], station)
        return {"camera": entry, "card": card, "reachable": bool(card and card["present"])}

    def remove_source(self, serial: str, user: str) -> bool:
        """Remove an added IP camera, In-Sight or watch folder (never a bound one)."""
        with self._lock:
            record = self._state.cameras.get(serial)
            if any(b.serial == serial for b in self._state.bindings.values()):
                raise ServiceError("camera-bound", f"Camera {serial} is bound to a station role.",
                                   "Unbind it (or replace it) before removing it.")
        driver_ids = [record.identity.driver_id] if record and record.identity else list(finder.CONFIGURED_DRIVERS)
        for driver_id in driver_ids:
            if driver_id not in finder.CONFIGURED_DRIVERS:
                raise ServiceError("not-removable", f"Camera {serial} was found, not added by hand.",
                                   "Unplug it; use Remove from list for cameras that are gone.")
            driver = self._registry.driver(driver_id)
            self._release_if_unbound(serial)
            if driver is not None and hasattr(driver, "remove") and driver.remove(serial):
                self._audit("fleet.source_removed", user, {"serial": serial, "driver_id": driver_id}, required=False)
                self.forget(serial, user)
                return True
        return False

    # ------------------------------------------------------------------ fix IP
    def force_gige_ip(self, mac: str, ip: str, subnet: str, user: str, *, gateway: str = "0.0.0.0") -> dict[str, Any]:
        mac = mac.strip().lower().replace("-", ":")
        if not gige_adapter.MAC_RE.match(mac):
            raise ServiceError("bad-mac", f"{mac!r} is not a MAC address.", "Use Find cameras and the Fix IP button.")
        ok, reason = gige_adapter.available()
        if not ok:
            raise ServiceError("gige-unavailable", reason, "Set the address with the maker's tool for now.")
        devices = gige_adapter.scan(finder.GIGE_SCAN_S)
        dev = next((d for d in devices if str(d.get("mac") or "").lower() == mac), None)
        if dev is None:
            raise ServiceError("gige-not-found", f"The camera {mac} did not answer the discovery just now.",
                               "Check the cable and power, then Find cameras again.")
        taken = {str(d.get("ip")) for d in devices if str(d.get("mac") or "").lower() != mac}
        problems = gige_adapter.check_new_ip(ip.strip(), subnet.strip(), dev.get("interface_ip"),
                                             dev.get("interface_mask"), taken)
        if problems:
            hint = dev.get("suggested_ip") or "an unused address in the network card subnet"
            raise ServiceError("bad-ip", " ".join(problems), f"Suggested: {hint} / {dev.get('interface_mask') or subnet}.")
        details = {"mac": mac, "serial": dev.get("serial"), "model": dev.get("model"), "vendor": dev.get("vendor"),
                   "old_ip": dev.get("ip"), "old_subnet": dev.get("subnet"), "new_ip": ip.strip(),
                   "new_subnet": subnet.strip(), "gateway": gateway, "interface_ip": dev.get("interface_ip"),
                   "temporary": True}
        self._audit("fleet.gige_force_ip", user, details, required=True)       # refused audit = nothing sent
        try:
            sent = gige_adapter.force_ip(mac, ip.strip(), subnet.strip(), gateway or "0.0.0.0",
                                         interface_ip=dev.get("interface_ip"))
        except Exception as exc:  # noqa: BLE001
            self._audit("fleet.gige_force_ip_result", user, {**details, "ok": False, "error": str(exc)}, required=False)
            raise ServiceError("force-ip-failed", f"The camera did not take the new address: {exc}",
                               "Retry; if it repeats use the maker's IP tool.") from exc
        after = gige_adapter.scan_ip(ip.strip(), 1.0) if sent else None
        good = bool(sent and after is not None and after.get("reachable", True))
        self._audit("fleet.gige_force_ip_result", user, {**details, "ok": good}, required=False)
        if not sent:
            raise ServiceError("force-ip-failed", "The camera did not acknowledge the new address.",
                               "Another program may control it; close it and retry.")
        return {"ok": good, "device": after, "temporary": True,
                "note": "This address lasts until the camera restarts. To keep it, set a persistent IP address "
                        "(camera web page or the maker's IP tool) - the camera settings page will offer it later."}

    # ------------------------------------------------------------------ diagnostics
    def diagnostics(self, serial: str) -> dict[str, Any]:
        with self._lock:
            record = self._require_record(serial)
            ident = record.identity
            details = dict(record.details or {})
            handle = self._handles.get(serial)
            binds = [{"station": b.station, "role": b.role, "state": b.state.value}
                     for b in self._state.bindings.values() if b.serial == serial]
        driver_id = ident.driver_id
        kind = finder.kind_of(driver_id, details)
        live: dict[str, Any] = {}
        fn = getattr(handle, "diagnostics", None) if handle is not None else None
        if callable(fn):
            value, err = _timed(fn, DIAGNOSE_TIMEOUT_S)
            live = dict(value or {}) if not err else {"error": err}
        drv: dict[str, Any] = {}
        driver = self._registry.driver(driver_id)
        dfn = getattr(driver, "diagnose", None)
        if callable(dfn) and (not live or driver_id == "gige"):
            def call() -> Any:
                return dfn(serial)
            if driver_id == "gige" and handle is not None and _accepts(dfn, "handle"):
                # the fleet holds the camera: diagnose through that open handle (a second control session would be
                # refused), one user at a time, and without the jumbo-packet test that changes its packet size
                kw = {k: v for k, v in (("handle", handle), ("frames", 3), ("jumbo", False)) if _accepts(dfn, k)}
                lock = self._serial_lock(serial)

                def call() -> Any:   # noqa: F811 - the open-handle variant
                    with lock:
                        return dfn(serial, **kw)
            value, err = _timed(call, DIAGNOSE_TIMEOUT_S)
            drv = dict(value or {}) if not err else {"error": err}
        checks = self._checks(kind, driver_id, details, live, drv, handle)
        present = self._presence(serial, ident)
        if present is None and isinstance(drv.get("found"), bool):
            present = drv["found"]          # the driver looked for it just now
        checks.insert(0, _check("Found", "ok" if present else ("bad" if present is False else "unknown"),
                                "Answered the last discovery" if present else ("Not found at the last discovery"
                                if present is False else "Not looked for yet: press Find cameras")))
        return {"serial": serial, "kind": kind, "kind_label": finder.KIND_LABEL.get(kind, kind), "driver_id": driver_id,
                "model": ident.model, "vendor": ident.vendor, "open": handle is not None, "bindings": binds,
                "checks": checks, "live": _clean(live), "driver": _clean(drv), "details": _clean(details)}

    def _checks(self, kind: str, driver_id: str, details: dict[str, Any], live: dict[str, Any],
                drv: dict[str, Any], handle: Any) -> list[dict[str, str]]:
        c: list[dict[str, str]] = []
        if kind == "gige":
            ip, iface, mask = details.get("ip") or drv.get("ip"), drv.get("interface_ip") or details.get("interface_ip"), \
                drv.get("interface_mask") or details.get("interface_mask")
            if ip and iface and mask:
                same = ipaddress.IPv4Address(ip) in ipaddress.IPv4Network(f"{iface}/{mask}", strict=False)
                c.append(_check("Subnet", "ok" if same else "bad", f"camera {ip}, network card {iface}/{mask}" +
                                ("" if same else " - use Fix IP")))
            else:
                c.append(_check("Subnet", "unknown", "Not reported by the driver"))
            c.extend(_gige_checks(drv))
        elif kind == "usb":
            info: dict[str, Any] = {}
            ctl = getattr(handle, "controls", None) if handle is not None else None
            if callable(ctl):
                value, _ = _timed(ctl, 3.0)
                info = dict(value or {})
            fmt = info.get("format") or details.get("open_mode") or details.get("best_mode") or {}
            if fmt:
                w, h = int(fmt.get("width") or 0), int(fmt.get("height") or 0)
                fps = float(fmt.get("fps") or 0)
                # the USB driver reports the mode as pixel_format: MJPG is compressed, so it is not counted as raw
                # video (QA3-B #14: a webcam at 1920x1080 MJPG was told it needs a USB 3 port)
                sub = str(fmt.get("pixel_format") or fmt.get("subtype") or fmt.get("fourcc") or "").upper()
                mbps = w * h * fps * _BYTES_PER_PIXEL.get(sub, 2.0) / 1e6
                c.append(_check("Mode", "ok", f"{w}x{h} @ {fps:g} fps {sub}".strip()))
                verdict = "ok" if mbps < 30 else ("warn" if mbps < 300 else "bad")
                c.append(_check("USB bandwidth", verdict, f"about {mbps:.0f} MB/s" + (
                    " - needs a USB 3 port (blue), no hub" if mbps >= 30 else "")))
            else:
                c.append(_check("Mode", "unknown", "Open the live view to see the active mode"))
            timing = info.get("timing") or {}
            if timing.get("fps"):
                c.append(_check("Measured frame rate", "ok", f"{timing['fps']} fps"))
        elif kind in ("ip", "onvif"):
            src = live or drv
            if src.get("error"):
                c.append(_check("Connection", "bad", str(src["error"])))
            elif live:
                c.append(_check("Connection", "ok", "streaming" if live.get("connected", True) else "reconnecting"))
            elif drv:
                c.append(_check("Connection", "ok" if drv.get("reachable") else "bad",
                                f"probe answered in {drv.get('probe_ms')} ms" if drv.get("reachable") else
                                "no picture from the address"))
            if src.get("latency_ms") is not None:
                lat = src["latency_ms"]
                c.append(_check("Latency (one picture)", "ok" if lat < 300 else "warn", f"{lat} ms"))
            connect = src.get("open_ms") if live else src.get("probe_ms")
            if connect is not None:
                c.append(_check("Connect + first picture", "ok" if connect < 3000 else "warn", f"{connect} ms"))
            age = src.get("last_frame_age_ms")
            if age is not None:
                c.append(_check("Frame age", "ok" if age < 1000 else ("warn" if age < 5000 else "bad"), f"{age:.0f} ms"))
            rec = src.get("reconnects")
            if rec is not None:
                c.append(_check("Reconnects", "ok" if not rec else "warn", str(rec)))
            if src.get("trigger_to_frame_avg_ms") is not None:
                c.append(_check("Trigger to frame", "ok", f"avg {src['trigger_to_frame_avg_ms']} ms, max "
                                f"{src.get('trigger_to_frame_max_ms')} ms"))
            c.append(_check("Identity", "warn", "Weak (URL): Test mode only"))
        elif kind == "insight":
            src = live or drv
            c.append(_check("Login", "ok" if (live.get("logged_in") or drv.get("reachable")) else "bad",
                            str(src.get("last_error") or src.get("error") or "logged in")))
            online = src.get("online")
            c.append(_check("Online", "ok" if online else ("bad" if online is False else "unknown"),
                            "Online" if online else ("Offline: SW8 triggers are refused" if online is False
                                                     else "unknown")))
            if src.get("trigger_ms") is not None:
                c.append(_check("Trigger (SW8)", "ok", f"{src['trigger_ms']} ms"))
            if src.get("read_ms") is not None:
                c.append(_check("Picture transfer (RB)", "ok" if src["read_ms"] < 1500 else "warn",
                                f"{src['read_ms']} ms"))
            if src.get("checksum"):
                c.append(_check("Checksum", "ok" if src["checksum"] == "ok" else "bad", src["checksum"]))
            c.append(_check("Proven", "ok" if src.get("proven") else "warn",
                            "proven on a real In-Sight" if src.get("proven") else "not yet proven on a real In-Sight"))
        elif kind == "folder":
            src = live or drv
            c.append(_check("Folder", "ok" if src.get("exists") else "bad", str(src.get("path") or details.get("path"))
                            + ("" if src.get("exists") else " - not found")))
            age = src.get("last_file_age_s")
            c.append(_check("Last file", "unknown" if age is None else ("ok" if age < 3600 else "warn"),
                            "no picture yet" if age is None else f"{src.get('newest_file')} ({age:g} s old)"))
            c.append(_check("Pictures in folder", "ok" if src.get("files") else "warn", str(src.get("files", 0))))
            last = (live.get("last_grab") or {}) if live else {}
            if last.get("waited_ms") is not None:
                c.append(_check("Last trigger", "ok" if last.get("file") else "bad",
                                f"{last.get('file') or 'no new picture'} after {last['waited_ms']} ms"))
        elif kind in ("usb3", "grabber", "genicam"):
            for key, value in sorted(drv.items()):
                c.append(_check(key.replace("_", " ").capitalize(), "ok", str(value)))
            if details.get("tl_type"):
                c.append(_check("Transport layer", "ok", str(details["tl_type"])))
        if not c:
            c.append(_check("Diagnostics", "unknown", "No diagnostics for this kind of camera yet"))
        return c


def _clean(d: dict[str, Any]) -> dict[str, Any]:
    """No secrets in diagnostics (defence in depth: drivers never put them there)."""
    out = {}
    for k, v in d.items():
        if re.search(r"pass(word)?|secret|token", str(k), re.I):
            continue
        out[k] = v if isinstance(v, (str, int, float, bool, type(None), list, dict)) else str(v)
    return out


def _gige_checks(drv: dict[str, Any]) -> list[dict[str, str]]:
    """Plain checks from the built-in GigE Vision driver's diagnose() report (real keys, real-camera proven
    2026-11-25 on a Cognex CIC: the earlier mapping looked for keys the driver never reports)."""
    c: list[dict[str, str]] = []
    if drv.get("error"):
        return [_check("Camera link", "bad", str(drv["error"]))]
    if drv.get("control") and drv["control"] != "ok":
        c.append(_check("Control", "bad", str(drv["control"])))
    fw = drv.get("firewall")
    if fw is None:
        c.append(_check("Firewall", "unknown", "Not tested (camera not opened)"))
    elif str(fw).lower().startswith(("ok", "open", "allowed", "pass")):
        c.append(_check("Firewall", "ok", "Image packets arrive" if fw == "ok" else str(fw)))
    elif fw == "blocked":
        c.append(_check("Firewall", "bad", "No image packets although the camera answers: Windows Firewall blocks the "
                                           "stream. IT: allow the vision program (python.exe of the station) for "
                                           "inbound UDP on the camera network's profile."))
    else:
        c.append(_check("Firewall", "unknown", str(fw)))
    loss = drv.get("packet_loss_percent")
    if loss is None:
        c.append(_check("Packet loss", "unknown", "Not measured (camera not opened)"))
    else:
        loss = float(loss)
        req = drv.get("resend_request_percent")
        frames0 = (drv.get("frames") or {}).get("statuses") or []
        whole = bool(frames0) and all(s in ("OK", "CONFIG_MISMATCH", "NON_PRODUCTION") for s in frames0)
        if loss > 0.1 and whole:
            # lane CAM2: lost on the way, sent again by the camera: every picture arrived
            c.append(_check("Packet loss", "warn", f"{loss:g} % of the packets came only after this PC asked again "
                                                   "(re-sent by the camera); every test picture arrived complete"))
        else:
            extra = f" (re-requested {float(req):g} %: packets out of order or lost)" if req else ""
            c.append(_check("Packet loss", "ok" if loss <= 0.1 else ("warn" if loss < 2 else "bad"),
                            f"{loss:g} %{extra}"))
    nic = drv.get("nic") or {}
    if nic.get("name") and nic.get("dropped_during_test") is not None:
        dropped = int(nic["dropped_during_test"])
        got = int(nic.get("packets_during_test") or 0)
        settings = nic.get("settings") or {}
        facts = ", ".join(f"{label} {settings[k]}" for k, label in (("jumbo", "Jumbo Packet"),
                                                                   ("receive_buffers", "Receive Buffers"),
                                                                   ("eee", "Energy Efficient Ethernet"))
                          if settings.get(k))
        c.append(_check("Network card buffer", "ok" if dropped == 0 else "warn",
                        (f"{nic['name']} dropped {dropped} of {dropped + got} image packets during the test"
                         if dropped else f"{nic['name']} dropped no image packets during the test") +
                        (f" ({facts})" if facts else "")))
    pacing = drv.get("pacing") or {}
    if pacing.get("mode") == "auto" and pacing.get("ticks") is not None:
        c.append(_check("Packet pacing", "ok", f"Automatic: {pacing.get('target_mbps')} Mbit/s, a full picture "
                                               f"{pacing.get('frame_wire_ms')} ms on the cable ({pacing.get('reason')})"))
    elif pacing.get("mode") == "profile":
        c.append(_check("Packet pacing", "ok", f"Set by the camera profile (GevSCPD {pacing.get('ticks')})"))
    frames = drv.get("frames") or {}
    statuses = frames.get("statuses") or []
    if frames.get("fps") is not None:
        bad = [s for s in statuses if s not in ("OK", "CONFIG_MISMATCH", "NON_PRODUCTION")]
        c.append(_check("Test frames", "ok" if not bad else "bad",
                        f"{len(statuses) - len(bad)} of {len(statuses)} complete, {frames.get('frame_ms_avg')} ms each, "
                        f"{frames.get('fps')} fps"))
    size = drv.get("packet_size")
    if size is not None:
        jumbo = drv.get("jumbo")
        text = f"{size} bytes"
        if isinstance(jumbo, dict) and jumbo.get("best"):
            text += f" (largest that passes: {jumbo['best']})"
        elif not jumbo:
            text += " (standard 1500-byte network; jumbo frames are optional and need the network card set by IT)"
        c.append(_check("Packet size", "ok", text))
    link = drv.get("link") or {}
    if isinstance(link, str):               # a driver that reports the link as plain text
        c.append(_check("Link", "ok", link))
        link = {}
    if link.get("interface"):
        speed = link.get("speed_mbps")
        c.append(_check("Network card", "ok" if (speed or 1000) >= 1000 else "warn",
                        f"{link['interface']}" + (f", {speed / 1000:g} Gbit/s" if speed else "") +
                        (f", MTU {link['mtu']}" if link.get("mtu") else "")))
    for v in drv.get("verdicts") or []:
        if v != "Camera link OK." and not any(v in x["text"] for x in c):
            c.append(_check("Advice", "warn" if "link-local" not in v else "ok", v))
    return c
