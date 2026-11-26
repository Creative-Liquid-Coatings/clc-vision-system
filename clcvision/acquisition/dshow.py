"""DirectShow (Windows) device enumeration, video modes and camera controls through comtypes.

Why: OpenCV opens USB cameras by index only. It cannot name them, cannot tell which index is which physical
camera, cannot list the modes a camera offers, and gives no ranges or auto/manual flags for its controls, so a
settings page would have to guess. DirectShow has all of it: the system device enumerator gives the friendly name
and the device path (stable per USB port), IAMStreamConfig lists every mode, and IAMVideoProcAmp /
IAMCameraControl give the range, step, default, auto capability and current value of each control.

Everything here is best effort and fail-safe: a camera whose filter cannot be bound still appears with its name
and path; a control the driver does not implement is simply absent. Every call initialises COM for the calling
thread (FastAPI worker threads are not COM threads). Reading modes and controls works while another program is
streaming from the camera; only opening the stream is exclusive.
"""
from __future__ import annotations

import ctypes
import logging
import math
import re
import threading
import time
from collections.abc import Callable
from ctypes import POINTER, c_long
from typing import Any

log = logging.getLogger(__name__)

VIDEO_PROC_AMP: dict[str, int] = {"Brightness": 0, "Contrast": 1, "Hue": 2, "Saturation": 3, "Sharpness": 4,
                                  "Gamma": 5, "WhiteBalanceTemperature": 7, "BacklightCompensation": 8, "Gain": 9}
CAMERA_CONTROL: dict[str, int] = {"Pan": 0, "Tilt": 1, "Roll": 2, "Zoom": 3, "ExposureTime": 4, "Iris": 5,
                                  "Focus": 6}
AUTO_FEATURE: dict[str, str] = {"ExposureTime": "ExposureAuto", "WhiteBalanceTemperature": "BalanceWhiteAuto",
                                "Focus": "FocusAuto", "Gain": "GainAuto"}
"""Control -> the SFNC-style auto feature that switches it ("Continuous" / "Off")."""
FLAG_AUTO, FLAG_MANUAL = 1, 2
_FORMAT_VI = "{05589F80-C356-11CE-BF01-00AA0055595A}"
_FORMAT_VI2 = "{F72A76A0-EB0A-11D0-ACE4-0000C0CC16BA}"
_VID_NAMES = {"32E4": "ELP (Ailipu)", "0C45": "Sonix", "046D": "Logitech", "045E": "Microsoft", "1BCF": "Sunplus",
              "0BDA": "Realtek", "05A3": "ARC", "1E4E": "Cubeternet", "2BDF": "HP", "04F2": "Chicony",
              "174F": "Syntek", "18EC": "Arkmicro", "1415": "Nam Tai (PS Eye)", "2560": "e-con Systems",
              "0AC8": "Vimicro", "2E7E": "ValueHD", "1D6B": "Linux Foundation", "05AC": "Apple", "0458": "KYE"}

_tls = threading.local()
_iface_cache: dict[str, Any] = {}
_lock = threading.Lock()


def available() -> bool:
    try:
        import comtypes  # noqa: F401
        import pygrabber.dshow_graph  # noqa: F401
        return True
    except Exception:  # noqa: BLE001 - no comtypes/pygrabber or not Windows
        return False


def com_init() -> None:
    """Initialise COM for this thread once (multithreaded apartment); harmless if already initialised."""
    if getattr(_tls, "ready", False):
        return
    import comtypes
    try:
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
    except OSError:
        pass        # already initialised in another apartment mode: COM is usable either way
    _tls.ready = True


