"""Lane CAMS: watch folder - the newest complete picture written after the trigger is the frame."""
from __future__ import annotations

import threading
import time

import cv2
import numpy as np
import pytest

from clcvision.acquisition.base import FrameStatus
from clcvision.acquisition.folder import WatchFolderDriver, serial_for_folder
from clcvision.model.camera import IdentityStrength


def _png(path, value=128, size=(40, 30)):
    cv2.imwrite(str(path), np.full((size[1], size[0], 3), value, np.uint8))


@pytest.fixture()
def drop(tmp_path):
    d = tmp_path / "drop"
    d.mkdir()
    return d


def _open(tmp_path, drop, **kw):
    drv = WatchFolderDriver(tmp_path / "wf.json")
    entry = drv.add(str(drop), kw.pop("pattern", "*.png"), "cam", **kw)
    return drv, drv.open(entry["serial"]), entry


def test_add_validates_and_gives_a_stable_weak_identity(tmp_path, drop):
    drv = WatchFolderDriver(tmp_path / "wf.json")
    with pytest.raises(ValueError):
        drv.add(str(tmp_path / "missing"), "*.png")
    with pytest.raises(ValueError):
        drv.add("relative\\path", "*.png")
    with pytest.raises(ValueError):
        drv.add(str(drop), "sub/*.png")
    entry = drv.add(str(drop), "*.png", "line drop")
    assert entry["serial"] == serial_for_folder(str(drop), "*.png") and entry["serial"].startswith("DIR-")
    info = drv.discover()[0]
    assert info.reachable and info.identity.strength == IdentityStrength.WEAK and not info.identity.production_allowed


def test_grab_waits_for_a_new_picture_and_ignores_old_ones(tmp_path, drop):
    _png(drop / "old.png", 10)
    _, h, _ = _open(tmp_path, drop)

    def write_later():
        time.sleep(0.3)
        _png(drop / "new.png", 200)

    threading.Thread(target=write_later).start()
    f = h.grab(2000)
    assert f.status == FrameStatus.NON_PRODUCTION and f.meta["file"] == "new.png" and f.meta["fresh"] is True
    assert int(f.image.mean()) > 150 and f.meta["trigger_to_frame_ms"] >= 250
    # never twice: the next grab times out instead of handing out new.png again
    t0 = time.monotonic()
    f2 = h.grab(300)
    assert f2.status == FrameStatus.TIMEOUT and f2.meta["code"] == "folder-timeout"
    assert time.monotonic() - t0 < 300 / 1000 + 4.5 + 0.5


def test_a_growing_file_is_only_taken_when_complete(tmp_path, drop):
    _, h, _ = _open(tmp_path, drop, stable_ms=200)
    ok, data = cv2.imencode(".png", np.full((300, 400, 3), 90, np.uint8))
    data = data.tobytes()
    path = drop / "slow.png"

    def slow_writer():
        with open(path, "wb") as fh:
            for i in range(0, len(data), max(1, len(data) // 5)):
                fh.write(data[i:i + max(1, len(data) // 5)])
                fh.flush()
                time.sleep(0.08)

    threading.Thread(target=slow_writer).start()
    f = h.grab(3000)
    assert f.status == FrameStatus.NON_PRODUCTION and f.image.shape[:2] == (300, 400)


def test_a_picture_written_just_before_the_trigger_counts(tmp_path, drop):
    _, h, _ = _open(tmp_path, drop, lookback_ms=1000)
    _png(drop / "same_plc_signal.png", 50)              # device and station triggered by the same PLC signal
    f = h.grab(1000)
    assert f.status == FrameStatus.NON_PRODUCTION and f.meta["file"] == "same_plc_signal.png"


def test_newest_of_several_new_pictures_wins(tmp_path, drop):
    _, h, _ = _open(tmp_path, drop, lookback_ms=1000)
    _png(drop / "a.png", 20)
    time.sleep(0.05)
    _png(drop / "b.png", 220)
    f = h.grab(1000)
    assert f.meta["file"] == "b.png"
    assert h.grab(200).status == FrameStatus.TIMEOUT       # a.png was spent with this trigger too


def test_latest_and_diagnostics_show_the_last_file(tmp_path, drop):
    _png(drop / "x.png", 70)
    drv, h, entry = _open(tmp_path, drop)
    assert h.latest().meta["file"] == "x.png"
    d = h.diagnostics()
    assert d["exists"] and d["files"] == 1 and d["newest_file"] == "x.png" and d["last_file_age_s"] is not None
    assert drv.diagnose(entry["serial"])["newest_file"] == "x.png"


def test_missing_folder_fails_closed(tmp_path, drop):
    _, h, _ = _open(tmp_path, drop)
    drop.rmdir()
    f = h.grab(200)
    assert f.status == FrameStatus.TIMEOUT and f.meta["code"] == "folder-missing"
