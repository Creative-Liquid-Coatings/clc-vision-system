"""Camera lost / camera back (clcvision.fleet.reconnect) on top of the camera keeper: audit with downtime, NOT READY
while lost, a stalled USB stream, and a real GigE drop-out with the emulator (stopped, started again)."""
from __future__ import annotations

import contextlib
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from clcvision.acquisition.base import Frame
from clcvision.fleet import reconnect
from clcvision.fleet.service import FleetServiceImpl
from clcvision.runtime.services import ServiceError


class Handle:
    def __init__(self, serial: str) -> None:
        self.serial = serial
        self.closed = False

    def grab(self, timeout_ms: int = 1000) -> Frame:
        return Frame(np.zeros((4, 4), np.uint8), 1, 0, self.serial)

    def close(self) -> None:
        self.closed = True


def binding(serial: str, role: str = "main") -> SimpleNamespace:
    return SimpleNamespace(serial=serial, key=f"s1/{role}", station="s1", role=role)


def bare(bindings: list, opener) -> FleetServiceImpl:
    """The keeper part of the fleet with a fake opener (same shape as tests/test_fleet_keeper.py)."""
    f = FleetServiceImpl.__new__(FleetServiceImpl)
    f._lock = threading.RLock()
    f._handles = {}
    f._serial_locks = {}
    f._state = SimpleNamespace(bindings={b.key: b for b in bindings})
    f.events = []
    f._audit = lambda event, user, details, required=False: f.events.append((event, details))
    reconnect.set_audit(f, lambda event, user, details: f.events.append((event, details)))   # as ops wires it

    def open_serial(serial: str, key: str):
        with f._lock:
            cached = f._handles.get(serial)
        if cached is not None and not getattr(cached, "closed", False):
            return cached
        h = opener(serial)
        with f._lock:
            f._handles[serial] = h
        return h

    f._open_serial = open_serial
    f._require_record = lambda serial: SimpleNamespace(identity=SimpleNamespace(serial=serial, driver_id="uvc"))
    f.KEEP_RETRY_S, f.KEEP_RETRY_MAX_S = 0.05, 0.1
    return f


def names(f) -> list[str]:
    return [e for e, _ in f.events if e in ("fleet.camera_lost", "fleet.camera_back")]


def test_unplugged_camera_is_lost_then_back_with_its_downtime():
    plugged = {"A": True}

    def opener(serial):
        if not plugged[serial]:
            raise ServiceError("camera_open_failed", "Camera A did not answer (unplugged?)", "Plug it in")
        return Handle(serial)

    f = bare([binding("A")], opener)
    f.hold_bound()
    assert names(f) == [] and reconnect.lost_reason(f, "A") is None
    plugged["A"] = False
    f._handles["A"].closed = True                    # the driver noticed the cable is gone
    f.hold_bound()
    assert names(f) == ["fleet.camera_lost"]
    lost = dict(f.events)["fleet.camera_lost"]
    assert lost["serial"] == "A" and lost["key"] == "s1/main" and "did not answer" in lost["reason"]
    text, action = reconnect.lost_reason(f, "A")
    assert "Camera A lost" in text and "Reconnecting by itself" in text and "cable" in action
    time.sleep(0.12)
    f.hold_bound()                                   # still gone: no second 'lost'
    assert names(f) == ["fleet.camera_lost"]
    plugged["A"] = True
    time.sleep(0.12)                                 # past the keeper's retry pause
    f.hold_bound()
    assert names(f) == ["fleet.camera_lost", "fleet.camera_back"]
    back = dict(f.events)["fleet.camera_back"]
    assert back["down_s"] >= 0.2 and back["tries"] >= 1
    assert reconnect.lost_reason(f, "A") is None
    st = reconnect.status(f)["A"]
    assert st["losses"] == 1 and st["down_total_s"] == back["down_s"] and st["last_down_s"] == back["down_s"]
    assert any(e == "fleet.camera_reopened" for e, _ in f.events)     # the keeper's own record stays as it was


def test_a_camera_held_by_another_program_at_start_counts_as_lost_until_released():
    held = {"on": True}

    def opener(serial):
        if held["on"]:
            raise ServiceError("camera_held", "The camera is in use by another program", "Close it")
        return Handle(serial)

    f = bare([binding("A")], opener)
    f.hold_bound()
    assert names(f) == ["fleet.camera_lost"] and "another program" in dict(f.events)["fleet.camera_lost"]["reason"]
    held["on"] = False
    time.sleep(0.12)
    f.hold_bound()
    assert names(f) == ["fleet.camera_lost", "fleet.camera_back"]


class StreamHandle(Handle):
    """Looks like the UVC stream handle: it heals itself inside the driver, so the keeper sees it 'open'."""

    def __init__(self, serial: str) -> None:
        super().__init__(serial)
        self._img_ns = time.time_ns()
        self._error = None
        self._reconnects = 0

    def measured_fps(self) -> float:
        return 25.0


