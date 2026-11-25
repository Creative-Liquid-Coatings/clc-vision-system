"""Lane CAMS: GenTL producers in the makers' install folders, the settings panel from GenICam features and the
registry entries for the new camera kinds."""
from __future__ import annotations

import struct
import types

import pytest

from clcvision.acquisition import gentl
from clcvision.acquisition.emulators import FakeGigEDiscovery, FakeGigEDriver, _FakeNodes
from clcvision.acquisition.genicam_profile import controls_view, describe_controls
from clcvision.acquisition.registry import DriverRegistry, UnavailableDriver
from clcvision.web.routes.cameras import _genicam_features


def fake_cti(path, machine):
    head = bytearray(4096)
    head[:2] = b"MZ"
    head[0x3C:0x40] = struct.pack("<I", 0x80)
    head[0x80:0x84] = b"PE\x00\x00"
    head[0x84:0x86] = struct.pack("<H", machine)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(head))
    return path


def test_install_folders_are_searched_and_32_bit_producers_are_not_used(tmp_path, monkeypatch):
    root = tmp_path / "Program Files"
    x64 = fake_cti(root / "Basler" / "pylon 8" / "Runtime" / "x64" / "ProducerGEV.cti", 0x8664)
    fake_cti(root / "Basler" / "pylon 8" / "Runtime" / "Win32" / "ProducerGEV.cti", 0x14C)   # skipped folder
    x86 = fake_cti(root / "Daheng Imaging" / "GalaxySDK" / "GenTL" / "GxU3VTL.cti", 0x14C)
    found = gentl.install_producers([root])
    assert {(p["path"], p["machine"]) for p in found} == {(x64, "x64"), (x86, "x86")}
    monkeypatch.setenv(gentl.ENV_VAR, "")
    monkeypatch.setattr(gentl, "program_dirs", lambda: [root])
    gentl._INSTALL_CACHE.clear()
    assert gentl.find_producers() == [x64]
    report = gentl.producer_report([root])
    assert [(r["vendor"], r["usable"]) for r in report] == [("Basler pylon", True), ("Daheng Galaxy", False)]
    monkeypatch.setenv(gentl.SEARCH_ENV, "0")
    gentl._INSTALL_CACHE.clear()
    assert gentl.find_producers() == []
    assert gentl.find_producers(str(x64)) == [x64]          # an explicit list is exactly that list
    gentl._INSTALL_CACHE.clear()


def test_pe_machine_reads_the_header(tmp_path):
    assert gentl.pe_machine(fake_cti(tmp_path / "a.cti", 0x8664)) == "x64"
    (tmp_path / "b.cti").write_bytes(b"not a dll")
    assert gentl.pe_machine(tmp_path / "b.cti") == "?"


def test_settings_panel_lists_only_supported_features_with_units():
    nodes = _FakeNodes()
    ctl = describe_controls(nodes)
    assert ctl["ExposureTime"]["unit"] == "us" and ctl["ExposureTime"]["min"] == 20.0
    assert ctl["ExposureTime"]["auto_capable"] is True and ctl["ExposureTime"]["auto"] is False
    assert ctl["PixelFormat"]["kind"] == "enum" and "Mono10" in ctl["PixelFormat"]["entries"]
    assert ctl["GevSCPSPacketSize"]["group"] == "network" and "BalanceWhiteAuto" not in ctl
    view = controls_view(nodes, device="cam")
    assert view["genicam"] is True and view["format"] == {"width": 640, "height": 480, "pixel_format": "Mono8"}
    feats = _genicam_features(ctl)
    assert feats["ExposureAuto"] == "Off" and feats["ExposureTime"] == 5000.0 and feats["TriggerMode"] == "On"


def test_emulated_gige_camera_applies_settings_and_reads_them_back():
    gige = FakeGigEDiscovery([{"vendor": "V", "model": "M", "serial": "S1", "mac": "00:11:22:33:44:55",
                               "ip": "192.168.10.5", "interface_ip": "192.168.10.1", "interface_mask": "255.255.255.0"}])
    drv = FakeGigEDriver(gige)
    h = drv.open("S1")
    applied = h.apply_profile(types.SimpleNamespace(features={"ExposureTime": 8000.0, "PixelFormat": "Mono10"}))
    assert h.controls()["controls"]["ExposureTime"]["value"] == 8000.0 and not applied.mismatches


def test_default_registry_lists_the_new_kinds(tmp_path):
    settings = types.SimpleNamespace(data_dir=tmp_path, station_id="s", allow_weak_production=False, dev_drivers=False)
    reg = DriverRegistry(settings)
    ids = set(reg.driver_ids())
    assert {"gige", "insight", "folder"} <= ids
    gige = reg.driver("gige")
    info = next(i for i in reg.infos() if i.driver_id == "gige")
    if isinstance(gige, UnavailableDriver):                 # until the GigE package is merged
        assert info.label == "GigE Vision cameras (built-in, any maker)" and not info.ready
    labels = {i.driver_id: i.label for i in reg.infos()}
    assert labels["insight"] == "Cognex In-Sight (Native Mode)" and "RTSP" in labels["netcam"]


def test_discover_each_reports_a_failing_driver_as_none(tmp_path):
    class Boom:
        driver_id = "boom"

        def info(self):
            raise AssertionError

        def discover(self):
            raise RuntimeError("no")

        def open(self, serial):
            raise AssertionError

    gige = FakeGigEDiscovery([{"vendor": "V", "model": "M", "serial": "S1", "mac": "00:11:22:33:44:55",
                               "ip": "192.168.10.5", "interface_ip": "192.168.10.1", "interface_mask": "255.255.255.0"}])
    settings = types.SimpleNamespace(data_dir=tmp_path, station_id="s", allow_weak_production=False)
    reg = DriverRegistry(settings, drivers=[FakeGigEDriver(gige), Boom()])
    out = reg.discover_each(limit_s=2.0)
    assert out["boom"] is None and [c.identity.serial for c in out["gige"]] == ["S1"]


@pytest.mark.parametrize("value", ["", "C:\\nowhere"])
def test_find_producers_with_an_explicit_empty_list(value):
    assert gentl.find_producers(value) == []
