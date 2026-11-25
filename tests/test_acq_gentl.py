"""GenTL driver: producer lookup, no-producer behaviour, identity and pixel conversion (no hardware here)."""
import os

import cv2
import numpy as np
import pytest

from clcvision.acquisition.common import CameraUnavailableError
from clcvision.acquisition.gentl import (ENV_VAR, GenTLDriver, convert_component, find_producers,
                                         identity_from_properties)
from clcvision.model.camera import IdentityStrength


def test_find_producers_reads_dirs_and_files(tmp_path):
    folder = tmp_path / "producers"
    folder.mkdir()
    (folder / "b.CTI").write_bytes(b"")
    (folder / "a.cti").write_bytes(b"")
    (folder / "readme.txt").write_text("x")
    single = tmp_path / "single.cti"
    single.write_bytes(b"")
    value = os.pathsep.join([str(folder), f'"{single}"', str(tmp_path / "missing"), str(folder / "a.cti"), ""])
    assert [p.name for p in find_producers(value)] == ["a.cti", "b.CTI", "single.cti"]
    assert find_producers("") == []


def test_no_producer_is_not_ready_and_discovers_nothing(monkeypatch, tmp_path):
    monkeypatch.setenv(ENV_VAR, str(tmp_path))
    monkeypatch.setenv("CLCV_GENTL_SEARCH", "0")        # not the producers installed on this PC
    driver = GenTLDriver()
    info = driver.info()
    assert info.installed and not info.ready and "Balluff Impact Acquire" in info.notes and "Cognex CIC" in info.notes
    assert driver.discover() == []
    with pytest.raises(CameraUnavailableError):
        driver.open("CIC-1234")


def test_identity_from_properties():
    ident = identity_from_properties({"serial_number": " 1A2B3C ", "vendor": "Cognex", "model": "CIC-5000",
                                      "version": "2.1", "user_defined_name": "", "tl_type": "GEV", "id_": "dev0"})
    assert ident.serial == "1A2B3C" and ident.vendor == "Cognex" and ident.firmware == "2.1"
    assert ident.user_id is None and ident.interface == "GEV:dev0" and ident.driver_id == "gentl"
    assert ident.strength == IdentityStrength.STRONG and ident.production_allowed
    assert identity_from_properties({"serial_number": "", "model": "x"}) is None


def test_convert_component_formats():
    mono = np.arange(12, dtype=np.uint8)
    assert convert_component(mono, 4, 3, "Mono8").shape == (3, 4)
    deep = convert_component(np.full(12, 4095, np.uint16), 4, 3, "Mono12")
    assert deep.dtype == np.uint16 and int(deep.max()) == 4095 << 4
    rgb = np.zeros((2, 2, 3), np.uint8)
    rgb[..., 0] = 200                                            # red in RGB order
    bgr = convert_component(rgb.ravel(), 2, 2, "RGB8")
    assert bgr[0, 0].tolist() == [0, 0, 200]
    raw = np.random.default_rng(1).integers(0, 255, (8, 8), dtype=np.uint8)
    assert np.array_equal(convert_component(raw.ravel(), 8, 8, "BayerRG8"), cv2.cvtColor(raw, cv2.COLOR_BayerBG2BGR))
    assert convert_component(np.zeros(32, np.uint8), 4, 4, "YUV422_8").shape == (4, 4, 3)
    with pytest.raises(ValueError):
        convert_component(np.zeros(18, np.uint8), 4, 3, "Mono12p")
