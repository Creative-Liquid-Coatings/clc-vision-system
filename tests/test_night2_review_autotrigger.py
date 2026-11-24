"""Lane REVIEW (night 2, 2026-11-23): tests for the automatic trigger, written against commit 28b1077 (all failed there; fixed
by the lead the same night). Merged by Jarvis; the stub trigger takes the real station's test keyword.

Run from the repository root (clcvision imports from the current directory):
    python -m pytest -o addopts="" -q -p no:cacheprovider <this file>
Each test states the behaviour Casey's rule needs; each fails on 28b1077 (see REPORT.md for the trace and fix).
"""
from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("CLCV_DEV_CAMERAS", "1")          # as tests/conftest.py does for the repository's own tests

import cv2
import numpy as np
import pytest

from clcvision.acquisition.base import Frame, FrameStatus
from clcvision.runtime import autotrigger as AT
from clcvision.runtime.services import ServiceError
from tests.test_runtime_aim import make_station, settings_program, world  # noqa: F401 (fixture)

DATA = Path(__file__).resolve().parent / "fixtures" / "night2_review"
LOOK_TIMEOUT_MS = 3000          # AutoTrigger._grab asks the fleet with this timeout; inspections use max_cycle_ms


# ---------------------------------------------------------------------------------------------- pictures
def holder(gain: float = 1.0, seed: int = 0) -> np.ndarray:
    """Same synthetic empty holder as tests/test_night2_station.py."""
    img = np.full((360, 640, 3), 70, np.float32)
    for x in range(0, 640, 80):
        img[:, x:x + 12] = 120
    cv2.rectangle(img, (40, 40), (600, 320), (160, 160, 160), 6)
    img += np.random.default_rng(seed).normal(0, 2, img.shape)
    return np.clip(img * gain, 0, 255).astype(np.uint8)


def with_part(x: int = 200, seed: int = 0, dark: bool = True) -> np.ndarray:
    img = holder(seed=seed)
    cv2.rectangle(img, (x, 110), (x + 230, 250), (25, 25, 25) if dark else (235, 235, 235), -1)
    return img


def gain(img: np.ndarray, k: float) -> np.ndarray:
    """Another exposure: the sensor clips at 255."""
    return np.clip(img.astype(np.float32) * k, 0, 255).astype(np.uint8)


class StubStation:
    """The station surface AutoTrigger uses (as in tests/test_night2_station.py), with frames from a callable."""

    def __init__(self) -> None:
        self.mode, self.busy, self.station_id, self.serial = "test", False, "s1", "CAM-1"
        self._trigger_lock = threading.Lock()
        self._fleet = self
        self.frames: list[np.ndarray] = []
        self.next_frame = None                      # optional callable: () -> image, used when frames is empty
        self.looks = 0
        self.triggers: list[tuple[str, str]] = []
        self._audit = SimpleNamespace(log=lambda action, user, data: None)
        self._clock = lambda: datetime(2026, 11, 23, 22, 0, tzinfo=timezone.utc)

    def grab(self, station_id: str, role: str, timeout_ms: int = 0) -> SimpleNamespace:
        self.looks += 1
        image = self.frames.pop(0) if self.frames else self.next_frame()
        return SimpleNamespace(image=image, camera_serial=self.serial)

    def binding(self, station_id: str, role: str) -> SimpleNamespace:
        return SimpleNamespace(serial=self.serial)

    def watch_role(self) -> str:
        return "main"

    def trigger(self, *, source: str, user: str, test: bool = False) -> None:
        self.triggers.append((source, user))

    def _emit_status(self) -> None:
        pass


def stepped(tmp_path: Path, st: object) -> tuple[AT.AutoTrigger, list[float]]:
    """An AutoTrigger whose clock moves one second per look; its thread never looks on its own (period 60 s)."""
    now = [0.0]

    def clock() -> float:
        now[0] += 1.0
        return now[0]
    return AT.AutoTrigger(st, tmp_path, clock=clock, period_s=60), now


