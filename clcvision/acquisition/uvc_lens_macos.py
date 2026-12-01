"""UVC lens requests over libusb endpoint zero alongside AVFoundation video.

Do not claim or detach the VideoControl interface. Match the complete USB location/VID/PID to the device that
supplies the frames; never pick the first same-model device. Only standard camera-terminal lens controls are used.
"""
from __future__ import annotations

from array import array
from contextlib import contextmanager
from dataclasses import dataclass
import math
import struct
import time

from libusb_package import get_libusb1_backend
from usb.core import Device, USBError

GET_CUR, GET_MIN, GET_MAX, GET_RES, GET_INFO, GET_DEF = 0x81, 0x82, 0x83, 0x84, 0x86, 0x87
SET_CUR = 0x01
SELECTORS = {"Zoom": (0x0B, 2), "Focus": (0x06, 2), "FocusAuto": (0x08, 1)}
PAN_TILT_SELECTOR = 0x0D
PAN_TILT = ("Pan", "Tilt")  # signed UVC arcseconds, sent together
ARCSECONDS_PER_DEGREE = 3600
AXIS_TOLERANCE = 0.06  # degrees; allow motor read-back to settle within roughly two overview pixels
TIMEOUT_MS = 200


def usb_device_id(device: Device) -> int | None:
    """The AVFoundation external USB ID: an IOKit location ID followed by VID/PID."""
    ports = device.port_numbers
    bus = device.bus
    if not ports or bus is None or not 0 <= bus <= 255 or len(ports) > 6 or any(not 1 <= p <= 15 for p in ports):
        return None
    location = (bus << 24) | sum(port << (20 - i * 4) for i, port in enumerate(ports))
    return (location << 32) | (device.idVendor << 16) | device.idProduct


def camera_terminals(descriptors: bytes) -> list[int]:
    """Parse class-specific VC input descriptors and reject malformed descriptor chains."""
    result = []
    while descriptors:
        size = descriptors[0]
        if size < 3 or size > len(descriptors):
            return []
        record, descriptors = descriptors[:size], descriptors[size:]
        if size >= 15 and record[1:3] == b"\x24\x02" and record[4:6] == b"\x01\x02":
            result.append(record[3])
    return result


@dataclass(frozen=True)
class LensRange:
    minimum: int
    maximum: int
    step: int
    default: int

    def tolerance(self, name: str) -> float:
        # Older optical UVC lenses report thousands of units with a drifting readback.
        # A 0–100 digital zoom/focus register must not accept that same absolute error.
        if name in PAN_TILT:
            return AXIS_TOLERANCE
        return min({"Zoom": 60, "Focus": 15}[name], (self.maximum - self.minimum) * 0.005)


def _step(value: int, angular: bool) -> float | int:
    return value / ARCSECONDS_PER_DEGREE if angular else value


