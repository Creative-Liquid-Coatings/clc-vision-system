"""Night 2, lane CAMERA: a new fixed USB camera works within a minute and stays fast.

Covers: discovery of a newly plugged camera (plug-in watch), the "Use for this station" binding flow (audited
replacement, PENDING, production still refused), the camera-missing state, the video mode choice and its remembered
override, fresh frames after the trigger with measured trigger-to-frame time, features a fixed camera does not have
(reported as not supported, never a failed cycle), and the focus / exposure setup helpers.
"""
from __future__ import annotations

import json
import math
import time
import types
from pathlib import Path
from urllib.parse import quote

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from clcvision.acquisition import assist, dshow, uvc
from clcvision.acquisition.base import FrameStatus
from clcvision.acquisition.registry import DriverRegistry
from clcvision.fleet import FleetServiceImpl
from clcvision.fleet.store import CameraRecord, FleetState, FleetStore, utc_now
from clcvision.model.camera import Binding, BindingState, CameraIdentity, CameraProfile, IdentityStrength
from clcvision.runtime.services import ServiceError
from clcvision.web.app import create_app
from clcvision.web.fakes import STATION, build_fake_context

# ---------------------------------------------------------------------------------------------- simulated USB world


def _ctl(lo, hi, value, auto_capable=False, auto=False, group="image"):
    return {"group": group, "min": lo, "max": hi, "step": 1, "default": value, "auto_capable": auto_capable,
            "manual_capable": True, "value": value, "auto": auto}


INTEGRATED = {"name": "Integrated Webcam", "path": r"\\?\usb#vid_0c45&pid_6737&mi_00#int#{guid}\global",
              "modes": [{"pixel_format": "MJPG", "width": 1920, "height": 1080, "fps": 30.0},
                        {"pixel_format": "YUY2", "width": 640, "height": 480, "fps": 30.0}],
              "controls": {"Brightness": _ctl(-64, 64, 0)}}
ELP = {"name": "HD USB Camera", "path": r"\\?\usb#vid_32e4&pid_9230&mi_00#elp#{guid}\global",
       "modes": [{"pixel_format": "MJPG", "width": 3840, "height": 2160, "fps": 30.0},
                 {"pixel_format": "YUY2", "width": 3840, "height": 2160, "fps": 1.0},
                 {"pixel_format": "MJPG", "width": 1920, "height": 1080, "fps": 30.0},
                 {"pixel_format": "MJPG", "width": 1280, "height": 720, "fps": 60.0}],
       "controls": {"Brightness": _ctl(-64, 64, 0), "Gain": _ctl(0, 100, 0),
                    "WhiteBalanceTemperature": _ctl(2800, 6500, 4600, auto_capable=True, auto=True),
                    "ExposureTime": {**_ctl(-13, -1, -7, auto_capable=True, group="camera"), "value_us": 7812.5},
                    "Zoom": _ctl(0, 0, 0, group="camera")}}          # single-value range: a fixed camera
OLD_PATH = r"\\?\usb#vid_1d6b&pid_0102&mi_00#oldptz#{guid}\global"


class World:
    """DirectShow as the drivers see it; tests plug cameras in and out."""

    def __init__(self):
        self.devices = [json.loads(json.dumps(INTEGRATED))]
        self.lists = 0           # full (mode) enumerations
        self.writes = []

    def plug(self, dev):
        self.devices.append(json.loads(json.dumps(dev)))

    def unplug(self, name):
        self.devices = [d for d in self.devices if d["name"] != name]

    def dev(self, path):
        return next((d for d in self.devices if d["path"].lower() == (path or "").lower()), None)

    def list_devices(self, *, modes=True, controls=False):
        if modes:
            self.lists += 1
        out = []
        for i, d in enumerate(self.devices):
            vid, pid = dshow.parse_usb_ids(d["path"])
            dev = {"index": i, "name": d["name"], "path": d["path"], "vid": vid, "pid": pid,
                   "vendor": dshow.vendor_name(vid)}
            if modes:
                dev["modes"] = [dict(m) for m in d["modes"]]
            out.append(dev)
        return out

    def device_index(self, path):
        return next((i for i, d in enumerate(self.devices) if d["path"].lower() == (path or "").lower()), None)

    def get_controls(self, path):
        d = self.dev(path)
        return {k: dict(v) for k, v in d["controls"].items()} if d else {}

    def set_controls(self, path, values):
        self.writes.append(dict(values))
        d = self.dev(path)
        autos = {v: k for k, v in dshow.AUTO_FEATURE.items()}
        for name, value in values.items():
            c = d["controls"].get(autos.get(name, name))
            if c is None:
                continue
            if name in autos:
                c["auto"] = str(value) == "Continuous"
                continue
            raw = float(value)
            if name == "ExposureTime":
                raw = round(math.log2(raw / 1e6))
                c["value_us"] = round(2.0 ** raw * 1e6, 1)
            c["value"] = int(min(max(round(raw), c["min"]), c["max"]))
            c["auto"] = False
        return self.get_controls(path)


