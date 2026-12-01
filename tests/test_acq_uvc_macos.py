"""macOS-specific discovery and fresh-frame tests without opening a camera."""
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

av = pytest.importorskip("AVFoundation")
pytest.importorskip("Quartz")
pytest.importorskip("dispatch")

from clcvision.acquisition import uvc_macos
from clcvision.acquisition.base import FrameStatus


def device(uid, transport=uvc_macos._USB):
    return SimpleNamespace(uniqueID=lambda: uid, localizedName=lambda: "Camera",
                           transportType=lambda: transport, isConnected=lambda: True)


def test_discovery_uses_usb_device_id_not_enumeration_order(monkeypatch):
    monkeypatch.setenv("CLCV_UVC", "1")
    usb_a, usb_b, continuity = device("usb-a"), device("usb-b"), device("iphone", transport=0)
    current = [usb_a, continuity, usb_b]
    discovery = SimpleNamespace(devices=lambda: current)
    monkeypatch.setattr(av, "AVCaptureDeviceDiscoverySession", SimpleNamespace(
        discoverySessionWithDeviceTypes_mediaType_position_=lambda *args: discovery))
    driver = uvc_macos.MacUVCDriver()
    initial = driver.discover()
    assert len(initial) == 2
    assert {item.identity.interface for item in initial} == {"usb-a", "usb-b"}
    assert all(not item.identity.production_allowed for item in initial)
    current.reverse()
    assert driver.signature() == ("usb-a", "usb-b")
    assert {item.identity.serial for item in driver.discover()} == {item.identity.serial for item in initial}


def test_grab_rejects_pretrigger_frame_and_accepts_new_exposure():
    camera = device("usb-a")
    handle = object.__new__(uvc_macos.MacUVCHandle)
    handle.identity = uvc_macos._identity(camera)
    handle._device = camera
    handle._session = SimpleNamespace(isRunning=lambda: True)
    handle._condition = threading.Condition()
    handle._closed = False
    handle._settings_hash = None
    handle._sequence = 1
    image = np.zeros((3, 5, 3), dtype=np.uint8)
    handle._latest = (image, time.monotonic() - 0.01, time.time_ns(), 1)
    assert handle.grab(5).status == FrameStatus.TIMEOUT

    def publish():
        with handle._condition:
            handle._latest = (image, time.monotonic(), time.time_ns(), 2)
            handle._condition.notify_all()

    worker = threading.Timer(0.05, publish)
    worker.start()
    try:
        frame = handle.grab(1000)
        assert frame.status == FrameStatus.NON_PRODUCTION
        assert frame.frame_id == 2 and frame.meta["fresh"]
    finally:
        worker.join()
