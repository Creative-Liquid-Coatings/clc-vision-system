"""Fleet service: protocol, bindings, transitions, persistence, swap detection, fail-closed grabbing, health."""
import inspect
import json
import threading
import types

import numpy as np
import pytest

from clcvision.acquisition.base import AppliedSettings, Frame, FrameStatus
from clcvision.acquisition.common import CameraNotFoundError
from clcvision.acquisition.registry import DriverRegistry
from clcvision.acquisition.replay import SIM_SERIAL, ReplayDriver, SyntheticDriver
from clcvision.acquisition.synthetic import render_part
from clcvision.fleet import FleetServiceImpl
from clcvision.model.camera import (BindingState, CameraIdentity, CameraInfo, CameraProfile, DriverInfo,
                                    IdentityStrength)
from clcvision.runtime.services import FleetService, ServiceError

S = BindingState
STATION = "station-1"


class FakeHandle:
    def __init__(self, driver, identity):
        self.identity = identity
        self.driver = driver
        self.closed = False
        self.count = 0

    def apply_profile(self, profile):
        mism = dict(self.driver.mismatches)
        read_back = {**profile.features, **{k: v[1] for k, v in mism.items()}}
        return AppliedSettings(dict(profile.features), read_back, mism, "f" * 64)

    def grab(self, timeout_ms=1000):
        if self.closed:
            raise RuntimeError("closed")
        if self.driver.fail_grabs:
            self.driver.fail_grabs -= 1
            raise OSError("cable unplugged")
        self.count += 1
        return Frame(image=self.driver.image, frame_id=self.count, timestamp_ns=1,
                     camera_serial=self.identity.serial, status=FrameStatus.OK)

    def close(self):
        self.closed = True
        self.driver.closed += 1


class FakeGigE:
    """Strong-identity driver whose cameras can be unplugged, swapped or re-flashed by the test."""

    def __init__(self, strength=IdentityStrength.STRONG, driver_id="fakegige"):
        self.driver_id = driver_id
        self.strength = strength
        self.present = {}
        self.fail_grabs = 0
        self.opens = 0
        self.closed = 0
        self.mismatches = {}
        self.image = render_part(3)

    def identity(self, serial):
        return CameraIdentity(serial=serial, vendor="Fake", model="GigE-1", driver_id=self.driver_id,
                              firmware=self.present[serial], strength=self.strength,
                              production_allowed=self.strength == IdentityStrength.STRONG)

    def info(self):
        return DriverInfo(self.driver_id, "Fake GigE", True, True)

    def discover(self):
        return [CameraInfo(self.identity(s)) for s in sorted(self.present)]

    def open(self, serial):
        if serial not in self.present:
            raise CameraNotFoundError(serial)
        self.opens += 1
        return FakeHandle(self, self.identity(serial))


class Audit:
    def __init__(self):
        self.events = []
        self.fail = False

    def log(self, event, user, details=None):
        if self.fail:
            raise OSError("audit disk full")
        json.dumps(details)
        self.events.append((event, user, details))


def make(tmp_path, *drivers, **settings_extra):
    settings = types.SimpleNamespace(data_dir=tmp_path, station_id=STATION, **settings_extra)
    registry = DriverRegistry(settings, drivers=[SyntheticDriver(), ReplayDriver(tmp_path), *drivers])
    audit = Audit()
    return FleetServiceImpl(settings, registry, audit), audit, settings, registry


@pytest.fixture()
def env(tmp_path):
    gige = FakeGigE()
    gige.present = {"CAM-A": "1.0"}
    fleet, audit, settings, registry = make(tmp_path, gige)
    yield types.SimpleNamespace(fleet=fleet, gige=gige, audit=audit, settings=settings, registry=registry,
                                tmp=tmp_path)
    fleet.close_all()


def verify(fleet, role, user="quality"):
    for state in (S.CALIBRATED, S.CHALLENGED, S.VERIFIED):
        fleet.set_binding_state(STATION, role, state, "", user)


def test_implements_fleet_protocol_exactly(env):
    for name, member in FleetService.__dict__.items():
        if name.startswith("_") or not callable(member):
            continue
        impl = getattr(env.fleet, name)
        assert list(inspect.signature(impl).parameters) == list(inspect.signature(member).parameters)[1:], name


