"""USB machine-vision cameras that Windows sees but no camera program can use yet ("needs driver" cards).

Why: a USB3 Vision camera plugged into a PC without its maker's USB driver is invisible to every camera library, so
the Cameras page would simply show nothing. Windows still lists the device (Device Manager: "Other devices", problem
code 28 "drivers not installed"). This module reads that list read-only through SetupAPI (no COM, no PowerShell,
a few milliseconds) and reports USB devices that are USB3 Vision cameras (interface association class EF, subclass
05) or come from a known machine-vision maker, with their driver state, so the page can say in plain steps what to
install. Nothing is installed or changed here.
"""
from __future__ import annotations

import ctypes
import re
import sys
from ctypes import wintypes
from typing import Any

U3V_CLASS = "CLASS_EF&SUBCLASS_05"
"""USB3 Vision interface association: bFunctionClass 0xEF, bFunctionSubClass 0x05 (compatible id USB\\Class_EF&SubClass_05&Prot_00)."""

KNOWN_VIDS: dict[str, str] = {
    "2676": "Basler", "1E10": "Teledyne FLIR (Point Grey)", "1AB2": "Allied Vision", "1409": "IDS Imaging",
    "164C": "Balluff / Matrix Vision", "199E": "The Imaging Source", "20F7": "XIMEA", "2BDF": "Hikrobot",
    "2BA2": "Daheng Imaging",
}
"""Vendor names for the message only; the USB3 Vision class decides whether a device is a camera."""

DRIVER_HELP: dict[str, dict[str, Any]] = {
    "Basler": {"software": "Basler pylon Camera Software Suite (includes the USB3 Vision driver)",
               "url": "https://www.baslerweb.com/en/downloads/software/"},
    "Teledyne FLIR (Point Grey)": {"software": "Teledyne Spinnaker SDK (USB3 driver + GenTL producer)",
                                   "url": "https://www.teledynevisionsolutions.com/products/spinnaker-sdk/"},
    "Allied Vision": {"software": "Allied Vision Vimba X (USB driver + GenTL producer)",
                      "url": "https://www.alliedvision.com/en/products/software/vimba-x-sdk/"},
    "IDS Imaging": {"software": "IDS peak (USB3 Vision driver + GenTL producer)",
                    "url": "https://en.ids-imaging.com/ids-peak.html"},
    "Balluff / Matrix Vision": {"software": "Balluff Impact Acquire (USB3 Vision driver + GenTL producer)",
                                "url": "https://www.balluff.com (search: Impact Acquire)"},
    "The Imaging Source": {"software": "The Imaging Source IC Imaging Control / GenTL producer",
                           "url": "https://www.theimagingsource.com/support/download/"},
    "XIMEA": {"software": "XIMEA Windows Software Package", "url": "https://www.ximea.com/support/wiki/apis/"},
    "Hikrobot": {"software": "Hikrobot MVS (USB3 Vision driver + GenTL producer)",
                 "url": "https://www.hikrobotics.com/en/machinevision/service/download"},
    "Daheng Imaging": {"software": "Daheng Galaxy SDK (USB3 Vision driver + GenTL producer)",
                       "url": "https://www.daheng-imaging.com (Download centre)"},
}
GENERIC_HELP = {"software": "the camera maker's camera software (it contains the USB3 Vision driver and a GenTL "
                            "producer)", "url": "the maker's download page"}

_ID_RE = re.compile(r"VID_([0-9A-F]{4})&PID_([0-9A-F]{4})", re.I)


def help_for(vendor: str | None, *, needs_driver: bool) -> dict[str, Any]:
    """Plain steps for a camera that needs software (shown on its card)."""
    h = DRIVER_HELP.get(vendor or "", GENERIC_HELP)
    steps = [f"Install {h['software']} on this PC. The installer needs a Windows administrator.",
             "During setup choose the USB3 Vision (USB) driver; the GigE parts are not needed for this camera.",
             "Unplug the camera, wait 5 seconds and plug it into a blue USB 3 port directly on the PC (no hub).",
             "Press Find cameras again: the card should say Ready."]
    if not needs_driver:
        steps = ["Windows has a driver for this camera, but no camera program here can open it yet.",
                 f"Install {h['software']} (it provides the GenTL producer this app uses), or check that "
                 "GENICAM_GENTL64_PATH lists its .cti file.", "Restart this app's station service, then press Find "
                 "cameras."]
    return {"title": ("Install the camera driver" if needs_driver else "Install the camera software"),
            "steps": steps, "software": h["software"], "link": h["url"],
            "note": "Download only from the maker's own site; the address may have moved."}


def classify(hardware_ids: list[str], compatible_ids: list[str]) -> dict[str, Any]:
    ids = " ".join(hardware_ids + compatible_ids).upper()
    m = _ID_RE.search(ids)
    vid, pid = (m.group(1), m.group(2)) if m else ("", "")
    return {"vid": vid, "pid": pid, "vendor": KNOWN_VIDS.get(vid, ""), "u3v": U3V_CLASS in ids}