class Cap:
    """cv2.VideoCapture stand-in: streams at the mode's frame rate; each image carries its own capture time."""

    def __init__(self, world, index):
        self.world = world
        self.dev = world.devices[index] if index < len(world.devices) else None
        m = (self.dev or INTEGRATED)["modes"][0]
        self.props = {cv2.CAP_PROP_FRAME_WIDTH: float(m["width"]), cv2.CAP_PROP_FRAME_HEIGHT: float(m["height"]),
                      cv2.CAP_PROP_FPS: 100.0, cv2.CAP_PROP_FOURCC: float(cv2.VideoWriter_fourcc(*m["pixel_format"]))}
        self.released = False
        self.sets = []
        self.stamps = []

    def isOpened(self):
        return self.dev is not None and not self.released

    def set(self, prop, value):
        self.sets.append((prop, value))
        self.props[prop] = float(value)
        return True

    def get(self, prop):
        return float(self.props.get(prop, 0.0))

    def read(self):
        time.sleep(0.01)
        if self.released or self.dev is None or self.dev not in self.world.devices:
            return False, None
        stamp = time.time_ns()
        self.stamps.append(stamp)
        img = np.zeros((24, 32, 3), np.uint8)
        img[0, 0:8, 0] = np.frombuffer(np.int64(stamp).tobytes(), np.uint8)    # capture time inside the image
        return True, img

    def release(self):
        self.released = True


def image_time(img):
    return int(np.frombuffer(np.ascontiguousarray(img[0, 0:8, 0]).tobytes(), np.int64)[0])


@pytest.fixture()
def world(monkeypatch):
    w = World()
    monkeypatch.setattr(dshow, "available", lambda: True)
    monkeypatch.setattr(dshow, "list_devices", w.list_devices)
    monkeypatch.setattr(dshow, "device_index", w.device_index)
    monkeypatch.setattr(dshow, "get_controls", w.get_controls)
    monkeypatch.setattr(dshow, "set_controls", w.set_controls)
    monkeypatch.setattr(uvc.UVCStreamHandle, "START_GRACE_S", 0.0)
    return w


class Audit:
    def __init__(self):
        self.events = []

    def log(self, event, user, details=None):
        json.dumps(details)
        self.events.append((event, user, details))


def make_fleet(tmp_path, world, *, old_bound=True):
    """FleetServiceImpl + the real UVCDriver on the simulated world; role main bound to an unplugged camera."""
    store = FleetStore(tmp_path / "fleet" / "fleet.json")
    if old_bound and not store.path.exists():
        old = uvc.serial_for_path(OLD_PATH)
        state = FleetState()
        state.cameras[old] = CameraRecord(CameraIdentity(serial=old, vendor="ValueHD", model="PTZ USB Camera",
                                                         driver_id="uvc", interface=OLD_PATH,
                                                         strength=IdentityStrength.WEAK, production_allowed=False),
                                          first_seen=utc_now(), last_seen=utc_now(), status="weak-identity")
        state.bindings[f"{STATION}/main"] = Binding(STATION, "main", old, BindingState.PENDING, utc_now(), "bound")
        store.save(state)
    settings = types.SimpleNamespace(data_dir=tmp_path, station_id=STATION, allow_weak_production=False)
    driver = uvc.UVCDriver(capture_factory=lambda i: Cap(world, i), use_dshow=True)
    audit = Audit()
    fleet = FleetServiceImpl(settings, DriverRegistry(settings, drivers=[driver]), audit=audit)
    fleet.WATCH_INTERVAL_S = 0.0
    return fleet, driver, audit