def test_seed_binds_synthetic_test_camera_on_dev_instances(env):
    b = env.fleet.binding(STATION, "main")
    assert (b.serial, b.state, b.reason) == (SIM_SERIAL, S.VERIFIED, "synthetic test camera (development)")
    frame = env.fleet.grab(STATION, "main")
    assert frame.status == FrameStatus.NON_PRODUCTION and frame.image.shape == (960, 1280, 3)
    cams = {c["serial"]: c for c in env.fleet.cameras()}
    assert cams[SIM_SERIAL]["production_allowed"] is False
    assert cams[SIM_SERIAL]["bindings"][0]["state"] == "VERIFIED"
    json.dumps(env.fleet.cameras())
    assert [e[0] for e in env.audit.events] == ["fleet.seed"]


def test_persistence_round_trip(env):
    env.fleet.discover()
    env.fleet.bind(STATION, "side", "CAM-A", "eng")
    verify(env.fleet, "side")
    assert env.fleet.grab(STATION, "side").status == FrameStatus.OK
    base = env.fleet.set_baseline(STATION, "side", "eng")
    env.fleet.close_all()
    again = FleetServiceImpl(env.settings, env.registry, None)
    assert [(b.key, b.serial, b.state) for b in again.bindings()] == \
        [(f"{STATION}/main", SIM_SERIAL, S.VERIFIED), (f"{STATION}/side", "CAM-A", S.VERIFIED)]
    assert again.baseline(STATION, "side").focus_tenengrad == pytest.approx(base.focus_tenengrad)
    data = json.loads((env.tmp / "fleet" / "fleet.json").read_text(encoding="utf-8"))
    assert data["schema"] == 1 and data["cameras"]["CAM-A"]["identity"]["firmware"] == "1.0"
    assert not list((env.tmp / "fleet").glob("*.tmp-*"))
    assert again.binding_history(1)[0]["event"] == "baseline"


def test_binding_state_transitions(env):
    env.fleet.discover()
    env.fleet.bind(STATION, "side", "CAM-A", "eng")
    with pytest.raises(ServiceError) as err:
        env.fleet.set_binding_state(STATION, "side", S.CHALLENGED, "skip", "eng")
    assert err.value.code == "illegal-transition" and err.value.action
    env.fleet.set_binding_state(STATION, "side", "CALIBRATED", "scale ok", "eng")
    env.fleet.set_binding_state(STATION, "side", S.CHALLENGED, "", "eng")
    b = env.fleet.set_binding_state(STATION, "side", S.VERIFIED, "challenge passed", "quality")
    assert b.state == S.VERIFIED and b.reason == "challenge passed"
    with pytest.raises(ServiceError):
        env.fleet.set_binding_state(STATION, "side", S.CALIBRATED, "", "eng")
    assert env.fleet.set_binding_state(STATION, "side", S.FAULT, "lens bumped", "op").state == S.FAULT
    with pytest.raises(ServiceError):
        env.fleet.set_binding_state(STATION, "side", S.VERIFIED, "", "eng")
    assert env.fleet.set_binding_state(STATION, "side", S.PENDING, "", "eng").state == S.PENDING
    with pytest.raises(ServiceError) as err:
        env.fleet.set_binding_state(STATION, "side", "DONE", "", "eng")
    assert err.value.code == "invalid-state"
    assert ("fleet.binding_state", "quality") in [(e[0], e[1]) for e in env.audit.events]


def test_weak_identity_refused_unless_allowed(tmp_path):
    weak = FakeGigE(IdentityStrength.WEAK, driver_id="fakeuvc")
    weak.present = {"UVC-1234567890": None}
    fleet, *_ = make(tmp_path / "a", weak)
    fleet.discover()
    b = fleet.bind(STATION, "dev", "UVC-1234567890", "eng")
    assert "development only - weak identity" in b.reason
    fleet.set_binding_state(STATION, "dev", S.CALIBRATED, "", "eng")
    fleet.set_binding_state(STATION, "dev", S.CHALLENGED, "", "eng")
    with pytest.raises(ServiceError) as err:
        fleet.set_binding_state(STATION, "dev", S.VERIFIED, "", "eng")
    assert err.value.code == "weak-identity"
    assert fleet.binding(STATION, "dev").state == S.CHALLENGED
    allowed, *_ = make(tmp_path / "b", weak, allow_weak_production=True)
    allowed.discover()
    allowed.bind(STATION, "dev", "UVC-1234567890", "eng")
    verify(allowed, "dev")
    assert allowed.binding(STATION, "dev").state == S.VERIFIED


