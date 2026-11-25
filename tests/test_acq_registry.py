"""Driver registry: default build, failure isolation, time limits, de-duplication, dispatch."""
import threading
import time
import types

import pytest

from clcvision.acquisition import registry as registry_module
from clcvision.acquisition.common import CameraUnavailableError
from clcvision.acquisition.registry import DriverRegistry, UnavailableDriver
from clcvision.acquisition.replay import SIM_SERIAL, SyntheticDriver
from clcvision.config import Settings
from clcvision.model.camera import CameraIdentity, CameraInfo, DriverInfo


class Broken:
    driver_id = "broken"

    def info(self):
        raise RuntimeError("sdk crashed")

    def discover(self):
        raise RuntimeError("enumeration crashed")

    def open(self, serial):
        raise RuntimeError("no")


class Hanging:
    driver_id = "hanging"

    def __init__(self):
        self.release = threading.Event()

    def info(self):
        return DriverInfo(self.driver_id, "Hanging", True, True)

    def discover(self):
        self.release.wait(10)
        return []

    def open(self, serial):
        raise RuntimeError("no")


class Static:
    def __init__(self, driver_id, *serials):
        self.driver_id = driver_id
        self.serials = serials

    def info(self):
        return DriverInfo(self.driver_id, self.driver_id, True, True)

    def discover(self):
        return [CameraInfo(CameraIdentity(serial=s, vendor="V", model="M", driver_id=self.driver_id))
                for s in self.serials]

    def open(self, serial):
        raise RuntimeError("no")


def test_default_registry_builds_all_drivers(monkeypatch, tmp_path):
    monkeypatch.setenv("CLCV_UVC", "0")
    monkeypatch.setenv("GENICAM_GENTL64_PATH", str(tmp_path))
    reg = DriverRegistry(Settings(data_dir=tmp_path))
    infos = {i.driver_id: i for i in reg.infos()}
    assert set(infos) == {"replay", "synthetic", "uvc", "netcam", "pylon", "gentl", "gige", "insight",
                          "folder"}     # tests: CLCV_DEV_CAMERAS=1
    assert infos["synthetic"].ready and not infos["uvc"].ready and not infos["gentl"].ready
    start = time.monotonic()
    cams = reg.discover_all()
    assert time.monotonic() - start < 10.0
    assert SIM_SERIAL in [c.identity.serial for c in cams]
    reports = {r.driver_id: r for r in reg.reports()}
    assert reports["synthetic"].ok and reports["synthetic"].count == 1


def test_failing_builder_becomes_not_installed(monkeypatch, tmp_path):
    def boom(settings):
        raise ImportError("DLL load failed")
    monkeypatch.setattr(registry_module, "_BUILDERS", (("pylon", "Basler pylon", boom),))
    [info] = DriverRegistry(types.SimpleNamespace(data_dir=tmp_path)).infos()
    assert info.driver_id == "pylon" and not info.installed and "DLL load failed" in info.notes


def test_one_broken_or_hanging_driver_never_breaks_discovery(tmp_path):
    hanging = Hanging()
    reg = DriverRegistry(types.SimpleNamespace(data_dir=tmp_path), drivers=[Broken(), hanging, SyntheticDriver()],
                         limits={"hanging": 0.3, "broken": 0.3})
    try:
        start = time.monotonic()
        cams = reg.discover_all()
        assert time.monotonic() - start < 2.0
        assert [c.identity.serial for c in cams] == [SIM_SERIAL]
        reports = {r.driver_id: r for r in reg.reports()}
        assert not reports["broken"].ok and "enumeration crashed" in reports["broken"].error
        assert not reports["hanging"].ok and "no answer" in reports["hanging"].error
        infos = {i.driver_id: i for i in reg.infos()}
        assert not infos["broken"].installed and "sdk crashed" in infos["broken"].notes
        assert reg.discover_driver("hanging") == []          # still stuck: refused at once, not stacked
        assert "still running" in {r.driver_id: r for r in reg.reports()}["hanging"].error
    finally:
        hanging.release.set()


def test_duplicate_serial_goes_to_priority_driver(tmp_path):
    reg = DriverRegistry(types.SimpleNamespace(data_dir=tmp_path),
                         drivers=[Static("gentl", "40123456", "CIC-1"), Static("pylon", "40123456")])
    cams = {c.identity.serial: c for c in reg.discover_all()}
    assert cams["40123456"].identity.driver_id == "pylon"
    assert cams["40123456"].details["also_seen_by"] == ["gentl"]
    assert cams["CIC-1"].identity.driver_id == "gentl"


def test_open_dispatches_by_driver_id(tmp_path):
    reg = DriverRegistry(types.SimpleNamespace(data_dir=tmp_path),
                         drivers=[SyntheticDriver(), UnavailableDriver("pylon", "Basler pylon", "not installed")])
    handle = reg.open(SyntheticDriver().identity)
    try:
        assert handle.identity.serial == SIM_SERIAL
    finally:
        handle.close()
    with pytest.raises(CameraUnavailableError):
        reg.open(CameraIdentity(serial="40123456", vendor="Basler", model="a2A", driver_id="pylon"))
    with pytest.raises(CameraUnavailableError):
        reg.open(CameraIdentity(serial="x", vendor="v", model="m", driver_id="nope"))


def test_a_real_station_has_no_synthetic_or_image_folder_camera(tmp_path, monkeypatch):
    monkeypatch.delenv("CLCV_DEV_CAMERAS", raising=False)
    assert not registry_module.dev_cameras_enabled()
    infos = {i.driver_id for i in DriverRegistry(Settings(data_dir=tmp_path)).infos()}
    assert infos == {"uvc", "netcam", "pylon", "gentl", "gige", "insight", "folder"}
    monkeypatch.setenv("CLCV_DEV_CAMERAS", "1")
    assert {"synthetic", "replay"} <= {i.driver_id for i in DriverRegistry(Settings(data_dir=tmp_path)).infos()}
