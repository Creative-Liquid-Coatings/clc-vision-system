"""Camera keeper (2026-11-25): the station keeps its bound cameras open, retries a busy or missing camera with a
growing pause, keeps a bound camera open after a picture, and starts at once with the real server."""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import numpy as np

from clcvision.acquisition.base import Frame
from clcvision.fleet.keeper import start_camera_keeper
from clcvision.fleet.service import FleetServiceImpl
from clcvision.runtime.services import ServiceError


class Handle:
    def __init__(self, serial: str) -> None:
        self.serial = serial
        self.closed = False
        self.grabs = 0

    def grab(self, timeout_ms: int = 1000) -> Frame:
        self.grabs += 1
        return Frame(np.zeros((4, 4), np.uint8), self.grabs, 0, self.serial)

    def close(self) -> None:
        self.closed = True


def binding(serial: str, role: str = "main") -> SimpleNamespace:
    return SimpleNamespace(serial=serial, key=f"s1/{role}", station="s1", role=role)


def bare(bindings: list, opener) -> FleetServiceImpl:
    f = FleetServiceImpl.__new__(FleetServiceImpl)
    f._lock = threading.RLock()
    f._handles = {}
    f._serial_locks = {}
    f._state = SimpleNamespace(bindings={b.key: b for b in bindings}, cameras={})
    f.events = []
    f._audit = lambda event, user, details, required=False: f.events.append((event, details))
    f.opens = []

    def open_serial(serial: str, key: str) -> Handle:
        f.opens.append((serial, key))
        with f._lock:
            cached = f._handles.get(serial)
        if cached is not None and not cached.closed:
            return cached
        h = opener(serial)
        with f._lock:
            f._handles[serial] = h
        return h

    f._open_serial = open_serial
    f._require_record = lambda serial: SimpleNamespace(identity=SimpleNamespace(serial=serial, driver_id="uvc"))
    f._registry = SimpleNamespace(open=lambda identity: Handle(identity.serial))
    f.KEEP_RETRY_S, f.KEEP_RETRY_MAX_S = 0.05, 0.1
    return f


def test_bound_cameras_are_opened_once_and_kept_open():
    f = bare([binding("A"), binding("A", "side"), binding("B", "top")], Handle)
    status = f.hold_bound()
    assert set(status) == {"A", "B"} and status["A"]["state"] == "open" and status["A"]["key"] == "s1/main"
    assert sorted(s for s, _ in f.opens) == ["A", "B"]
    f.hold_bound()
    assert len(f.opens) == 2                                   # already open: nothing reopened
    f._handles["A"].closed = True                              # the driver closed it (cable, error)
    f.hold_bound()
    assert len(f.opens) == 3 and not f._handles["A"].closed


def test_a_busy_camera_is_retried_with_a_growing_pause_and_comes_back():
    tries = {"n": 0}

    def opener(serial: str) -> Handle:
        tries["n"] += 1
        if tries["n"] <= 2:
            raise ServiceError("camera-unavailable", "'HD Camera' is in use by another program.", "Close it.")
        return Handle(serial)

    f = bare([binding("A")], opener)
    st = f.hold_bound()["A"]
    assert st["state"] == "failing" and st["error"] == "camera-unavailable" and st["attempts"] == 1
    assert "another program" in st["message"] and st["action"] == "Close it."
    f.hold_bound()
    assert tries["n"] == 1                                     # still pausing
    time.sleep(0.2)                                            # monotonic() ticks every ~16 ms on Windows: wait well past the pause
    assert f.hold_bound()["A"]["attempts"] == 2                # second try failed, pause doubled
    time.sleep(0.3)
    st = f.hold_bound()["A"]
    assert st["state"] == "open" and st["error"] is None and tries["n"] == 3
    assert [e for e, _ in f.events] == ["fleet.camera_reopened"] and f.events[0][1]["attempts"] == 2


def test_unbound_cameras_are_left_alone_and_unbinding_forgets_the_state():
    f = bare([binding("A")], Handle)
    other = Handle("X")
    f._handles["X"] = other
    f.hold_bound()
    assert [s for s, _ in f.opens] == ["A"] and not other.closed
    f._state.bindings.clear()
    assert f.hold_bound() == {}


def test_a_picture_of_a_bound_camera_keeps_it_open_but_not_of_an_unbound_one():
    f = bare([binding("A")], Handle)
    f.SNAPSHOT_TIMEOUT_MS = 100
    frame = FleetServiceImpl.snapshot(f, "A")
    assert frame.camera_serial == "A" and "A" in f._handles and not f._handles["A"].closed
    frame = FleetServiceImpl.snapshot(f, "B")                  # not bound: a temporary handle, closed afterwards
    assert frame.camera_serial == "B" and "B" not in f._handles


def test_the_keeper_runs_at_once_then_every_interval_and_stops():
    calls = []
    stop = start_camera_keeper(SimpleNamespace(fleet=SimpleNamespace(hold_bound=lambda: calls.append(1))),
                               interval_s=0.02)
    assert stop is not None
    t0 = time.monotonic()
    while len(calls) < 3 and time.monotonic() - t0 < 2:
        time.sleep(0.01)
    stop.set()
    assert len(calls) >= 3
    assert start_camera_keeper(SimpleNamespace(fleet=SimpleNamespace())) is None


def test_a_failing_pass_does_not_end_the_keeper():
    calls = []

    def bad() -> None:
        calls.append(1)
        raise RuntimeError("boom")

    stop = start_camera_keeper(SimpleNamespace(fleet=SimpleNamespace(hold_bound=bad)), interval_s=0.02)
    t0 = time.monotonic()
    while len(calls) < 2 and time.monotonic() - t0 < 2:
        time.sleep(0.01)
    stop.set()
    assert len(calls) >= 2