ELP_SERIAL = uvc.serial_for_path(ELP["path"])
INT_SERIAL = uvc.serial_for_path(INTEGRATED["path"])
OLD_SERIAL = uvc.serial_for_path(OLD_PATH)

# ---------------------------------------------------------------------------------------------- 1. discovery


def test_a_newly_plugged_camera_is_offered_and_the_unplugged_one_is_missing(tmp_path, world):
    fleet, _, _ = make_fleet(tmp_path, world)
    first = fleet.watch(STATION, force=True)
    assert first["new_cameras"] == []                       # the laptop's own webcam is not "a new camera"
    main = next(r for r in first["roles"] if r["role"] == "main")
    assert main["missing"] is True and main["present"] is False
    assert "Camera missing: PTZ USB Camera (role main)" in main["message"] and "same USB port" in main["action"]

    world.plug(ELP)
    st = fleet.watch(STATION)
    assert [c["serial"] for c in st["new_cameras"]] == [ELP_SERIAL]
    new = st["new_cameras"][0]
    assert new["title"] == "New camera found: ELP (Ailipu) HD USB Camera, up to 3840x2160 @ 30 fps"
    assert new["just_plugged"] is True and (new["vid"], new["pid"]) == ("32E4", "9230")
    assert "Use the new camera shown above" in next(r for r in st["roles"] if r["role"] == "main")["action"]
    assert any(c["serial"] == ELP_SERIAL and c["present"] is True for c in fleet.cameras())


def test_the_watch_is_cheap_when_nothing_changed(tmp_path, world):
    fleet, _, _ = make_fleet(tmp_path, world)
    fleet.watch(STATION, force=True)
    lists = world.lists
    for _ in range(5):
        fleet.watch(STATION)
    assert world.lists == lists                             # names-only list unchanged: no full discovery
    world.plug(ELP)
    fleet.watch(STATION)
    assert world.lists == lists + 1
    world.unplug("HD USB Camera")
    st = fleet.watch(STATION)
    assert st["new_cameras"] == [] and not any(c["serial"] == ELP_SERIAL and c["present"] for c in fleet.cameras())


def test_not_this_camera_stops_the_offer_and_is_remembered(tmp_path, world):
    fleet, _, audit = make_fleet(tmp_path, world)
    fleet.watch(STATION, force=True)
    world.plug(ELP)
    fleet.watch(STATION)
    assert fleet.ignore_camera(ELP_SERIAL, "casey") is True
    assert fleet.watch(STATION)["new_cameras"] == []
    again, _, _ = make_fleet(tmp_path, world)
    assert again.watch(STATION, force=True)["new_cameras"] == []
    assert ("fleet.ignore_camera", "casey", {"serial": ELP_SERIAL}) in audit.events


# ---------------------------------------------------------------------------------------------- 2. binding flow


def test_use_for_this_station_replaces_through_the_audited_path_and_stays_pending(tmp_path, world):
    fleet, _, audit = make_fleet(tmp_path, world)
    fleet.watch(STATION, force=True)
    world.plug(ELP)
    fleet.watch(STATION)
    b = fleet.use_for_station(STATION, "main", ELP_SERIAL, "casey")
    assert b.serial == ELP_SERIAL and b.state == BindingState.PENDING and "replacement accepted by casey" in b.reason
    assert [e[0] for e in audit.events if e[0].startswith("fleet.accept")] == ["fleet.accept_replacement"]
    assert fleet.binding_history(1)[0]["event"] == "replace"
    st = fleet.watch(STATION)
    assert st["new_cameras"] == [] and st["roles"][0]["present"] is True and not st["roles"][0]["missing"]
    assert fleet.use_for_station(STATION, "main", ELP_SERIAL, "casey").serial == ELP_SERIAL     # idempotent
    # production is still refused: a USB camera can be qualified up to CHALLENGED, never VERIFIED
    for s in (BindingState.CALIBRATED, BindingState.CHALLENGED):
        fleet.set_binding_state(STATION, "main", s, "ok", "casey")
    with pytest.raises(ServiceError) as err:
        fleet.set_binding_state(STATION, "main", BindingState.VERIFIED, "ok", "casey")
    assert err.value.code == "weak-identity"
    assert not next(c for c in fleet.cameras() if c["serial"] == ELP_SERIAL)["production_allowed"]
    frame = fleet.grab(STATION, "main", 2000)
    assert frame.status == FrameStatus.NON_PRODUCTION and frame.image.size and frame.meta["fresh"] is True
    fleet.close_all()


