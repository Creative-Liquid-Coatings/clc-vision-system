"""Split PTZ source: pictures from one camera, pan/tilt/zoom/focus from another device (lane PTZREAL, 2026-11-25)."""
from __future__ import annotations

import contextlib
import json
from types import SimpleNamespace
from urllib.parse import quote

import numpy as np
import pytest
from fastapi.testclient import TestClient

from clcvision.acquisition.base import Frame, FrameStatus
from clcvision.acquisition.registry import DriverRegistry
from clcvision.acquisition.replay import SyntheticDriver
from clcvision.fleet import FleetServiceImpl
from clcvision.ptz import split
from clcvision.ptz.control import FeaturePtz
from clcvision.ptz.service import PtzService, get_ptz
from clcvision.ptz.sim import PtzSimDriver, SimOptics
from clcvision.runtime.services import ServiceError
from clcvision.web.app import create_app
from clcvision.web.fakes import STATION, build_fake_context

PATH = "\\\\?\\usb#vid_2e7e&pid_085c&mi_00#fake#{65e8773d}\\global"


class Clock:
    def __init__(self, t: float = 1000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s


def _frame(value: int, ts: float, **meta) -> Frame:
    img = np.full((24, 32, 3), value, np.uint8)
    img[0, 0] = (value * 7) % 256
    return Frame(image=img, frame_id=value, timestamp_ns=int(ts * 1e9), camera_serial="NET-x",
                 status=FrameStatus.NON_PRODUCTION, meta=dict(meta))


class FakeControls:
    def __init__(self) -> None:
        self.values = {"Pan": 0, "Tilt": 0, "Zoom": 0, "Focus": 100}
        self.writes: list[dict] = []

    def read(self):
        rng = {"Pan": (-170, 170), "Tilt": (-90, 90), "Zoom": (0, 16384), "Focus": (0, 16384)}
        return {k: {"min": lo, "max": hi, "step": 1, "default": 0, "value": self.values[k], "auto": False,
                    "auto_capable": k == "Focus"} for k, (lo, hi) in rng.items()}

    def write(self, feats):
        self.writes.append(dict(feats))
        for k, v in feats.items():
            if k in self.values:
                self.values[k] = v
        return dict(self.values)


def test_links_file_round_trip_and_shorthand(tmp_path) -> None:
    assert split.load_links(tmp_path) == {}
    (tmp_path / "links.json").write_text(json.dumps({"NET-a": "UVC-b", "NET-c": {"controls": "UVC-d", "settle_s": 1},
                                                     "bad": {"nothing": 1}}), encoding="utf-8")
    links = split.load_links(tmp_path)
    assert links == {"NET-a": {"controls": "UVC-b"}, "NET-c": {"controls": "UVC-d", "settle_s": 1}}
    split.save_link(tmp_path, "NET-e", {"controls": "UVC-f"})
    split.save_link(tmp_path, "NET-a", None)
    assert set(split.load_links(tmp_path)) == {"NET-c", "NET-e"}
    assert split.control_serial(tmp_path, "NET-e") == "UVC-f" and split.control_serial(tmp_path, "zz") is None
    (tmp_path / "links.json").write_text("{broken", encoding="utf-8")
    assert split.load_links(tmp_path) == {}


def test_fresh_frame_rule_skips_frames_taken_before_the_settle_time() -> None:
    clock = Clock()
    stream = iter([_frame(1, 1000.05), _frame(2, 1000.30), _frame(3, 1000.55), _frame(4, 1000.70)])

    def grab(timeout_ms):
        f = next(stream)
        clock.t = f.timestamp_ns / 1e9 + 0.05
        return f
    ctl = FakeControls()
    be = split.SplitBackend(ctl, grab, settle_s=0.4, latency_s=0.1, clock=clock, sleep=clock.sleep)
    be.write({"Pan": 20})                       # at t=1000.0: frames must be taken at or after 1000.4
    f = be.grab(1000)
    # taken = GET start - latency: frame 1 (999.95), 2 (1000.2) are stale; frame 3 (1000.45) is the first fresh one
    assert f.frame_id == 3 and be.stats["stale"] == 2
    assert f.meta["split"]["age_s"] == pytest.approx(0.15, abs=1e-6)
    assert be.read()["Pan"]["value"] == 20 and ctl.writes == [{"Pan": 20}]
    # a non-motion write (exposure) does not make frames stale
    be.write({"Gain": 3})
    assert be.grab(1000).frame_id == 4


def test_source_age_and_duplicates() -> None:
    clock = Clock()
    frames = [_frame(5, 0, age_s=0.9), _frame(5, 0, age_s=0.1), _frame(5, 0, age_s=0.1), _frame(6, 0, age_s=0.1)]
    it = iter(frames)

    def grab(timeout_ms):
        clock.t += 0.2
        return next(it)
    be = split.SplitBackend(FakeControls(), grab, settle_s=0.0, latency_s=5.0, clock=clock, sleep=clock.sleep)
    be.write({"Tilt": -10})                     # t=1000: frames taken after 1000 count
    # no wall-clock timestamp (0): taken = arrival - the frame's own age (not the 5 s default latency)
    f = be.grab(1000)
    assert f.frame_id == 5 and be.stats["stale"] == 1
    assert be.grab(1000).frame_id == 6 and be.stats["duplicate"] == 1   # the same picture twice is not new


def test_timeout_when_no_fresh_frame_and_failed_frames_pass_through() -> None:
    clock = Clock()

    def stale(timeout_ms):
        clock.t += 0.5
        return _frame(int(clock.t) % 200, clock.t - 30.0)
    be = split.SplitBackend(FakeControls(), stale, settle_s=0.3, latency_s=0.0, max_wait_s=2.0, clock=clock,
                            sleep=clock.sleep)
    be.write({"Zoom": 4000})
    f = be.grab(500)
    assert int(f.status) == int(FrameStatus.TIMEOUT) and "no new picture" in f.meta["error"]
    bad = Frame(image=np.zeros((0, 0), np.uint8), frame_id=0, timestamp_ns=0, camera_serial="x",
                status=FrameStatus.TIMEOUT, meta={"error": "offline"})
    be2 = split.SplitBackend(FakeControls(), lambda t: bad, clock=clock, sleep=clock.sleep)
    assert be2.grab(100) is bad


def _sim():
    drv = PtzSimDriver(time_scale=25, width=320, height=180, fps=60, optics=SimOptics(width=320, height=180))
    return drv, drv.open("PTZSIM-01")


def _fake_dshow(handle):
    def get_controls(path):
        assert path == PATH
        return {k: dict(v) for k, v in (handle.controls()["controls"] or {}).items()}

    def set_controls(path, values):
        from clcvision.model.camera import CameraProfile
        handle.apply_profile(CameraProfile(role="ptz", imaging_class="manual", features=dict(values)))
        return get_controls(path)
    return SimpleNamespace(get_controls=get_controls, set_controls=set_controls)


class FakeFleet:
    """Picture camera NET-pic = the simulator's pictures; control camera UVC-ctl = a USB device path."""

    def __init__(self, handle, bound=()) -> None:
        self.h = handle
        self.bound = list(bound)
        self.borrowed: list[str] = []

    def cameras(self):
        return [{"serial": "NET-pic", "driver_id": "netcam", "model": "relay", "identity": {"serial": "NET-pic"},
                 "details": {"name": "Relay"}},
                {"serial": "UVC-ctl", "driver_id": "uvc", "model": "HD Camera",
                 "identity": {"serial": "UVC-ctl", "interface": PATH}, "details": {"name": "HD Camera"}}]

    @contextlib.contextmanager
    def borrow(self, serial, timeout_s=5.0):
        self.borrowed.append(serial)
        assert serial == "NET-pic"
        yield self.h

    def bindings(self):
        return [SimpleNamespace(serial=s, station=STATION, role="main") for s in self.bound]


def test_service_uses_the_link_pictures_from_one_camera_motors_from_another(tmp_path, monkeypatch) -> None:
    _drv, h = _sim()
    from clcvision.acquisition import dshow
    fake = _fake_dshow(h)
    monkeypatch.setattr(dshow, "get_controls", fake.get_controls)
    monkeypatch.setattr(dshow, "set_controls", fake.set_controls)
    ctx = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path), fleet=FakeFleet(h), station=None)
    svc = PtzService(ctx)
    split.save_link(svc.folder, "NET-pic", {"controls": "UVC-ctl", "settle_s": 0.05, "latency_s": 0.0})
    ptz = svc.control("NET-pic")
    assert isinstance(ptz, FeaturePtz) and isinstance(ptz.backend, split.SplitBackend)
    assert ptz.ranges()["pan"]["max"] == 170
    res = ptz.move(pan=12, tilt=-8, timeout_s=10)
    assert res.settled and res.pose["pan"] == 12 and res.pose["tilt"] == -8
    assert res.frame is not None and res.frame.meta["ptz"]["pan"] == pytest.approx(12, abs=0.5)
    assert ptz.backend.stats["commands"] >= 1 and set(ctx.fleet.borrowed) == {"NET-pic"}
    cams = {c["serial"]: c for c in svc.cameras()}
    assert cams["NET-pic"]["ptz"] is True and cams["NET-pic"]["via"] == "split"
    m = svc.model("NET-pic")                    # the control device's name selects the known lens defaults
    assert "known camera type" in m.source and abs(m.hfov(0) - 57.0) < 0.5


