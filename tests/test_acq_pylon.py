"""Basler pylon driver: identity mapping (no SDK needed) and an end-to-end run against pylon camera emulation.

The emulation test runs in a subprocess because PYLON_CAMEMU must be set before pypylon creates its transport
layer factory, and that factory is a process-wide singleton that must not leak into other tests.
"""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from clcvision.acquisition.pylon import _consecutive, identity_from_device_info
from clcvision.model.camera import IdentityStrength

REPO = Path(__file__).resolve().parents[1]


class FakeDeviceInfo:
    def __init__(self, **values):
        self.values = values

    def __getattr__(self, name):
        if name.startswith("Get") and name[3:] in self.values:
            return lambda: self.values[name[3:]]
        raise AttributeError(name)


def test_identity_from_device_info():
    gige = identity_from_device_info(FakeDeviceInfo(
        SerialNumber="40123456", VendorName="Basler", ModelName="a2A1920-51gcPRO", MacAddress="0030532A1B2C",
        IpAddress="192.168.10.21", DeviceVersion="1.2.3", UserDefinedName="FASCIA-L", DeviceClass="BaslerGigE",
        InterfaceID="N/A"))
    assert gige.serial == "40123456" and gige.mac == "00:30:53:2A:1B:2C" and gige.ip == "192.168.10.21"
    assert gige.firmware == "1.2.3" and gige.user_id == "FASCIA-L" and gige.interface == "BaslerGigE"
    assert gige.strength == IdentityStrength.STRONG and gige.production_allowed and gige.driver_id == "pylon"
    emu = identity_from_device_info(FakeDeviceInfo(SerialNumber="0815-0000", VendorName="Basler",
                                                   ModelName="Emulation", MacAddress="N/A", DeviceClass="BaslerCamEmu"))
    assert emu.mac is None and emu.firmware is None
    assert emu.strength == IdentityStrength.WEAK and emu.production_allowed is False


def test_block_id_continuity():
    assert _consecutive(7, 8) and not _consecutive(7, 9) and _consecutive(0xFFFF, 1)


SCRIPT = r'''
import json
from clcvision.acquisition.pylon import PylonDriver
from clcvision.model.camera import CameraProfile

def frames(handle, n, timeout=3000):
    out = []
    for _ in range(n):
        f = handle.grab(timeout)
        out.append([f.status.name, list(f.image.shape), str(f.image.dtype), f.frame_id, f.settings_hash])
    return out

out = {}
driver = PylonDriver()
info = driver.info()
out["info"] = [info.installed, info.ready, info.version]
cams = driver.discover()
out["cams"] = [[c.identity.serial, c.identity.model, c.identity.strength.value, c.identity.production_allowed,
                c.status] for c in cams]
if cams:
    handle = driver.open(cams[-1].identity.serial)
    try:
        bad = handle.apply_profile(CameraProfile("main", "emu", {
            "PixelFormat": "Mono8", "Width": 640, "Height": 480, "OffsetX": 16, "ExposureTime": 5000.0,
            "Gain": 3.0, "TriggerMode": "On", "TriggerSource": "Software", "BalanceRatio": {"Red": 1.5}}))
        out["bad"] = [bad.ok, sorted(bad.mismatches), bad.read_back]
        out["frames_bad"] = frames(handle, 2)
        good = handle.apply_profile(CameraProfile("main", "emu", {
            "PixelFormat": "Mono8", "Width": 640, "Height": 480, "ExposureTime": 5000.0,
            "TriggerMode": "On", "TriggerSource": "Software"}))
        out["good"] = [good.ok, good.settings_sha256]
        out["frames_good"] = frames(handle, 3)
        handle.apply_profile(CameraProfile("main", "emu", {"TriggerMode": "On", "TriggerSource": "Line1"}))
        out["timeout"] = frames(handle, 1, timeout=300)
        handle.apply_profile(CameraProfile("main", "emu", {"TriggerMode": "Off", "PixelFormat": "BayerRG8",
                                                           "Width": 320, "Height": 240}))
        out["bayer"] = frames(handle, 1)
        handle.apply_profile(CameraProfile("main", "emu", {"TriggerMode": "Off", "PixelFormat": "Mono12"}))
        f = handle.grab(3000)
        out["mono12"] = [f.status.name, str(f.image.dtype), f.meta.get("bit_depth")]
    finally:
        handle.close()
    handle.close()
    try:
        driver.open("9999-0000")
        out["missing"] = "opened"
    except Exception as exc:
        out["missing"] = type(exc).__name__
print("RESULT " + json.dumps(out))
'''


@pytest.mark.skipif(importlib.util.find_spec("pypylon") is None, reason="pypylon is not installed")
def test_pylon_camera_emulation_end_to_end():
    env = {**os.environ, "PYLON_CAMEMU": "2", "PYTHONPATH": str(REPO)}
    proc = subprocess.run([sys.executable, "-c", SCRIPT], cwd=REPO, env=env, capture_output=True, text=True,
                          timeout=120)
    lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("RESULT ")]
    assert proc.returncode == 0 and lines, proc.stderr[-2000:]
    out = json.loads(lines[-1][len("RESULT "):])
    assert out["info"][0] and out["info"][1]
    if not out["cams"]:
        pytest.skip("pylon camera emulation enumerated no devices on this machine")
    assert [c[0] for c in out["cams"]] == ["0815-0000", "0815-0001"]
    assert all(c[2] == "weak" and c[3] is False for c in out["cams"])      # emulation never production
    ok, mismatches, read_back = out["bad"]
    assert not ok and mismatches == ["BalanceRatio[Red]"]                   # mono emulation lacks white balance
    assert read_back["Width"] == 640 and read_back["OffsetX"] == 16 and read_back["TriggerMode"] == "On"
    assert read_back["ExposureTime"] == pytest.approx(5000.0, rel=0.005)
    assert all(f[0] == "CONFIG_MISMATCH" and f[1] == [480, 640] for f in out["frames_bad"])
    good_ok, good_hash = out["good"]
    assert good_ok and len(good_hash) == 64
    statuses = [f[0] for f in out["frames_good"]]
    assert statuses == ["OK"] * 3 and all(f[4] == good_hash for f in out["frames_good"])
    ids = [f[3] for f in out["frames_good"]]
    assert ids == list(range(ids[0], ids[0] + 3))
    assert out["timeout"] == [["TIMEOUT", [0, 0], "uint8", -1, out["timeout"][0][4]]]
    assert out["bayer"][0][:3] == ["OK", [240, 320, 3], "uint8"]
    assert out["mono12"] == ["OK", "uint16", 12]
    assert out["missing"] == "CameraNotFoundError"
