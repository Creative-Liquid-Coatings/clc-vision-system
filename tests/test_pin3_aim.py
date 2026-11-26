"""Lane PIN3: the station's own aimed close-ups are judged on pictures made WITH the settings it wrote (2026-11-26).

Lane PIN2 made the station wait, after an imaging write (exposure, gain, white balance, brightness), for frames the
camera made after it applied the write - for the overview roles. The aimed close-ups (runtime/aim.py) write too: the
move carries the shot's own AimSpec.features (a close-up exposure or gain), and the return home writes the overview's
imaging back. These tests run the station's real trigger path (_acquire_and_execute with the real AimShooter and the
real USB handle, acquisition/uvc.py) on lane PIN's fake DirectShow layer driving the PTZ simulator (ptz/sim.py), with a
stream whose pictures show the camera's imaging controls only N frames after they changed. Every frame carries a marker
(pixel 0,0) naming the imaging state it was made with, so a test knows exactly which settings a judged picture had.

Also: gain / brightness / white balance changes must move the picture their way (PIN2 checked only exposure), an
outside write and the station's write within one frame are written again once before NOT EVALUATED, no wait and no
timing key when nothing changed, and a triggered camera (GigE Vision-like, no settle_imaging) is not waited for.
"""
from __future__ import annotations

import math
import threading
import time
from collections import deque
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from clcvision import engine
from clcvision.acquisition import dshow, uvc
from clcvision.fleet import imaging as pin
from clcvision.model.camera import Binding, BindingState, CameraIdentity, IdentityStrength
from clcvision.model.geometry import Pose2D
from clcvision.model.program import AimSpec, CameraRole, Program
from clcvision.model.results import ToolResult
from clcvision.model.status import ToolStatus
from clcvision.ptz.geometry import RAD
from clcvision.ptz.sim import PtzSimDriver, real_like, shared_scene
from clcvision.runtime.aim import AimShooter
from clcvision.runtime.station import StationServiceImpl, _Run
from clcvision.testing.programs import roi_rect, tool
from clcvision.tools import base as tool_base
from tests.test_pin_station import Audit, Store

W, H, FPS = 640, 360, 30.0
SERIAL = "UVC-PTZ3"
PATH = r"\\?\usb#vid_2e7e&pid_085c&mi_00#pin3&0&0000#{65e8773d-8f56-11d0-a3b9-00a0c9223196}\global"
HOME = (-10, -15, 2000)
LABEL_DEG = (-17.4, -16.3)
STICKER_DEG = (-6.0, -11.0)
ZOOM = 4000
LATENCY = 0.5        # the PTZ command delay of the simulated head (live HD Camera: 0.854 s)
TAUGHT = {"ExposureAuto": "Off", "ExposureTime": 15625.0, "Gain": 0, "Brightness": 0, "BalanceWhiteAuto": "Off",
          "WhiteBalanceTemperature": 4600}


class _Spot:
    """A fixed overview position (as code.find reports the label it found)."""

    def __init__(self, spec: Any) -> None:
        self.spec = spec

    def run(self, ctx: Any) -> ToolResult:
        p = self.spec.params
        return ToolResult(tool_id=self.spec.id, status=ToolStatus.OK, values={"x": p["x"], "y": p["y"]},
                          pose=Pose2D(float(p["x"]), float(p["y"]), 0.0, ctx.px_per_mm))


if "pin3.spot" not in tool_base.registered_types():
    tool_base.register("pin3.spot")(_Spot)


# ------------------------------------------------------------------------------------------- the fake camera
class ProcIface:
    pass


class CamIface:
    pass


def imaging_controls() -> dict[str, list[int]]:
    """The HD Camera's imaging controls: name -> [min, max, step, default, caps, value, flags] (lane PIN's table)."""
    return {"Brightness": [-64, 64, 1, 0, 2, 0, 2], "Contrast": [0, 100, 1, 50, 2, 50, 2],
            "Hue": [-180, 180, 1, 0, 2, 0, 2], "Saturation": [0, 100, 1, 64, 2, 64, 2],
            "Sharpness": [0, 100, 1, 50, 2, 50, 2], "Gamma": [100, 500, 1, 300, 2, 300, 2],
            "WhiteBalanceTemperature": [2800, 6500, 10, 4600, 3, 4600, 2], "BacklightCompensation": [0, 2, 1, 1, 2, 1, 2],
            "Gain": [0, 100, 1, 0, 2, 0, 2], "ExposureTime": [-13, -1, 1, -6, 3, -6, 2]}


