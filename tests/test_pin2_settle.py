"""Lane PIN2: the station judges a picture made WITH the settings it just restored (2026-11-26).

Live 2026-11-25 23:04-23:05 (station 00b0e4f, No.102 in Test mode): lane PIN's proof changed the HD Camera's exposure
from outside (31250 -> 7812.5 us). The per-trigger check found it and wrote it back (camera_check 16.7 ms, audited),
the grab came 19 ms later - and result #972 was judged on a picture still made with the dark exposure (paint L 6.1
instead of ~26.5, NG "Colour not identified: dE00 16.09"). A USB camera applies a control write a few frames later.

These tests run the real USB handle (acquisition/uvc.py) on the fake DirectShow layer of lane PIN with a stream whose
pictures follow the camera's exposure only N frames after a write, and check: the judged picture has the restored
brightness (after a restore, a full write after a reopen, a program switch, the return home), the wait is a timing
(settings_settle), a camera that never applies it is NOT EVALUATED, and there is no wait when nothing was written.
"""
from __future__ import annotations

import math
import statistics
import threading
import time
from collections import deque
from datetime import date
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from clcvision.acquisition import dshow, uvc
from clcvision.model.camera import CameraIdentity, IdentityStrength
from clcvision.runtime.station import _Run
from tests.test_pin_station import (PATH, SERIAL, Audit, PinFleet, Store, _program, _restored_audits, _station,
                                    _taught, world)  # noqa: F401 - world is a fixture

PERIOD_S = 0.02            # 50 frames per second (the real HD Camera: 30; faster keeps the tests short)


def level_for(c: dict[str, list[int]]) -> float:
    """The fake scene: the picture level follows exposure^0.5 (15625 us -> 40) plus the brightness control."""
    exp_us = 1e6 * math.pow(2.0, c["ExposureTime"][5])
    return float(min(250.0, max(0.0, 40.0 * math.sqrt(exp_us / 15625.0) + 0.5 * c["Brightness"][5])))


class DelayedCap:
    """A USB stream whose pictures show the camera's controls only `delay` frames after they changed (the frames
    already on their way keep the old exposure). frozen: the camera stops applying changes at all."""

    def __init__(self, world: Any, delay: int = 4) -> None:
        self.w, self.delay = world, delay
        self.fifo: deque[float] = deque(maxlen=64)
        self.frozen: float | None = None
        self.reads = 0

    def isOpened(self):
        return True

    def get(self, prop):
        return 0.0

    def set(self, prop, value):
        return True

    def read(self):
        time.sleep(PERIOD_S)
        self.reads += 1
        self.fifo.append(level_for(self.w.cam.c))
        lv = self.frozen if self.frozen is not None else self.fifo[max(0, len(self.fifo) - 1 - self.delay)]
        return True, np.full((48, 64, 3), int(round(lv)), np.uint8)

    def release(self):
        pass


class SettleFleet(PinFleet):
    """PinFleet + the calls of the trigger path (fleet.grab, fleet.settle_imaging), on the real USB handle."""

    def grab(self, station: str, role: str, timeout_ms: int = 1000) -> Any:
        return self.h.grab(timeout_ms)

    def settle_imaging(self, station: str, role: str, budget_s: float | None = None) -> Any:
        return self.h.settle_imaging() if budget_s is None else self.h.settle_imaging(budget_s)


def _handle(cap: Any) -> uvc.UVCStreamHandle:
    ident = CameraIdentity(serial=SERIAL, vendor="ValueHD", model="HD Camera", driver_id="uvc", interface=PATH,
                           strength=IdentityStrength.WEAK, production_allowed=False)
    return uvc.UVCStreamHandle(ident, cap, 1, PATH, "HD Camera", [], factory=lambda index: cap)


@pytest.fixture
def cam(world):
    cap = DelayedCap(world, delay=4)
    h = _handle(cap)
    assert h.latest(2000) is not None
    yield SimpleNamespace(world=world, cap=cap, h=h)
    h.close()


