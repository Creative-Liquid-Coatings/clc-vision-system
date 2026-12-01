"""USB identity and lens write ordering without opening a camera."""
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

pytest.importorskip("libusb_package")

from clcvision.acquisition import uvc_lens_macos as uvc


def test_complete_usb_location_distinguishes_identical_cameras():
    device = SimpleNamespace(bus=1, port_numbers=(2, 4), idVendor=0x2E7E, idProduct=0x085C)
    assert uvc.usb_device_id(device) == 0x012400002E7E085C
    device.port_numbers = (2, 5)
    assert uvc.usb_device_id(device) == 0x012500002E7E085C
    device.port_numbers = (2, 16)
    assert uvc.usb_device_id(device) is None


def test_manual_focus_disables_af_first_and_invalid_input_does_not_write(monkeypatch):
    lens = object.__new__(uvc.MacUVCLens)
    lens._ranges = {axis: uvc.LensRange(0, 16000, 1, 0) for axis in ("Zoom", "Focus")}
    lens._auto = True
    monkeypatch.setattr(lens, "_terminal", lambda: nullcontext(None))
    values = {"Zoom": 0, "Focus": 300, "FocusAuto": 1}
    writes = []

    def request(target, name, code, value=0):
        if code == uvc.SET_CUR:
            writes.append((name, value))
            values[name] = value
        return values[name]

    monkeypatch.setattr(lens, "_request", request)
    with pytest.raises(ValueError):
        lens.apply({"Zoom": 16001, "Focus": 450})
    assert writes == []
    assert lens.apply({"Focus": 450})["Focus"]["value"] == 450
    assert writes == [("FocusAuto", 0), ("Focus", 450)]


def test_mac_pan_and_tilt_are_degrees_and_partial_write_holds_other_axis(monkeypatch):
    lens = object.__new__(uvc.MacUVCLens)
    lens._ranges = {axis: uvc.LensRange(-180 * 3600, 180 * 3600, 1, 0) for axis in uvc.PAN_TILT}
    lens._auto = False
    monkeypatch.setattr(lens, "_terminal", lambda: nullcontext(None))
    current = [(-3600, 7200)]
    writes = []

    def pan_tilt(target, request, position=(0, 0)):
        if request == uvc.SET_CUR:
            writes.append(position)
            current[0] = position
        return current[0]

    monkeypatch.setattr(lens, "_pan_tilt", pan_tilt)
    assert lens.controls()["Pan"]["value"] == -1.0
    assert lens.apply({"Pan": 3.25})["Tilt"]["value"] == 2.0
    assert writes == [(11700, 7200)]


def test_compact_camera_uses_strict_zoom_and_focus_readback(monkeypatch):
    lens = object.__new__(uvc.MacUVCLens)
    lens._ranges = {axis: uvc.LensRange(0, 100, 1, 0) for axis in ("Zoom", "Focus")}
    lens._auto = True
    monkeypatch.setattr(lens, "_terminal", lambda: nullcontext(None))
    values = {"Zoom": 0, "Focus": 55, "FocusAuto": 1}

    def request(_target, name, code, value=0):
        if code == uvc.SET_CUR:
            values[name] = value
        return values[name]

    monkeypatch.setattr(lens, "_request", request)
    assert lens.apply({"Focus": 63})["Focus"]["value"] == 63
    assert lens.apply({"FocusAuto": "Continuous"})["Focus"]["auto"] is True
    assert lens.apply({"Zoom": 35})["Zoom"]["tolerance"] == 0.5


def test_coarse_paired_motor_retries_one_ignored_axis(monkeypatch):
    lens = object.__new__(uvc.MacUVCLens)
    lens._ranges = {axis: uvc.LensRange(-180 * 3600, 180 * 3600, 3600, 0) for axis in uvc.PAN_TILT}
    lens._auto = False
    monkeypatch.setattr(lens, "_terminal", lambda: nullcontext(None))
    current = [0, 3600]
    sent = []

    def pair(_target, request, position=(0, 0)):
        if request == uvc.SET_CUR:
            sent.append(position)
            current[1] = position[1]
            if len(sent) == 2:
                current[0] = position[0]
        return tuple(current)

    monkeypatch.setattr(lens, "_pan_tilt", pair)
    monkeypatch.setattr(lens, "_wait", lambda target, ranges, *_: lens._read(target, ranges))
    assert lens.apply({"Pan": 3, "Tilt": 7})["Pan"]["value"] == 3
    assert sent == [(10800, 25200), (10800, 25200)]


def test_empty_lens_discovery_during_stream_start_can_recover(monkeypatch):
    lens = object.__new__(uvc.MacUVCLens)
    lens._ranges = None
    lens._auto = False
    ready = False
    monkeypatch.setattr(lens, "_terminal", lambda: nullcontext(None))
    monkeypatch.setattr(lens, "_pan_tilt", lambda *args: (0, 0))

    def request(_target, name, code, *_args):
        if not ready:
            raise OSError("stream starting")
        if name != "Zoom":
            return 0
        return {uvc.GET_INFO: 3, uvc.GET_MIN: 0, uvc.GET_MAX: 100, uvc.GET_RES: 1,
                uvc.GET_DEF: 0, uvc.GET_CUR: 0}[code]

    monkeypatch.setattr(lens, "_request", request)
    assert lens.controls() == {}
    ready = True
    assert lens.controls()["Zoom"]["max"] == 100