def _interfaces() -> tuple[Any, Any]:
    with _lock:
        if "proc" in _iface_cache:
            return _iface_cache["proc"], _iface_cache["cam"]
        from comtypes import COMMETHOD, GUID, HRESULT, IUnknown

        def methods() -> list[Any]:
            return [
                COMMETHOD([], HRESULT, "GetRange", (["in"], c_long, "Property"), (["out"], POINTER(c_long), "pMin"),
                          (["out"], POINTER(c_long), "pMax"), (["out"], POINTER(c_long), "pSteppingDelta"),
                          (["out"], POINTER(c_long), "pDefault"), (["out"], POINTER(c_long), "pCapsFlags")),
                COMMETHOD([], HRESULT, "Set", (["in"], c_long, "Property"), (["in"], c_long, "lValue"),
                          (["in"], c_long, "Flags")),
                COMMETHOD([], HRESULT, "Get", (["in"], c_long, "Property"), (["out"], POINTER(c_long), "lValue"),
                          (["out"], POINTER(c_long), "Flags")),
            ]

        class IAMVideoProcAmp(IUnknown):
            _iid_ = GUID("{C6E13360-30AC-11d0-A18C-00A0C9118956}")
            _methods_ = methods()

        class IAMCameraControl(IUnknown):
            _iid_ = GUID("{C6E13370-30AC-11d0-A18C-00A0C9118956}")
            _methods_ = methods()

        _iface_cache["proc"], _iface_cache["cam"] = IAMVideoProcAmp, IAMCameraControl
        return IAMVideoProcAmp, IAMCameraControl


def _monikers() -> list[Any]:
    from comtypes import GUID, client
    from pygrabber.dshow_graph import ICreateDevEnum
    from pygrabber.dshow_ids import DeviceCategories, clsids
    enum = client.CreateObject(clsids.CLSID_SystemDeviceEnum, interface=ICreateDevEnum)
    fe = enum.CreateClassEnumerator(GUID(DeviceCategories.VideoInputDevice), dwFlags=0)
    if fe is None:
        return []
    out: list[Any] = []
    try:
        moniker, count = fe.Next(1)
    except (ValueError, OSError):
        return out
    while count > 0:
        out.append(moniker)
        moniker, count = fe.Next(1)
    return out


def _read_bag(moniker: Any) -> tuple[str | None, str | None]:
    from comtypes.persist import IPropertyBag
    bag = moniker.BindToStorage(0, 0, IPropertyBag._iid_).QueryInterface(IPropertyBag)

    def read(key: str) -> str | None:
        try:
            value = bag.Read(key, pErrorLog=None)
            return str(value) if value is not None else None
        except Exception:  # noqa: BLE001 - optional property
            return None
    return read("FriendlyName"), read("DevicePath")


def _bind_filter(moniker: Any) -> Any:
    from pygrabber.dshow_core import qedit
    return moniker.BindToObject(0, 0, qedit.IBaseFilter._iid_).QueryInterface(qedit.IBaseFilter)


def parse_usb_ids(path: str | None) -> tuple[str | None, str | None]:
    m = re.search(r"vid_([0-9a-f]{4}).*?pid_([0-9a-f]{4})", path or "", re.I)
    return (m.group(1).upper(), m.group(2).upper()) if m else (None, None)


def vendor_name(vid: str | None) -> str:
    if not vid:
        return "USB camera"
    return _VID_NAMES.get(vid.upper(), f"USB vendor {vid.upper()}")


def _modes(filt: Any) -> list[dict[str, Any]]:
    from comtypes import GUID
    from pygrabber.dshow_core import IAMStreamConfig
    enum = filt.EnumPins()
    pin, count = enum.Next(1)
    out_pin = None
    while count > 0:
        if pin.QueryDirection() == 1:
            out_pin = pin
            break
        pin, count = enum.Next(1)
    if out_pin is None:
        return []
    sc = out_pin.QueryInterface(IAMStreamConfig)
    n, _ = sc.GetNumberOfCapabilities()
    seen: dict[tuple[str, int, int], float] = {}
    for i in range(n):
        mt, cap = sc.GetStreamCaps(i)
        ft = str(mt.contents.formattype).upper()
        offset = 48 if ft == _FORMAT_VI else (72 if ft == _FORMAT_VI2 else None)
        if offset is None or not mt.contents.pbFormat:
            continue
        raw = ctypes.string_at(mt.contents.pbFormat, mt.contents.cbFormat)
        if len(raw) < offset + 20:
            continue
        w = int.from_bytes(raw[offset + 4:offset + 8], "little", signed=True)
        h = abs(int.from_bytes(raw[offset + 8:offset + 12], "little", signed=True))
        code = raw[offset + 16:offset + 20]
        fourcc = code.decode("latin1") if code.isalnum() else ("RGB" if code == b"\0\0\0\0" else code.hex())
        fps = round(1e7 / cap.MinFrameInterval, 1) if cap.MinFrameInterval else 0.0
        key = (fourcc, w, h)
        seen[key] = max(fps, seen.get(key, 0.0))
    modes = [{"pixel_format": k[0], "width": k[1], "height": k[2], "fps": v} for k, v in seen.items()]
    modes.sort(key=lambda m: (-m["width"] * m["height"], m["pixel_format"] != "MJPG", -m["fps"]))
    return modes


