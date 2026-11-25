"""Built-in GigE Vision driver: driver/handle contract, control privilege, heartbeat, fresh frames, trigger
modes and diagnostics - all against the GigE Vision emulator on 127.0.0.1."""
import time

import numpy as np
import pytest

from clcvision.acquisition.base import CameraDriver, CameraHandle, FrameStatus
from clcvision.acquisition.common import CameraNotFoundError, CameraUnavailableError
from clcvision.acquisition.gige.driver import FIREWALL_MESSAGE, GigEVisionDriver
from clcvision.acquisition.gige.emulator import ADDR, GigEEmulator
from clcvision.acquisition.gige.gvcp import Reg
from clcvision.acquisition.registry import DriverRegistry
from clcvision.model.camera import CameraProfile, IdentityStrength

GOOD = FrameStatus.NON_PRODUCTION          # complete emulator frames (the emulator never counts as production)


def _driver(emu, **kw):
    return GigEVisionDriver(interfaces=["127.0.0.1"], gvcp_port=emu.gvcp_port, discovery_timeout_s=0.3, **kw)


def _profile(**features):
    return CameraProfile(role="station", imaging_class="gige", features=features)


def _wait(predicate, timeout_s=3.0):
    deadline = time.perf_counter() + timeout_s
    while time.perf_counter() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def test_contract_discover_open_profile_grab_close():
    with GigEEmulator(width=1280, height=960) as emu:
        drv = _driver(emu)
        assert isinstance(drv, CameraDriver)
        info = drv.info()
        assert info.driver_id == "gige" and info.installed and info.ready and info.production
        assert "Loopback 127.0.0.1/8" in info.notes and "genicam" in info.version
        cams = drv.discover()
        assert len(cams) == 1
        cam = cams[0]
        ident = cam.identity
        assert (ident.driver_id, ident.serial, ident.vendor, ident.model) == ("gige", "EMU0001", "CLC Vision",
                                                                             "GV-EMU-1920M")
        assert ident.mac == "02:43:4C:00:00:01" and ident.ip == "127.0.0.1" and ident.firmware == "1.0.0 (emulated)"
        assert ident.strength == IdentityStrength.WEAK and not ident.production_allowed   # emulator marker
        assert cam.reachable and cam.status == "weak-identity" and cam.details["transport"] == "GigE Vision"
        handle = drv.open("EMU0001")
        assert isinstance(handle, CameraHandle) and emu.controller is not None
        applied = handle.apply_profile(_profile(ExposureTime=2000.0, Gain=1.5, Width=640, Height=480, OffsetX=64))
        assert applied.ok and applied.settings_sha256
        assert emu.reg(ADDR["ExposureTimeRaw"]) == 20000 and emu.reg(ADDR["OffsetX"]) == 64
        frame = handle.grab(2000)
        assert frame.status == GOOD and frame.image.shape == (480, 640) and frame.settings_hash == applied.settings_sha256
        assert frame.meta["mode"] == "software" and frame.meta["offset_x"] == 64
        assert np.array_equal(frame.image, emu.expected_values(frame.frame_id))
        handle.close()
        assert handle.closed and emu.controller is None and emu.reg(Reg.SCP0) == 0      # clean release
        handle.close()
        with pytest.raises(RuntimeError):
            handle.grab(100)
        with pytest.raises(CameraNotFoundError):
            drv.open("NOPE")


def test_real_identity_is_strong_and_frames_are_ok():
    with GigEEmulator(width=320, height=240, mark_emulated=False, serial="21812345") as emu:
        drv = _driver(emu)
        cam = drv.discover()[0]
        assert cam.identity.strength == IdentityStrength.STRONG and cam.identity.production_allowed
        handle = drv.open("21812345")
        try:
            assert handle.grab(2000).status == FrameStatus.OK
        finally:
            handle.close()


def test_registry_runs_the_driver():
    with GigEEmulator(width=320, height=240) as emu:
        registry = DriverRegistry(None, drivers=[_driver(emu)])
        cams = registry.discover_driver("gige")
        assert [c.identity.serial for c in cams] == ["EMU0001"]
        handle = registry.open(cams[0].identity)
        try:
            assert handle.grab(2000).status == GOOD
        finally:
            handle.close()