def test_virtual_cameras_reach_verified_but_never_production(env):
    folder = env.tmp / "replay" / "golden"
    folder.mkdir(parents=True)
    import cv2
    cv2.imwrite(str(folder / "a.png"), render_part(1))
    env.fleet.discover()
    b = env.fleet.bind(STATION, "replay", "RPL-golden", "eng")
    assert "weak identity" in b.reason
    verify(env.fleet, "replay")
    cams = {c["serial"]: c for c in env.fleet.cameras()}
    assert cams["RPL-golden"]["production_allowed"] is False and cams["RPL-golden"]["present"] is True
    assert cams["CAM-A"]["production_allowed"] is True
    assert env.fleet.grab(STATION, "replay").status == FrameStatus.NON_PRODUCTION


def test_swap_is_detected_and_needs_replacement(env):
    env.fleet.discover()
    env.fleet.bind(STATION, "side", "CAM-A", "eng")
    verify(env.fleet, "side")
    assert env.fleet.grab(STATION, "side").status == FrameStatus.OK
    env.gige.present = {"CAM-B": "1.0"}           # technician swapped the camera
    env.gige.fail_grabs = 1                       # the old handle dies with the unplug
    first = env.fleet.grab(STATION, "side")
    assert first.status == FrameStatus.INCOMPLETE and first.image.size == 0
    assert first.meta["code"] == "grab-failed" and "cable unplugged" in first.meta["error"]
    with pytest.raises(ServiceError) as err:
        env.fleet.open(STATION, "side")
    assert err.value.code == "camera-missing" and "CAM-B" in err.value.message and "Replace" in err.value.action
    frame = env.fleet.grab(STATION, "side")
    assert frame.status == FrameStatus.TIMEOUT and frame.image.size == 0 and frame.meta["code"] == "camera-missing"
    assert not frame.usable_for_production
    b = env.fleet.accept_replacement(STATION, "side", "CAM-B", "maint")
    assert b.state == S.PENDING and "CAM-A -> CAM-B" in b.reason
    assert env.fleet.grab(STATION, "side").camera_serial == "CAM-B"
    assert env.fleet.binding_history(1)[0]["event"] == "replace"
    assert "fleet.accept_replacement" in [e[0] for e in env.audit.events]
    with pytest.raises(ServiceError) as err:
        env.fleet.accept_replacement(STATION, "side", "CAM-B", "maint")
    assert err.value.code == "same-camera"


def test_grab_failure_fails_closed_and_reopens(env):
    env.fleet.discover()
    env.fleet.bind(STATION, "side", "CAM-A", "eng")
    assert env.fleet.grab(STATION, "side").status == FrameStatus.OK
    env.gige.fail_grabs = 1
    bad = env.fleet.grab(STATION, "side")
    assert bad.status == FrameStatus.INCOMPLETE and bad.image.shape == (0, 0) and bad.image.dtype == np.uint8
    assert env.gige.closed == 1
    assert env.fleet.grab(STATION, "side").status == FrameStatus.OK
    assert env.gige.opens == 2
    with pytest.raises(ServiceError) as err:
        env.fleet.grab(STATION, "unbound-role")
    assert err.value.code == "not-bound"


def test_bind_conflicts_and_unbind(env):
    with pytest.raises(ServiceError) as err:
        env.fleet.bind(STATION, "side", "CAM-A", "eng")
    assert err.value.code == "unknown-camera"
    env.fleet.discover()
    env.fleet.bind(STATION, "side", "CAM-A", "eng")
    assert env.fleet.bind(STATION, "side", "CAM-A", "eng").state == S.PENDING     # idempotent
    for station, role, serial, code in [("station-2", "top", "CAM-A", "camera-in-use"),
                                        (STATION, "main", "CAM-A", "role-bound"),
                                        (STATION, "a/b", "CAM-A", "invalid-name")]:
        with pytest.raises(ServiceError) as err:
            env.fleet.bind(station, role, serial, "eng")
        assert err.value.code == code
    env.fleet.unbind(STATION, "side", "eng", "moved to station-2")
    assert env.fleet.binding(STATION, "side") is None
    assert env.fleet.bind("station-2", "top", "CAM-A", "eng").state == S.PENDING
    with pytest.raises(ServiceError) as err:
        env.fleet.accept_replacement(STATION, "side", "CAM-A", "eng")
    assert err.value.code == "not-bound"