def _entry(group: str, name: str, lo: int, hi: int, step: int, default: int, caps: int, value: int,
           flags: int) -> dict[str, Any]:
    entry = {"group": group, "min": int(lo), "max": int(hi), "step": int(step) or 1, "default": int(default),
             "auto_capable": bool(caps & FLAG_AUTO), "manual_capable": bool(caps & FLAG_MANUAL),
             "value": int(value), "auto": bool(flags & FLAG_AUTO)}
    if name == "ExposureTime":     # DirectShow exposure is log2(seconds): -6 = 1/64 s
        entry["unit"] = "log2 s"
        entry["value_us"] = round(math.pow(2.0, int(value)) * 1e6, 1)
    return entry


def _scan(filt: Any) -> tuple[dict[str, dict[str, Any]], dict[str, Any], dict[str, tuple[Any, ...]], set[str]]:
    """Every control of a freshly bound filter: (values, {group: control interface}, ranges, names whose Get failed).

    values is exactly what the code before lane DSHOW returned on each call (GetRange + Get per control; a control
    whose Get fails reports its default value, not auto). ranges keeps (group, property id, min, max, step, default,
    caps) per supported control in this order, so later reads of the same filter need only Get."""
    proc_iface, cam_iface = _interfaces()
    out: dict[str, dict[str, Any]] = {}
    ctls: dict[str, Any] = {}
    ranges: dict[str, tuple[Any, ...]] = {}
    get_failed: set[str] = set()
    for iface, table, group in ((proc_iface, VIDEO_PROC_AMP, "image"), (cam_iface, CAMERA_CONTROL, "camera")):
        try:
            ctl = filt.QueryInterface(iface)
        except Exception:  # noqa: BLE001 - interface not implemented by this driver
            continue
        ctls[group] = ctl
        for name, prop in table.items():
            try:
                lo, hi, step, default, caps = ctl.GetRange(prop)
            except Exception:  # noqa: BLE001 - control not supported
                continue
            try:
                value, flags = ctl.Get(prop)
            except Exception:  # noqa: BLE001
                value, flags = default, 0
                get_failed.add(name)
            ranges[name] = (group, prop, int(lo), int(hi), int(step), int(default), int(caps))
            out[name] = _entry(group, name, lo, hi, step, default, caps, value, flags)
    return out, ctls, ranges, get_failed


def _control_values(filt: Any) -> dict[str, dict[str, Any]]:
    return _scan(filt)[0]