class World:
    """DirectShow as the station sees the HD Camera: Pan/Tilt/Zoom/Focus are the PTZ simulator's motors, the imaging
    controls a table. version counts every change of the imaging state (station or outside writes)."""

    def __init__(self, sim: Any = None) -> None:
        self.sim = sim
        self.c = imaging_controls()
        self.version = 0
        self.states: dict[int, dict[str, int]] = {0: self._now()}
        self.held = False                 # outside + station write "within one frame": no frame samples meanwhile
        self.lock = threading.Lock()
        self.sets: list[tuple[str, int, int]] = []

    def _now(self) -> dict[str, int]:
        return {k: int(v[5]) for k, v in self.c.items()} | {"_auto_wb": int(self.c["WhiteBalanceTemperature"][6] == 1)}

    def _changed(self) -> None:
        self.version += 1
        self.states[self.version] = self._now()

    def state(self) -> tuple[int, dict[str, int]]:
        with self.lock:
            return self.version, self.states[self.version]

    def outside(self, name: str, value: int, flags: int = 2) -> None:
        """Another program writes the control through its own DirectShow connection."""
        with self.lock:
            self.c[name][5], self.c[name][6] = int(value), int(flags)
            self._changed()

    def monikers(self):
        return [("HD Camera", PATH)]

    def bag(self, m):
        return m

    def bind(self, m):
        return Filter(self)


class Filter:
    def __init__(self, world: World) -> None:
        self.w = world

    def QueryInterface(self, iface):
        return Ctl(self.w, "image" if iface is ProcIface else "camera")


SIM_KEYS = ("Pan", "Tilt", "Zoom", "Focus")


class Ctl:
    def __init__(self, world: World, group: str) -> None:
        self.w, self.group = world, group

    def _name(self, prop: int) -> str:
        table = dshow.VIDEO_PROC_AMP if self.group == "image" else dshow.CAMERA_CONTROL
        name = next((n for n, p in table.items() if p == prop), None)
        if name is None or (name not in self.w.c and not (name in SIM_KEYS and self.w.sim is not None)):
            raise OSError(-2147023728, "Element not found")
        return name

    def GetRange(self, prop):
        name = self._name(prop)
        if name in SIM_KEYS:
            c = self.w.sim._controls()[name]
            caps = dshow.FLAG_MANUAL | (dshow.FLAG_AUTO if c["auto_capable"] else 0)
            return c["min"], c["max"], c["step"], c["default"], caps
        lo, hi, step, default, caps, _, _ = self.w.c[name]
        return lo, hi, step, default, caps

    def Get(self, prop):
        name = self._name(prop)
        if name in SIM_KEYS:
            c = self.w.sim._controls()[name]
            return c["value"], dshow.FLAG_AUTO if c["auto"] else dshow.FLAG_MANUAL
        c = self.w.c[name]
        return c[5], c[6]

    def Set(self, prop, value, flags):
        name = self._name(prop)
        self.w.sets.append((name, int(value), int(flags)))
        if name in SIM_KEYS:
            feats = {"FocusAuto": "Continuous"} if (name == "Focus" and flags & dshow.FLAG_AUTO) else {name: value}
            self.w.sim.apply_profile(SimpleNamespace(features=feats))
            return
        with self.w.lock:
            c = self.w.c[name]
            if name == "WhiteBalanceTemperature" and flags == dshow.FLAG_MANUAL and c[6] == dshow.FLAG_AUTO:
                value = c[3]                     # auto-WB off resets the temperature (the real quirk)
            if (c[5], c[6]) != (int(value), int(flags)):
                c[5], c[6] = int(value), int(flags)
                self.w._changed()


def develop(img: np.ndarray, st: dict[str, int]) -> np.ndarray:
    """The camera's processing: level ~ exposure^0.5 x (1 + gain/100) + brightness/2; a higher white-balance
    temperature makes the picture warmer (red up, blue down)."""
    k = 0.55 * math.sqrt(2.0 ** (st["ExposureTime"] + 6)) * (1.0 + st["Gain"] / 100.0)
    w = 0.0 if st.get("_auto_wb") else (st["WhiteBalanceTemperature"] - 4600.0) / 4600.0
    gains = np.array([k * (1.0 - 0.6 * w), k, k * (1.0 + 0.6 * w)], np.float32)
    out = img.astype(np.float32) * gains + np.float32(0.5 * st["Brightness"])
    return np.clip(out, 0, 255).astype(np.uint8)