def test_station_roles_of_the_moving_camera_guard_the_link(tmp_path, monkeypatch) -> None:
    _drv, h = _sim()
    ctx = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path), fleet=FakeFleet(h, bound=["UVC-ctl"]),
                          station=SimpleNamespace(mode="production", busy=lambda: False))
    svc = PtzService(ctx)
    svc.guard("NET-pic")                          # not linked yet: the relay itself is not used by the station
    split.save_link(svc.folder, "NET-pic", {"controls": "UVC-ctl"})
    with pytest.raises(ServiceError) as e:
        svc.guard("NET-pic")
    assert e.value.code == "production-camera"


def test_unknown_control_camera_is_a_clear_error(tmp_path) -> None:
    _drv, h = _sim()
    ctx = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path), fleet=FakeFleet(h), station=None)
    svc = PtzService(ctx)
    split.save_link(svc.folder, "NET-pic", {"controls": "UVC-missing"})
    with pytest.raises(ServiceError) as e:
        svc.control("NET-pic")
    assert e.value.code == "camera-unavailable" and "not known" in str(e.value)


def test_routes_list_and_move_a_linked_camera(tmp_path, monkeypatch) -> None:
    """A fixed (synthetic) camera's picture moved by the PTZ simulator's motors ('camera' link) through the API."""
    monkeypatch.setenv("CLCV_DEV_CAMERAS", "1")
    settings = SimpleNamespace(data_dir=tmp_path / "fleet", station_id=STATION, allow_weak_production=False)
    sim = PtzSimDriver(time_scale=25, width=320, height=180, fps=60, optics=SimOptics(width=320, height=180))
    reg = DriverRegistry(settings, drivers=[sim, SyntheticDriver()])
    ctx = build_fake_context(data_dir=tmp_path / "app")
    fleet = FleetServiceImpl(settings, reg, audit=ctx.audit)
    ctx.fleet = fleet
    fleet.discover()
    monkeypatch.setattr(fleet, "bindings", lambda *a, **k: [])     # the fake station's Production camera aside
    try:
        synth = next(c["serial"] for c in fleet.cameras() if c["serial"] != "PTZSIM-01")
        svc = get_ptz(ctx)
        split.save_link(svc.folder, synth, {"controls": "PTZSIM-01", "via": "camera", "settle_s": 0.0,
                                            "latency_s": 0.0})
        svc.forget(synth)
        client = TestClient(create_app(ctx, version="test"))
        client.cookies.set("clcv_user", quote("Tech|technician", safe=""))
        cams = {c["serial"]: c for c in client.get("/api/ptz/cameras").json()}
        assert cams[synth]["ptz"] is True and cams[synth]["via"] == "split"
        r = client.post(f"/api/ptz/{synth}/move", json={"pan": 7, "wait": True})
        assert r.status_code == 200, r.text
        assert r.json()["pose"]["pan"] == 7
        assert svc.control("PTZSIM-01").pose()["pan"] == 7      # the motors that moved are the simulator's
    finally:
        fleet.close_all()


