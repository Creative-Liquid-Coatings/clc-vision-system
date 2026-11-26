"""Lane PIN: the station owns its camera's image (2026-11-25).

Live station 21:13-21:20: No.102 judged the good part OK 9 of 10 times; the station restarted, another program on the
PC held the PTZ camera for the 6 s gap, every picture was ~13 % brighter afterwards and No.102 judged "Mounting hole 1"
NG 19 of 20 times. These tests run the real USB handle (acquisition/uvc.py) on a fake DirectShow layer (the camera's
controls as the HD Camera reports them) and check that before every inspection the camera's imaging controls equal
the role's applied profile: what someone else changed is put back alone, audited once and shown on the Run screen;
a reopened camera is written in full; a setting that does not take is NOT READY, never a silent wrong picture.
"""
from __future__ import annotations

import contextlib
import time
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from clcvision.acquisition import dshow, uvc
from clcvision.fleet import imaging as pin
from clcvision.model.camera import CameraIdentity, CameraProfile, IdentityStrength
from clcvision.runtime.station import StationServiceImpl

PATH = r"\\?\usb#vid_2e7e&pid_085c&mi_00#6&29af4a5d&0&0000#{65e8773d-8f56-11d0-a3b9-00a0c9223196}\global"
SERIAL = "UVC-HD"


class ProcIface:
    pass


class CamIface:
    pass


class Camera:
    """The HD Camera's DirectShow controls: name -> [min, max, step, default, caps, value, flags] (caps 3: auto+manual,
    flags 1 auto / 2 manual). 'stuck': another program keeps forcing these (a write is accepted but does not stay)."""

    def __init__(self) -> None:
        self.c = {
            "Brightness": [-64, 64, 1, 0, 2, 0, 2], "Contrast": [0, 100, 1, 50, 2, 50, 2],
            "Hue": [-180, 180, 1, 0, 2, 0, 2], "Saturation": [0, 100, 1, 64, 2, 64, 2],
            "Sharpness": [0, 100, 1, 50, 2, 50, 2], "Gamma": [100, 500, 1, 300, 2, 300, 2],
            "WhiteBalanceTemperature": [2800, 6500, 10, 4600, 3, 4600, 2],
            "BacklightCompensation": [0, 2, 1, 1, 2, 1, 2], "Gain": [0, 100, 1, 0, 2, 0, 2],
            "Pan": [-170, 170, 1, 0, 2, 0, 2], "Tilt": [-30, 90, 1, 0, 2, 0, 2], "Zoom": [0, 16384, 1, 0, 2, 0, 2],
            "ExposureTime": [-13, -1, 1, -6, 3, -6, 2], "Focus": [0, 16384, 1, 8000, 3, 8000, 1],
        }
        self.stuck: set[str] = set()


class World:
    def __init__(self) -> None:
        self.cam = Camera()
        self.log: list[tuple[str, int, int]] = []
        self.gets = 0

    def monikers(self) -> list[tuple[str, str]]:
        return [("HD Camera", PATH)]

    def bag(self, m):
        return m

    def bind(self, m):
        return Filter(self)

    def outside(self, name: str, value: int, flags: int = 2) -> None:
        """Another program on the PC writes the control through its own DirectShow connection."""
        self.cam.c[name][5], self.cam.c[name][6] = int(value), int(flags)


class Filter:
    def __init__(self, world: World) -> None:
        self.w = world

    def QueryInterface(self, iface):
        return Ctl(self.w, "image" if iface is ProcIface else "camera")


class Ctl:
    def __init__(self, world: World, group: str) -> None:
        self.w, self.group = world, group

    def _name(self, prop: int) -> str:
        table = dshow.VIDEO_PROC_AMP if self.group == "image" else dshow.CAMERA_CONTROL
        name = next((n for n, p in table.items() if p == prop), None)
        if name is None or name not in self.w.cam.c:
            raise OSError(-2147023728, "Element not found")
        return name

    def GetRange(self, prop):
        lo, hi, step, default, caps, _, _ = self.w.cam.c[self._name(prop)]
        return lo, hi, step, default, caps

    def Get(self, prop):
        c = self.w.cam.c[self._name(prop)]
        self.w.gets += 1
        time.sleep(0.0002)                       # a USB control read (the real HD Camera: ~0.2 ms each)
        return c[5], c[6]

    def Set(self, prop, value, flags):
        name = self._name(prop)
        self.w.log.append((name, int(value), int(flags)))
        if name in self.w.cam.stuck:
            return
        c = self.w.cam.c[name]
        if name == "WhiteBalanceTemperature" and flags == dshow.FLAG_MANUAL and c[6] == dshow.FLAG_AUTO:
            value = c[3]                         # auto-WB off resets the temperature (the real quirk)
        c[5], c[6] = int(value), int(flags)