class DelayedCap:
    """cv2.VideoCapture stand-in at FPS: the simulator's picture (or a fixed one) developed with the imaging state of
    'delay' frames ago (frames already on their way keep the old settings). Pixel (0,0) names that state's version.
    frozen: the camera stops applying changes; backwards: it applies gain / white balance the wrong way round."""

    def __init__(self, world: World, delay: int = 4, still: np.ndarray | None = None, fps: float = FPS) -> None:
        self.w, self.delay, self.still = world, delay, still
        self.period = 1.0 / fps
        self.fifo: deque[tuple[int, dict[str, int]]] = deque(maxlen=256)
        self.next = time.monotonic()
        self.frozen: tuple[int, dict[str, int]] | None = None
        self.backwards = False
        self.last: tuple[int, dict[str, int]] | None = None
        self.shown: list[int] = []

    def isOpened(self):
        return True

    def get(self, prop):
        return 0.0

    def set(self, prop, value):
        return True

    def read(self):
        now = time.monotonic()
        if self.next > now:
            time.sleep(self.next - now)
        self.next = max(self.next + self.period, time.monotonic())
        if not self.w.held or self.last is None:
            self.last = self.w.state()
        self.fifo.append(self.last)
        ver, st = self.frozen or self.fifo[max(0, len(self.fifo) - 1 - self.delay)]
        if self.backwards:
            base = self.w.states[0]
            st = {**st, "Gain": 2 * base["Gain"] - st["Gain"],
                  "WhiteBalanceTemperature": 2 * base["WhiteBalanceTemperature"] - st["WhiteBalanceTemperature"]}
        img = self.still if self.still is not None else self.w.sim.cam.render()[0]
        out = develop(img, st)
        out[0, 0] = (ver & 255, (ver >> 8) & 255, 77)
        self.shown.append(ver)
        del self.shown[:-300]
        return True, out

    def release(self):
        pass


def version_of(img: np.ndarray) -> int:
    return int(img[0, 0, 0]) + 256 * int(img[0, 0, 1])


class AimFleet:
    """The fleet calls of the trigger path (fleet/service.py names and contracts) on one real USB handle."""

    def __init__(self, handle: Any, settle: bool = True) -> None:
        self.h = handle
        self.b = Binding("s1", "main", SERIAL, BindingState.VERIFIED, updated_at="2026-11-26T00:00:00+00:00")
        self.writes: list[dict[str, Any]] = []
        self.settle_calls = 0
        self.gen = 1
        if not settle:                      # a fleet / driver without the settle (GigE Vision: triggered grabs)
            self.settle_imaging = None
            self.resettle_imaging = None

    def binding(self, station: str, role: str) -> Any:
        return self.b if role == "main" else None

    def bindings(self) -> list[Any]:
        return [self.b]

    def apply_profile(self, station: str, role: str, profile: Any) -> Any:
        self.writes.append(dict(profile.features))
        return self.h.apply_profile(profile)

    def grab(self, station: str, role: str, timeout_ms: int = 1000) -> Any:
        return self.h.grab(timeout_ms)

    def controls(self, serial: str) -> dict[str, Any]:
        return self.h.controls()

    def settle_imaging(self, station: str, role: str, budget_s: float | None = None) -> Any:
        self.settle_calls += 1
        fn = getattr(self.h, "settle_imaging", None)
        if not callable(fn):
            return None
        return fn() if budget_s is None else fn(budget_s)

    def resettle_imaging(self, station: str, role: str, budget_s: float | None = None) -> Any:
        fn = getattr(self.h, "resettle_imaging", None)
        if not callable(fn):
            return None
        return fn() if budget_s is None else fn(budget_s)

    def camera_epoch(self, serial: str) -> Any:
        return self.gen, getattr(self.h, "reconnects", 0)

    def imaging_readback(self, serial: str, open: bool = False) -> Any:
        fn = getattr(self.h, "imaging_readback", None)
        return fn() if callable(fn) else None

    def restore_imaging(self, station: str, role: str, features: dict[str, Any]) -> Any:
        fn = getattr(self.h, "restore_controls", None)
        return fn(features) if callable(fn) else None

    def station_default_profile(self, station: str, role: str) -> Any:
        return None


