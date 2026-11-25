"""VISCA pan/tilt/zoom/focus over a serial port, behind the same PtzControl backend (2026-11-25, lane PTZ).

The ValueHD "HD Camera" (USB 2E7E:085C) also exposes a USB serial interface (MI_03; COM6 on CLC03-IT017) that speaks
Sony VISCA at 9600 8N1; the original app (Neo) drove pan/tilt/zoom/focus that way (engineering/session-tools/
ptz_tool.py). The station drives the same camera through DirectShow camera controls (acquisition/dshow.py) and keeps
doing so by default; ViscaBackend is the optional alternative (finer pan/tilt units: about 0.066 deg instead of 1 deg,
speeds, focus position inquiry). Frames still come from the video stream: the backend gets a grab() callable.

Commands (address 1, x = 0x81):
    absolute pan/tilt  81 01 06 02 VV WW 0p 0p 0p 0p 0t 0t 0t 0t FF   (VV pan speed 1-24, WW tilt speed 1-20; signed 16 bit)
    zoom direct        81 01 04 47 0p 0q 0r 0s FF
    focus direct       81 01 04 48 0p 0q 0r 0s FF        focus auto / manual  81 01 04 38 02|03 FF
    home               81 01 06 04 FF
    inquiries          pan/tilt 81 09 06 12 FF -> 90 50 + 8 nibbles FF; zoom 81 09 04 47 FF, focus 81 09 04 48 FF
                       -> 90 50 + 4 nibbles FF; focus mode 81 09 04 38 FF -> 90 50 02|03 FF
    replies            ACK 90 4z FF, completion 90 5z FF, error 90 6z ee FF (02 syntax, 03 buffer full, 04 cancelled,
                       05 no socket, 41 not executable)

The port is injectable: anything with write(bytes), read(n) -> bytes (returns b"" on timeout) and optionally
reset_input_buffer(). WinSerial below is a small ctypes serial port for Windows (no pyserial in the venv); tests use a
fake port. Nothing here opens a port by itself: the PTZ service uses VISCA only for cameras listed in
data_dir/ptz/visca.json, e.g. {"<camera serial>": {"port": "COM6", "baud": 9600}}.
The pan/tilt/zoom/focus LIMITS are not reported by VISCA; the defaults below are from the original app's route values
and the DirectShow ranges (pan +-170 deg, tilt +-90 deg) and can be overridden per camera in visca.json ("ranges").
"""
from __future__ import annotations

import ctypes
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

from ..acquisition.base import Frame
from .control import GRAB_TIMEOUT_MS, PtzError

PAN_DEG_PER_UNIT = 2.045 / 30.9          # original app: 2.045 px per pan unit at zoom 0, 1920 px; 30.9 px/deg
TILT_DEG_PER_UNIT = 1.971 / 29.0
DEFAULT_RANGES: dict[str, dict[str, float]] = {
    "pan": {"min": -2560, "max": 2560, "step": 1, "default": -45},      # about +-170 deg
    "tilt": {"min": -1320, "max": 1320, "step": 1, "default": -110},    # about +-90 deg
    "zoom": {"min": 0, "max": 16384, "step": 1, "default": 0},
    "focus": {"min": 0, "max": 16384, "step": 1, "default": 1000},
}
ERRORS = {0x02: "syntax error", 0x03: "command buffer full", 0x04: "command cancelled", 0x05: "no socket",
          0x41: "command not executable now"}


def nibbles(value: int, signed: bool = False) -> bytes:
    v = int(value)
    if signed:
        v &= 0xFFFF
    if not 0 <= v <= 0xFFFF:
        raise PtzError(f"VISCA position {value!r} is outside 16 bits")
    return bytes(((v >> 12) & 0xF, (v >> 8) & 0xF, (v >> 4) & 0xF, v & 0xF))


def from_nibbles(data: bytes, signed: bool = False) -> int:
    v = (data[0] & 0xF) << 12 | (data[1] & 0xF) << 8 | (data[2] & 0xF) << 4 | (data[3] & 0xF)
    return v - 0x10000 if signed and v >= 0x8000 else v