def _run() -> _Run:
    return _Run(iid=1, started="", t0=time.perf_counter(), day=date.today(), part_seq=0, variant=0, is_test=True,
                challenge_part=None, source="test")


def _trigger_station(st: Any) -> Any:
    """The station's real trigger path (_acquire_and_execute) with the engine and the evidence stubbed: returns the
    pictures the engine got to judge, or ("NOT EVALUATED", reasons, pictures)."""
    st._lock = threading.Lock()
    st._listeners = []
    st._pool = None
    st._wait_home = lambda aims, program=None: []
    st._execute = lambda run, program, images, budget: {"judged": images, "timings": dict(run.timings)}
    st._save_evidence = lambda run, program, result, images: {"not_evaluated": result, "images": images,
                                                              "timings": dict(run.timings)}
    st._not_evaluated = lambda run, program, reasons: list(reasons)
    return st


def _trigger(st: Any, prog: Any) -> dict[str, Any]:
    run = _run()
    run.identified = True                       # no part identification in these tests
    return st._acquire_and_execute(run, prog, "production", "test")


def _level(img: np.ndarray) -> float:
    return float(img.mean())


def _wait_level(h: Any, want: float, tol: float = 1.0, timeout_s: float = 2.0) -> float:
    t_end = time.monotonic() + timeout_s
    while time.monotonic() < t_end:
        f = h.latest(500)
        if f is not None and abs(_level(f.image) - want) <= tol:
            return _level(f.image)
        time.sleep(PERIOD_S)
    raise AssertionError(f"the stream never showed level {want}")


def _prog(h: Any, **extra: Any) -> Any:
    prog = _program(_taught(h), **extra)
    prog.max_cycle_ms = 3000
    prog.tools = []
    return prog


# ---------------------------------------------------------------------------------------------------------- tests
def test_the_fake_camera_reproduces_the_live_bug_without_the_wait(cam):
    """Control: on this camera the old order (restore, then the 2-fresh-frames grab) judges the dark picture."""
    fleet = SettleFleet(cam.h)
    st = _station(fleet)
    prog = _prog(cam.h)
    assert st._ensure_profiles(prog, "test") == []
    _wait_level(cam.h, 40.0)
    cam.world.outside("ExposureTime", -8)                 # 1/4 of the exposure, from outside (prove_live)
    _wait_level(cam.h, 20.0)
    assert st._ensure_profiles(prog, "test") == []        # restored ...
    assert cam.world.cam.c["ExposureTime"][5] == -6
    frame = cam.h.grab(1000)                               # ... and grabbed at once, as on the live station
    assert _level(frame.image) == pytest.approx(20.0, abs=1.0), "the delayed camera must show the old picture"


def test_after_a_restore_the_judged_picture_has_the_restored_brightness(cam):
    audit = Audit()
    fleet = SettleFleet(cam.h)
    st = _trigger_station(_station(fleet, audit=audit))
    prog = _prog(cam.h)
    first = _trigger(st, prog)                             # full write of the taught settings (nothing changed)
    assert _level(first["judged"]["main"]) == pytest.approx(40.0, abs=1.0)
    _wait_level(cam.h, 40.0)
    normal = _trigger(st, prog)                            # a normal trigger just before
    assert "settings_settle" not in normal["timings"]
    cam.world.outside("ExposureTime", -8)
    _wait_level(cam.h, 20.0)
    out = _trigger(st, prog)                               # the proof trigger
    assert "judged" in out, out
    got = _level(out["judged"]["main"])
    assert got == pytest.approx(_level(normal["judged"]["main"]), abs=1.5), "judged a picture made before the restore"
    t = out["timings"]
    assert 0.0 < t["settings_settle"] < 1500.0
    # what was waited for: exposure (15.6 ms) + 2 frame periods + the camera's 4-frame delay, about 0.1-0.4 s here
    assert t["settings_settle"] >= 1000.0 * (0.0156 + 2 * PERIOD_S)
    assert _restored_audits(audit)[-1]["changes"]["ExposureTime"] == pytest.approx([15625.0, 3906.25], abs=0.1)
    print(f"restore: camera_check {t.get('camera_check')} ms, settings_settle {t['settings_settle']} ms, "
          f"grab {t['grab']} ms, level {got:.1f}")


