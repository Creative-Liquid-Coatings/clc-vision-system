r"""Lane CAMFIX: the USB look never calls a connected camera unplugged (live station 2026-11-26 02:18).

QA4 pressed Find cameras on the live station: 3.25 s later every USB camera was "absent", the bound, open, streaming
main HD Camera too -> NOT READY 2001, Health yellow until the next Find. Root cause: reading every camera's modes
(dshow.list_devices) costs ~150 ms in a quiet process but 2.6-3.0 s with one busy Python thread and 5-8 s with two (every
COM call gives the interpreter lock away; lane-camfix\enum_gil.py), the USB driver's 3.0 s budget ran out, and a look
that ran out of time answered [] - "no USB camera". These tests run the real UVCDriver on a stand-in DirectShow list.
"""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from clcvision.acquisition import dshow, uvc
from clcvision.acquisition.registry import DriverRegistry

HD = r"\\?\usb#vid_2e7e&pid_085c&mi_00#6&29af4a5d&0&0000#{65e8773d-8f56-11d0-a3b9-00a0c9223196}\global"
WEB = r"\\?\usb#vid_0bda&pid_5521&mi_00#6&1b2c3d4e&0&0000#{65e8773d-8f56-11d0-a3b9-00a0c9223196}\global"
MODES = [{"pixel_format": "MJPG", "width": 1920, "height": 1080, "fps": 30.0},
         {"pixel_format": "YUY2", "width": 640, "height": 480, "fps": 30.0}]


class Usb:
    """The DirectShow camera list: names and paths come at once; reading a device's modes takes mode_s (a busy PC)."""

    def __init__(self) -> None:
        self.devices = [("HD Camera", HD), ("Integrated Webcam", WEB)]
        self.mode_s = 0.0
        self.names_s = 0.0
        self.mode_reads: list[str] = []
        self.error: Exception | None = None

    def list_devices(self, *, modes=True, controls=False, need_modes=None, names_out=None):
        if self.error is not None:
            raise self.error
        time.sleep(self.names_s)
        out = [{"index": i, "name": n, "path": p, "vid": None, "pid": None, "vendor": None}
               for i, (n, p) in enumerate(self.devices)]
        if names_out is not None:
            names_out[:] = [dict(d) for d in out]
        if modes:
            for dev in out:
                if need_modes is None or need_modes(dev):
                    time.sleep(self.mode_s)
                    self.mode_reads.append(dev["path"])
                    dev["modes"] = [dict(m) for m in MODES]
        return out


@pytest.fixture
def usb(monkeypatch):
    u = Usb()
    monkeypatch.setattr(dshow, "available", lambda: True)
    monkeypatch.setattr(dshow, "list_devices", u.list_devices)
    return u


def _driver(budget=0.4) -> uvc.UVCDriver:
    d = uvc.UVCDriver()
    d._dshow = True
    d._budget = budget
    return d


def test_a_look_that_runs_out_of_time_reading_modes_still_lists_every_camera(usb):
    d = _driver()
    first = d.discover()
    assert len(first) == 2
    usb.devices.append(("USB Camera", HD.replace("29af4a5d", "77777777")))   # a new camera: its modes are read
    usb.mode_s = 1.0                                                       # ... on a very busy PC
    t0 = time.monotonic()
    found = d.discover()
    took = time.monotonic() - t0
    assert {c.details["name"] for c in found} == {"HD Camera", "Integrated Webcam", "USB Camera"}
    assert took < 0.4 + 0.3                     # answered within its budget, from the names
    hd = next(c for c in found if c.details["name"] == "HD Camera")
    assert hd.identity.serial == next(c for c in first if c.details["name"] == "HD Camera").identity.serial
    assert "names" in d.last_look["how"]


def test_modes_are_read_once_per_plugged_in_camera(usb):
    d = _driver()
    d.discover()
    assert sorted(usb.mode_reads) == sorted([HD, WEB])
    d.discover()
    d.discover()
    assert len(usb.mode_reads) == 2              # no filter bound again: a look is the cheap name list
    usb.devices = [("HD Camera", HD)]            # the webcam is unplugged ...
    d.discover()
    usb.devices = [("HD Camera", HD), ("Integrated Webcam", WEB)]
    d.discover()                                 # ... and plugged in again: read again
    assert usb.mode_reads.count(WEB) == 2 and usb.mode_reads.count(HD) == 1


def test_a_look_that_cannot_even_list_the_names_is_a_failed_look_never_an_empty_one(usb):
    d = _driver(budget=0.2)
    d.discover()
    usb.names_s = 1.0
    with pytest.raises(TimeoutError):
        d.discover()
    assert d.last_look["ok"] is False


def test_a_look_while_an_earlier_one_still_reads_modes_answers_from_the_name_list(usb):
    d = _driver(budget=0.2)
    usb.mode_s = 0.5
    found = d.discover()                         # names in time, modes still being read in the background
    assert len(found) == 2
    assert d._probe.busy
    found2 = d.discover()                        # the earlier read is still running: the quick name list answers
    assert len(found2) == 2 and "earlier look" in d.last_look["how"]
    time.sleep(1.2)
    assert not d._probe.busy                     # the late read finished and filled the cache
    usb.mode_s = 0.0
    assert d.discover() and usb.mode_reads.count(HD) == 1


def test_a_passing_com_error_after_working_looks_is_a_failed_look_not_index_probing(usb):
    d = _driver()
    d.discover()
    usb.error = OSError(-2147417842, "The application called an interface that was marshalled for a different thread")
    with pytest.raises(RuntimeError, match="kept as they were"):
        d.discover()
    assert d._dshow is True                      # still the DirectShow list (index probing names cameras otherwise)
    usb.error = None
    assert len(d.discover()) == 2


def test_the_registry_reports_a_failed_usb_look_as_not_ok(usb, tmp_path):
    d = _driver(budget=0.2)
    reg = DriverRegistry(SimpleNamespace(data_dir=tmp_path), drivers=[d])
    assert len(reg.discover_each(["uvc"])["uvc"]) == 2
    usb.names_s = 1.0
    assert reg.discover_each(["uvc"])["uvc"] is None
    rep = next(r for r in reg.reports() if r.driver_id == "uvc")
    assert not rep.ok and rep.error


def test_staged_list_devices_reads_names_before_any_filter(monkeypatch):
    """The real dshow.list_devices: names and paths of every device first, filters bound only after, and only for the
    devices need_modes accepts."""
    order: list[str] = []
    monkeypatch.setattr(dshow, "available", lambda: True)
    monkeypatch.setattr(dshow, "com_init", lambda: None)
    monkeypatch.setattr(dshow, "_monikers", lambda: ["m0", "m1"])
    monkeypatch.setattr(dshow, "_read_bag", lambda m: (order.append("bag " + m), (m.upper(), "path-" + m))[1])
    monkeypatch.setattr(dshow, "_bind_filter", lambda m: (order.append("bind " + m), m)[1])
    monkeypatch.setattr(dshow, "_modes", lambda f: [{"width": 1, "height": 1}])
    names: list = []
    out = dshow.list_devices(modes=True, need_modes=lambda dev: dev["path"] == "path-m1", names_out=names)
    assert order == ["bag m0", "bag m1", "bind m1"]
    assert [d["name"] for d in names] == ["M0", "M1"] and "modes" not in names[1]
    assert "modes" not in out[0] and out[1]["modes"] == [{"width": 1, "height": 1}]