class ViscaCamera:
    """VISCA protocol over a port (thread-safe: one transaction at a time)."""

    def __init__(self, port: Any, address: int = 1, *, timeout_s: float = 0.4,
                 clock: Callable[[], float] = time.perf_counter) -> None:
        self.port = port
        self.address = int(address)
        self.timeout_s = float(timeout_s)
        self._clock = clock
        self._lock = threading.Lock()

    @property
    def head(self) -> int:
        return 0x80 | self.address

    def _packets(self, until: Callable[[list[bytes]], bool]) -> list[bytes]:
        deadline = self._clock() + self.timeout_s
        out: list[bytes] = []
        cur = bytearray()
        while self._clock() < deadline:
            chunk = self.port.read(1)
            if not chunk:
                continue
            for b in chunk:
                cur.append(b)
                if b == 0xFF:
                    out.append(bytes(cur))
                    cur.clear()
                    if until(out):
                        return out
        return out

    def _send(self, body: bytes) -> None:
        reset = getattr(self.port, "reset_input_buffer", None)
        if callable(reset):
            reset()
        self.port.write(bytes((self.head,)) + body + b"\xff")

    @staticmethod
    def _error(pk: bytes) -> str | None:
        if len(pk) >= 4 and (pk[1] & 0xF0) == 0x60:
            return ERRORS.get(pk[2], f"error 0x{pk[2]:02X}")
        return None

    def command(self, body: bytes) -> None:
        """Send a command and wait for its ACK (not for completion: picture-based settle does that)."""
        with self._lock:
            self._send(body)
            pks = self._packets(lambda p: any((x[1] & 0xF0) in (0x40, 0x50, 0x60) for x in p if len(x) >= 3))
        for pk in pks:
            err = self._error(pk)
            if err:
                raise PtzError(f"VISCA camera refused {body.hex(' ')}: {err}")
        if not pks:
            raise PtzError("VISCA camera did not answer (check the port, the baud rate and the cable)")

    def inquire(self, body: bytes, length: int) -> bytes:
        with self._lock:
            self._send(body)
            pks = self._packets(lambda p: any(len(x) == length and (x[1] & 0xF0) == 0x50 for x in p))
        for pk in pks:
            if len(pk) == length and (pk[1] & 0xF0) == 0x50:
                return pk[2:-1]
            err = self._error(pk)
            if err:
                raise PtzError(f"VISCA inquiry {body.hex(' ')} failed: {err}")
        raise PtzError("VISCA camera did not answer the inquiry")

    # ------------------------------------------------------------------ high level
    def pan_tilt(self) -> tuple[int, int]:
        d = self.inquire(b"\x09\x06\x12", 11)
        return from_nibbles(d[0:4], True), from_nibbles(d[4:8], True)

    def zoom(self) -> int:
        return from_nibbles(self.inquire(b"\x09\x04\x47", 7)[0:4])

    def focus(self) -> int:
        return from_nibbles(self.inquire(b"\x09\x04\x48", 7)[0:4])

    def autofocus(self) -> bool:
        return self.inquire(b"\x09\x04\x38", 4)[0] == 0x02

    def move_absolute(self, pan: int, tilt: int, pan_speed: int = 0x10, tilt_speed: int = 0x10) -> None:
        ps, ts = max(1, min(24, int(pan_speed))), max(1, min(20, int(tilt_speed)))
        self.command(bytes((0x01, 0x06, 0x02, ps, ts)) + nibbles(pan, True) + nibbles(tilt, True))

    def zoom_to(self, zoom: int) -> None:
        self.command(b"\x01\x04\x47" + nibbles(zoom))

    def focus_to(self, focus: int) -> None:
        self.command(b"\x01\x04\x48" + nibbles(focus))

    def set_autofocus(self, on: bool) -> None:
        self.command(bytes((0x01, 0x04, 0x38, 0x02 if on else 0x03)))

    def home(self) -> None:
        self.command(b"\x01\x06\x04")