def test_a_brightness_restore_waits_for_a_steady_picture(cam):
    fleet = SettleFleet(cam.h)
    st = _trigger_station(_station(fleet))
    prog = _prog(cam.h)
    _trigger(st, prog)
    _wait_level(cam.h, 40.0)
    cam.world.outside("Brightness", 40)                    # +20 levels, from outside
    _wait_level(cam.h, 60.0)
    out = _trigger(st, prog)
    assert _level(out["judged"]["main"]) == pytest.approx(40.0, abs=1.0)
    assert "settings_settle" in out["timings"]


def test_no_wait_and_no_timing_when_nothing_was_written(cam):
    fleet = SettleFleet(cam.h)
    st = _trigger_station(_station(fleet))
    prog = _prog(cam.h)
    _trigger(st, prog)
    _wait_level(cam.h, 40.0)
    costs = []
    for _ in range(15):
        out = _trigger(st, prog)
        assert "settings_settle" not in out["timings"]
        assert _level(out["judged"]["main"]) == pytest.approx(40.0, abs=1.0)
        t0 = time.perf_counter()
        assert cam.h.settle_imaging() is None
        costs.append((time.perf_counter() - t0) * 1000.0)
    assert statistics.median(costs) < 2.0, costs
    # a write of the values the camera already has changes no picture: no wait either
    cam.h.restore_controls({"ExposureAuto": "Off", "ExposureTime": 15625.0, "Brightness": 0})
    assert cam.h.settle_imaging() is None


def test_a_full_write_after_a_reopen_waits_for_the_new_picture_and_names_the_change(cam):
    store, audit = Store(), Audit()
    fleet = SettleFleet(cam.h)
    st = _trigger_station(_station(fleet, store=store, audit=audit))
    prog = _prog(cam.h)
    _trigger(st, prog)
    _wait_level(cam.h, 40.0)
    cam.world.outside("ExposureTime", -4)                  # 4x brighter, while the camera was being reopened
    _wait_level(cam.h, 80.0)
    fleet.gen += 1                                         # the keeper reopened it: written in full
    n = len(fleet.writes)
    out = _trigger(st, prog)
    assert len(fleet.writes) > n
    assert _level(out["judged"]["main"]) == pytest.approx(40.0, abs=1.0)
    assert "settings_settle" in out["timings"]
    assert _restored_audits(audit)[-1]["changes"]["ExposureTime"] == [15625.0, 62500.0]


def test_a_program_switch_waits_for_the_new_exposure_and_is_not_an_outside_change(cam):
    audit = Audit()
    fleet = SettleFleet(cam.h)
    st = _trigger_station(_station(fleet, audit=audit))
    a = _prog(cam.h)
    _trigger(st, a)
    _wait_level(cam.h, 40.0)
    b = _prog(cam.h, number=103)
    b.cameras[0].features["ExposureTime"] = 62500.0         # program No.103 is taught 4x brighter
    out = _trigger(st, b)
    assert _level(out["judged"]["main"]) == pytest.approx(80.0, abs=1.5)
    assert "settings_settle" in out["timings"]
    assert _restored_audits(audit) == []
    back = _trigger(st, a)                                  # and back
    assert _level(back["judged"]["main"]) == pytest.approx(40.0, abs=1.0)


