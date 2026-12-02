"""Linux USB discovery and fresh-frame behavior without requiring physical hardware."""
from __future__ import annotations

import time
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from clcvision.acquisition.base import FrameStatus
from clcvision.acquisition.registry import _build_uvc
from clcvision.acquisition import registry
from clcvision.acquisition.uvc_linux import LinuxUVCDriver
from clcvision.model.camera import CameraProfile


class FakeCapture:
    def __init__(self, path: str) -> None:
        self.path = path
        self.open = True
        self.props = {cv2.CAP_PROP_FRAME_WIDTH: 640.0, cv2.CAP_PROP_FRAME_HEIGHT: 480.0,
                      cv2.CAP_PROP_FPS: 20.0}
        self.counter = 0

    def isOpened(self) -> bool:
        return self.open

    def set(self, prop: int, value: float) -> bool:
        self.props[prop] = value
        return True

    def get(self, prop: int) -> float:
        return self.props.get(prop, 0.0)

    def read(self):
        time.sleep(0.025)
        self.counter += 1
        return True, np.full((8, 12, 3), self.counter % 255, np.uint8)

    def release(self) -> None:
        self.open = False


def devices(tmp_path):
    dev, sys = tmp_path / "dev", tmp_path / "sys"
    dev.mkdir()
    for index, name in ((0, "20MP USB Camera"), (1, "USB metadata")):
        (dev / f"video{index}").touch()
        entry = sys / "class" / "video4linux" / f"video{index}"
        entry.mkdir(parents=True)
        (entry / "name").write_text(name)
        (entry / "index").write_text(str(index))
    return dev, sys


def test_discovery_filters_metadata_and_stable_usb_path(tmp_path, monkeypatch):
    monkeypatch.setenv("CLCV_UVC", "1")
    dev, sys = devices(tmp_path)
    by_path = dev / "v4l" / "by-path"
    by_path.mkdir(parents=True)
    (by_path / "pci-1-usb-2-video-index0").symlink_to(dev / "video0")
    query = lambda path: ("20MP USB Camera", "usb-1", 1 if path.name == "video0" else 0)
    driver = LinuxUVCDriver(dev_root=dev, sys_root=sys, query=query, capture_factory=FakeCapture)
    [camera] = driver.discover()
    assert camera.identity.model == "20MP USB Camera"
    assert camera.identity.interface == str(by_path / "pci-1-usb-2-video-index0")
    assert camera.identity.production_allowed is False
    assert camera.details["backend"] == "V4L2"
    assert driver.signature() == ("video0", "video1")

    handle = driver.open(camera.identity.serial)
    try:
        preview = handle.latest(1000)
        assert preview is not None and preview.image.shape == (8, 12, 3)
        frame = handle.grab(1000)
        assert frame.status is FrameStatus.NON_PRODUCTION
        assert frame.frame_id > preview.frame_id and frame.meta["fresh"]
        applied = handle.apply_profile(CameraProfile("color", "test", {"Width": 1280, "Height": 720}))
        assert applied.ok and applied.read_back["Width"] == 1280
        assert handle.grab(1000).frame_id > frame.frame_id
    finally:
        handle.close()
    assert handle.closed


def test_permission_error_is_visible_but_metadata_is_not(tmp_path, monkeypatch):
    monkeypatch.setenv("CLCV_UVC", "1")
    dev, sys = devices(tmp_path)

    def denied(path):
        raise PermissionError(path)

    driver = LinuxUVCDriver(dev_root=dev, sys_root=sys, query=denied)
    [camera] = driver.discover()
    assert not camera.reachable and camera.status == "permission-denied"
    assert "permission" in camera.details["error"]


def test_failed_stream_closes_so_keeper_can_reopen(tmp_path, monkeypatch):
    monkeypatch.setenv("CLCV_UVC", "1")
    dev, sys = devices(tmp_path)

    class DroppedCapture(FakeCapture):
        def read(self):
            return False, None

    driver = LinuxUVCDriver(dev_root=dev, sys_root=sys,
                            query=lambda path: ("20MP", "usb-1", 1 if path.name == "video0" else 0),
                            capture_factory=DroppedCapture)
    [camera] = driver.discover()
    handle = driver.open(camera.identity.serial)
    deadline = time.monotonic() + 1
    while not handle.closed and time.monotonic() < deadline:
        time.sleep(0.01)
    assert handle.closed and not handle._cap.open
    assert handle.liveness()["error"]


def test_registry_chooses_v4l2_on_linux(monkeypatch):
    monkeypatch.setattr(registry, "sys", SimpleNamespace(platform="linux"))
    assert isinstance(_build_uvc(None), LinuxUVCDriver)