def test_a_stalled_stream_that_heals_itself_is_recorded_too(monkeypatch):
    monkeypatch.setattr(reconnect, "GRACE_S", -1.0)             # Windows clock steps are 15 ms
    monkeypatch.setattr(reconnect, "LOST_AFTER_S", 0.05)
    f = bare([binding("A")], StreamHandle)
    f.hold_bound()
    h = f._handles["A"]
    lv = reconnect.liveness(h)
    assert lv["fps"] == 25.0 and lv["streaming"] and lv["last_frame_age_s"] < 1.0
    h._error = "Camera stopped sending frames - reconnecting"
    h._img_ns = time.time_ns() - int(2e9)
    f.hold_bound()
    assert names(f) == ["fleet.camera_lost"] and not h.closed          # the driver heals it: no reopen
    h._error, h._img_ns, h._reconnects = None, time.time_ns(), 1
    f.hold_bound()
    assert names(f) == ["fleet.camera_lost", "fleet.camera_back"]
    assert reconnect.liveness(h)["reconnects"] == 1


def test_an_unbound_camera_is_forgotten():
    f = bare([binding("A")], Handle)
    f.hold_bound()
    reconnect.tracker(f).entry("A", "s1/main")["state"] = "lost"
    f._state.bindings = {}
    f.hold_bound()
    assert reconnect.status(f) == {}


def test_bookkeeping_never_breaks_the_keeper(monkeypatch):
    f = bare([binding("A")], Handle)
    monkeypatch.setattr(reconnect, "_observe", lambda *a: 1 / 0)
    assert f.hold_bound()["A"]["state"] == "open"


def test_a_lost_camera_makes_the_station_not_ready_and_ready_again(tmp_path):
    from tests.test_runtime_fakes import Rig
    rig = Rig(tmp_path)
    try:
        serial = rig.fleet.bindings()[0].serial
        assert not any(r["code"] == 2001 for r in rig.station.status()["not_ready_reasons"])
        e = reconnect.tracker(rig.fleet).entry(serial, "station-1/main")
        e.update(state="lost", lost_since=time.time() - 5, reason="the camera did not answer", tries=3)
        reasons = rig.station.status()["not_ready_reasons"]
        hit = [r for r in reasons if r["code"] == 2001]
        assert hit and "lost 5 s ago" in hit[0]["text"] and "(try 3)" in hit[0]["text"]
        assert rig.station.status()["ready"] is False
        e.update(state="ok", lost_since=None, reason=None)
        assert not any(r["code"] == 2001 for r in rig.station.status()["not_ready_reasons"])
    finally:
        rig.close()


# ---------------------------------------------------------------- real network drop-out with the GigE emulator
def test_gige_camera_network_drop_is_lost_then_back(tmp_path):
    from clcvision.acquisition.gige.driver import GigEVisionDriver
    from clcvision.acquisition.gige.emulator import GigEEmulator

    emu = GigEEmulator(width=320, height=240)
    emu.start()
    port = emu.gvcp_port
    drv = GigEVisionDriver(interfaces=["127.0.0.1"], gvcp_port=port, discovery_timeout_s=0.3, heartbeat_ms=600)
    serial = drv.discover()[0].identity.serial

    def opener(s):
        if not [d for d in drv.discover() if d.identity.serial == s]:
            raise ServiceError("camera_open_failed", f"GigE camera {s} does not answer on the network", "Check it")
        return drv.open(s)

    f = bare([binding(serial)], opener)
    f.KEEP_RETRY_S, f.KEEP_RETRY_MAX_S = 0.2, 0.5
    emu2 = None
    try:
        assert f.hold_bound()[serial]["state"] == "open"
        assert f._handles[serial].grab(2000).image.shape[:2] == (240, 320)
        emu.stop()                                                    # network gone (cable, switch, power)
        deadline = time.monotonic() + 15
        while "fleet.camera_lost" not in names(f) and time.monotonic() < deadline:
            f.hold_bound()
            time.sleep(0.2)
        assert "fleet.camera_lost" in names(f), f.events
        assert reconnect.lost_reason(f, serial) is not None
        emu2 = GigEEmulator(width=320, height=240, gvcp_port=port)    # the camera comes back on the same address
        emu2.start()
        deadline = time.monotonic() + 20
        while "fleet.camera_back" not in names(f) and time.monotonic() < deadline:
            f.hold_bound()
            time.sleep(0.2)
        assert names(f) == ["fleet.camera_lost", "fleet.camera_back"], f.events
        assert dict(f.events)["fleet.camera_back"]["down_s"] > 0
        assert f._handles[serial].grab(2000).image.shape[:2] == (240, 320)
    finally:
        for h in list(f._handles.values()):
            with contextlib.suppress(Exception):
                h.close()
        if emu2 is not None:
            emu2.stop()
        with contextlib.suppress(Exception):
            emu.stop()


@pytest.mark.parametrize("handle", [None, object(), SimpleNamespace(camera=SimpleNamespace(control_lost="timeout"))])
def test_liveness_is_safe_on_any_handle(handle):
    lv = reconnect.liveness(handle)
    assert set(lv) >= {"fps", "last_frame_age_s", "error", "reconnects", "control_lost", "streaming"}