class Cap:
    def isOpened(self):
        return True

    def get(self, prop):
        return 0.0

    def set(self, prop, value):
        return True

    def read(self):
        time.sleep(0.01)
        return True, np.zeros((4, 4, 3), np.uint8)

    def release(self):
        pass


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


@pytest.fixture
def handle(world):
    ident = CameraIdentity(serial=SERIAL, vendor="ValueHD", model="HD Camera", driver_id="uvc", interface=PATH,
                           strength=IdentityStrength.WEAK, production_allowed=False)
    h = uvc.UVCStreamHandle(ident, Cap(), 1, PATH, "HD Camera", [], factory=lambda index: Cap())
    yield h
    h.close()


class PinFleet:
    """The fleet calls the station makes (fleet/service.py: same names and contracts), on one real USB handle."""

    def __init__(self, handle: Any, default: dict[str, Any] | None = None) -> None:
        self.h = handle
        self.gen = 1
        self.default = default
        self.writes: list[dict[str, Any]] = []
        self.restores: list[dict[str, Any]] = []

    def binding(self, station: str, role: str) -> Any:
        return SimpleNamespace(serial=SERIAL, key=f"{station}/{role}", driver_id="uvc")

    def station_default_profile(self, station: str, role: str) -> CameraProfile | None:
        if not self.default:
            return None
        return CameraProfile(role=role, imaging_class="station-default", features=dict(self.default))

    def apply_profile(self, station: str, role: str, profile: CameraProfile) -> Any:
        self.writes.append(dict(profile.features))
        return self.h.apply_profile(profile)

    def camera_epoch(self, serial: str) -> Any:
        return self.gen, self.h.reconnects

    def imaging_readback(self, serial: str, open: bool = False) -> Any:
        return self.h.imaging_readback()

    def restore_imaging(self, station: str, role: str, features: dict[str, Any]) -> Any:
        self.restores.append(dict(features))
        return self.h.restore_controls(features)


class Store:
    def __init__(self) -> None:
        self.kv: dict[str, Any] = {}

    @contextlib.contextmanager
    def transaction(self):
        yield self

    def kv_get(self, key: str, default: Any = None) -> Any:
        return self.kv.get(key, default)

    def kv_set(self, key: str, value: Any) -> None:
        import json
        self.kv[key] = json.loads(json.dumps(value))


class Audit:
    def __init__(self) -> None:
        self.entries: list[tuple[str, str, dict[str, Any]]] = []

    def log(self, event: str, user: str, details: dict[str, Any]) -> None:
        self.entries.append((event, user, details))


def _station(fleet: PinFleet, store: Store | None = None, audit: Audit | None = None) -> StationServiceImpl:
    st = object.__new__(StationServiceImpl)
    st._fleet = fleet
    st._station_id = "s1"
    st._aim = SimpleNamespace(settle=lambda role: True)
    st._store = store or Store()
    st._audit = audit or Audit()
    from datetime import datetime, timezone
    st._clock = lambda: datetime(2026, 11, 25, 22, 0, tzinfo=timezone.utc)
    return st


def _cam(role: str, features: dict[str, Any], aim: Any = None) -> Any:
    return SimpleNamespace(role=role, aim=aim, features=dict(features), imaging_class="dev", strobe={})


def _program(features: dict[str, Any], *, pinned: bool = True, number: int = 102, revision: int = 1,
             shots: list[Any] | None = None) -> Any:
    cams = [_cam("main", features)] + list(shots or [])
    res = {pin.PIN_KEY: {"rules": pin.RULES, "roles": [c.role for c in cams]}} if pinned else {}
    return SimpleNamespace(number=number, revision=revision, cameras=cams, resources=res)


def _taught(handle: Any) -> dict[str, Any]:
    """What the one-click builder records: PTZ home + FocusAuto (the aim's) and the camera's full imaging state."""
    imaging = pin.imaging_from_info({"controls": dshow.get_controls(PATH)})
    assert "Focus" not in imaging and "FocusAuto" not in imaging and "Pan" not in imaging   # a moving camera
    return {"Pan": 0, "Tilt": 0, "Zoom": 0, "FocusAuto": "Continuous", **imaging}


def _restored_audits(audit: Audit) -> list[dict[str, Any]]:
    return [d for e, _, d in audit.entries if e == "station.camera_settings_restored"]


