"""DirectShow control calls reuse the bound device (lane DSHOW, 2026-11-25).

A fake DirectShow layer (enumeration, property bags, filter binding, IAMVideoProcAmp / IAMCameraControl) checks that
the cached path reads and writes exactly what the old per-call path did, binds once, binds again after a failure or a
re-plug, and reports an unplugged camera the same way as before.
"""
from __future__ import annotations

import math
import threading
import time

import pytest

from clcvision.acquisition import dshow

PATH = r"\\?\usb#vid_2e7e&pid_085c&mi_00#6&29af4a5d&0&0000#{65e8773d-8f56-11d0-a3b9-00a0c9223196}\global"
OTHER = r"\\?\usb#vid_0c45&pid_6737&mi_00#6&cb66cc4&0&0000#{65e8773d-8f56-11d0-a3b9-00a0c9223196}\global"
E_NOTFOUND = OSError(-2147023728, "Element not found")


class ProcIface:
    pass


class CamIface:
    pass


class Camera:
    """One physical camera: control values, ranges and the white-balance quirk (auto off resets the temperature)."""

    def __init__(self) -> None:
        # name -> [min, max, step, default, caps, value, flags]
        self.c = {
            "Brightness": [-64, 64, 1, 0, 2, 0, 2], "Gain": [0, 100, 1, 0, 2, 10, 2],
            "WhiteBalanceTemperature": [2800, 6500, 10, 4600, 3, 5000, 1],
            "Pan": [-170, 170, 1, 0, 2, 0, 2], "Tilt": [-30, 90, 1, 0, 2, 0, 2], "Zoom": [0, 16384, 1, 0, 2, 0, 2],
            "ExposureTime": [-13, -1, 1, -6, 3, -6, 1], "Focus": [0, 16384, 1, 8000, 3, 15912, 2],
        }
        self.get_broken: set[str] = set()       # controls whose Get always fails (driver quirk)
        self.refuse: set[str] = set()           # Set refused (E_INVALIDARG) although the camera is fine

    def table(self, group: str) -> dict[str, int]:
        return dshow.VIDEO_PROC_AMP if group == "image" else dshow.CAMERA_CONTROL


class World:
    """The PC's DirectShow: which cameras are plugged in, and counters of every call."""

    def __init__(self) -> None:
        self.cam = Camera()
        self.instance = 1                       # bumped on re-plug: filters of an older instance stop answering
        self.plugged = True
        self.log: list[tuple] = []
        self.binds = self.enums = self.gets = self.ranges = 0
        self.busy = 0                           # concurrent calls on one device (must stay 0/1)
        self.overlap = False

    def monikers(self) -> list[tuple[str, str]]:
        self.enums += 1
        out = [("Integrated Webcam", OTHER)]
        if self.plugged:
            out.append(("HD Camera", PATH))
        return out

    def bag(self, m):
        return m

    def bind(self, m):
        self.binds += 1
        return Filter(self, m[1], self.instance)


class Filter:
    def __init__(self, world: World, path: str, instance: int) -> None:
        self.w, self.path, self.instance = world, path, instance

    def QueryInterface(self, iface):
        if self.path != PATH:
            raise E_NOTFOUND
        return Ctl(self, "image" if iface is ProcIface else "camera")


class Ctl:
    def __init__(self, filt: Filter, group: str) -> None:
        self.f, self.group = filt, group

    def _check(self, prop: int) -> str:
        w = self.f.w
        if not w.plugged or self.f.instance != w.instance:
            raise OSError(-2147023729, "The device is not connected")
        name = next((n for n, p in w.cam.table(self.group).items() if p == prop), None)
        if name is None or name not in w.cam.c:
            raise E_NOTFOUND
        return name

    def _enter(self):
        w = self.f.w
        w.busy += 1
        if w.busy > 1:
            w.overlap = True
        time.sleep(0.0005)

    def _leave(self):
        self.f.w.busy -= 1

    def GetRange(self, prop):
        name = self._check(prop)
        self.f.w.ranges += 1
        lo, hi, step, default, caps, _, _ = self.f.w.cam.c[name]
        return lo, hi, step, default, caps

    def Get(self, prop):
        self._enter()
        try:
            name = self._check(prop)
            if name in self.f.w.cam.get_broken:
                raise OSError(-2147467259, "Unspecified error")
            self.f.w.gets += 1
            c = self.f.w.cam.c[name]
            return c[5], c[6]
        finally:
            self._leave()

    def Set(self, prop, value, flags):
        self._enter()
        try:
            name = self._check(prop)
            w = self.f.w
            if name in w.cam.refuse:
                raise OSError(-2147024809, "The parameter is incorrect")
            w.log.append((name, value, flags, self.f.instance))
            c = w.cam.c[name]
            if name == "WhiteBalanceTemperature" and flags == dshow.FLAG_MANUAL and c[6] == dshow.FLAG_AUTO:
                value = c[3]                    # switching auto-WB off resets the temperature (the quirk)
            c[5], c[6] = int(value), int(flags)
        finally:
            self._leave()