def test_use_for_this_station_binds_a_free_role(tmp_path, world):
    world.plug(ELP)
    fleet, _, audit = make_fleet(tmp_path, world, old_bound=False)
    fleet.watch(STATION, force=True)
    b = fleet.use_for_station(STATION, "main", ELP_SERIAL, "casey")
    assert b.state == BindingState.PENDING and [e[0] for e in audit.events if e[0] == "fleet.bind"] == ["fleet.bind"]


def _client(tmp_path, fleet, role="engineer"):
    ctx = build_fake_context(data_dir=tmp_path / "app")
    ctx.fleet = fleet
    client = TestClient(create_app(ctx, version="test"))
    client.cookies.set("clcv_user", quote(f"night2.cam|{role}", safe=""))
    return client, ctx


def test_routes_new_camera_use_for_station_and_test_mode(tmp_path, world):
    fleet, _, _ = make_fleet(tmp_path, world)
    fleet.watch(STATION, force=True)
    world.plug(ELP)
    client, ctx = _client(tmp_path, fleet, "technician")
    ov = client.get("/api/cameras").json()
    assert ov["plug"]["new_cameras"][0]["serial"] == ELP_SERIAL
    assert client.get("/api/cameras/watch").json()["roles"][0]["missing"] is True
    refused = client.post("/api/cameras/use-for-station", json={"serial": ELP_SERIAL})
    assert refused.status_code >= 400 and refused.json()["error"] == "forbidden"     # engineer and above
    client.cookies.set("clcv_user", quote("night2.cam|engineer", safe=""))
    ctx.station.set_mode("production", "test")
    r = client.post("/api/cameras/use-for-station", json={"serial": ELP_SERIAL})
    assert r.status_code == 200 and r.json()["state"] == "PENDING" and r.json()["station_mode"] == "test"
    assert ctx.station.status()["mode"] == "test"
    assert client.get("/api/cameras/watch").json()["new_cameras"] == []
    fleet.close_all()


def test_overview_without_a_plug_watch_still_works(tmp_path):
    client = TestClient(create_app(build_fake_context(data_dir=tmp_path), version="test"))
    client.cookies.set("clcv_user", quote("night2.cam|engineer", safe=""))
    assert client.get("/api/cameras").json()["plug"]["new_cameras"] == []
    assert client.get("/api/cameras/watch").json()["roles"] == []


# ---------------------------------------------------------------------------------------------- 3. modes


def test_best_useful_mode():
    modes = [{"pixel_format": "MJPG", "width": 3840, "height": 2160, "fps": 2.0},       # too slow
             {"pixel_format": "YUY2", "width": 3840, "height": 2160, "fps": 1.0},
             {"pixel_format": "MJPG", "width": 2592, "height": 1944, "fps": 15.0},
             {"pixel_format": "MJPG", "width": 1920, "height": 1080, "fps": 30.0},
             {"pixel_format": "YUY2", "width": 1920, "height": 1080, "fps": 5.0}]
    assert uvc.choose_mode(modes)["width"] == 2592                          # highest MJPG at >= 5 fps
    yuy = [m for m in modes if m["pixel_format"] == "YUY2"]
    assert uvc.choose_mode(yuy) == {"pixel_format": "YUY2", "width": 3840, "height": 2160, "fps": 1.0}
    assert uvc.choose_mode(modes, {"width": 1920, "height": 1080, "pixel_format": "YUY2"})["pixel_format"] == "YUY2"
    assert uvc.choose_mode(modes, {"width": 1920, "height": 1080})["pixel_format"] == "MJPG"
    assert uvc.choose_mode(modes, {"width": 999, "height": 999, "pixel_format": "MJPG"})["width"] == 2592
    assert uvc.choose_mode([]) is None
    assert uvc.mode_text(uvc.choose_mode(modes)) == "2592x1944 MJPG @ 15 fps"