# ---------------------------------------------------------------------------------------------- F1 (High)
def test_a_part_swapped_while_the_station_inspects_gets_its_own_inspection(tmp_path):
    """The station does not look while it inspects (busy). An operator who takes part A out and puts part B in during
    that time - quick hands, a 1-2 s cycle - never shows the watcher an empty holder: B is never inspected while the
    Run screen still shows A's judgement. Expected: a picture that changed since the inspection is a new part."""
    st = StubStation()
    at, _ = stepped(tmp_path, st)
    st.frames = [holder()]
    at.teach_reference("tech")
    at.enable(True, "tech")
    st.frames = [holder(seed=s) for s in range(1, 3)] + [with_part(200, seed=s) for s in range(3, 9)]
    while st.frames:
        at.tick()
    assert len(st.triggers) == 1                                       # part A inspected
    # part A taken out and the white part B put in during the inspection: the next looks only ever see B
    st.frames = [with_part(330, seed=s, dark=False) for s in range(20, 32)]
    while st.frames:
        at.tick()
    state = at.status()["state"]
    at.stop()
    assert len(st.triggers) == 2, f"part B was never inspected; watcher state {state!r}"


# ---------------------------------------------------------------------------------------------- F3 (Medium)
def test_the_auto_trigger_never_starts_a_production_inspection(make_station, tmp_path):
    """tick() checks the mode before its look and _fire() triggers without checking again. The station switching to
    Production while the look runs (a grab takes 30-130 ms on the UVC camera; up to 3 s on a timeout) gives a
    Production inspection triggered by the watcher. Expected: an automatic trigger is always a TEST result."""
    rig = make_station(world(), settings_program(max_cycle_ms=5000))
    look = {"image": holder(), "switch": False}
    inspect_grab = rig.fleet.grab

    def grab(station: str, role: str, timeout_ms: int = 1000) -> Frame:
        if timeout_ms != LOOK_TIMEOUT_MS:
            return inspect_grab(station, role, timeout_ms)
        if look["switch"]:
            look["switch"] = False
            rig.station.set_mode("production", "shift-lead")           # at this moment, from the Run page
        return Frame(look["image"].copy(), 1, 0, "PTZ0001", FrameStatus.OK, settings_hash="h")
    rig.fleet.grab = grab
    at, _ = stepped(tmp_path / "at", rig.station)
    rig.station.auto_trigger = at
    at.teach_reference("tech")
    at.enable(True, "tech")
    look["image"] = with_part(200)
    at.tick()                                                          # a part arrives
    at.tick()                                                          # still
    look["switch"] = True
    at.tick()                                                          # still long enough: inspect
    at.stop()
    auto = [r for r in rig.station.results(20) if r.source == "auto"]
    assert all(r.is_test for r in auto), [(r.inspection_id, r.is_test, r.total.name) for r in auto]


def test_a_manual_trigger_is_not_refused_while_the_watcher_only_looks(make_station, tmp_path):
    """AutoTrigger._grab holds the station's trigger lock for the whole look, so trigger() (Run page button, PLC)
    answers 'busy: An inspection is already running' although none runs (estimate: about 15-40 % of the time at 5 looks/s)."""
    rig = make_station(world(), settings_program(max_cycle_ms=5000))
    out: dict[str, object] = {}
    look = {"manual": False}
    inspect_grab = rig.fleet.grab

    def manual() -> None:
        try:
            out["result"] = rig.station.trigger(user="operator")
        except ServiceError as exc:
            out["error"] = exc

    def grab(station: str, role: str, timeout_ms: int = 1000) -> Frame:
        if timeout_ms != LOOK_TIMEOUT_MS:
            return inspect_grab(station, role, timeout_ms)
        if look["manual"]:
            look["manual"] = False
            t = threading.Thread(target=manual)                        # the operator presses Trigger now
            t.start()
            t.join(20)
        return Frame(holder(), 1, 0, "PTZ0001", FrameStatus.OK, settings_hash="h")
    rig.fleet.grab = grab
    at, _ = stepped(tmp_path / "at", rig.station)
    rig.station.auto_trigger = at
    at.teach_reference("tech")
    at.enable(True, "tech")
    look["manual"] = True
    at.tick()
    at.stop()
    assert "error" not in out, f"manual trigger refused: {getattr(out.get('error'), 'message', '')}"
    assert "result" in out


