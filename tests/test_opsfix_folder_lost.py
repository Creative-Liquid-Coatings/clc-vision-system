"""OPSFIX (QA4-B m2): a watch-folder camera whose folder disappears is reported lost like any lost camera
(fleet.camera_lost, NOT READY 2001 with the folder named) and back when the folder can be read again."""
from __future__ import annotations

import json
import time

import pytest

from clcvision.acquisition import folder as folder_mod
from clcvision.acquisition.folder import WatchFolderDriver
from clcvision.fleet import reconnect
from tests.test_ops_reconnect import bare, binding, names


@pytest.fixture()
def watch(tmp_path, monkeypatch):
    monkeypatch.setattr(reconnect, "GRACE_S", -1.0)          # no first-frame grace in the test
    pics = tmp_path / "share" / "cam1"
    pics.mkdir(parents=True)
    (pics / "old.png").write_bytes(b"x")
    cfg = tmp_path / "watch_folders.json"
    cfg.write_text(json.dumps([{"path": str(pics), "name": "Line 1 folder"}]), encoding="utf-8")
    drv = WatchFolderDriver(cfg)
    serial = drv.configured()[0]["serial"]
    return drv, serial, pics


def _settle(h) -> dict:
    """liveness() answers from a background listing: ask until a listing started now has answered."""
    lv = h.liveness()
    for _ in range(200):
        time.sleep(0.02)
        if h._probe.get("started") is None:
            return h.liveness()
    return lv


def _quiet(h) -> None:
    for _ in range(200):
        if h._probe.get("started") is None:
            return
        time.sleep(0.02)


def test_liveness_of_a_readable_folder_is_fine(watch):
    drv, serial, _pics = watch
    h = drv.open(serial)
    lv = _settle(h)
    assert lv["error"] is None and lv["streaming"] is True and lv["control_lost"] is None
    assert lv["last_frame_age_s"] is not None and lv["last_frame_age_s"] >= 0


def test_folder_gone_is_lost_then_back(watch):
    drv, serial, pics = watch
    f = bare([binding(serial)], drv.open)
    f.hold_bound()
    _settle(f._handles[serial])
    _quiet(f._handles[serial])
    f.hold_bound()
    assert names(f) == [] and reconnect.lost_reason(f, serial) is None

    _quiet(f._handles[serial])
    pics.rename(pics.with_name("cam1-away"))                 # the network share dropped
    _settle(f._handles[serial])
    _quiet(f._handles[serial])
    f.hold_bound()
    assert names(f) == ["fleet.camera_lost"]
    lost = dict(f.events)["fleet.camera_lost"]
    assert str(pics) in lost["reason"] and "not there" in lost["reason"]
    text, _action = reconnect.lost_reason(f, serial)
    assert f"Camera {serial} lost" in text and str(pics) in text
    assert "check that the folder or network share is there and readable" in text
    assert not f._handles[serial].closed                      # no reopen churn: the handle stays

    _settle(f._handles[serial])
    _quiet(f._handles[serial])
    f.hold_bound()                                            # still gone: no second 'lost'
    assert names(f) == ["fleet.camera_lost"]

    _quiet(f._handles[serial])
    pics.with_name("cam1-away").rename(pics)                  # share back
    _settle(f._handles[serial])
    _quiet(f._handles[serial])
    f.hold_bound()
    assert names(f) == ["fleet.camera_lost", "fleet.camera_back"]
    assert reconnect.lost_reason(f, serial) is None


def test_a_folder_that_does_not_answer_never_blocks_the_keeper(watch, monkeypatch):
    drv, serial, _pics = watch
    h = drv.open(serial)
    _settle(h)
    _quiet(h)
    monkeypatch.setattr(folder_mod, "PROBE_TIMEOUT_S", 0.05)
    gate = {"hang": True}
    real = h._probe_once

    def hanging():
        while gate["hang"]:
            time.sleep(0.01)
        real()
    h._probe_once = hanging
    t0 = time.monotonic()
    h.liveness()                                              # starts the hanging listing
    time.sleep(0.1)
    lv = h.liveness()
    assert time.monotonic() - t0 < 1.5
    assert lv["error"] and "does not answer" in lv["error"]
    gate["hang"] = False
    _quiet(h)
    h._probe_once = real
    assert _settle(h)["error"] is None


def test_station_not_ready_2001_names_the_folder(tmp_path, watch):
    from tests.test_runtime_fakes import Rig
    drv, serial, pics = watch
    rig = Rig(tmp_path / "rig")
    try:
        main = rig.fleet.bindings()[0].serial
        h = drv.open(serial)
        _settle(h)
        _quiet(h)
        pics.rename(pics.with_name("cam1-away"))
        lv = _settle(h)
        e = reconnect.tracker(rig.fleet).entry(main, "station-1/main")
        e.update(state="lost", lost_since=time.time() - 3, reason=lv["error"], tries=1)
        hit = [r for r in rig.station.status()["not_ready_reasons"] if r["code"] == 2001]
        assert hit and str(pics) in hit[0]["text"] and "network share" in hit[0]["text"]
    finally:
        rig.close()