def test_a_camera_that_never_applies_the_setting_is_not_evaluated_never_judged(cam):
    fleet = SettleFleet(cam.h)
    st = _trigger_station(_station(fleet))
    prog = _prog(cam.h)
    _trigger(st, prog)
    _wait_level(cam.h, 40.0)
    cam.world.outside("ExposureTime", -8)
    _wait_level(cam.h, 20.0)
    cam.cap.frozen = 20.0                                   # the picture stays dark whatever is written
    t0 = time.perf_counter()
    out = _trigger(st, prog)
    took = (time.perf_counter() - t0) * 1000.0
    assert "not_evaluated" in out, "a picture made before the restore was judged"
    reasons = out["not_evaluated"]
    assert reasons[0].code == 2002 and "had not applied its new settings (ExposureTime)" in reasons[0].text
    assert "not judged" in reasons[0].text and reasons[0].role == "main"
    assert 1400.0 <= out["timings"]["settings_settle"] <= 2600.0      # bounded: 1.5 s
    assert took < 4000.0


def test_the_return_home_of_a_pinned_role_puts_back_an_outside_change_and_it_is_named(cam):
    """aim.wait_home writes the overview's features (for a pinned role: its imaging too) before the station's check:
    the check then finds nothing, but the driver knows what the write replaced."""
    audit = Audit()
    fleet = SettleFleet(cam.h)
    st = _trigger_station(_station(fleet, audit=audit))
    prog = _prog(cam.h)
    _trigger(st, prog)
    _wait_level(cam.h, 40.0)
    cam.world.outside("ExposureTime", -8)
    _wait_level(cam.h, 20.0)
    from clcvision.model.camera import CameraProfile
    from clcvision.runtime.aim import home_controls

    def home(aims, program=None):                          # what AimShooter._confirm_home writes
        fleet.apply_profile("s1", "main", CameraProfile(role="main", imaging_class="dev",
                                                       features=home_controls(program.cameras[0].features)))
        return []
    st._wait_home = home
    out = _trigger(st, prog)
    assert _level(out["judged"]["main"]) == pytest.approx(40.0, abs=1.0)
    assert fleet.restores == []                             # the check found nothing left to restore
    audits = _restored_audits(audit)
    assert len(audits) == 1 and audits[0]["changes"]["ExposureTime"] == pytest.approx([15625.0, 3906.25], abs=0.1)
    assert "ExposureTime 15625 (found 3906" in st.camera_notice()["text"]


def test_after_a_restart_with_nothing_remembered_the_change_is_named_against_the_station_default(cam):
    """Live #961: the first trigger after the restart that deployed lane PIN put an outside exposure back without
    naming it - nothing was remembered yet. The camera's station default (its own state at the first open) is the
    reference then, for the settings the role takes from it."""
    default = {"ExposureAuto": "Off", "ExposureTime": 15625.0, "Brightness": 0, "Gain": 0, "Contrast": 50}
    store, audit = Store(), Audit()
    fleet = SettleFleet(cam.h, default=default)
    cam.world.outside("ExposureTime", -8)                   # changed from outside before the first trigger
    _wait_level(cam.h, 20.0)
    st = _trigger_station(_station(fleet, store=store, audit=audit))
    prog = _prog(cam.h)                                     # a program without its own imaging (No.102 before rebuild)
    prog.cameras[0].features = {"Pan": 0, "Tilt": 0, "Zoom": 0, "FocusAuto": "Continuous"}
    out = _trigger(st, prog)
    assert _level(out["judged"]["main"]) == pytest.approx(40.0, abs=1.0)
    audits = _restored_audits(audit)
    assert len(audits) == 1 and set(audits[0]["changes"]) == {"ExposureTime"}
    assert audits[0]["changes"]["ExposureTime"] == pytest.approx([15625.0, 3906.25], abs=0.1)
    assert "ExposureTime 15625 (found 3906" in st.camera_notice()["text"]


def test_a_change_by_hand_is_never_named_against_the_station_default(cam):
    default = {"ExposureAuto": "Off", "ExposureTime": 15625.0, "Brightness": 0}
    store, audit = Store(), Audit()
    fleet = SettleFleet(cam.h, default=default)
    st = _trigger_station(_station(fleet, store=store, audit=audit))
    st.forget_camera_settings()                             # the Cameras page: a hand change follows
    cam.world.outside("ExposureTime", -8)
    _wait_level(cam.h, 20.0)
    st2 = _trigger_station(_station(fleet, store=store, audit=audit))   # even after a restart
    prog = _prog(cam.h)
    prog.cameras[0].features = {"Pan": 0, "Tilt": 0, "Zoom": 0, "FocusAuto": "Continuous"}
    out = _trigger(st2, prog)
    assert _level(out["judged"]["main"]) == pytest.approx(40.0, abs=1.0)
    assert _restored_audits(audit) == []


