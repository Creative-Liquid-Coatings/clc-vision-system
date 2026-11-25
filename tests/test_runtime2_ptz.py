"""Lane RUNTIME2 (2026-11-25): PTZ moves are verified (item 5)."""
from __future__ import annotations

import time
from typing import Any

from clcvision.ptz.control import FeaturePtz, HandleBackend, describe_missed
from clcvision.ptz.sim import PtzSimDriver, SimOptics


class LossyBackend:
    """Over the USB controls a zoom command sometimes never arrives (it reads 0, lane PTZ2): the first 'lose' writes
    that carry a zoom drop it."""

    def __init__(self, inner: Any, lose: int) -> None:
        self.inner, self.lose, self.dropped = inner, lose, 0
        self.latency_s = getattr(inner, "latency_s", 0.0)

    def read(self) -> dict[str, Any]:
        return self.inner.read()

    def grab(self, timeout_ms: int = 1000) -> Any:
        return self.inner.grab(timeout_ms)

    def write(self, feats: dict[str, Any]) -> dict[str, Any]:
        if self.lose > 0 and "Zoom" in feats:
            self.lose -= 1
            self.dropped += 1
            feats = {k: v for k, v in feats.items() if k != "Zoom"}
        return self.inner.write(feats) if feats else {}


def _ptz(lose: int) -> tuple[FeaturePtz, LossyBackend]:
    o = SimOptics(width=320, height=180)
    d = PtzSimDriver(width=320, height=180, optics=o, fps=60, time_scale=4.0)
    h = d.open("PTZSIM-01")
    be = LossyBackend(HandleBackend.of(h), lose)
    return FeaturePtz("PTZSIM-01", be), be


def test_a_zoom_that_does_not_arrive_is_sent_once_more():
    ptz, be = _ptz(lose=1)
    res = ptz.move(pan=0, tilt=0, zoom=8000, timeout_s=20)
    assert res.settled and res.resent == 1 and be.dropped == 1 and res.error == "", res
    assert abs(float(res.pose["zoom"]) - 8000) <= 64


def test_a_zoom_that_never_arrives_fails_clearly_and_soon():
    ptz, be = _ptz(lose=99)
    t0 = time.perf_counter()
    res = ptz.move(pan=0, tilt=0, zoom=8000, timeout_s=20)
    took = time.perf_counter() - t0
    assert not res.settled and res.resent == 1 and be.dropped == 2
    start = int(ptz.pose()["zoom"])            # where the zoom stayed (the simulator starts at 2000)
    assert f"zoom 8000 (it reports {start})" in res.error and "sent twice" in res.error, res.error
    assert res.to_dict()["error"] == res.error and ptz.stats["missed"] == 1
    assert took < 10.0                     # not the whole 20 s timeout


def test_describe_missed_in_plain_words():
    assert describe_missed({"zoom": (12000, 0), "pan": (7.0, 3.5)}) == "zoom 12000 (it reports 0), pan 7 (it reports 3.5)"
    assert describe_missed({}) == "the target"


# ------------------------------------------------------------------ 4. a PTZ job holds its camera
import threading  # noqa: E402
from types import SimpleNamespace  # noqa: E402

import numpy as np  # noqa: E402

from clcvision.acquisition.base import Frame  # noqa: E402
from clcvision.acquisition.registry import DriverRegistry  # noqa: E402
from clcvision.fleet.service import FleetServiceImpl  # noqa: E402
from clcvision.ptz import service as ptz_service  # noqa: E402


class _Handle:
    def __init__(self, serial: str) -> None:
        self.serial, self.closed = serial, False

    def grab(self, timeout_ms: int = 1000) -> Frame:
        return Frame(np.zeros((4, 4), np.uint8), 1, 0, self.serial)

    def close(self) -> None:
        self.closed = True


def _bare(serials: list[str]) -> FleetServiceImpl:
    f = FleetServiceImpl.__new__(FleetServiceImpl)
    f._lock = threading.RLock()
    f._handles = {}
    f._serial_locks = {}
    bs = [SimpleNamespace(serial=s, key=f"s1/r{i}", station="s1", role=f"r{i}") for i, s in enumerate(serials)]
    f._state = SimpleNamespace(bindings={b.key: b for b in bs}, cameras={})
    f._audit = lambda *a, **k: None
    f.opens = []

    def open_serial(serial: str, key: str) -> _Handle:
        f.opens.append(serial)
        h = f._handles[serial] = _Handle(serial)
        return h

    f._open_serial = open_serial
    f.KEEP_RETRY_S, f.KEEP_RETRY_MAX_S = 0.05, 0.1
    return f