def list_devices(*, modes: bool = True, controls: bool = False, need_modes: Callable[[dict[str, Any]], bool] | None = None,
                 names_out: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Every DirectShow video input in OpenCV index order: {index, name, path, vid, pid, vendor[, modes][, controls]}.

    The names and device paths of all devices are read first (a few ms) and copied into names_out as soon as they are
    known; filters are bound only afterwards, and for modes only for the devices need_modes(dev) accepts (None: all).
    Why (lane CAMFIX, live station 2026-11-26 02:18): binding a filter and reading a camera's 60 modes costs about
    150 ms in a quiet process, but every one of those few hundred COM calls gives the interpreter lock away, and with
    one busy Python thread in the process (the station's frame reader, live view, web workers) the same list took
    2.6-3.0 s, with two 5-8 s. The station's USB look then ran out of time and every USB camera looked unplugged.
    Modes do not change while a camera stays plugged in, so the USB driver reads them once per device."""
    if not available():
        return []
    com_init()
    found: list[tuple[Any, dict[str, Any]]] = []
    for index, moniker in enumerate(_monikers()):
        try:
            name, path = _read_bag(moniker)
        except Exception as exc:  # noqa: BLE001
            log.warning("DirectShow device %d: property bag unreadable: %s", index, exc)
            name, path = None, None
        vid, pid = parse_usb_ids(path)
        dev: dict[str, Any] = {"index": index, "name": name or f"Camera {index}", "path": path or f"dshow-index-{index}",
                               "vid": vid, "pid": pid, "vendor": vendor_name(vid)}
        found.append((moniker, dev))
    if names_out is not None:
        names_out[:] = [dict(dev) for _, dev in found]
    for moniker, dev in found:
        want_modes = modes and (need_modes is None or bool(need_modes(dev)))
        if not want_modes and not controls:
            continue
        try:
            filt = _bind_filter(moniker)
            if want_modes:
                dev["modes"] = _modes(filt)
            if controls:
                dev["controls"] = _control_values(filt)
        except Exception as exc:  # noqa: BLE001 - name and path are still useful
            dev["error"] = f"{type(exc).__name__}: {exc}"
    return [dev for _, dev in found]


def _find(path: str) -> tuple[int, Any] | None:
    com_init()
    want = (path or "").lower()
    for index, moniker in enumerate(_monikers()):
        try:
            _, p = _read_bag(moniker)
        except Exception:  # noqa: BLE001
            continue
        if (p or f"dshow-index-{index}").lower() == want:
            return index, moniker
    return None


def device_index(path: str) -> int | None:
    found = _find(path)
    return found[0] if found else None


# ---------------------------------------------------------------------------------------------- open devices
# Lane DSHOW (2026-11-25). Binding a camera's moniker to its filter costs 55-80 ms (the kernel-streaming proxy opens
# the device); enumerating the devices costs ~2 ms and each Get ~0.2 ms. The station reads the PTZ camera's zoom and
# focus many times per aimed shot, and every read used to bind a new filter. Now the bound filter and its two
# control interfaces are kept per device path and reused:
# - every call still enumerates the devices first (~2 ms), so a camera that is gone is reported exactly as before
#   (get_controls -> {}, set_controls -> LookupError) and a cached filter is dropped at once;
# - the ranges (min/max/step/default/caps) of a device never change, so a cached read issues only Get per control;
# - a cached filter that stops answering (re-plugged into the same port, driver reset) is dropped and the call is
#   repeated on a freshly bound filter, i.e. the old code path; a control whose Get already failed when the filter
#   was bound keeps reporting its default value, as before;
# - writes are the same Set calls with the same values in the same order; the old code re-read every control after
#   each Set only to know the current value of a control whose auto flag is written next - that one control is
#   read just before its write instead, and the full read-back is done once at the end;
# - one lock per device serialises the calls of all threads on it (the fleet's per-camera lock is not held by
#   every caller, e.g. the live view's control reads);
# - UVC handles forget their device when they close or reconnect, and a device unused for IDLE_S is released.
IDLE_S = 60.0


class _Gone(Exception):
    """A cached filter no longer answers: it is dropped and the call is repeated on a freshly bound one."""

    done: int | None = None             # set_controls: writes finished before it (they are not repeated)
    from_set: bool = False              # raised by a failed Set (not by a read)


class _Device:
    def __init__(self, path: str, filt: Any, ctls: dict[str, Any], ranges: dict[str, tuple[Any, ...]],
                 get_failed: set[str]) -> None:
        self.path = path
        self.filt = filt
        self.ctls = ctls
        self.ranges = ranges
        self.get_failed = get_failed
        self.lock = threading.RLock()
        self.used = time.monotonic()

    def read(self) -> dict[str, dict[str, Any]]:
        """Every control's value with only Get calls (raises _Gone when the filter stopped answering)."""
        out: dict[str, dict[str, Any]] = {}
        for name in self.ranges:
            out[name] = self.read_one(name)
        return out

    def read_one(self, name: str) -> dict[str, Any]:
        group, prop, lo, hi, step, default, caps = self.ranges[name]
        try:
            value, flags = self.ctls[group].Get(prop)
        except Exception as exc:
            if name not in self.get_failed:
                raise _Gone(f"{name}: {type(exc).__name__}: {exc}") from exc
            value, flags = default, 0            # as when the filter was bound: this control's Get fails
        return _entry(group, name, lo, hi, step, default, caps, value, flags)

    def answers(self) -> bool:
        """True when the filter still answers a Get (a control that worked when it was bound)."""
        name = next((n for n in self.ranges if n not in self.get_failed), None)
        if name is None:
            return True
        try:
            self.read_one(name)
            return True
        except _Gone:
            return False


_devices: dict[str, _Device] = {}
_devices_lock = threading.Lock()
stats: dict[str, int] = {"binds": 0, "reuses": 0, "stale": 0}
"""Counters (tests, lane reports): filters bound, calls served by a cached filter, cached filters found stale."""


def forget(path: str | None = None) -> None:
    """Release the cached filter of one device path (None: all). The next call binds a new one."""
    with _devices_lock:
        if path is None:
            _devices.clear()
        else:
            _devices.pop((path or "").lower(), None)


def _open(path: str, moniker: Any) -> tuple[_Device, dict[str, dict[str, Any]]]:
    """Bind a filter now (the old per-call path) and cache it; returns it with the values read while binding."""
    filt = _bind_filter(moniker)
    values, ctls, ranges, get_failed = _scan(filt)
    dev = _Device(path, filt, ctls, ranges, get_failed)
    with _devices_lock:
        _devices[(path or "").lower()] = dev
        stats["binds"] += 1
    return dev, values


def _acquire(path: str, stale: _Device | None = None) -> tuple[_Device | None, dict[str, dict[str, Any]] | None]:
    """(device, values) for a device that is connected now: values when it was bound by this call, else None (read
    them from the device). (None, None) when the device is not connected (its cached filter is dropped). stale: a
    cached device that stopped answering - never returned again."""
    found = _find(path)                 # enumeration only: the camera must be there now, as before
    key = (path or "").lower()
    now = time.monotonic()
    with _devices_lock:
        for k in [k for k, d in _devices.items() if now - d.used > IDLE_S and k != key]:
            del _devices[k]
        if found is None:
            _devices.pop(key, None)
            return None, None
        dev = _devices.get(key)
        if dev is not None and dev is not stale:
            dev.used = now
            stats["reuses"] += 1
            return dev, None
    with _bind_lock:                    # one binding at a time: threads arriving together share it
        with _devices_lock:
            dev = _devices.get(key)
            if dev is not None and dev is not stale:
                dev.used = now
                stats["reuses"] += 1
                return dev, None
        return _open(path, found[1])


_bind_lock = threading.Lock()


_before: dict[str, dict[str, dict[str, Any]]] = {}


def pop_before(path: str) -> dict[str, dict[str, Any]] | None:
    """The controls as they were just before the last set_controls on this device path (once; None: no write since
    the last call). Read by set_controls anyway before it writes, so it costs no camera call (lane PIN2: the UVC
    handle tells from it whether a write changed the picture, and from which values)."""
    with _devices_lock:
        return _before.pop((path or "").lower(), None)


def _stale(dev: _Device) -> None:
    with _devices_lock:
        stats["stale"] += 1
        if _devices.get(dev.path.lower()) is dev:
            del _devices[dev.path.lower()]


def get_controls(path: str) -> dict[str, dict[str, Any]]:
    stale: _Device | None = None
    for _ in range(3):
        dev, values = _acquire(path, stale)
        if dev is None:
            return {}
        if values is not None:
            return values
        with dev.lock:
            try:
                return dev.read()
            except _Gone as exc:
                log.info("DirectShow device %s: cached filter stale (%s); binding it again", path, exc)
                _stale(dev)
                stale = dev
    return {}


def set_controls(path: str, values: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Write controls by feature name; returns the controls read back afterwards.

    values: {"Brightness": 40, "ExposureTime": 15625 (microseconds), "ExposureAuto": "Off"|"Continuous",
    "Focus": 120, "FocusAuto": "Off", "WhiteBalanceTemperature": 4600, "BalanceWhiteAuto": "Continuous", ...}.
    A manual value always switches its control to manual; an auto feature set to "Continuous" switches it to auto.
    Unknown names are ignored here (the caller reports them as mismatches).
    """
    dev, current = _acquire(path)
    if dev is None:
        raise LookupError(f"DirectShow device not found: {path}")
    autos = {v: k for k, v in AUTO_FEATURE.items()}
    order = ["ExposureAuto", "ExposureTime", "BalanceWhiteAuto", "WhiteBalanceTemperature", "GainAuto", "Gain",
             "FocusAuto", "Focus"]
    names = sorted(values, key=lambda n: order.index(n) if n in order else len(order))
    done = 0                                     # writes finished (on a filter that answered)
    for attempt in (0, 1):
        try:
            return _write(dev, current, names, values, autos, done)
        except _Gone as exc:
            # the cached filter went stale between calls (re-plugged, driver reset): what the old code did - find
            # the device and bind it again - then the writes not done yet go to the new filter
            _stale(dev)
            cause = exc.__cause__ if isinstance(exc.__cause__, Exception) else exc
            done = exc.done if exc.done is not None else done
            if attempt:
                raise cause from None
            log.info("DirectShow device %s: cached filter stale (%s); binding it again", path, exc)
            dev, current = _acquire(path, stale=dev)
            if dev is None:
                if exc.from_set:
                    raise cause from None        # a write failed and the camera is gone: that write's error
                raise LookupError(f"DirectShow device not found: {path}") from None
    raise AssertionError("unreachable")


def _write(dev: _Device, current: dict[str, dict[str, Any]] | None, names: list[str], values: dict[str, Any],
           autos: dict[str, str], start: int) -> dict[str, dict[str, Any]]:
    """set_controls' writes from names[start] on, under the device lock. _Gone carries .done (writes finished)."""
    with dev.lock:
        if current is None:
            current = dev.read()
        if start == 0:                              # lane PIN2: the state before this write (pop_before)
            with _devices_lock:
                _before[dev.path.lower()] = {k: dict(v) for k, v in current.items()}
        written = False
        i = start
        try:
            while i < len(names):
                name = names[i]
                value = values[name]
                control = autos.get(name, name)
                if control not in current:
                    i += 1
                    continue
                group, prop = dev.ranges[control][0], dev.ranges[control][1]
                ctl = dev.ctls[group]
                if name in autos:                   # ExposureAuto / BalanceWhiteAuto / FocusAuto / GainAuto
                    auto = str(value) == "Continuous"
                    if auto and not current[control]["auto_capable"]:
                        i += 1
                        continue
                    if written:                     # its value now (the old code re-read every control here)
                        current[control] = dev.read_one(control)
                    _set(dev, ctl, prop, int(current[control]["value"]), FLAG_AUTO if auto else FLAG_MANUAL)
                else:
                    info = current[control]
                    raw = float(value)
                    if control == "ExposureTime":
                        raw = round(math.log2(max(raw, 1.0) / 1e6))
                    raw = int(round(min(max(raw, info["min"]), info["max"])))
                    _set(dev, ctl, prop, raw, FLAG_MANUAL)
                written = True
                i += 1
            return dev.read() if written else current
        except _Gone as exc:
            exc.done = i
            raise


def _set(dev: _Device, ctl: Any, prop: int, value: int, flags: int) -> None:
    """One Set; a failure on a filter that no longer answers becomes _Gone (bind again), any other is raised."""
    try:
        ctl.Set(prop, value, flags)
    except Exception as exc:
        if dev.answers():
            raise                                # the camera is there and refused this value: as before
        gone = _Gone(f"Set: {type(exc).__name__}: {exc}")
        gone.from_set = True
        raise gone from exc


def features_from_controls(controls: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Controls read back -> SFNC-style feature values (what a program stores as its camera settings)."""
    out: dict[str, Any] = {}
    for name, c in controls.items():
        out[name] = c.get("value_us", c["value"]) if name == "ExposureTime" else c["value"]
        auto_name = AUTO_FEATURE.get(name)
        if auto_name and c.get("auto_capable"):
            out[auto_name] = "Continuous" if c.get("auto") else "Off"
    return out