def test_health_against_baseline(env):
    env.fleet.grab(STATION, "main")
    env.fleet.set_baseline(STATION, "main", "eng")
    [sample] = env.fleet.health(STATION)
    assert sample.binding_key == f"{STATION}/main" and not sample.faults
    assert sample.metrics["focus_ratio"] == pytest.approx(1.0)
    assert any("development camera" in w for w in sample.warnings)

    handle = env.fleet.open(STATION, "main")
    handle.queue(seed=1, defect="blurred")
    env.fleet.grab(STATION, "main")
    [sample] = env.fleet.health(STATION)
    assert any("focus" in f for f in sample.faults) and sample.metrics["focus_ratio"] < 0.7

    applied = env.fleet.apply_profile(STATION, "main", CameraProfile("main", "sim", {"ExposureTime": 12500.0}))
    assert applied.ok
    handle.queue(seed=1)
    env.fleet.grab(STATION, "main")
    [sample] = env.fleet.health(STATION)
    assert not sample.faults and any("brightness" in w for w in sample.warnings)
    assert sample.metrics["brightness_drift_pct"] > 15
    cams = {c["serial"]: c for c in env.fleet.cameras()}
    assert cams[SIM_SERIAL]["last_health"]["binding_key"] == f"{STATION}/main"
    assert cams[SIM_SERIAL]["last_profile"]["ok"] is True


def test_profile_mismatch_and_failed_frames_are_health_faults(env):
    env.fleet.discover()
    env.fleet.bind(STATION, "side", "CAM-A", "eng")
    env.gige.mismatches = {"ExposureTime": (900.0, 1000.0)}
    applied = env.fleet.apply_profile(STATION, "side", CameraProfile("side", "c1", {"ExposureTime": 900.0}))
    assert not applied.ok
    env.gige.fail_grabs = 1
    env.fleet.grab(STATION, "side")
    side = [s for s in env.fleet.health(STATION) if s.binding_key.endswith("/side")][0]
    assert any("ExposureTime" in f for f in side.faults)
    assert any("INCOMPLETE" in f for f in side.faults)
    assert any("PENDING" in w for w in side.warnings)


def test_snapshot_and_close_all(env):
    with pytest.raises(ServiceError) as err:
        env.fleet.snapshot("CAM-A")
    assert err.value.code == "unknown-camera"
    env.fleet.discover()
    frame = env.fleet.snapshot("CAM-A")
    assert frame.status == FrameStatus.OK and env.gige.closed == 1       # temporary handle released
    env.fleet.bind(STATION, "side", "CAM-A", "eng")
    env.fleet.grab(STATION, "side")
    assert {c["serial"]: c["open"] for c in env.fleet.cameras()}["CAM-A"] is True
    env.fleet.close_all()
    env.fleet.close_all()
    assert env.gige.closed == 2
    assert not any(c["open"] for c in env.fleet.cameras())


def test_required_audit_failure_blocks_the_change(env):
    env.fleet.discover()
    env.audit.fail = True
    with pytest.raises(ServiceError) as err:
        env.fleet.bind(STATION, "side", "CAM-A", "eng")
    assert err.value.code == "audit-failed"
    assert env.fleet.binding(STATION, "side") is None
    env.fleet.set_binding_state(STATION, "main", S.FAULT, "safer state always applies", "op")
    assert env.fleet.binding(STATION, "main").state == S.FAULT


def test_corrupt_state_is_moved_aside_not_reseeded(tmp_path):
    path = tmp_path / "fleet" / "fleet.json"
    path.parent.mkdir(parents=True)
    path.write_text("{ not json", encoding="utf-8")
    fleet, audit, *_ = make(tmp_path)
    assert fleet.bindings() == []
    assert list((tmp_path / "fleet").glob("fleet.json.corrupt-*"))
    assert json.loads(path.read_text(encoding="utf-8"))["history"][0]["event"] == "state-recovered"
    assert audit.events[0][0] == "fleet.state_recovered"


def test_firmware_change_sends_binding_back_to_pending(env):
    env.fleet.discover()
    env.fleet.bind(STATION, "side", "CAM-A", "eng")
    verify(env.fleet, "side")
    env.gige.present["CAM-A"] = "2.0"
    env.fleet.discover()
    b = env.fleet.binding(STATION, "side")
    assert b.state == S.PENDING and "firmware changed 1.0 -> 2.0" in b.reason


def test_concurrent_grabs_are_serialised(env):
    frames = []
    lock = threading.Lock()

    def worker():
        for _ in range(3):
            f = env.fleet.grab(STATION, "main")
            with lock:
                frames.append(f.frame_id)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert sorted(frames) == list(range(1, 13))