def test_the_keeper_leaves_a_camera_alone_while_a_ptz_job_holds_it():
    f = _bare(["PTZ-1", "FIX-2"])
    held = {"PTZ-1": "calibrate j1"}
    f.set_ptz_job_probe(lambda s: held.get(s))
    st = f.hold_bound()
    assert f.opens == ["FIX-2"]                                   # the other camera is kept open as before
    assert st["PTZ-1"]["state"] == "lent" and "calibrate j1" in st["PTZ-1"]["message"]
    f.hold_bound()
    assert f.opens == ["FIX-2"]                                   # still not reopened mid-job
    held.clear()                                                  # the job ended
    st = f.hold_bound()
    assert f.opens == ["FIX-2", "PTZ-1"] and st["PTZ-1"]["state"] == "open"
    # an open camera stays open while a job holds it (the job borrows that handle)
    held["PTZ-1"] = "panorama j2"
    f.hold_bound()
    assert f.opens == ["FIX-2", "PTZ-1"] and not f._handles["PTZ-1"].closed


def test_ptz_job_finds_the_job_of_this_fleet_including_split_links(tmp_path, monkeypatch):
    f = _bare(["UVC-1"])
    jobs = {"NET-pic": ("j9", "calibrate")}
    svc = SimpleNamespace(ctx=SimpleNamespace(fleet=f), folder=tmp_path, _jobs=jobs,
                          active_job=lambda s: jobs.get(s))
    other = SimpleNamespace(ctx=SimpleNamespace(fleet=object()), folder=tmp_path, _jobs={"UVC-1": ("x", "focus")},
                            active_job=lambda s: ("x", "focus"))
    monkeypatch.setattr(ptz_service, "_SERVICES", {"a": other, "b": svc})
    monkeypatch.setattr("clcvision.ptz.split.control_serial",
                        lambda folder, serial: "UVC-1" if serial == "NET-pic" else None)
    assert f.ptz_job("NET-pic") == "calibrate j9"                 # the picture camera of the job
    assert f.ptz_job("UVC-1") == "calibrate j9"                   # the camera that moves for it (split link)
    assert f.ptz_job("OTHER") is None
    jobs.clear()
    assert f.ptz_job("UVC-1") is None                             # the other app's job is not ours


def test_the_station_neither_writes_settings_nor_triggers_while_a_ptz_job_holds_the_camera(tmp_path):
    from tests.test_runtime_aim import PtzStation, ptz_program, world
    rig = PtzStation(tmp_path / "s", world(), ptz_program())
    try:
        job = {"PTZ0001": "calibrate j7"}
        rig.fleet.ptz_job = lambda s: job.get(s)
        before = len(rig.fleet.applied)
        rig.station._prepare_cameras(ptz_program())
        assert len(rig.fleet.applied) == before                     # the program's view is not written mid-job
        res = rig.station.trigger(user="alice")
        assert res.total.name != "OK"
        assert res.total.name == "NOT_EVALUATED" and "in use by a PTZ job (calibrate j7)" in str(res), res
        assert len(rig.fleet.applied) == before                     # and the trigger did not move it either
        job.clear()
        assert rig.station.trigger(user="alice").total.name == "OK"
    finally:
        rig.close()


def test_opening_a_ptz_camera_never_moves_it(tmp_path, monkeypatch):
    monkeypatch.setenv("CLCV_DEV_CAMERAS", "1")
    settings = SimpleNamespace(data_dir=tmp_path / "fleet", station_id="station-1", allow_weak_production=False)
    o = SimOptics(width=320, height=180)
    drv = PtzSimDriver(time_scale=25, width=320, height=180, fps=60, optics=o)
    reg = DriverRegistry(settings, drivers=[drv])
    fleet = FleetServiceImpl(settings, reg)
    try:
        fleet.discover()
        cam = drv.camera("PTZSIM-01")
        cam.command(pan=17, tilt=-9, zoom=9000)
        time.sleep(1.0)
        before = dict(cam.physical()) if isinstance(cam.physical(), dict) else cam.physical()
        fleet.snapshot("PTZSIM-01")                                   # opens the camera (station default captured)
        with fleet.borrow("PTZSIM-01") as h:                          # ... and the way a PTZ job opens it
            assert h is not None
        time.sleep(0.3)
        after = dict(cam.physical()) if isinstance(cam.physical(), dict) else cam.physical()
        assert after == before, (before, after)
    finally:
        fleet.close_all()
