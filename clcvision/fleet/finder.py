""""Find cameras": one scan of every kind of camera, in parallel, answered within about 3 seconds.

What runs at the same time (all read-only on the network and the PC):
* every camera driver's discovery through the registry (USB/UVC, pylon, GenTL producers, built-in GigE Vision,
  configured IP cameras, In-Sight cameras and watch folders), each capped at FIND_LIMIT_S;
* the raw GigE Vision discovery (gige_adapter): also the cameras on the wrong subnet, which no driver can open yet,
  plus a unicast look at the GigE addresses added by hand;
* an ONVIF WS-Discovery probe (IP cameras that have not been added yet);
* the Windows USB device list (usbscan): USB3 Vision cameras without a driver;
* the GenTL producer search (which camera software is installed).

The answer is a list of cards, one per physical camera (the same serial seen by several drivers is one card, the
preferred driver first), each with kind, driver, vendor, model, serial, address, status (ready / bound / in-use /
wrong-subnet / needs-driver / needs-software / needs-login / offline), capabilities, notes and the actions the page
may offer. Presence is updated per driver that answered (a driver that failed keeps its cameras as they were).
"""
from __future__ import annotations

import threading
import time
from typing import Any

from ..acquisition import gige_adapter, onvif, usbscan
from ..acquisition.gige import netif
from ..acquisition.gige.addresses import load as load_gige_ips
from ..acquisition.gige.driver import GigEVisionDriver
from ..acquisition.registry import FIND_LIMIT_S, PRIORITY
from ..model.camera import CameraInfo, IdentityStrength
from . import usbbusy

KIND_LABEL = {"usb": "USB camera", "usb3": "USB3 Vision", "gige": "GigE Vision", "ip": "IP camera",
              "onvif": "ONVIF IP camera", "insight": "Cognex In-Sight", "folder": "Watch folder",
              "grabber": "Frame grabber", "genicam": "GenICam camera", "test": "Test camera"}
STATUS_TEXT = {"ready": "Ready", "bound": "Used by this station", "in-use": "In use", "wrong-subnet": "Wrong subnet",
               "needs-driver": "Needs driver", "needs-software": "Needs software", "needs-login": "Needs login",
               "offline": "Not answering"}
_ORDER = {"bound": 0, "ready": 1, "wrong-subnet": 2, "needs-login": 3, "needs-driver": 4, "needs-software": 5,
          "in-use": 6, "offline": 7}
CONFIGURED_DRIVERS = ("netcam", "insight", "folder")
OVERALL_S = 3.6
ONVIF_PROBE_S = 1.5
GIGE_SCAN_S = 0.8


def kind_of(driver_id: str, details: dict[str, Any]) -> str:
    if driver_id == "uvc":
        return "usb"
    if driver_id == "netcam":
        return "onvif" if details.get("source") == "onvif" else "ip"
    if driver_id in ("insight", "folder", "gige"):
        return driver_id
    if driver_id == "pylon":
        return "usb3" if "usb" in str(details.get("device_class") or "").lower() else "gige"
    if driver_id == "gentl":
        tl = str(details.get("tl_type") or "").upper()
        return {"GEV": "gige", "U3V": "usb3", "CXP": "grabber", "CL": "grabber", "CLHS": "grabber"}.get(tl, "genicam")
    if driver_id in ("synthetic", "replay", "ptzsim"):
        return "test"                                   # the PTZ simulator is a test camera, not GenICam (QA3-B #24)
    return "genicam"


def _plain(error: Any) -> str:
    """A driver error without the Python class name ("ConnectionError: the RTSP stream did not open" -> "The RTSP
    stream did not open"), as the Add camera dialog shows it (QA3-B #22)."""
    if not error:
        return ""
    from .sources import plain_error          # lazy: sources imports this module
    text = plain_error(Exception(str(error))).strip()
    return text[:1].upper() + text[1:] if text else ""


def _address(info: CameraInfo) -> str:
    ident, d = info.identity, info.details
    if ident.driver_id == "folder":
        return str(d.get("path") or ident.interface or "")
    if ident.driver_id == "netcam":
        return str(d.get("url") or ident.interface or "")
    if ident.ip:
        return ident.ip
    return str(d.get("path") or d.get("name") or ident.interface or "")