# ---------------------------------------------------------------------------------------------------------- tests
def test_exposure_changed_outside_between_two_triggers_is_put_back_before_the_second_and_audited_once(world, handle):
    fleet = PinFleet(handle)
    audit = Audit()
    st = _station(fleet, audit=audit)
    prog = _program(_taught(handle))
    assert st._ensure_profiles(prog, "test") == []
    full_writes = len(fleet.writes)
    taught_hash = handle._applied.settings_sha256
    assert world.cam.c["ExposureTime"][5] == -6

    world.outside("ExposureTime", -4)                     # 4x the exposure: the live "13 % brighter"
    world.outside("Brightness", 12)
    assert st._ensure_profiles(prog, "test") == []        # the next trigger
    assert world.cam.c["ExposureTime"][5] == -6 and world.cam.c["Brightness"][5] == 0
    assert len(fleet.writes) == full_writes               # not written in full: only what differed
    assert set(fleet.restores[-1]) == {"ExposureTime", "ExposureAuto", "Brightness"}
    assert handle._applied.settings_sha256 == taught_hash  # frames keep the program's settings hash
    audits = _restored_audits(audit)
    assert len(audits) == 1
    assert audits[0]["changes"]["ExposureTime"] == [15625.0, 62500.0]
    assert audits[0]["changes"]["Brightness"] == [0, 12]
    assert audits[0]["not_restored"] == []
    note = st.camera_notice()
    assert note["restored"] and "changed outside the station - restored" in note["text"]
    assert "ExposureTime 15625 (found 62500)" in note["text"]
    rec = st._profiles_record(prog)["main"]
    assert rec["restored"]["restored"] == ["Brightness", "ExposureTime"]

    assert st._ensure_profiles(prog, "test") == []        # nothing changed since: no write, no second audit
    assert len(_restored_audits(audit)) == 1 and len(fleet.restores) == 1
    assert st.camera_notice()["id"] == note["id"]
    assert "restored" not in st._profiles_record(prog)["main"]


def test_white_balance_changed_to_auto_outside_is_put_back_in_driver_order(world, handle):
    fleet = PinFleet(handle)
    st = _station(fleet)
    world.outside("WhiteBalanceTemperature", 5200)
    prog = _program(_taught(handle))
    assert prog.cameras[0].features["BalanceWhiteAuto"] == "Off"
    assert prog.cameras[0].features["WhiteBalanceTemperature"] == 5200
    st._ensure_profiles(prog, "test")
    world.outside("WhiteBalanceTemperature", 4600, flags=1)  # someone switched auto white balance on
    before = len(world.log)
    assert st._ensure_profiles(prog, "test") == []
    assert world.cam.c["WhiteBalanceTemperature"][5:] == [5200, 2]   # temperature written after auto off
    names = [e[0] for e in world.log[before:]]
    assert names.count("WhiteBalanceTemperature") >= 1


def test_a_reopened_camera_gets_its_whole_profile_before_the_next_inspection(world, handle):
    fleet = PinFleet(handle)
    st = _station(fleet)
    prog = _program(_taught(handle))
    st._ensure_profiles(prog, "test")
    n = len(fleet.writes)
    assert st._ensure_profiles(prog, "test") == [] and len(fleet.writes) == n     # same camera: nothing written
    fleet.gen += 1                                        # keeper / health reopened it (fleet._open_serial)
    assert st._ensure_profiles(prog, "test") == []
    assert len(fleet.writes) == n + 1 and fleet.writes[-1] == prog.cameras[0].features   # program's own, last
    handle._reconnect()                                   # the driver reopened it itself (unplug / other program)
    assert st._ensure_profiles(prog, "test") == []
    assert len(fleet.writes) == n + 2
    assert st._ensure_profiles(prog, "test") == [] and len(fleet.writes) == n + 2


def test_a_station_restart_reports_what_another_program_changed_while_it_was_down(world, handle):
    store = Store()
    fleet = PinFleet(handle)
    st = _station(fleet, store=store)
    prog = _program(_taught(handle))
    st._ensure_profiles(prog, "test")
    assert store.kv["station.imaging_pin"][SERIAL]["want"]["ExposureTime"] == 15625.0
    world.outside("ExposureTime", -4)                     # the original app held the camera in the 6 s gap
    audit = Audit()
    st2 = _station(fleet, store=store, audit=audit)       # the restarted station: nothing in memory
    assert st2._ensure_profiles(prog, "test") == []
    assert world.cam.c["ExposureTime"][5] == -6           # written in full (unknown after the restart) ...
    audits = _restored_audits(audit)                      # ... and the change is named
    assert len(audits) == 1 and audits[0]["changes"]["ExposureTime"] == [15625.0, 62500.0]


def test_changes_by_hand_on_the_cameras_page_are_not_outside_changes(world, handle):
    audit = Audit()
    fleet = PinFleet(handle)
    st = _station(fleet, audit=audit)
    prog = _program(_taught(handle))
    st._ensure_profiles(prog, "test")
    world.outside("Gain", 30)
    st.forget_camera_settings()                           # what the Cameras page calls after a change
    assert st._ensure_profiles(prog, "test") == []
    assert world.cam.c["Gain"][5] == 0 and _restored_audits(audit) == []


