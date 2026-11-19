"""Replay folders and the SIM-CAM-01 simulation camera."""
import cv2
import numpy as np
import pytest

from clcvision.acquisition.base import CameraHandle, CameraDriver, FrameStatus
from clcvision.acquisition.common import CameraNotFoundError
from clcvision.acquisition.replay import (SIM_SERIAL, ReplayDriver, SyntheticDriver, scheduled_defect)
from clcvision.acquisition.synthetic import DEFECTS
from clcvision.model.camera import CameraProfile, IdentityStrength


def _write(path, value, size=(40, 30)):
    path.parent.mkdir(parents=True, exist_ok=True)
    img = np.full((size[1], size[0], 3), value, np.uint8)
    assert cv2.imwrite(str(path), img)
    return img


@pytest.fixture()
def replay_root(tmp_path):
    root = tmp_path / "replay"
    _write(root / "line1" / "b.png", 20)
    _write(root / "line1" / "A.png", 10)
    _write(root / "line1" / "c.bmp", 30)
    (root / "line1" / "notes.txt").write_text("not an image")
    (root / "empty").mkdir(parents=True)
    _write(root / "line2" / "x.jpg", 200)
    return tmp_path


def test_replay_discover_lists_folders_with_images(replay_root):
    driver = ReplayDriver(replay_root)
    assert isinstance(driver, CameraDriver)
    info = driver.info()
    assert info.installed and info.ready and not info.production
    cams = driver.discover()
    assert [c.identity.serial for c in cams] == ["RPL-line1", "RPL-line2"]
    ident = cams[0].identity
    assert ident.vendor == "CLC" and ident.model == "Replay folder" and ident.driver_id == "replay"
    assert ident.strength == IdentityStrength.WEAK and ident.production_allowed is False
    assert cams[0].details["images"] == 3
    assert ReplayDriver(replay_root / "nothing").discover() == []


def test_replay_cycles_sorted_files_and_loops(replay_root):
    handle = ReplayDriver(replay_root).open("RPL-line1")
    assert isinstance(handle, CameraHandle)
    frames = [handle.grab() for _ in range(5)]
    assert [int(f.image[0, 0, 0]) for f in frames] == [10, 20, 30, 10, 20]
    assert [f.frame_id for f in frames] == [1, 2, 3, 4, 5]
    assert all(f.status == FrameStatus.NON_PRODUCTION and not f.usable_for_production for f in frames)
    assert frames[0].meta["source"].endswith("A.png") and frames[0].meta["defect"] is None
    assert frames[0].camera_serial == "RPL-line1" and frames[0].timestamp_ns > 0
    handle.close()
    with pytest.raises(RuntimeError):
        handle.grab()


def test_replay_picks_up_new_files_after_wrap(replay_root):
    handle = ReplayDriver(replay_root).open("RPL-line2")
    assert int(handle.grab().image[0, 0, 0]) > 150
    _write(replay_root / "replay" / "line2" / "y.png", 77)
    values = [int(handle.grab().image[0, 0, 0]) for _ in range(3)]
    assert values[-1] == 77                              # the folder is re-scanned at every wrap


def test_replay_queue_forces_next_frames(replay_root, tmp_path):
    handle = ReplayDriver(replay_root).open("RPL-line1")
    special = tmp_path / "special.png"
    _write(special, 99)
    handle.queue(special)
    handle.queue(np.full((8, 8), 7, np.uint8))
    first, second, third = handle.grab(), handle.grab(), handle.grab()
    assert int(first.image[0, 0, 0]) == 99 and first.meta["queued"] is True
    assert second.image.shape == (8, 8) and int(second.image[0, 0]) == 7
    assert int(third.image[0, 0, 0]) == 10              # regular sequence resumes
    with pytest.raises(TypeError):
        handle.queue({"seed": 1})
    with pytest.raises(FileNotFoundError):
        handle.queue(tmp_path / "missing.png")


def test_replay_bad_file_fails_closed_and_continues(replay_root):
    folder = replay_root / "replay" / "line3"
    folder.mkdir()
    (folder / "a.png").write_bytes(b"not a png")
    _write(folder / "b.png", 5)
    handle = ReplayDriver(replay_root).open("RPL-line3")
    bad = handle.grab()
    assert bad.status == FrameStatus.INCOMPLETE and bad.image.size == 0 and "error" in bad.meta
    assert int(handle.grab().image[0, 0, 0]) == 5


@pytest.mark.parametrize("serial", ["RPL-..", "RPL-../line1", "RPL-", "RPL-empty", "line1", "RPL-a/b"])
def test_replay_open_refuses_bad_serials(replay_root, serial):
    with pytest.raises(CameraNotFoundError):
        ReplayDriver(replay_root).open(serial)


def test_replay_apply_profile_reads_back_request(replay_root):
    handle = ReplayDriver(replay_root).open("RPL-line1")
    profile = CameraProfile(role="main", imaging_class="sim", features={"ExposureTime": 900.0, "Gain": 0.0})
    applied = handle.apply_profile(profile)
    assert applied.ok and applied.read_back == profile.features
    assert applied.settings_sha256 == profile.settings_sha256()
    assert handle.grab().settings_hash == profile.settings_sha256()


def test_defect_schedule():
    assert [scheduled_defect(n) for n in range(1, 5)] == [None] * 4
    assert scheduled_defect(5) == DEFECTS[0] and scheduled_defect(10) == DEFECTS[1]
    assert scheduled_defect(5 * len(DEFECTS) + 5) == DEFECTS[0]
    assert scheduled_defect(5, every=0) is None


def test_synthetic_camera_sequence_queue_and_profile():
    driver = SyntheticDriver()
    cams = driver.discover()
    assert [c.identity.serial for c in cams] == [SIM_SERIAL]
    assert cams[0].identity.production_allowed is False and cams[0].identity.strength == IdentityStrength.WEAK
    with pytest.raises(CameraNotFoundError):
        driver.open("SIM-CAM-02")
    handle = driver.open(SIM_SERIAL)
    frames = [handle.grab() for _ in range(5)]
    assert [f.meta["defect"] for f in frames] == [None, None, None, None, DEFECTS[0]]
    assert frames[0].image.shape == (960, 1280, 3) and frames[0].status == FrameStatus.NON_PRODUCTION
    assert frames[0].meta["truth"]["label_text"] == "PT01356769|1"
    again = driver.open(SIM_SERIAL).grab()
    assert np.array_equal(again.image, frames[0].image)       # fresh handle replays the same sequence

    handle.queue(seed=42, defect="bare_hole")
    queued = handle.grab()
    assert queued.meta["seed"] == 42 and queued.meta["defect"] == "bare_hole" and queued.meta["queued"]
    with pytest.raises(TypeError):
        handle.queue(speed=3)
    with pytest.raises(ValueError):
        handle.queue({"defect": "dent"})

    base = handle.grab()
    handle.apply_profile(CameraProfile("main", "sim", {"PixelFormat": "Mono8", "ExposureTime": 5000.0}))
    handle.queue(seed=base.meta["seed"])
    dim = handle.grab()
    assert dim.image.ndim == 2
    assert dim.image.mean() < 0.65 * cv2.cvtColor(base.image, cv2.COLOR_BGR2GRAY).mean()
    with pytest.raises(ValueError):
        handle.apply_profile(CameraProfile("main", "sim", {"ExposureTime": -1}))
    handle.close()
