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


def _control_values(filt: Any) -> dict[str, dict[str, Any]]:
    proc_iface, cam_iface = _interfaces()
    out: dict[str, dict[str, Any]] = {}
    for iface, table, group in ((proc_iface, VIDEO_PROC_AMP, "image"), (cam_iface, CAMERA_CONTROL, "camera")):
        try:
            ctl = filt.QueryInterface(iface)
        except Exception:  # noqa: BLE001 - interface not implemented by this driver
            continue
        for name, prop in table.items():
            try:
                lo, hi, step, default, caps = ctl.GetRange(prop)
            except Exception:  # noqa: BLE001 - control not supported
                continue
            try:
                value, flags = ctl.Get(prop)
            except Exception:  # noqa: BLE001
                value, flags = default, 0
            entry = {"group": group, "min": int(lo), "max": int(hi), "step": int(step) or 1, "default": int(default),
                     "auto_capable": bool(caps & FLAG_AUTO), "manual_capable": bool(caps & FLAG_MANUAL),
                     "value": int(value), "auto": bool(flags & FLAG_AUTO)}
            if name == "ExposureTime":     # DirectShow exposure is log2(seconds): -6 = 1/64 s
                entry["unit"] = "log2 s"
                entry["value_us"] = round(math.pow(2.0, int(value)) * 1e6, 1)
            out[name] = entry
    return out


def list_devices(*, modes: bool = True, controls: bool = False) -> list[dict[str, Any]]:
    """Every DirectShow video input in OpenCV index order: {index, name, path, vid, pid, vendor[, modes][, controls]}."""
    if not available():
        return []
    com_init()
    devices: list[dict[str, Any]] = []
    for index, moniker in enumerate(_monikers()):
        try:
            name, path = _read_bag(moniker)
        except Exception as exc:  # noqa: BLE001
            log.warning("DirectShow device %d: property bag unreadable: %s", index, exc)
            name, path = None, None
        vid, pid = parse_usb_ids(path)
        dev: dict[str, Any] = {"index": index, "name": name or f"Camera {index}", "path": path or f"dshow-index-{index}",
                               "vid": vid, "pid": pid, "vendor": vendor_name(vid)}
        if modes or controls:
            try:
                filt = _bind_filter(moniker)
                if modes:
                    dev["modes"] = _modes(filt)
                if controls:
                    dev["controls"] = _control_values(filt)
            except Exception as exc:  # noqa: BLE001 - name and path are still useful
                dev["error"] = f"{type(exc).__name__}: {exc}"
        devices.append(dev)
    return devices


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


def get_controls(path: str) -> dict[str, dict[str, Any]]:
    found = _find(path)
    if not found:
        return {}
    return _control_values(_bind_filter(found[1]))


def set_controls(path: str, values: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Write controls by feature name; returns the controls read back afterwards.

    values: {"Brightness": 40, "ExposureTime": 15625 (microseconds), "ExposureAuto": "Off"|"Continuous",
    "Focus": 120, "FocusAuto": "Off", "WhiteBalanceTemperature": 4600, "BalanceWhiteAuto": "Continuous", ...}.
    A manual value always switches its control to manual; an auto feature set to "Continuous" switches it to auto.
    Unknown names are ignored here (the caller reports them as mismatches).
    """
    found = _find(path)
    if not found:
        raise LookupError(f"DirectShow device not found: {path}")
    filt = _bind_filter(found[1])
    proc_iface, cam_iface = _interfaces()
    current = _control_values(filt)
    autos = {v: k for k, v in AUTO_FEATURE.items()}
    order = ["ExposureAuto", "ExposureTime", "BalanceWhiteAuto", "WhiteBalanceTemperature", "GainAuto", "Gain",
             "FocusAuto", "Focus"]
    names = sorted(values, key=lambda n: order.index(n) if n in order else len(order))
    for name in names:
        value = values[name]
        control = autos.get(name, name)
        if control not in current:
            continue
        table, iface = ((VIDEO_PROC_AMP, proc_iface) if control in VIDEO_PROC_AMP else (CAMERA_CONTROL, cam_iface))
        ctl = filt.QueryInterface(iface)
        info = current[control]
        if name in autos:                       # ExposureAuto / BalanceWhiteAuto / FocusAuto / GainAuto
            auto = str(value) == "Continuous"
            if auto and not info["auto_capable"]:
                continue
            ctl.Set(table[control], int(info["value"]), FLAG_AUTO if auto else FLAG_MANUAL)
        else:
            raw = float(value)
            if control == "ExposureTime":
                raw = round(math.log2(max(raw, 1.0) / 1e6))
            raw = int(round(min(max(raw, info["min"]), info["max"])))
            ctl.Set(table[control], raw, FLAG_MANUAL)
        current = _control_values(filt)
    return current


def features_from_controls(controls: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Controls read back -> SFNC-style feature values (what a program stores as its camera settings)."""
    out: dict[str, Any] = {}
    for name, c in controls.items():
        out[name] = c.get("value_us", c["value"]) if name == "ExposureTime" else c["value"]
        auto_name = AUTO_FEATURE.get(name)
        if auto_name and c.get("auto_capable"):
            out[auto_name] = "Continuous" if c.get("auto") else "Off"
    return out