def _station(fleet: Any, latency: float = LATENCY) -> StationServiceImpl:
    """The station's real trigger path with the real AimShooter; the engine runs phase 1 (the aim targets), the
    final judgement and the evidence are stubbed: a trigger returns the pictures the engine got to judge."""
    st = object.__new__(StationServiceImpl)
    st._fleet = fleet
    st._station_id = "s1"
    st._aim = AimShooter(fleet, "s1", models=lambda role: SimpleNamespace(calibrated=True,
                                                                           motion={"delay_s": latency}))
    st._store, st._audit = Store(), Audit()
    st._clock = lambda: datetime(2026, 11, 26, 2, 0, tzinfo=UTC)
    st._engine = engine
    st._lock = threading.Lock()
    st._listeners = []
    st._pool = None
    st._execute = lambda run, program, images, budget: {"judged": dict(images), "timings": dict(run.timings)}
    st._save_evidence = lambda run, program, result, images: {"not_evaluated": result, "images": dict(images),
                                                              "timings": dict(run.timings)}
    st._not_evaluated = lambda run, program, reasons: list(reasons)
    return st


def trigger(st: Any, prog: Any) -> dict[str, Any]:
    # a cycle gap like the line's: a trigger within the head's command delay of the last return home finds it not
    # yet moving (aim.py _confirm_home waits without the command delay - reported by lane PIN3, not changed here)
    last = getattr(st, "_pin3_last_end", None)
    if last is not None:
        time.sleep(max(0.0, last + 1.0 - time.monotonic()))
    try:
        return _trigger_once(st, prog)
    finally:
        st._pin3_last_end = time.monotonic()


def _trigger_once(st: Any, prog: Any) -> dict[str, Any]:
    run = _Run(iid=1, started="", t0=time.perf_counter(), day=date.today(), part_seq=0, variant=0, is_test=True,
               challenge_part=None, source="test")
    run.identified = True
    return st._acquire_and_execute(run, prog, "production", "test")


def program(cam: Any, optics: Any, label_features: dict[str, Any] | None = None, number: int = 102,
            sticker: bool = True) -> Program:
    """No.102-like: an overview (home pose, autofocus, the camera's full imaging pinned) and close-ups in one tour."""
    v = cam.view()
    lx, ly, _ = v.to_pixels(*LABEL_DEG)
    sx, sy, _ = v.to_pixels(*STICKER_DEG)
    f0 = optics.f(HOME[2])
    common: dict[str, Any] = {"zoom": ZOOM, "focus": round(optics.sharp_focus(ZOOM) / 50.0) * 50, "focus_span": 0,
                              "focus_step": 50, "pan_px_per_deg": f0 * RAD,
                              "tilt_px_per_deg": -f0 * RAD * optics.tilt_unit, "average": 1, "focus_overshoot": 300,
                              "settle_ms": 100, "max_settle_ms": 8000}
    home = {"Pan": HOME[0], "Tilt": HOME[1], "Zoom": HOME[2], "FocusAuto": "Continuous", **TAUGHT}
    whole = roi_rect((W - 1) / 2.0, (H - 1) / 2.0, W, H)
    tools = [tool("dm_find", "pin3.spot", whole, params={"x": float(lx), "y": float(ly)})]
    cams = [CameraRole(role="main", features=home),
            CameraRole(role="label", aim=AimSpec(target_tool="dm_find", features=dict(label_features or {}),
                                                 **common))]
    if sticker:
        tools.append(tool("sticker_find", "pin3.spot", whole, params={"x": float(sx), "y": float(sy)}))
        cams.append(CameraRole(role="sticker", aim=AimSpec(target_tool="sticker_find", features={}, **common)))
    res = {pin.PIN_KEY: {"rules": pin.RULES, "roles": [c.role for c in cams]}}
    return Program(number=number, name="No.102-like (PTZ simulator, DirectShow path)", max_cycle_ms=60000,
                   cameras=cams, tools=tools, resources=res)


def _identity() -> CameraIdentity:
    return CameraIdentity(serial=SERIAL, vendor="ValueHD", model="HD Camera", driver_id="uvc", interface=PATH,
                          strength=IdentityStrength.WEAK, production_allowed=False)