def test_camera_opens_in_its_best_mode_and_a_chosen_mode_is_remembered(tmp_path, world):
    world.plug(ELP)
    fleet, driver, audit = make_fleet(tmp_path, world)
    fleet.watch(STATION, force=True)
    fleet.use_for_station(STATION, "main", ELP_SERIAL, "casey")
    info = fleet.controls(ELP_SERIAL)
    assert info["active_mode"] == {"pixel_format": "MJPG", "width": 3840, "height": 2160, "fps": 30.0}
    assert info["mode_choice"] == "auto" and info["mode_selectable"] is True
    out = fleet.set_mode(ELP_SERIAL, {"width": 1920, "height": 1080, "pixel_format": "MJPG"}, "casey")
    assert out["switched"] is True and out["target_text"] == "1920x1080 MJPG @ 30 fps"
    assert fleet.controls(ELP_SERIAL)["format"]["width"] == 1920
    assert json.loads((tmp_path / "fleet" / "fleet.json").read_text(encoding="utf-8"))["modes"][ELP_SERIAL]["width"] == 1920
    with pytest.raises(ServiceError):
        fleet.set_mode(ELP_SERIAL, {"width": 1000, "height": 700, "pixel_format": "MJPG"}, "casey")
    fleet.close_all()
    again, driver2, _ = make_fleet(tmp_path, world)                  # station restart: the choice comes back
    assert driver2.preferred_mode(ELP_SERIAL)["width"] == 1920
    again.watch(STATION, force=True)
    assert again.controls(ELP_SERIAL)["active_mode"]["width"] == 1920
    assert again.set_mode(ELP_SERIAL, None, "casey")["target"]["width"] == 3840          # back to auto
    assert any(e[0] == "fleet.set_mode" for e in audit.events)
    again.close_all()


# ---------------------------------------------------------------------------------------------- 4. fresh frames


def test_grab_returns_a_frame_taken_after_the_trigger_and_measures_the_wait(world):
    world.plug(ELP)
    cap = Cap(world, 1)
    ident = CameraIdentity(serial=ELP_SERIAL, vendor="ELP", model="HD USB Camera", driver_id="uvc",
                           strength=IdentityStrength.WEAK, production_allowed=False)
    h = uvc.UVCStreamHandle(ident, cap, 1, ELP["path"], "HD USB Camera", ELP["modes"])
    try:
        assert h.latest(2000) is not None
        for pause in (0.0, 0.3, 0.05):
            time.sleep(pause)                                # idle: the newest buffered frame is now old
            t_call = time.time_ns()
            f = h.grab(2000)
            assert image_time(f.image) > t_call              # exposed (captured) after the trigger
            assert f.meta["fresh"] is True and f.meta["frames_waited"] == uvc.UVCStreamHandle.FRESH_FRAMES
            assert 0 <= f.meta["trigger_to_frame_ms"] < 1000   # 0.0 under load; freshness: the image time above
        t = h.timing()
        assert t["grabs"] == 3 and t["avg_ms"] > 0 and t["max_ms"] >= t["avg_ms"] and t["fps"] > 10
    finally:
        h.close()


def test_open_asks_for_a_one_frame_buffer(tmp_path, world):
    world.plug(ELP)
    caps = []
    driver = uvc.UVCDriver(capture_factory=lambda i: caps.append(Cap(world, i)) or caps[-1], use_dshow=True)
    driver.discover()
    h = driver.open(ELP_SERIAL)
    try:
        assert (cv2.CAP_PROP_BUFFERSIZE, 1.0) in caps[0].sets
        assert h.controls()["active_mode"]["width"] == 3840
    finally:
        h.close()


# ---------------------------------------------------------------------------------------------- 5. fixed camera


P12_MAIN = {"Brightness": 50, "Gain": 2, "WhiteBalanceTemperature": 3600, "BalanceWhiteAuto": "Off", "Pan": 7,
            "Tilt": -12, "Zoom": 2000, "ExposureTime": 15625.0, "ExposureAuto": "Off", "Iris": 130, "Focus": 14900,
            "FocusAuto": "Off", "Width": 1920, "Height": 1080, "PixelFormat": "MJPG", "TriggerMode": "On"}