def test_a_triggered_camera_without_a_stream_is_not_waited_for():
    """GigE Vision / GenTL / pylon handles write with acquisition stopped and grab with a software trigger: every
    picture is exposed after the write. Their handles have no settle_imaging: no wait, no timing key."""
    class Triggered:
        def __init__(self):
            self.writes = []

        def binding(self, station, role):
            return SimpleNamespace(serial="CAM-1", driver_id="gige")

        def apply_profile(self, station, role, profile):
            self.writes.append(dict(profile.features))
            return SimpleNamespace(ok=True, mismatches={}, read_back=dict(profile.features))

        def settle_imaging(self, station, role, budget_s=None):
            return None                                     # FleetService: the handle has no settle_imaging

        def grab(self, station, role, timeout_ms=1000):
            from clcvision.acquisition.base import Frame, FrameStatus
            return Frame(image=np.full((8, 8), 40, np.uint8), frame_id=1, timestamp_ns=time.time_ns(),
                         camera_serial="CAM-1", status=FrameStatus.OK, settings_hash="h", meta={})

    st = _trigger_station(_station(Triggered()))
    prog = _program({"ExposureTime": 800.0, "Gain": 6.0})
    prog.max_cycle_ms, prog.tools = 3000, []
    out = _trigger(st, prog)
    assert "judged" in out and "settings_settle" not in out["timings"]


def test_the_fleet_asks_the_open_handle_and_never_waits_for_handles_without_it(tmp_path):
    from tests.test_fix_fleet import CtlDriver, CtlHandle, free_main, profile
    from tests.test_fleet_service import STATION, make

    class StreamHandle(CtlHandle):
        asked = 0

        def settle_imaging(self, budget_s=uvc.SETTLE_BUDGET_S):
            StreamHandle.asked += 1
            return {"settled": True, "waited_ms": 12.0, "changes": {"Gain": [1.0, 2.0, 0]}, "budget": budget_s}

    class StreamDriver(CtlDriver):
        handle_cls = CtlHandle

        def open(self, serial):
            self.opens += 1
            return self.handle_cls(self, self.identity(serial))

    drv = StreamDriver()
    fleet, _, _, _ = make(tmp_path, drv)
    try:
        fleet.discover()
        free_main(fleet)
        fleet.bind(STATION, "main", "CAM-A", "eng")
        assert fleet.settle_imaging(STATION, "main") is None              # not open: nothing to wait for
        fleet.apply_profile(STATION, "main", profile({"Gain": 2.0}))
        assert fleet.settle_imaging(STATION, "main") is None              # a handle without a stream: no wait
        fleet.close_all()
        drv.handle_cls = StreamHandle
        fleet.apply_profile(STATION, "main", profile({"Gain": 2.0}))
        got = fleet.settle_imaging(STATION, "main", 0.5)
        assert got["settled"] and got["budget"] == 0.5 and StreamHandle.asked == 1
    finally:
        fleet.close_all()


def test_the_dshow_layer_keeps_the_state_before_a_write_without_an_extra_camera_call(world):
    dshow.forget()
    dshow.get_controls(PATH)
    gets = world.gets
    dshow.set_controls(PATH, {"ExposureAuto": "Off", "ExposureTime": 62500.0})
    before = dshow.pop_before(PATH)
    assert before["ExposureTime"]["value"] == -6 and world.cam.c["ExposureTime"][5] == -4
    assert dshow.pop_before(PATH) is None                  # once
    # same Get count as before lane PIN2: one full read before the writes, one after (lane DSHOW's rule)
    n = len(world.cam.c)
    assert world.gets - gets == 2 * n