def _rig(monkeypatch: Any, latency: float = LATENCY) -> SimpleNamespace:
    """The PTZ simulator behind the fake DirectShow layer and the real USB handle; delay = 4 frames by default."""
    optics, motion = real_like(W, H, latency=latency)
    drv = PtzSimDriver(scene=shared_scene(7), width=W, height=H, time_scale=1.0, optics=optics, motion=motion)
    sim = drv.open("PTZSIM-01")
    cam = drv.camera("PTZSIM-01")
    sim.apply_profile(SimpleNamespace(features={"Pan": HOME[0], "Tilt": HOME[1], "Zoom": HOME[2],
                                                "FocusAuto": "Continuous"}))
    world = World(sim)
    monkeypatch.setattr(dshow, "com_init", lambda: None)
    monkeypatch.setattr(dshow, "_interfaces", lambda: (ProcIface, CamIface))
    monkeypatch.setattr(dshow, "_monikers", world.monikers)
    monkeypatch.setattr(dshow, "_read_bag", world.bag)
    monkeypatch.setattr(dshow, "_bind_filter", world.bind)
    dshow.forget()
    cap = DelayedCap(world, delay=4)
    h = uvc.UVCStreamHandle(_identity(), cap, 1, PATH, "HD Camera", [], factory=lambda index: cap)
    assert h.latest(3000) is not None
    time.sleep(latency + 0.8)
    fleet = AimFleet(h)
    return SimpleNamespace(world=world, cap=cap, h=h, sim=sim, cam=cam, optics=optics, fleet=fleet,
                           st=_station(fleet, latency))


@pytest.fixture
def rig(monkeypatch):
    r = _rig(monkeypatch)
    yield r
    r.h.close()
    dshow.forget()


def mean(img: np.ndarray) -> float:
    return float(img[1:, 1:].mean())


def judged(out: dict[str, Any]) -> dict[str, np.ndarray]:
    assert "judged" in out, out.get("not_evaluated")
    return out["judged"]


# ---------------------------------------------------------------------------------------------------- tests
def test_without_the_wait_a_late_camera_gives_a_close_up_made_before_its_own_exposure(rig):
    """Control: a camera that applies a write 90 frames (3 s) late, longer than the whole shot - without the wait
    (lane PIN2's aim: the still picture is the shot) the close-up handed over was made with the old exposure."""
    rig.cap.delay = 90
    rig.st._aim._settle_imaging = lambda role, shot: None          # lane PIN2's aim: no imaging wait
    prog = program(rig.cam, rig.optics, {"ExposureAuto": "Off", "ExposureTime": 31250.0}, sticker=False)
    trigger(rig.st, prog)
    v0 = rig.world.version
    out = trigger(rig.st, prog)
    lab = judged(out)["label"]
    assert rig.world.version > v0                            # the shot wrote its exposure in this trigger ...
    assert version_of(lab) <= v0, "... and the close-up handed over was made before that write"


@pytest.mark.parametrize("delay", [4, 30])
def test_an_aimed_shot_with_its_own_exposure_is_judged_on_a_picture_made_with_it(rig, delay):
    rig.cap.delay = delay
    normal = program(rig.cam, rig.optics, number=101)
    bright = program(rig.cam, rig.optics, {"ExposureAuto": "Off", "ExposureTime": 31250.0})
    trigger(rig.st, normal)
    ref = judged(trigger(rig.st, normal))                       # a normal trigger: the close-up as taught
    assert rig.world.states[version_of(ref["label"])]["ExposureTime"] == -6
    out = trigger(rig.st, bright)
    pics = judged(out)
    lab = pics["label"]
    assert rig.world.states[version_of(lab)]["ExposureTime"] == -5, "judged a close-up made before its exposure"
    ratio = mean(lab) / mean(ref["label"])
    assert ratio == pytest.approx(math.sqrt(2.0), rel=0.12), ratio
    t = out["timings"]
    assert "aim_label_imaging" in t and t["aim_label_imaging"] < 1500.0
    assert "aim_sticker_imaging" not in t                    # nothing written for the sticker: no wait, no key
    shot = rig.st._aim.last["label"]
    assert "ExposureTime" in shot.imaging_note and not shot.imaging_failed
    # the return home writes the overview's exposure back: the next overview is judged with it (PIN2's settle)
    nxt = judged(trigger(rig.st, normal))
    assert rig.world.states[version_of(nxt["main"])]["ExposureTime"] == -6
    assert rig.world.states[version_of(nxt["label"])]["ExposureTime"] == -6
    print(f"delay {delay}: label imaging {t['aim_label_imaging']} ms, settle {t.get('aim_label_settle')} ms, "
          f"ratio {ratio:.3f}")