def capabilities(info: CameraInfo, kind: str) -> list[str]:
    d = info.details
    caps: list[str] = []
    best = d.get("best_mode") or {}
    if best:
        caps.append(f"up to {best.get('width')}x{best.get('height')} @ {float(best.get('fps') or 0):g} fps")
    elif d.get("max_resolution"):
        caps.append(f"{d['max_resolution']}")
    if kind in ("gige", "usb3", "grabber", "genicam"):
        caps += ["software trigger", "exposure", "gain", "GenICam settings"]
    elif kind == "usb":
        for k in ("exposure", "focus", "white balance", "zoom"):
            if k.replace(" ", "_") in (d.get("capabilities") or {}) or k in (d.get("capabilities") or {}):
                caps.append(k)
        caps.append("live stream")
    elif kind in ("ip", "onvif"):
        caps.append({"rtsp": "RTSP stream", "mjpeg": "MJPEG stream"}.get(str(d.get("kind")), "HTTP snapshot"))
        if d.get("transport"):
            caps.append(f"{str(d['transport']).upper()} transport")
    elif kind == "insight":
        caps += ["triggered by this app (SW8)", "reads the camera's picture (BMP)"]
    elif kind == "folder":
        caps += [f"pattern {d.get('pattern')}", f"waits up to {int(d.get('wait_ms') or 0)} ms"]
    return caps


def _bindings(fleet: Any) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    with fleet._lock:
        for b in fleet._state.bindings.values():
            out.setdefault(b.serial, []).append({"station": b.station, "role": b.role, "state": b.state.value})
    return out


def _gige_network(device: dict[str, Any]) -> dict[str, Any]:
    return {k: device.get(k) for k in ("interface_name", "interface_ip", "interface_mask", "subnet",
                                        "gateway", "link_local", "ip_config")}