def test_features_a_fixed_camera_lacks_are_not_supported_not_failures(world):
    world.plug(ELP)
    ident = CameraIdentity(serial=ELP_SERIAL, vendor="ELP", model="HD USB Camera", driver_id="uvc",
                           strength=IdentityStrength.WEAK, production_allowed=False)
    h = uvc.UVCStreamHandle(ident, Cap(world, 1), 1, ELP["path"], "HD USB Camera", ELP["modes"])
    try:
        applied = h.apply_profile(CameraProfile("main", "", dict(P12_MAIN)))
        unsupported = applied.read_back["_unsupported"]
        assert set(unsupported) == {"Pan", "Tilt", "Zoom", "Iris", "Focus", "FocusAuto", "TriggerMode"}
        assert applied.ok, applied.mismatches                # the cycle does not fail on them
        assert all(applied.read_back[k] == "not supported" for k in unsupported)
        assert not any("Pan" in w or "Zoom" in w for w in world.writes)       # never written
        assert h.current_format()["width"] == 1920                            # an offered mode is applied
        sets = len(h._cap.sets)
        again = h.apply_profile(CameraProfile("main", "", {"Width": 1920, "Height": 1080, "PixelFormat": "MJPG"}))
        assert again.ok and len(h._cap.sets) == sets                         # same mode: no stream restart
        odd = h.apply_profile(CameraProfile("main", "", {"Width": 1000, "Height": 700}))
        assert odd.ok and set(odd.read_back["_unsupported"]) == {"Width", "Height"}
        info = h.controls()
        assert "Zoom" not in info["controls"] and info["capabilities"]["ptz"] is False
        assert info["capabilities"]["focus"] is False and info["capabilities"]["exposure"] is True
        assert info["capabilities"]["fixed"] == ["Zoom"]
    finally:
        h.close()


def test_unknown_control_list_keeps_the_old_strict_behaviour(world, monkeypatch):
    monkeypatch.setattr(dshow, "get_controls", lambda path: {})
    monkeypatch.setattr(dshow, "set_controls", lambda path, values: {})
    ident = CameraIdentity(serial="UVC-x", vendor="x", model="x", driver_id="uvc", strength=IdentityStrength.WEAK,
                           production_allowed=False)
    h = uvc.UVCStreamHandle(ident, Cap(world, 0), 0, "p", "x")
    try:
        applied = h.apply_profile(CameraProfile("main", "", {"Pan": 7}))
        assert not applied.ok and "Pan" in applied.mismatches            # cannot tell: reported as a mismatch
    finally:
        h.close()


def test_fleet_profile_summary_lists_unsupported_features(tmp_path, world):
    world.plug(ELP)
    fleet, _, _ = make_fleet(tmp_path, world)
    fleet.watch(STATION, force=True)
    fleet.use_for_station(STATION, "main", ELP_SERIAL, "casey")
    applied = fleet.apply_profile(STATION, "main", CameraProfile("main", "", dict(P12_MAIN)))
    assert applied.ok
    summary = next(c for c in fleet.cameras() if c["serial"] == ELP_SERIAL)["last_profile"]
    assert summary["ok"] is True and "Pan" in summary["unsupported"]
    assert not any("not supported" in w for s in fleet.health(STATION) for w in s.faults)
    fleet.close_all()


# ---------------------------------------------------------------------------------------------- 6. setup helpers


def _scene(seed=3, size=(1080, 1920)):
    rng = np.random.default_rng(seed)
    img = np.full(size + (3,), 120, np.uint8)
    for _ in range(80):
        x, y = int(rng.integers(0, size[1] - 200)), int(rng.integers(0, size[0] - 60))
        cv2.putText(img, "26241A63034581AW", (x, y + 40), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (20, 20, 20), 2, cv2.LINE_AA)
    return img