def test_a_head_that_starts_at_once_still_gets_a_close_up_made_with_its_setting_without_a_retry(monkeypatch):
    """A head that starts turning sooner than the camera applies an exposure (PTZ delay 0.1 s, as the live HD Camera
    through the station's picture path, lane PTZ2): a change written WITH the move could not be seen. The shot writes
    its own settings first, on the still view (seen there in a few frames), then moves - no retry, judged with it."""
    r = _rig(monkeypatch, latency=0.1)
    try:
        normal = program(r.cam, r.optics, number=101, sticker=False)
        bright = program(r.cam, r.optics, {"ExposureAuto": "Off", "ExposureTime": 31250.0}, sticker=False)
        trigger(r.st, normal)
        ref = judged(trigger(r.st, normal))
        out = trigger(r.st, bright)
        lab = judged(out)["label"]
        assert r.world.states[version_of(lab)]["ExposureTime"] == -5
        assert mean(lab) / mean(ref["label"]) == pytest.approx(math.sqrt(2.0), rel=0.12)
        shot = r.st._aim.last["label"]
        assert out["timings"]["aim_label_imaging"] < 800.0 and "written again" not in shot.imaging_note, shot
        # the overview's exposure went back the same way before the return home: the next overview needs no wait
        assert out["timings"]["aim_home_imaging"] < 800.0 and "back in the picture" in shot.home_imaging_note
        nxt = trigger(r.st, normal)
        assert "settings_settle" not in nxt["timings"]
        assert r.world.states[version_of(judged(nxt)["main"])]["ExposureTime"] == -6
        print(f"head turning at once: label imaging {out['timings']['aim_label_imaging']} ms, home imaging "
              f"{out['timings']['aim_home_imaging']} ms ({shot.imaging_note}; {shot.home_imaging_note})")
    finally:
        r.h.close()
        dshow.forget()


def test_no_extra_wait_and_no_timing_key_when_nothing_changed(rig):
    prog = program(rig.cam, rig.optics)
    trigger(rig.st, prog)
    for _ in range(2):
        out = trigger(rig.st, prog)
        t = out["timings"]
        assert not [k for k in t if k.endswith("_imaging")] and "settings_settle" not in t, t
        for role in ("label", "sticker"):
            assert rig.st._aim.last[role].imaging_ms is None
        assert rig.world.states[version_of(judged(out)["label"])] == rig.world.states[0]
    t0 = time.perf_counter()
    for _ in range(20):
        assert rig.fleet.settle_imaging("s1", "main") is None
    assert (time.perf_counter() - t0) * 1000.0 / 20 < 2.0       # an idle settle costs a lock


def test_a_close_up_whose_camera_never_applies_its_exposure_is_not_evaluated_never_judged(rig):
    prog = program(rig.cam, rig.optics, {"ExposureAuto": "Off", "ExposureTime": 62500.0}, sticker=False)
    normal = program(rig.cam, rig.optics, number=101, sticker=False)
    trigger(rig.st, normal)
    rig.cap.frozen = rig.world.state()                       # from now on the picture ignores every write
    t0 = time.perf_counter()
    out = trigger(rig.st, prog)
    took = time.perf_counter() - t0
    assert "not_evaluated" in out
    r = out["not_evaluated"][0]
    assert r.code == 2002 and r.role == "label"
    assert "had not applied the close-up's settings (ExposureTime)" in r.text and "written again once" in r.text
    assert "not judged" in r.text
    assert out["timings"]["aim_label_imaging"] <= 3000.0 and took < 12.0


# ------------------------------------------------------------- direction of gain / brightness / white balance
@pytest.fixture
def still(monkeypatch):
    """A fixed coloured picture through the real USB handle (no simulator): fast unit checks of the settle rules."""
    world = World(None)
    monkeypatch.setattr(dshow, "com_init", lambda: None)
    monkeypatch.setattr(dshow, "_interfaces", lambda: (ProcIface, CamIface))
    monkeypatch.setattr(dshow, "_monikers", world.monikers)
    monkeypatch.setattr(dshow, "_read_bag", world.bag)
    monkeypatch.setattr(dshow, "_bind_filter", world.bind)
    dshow.forget()
    base = np.zeros((90, 160, 3), np.uint8)
    base[..., 0], base[..., 1], base[..., 2] = 90, 110, 120
    cap = DelayedCap(world, delay=4, still=base, fps=50.0)
    h = uvc.UVCStreamHandle(_identity(), cap, 1, PATH, "HD Camera", [], factory=lambda index: cap)
    assert h.latest(2000) is not None
    h.restore_controls(dict(TAUGHT))
    assert h.settle_imaging() is None                        # the camera had these values: nothing to wait for
    time.sleep(0.3)
    yield SimpleNamespace(world=world, cap=cap, h=h)
    h.close()
    dshow.forget()