class ViscaBackend:
    """PtzControl backend: positions over VISCA, pictures from grab()."""

    def __init__(self, camera: ViscaCamera, grab: Callable[[int], Frame], *,
                 ranges: dict[str, dict[str, float]] | None = None, pan_speed: int = 0x10, tilt_speed: int = 0x10) -> None:
        self.camera = camera
        self._grab = grab
        self.ranges = {k: dict(v) for k, v in (ranges or DEFAULT_RANGES).items()}
        self.pan_speed, self.tilt_speed = pan_speed, tilt_speed

    def read(self) -> dict[str, dict[str, Any]]:
        pan, tilt = self.camera.pan_tilt()
        values: dict[str, Any] = {"pan": pan, "tilt": tilt, "zoom": self.camera.zoom()}
        af: bool | None = None
        try:
            values["focus"] = self.camera.focus()
            af = self.camera.autofocus()
        except PtzError:
            values["focus"] = None
        out: dict[str, dict[str, Any]] = {}
        for axis, name in (("pan", "Pan"), ("tilt", "Tilt"), ("zoom", "Zoom"), ("focus", "Focus")):
            r = self.ranges.get(axis)
            if r is None or (axis == "focus" and values["focus"] is None):
                continue
            out[name] = {"group": "camera", "min": r["min"], "max": r["max"], "step": r.get("step", 1),
                         "default": r.get("default", r["min"]), "value": values[axis], "manual_capable": True,
                         "auto_capable": axis == "focus", "auto": bool(af) if axis == "focus" else False}
        return out

    def write(self, features: dict[str, Any]) -> dict[str, Any]:
        if "Pan" in features or "Tilt" in features:
            if "Pan" in features and "Tilt" in features:
                cur_p, cur_t = int(features["Pan"]), int(features["Tilt"])
            else:
                cur_p, cur_t = self.camera.pan_tilt()
            pan = int(round(float(features.get("Pan", cur_p))))
            tilt = int(round(float(features.get("Tilt", cur_t))))
            self.camera.move_absolute(pan, tilt, self.pan_speed, self.tilt_speed)
        if "Zoom" in features:
            self.camera.zoom_to(int(round(float(features["Zoom"]))))
        if "FocusAuto" in features:
            self.camera.set_autofocus(str(features["FocusAuto"]) == "Continuous")
        if "Focus" in features and str(features.get("FocusAuto", "Off")) != "Continuous":
            self.camera.focus_to(int(round(float(features["Focus"]))))
        return {}

    def grab(self, timeout_ms: int = GRAB_TIMEOUT_MS) -> Frame:
        return self._grab(timeout_ms)


# ------------------------------------------------------------------------------------------------ Windows serial
class WinSerial:
    """Minimal Windows serial port (ctypes, kernel32): 8N1, read timeout, no flow control. Windows only."""

    GENERIC_READ, GENERIC_WRITE, OPEN_EXISTING = 0x80000000, 0x40000000, 3
    PURGE_RXCLEAR, PURGE_TXCLEAR = 0x0008, 0x0004

    class DCB(ctypes.Structure):
        _fields_ = [("DCBlength", ctypes.c_uint32), ("BaudRate", ctypes.c_uint32), ("flags", ctypes.c_uint32),
                    ("wReserved", ctypes.c_uint16), ("XonLim", ctypes.c_uint16), ("XoffLim", ctypes.c_uint16),
                    ("ByteSize", ctypes.c_ubyte), ("Parity", ctypes.c_ubyte), ("StopBits", ctypes.c_ubyte),
                    ("XonChar", ctypes.c_char), ("XoffChar", ctypes.c_char), ("ErrorChar", ctypes.c_char),
                    ("EofChar", ctypes.c_char), ("EvtChar", ctypes.c_char), ("wReserved1", ctypes.c_uint16)]

    class COMMTIMEOUTS(ctypes.Structure):
        _fields_ = [("ReadIntervalTimeout", ctypes.c_uint32), ("ReadTotalTimeoutMultiplier", ctypes.c_uint32),
                    ("ReadTotalTimeoutConstant", ctypes.c_uint32), ("WriteTotalTimeoutMultiplier", ctypes.c_uint32),
                    ("WriteTotalTimeoutConstant", ctypes.c_uint32)]

    def __init__(self, port: str, baud: int = 9600, read_timeout_ms: int = 30, write_timeout_ms: int = 500) -> None:
        if sys.platform != "win32":
            raise PtzError("WinSerial works on Windows only")
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateFileW.restype = wintypes.HANDLE
        k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                  wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        for fn in ("GetCommState", "SetCommState", "SetCommTimeouts", "PurgeComm", "CloseHandle", "WriteFile",
                   "ReadFile"):
            getattr(k, fn).restype = wintypes.BOOL
        k.WriteFile.argtypes = [wintypes.HANDLE, wintypes.LPCVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                wintypes.LPVOID]
        k.ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                               wintypes.LPVOID]
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.PurgeComm.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k.GetCommState.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        k.SetCommState.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        k.SetCommTimeouts.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        self._k, self._wt = k, wintypes
        name = port if port.startswith("\\\\.\\") else "\\\\.\\" + port
        h = k.CreateFileW(name, self.GENERIC_READ | self.GENERIC_WRITE, 0, None, self.OPEN_EXISTING, 0, None)
        if h in (None, 0, ctypes.c_void_p(-1).value):
            raise PtzError(f"cannot open {port}: Windows error {ctypes.get_last_error()} (in use by another program?)")
        self._h = h
        dcb = self.DCB()
        dcb.DCBlength = ctypes.sizeof(self.DCB)
        if not k.GetCommState(h, ctypes.byref(dcb)):
            self.close()
            raise PtzError(f"GetCommState({port}) failed: {ctypes.get_last_error()}")
        dcb.BaudRate, dcb.ByteSize, dcb.Parity, dcb.StopBits = int(baud), 8, 0, 0
        dcb.flags = 0x0001                        # fBinary only: no parity check, no flow control
        if not k.SetCommState(h, ctypes.byref(dcb)):
            self.close()
            raise PtzError(f"SetCommState({port}, {baud}) failed: {ctypes.get_last_error()}")
        to = self.COMMTIMEOUTS(0, 0, int(read_timeout_ms), 0, int(write_timeout_ms))
        k.SetCommTimeouts(h, ctypes.byref(to))

    def write(self, data: bytes) -> int:
        n = self._wt.DWORD(0)
        if not self._k.WriteFile(self._h, data, len(data), ctypes.byref(n), None):
            raise PtzError(f"serial write failed: {ctypes.get_last_error()}")
        return int(n.value)

    def read(self, size: int = 1) -> bytes:
        buf = ctypes.create_string_buffer(max(1, int(size)))
        n = self._wt.DWORD(0)
        if not self._k.ReadFile(self._h, buf, max(1, int(size)), ctypes.byref(n), None):
            raise PtzError(f"serial read failed: {ctypes.get_last_error()}")
        return buf.raw[:n.value]

    def reset_input_buffer(self) -> None:
        self._k.PurgeComm(self._h, self.PURGE_RXCLEAR)

    def close(self) -> None:
        h, self._h = getattr(self, "_h", None), None
        if h:
            self._k.CloseHandle(h)