def test_a_setting_someone_keeps_changing_is_not_ready_never_a_silent_wrong_picture(world, handle):
    audit = Audit()
    fleet = PinFleet(handle)
    st = _station(fleet, audit=audit)
    prog = _program(_taught(handle), pinned=False)        # also for a program from before this version
    st._ensure_profiles(prog, "test")
    world.outside("ExposureTime", -4)
    world.cam.stuck.add("ExposureTime")                   # the other program keeps forcing it
    problems = st._ensure_profiles(prog, "test")
    assert len(problems) == 1 and problems[0].code == 2002
    assert "changed outside the station and could not be put back" in problems[0].text
    assert "ExposureTime: asked 15625, camera reports 62500" in problems[0].text
    assert [r.code for r in st._pin_fault_reasons(None)] == []
    assert _restored_audits(audit)[-1]["not_restored"] == ["ExposureTime"]
    assert not st.camera_notice()["restored"]
    world.cam.stuck.clear()                               # the other program closed
    assert st._ensure_profiles(prog, "test") == []
    assert world.cam.c["ExposureTime"][5] == -6
    assert not st.__dict__.get("_pin_faults")


def test_a_pinned_setting_the_camera_does_not_take_is_not_ready_in_test_mode_too(world, handle):
    taught = _taught(handle)
    world.cam.stuck.add("Gain")
    taught["Gain"] = 40
    st = _station(PinFleet(handle))
    problems = st._ensure_profiles(_program(taught), "test")
    assert len(problems) == 1 and problems[0].code == 2002
    assert "did not take the settings the program was taught with" in problems[0].text and "Gain" in problems[0].text
    # a program from before this version keeps its Test-mode behaviour (logged, judged)
    st = _station(PinFleet(handle))
    assert st._ensure_profiles(_program(taught, pinned=False, number=7), "test") == []


def test_the_stations_own_close_up_settings_are_put_back_without_an_audit(world, handle):
    audit = Audit()
    fleet = PinFleet(handle)
    st = _station(fleet, audit=audit)
    taught = _taught(handle)
    shot = _cam("shot_01", taught, aim=SimpleNamespace(camera_role="main", features={"Gain": 20}))
    prog = _program(taught, shots=[shot])
    st._ensure_profiles(prog, "test")
    world.outside("Gain", 20)                             # left by the station's own close-up (AimSpec.features)
    assert st._ensure_profiles(prog, "test") == []
    assert world.cam.c["Gain"][5] == 0 and _restored_audits(audit) == []


def test_a_role_on_its_station_default_is_kept_like_a_program_profile(world, handle):
    default = {"ExposureAuto": "Off", "ExposureTime": 15625.0, "Brightness": 0, "Gain": 0, "Contrast": 50}
    audit = Audit()
    fleet = PinFleet(handle, default=default)
    st = _station(fleet, audit=audit)
    prog = _program({}, pinned=False)
    assert st._ensure_profiles(prog, "test") == []
    world.outside("Contrast", 80)
    assert st._ensure_profiles(prog, "test") == []
    assert world.cam.c["Contrast"][5] == 50
    assert _restored_audits(audit)[0]["changes"] == {"Contrast": [50, 80]}


def test_the_check_before_every_trigger_costs_far_less_than_30_ms(world, handle):
    fleet = PinFleet(handle)
    st = _station(fleet)
    prog = _program(_taught(handle))
    st._ensure_profiles(prog, "test")
    costs = []
    for _ in range(40):
        st._ensure_profiles(prog, "test")
        assert st.__dict__["_pin_checked"]
        costs.append(st.__dict__["_pin_ms"])
    world.outside("ExposureTime", -4)
    st._ensure_profiles(prog, "test")
    restore_ms = st.__dict__["_pin_ms"]
    costs.sort()
    assert costs[len(costs) // 2] < 30.0 and max(costs) < 60.0, costs
    assert restore_ms < 60.0
    print(f"pin check: median {costs[len(costs) // 2]:.2f} ms, max {max(costs):.2f} ms, with a restore {restore_ms:.2f} ms")


def test_a_camera_without_a_cheap_read_back_is_not_checked_and_not_slowed():
    # GenICam cameras (the station holds their control channel: nobody else can write) and the stand-ins
    class Plain:
        def __init__(self):
            self.writes = []

        def binding(self, station, role):
            return SimpleNamespace(serial="CAM-1", driver_id="gige")

        def apply_profile(self, station, role, profile):
            self.writes.append(dict(profile.features))
            return SimpleNamespace(ok=True, mismatches={}, read_back=dict(profile.features))

    fleet = Plain()
    st = _station(fleet)
    prog = _program({"ExposureTime": 800.0, "Gain": 6.0})
    assert st._ensure_profiles(prog, "production") == []
    assert st._ensure_profiles(prog, "production") == []
    assert len(fleet.writes) == 1 and not st.__dict__["_pin_checked"]