@pytest.mark.parametrize("key,value,checked", [("Gain", 40, "gain"), ("Brightness", 30, "brightness"),
                                               ("Gain", 0, None)])
def test_gain_and_brightness_must_move_the_picture_their_way(still, key, value, checked):
    got = still.h.restore_controls({key: value})
    res = still.h.settle_imaging()
    if checked is None:
        assert res is None                                   # the same value: nothing changed, no wait
        return
    assert res["settled"] and res["checked"] == [checked], res
    assert res["settled_ns"] and res["levels"][-1] > res["level_before"]
    assert got.read_back[key] == value


def test_a_gain_the_camera_applies_backwards_is_not_settled_with_a_plain_reason(still):
    still.cap.backwards = True
    still.h.restore_controls({"Gain": 50})
    res = still.h.settle_imaging(0.6)
    assert not res["settled"] and "the way the new gain moves it" in res["why"], res


@pytest.mark.parametrize("temp,backwards,ok", [(5600, False, True), (3600, False, True), (5600, True, False)])
def test_white_balance_must_turn_the_colour_its_way(still, temp, backwards, ok):
    still.cap.backwards = backwards
    still.h.restore_controls({"BalanceWhiteAuto": "Off", "WhiteBalanceTemperature": temp})
    res = still.h.settle_imaging(0.6)
    assert res["settled"] is ok, res
    if ok:
        assert res["checked"] == ["white balance"]
        assert (res["tint"] > res["tint_before"]) is (temp > 4600)
    else:
        assert "the way the new white balance turns it" in res["why"], res


def test_small_or_automatic_steps_are_judged_for_steadiness_only(still):
    still.h.restore_controls({"Gain": 5})                    # 5 % of the range: below DIRECTION_STEP
    res = still.h.settle_imaging()
    assert res["settled"] and res["checked"] == []
    still.h.restore_controls({"ExposureAuto": "Continuous"})
    still.h.settle_imaging()
    still.h.restore_controls({"Brightness": 40})             # automatic exposure: brightness is not judged
    res = still.h.settle_imaging()
    assert res["settled"] and res["checked"] == []


def test_exposure_and_gain_pulling_opposite_ways_ask_for_steadiness_only(still):
    still.h.restore_controls({"ExposureTime": 62500.0, "Gain": 0})
    still.h.settle_imaging()
    still.h.restore_controls({"ExposureTime": 31250.0, "Gain": 60})
    res = still.h.settle_imaging()
    assert res["settled"] and res["checked"] == [], res


# ------------------------------------------------------------- an outside write and the station's in one frame
def test_outside_and_station_write_in_one_frame_is_written_again_once_and_judged(still):
    """No frame ever showed the outside value: PIN2's rule (the picture must get brighter by the restored exposure)
    is never met. Written again once - the camera shows its previous value and the restored one - then judged."""
    h, w = still.h, still.world
    level0 = h.latest(500).image[1:, 1:].mean()
    w.held = True                                            # no frame between the two writes
    w.outside("ExposureTime", -8)
    h.restore_controls({"ExposureAuto": "Off", "ExposureTime": 15625.0})
    w.held = False
    first = h.settle_imaging(0.5)
    assert not first["settled"] and "has not moved" in first["why"]
    t0 = time.perf_counter()
    again = h.resettle_imaging()
    took = (time.perf_counter() - t0) * 1000.0
    assert again["settled"] and "previous" in again["retry"], again
    assert again["changes"]["ExposureTime"][1] == pytest.approx(15625.0)
    frame = h.grab(1000)
    assert w.states[version_of(frame.image)]["ExposureTime"] == -6
    assert abs(frame.image[1:, 1:].mean() - level0) <= 1.5
    assert w.c["ExposureTime"][5] == -6 and took < 1300.0
    print(f"one-frame race: second try {took:.0f} ms")