def camera_card(fleet: Any, info: CameraInfo, station: str, bound: dict[str, list[dict[str, Any]]],
                labels: dict[str, str], *, also: list[str] | None = None,
                gige_raw: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    ident, d = info.identity, info.details
    kind = kind_of(ident.driver_id, d)
    binds = bound.get(ident.serial, [])
    here = [b for b in binds if b["station"] == station]
    elsewhere = [b for b in binds if b["station"] != station]
    notes: list[str] = []
    raw = (gige_raw or {}).get(ident.serial) or ((gige_raw or {}).get((ident.mac or "").lower()) if ident.mac else None)
    if here:
        status = "bound"
        text = "Used for " + ", ".join(f"{b['role']} ({b['state']})" for b in here)
    elif elsewhere:
        status = "in-use"
        text = "Used by " + ", ".join(f"{b['station']}/{b['role']}" for b in elsewhere)
    elif not info.reachable:
        status = "offline"
        text = _plain(d.get("error")) or "Not answering"
    elif raw and raw.get("status") == "in-use":
        status = "in-use"
        text = "Another program controls this camera"
        notes.append("Close the other camera program (for example pylon Viewer or the old app), then Find again.")
    else:
        status = "ready"
        text = STATUS_TEXT["ready"]
    relay = usbbusy.is_local_relay(ident.driver_id, d)
    own = usbbusy.own_service(str(d.get("url") or "")) if ident.driver_id == "netcam" else None
    if own:
        # an address of this station itself (its web page or its PLC port) is never a camera and is never probed
        status, text = "offline", f"This address is {own}, not a camera"
        notes.append("Enter the camera's own address (its IP and port), or remove this entry.")
    elif relay and status == "ready":
        # the old app's live relay (http://127.0.0.1:8765/api/live-relay/frame) is a camera of this PC seen through
        # another program, not a new camera (real HD Camera, 2026-11-25). Only when it answered with a picture:
        # a wrong port or login on this PC is an ordinary error, not a relay (QA3-B #4)
        text = f"Relay of a camera on this PC (served by another program at {relay})"
        notes.append("This is not a separate camera: another program on this PC shows one of this PC's cameras "
                     "here. Close that program and use the camera itself (its USB card).")
    elif relay and status == "offline" and not d.get("cause"):
        # only when the driver could not tell why: its cause-specific text (refused port, login, path) is shown
        # already (lane CAMFIX, TIDYB follow-up)
        notes.append(f"Nothing answers at {relay} with this address and login: check the port, the path and the "
                     "user / password.")
    if ident.strength == IdentityStrength.WEAK:
        notes.append("Test mode only: this kind of camera cannot prove which physical camera it is.")
    unproven = ident.driver_id == "insight" and not d.get("proven", False)
    if unproven:
        notes.append("Not yet proven on a real In-Sight.")
    if ident.driver_id == "gige":
        notes.append("Built-in GigE Vision driver: no maker software needed.")
    if kind == "insight":
        notes.append("Test picture triggers the camera (its job runs and may set its outputs); live view only reads "
                     "its current picture.")
    if d.get("error") and status != "offline":
        notes.append(str(d["error"]))
    actions: list[str] = []
    if status in ("ready", "bound"):
        actions += ["use", "test", "live"]
    if ident.driver_id in CONFIGURED_DRIVERS and not binds:
        actions.append("remove")
    actions.append("diagnose")
    return {"id": ident.serial, "serial": ident.serial, "kind": kind, "kind_label": KIND_LABEL.get(kind, kind),
            "driver": ident.driver_id, "driver_label": labels.get(ident.driver_id, ident.driver_id),
            "vendor": ident.vendor, "model": ident.model, "address": _address(info), "mac": ident.mac,
            "firmware": ident.firmware, "status": status, "status_text": text, "bindings": binds,
            "identity": ident.strength.value, "production": bool(fleet._production_allowed(ident)),
            "unproven": unproven, "capabilities": capabilities(info, kind), "notes": notes, "actions": actions,
            "also_seen_by": [labels.get(a, a) for a in (also or [])], "known": True, "present": bool(info.reachable),
            "relay": relay if status != "offline" else None,
            **({"network": _gige_network(d if d.get("interface_ip") else raw or d)} if kind == "gige" else {}),
            **({"kind_label": "Relay on this PC"} if relay and status != "offline" else {})}


def _mark_held_cards(fleet: Any, cards: list[dict[str, Any]]) -> None:
    """USB cameras that another program on this PC holds: status in-use with what to do (see fleet/usbbusy.py)."""
    usb = [c for c in cards if c.get("driver") == "uvc" and c.get("present") and c["status"] in ("ready", "bound")]
    if not usb:
        return
    held = usbbusy.probe_held(fleet, [c["serial"] for c in usb])
    relays = [c["relay"] for c in cards if c.get("relay")]
    for c in usb:
        if held.get(c["serial"]) is not True:
            continue
        name = c.get("model") or c["serial"]
        message = f"{name} is in use by another program on this PC - close that program."
        fleet._mark_held(c["serial"], message, usbbusy.HELD_NOTE, source="find")
        c["status"] = "in-use"
        c["held"] = True
        c["status_text"] = usbbusy.HELD_TEXT
        c["notes"].insert(0, usbbusy.HELD_NOTE)
        if relays:
            c["notes"].append("Its picture is probably the one the relay at " + ", ".join(relays) + " shows.")
        c["actions"] = [a for a in c["actions"] if a not in ("use", "test", "live")]


def _gige_card(dev: dict[str, Any], gige_ok: bool, gige_reason: str) -> dict[str, Any]:
    status = str(dev.get("status") or "unknown")
    serial = str(dev.get("serial") or dev.get("mac") or "")
    card: dict[str, Any] = {"id": f"gige:{dev.get('mac') or serial}", "serial": serial, "kind": "gige",
                            "kind_label": KIND_LABEL["gige"], "driver": "gige",
                            "driver_label": "GigE Vision cameras (built-in, any maker)", "vendor": dev.get("vendor"),
                            "model": dev.get("model"), "address": dev.get("ip"), "mac": dev.get("mac"),
                            "firmware": dev.get("device_version"), "identity": "strong", "production": False,
                            "unproven": False, "capabilities": ["GigE Vision"], "notes": [], "actions": [],
                            "also_seen_by": [], "known": False, "present": True, "bindings": [],
                            "user_name": dev.get("user_name"), "network": _gige_network(dev)}
    if status == "wrong-subnet" or dev.get("reachable") is False:
        card.update(status="wrong-subnet", status_text=f"Wrong subnet: {dev.get('ip')} / {dev.get('subnet')}",
                    actions=["fix-ip"])
        card["fix_ip"] = {"mac": dev.get("mac"), "current_ip": dev.get("ip"), "current_subnet": dev.get("subnet"),
                          "interface_ip": dev.get("interface_ip"), "interface_mask": dev.get("interface_mask"),
                          "suggested_ip": dev.get("suggested_ip"), "suggested_subnet": dev.get("interface_mask"),
                          "ip_config": dev.get("ip_config")}
        card["notes"].append(f"The camera has {dev.get('ip')} / {dev.get('subnet')}, but this PC's network card is "
                             f"{dev.get('interface_ip')} / {dev.get('interface_mask')}. Pictures cannot flow until "
                             "they are in the same network: use Fix IP.")
    elif status == "in-use":
        card.update(status="in-use", status_text="Another program controls this camera")
        card["notes"].append("Close the other camera program (for example pylon Viewer or the old app), then Find "
                             "again.")
    else:
        card.update(status="needs-software", status_text="Answers, but no driver here can open it")
        card["notes"].append(gige_reason if not gige_ok else "The camera answered the discovery but the GigE Vision "
                             "driver did not list it; press Find again or open Diagnostics.")
    return card


def _onvif_card(dev: onvif.OnvifDevice) -> dict[str, Any]:
    vendor = dev.hardware or ""
    return {"id": f"onvif:{dev.address or dev.ip}", "serial": "", "kind": "onvif", "kind_label": KIND_LABEL["onvif"],
            "driver": "netcam", "driver_label": "IP cameras (ONVIF)", "vendor": vendor or "ONVIF camera",
            "model": dev.name or dev.hardware or dev.ip, "address": dev.ip, "mac": None, "firmware": None,
            "status": "needs-login", "status_text": "Found on the network - log in to add it",
            "identity": "weak", "production": False, "unproven": False,
            "capabilities": ["ONVIF", "RTSP / snapshot"], "notes": [f"ONVIF service {dev.xaddrs[0]}"] +
            ([f"Location: {dev.location}"] if dev.location else []), "actions": ["add-onvif"], "also_seen_by": [],
            "known": False, "present": True, "bindings": [],
            "onvif": {"xaddr": dev.xaddrs[0], "name": dev.name, "hardware": dev.hardware, "ip": dev.ip}}


def _usb_card(dev: dict[str, Any]) -> dict[str, Any]:
    needs = bool(dev.get("needs_driver"))
    help_ = usbscan.help_for(dev.get("vendor"), needs_driver=needs)
    status = "needs-driver" if needs else "needs-software"
    what = "USB3 Vision camera" if dev.get("u3v") else "USB camera"
    problem = f" (Windows problem code {dev['problem']})" if dev.get("problem") else ""
    return {"id": f"usb:{dev.get('instance_id')}", "serial": dev.get("usb_serial") or "", "kind": "usb3",
            "kind_label": KIND_LABEL["usb3"], "driver": "", "driver_label": "", "vendor": dev.get("vendor") or "",
            "model": dev.get("name") or what, "address": f"USB VID {dev.get('vid')} PID {dev.get('pid')}",
            "mac": None, "firmware": None, "status": status,
            "status_text": (f"Windows has no driver for this {what}{problem}" if needs
                            else f"{what}: driver installed, camera software missing"),
            "identity": "strong", "production": False, "unproven": False, "capabilities": [],
            "notes": [], "actions": ["install-help"], "install": help_, "also_seen_by": [], "known": False,
            "present": True, "bindings": []}


def _merge(found: dict[str, list[CameraInfo] | None]) -> list[tuple[CameraInfo, list[str]]]:
    rank = {d: i for i, d in enumerate(PRIORITY)}
    infos = [i for cams in found.values() if cams for i in cams]
    infos.sort(key=lambda i: rank.get(i.identity.driver_id, len(rank)))
    by_serial: dict[str, tuple[CameraInfo, list[str]]] = {}
    for info in infos:
        hit = by_serial.get(info.identity.serial)
        if hit is None:
            by_serial[info.identity.serial] = (info, [])
        elif info.identity.driver_id != hit[0].identity.driver_id:
            hit[1].append(info.identity.driver_id)
    return list(by_serial.values())


def find(fleet: Any, station: str, *, options: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run every scan in parallel and build the cards (see the module docstring)."""
    opts = dict(getattr(fleet, "find_options", None) or {}, **(options or {}))
    t0 = time.monotonic()
    registry = fleet._registry
    results: dict[str, Any] = {"drivers": None, "gige": [], "onvif": [], "usb": [], "producers": []}
    errors: dict[str, str] = {}

    def run(name: str, fn: Any) -> None:
        try:
            results[name] = fn()
        except Exception as exc:  # noqa: BLE001 - one failing scan must not hide the others
            errors[name] = f"{type(exc).__name__}: {exc}"

    def gige_scan() -> list[dict[str, Any]]:
        devices = gige_adapter.scan(GIGE_SCAN_S)
        macs = {d.get("mac") for d in devices}
        if not isinstance(registry.driver("gige"), GigEVisionDriver):
            for ip in load_gige_ips(fleet._data_dir):
                dev = gige_adapter.scan_ip(ip, GIGE_SCAN_S)
                if dev and dev.get("mac") not in macs:
                    macs.add(dev.get("mac"))
                    devices.append(dev)
        return devices

    def onvif_scan() -> list[onvif.OnvifDevice]:
        if opts.get("onvif") is False:
            return []
        target = opts.get("onvif_target")
        if target:
            return onvif.probe(ONVIF_PROBE_S, target=tuple(target), interfaces=["127.0.0.1"])
        return onvif.probe(ONVIF_PROBE_S)

    def producers() -> list[dict[str, Any]]:
        from ..acquisition.gentl import producer_report
        return producer_report()

    jobs = {"drivers": lambda: registry.discover_each(None, limit_s=FIND_LIMIT_S), "gige": gige_scan,
            "onvif": onvif_scan, "usb": (lambda: [] if opts.get("usb") is False else usbscan.scan_usb()),
            "producers": producers}
    threads = [threading.Thread(target=run, args=(n, f), name=f"clcv-find-{n}", daemon=True) for n, f in jobs.items()]
    for t in threads:
        t.start()
    for t in threads:
        t.join(max(0.0, t0 + OVERALL_S - time.monotonic()))
    late = [t.name.removeprefix("clcv-find-") for t in threads if t.is_alive()]

    found: dict[str, list[CameraInfo] | None] = dict(results["drivers"] or {})
    reports0 = {r.driver_id: r for r in registry.reports()}
    for driver_id, cams in found.items():
        if cams is not None:
            fleet._seen_driver(driver_id, cams)
        elif callable(getattr(fleet, "_failed_look", None)):
            # the driver's look failed or ran out of time: its cameras stay as they were, and the page says so
            fleet._failed_look(driver_id, getattr(reports0.get(driver_id), "error", "") or "no answer in time")
    labels = {i.driver_id: i.label for i in registry.infos()}
    bound = _bindings(fleet)
    gige_devices = [d for d in (results["gige"] or []) if isinstance(d, dict)]
    gige_raw = {}
    for dev in gige_devices:
        if dev.get("serial"):
            gige_raw[str(dev["serial"])] = dev
        if dev.get("mac"):
            gige_raw[str(dev["mac"]).lower()] = dev
    cards: list[dict[str, Any]] = []
    seen_serials: set[str] = set()
    seen_macs: set[str] = set()
    seen_hosts: set[str] = set()
    for info, also in _merge(found):
        card = camera_card(fleet, info, station, bound, labels, also=also, gige_raw=gige_raw)
        cards.append(card)
        seen_serials.add(info.identity.serial)
        if info.identity.mac:
            seen_macs.add(info.identity.mac.lower())
        if info.identity.ip:
            seen_hosts.add(info.identity.ip)
    if opts.get("usb_busy_probe") is not False:
        _mark_held_cards(fleet, cards)
    gige_ok, gige_reason = gige_adapter.available()
    for dev in gige_devices:
        if str(dev.get("serial") or "") in seen_serials or str(dev.get("mac") or "").lower() in seen_macs:
            continue
        cards.append(_gige_card(dev, gige_ok, gige_reason))
    for dev in results["onvif"] or []:
        if dev.ip in seen_hosts:
            continue
        cards.append(_onvif_card(dev))
    for dev in results["usb"] or []:
        if dev.get("usb_serial") and dev["usb_serial"] in seen_serials:
            continue
        if not dev.get("needs_driver") and not dev.get("u3v"):
            continue                                    # a maker's non-camera USB device with a driver: not ours
        cards.append(_usb_card(dev))
    cards.sort(key=lambda c: (_ORDER.get(c["status"], 9), c["kind"], str(c.get("model") or "")))
    reports = {r.driver_id: r for r in registry.reports()}
    drivers = []
    for driver_id in found:
        r = reports.get(driver_id)
        drivers.append({"driver_id": driver_id, "label": labels.get(driver_id, driver_id),
                        "ok": found[driver_id] is not None, "count": len(found[driver_id] or []),
                        "seconds": round(r.seconds, 2) if r else None, "error": (r.error if r else "") or ""})
    usable = [p for p in results["producers"] or [] if p.get("usable")]
    return {"station": station, "took_ms": round((time.monotonic() - t0) * 1000.0), "cards": cards,
            "drivers": drivers, "late": late, "errors": errors, "producers": results["producers"] or [],
            "looks": fleet.look_notes() if callable(getattr(fleet, "look_notes", None)) else [],
            "gige": {"available": gige_ok, "reason": gige_reason, "answered": len(gige_devices),
                     "interfaces": [n.describe() for n in netif.ipv4_interfaces()]},
            "summary": {"cameras": len(cards), "ready": sum(c["status"] == "ready" for c in cards),
                        "attention": sum(c["status"] in ("wrong-subnet", "needs-driver", "needs-software",
                                                          "needs-login", "offline") for c in cards),
                        "producers": len(usable)}}