def test_a_second_program_is_refused_while_the_camera_is_held():
    with GigEEmulator(width=320, height=240) as emu:
        first = _driver(emu)
        first.discover()
        held = first.open("EMU0001")
        other = _driver(emu)
        other.discover()
        with pytest.raises(CameraUnavailableError, match="controlled by another program"):
            other.open("EMU0001")
        held.close()
        again = other.open("EMU0001")
        again.close()


def test_keepalive_holds_control_while_idle():
    with GigEEmulator(width=320, height=240) as emu:
        drv = _driver(emu, heartbeat_ms=600)
        drv.discover()
        handle = drv.open("EMU0001")
        try:
            assert emu.reg(Reg.HEARTBEAT_TIMEOUT) == 600
            time.sleep(1.6)
            assert emu.heartbeat_expired == 0 and emu.controller is not None
            assert handle.camera.keepalive_reads >= 2 and handle.grab(2000).status == GOOD
        finally:
            handle.close()


def test_without_keepalive_the_camera_drops_control_and_the_handle_fails_closed():
    with GigEEmulator(width=320, height=240) as emu:
        drv = _driver(emu, heartbeat_ms=600)
        drv.discover()
        handle = drv.open("EMU0001")
        handle.camera._stop_keepalive.set()                      # simulate a stalled program
        assert _wait(lambda: emu.heartbeat_expired == 1, 3.0)
        frame = handle.grab(500)
        assert frame.status == FrameStatus.TIMEOUT and frame.meta["code"] == "control-lost" and handle.closed
        reopened = drv.open("EMU0001")
        assert reopened.grab(2000).status == GOOD
        reopened.close()


def test_control_lost_is_detected_by_the_keepalive():
    with GigEEmulator(width=320, height=240) as emu:
        drv = _driver(emu, heartbeat_ms=600)
        drv.discover()
        handle = drv.open("EMU0001")
        assert handle.grab(2000).status == GOOD
        emu.drop_control()
        assert _wait(lambda: handle.camera.control_lost is not None, 3.0)
        frame = handle.grab(500)
        assert frame.status == FrameStatus.TIMEOUT and frame.meta["code"] == "control-lost"
        assert "heartbeat" in frame.meta["error"] and handle.closed
        reopened = drv.open("EMU0001")
        reopened.close()


def test_a_late_frame_from_an_earlier_trigger_is_never_returned():
    with GigEEmulator(width=320, height=240) as emu:
        drv = _driver(emu)
        drv.discover()
        handle = drv.open("EMU0001")
        try:
            assert handle.apply_profile(_profile(ExposureTime=300000.0)).ok        # 300 ms exposure
            late = handle.grab(100)
            assert late.status == FrameStatus.TIMEOUT and late.meta["code"] == "timeout"
            assert "exposure time (300 ms)" in late.meta["action"]
            frame = handle.grab(3000)          # block 1 (late, exposed before this trigger) arrives first
            assert frame.status == GOOD and frame.frame_id == 2 and frame.meta["stale_dropped"] == 1
            assert np.array_equal(frame.image, emu.expected_values(2))
            assert handle.camera.timestamp_latch_supported is True
        finally:
            handle.close()


def test_hardware_trigger_frames_in_order_with_sequence_gap():
    with GigEEmulator(width=320, height=240) as emu:
        drv = _driver(emu)
        drv.discover()
        handle = drv.open("EMU0001")
        try:
            assert handle.apply_profile(_profile(TriggerMode="On", TriggerSource="Line1")).ok
            idle = handle.grab(150)
            assert idle.status == FrameStatus.TIMEOUT and "hardware trigger" in idle.meta["action"]
            assert emu.fire_line1() and emu.fire_line1()
            a, b = handle.grab(2000), handle.grab(2000)
            assert (a.status, b.status) == (GOOD, GOOD) and b.frame_id == a.frame_id + 1
            assert a.meta["mode"] == "hardware" and handle.grab(150).status == FrameStatus.TIMEOUT
            emu.stream_blocked = True                            # one frame never reaches the PC
            emu.fire_line1()
            assert _wait(lambda: emu.counters["frames"] == 3, 2.0)
            emu.stream_blocked = False
            emu.fire_line1()
            c = handle.grab(2000)
            assert c.status == FrameStatus.SEQUENCE_GAP and c.meta["expected_block_id"] == b.frame_id + 1
            assert c.frame_id == b.frame_id + 2 and c.image.size > 0
        finally:
            handle.close()