def scan_usb(rows: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Machine-vision USB devices present now: [{name, instance_id, vid, pid, vendor, u3v, usb_serial, service,
    problem, needs_driver}]. rows: injected SetupAPI rows (tests)."""
    raw = rows if rows is not None else _setupapi_rows()
    out: dict[str, dict[str, Any]] = {}
    for r in raw:
        c = classify(list(r.get("hardware_ids") or []), list(r.get("compatible_ids") or []))
        if not (c["u3v"] or c["vendor"]):
            continue
        inst = str(r.get("instance_id") or "")
        parent = re.sub(r"&MI_[0-9A-F]{2}", "", inst.split("\\")[1] if "\\" in inst else inst, flags=re.I)
        usb_serial = inst.rsplit("\\", 1)[-1] if "&MI_" not in inst.upper() and "\\" in inst else ""
        key = f"{c['vid']}:{c['pid']}:{usb_serial or inst}"
        problem = int(r.get("problem") or 0)
        service = str(r.get("service") or "")
        item = out.get(f"{c['vid']}:{c['pid']}:{parent}") or out.get(key)
        entry = {"name": r.get("name") or r.get("description") or "USB camera", "instance_id": inst, **c,
                 "usb_serial": usb_serial, "service": service, "problem": problem,
                 "needs_driver": problem != 0 or not service}
        if item is None:
            out[key] = entry
        else:                                   # the composite parent and its camera interface: one entry
            item["u3v"] = item["u3v"] or c["u3v"]
            item["needs_driver"] = item["needs_driver"] or entry["needs_driver"]
            item["problem"] = item["problem"] or problem
            item["usb_serial"] = item["usb_serial"] or usb_serial
    return list(out.values())


# ---------------------------------------------------------------------- SetupAPI (Windows only)
DIGCF_PRESENT = 0x2
DIGCF_ALLCLASSES = 0x4
SPDRP_DEVICEDESC, SPDRP_HARDWAREID, SPDRP_COMPATIBLEIDS, SPDRP_SERVICE, SPDRP_FRIENDLYNAME = 0, 1, 2, 4, 0x0C
DN_HAS_PROBLEM = 0x400


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8)]


class _DEVINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("ClassGuid", _GUID), ("DevInst", wintypes.DWORD),
                ("Reserved", ctypes.c_void_p)]


def _setupapi_rows() -> list[dict[str, Any]]:
    if sys.platform != "win32":
        return []
    setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
    cfgmgr = ctypes.WinDLL("cfgmgr32")
    setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
    setupapi.SetupDiGetClassDevsW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, wintypes.HWND, wintypes.DWORD]
    setupapi.SetupDiEnumDeviceInfo.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DEVINFO)]
    setupapi.SetupDiGetDeviceRegistryPropertyW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_DEVINFO), wintypes.DWORD,
                                                          ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
                                                          wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    setupapi.SetupDiGetDeviceInstanceIdW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_DEVINFO), ctypes.c_wchar_p,
                                                    wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
    cfgmgr.CM_Get_DevNode_Status.argtypes = [ctypes.POINTER(wintypes.ULONG), ctypes.POINTER(wintypes.ULONG),
                                             wintypes.DWORD, wintypes.ULONG]
    handle = setupapi.SetupDiGetClassDevsW(None, "USB", None, DIGCF_PRESENT | DIGCF_ALLCLASSES)
    if not handle or handle == ctypes.c_void_p(-1).value:
        return []
    rows: list[dict[str, Any]] = []
    try:
        index = 0
        while True:
            info = _DEVINFO()
            info.cbSize = ctypes.sizeof(_DEVINFO)
            if not setupapi.SetupDiEnumDeviceInfo(handle, index, ctypes.byref(info)):
                break
            index += 1

            def prop(code: int, info: _DEVINFO = info) -> list[str]:
                buf = ctypes.create_unicode_buffer(4096)
                kind, need = wintypes.DWORD(0), wintypes.DWORD(0)
                if not setupapi.SetupDiGetDeviceRegistryPropertyW(handle, ctypes.byref(info), code, ctypes.byref(kind),
                                                                  buf, ctypes.sizeof(buf), ctypes.byref(need)):
                    return []
                raw = ctypes.wstring_at(ctypes.addressof(buf), ctypes.sizeof(buf) // 2)
                return [s for s in raw.split("\x00") if s][: 16 if kind.value == 7 else 1]

            idbuf = ctypes.create_unicode_buffer(512)
            setupapi.SetupDiGetDeviceInstanceIdW(handle, ctypes.byref(info), idbuf, 512, None)
            status, problem = wintypes.ULONG(0), wintypes.ULONG(0)
            ok = cfgmgr.CM_Get_DevNode_Status(ctypes.byref(status), ctypes.byref(problem), info.DevInst, 0) == 0
            desc = prop(SPDRP_FRIENDLYNAME) or prop(SPDRP_DEVICEDESC)
            rows.append({"instance_id": idbuf.value, "name": desc[0] if desc else "",
                         "hardware_ids": prop(SPDRP_HARDWAREID), "compatible_ids": prop(SPDRP_COMPATIBLEIDS),
                         "service": (prop(SPDRP_SERVICE) or [""])[0],
                         "problem": int(problem.value) if ok and status.value & DN_HAS_PROBLEM else 0})
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(handle)
    return rows