def test_coarse_pan_tilt_echo_counts_as_the_commanded_position() -> None:
    """The HD Camera reports Pan/Tilt rounded to a 5/3-degree grid (-21 -> -20) although it moves to -21."""
    import math

    class Api:
        def __init__(self) -> None:
            self.cmd = {"Pan": 0, "Tilt": 0, "Zoom": 0, "Focus": 10}

        def report(self, v):
            return math.floor(math.trunc(v / (5 / 3)) * (5 / 3))

        def get_controls(self, path):
            return {k: {"min": -170, "max": 170, "step": 1, "default": 0, "auto": False,
                        "value": self.report(v) if k in ("Pan", "Tilt") else v} for k, v in self.cmd.items()}

        def set_controls(self, path, values):
            self.cmd.update({k: v for k, v in values.items() if k in self.cmd})
            return self.get_controls(path)
    api = Api()
    ctl = split.DshowControls(PATH, api=api)
    assert ctl.write({"Pan": -21, "Tilt": -41})["Pan"] == -21
    c = ctl.read()
    assert c["Pan"]["value"] == -21 and c["Pan"]["reported"] == -20 and c["Tilt"]["value"] == -41
    api.cmd["Pan"] = -45                     # another program moved the head: its report is believed
    assert ctl.read()["Pan"]["value"] == -45 and ctl.read()["Pan"]["value"] == -45
    assert ctl.read()["Tilt"]["value"] == -41
    ptz = FeaturePtz("NET-x", split.SplitBackend(ctl, lambda t: _frame(1, 0), settle_s=0, latency_s=0))
    assert ptz.pose()["pan"] == -45



def test_cad_register_reduced_size_matches_the_silhouette_raster() -> None:
    """Real scour mosaic 2458 x 1755 px: register() reduced it to 877 rows, the silhouette raster to 878 (ValueError)."""
    from clcvision.cad.register import reduced_size
    for w, h in ((2458, 1755), (1920, 1080), (1229, 877), (3, 5)):
        assert reduced_size(w, h, 0.5) == (round(w * 0.5), round(h * 0.5))