class MacUVCLens:
    def __init__(self, av_device_id: str) -> None:
        self._id = int(av_device_id, 16)
        self._backend = get_libusb1_backend()
        if self._backend is None:
            raise OSError("USB lens control backend unavailable")
        self._ranges: dict[str, LensRange] | None = None
        self._auto = False

    @contextmanager
    def _terminal(self):
        candidates = []
        for ref in self._backend.enumerate_devices():
            descriptor = self._backend.get_device_descriptor(ref)
            usb_product = (descriptor.idVendor << 16) | descriptor.idProduct
            if usb_product != (self._id & 0xFFFFFFFF):
                continue
            device = Device(ref, self._backend)
            if usb_device_id(device) != self._id:
                continue
            for config in device:
                for interface in config:
                    if interface.bInterfaceClass == 14 and interface.bInterfaceSubClass == 1 and not interface.bAlternateSetting:
                        candidates.extend((ref, (unit << 8) | interface.bInterfaceNumber)
                                          for unit in camera_terminals(bytes(interface.extra_descriptors)))
        if len(candidates) != 1:
            raise OSError("the camera's USB lens terminal is missing or ambiguous")
        ref, index = candidates[0]
        handle = self._backend.open_device(ref)
        try:
            yield handle, index
        finally:
            self._backend.close_device(handle)

    def _request(self, target, name: str, request: int, value: int = 0) -> int:
        selector, width = SELECTORS[name]
        handle, index = target
        if request == SET_CUR:
            data = array("B", value.to_bytes(width, "little"))
        else:
            data = array("B", [0] * (1 if request == GET_INFO else width))
        count = self._backend.ctrl_transfer(handle, 0x21 if request == SET_CUR else 0xA1, request,
                                            selector << 8, index, data, TIMEOUT_MS)
        if count != len(data):
            raise OSError(f"short UVC reply for {name}")
        return int.from_bytes(data, "little")

    def _pan_tilt(self, target, request: int, position: tuple[int, int] = (0, 0)) -> tuple[int, int]:
        handle, index = target
        data = array("B", [0]) if request == GET_INFO else array("B", struct.pack("<ii", *position))
        count = self._backend.ctrl_transfer(handle, 0x21 if request == SET_CUR else 0xA1, request,
                                            PAN_TILT_SELECTOR << 8, index, data, TIMEOUT_MS)
        if count != len(data):
            raise OSError("short UVC reply for Pan/Tilt")
        return (data[0], 0) if request == GET_INFO else struct.unpack("<ii", data)

    def _discover(self, target) -> dict[str, LensRange]:
        ranges = {}
        for name in ("Zoom", "Focus"):
            try:
                if self._request(target, name, GET_INFO) & 3 != 3:
                    continue
                lower, upper = (self._request(target, name, request) for request in (GET_MIN, GET_MAX))
                if upper > lower:
                    step = max(1, self._request(target, name, GET_RES))
                    default = self._request(target, name, GET_DEF)
                    ranges[name] = LensRange(lower, upper, step, default)
            except (USBError, OSError):
                continue
        try:
            if self._pan_tilt(target, GET_INFO)[0] & 3 == 3:
                low, high, steps, defaults = (self._pan_tilt(target, req)
                                              for req in (GET_MIN, GET_MAX, GET_RES, GET_DEF))
                for i, axis in enumerate(PAN_TILT):
                    if high[i] > low[i]:
                        ranges[axis] = LensRange(low[i], high[i], max(1, steps[i]), defaults[i])
        except (USBError, OSError):
            pass
        if "Focus" in ranges:
            try:
                self._auto = self._request(target, "FocusAuto", GET_INFO) & 3 == 3
            except (USBError, OSError):
                self._auto = False
        # On stream startup some USB cameras stall all GET_INFO requests before
        # the first exposure. Do not permanently cache that transient miss.
        self._ranges = ranges or None
        return ranges

    def _read(self, target, ranges: dict[str, LensRange]) -> dict:
        axes = dict(zip(PAN_TILT, self._pan_tilt(target, GET_CUR))) if any(n in ranges for n in PAN_TILT) else {}
        result = {
            name: {"group": "camera", "min": _step(limit.minimum, name in axes),
                   "max": _step(limit.maximum, name in axes), "step": _step(limit.step, name in axes),
                   "default": _step(limit.default, name in axes),
                   "value": _step(axes[name], True) if name in axes else self._request(target, name, GET_CUR),
                   "tolerance": limit.tolerance(name), "manual_capable": True, "auto_capable": name == "Focus" and self._auto, "auto": False}
            for name, limit in ranges.items()
        }
        if self._auto:
            result["Focus"]["auto"] = bool(self._request(target, "FocusAuto", GET_CUR))
        return result

    def controls(self) -> dict:
        with self._terminal() as target:
            ranges = self._ranges if self._ranges is not None else self._discover(target)
            return self._read(target, ranges)

    def apply(self, requested: dict) -> dict:
        """Validate all requested lens values before writing any of them, then return hardware read-back."""
        with self._terminal() as target:
            ranges = self._ranges if self._ranges is not None else self._discover(target)
            current = self._read(target, ranges)
            unknown = requested.keys() - ranges.keys() - {"FocusAuto"}
            if unknown:
                raise ValueError(f"Unsupported lens controls: {', '.join(sorted(unknown))}.")
            positions = {}
            for name, limit in ranges.items():
                if name not in requested:
                    continue
                value = requested[name]
                angular = name in PAN_TILT
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                    raise ValueError(f"{name} must be a finite number.")
                if angular:
                    position = round(value * ARCSECONDS_PER_DEGREE)
                elif float(value).is_integer():
                    position = int(value)
                else:
                    raise ValueError(f"{name} must be an integer.")
                if not limit.minimum <= position <= limit.maximum or (position - limit.minimum) % limit.step:
                    raise ValueError(f"{name} outside the camera range or off its step.")
                positions[name] = position
            af = requested.get("FocusAuto")
            if "FocusAuto" in requested and (af not in ("Off", "Continuous") or not self._auto):
                raise ValueError("Autofocus must be supported and set to Off or Continuous.")
            if "Focus" in positions and af == "Continuous":
                raise ValueError("Turn off autofocus to set manual focus.")
            if self._auto and (af is not None or "Focus" in positions):
                desired = af == "Continuous"
                if bool(current["Focus"]["auto"]) != desired:
                    self._request(target, "FocusAuto", SET_CUR, int(desired))
                    if bool(self._request(target, "FocusAuto", GET_CUR)) != desired:
                        return self._read(target, ranges)
            if any(name in positions and abs(current[name]["value"] - _step(positions[name], True)) > AXIS_TOLERANCE
                   for name in PAN_TILT):
                pan, tilt = self._pan_tilt(target, GET_CUR)
                self._pan_tilt(target, SET_CUR, (positions.get("Pan", pan), positions.get("Tilt", tilt)))
            if "Zoom" in positions and current["Zoom"]["value"] != positions["Zoom"]:
                self._request(target, "Zoom", SET_CUR, positions["Zoom"])
            # Zoom tracking moves the focus motor. Wait for the zoom before writing an absolute focus position.
            moves = {name: value for name, value in positions.items() if name != "Focus"}
            current = self._wait(target, ranges, moves, 3.0) if moves else current
            # Some coarse gimbals acknowledge a paired write but move only one axis.
            # Reissue once, preserving axes the caller didn't request; never report an
            # echoed command as success if the final device readback still disagrees.
            if any(axis in positions and ranges[axis].step >= ARCSECONDS_PER_DEGREE and
                   abs(current[axis]["value"] - _step(positions[axis], True)) > AXIS_TOLERANCE
                   for axis in PAN_TILT):
                pan, tilt = self._pan_tilt(target, GET_CUR)
                self._pan_tilt(target, SET_CUR, (positions.get("Pan", pan), positions.get("Tilt", tilt)))
                current = self._wait(target, ranges, moves, 2.0)
            if "Focus" not in positions:
                return self._read(target, ranges) if af is not None and not moves else current
            if abs(current["Focus"]["value"] - positions["Focus"]) <= ranges["Focus"].tolerance("Focus"):
                return self._read(target, ranges)
            self._request(target, "Focus", SET_CUR, positions["Focus"])
            return self._wait(target, ranges, {"Focus": positions["Focus"]}, 1.2)

    def _wait(self, target, ranges: dict[str, LensRange], positions: dict[str, int], timeout: float) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            result = self._read(target, ranges)
            if all(abs(result[name]["value"] - _step(value, name in PAN_TILT)) <= ranges[name].tolerance(name)
                   for name, value in positions.items()) or time.monotonic() >= deadline:
                return result
            time.sleep(0.06)