@pytest.fixture
def world(monkeypatch):
    w = World()
    monkeypatch.setattr(dshow, "com_init", lambda: None)
    monkeypatch.setattr(dshow, "_interfaces", lambda: (ProcIface, CamIface))
    monkeypatch.setattr(dshow, "_monikers", w.monikers)
    monkeypatch.setattr(dshow, "_read_bag", w.bag)
    monkeypatch.setattr(dshow, "_bind_filter", w.bind)
    dshow.forget()
    yield w
    dshow.forget()


# ------------------------------------------------------------------ the code before lane DSHOW (a0a65fa), verbatim
def old_get_controls(path):
    found = dshow._find(path)
    if not found:
        return {}
    return dshow._control_values(dshow._bind_filter(found[1]))


def old_set_controls(path, values):
    found = dshow._find(path)
    if not found:
        raise LookupError(f"DirectShow device not found: {path}")
    filt = dshow._bind_filter(found[1])
    proc_iface, cam_iface = dshow._interfaces()
    current = dshow._control_values(filt)
    autos = {v: k for k, v in dshow.AUTO_FEATURE.items()}
    order = ["ExposureAuto", "ExposureTime", "BalanceWhiteAuto", "WhiteBalanceTemperature", "GainAuto", "Gain",
             "FocusAuto", "Focus"]
    names = sorted(values, key=lambda n: order.index(n) if n in order else len(order))
    for name in names:
        value = values[name]
        control = autos.get(name, name)
        if control not in current:
            continue
        table, iface = ((dshow.VIDEO_PROC_AMP, proc_iface) if control in dshow.VIDEO_PROC_AMP
                        else (dshow.CAMERA_CONTROL, cam_iface))
        ctl = filt.QueryInterface(iface)
        info = current[control]
        if name in autos:
            auto = str(value) == "Continuous"
            if auto and not info["auto_capable"]:
                continue
            ctl.Set(table[control], int(info["value"]), dshow.FLAG_AUTO if auto else dshow.FLAG_MANUAL)
        else:
            raw = float(value)
            if control == "ExposureTime":
                raw = round(math.log2(max(raw, 1.0) / 1e6))
            raw = int(round(min(max(raw, info["min"]), info["max"])))
            ctl.Set(table[control], raw, dshow.FLAG_MANUAL)
        current = dshow._control_values(filt)
    return current


PROFILES = [
    {"Pan": 7, "Tilt": -12, "Zoom": 9530, "FocusAuto": "Off", "Focus": 8111},
    {"Focus": 12102},
    {"BalanceWhiteAuto": "Off", "WhiteBalanceTemperature": 5200, "ExposureAuto": "Off", "ExposureTime": 15625,
     "Gain": 40, "Brightness": 3},
    {"FocusAuto": "Continuous", "Zoom": 0, "Pan": 400, "Unknown": 1, "GainAuto": "Continuous"},
    {"ExposureAuto": "Continuous", "BalanceWhiteAuto": "Continuous"},
    {},
]


def run_both(world, fn_old, fn_new):
    snap = {k: list(v) for k, v in world.cam.c.items()}
    world.log.clear()
    out_old = fn_old()
    log_old = [e[:3] for e in world.log]
    state_old = {k: list(v) for k, v in world.cam.c.items()}
    world.cam.c = {k: list(v) for k, v in snap.items()}
    world.log.clear()
    out_new = fn_new()
    log_new = [e[:3] for e in world.log]
    return out_old, out_new, log_old, log_new, state_old, {k: list(v) for k, v in world.cam.c.items()}