class FakeViscaPort:
    """A VISCA camera on a fake port (tests): answers inquiries, moves instantly, can be told to fail."""

    def __init__(self, pan: int = -45, tilt: int = -110, zoom: int = 0, focus: int = 1000) -> None:
        self.state = {"pan": pan, "tilt": tilt, "zoom": zoom, "focus": focus, "af": True}
        self.sent: list[bytes] = []
        self._out = bytearray()
        self.fail_next: int | None = None
        self.silent = False

    def reset_input_buffer(self) -> None:
        self._out.clear()

    def write(self, data: bytes) -> int:
        self.sent.append(bytes(data))
        if self.silent:
            return len(data)
        body = data[1:-1]
        if self.fail_next is not None:
            self._out += bytes((0x90, 0x60, self.fail_next, 0xFF))
            self.fail_next = None
            return len(data)
        s = self.state
        if body[:1] == b"\x09":
            if body == b"\x09\x06\x12":
                self._out += b"\x90\x50" + nibbles(s["pan"], True) + nibbles(s["tilt"], True) + b"\xff"
            elif body == b"\x09\x04\x47":
                self._out += b"\x90\x50" + nibbles(s["zoom"]) + b"\xff"
            elif body == b"\x09\x04\x48":
                self._out += b"\x90\x50" + nibbles(s["focus"]) + b"\xff"
            elif body == b"\x09\x04\x38":
                self._out += bytes((0x90, 0x50, 0x02 if s["af"] else 0x03, 0xFF))
            else:
                self._out += b"\x90\x60\x02\xff"
            return len(data)
        if body[:3] == b"\x01\x06\x02":
            s["pan"] = from_nibbles(body[5:9], True)
            s["tilt"] = from_nibbles(body[9:13], True)
        elif body[:3] == b"\x01\x04\x47":
            s["zoom"] = from_nibbles(body[3:7])
        elif body[:3] == b"\x01\x04\x48":
            s["focus"] = from_nibbles(body[3:7])
        elif body[:3] == b"\x01\x04\x38":
            s["af"] = body[3] == 0x02
        elif body[:3] == b"\x01\x06\x04":
            s["pan"] = s["tilt"] = 0
        else:
            self._out += b"\x90\x60\x02\xff"
            return len(data)
        self._out += b"\x90\x41\xff\x90\x51\xff"
        return len(data)

    def read(self, size: int = 1) -> bytes:
        if not self._out:
            time.sleep(0.001)
            return b""
        chunk = bytes(self._out[:size])
        del self._out[:size]
        return chunk