def test_single_frame_fallback_without_trigger_software():
    with GigEEmulator(width=320, height=240, software_trigger=False) as emu:
        drv = _driver(emu)
        drv.discover()
        handle = drv.open("EMU0001")
        try:
            frames = [handle.grab(2000) for _ in range(3)]
            assert [f.status for f in frames] == [GOOD] * 3 and frames[0].meta["mode"] == "single"
            assert [f.frame_id for f in frames] == [1, 2, 3] and emu.counters["software_triggers"] == 0
        finally:
            handle.close()


def test_freerun_returns_a_frame_started_after_the_call():
    with GigEEmulator(width=320, height=240, fps=40) as emu:
        drv = _driver(emu)
        drv.discover()
        handle = drv.open("EMU0001")
        try:
            assert handle.apply_profile(_profile(TriggerMode="Off")).ok
            first = handle.grab(2000)
            time.sleep(0.2)
            second = handle.grab(2000)
            assert first.status == GOOD and second.status == GOOD and second.meta["mode"] == "freerun"
            assert second.frame_id >= first.frame_id + 5          # frames sent during the sleep were skipped
        finally:
            handle.close()


def test_profile_change_after_acquisition_unlocks_and_applies():
    with GigEEmulator(width=640, height=480) as emu:
        drv = _driver(emu)
        drv.discover()
        handle = drv.open("EMU0001")
        try:
            assert handle.grab(2000).status == GOOD and emu.reg(ADDR["TLParamsLocked"]) == 1
            applied = handle.apply_profile(_profile(PixelFormat="Mono12Packed", Width=320))
            assert applied.ok and emu.reg(ADDR["TLParamsLocked"]) == 0
            frame = handle.grab(2000)
            assert frame.status == GOOD and frame.image.dtype == np.uint16 and frame.image.shape == (480, 320)
            mismatch = handle.apply_profile(_profile(BalanceWhiteAuto="Off"))
            assert not mismatch.ok and handle.grab(2000).status == FrameStatus.CONFIG_MISMATCH
        finally:
            handle.close()


def test_wrong_subnet_camera_is_listed_with_a_suggested_ip_but_not_opened():
    with GigEEmulator(width=320, height=240, reported_ip="192.168.0.50", subnet="255.255.255.0") as emu:
        drv = _driver(emu)
        cam = drv.discover()[0]
        assert not cam.reachable and cam.status == "wrong-subnet" and cam.details["suggested_ip"]
        with pytest.raises(CameraUnavailableError, match="Fix IP"):
            drv.open("EMU0001")


def test_xml_is_cached_in_the_data_dir(tmp_path):
    with GigEEmulator(width=320, height=240) as emu:
        drv = _driver(emu)
        drv.data_dir = tmp_path
        drv.discover()
        first = drv.open("EMU0001")
        assert first.camera.xml_info["source"] == "device"
        first.close()
        second = drv.open("EMU0001")
        assert second.camera.xml_info["source"] == "cache" and list((tmp_path / "gige" / "xml_cache").glob("*.xml"))
        second.close()


def test_diagnose_reports_link_jumbo_frames_and_firewall():
    with GigEEmulator(width=640, height=480, link_mtu=9000) as emu:
        drv = _driver(emu)
        drv.discover()
        report = drv.diagnose("EMU0001", frames=3)
        assert report["control"] == "ok" and report["firewall"] == "ok" and report["jumbo"]["best"] == 9000
        assert report["frames"]["statuses"] == ["NON_PRODUCTION"] * 3 and report["packet_loss_percent"] == 0.0
        assert "Camera link OK." in report["verdicts"] and emu.controller is None
    with GigEEmulator(width=640, height=480, link_mtu=1500) as emu:
        report = _driver(emu).diagnose("EMU0001", frames=1)
        assert 1400 <= report["jumbo"]["best"] <= 1500 and report["jumbo"]["tried"][9000] is False
    with GigEEmulator(width=640, height=480, stream_blocked=True) as emu:
        report = _driver(emu).diagnose("EMU0001", frames=1, timeout_ms=300, jumbo=False)
        assert report["firewall"] == "blocked" and FIREWALL_MESSAGE in report["verdicts"]
    with GigEEmulator(width=640, height=480, reported_ip="192.168.0.50", subnet="255.255.255.0") as emu:
        report = _driver(emu).diagnose("EMU0001")
        assert report["reachable"] is False and report["suggested_ip"] and "Subnet mismatch" in report["verdicts"][0]