def test_reads_match_the_old_path_and_bind_once(world):
    first = dshow.get_controls(PATH)
    assert first == old_get_controls(PATH)
    world.binds = 0
    for _ in range(10):
        assert dshow.get_controls(PATH) == old_get_controls(PATH)
    assert world.binds == 10                    # only the old path bound (once per call)
    ranges_before = world.ranges
    dshow.get_controls(PATH)
    assert world.ranges == ranges_before        # a cached read issues no GetRange
    assert first["ExposureTime"]["unit"] == "log2 s" and first["Focus"]["value"] == 15912


@pytest.mark.parametrize("profile", PROFILES)
def test_writes_are_the_same_calls_with_the_same_values(world, profile):
    dshow.get_controls(PATH)                    # cached already (the station's usual state)
    out_old, out_new, log_old, log_new, st_old, st_new = run_both(
        world, lambda: old_set_controls(PATH, profile), lambda: dshow.set_controls(PATH, profile))
    assert log_new == log_old                   # same Set calls, values, flags, order
    assert out_new == out_old and st_new == st_old


@pytest.mark.parametrize("profile", PROFILES)
def test_writes_on_a_new_binding_match_too(world, profile):
    out_old, out_new, log_old, log_new, _, _ = run_both(
        world, lambda: old_set_controls(PATH, profile), lambda: (dshow.forget(), dshow.set_controls(PATH, profile))[1])
    assert log_new == log_old and out_new == out_old


def test_auto_switch_writes_the_value_after_the_previous_write(world):
    # FocusAuto after Focus is impossible by the write order, but WB auto after a Gain write reads WB fresh
    dshow.get_controls(PATH)
    world.cam.c["WhiteBalanceTemperature"][5] = 4100
    _, _, log_old, log_new, _, _ = run_both(
        world, lambda: old_set_controls(PATH, {"Gain": 5, "Focus": 9000, "FocusAuto": "Off"}),
        lambda: dshow.set_controls(PATH, {"Gain": 5, "Focus": 9000, "FocusAuto": "Off"}))
    assert log_new == log_old == [("Gain", 5, 2), ("Focus", 15912, 2), ("Focus", 9000, 2)]


def test_many_calls_bind_once(world):
    for i in range(20):
        dshow.set_controls(PATH, {"Zoom": 100 * i, "FocusAuto": "Off", "Focus": 9000 + i})
        assert dshow.get_controls(PATH)["Zoom"]["value"] == 100 * i
    assert world.binds == 1 and dshow.stats["binds"] >= 1


def test_unplugged_camera_reads_empty_and_write_raises_as_before(world):
    dshow.get_controls(PATH)
    world.plugged = False
    assert dshow.get_controls(PATH) == {} == old_get_controls(PATH)
    with pytest.raises(LookupError, match="DirectShow device not found"):
        dshow.set_controls(PATH, {"Pan": 3})
    with pytest.raises(LookupError):
        old_set_controls(PATH, {"Pan": 3})
    assert PATH.lower() not in dshow._devices    # the cached filter is released
    world.plugged = True
    binds = world.binds
    assert dshow.get_controls(PATH)["Pan"]["value"] == 0
    assert world.binds == binds + 1             # back: bound again


def test_replugged_camera_is_bound_again_and_read_correctly(world):
    dshow.get_controls(PATH)
    world.instance += 1                         # unplugged and plugged into the same port between two calls
    world.cam.c["Zoom"][5] = 4000
    assert dshow.get_controls(PATH)["Zoom"]["value"] == 4000
    assert world.binds == 2 and dshow.stats["stale"] >= 1
    world.instance += 1
    back = dshow.set_controls(PATH, {"Zoom": 6000, "FocusAuto": "Off", "Focus": 7000})
    assert back["Zoom"]["value"] == 6000 and back["Focus"]["value"] == 7000
    assert all(inst == world.instance for *_, inst in world.log)    # every write went to the new device
    assert world.binds == 3


