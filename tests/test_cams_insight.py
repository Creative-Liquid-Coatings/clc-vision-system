"""Lane CAMS: Cognex In-Sight over Native Mode (against the Native Mode emulator; not yet proven on a real In-Sight)."""
from __future__ import annotations

import binascii
import time

import numpy as np
import pytest

from clcvision.acquisition import insight
from clcvision.acquisition.base import FrameStatus
from clcvision.acquisition.emulators import FakeInSightServer
from clcvision.acquisition.insight import InSightDriver, NativeModeError, NativeSession, crc16, parse_info
from clcvision.model.camera import IdentityStrength


@pytest.fixture()
def server():
    srv = FakeInSightServer(users={"admin": "", "op": "pw"}, full_access={"admin"}).start()
    yield srv
    srv.stop()


def test_crc16_is_the_documented_ccitt_crc():
    # CRC-16, polynomial 0x1021, start 0 (XMODEM): standard check value of "123456789" is 0x31C3
    assert crc16(b"123456789") == 0x31C3 == binascii.crc_hqx(b"123456789", 0)
    assert crc16(b"") == 0


def test_parse_info_accepts_labelled_and_positional_answers():
    assert parse_info(["Serial Number: 1A2B", "Firmware Version: 6.1.3", "MAC Address: 00-D0-24-01-02-03"]) == \
        {"serial": "1A2B", "firmware": "6.1.3", "mac": "00:d0:24:01:02:03"}
    info = parse_info(["1A2B", "6.1.3", "6.1.0", "00:d0:24:01:02:03", "Nov 25 2026"])
    assert info["serial"] == "1A2B" and info["mac"] == "00:d0:24:01:02:03" and info["build"] == "Nov 25 2026"


def test_login_reads_model_from_banner_and_rejects_a_bad_password(server):
    s = NativeSession("127.0.0.1", server.port, "admin", "").connect()
    assert s.model == "8402M" and "In-Sight" in s.banner
    assert s.info()["serial"] == server.serial
    s.close()
    with pytest.raises(NativeModeError) as exc:
        NativeSession("127.0.0.1", server.port, "admin", "wrong").connect()
    assert exc.value.login is True


def test_add_proves_login_and_reads_the_serial(tmp_path, server):
    drv = InSightDriver(tmp_path / "ins.json")
    entry = drv.add("127.0.0.1", "admin", "", port=server.port)
    assert entry["serial"] == server.serial and entry["model"] == "8402M" and "password" not in entry
    assert entry["has_password"] is False and entry["online"] is True
    cams = drv.discover()
    ident = cams[0].identity
    assert cams[0].reachable and ident.strength == IdentityStrength.STRONG and ident.vendor == "Cognex"
    assert ident.production_allowed is insight.PROVEN is False          # Test mode only until proven
    with pytest.raises(NativeModeError):
        drv.add("127.0.0.1", "admin", "nope", port=server.port)


def test_grab_triggers_then_reads_a_fresh_picture(tmp_path, server):
    drv = InSightDriver(tmp_path / "ins.json")
    drv.add("127.0.0.1", "admin", "", port=server.port)
    h = drv.open(server.serial)
    before = server.counter
    f = h.grab(2000)
    assert f.status == FrameStatus.NON_PRODUCTION and f.meta["fresh"] is True and f.meta["checksum"] == "ok"
    assert server.counter == before + 1 and server.stats["commands"][-2:] == ["SW8", "RB"]
    assert f.image.shape == (240, 320) and f.image.dtype == np.uint8
    # live view reads the current picture only: never a trigger (the job may drive outputs)
    live = h.latest()
    assert live is not None and server.counter == before + 1 and live.meta["live"] is True
    h.close()


def test_offline_camera_fails_closed_with_a_plain_action(tmp_path, server):
    drv = InSightDriver(tmp_path / "ins.json")
    drv.add("127.0.0.1", "admin", "", port=server.port)
    h = drv.open(server.serial)
    server.online = False
    f = h.grab(1000)
    assert f.status == FrameStatus.TIMEOUT and f.image.size == 0
    assert f.meta["code"] == "insight-trigger" and "Online" in f.meta["action"]
    server.online = True
    assert h.grab(1000).status == FrameStatus.NON_PRODUCTION
    h.close()


def test_user_without_full_access_cannot_trigger(tmp_path, server):
    drv = InSightDriver(tmp_path / "ins.json")
    drv.add("127.0.0.1", "op", "pw", port=server.port)
    h = drv.open(server.serial)
    f = h.grab(1000)
    assert f.status == FrameStatus.TIMEOUT and "Full Access" in f.meta["error"]
    h.close()


def test_checksum_mismatch_is_an_incomplete_frame(tmp_path, server):
    drv = InSightDriver(tmp_path / "ins.json")
    drv.add("127.0.0.1", "admin", "", port=server.port)
    h = drv.open(server.serial)
    server.corrupt_checksum = True
    f = h.grab(1000)
    assert f.status == FrameStatus.INCOMPLETE and f.meta["code"] == "insight-checksum"
    h.close()


def test_session_reconnects_after_the_camera_dropped_it(tmp_path, server):
    drv = InSightDriver(tmp_path / "ins.json")
    drv.add("127.0.0.1", "admin", "", port=server.port)
    h = drv.open(server.serial)
    assert h.grab(1000).status == FrameStatus.NON_PRODUCTION
    server.drop_clients()
    time.sleep(0.1)
    f = h.grab(2000)
    assert f.status == FrameStatus.NON_PRODUCTION and h.diagnostics()["reconnects"] == 1
    h.close()


def test_trigger_none_only_reads_the_current_picture(tmp_path, server):
    drv = InSightDriver(tmp_path / "ins.json")
    drv.add("127.0.0.1", "admin", "", port=server.port, trigger="none")
    h = drv.open(server.serial)
    before = server.counter
    f = h.grab(1000)
    assert f.status == FrameStatus.NON_PRODUCTION and f.meta["fresh"] is False and server.counter == before
    h.close()


def test_large_picture_transfer_is_fast(tmp_path):
    srv = FakeInSightServer(size=(1600, 1200)).start()            # In-Sight 8402-like resolution, 1.9 MB BMP
    try:
        drv = InSightDriver(tmp_path / "ins.json")
        drv.add("127.0.0.1", "admin", "", port=srv.port)
        h = drv.open(srv.serial)
        t0 = time.perf_counter()
        f = h.grab(5000)
        assert f.status == FrameStatus.NON_PRODUCTION and f.image.shape == (1200, 1600)
        assert time.perf_counter() - t0 < 3.0                         # hex parsing must not be quadratic
        h.close()
    finally:
        srv.stop()


def test_unreachable_camera_is_not_detected(tmp_path, server):
    drv = InSightDriver(tmp_path / "ins.json")
    drv.add("127.0.0.1", "admin", "", port=server.port)
    server.stop()
    cams = drv.discover()
    assert cams[0].reachable is False and cams[0].details["error"]
    assert drv.remove(cams[0].identity.serial) is True and drv.configured() == []