def test_an_outside_write_right_after_the_stations_is_written_back_and_judged(still):
    h, w = still.h, still.world
    w.held = True
    h.restore_controls({"ExposureTime": 62500.0})            # the station's write ...
    w.outside("ExposureTime", -6)                            # ... and someone else's right after it
    w.held = False
    first = h.settle_imaging(0.5)
    assert not first["settled"]
    again = h.resettle_imaging()
    assert again["settled"] and "other values" in again["retry"], again
    assert w.c["ExposureTime"][5] == -4
    frame = h.grab(1000)
    assert w.states[version_of(frame.image)]["ExposureTime"] == -4


def test_a_camera_that_never_applies_stays_not_settled_after_the_second_try(still):
    h, w = still.h, still.world
    still.cap.frozen = w.state()
    w.outside("ExposureTime", -8)
    h.restore_controls({"ExposureTime": 15625.0})
    assert not h.settle_imaging(0.5)["settled"]
    t0 = time.perf_counter()
    again = h.resettle_imaging()
    assert not again["settled"] and "previous settings either" in again["why"], again
    assert w.c["ExposureTime"][5] == -6                      # always left on the station's value
    assert (time.perf_counter() - t0) < 1.5
    assert h.settle_imaging(0.3) is not None                 # still waiting: the next trigger checks again


def test_the_station_writes_again_once_before_not_evaluated(still):
    """Through the station's profile path: the trigger after a one-frame race is judged, the retry is a timing."""
    from tests.test_pin2_settle import SettleFleet, _prog, _trigger, _trigger_station
    from tests.test_pin_station import _station as pin_station

    class Fleet(SettleFleet):
        def resettle_imaging(self, station, role, budget_s=None):
            return self.h.resettle_imaging()

    fleet = Fleet(still.h)
    st = _trigger_station(pin_station(fleet))
    prog = _prog(still.h)
    _trigger(st, prog)
    normal = _trigger(st, prog)
    still.world.held = True
    still.world.outside("ExposureTime", -8)
    st._ensure_profiles(prog, "test")                        # the per-trigger check puts it back at once
    still.world.held = False
    out = _trigger(st, prog)
    pic = out["judged"]["main"] if "judged" in out else None
    assert pic is not None, out.get("not_evaluated")
    assert abs(mean(pic) - mean(normal["judged"]["main"])) <= 1.5


# ------------------------------------------------------------- triggered cameras: unchanged
def test_a_triggered_camera_without_a_stream_is_not_waited_for_on_the_aim_path(rig):
    """GigE Vision / GenTL / pylon handles write with acquisition stopped and grab on a software trigger: no
    settle_imaging on the handle (FleetService returns None) - no wait, no timing key, the same shots."""
    fleet = AimFleet(rig.sim)                               # the simulator's own handle: no settle_imaging
    st = _station(fleet)
    prog = program(rig.cam, rig.optics, {"Gain": 6})
    trigger(st, prog)
    out = trigger(st, prog)
    t = out["timings"]
    assert "label" in judged(out) and not [k for k in t if k.endswith("_imaging")]
    assert st._aim.last["label"].imaging_ms is None
    none = AimFleet(rig.sim, settle=False)                  # a fleet without the call at all
    st2 = _station(none)
    out2 = trigger(st2, prog)
    assert "label" in judged(out2) and not [k for k in out2["timings"] if k.endswith("_imaging")]


def test_the_fleet_writes_again_under_the_cameras_lock_and_never_for_handles_without_it(tmp_path):
    """fleet.resettle_imaging: None when the camera is not open or its handle has none (GigE Vision, simulator);
    otherwise the handle's, with the fleet's per-camera lock around its writes."""
    from tests.test_fix_fleet import CtlDriver, CtlHandle, free_main, profile
    from tests.test_fleet_service import STATION, make

    class StreamHandle(CtlHandle):
        seen: list[Any] = []

        def resettle_imaging(self, budget_s=uvc.SETTLE_BUDGET_S, guard=None):
            with guard():
                StreamHandle.seen.append(budget_s)
            return {"settled": True, "retry": "written again", "budget": budget_s}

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
        assert fleet.resettle_imaging(STATION, "main") is None            # not open
        fleet.apply_profile(STATION, "main", profile({"Gain": 2.0}))
        assert fleet.resettle_imaging(STATION, "main") is None            # a handle without it
        fleet.close_all()
        drv.handle_cls = StreamHandle
        fleet.apply_profile(STATION, "main", profile({"Gain": 2.0}))
        got = fleet.resettle_imaging(STATION, "main", 0.5)
        assert got["settled"] and got["budget"] == 0.5 and StreamHandle.seen == [0.5]
    finally:
        fleet.close_all()