def test_camera_lost_during_a_write_raises_that_write_error(world):
    dshow.get_controls(PATH)
    real_set = Ctl.Set

    def set_then_unplug(self, prop, value, flags):
        real_set(self, prop, value, flags)
        world.plugged = False                   # unplugged after the first write

    Ctl.Set = set_then_unplug
    try:
        with pytest.raises(OSError, match="not connected"):
            dshow.set_controls(PATH, {"Pan": 5, "Tilt": 6})
    finally:
        Ctl.Set = real_set
    assert world.log[0][:2] == ("Pan", 5) and len(world.log) == 1


def test_a_refused_value_is_raised_without_binding_again(world):
    dshow.get_controls(PATH)
    world.cam.refuse.add("Zoom")
    with pytest.raises(OSError, match="parameter is incorrect"):
        dshow.set_controls(PATH, {"Pan": 1, "Zoom": 5})
    with pytest.raises(OSError, match="parameter is incorrect"):
        old_set_controls(PATH, {"Pan": 1, "Zoom": 5})
    assert world.binds == 2                     # 1 cached + 1 for the old path: no re-bind for a refusal
    assert dshow.stats["stale"] == 0 or PATH.lower() in dshow._devices


def test_a_control_whose_get_always_fails_reports_its_default_without_rebinding(world):
    world.cam.get_broken.add("Gain")
    first = dshow.get_controls(PATH)
    assert first["Gain"]["value"] == 0 and first["Gain"]["auto"] is False
    for _ in range(5):
        assert dshow.get_controls(PATH) == old_get_controls(PATH)
    assert dshow.stats["stale"] == 0 or world.binds == 1 + 5


def test_threads_share_one_binding_and_never_interleave(world):
    errors = []

    def work(i):
        try:
            for j in range(15):
                if (i + j) % 3 == 0:
                    dshow.set_controls(PATH, {"Pan": i, "Tilt": j, "FocusAuto": "Off", "Focus": 9000 + j})
                else:
                    dshow.get_controls(PATH)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    ths = [threading.Thread(target=work, args=(i,)) for i in range(8)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    assert not errors and not world.overlap
    assert world.binds <= 2                     # two threads may race to bind the very first time


def test_forget_and_idle_release(world, monkeypatch):
    dshow.get_controls(PATH)
    dshow.forget(PATH)
    assert PATH.lower() not in dshow._devices
    dshow.get_controls(PATH)
    assert world.binds == 2
    dshow.get_controls(OTHER)                   # a device whose filter has no control interfaces: still cached
    monkeypatch.setattr(dshow, "IDLE_S", 0.0)
    time.sleep(0.05)                            # more than the monotonic clock's tick (15.6 ms on Windows)
    dshow.get_controls(PATH)                    # sweeps every other idle device
    assert OTHER.lower() not in dshow._devices and PATH.lower() in dshow._devices


def test_uvc_handle_releases_its_device_on_close_and_reconnect(world, monkeypatch):
    import numpy as np

    from clcvision.acquisition import uvc
    from clcvision.model.camera import CameraIdentity, IdentityStrength

    class Cap:
        def __init__(self):
            self.ok = True

        def isOpened(self):
            return True

        def get(self, prop):
            return 0.0

        def set(self, prop, value):
            return True

        def read(self):
            time.sleep(0.01)
            return (True, np.zeros((4, 4, 3), np.uint8)) if self.ok else (False, None)

        def release(self):
            pass

    ident = CameraIdentity(serial="UVC-0000000001", vendor="ValueHD", model="HD Camera", driver_id="uvc",
                           interface=PATH, strength=IdentityStrength.WEAK, production_allowed=False)
    h = uvc.UVCStreamHandle(ident, Cap(), 1, PATH, "HD Camera", [], factory=lambda index: Cap())
    try:
        applied = h.apply_profile(uvc.CameraProfile("ptz", "manual", {"Pan": 4, "FocusAuto": "Off", "Focus": 9100}))
        assert applied.ok, applied.mismatches
        assert PATH.lower() in dshow._devices
        before = len(world.log)
        h._reconnect()                          # what the reader does when the stream stops
        restored = {e[:2] for e in world.log[before:]}
        assert {("Pan", 4), ("Focus", 9100)} <= restored     # the settings were restored after the reconnect ...
        assert world.binds == 2                 # ... on a newly bound device
    finally:
        h.close()
    assert PATH.lower() not in dshow._devices