def test_focus_score_peaks_when_sharp():
    img = _scene()
    scores = [assist.focus_score(cv2.GaussianBlur(img, (0, 0), s) if s else img) for s in (0, 1, 2, 4, 8)]
    assert scores == sorted(scores, reverse=True) and scores[0] > 3 * scores[2]
    flat = img.copy()
    flat[:, :960] = 120                                            # left half has no detail
    assert assist.focus_score(flat, (0.05, 0.1, 0.3, 0.3)) < 1.0 < assist.focus_score(flat, (0.6, 0.1, 0.3, 0.3))
    assert assist.focus_score(np.zeros((0, 0), np.uint8)) == 0.0
    assert assist.clamp_box((0.9, 0.9, 0.5, 0.5)) == (0.5, 0.5, 0.5, 0.5)
    assert assist.clamp_box(("x", None, float("nan"), 0.001))[2:] == (0.02, 0.02)


def test_exposure_helper_counts_clipped_pixels():
    img = np.full((100, 200), 128, np.uint8)
    img[:10] = 255                                                  # 10 % highlights clipped
    img[10:15] = 0                                                  # 5 % shadows crushed
    st = assist.exposure_stats(img)
    assert st["clipped_high_pct"] == pytest.approx(10.0, abs=0.01) and st["clipped_low_pct"] == pytest.approx(5.0, abs=0.01)
    assert len(st["histogram"]) == 64 and max(st["histogram"]) == 1.0
    assert assist.exposure_hint(st) == "Too bright: lower exposure or gain"
    good = np.tile(np.linspace(20, 230, 200).astype(np.uint8), (50, 1))       # full range, nothing clipped
    assert assist.exposure_hint(assist.exposure_stats(good)) == ""
    assert assist.exposure_hint(assist.exposure_stats(np.full((50, 50), 90, np.uint8))) == "Dim: raise exposure a little"
    big = np.full((2160, 3840, 3), 40, np.uint8)
    out = assist.assist(big)
    assert out["box_px"] == [1344, 756, 1152, 648] and out["compute_ms"] < 500


def test_assist_and_live_preview_routes(tmp_path, world):
    world.plug(ELP)
    fleet, _, _ = make_fleet(tmp_path, world)
    fleet.watch(STATION, force=True)
    fleet.use_for_station(STATION, "main", ELP_SERIAL, "casey")
    client, _ = _client(tmp_path, fleet, "technician")
    a = client.get(f"/api/cameras/{ELP_SERIAL}/assist", params={"x": 0.1, "y": 0.1, "w": 0.5, "h": 0.5}).json()
    assert {"focus", "histogram", "clipped_high_pct", "clipped_low_pct", "box_px", "frame_id"} <= set(a)
    assert a["box"] == [0.1, 0.1, 0.5, 0.5]
    r = client.get(f"/api/cameras/live/{ELP_SERIAL}.jpg", params={"w": 640})
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    m = client.post(f"/api/cameras/{ELP_SERIAL}/mode", json={"width": 1280, "height": 720, "pixel_format": "MJPG"}).json()
    assert m["target_text"] == "1280x720 MJPG @ 60 fps" and not m["auto"]
    assert client.post(f"/api/cameras/{ELP_SERIAL}/mode", json={"auto": True}).json()["auto"] is True
    fleet.close_all()


# ---------------------------------------------------------------------------------------------- 7. page wiring


WEB = Path(__file__).resolve().parents[1] / "clcvision" / "web"


def test_cameras_page_wiring():
    page = (WEB / "static" / "js" / "page-cameras.js").read_text(encoding="utf-8")
    live = (WEB / "static" / "js" / "page-cameras-live.js").read_text(encoding="utf-8")
    html = (WEB / "templates" / "cameras.html").read_text(encoding="utf-8")
    css = (WEB / "static" / "css" / "cameras.css").read_text(encoding="utf-8")
    assert '"/static/css/cameras.css"' in html and 'id="plug"' in html
    assert '"Use for this station"' in page and 'needRole("engineer")' in page and "/api/cameras/watch" in page
    for needle in ("/assist?", "Reset peak", "Part fills", "Grid", "Fixed camera: no pan, tilt or zoom.", "/mode"):
        assert needle in live
    assert "#" not in css.replace("/*", "").split("*/")[-1] or all(
        not tok.startswith("#") for tok in css.split())                # no hard-coded colours, only variables