# ---------------------------------------------------------------------------------------------- F4 (Medium)
def test_switching_off_and_on_during_a_look_leaves_a_thread_that_watches(tmp_path):
    """enable(False) sets the stop event; enable(True) finds the old thread still alive (inside a look or an
    inspection) and starts none, and the old thread then exits on the stop event that was never replaced: the
    status says ON, nothing is watched, no part is inspected."""
    st = StubStation()
    st.frames = [holder()]
    at = AT.AutoTrigger(st, tmp_path, period_s=0.02)
    at.teach_reference("tech")
    in_look, release = threading.Event(), threading.Event()
    first = [True]

    def frame() -> np.ndarray:
        if first[0]:
            first[0] = False
            in_look.set()
            release.wait(5)                                             # a slow look (or an inspection)
        return holder()
    st.next_frame = frame
    at.enable(True, "tech")
    assert in_look.wait(5)
    at.enable(False, "tech")
    at.enable(True, "tech")                                             # quickly back on (or Test -> Prod -> Test)
    release.set()
    time.sleep(0.4)
    looks = st.looks
    time.sleep(0.4)
    alive = at._thread is not None and at._thread.is_alive()
    at.stop()
    assert at.status()["enabled"] is False                              # stop() switched it off
    assert alive and st.looks > looks, "the automatic trigger is ON but nothing watches the holder"


# ---------------------------------------------------------------------------------------------- F5 (Medium)
@pytest.mark.parametrize("k", [3.0, 4.0])
def test_the_empty_holder_under_a_brighter_program_still_looks_empty(k):
    """Real pixels: the empty right-hand side of evidence 539-761's scene (r521: shelves, white holder grid; no part),
    reduced. The white and the black program may write exposures 2-4x apart; the commit's own test checks 1.4x on
    an unclipped synthetic scene only. Measured: x2 0.018, x3 0.026 (> REMOVED_SHARE 0.02), x4 0.066 (> PRESENT_SHARE
    0.04: an empty holder taken for a part)."""
    scene = cv2.imread(str(DATA / "holder_scene_r521_right.png"), cv2.IMREAD_COLOR)
    assert scene is not None
    share = AT.changed_share(AT.small_view(gain(scene, k)), AT.small_view(scene))
    assert share <= AT.REMOVED_SHARE, f"x{k}: {share:.4f} of the empty holder counts as changed"


def test_after_a_switch_to_a_brighter_program_the_next_part_is_still_inspected():
    """The sequence behind the numbers above: empty holder taught under the white program; a black part arrives, is
    inspected, the test set switches to the black program (3x exposure), the part is taken away - the watcher never
    sees the empty holder as empty and the next part is never inspected."""
    scene = cv2.imread(str(DATA / "holder_scene_r521_right.png"), cv2.IMREAD_COLOR)
    h, w = scene.shape[:2]
    part = scene.copy()
    cv2.rectangle(part, (w // 5, h // 4), (4 * w // 5, 3 * h // 4), (30, 30, 30), -1)
    watcher = AT.Watcher(AT.small_view(scene))
    t = [0.0]

    def feed(img: np.ndarray) -> bool:
        t[0] += 0.2
        return watcher.step(AT.small_view(img), t[0])
    assert [feed(part) for _ in range(8)].count(True) == 1
    for _ in range(6):                                                  # taken away; camera now at the black exposure
        feed(gain(scene, 3.0))
    assert watcher.state == "empty", f"state {watcher.state!r}, change {watcher.last_share:.4f}"


# ---------------------------------------------------------------------------------------------- F7 (Low)
def test_a_camera_that_gives_no_picture_is_shown_not_silently_ignored(tmp_path):
    """fleet.grab never raises for a camera problem: it returns a failed frame with an empty image. tick() then
    returns quietly, the status stays 'empty' without a message, and parts are never inspected."""
    st = StubStation()
    at, _ = stepped(tmp_path, st)
    st.frames = [holder()]
    at.teach_reference("tech")
    at.enable(True, "tech")
    st.next_frame = lambda: np.zeros((0, 0), np.uint8)                  # unplugged / timed out
    for _ in range(25):                                                 # 5 s of looks
        at.tick()
    s = at.status()
    at.stop()
    assert s["state"] == "error" and s["message"], s


def test_a_camera_swapped_while_watching_does_not_use_the_old_empty_holder(tmp_path):
    """The camera check runs only in enable(). Another camera bound while it is on (Cameras page: replace camera) is
    compared with the old camera's empty holder."""
    st = StubStation()
    at, _ = stepped(tmp_path, st)
    st.frames = [holder()]
    at.teach_reference("tech")
    at.enable(True, "tech")
    st.serial = "CAM-2"
    st.frames = [with_part(200, seed=s) for s in range(1, 8)]
    for _ in range(7):                       # (lead) bounded: switched off at the first look, it looks no more
        at.tick()
    s = at.status()
    at.stop()
    assert st.triggers == [] and "camera" in s["message"].lower(), (st.triggers, s)
