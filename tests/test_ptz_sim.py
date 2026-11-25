"""PTZ simulator, PtzControl over it, the registry entry and the VISCA adapter (lane PTZ, 2026-11-25)."""
from __future__ import annotations

import numpy as np
import pytest

from clcvision.acquisition.base import Frame, FrameStatus
from clcvision.acquisition.registry import DriverRegistry
from clcvision.model.camera import CameraProfile
from clcvision.ptz.control import FeaturePtz, HandleBackend, PtzError, adapter_for
from clcvision.ptz.geometry import Grid, View
from clcvision.ptz.sim import PtzSimDriver, SimMotion, SimOptics
from clcvision.ptz.stitch import phase_shift
from clcvision.ptz.visca import (
    FakeViscaPort,
    ViscaBackend,
    ViscaCamera,
    from_nibbles,
    nibbles,
)


def _sim(**kw):
    o = SimOptics(width=320, height=180)
    d = PtzSimDriver(width=320, height=180, optics=o, fps=60, **kw)
    h = d.open("PTZSIM-01")
    return d, h, FeaturePtz("PTZSIM-01", HandleBackend.of(h))


def test_geometry_round_trip() -> None:
    v = View(640, 360, 500.0, 20.0, -15.0)
    xs, ys = np.array([0.0, 100.0, 639.0]), np.array([0.0, 200.0, 359.0])
    az, el = v.to_angles(xs, ys)
    x2, y2, front = v.to_pixels(az, el)
    assert front.all() and np.allclose(x2, xs, atol=1e-6) and np.allclose(y2, ys, atol=1e-6)
    g = Grid.around(-10, 10, -5, 5, 8.0)
    gx, gy = g.pixels(*g.angles(3.0, 7.0))
    assert abs(float(gx) - 3.0) < 1e-9 and abs(float(gy) - 7.0) < 1e-9


def test_phase_shift_sign_and_even_sizes() -> None:
    rng = np.random.default_rng(1)
    import cv2
    big = (cv2.GaussianBlur(rng.random((300, 400)).astype(np.float32), (0, 0), 3) * 255).astype(np.uint8)
    a, b = big[50:251, 50:351], big[54:255, 43:344]           # odd sizes on purpose; b = a shifted (+7, -4)
    dx, dy, resp = phase_shift(a, b)
    assert abs(dx - 7) < 0.15 and abs(dy + 4) < 0.15 and resp > 0.3


def test_sim_frames_controls_and_pose_meta() -> None:
    d, h, ptz = _sim(time_scale=50)
    f = h.grab()
    assert f.image.shape == (180, 320, 3) and int(f.status) == int(FrameStatus.NON_PRODUCTION)
    assert set(f.meta["ptz"]) == {"pan", "tilt", "zoom", "focus"}
    info = h.controls()
    assert info["capabilities"]["ptz"] is True and info["controls"]["Pan"]["min"] == -170
    r = ptz.ranges()
    assert r["pan"]["max"] == 170 and r["tilt"]["min"] == -90 and r["zoom"]["max"] == 16384
    assert r["focus"]["auto_capable"] is True
    assert adapter_for("PTZSIM-01", h, lambda: __import__("contextlib").nullcontext(h)) is not None
    assert not d.identity("PTZSIM-01").production_allowed


def test_move_settles_after_motion_and_reports_live_position() -> None:
    d, h, ptz = _sim(time_scale=4, motion=SimMotion(latency=0.2))
    applied = h.apply_profile(CameraProfile(role="r", imaging_class="m", features={"Pan": 30}))
    assert applied.read_back["Pan"] != 30                    # live position: still on its way
    res = ptz.move(pan=30, tilt=-20, zoom=6000, timeout_s=10)
    assert res.settled and res.pose["pan"] == 30 and res.pose["tilt"] == -20 and res.pose["zoom"] == 6000
    assert res.settle_ms > 0.2 / 4 * 1000                     # it waited for the motion, not just the command
    assert not d.camera("PTZSIM-01").moving()


def test_move_clamps_to_extents_and_home() -> None:
    _, _, ptz = _sim(time_scale=50)
    res = ptz.move(pan=500, tilt=-500, timeout_s=10)
    assert res.pose["pan"] == 170 and res.pose["tilt"] == -90
    res = ptz.home(timeout_s=10)
    assert res.pose["pan"] == 0 and res.pose["tilt"] == 0 and res.pose["zoom"] == 0


def test_focus_bracket_finds_sharp_focus() -> None:
    d, _, ptz = _sim(time_scale=30)
    ptz.move(pan=-15, tilt=-16, zoom=10000, timeout_s=10)
    want = d.camera("PTZSIM-01").optics.sharp_focus(10000)
    ptz.command(autofocus=False)
    _, s, v, curve = ptz.focus_bracket(want + 300, 400, 5, overshoot=200)
    assert len(curve) == 5 and abs(v - want) <= 260
    _, s_af = ptz.autofocus_frame()
    assert s_af > 0


def test_registry_builds_ptzsim_only_when_asked(monkeypatch, tmp_path) -> None:
    from types import SimpleNamespace
    settings = SimpleNamespace(data_dir=tmp_path, station_id="S1", allow_weak_production=False)
    monkeypatch.setenv("CLCV_DEV_CAMERAS", "1")
    monkeypatch.delenv("CLCV_PTZ_SIM", raising=False)
    assert "ptzsim" not in DriverRegistry(settings).driver_ids()
    monkeypatch.setenv("CLCV_PTZ_SIM", "1")
    assert "ptzsim" in DriverRegistry(settings).driver_ids()
    monkeypatch.setenv("CLCV_DEV_CAMERAS", "0")
    assert "ptzsim" not in DriverRegistry(settings).driver_ids()


# ------------------------------------------------------------------------------------------------ VISCA
def _visca(port=None):
    port = port or FakeViscaPort()
    img = np.zeros((90, 160, 3), np.uint8)

    def grab(_t):
        return Frame(image=img, frame_id=1, timestamp_ns=0, camera_serial="v", status=FrameStatus.OK,
                     settings_hash=None, meta={})
    cam = ViscaCamera(port, timeout_s=0.2)
    return port, FeaturePtz("v", ViscaBackend(cam, grab))


def test_visca_nibbles() -> None:
    assert nibbles(-110, True) == bytes((0x0F, 0x0F, 0x09, 0x02))
    assert from_nibbles(nibbles(-110, True), True) == -110
    assert from_nibbles(nibbles(16000)) == 16000
    with pytest.raises(PtzError):
        nibbles(70000)


def test_visca_pose_ranges_and_moves_bytes() -> None:
    port, ptz = _visca()
    assert ptz.pose() == {"pan": -45.0, "tilt": -110.0, "zoom": 0.0, "focus": 1000.0, "autofocus": True}
    assert ptz.ranges()["pan"]["min"] == -2560
    res = ptz.move(pan=-5, tilt=-247, zoom=12288, focus=790, timeout_s=2)
    assert res.settled and res.pose["pan"] == -5 and res.pose["tilt"] == -247 and res.pose["focus"] == 790
    sent = [s.hex(" ") for s in port.sent]
    assert "81 01 06 02 10 10 0f 0f 0f 0b 0f 0f 00 09 ff" in sent        # pan -5, tilt -247, speed 0x10
    assert "81 01 04 47 03 00 00 00 ff" in sent                            # zoom 12288
    assert "81 01 04 38 03 ff" in sent and "81 01 04 48 00 03 01 06 ff" in sent  # manual focus 790


def test_visca_errors_are_clear() -> None:
    port, ptz = _visca()
    port.fail_next = 0x41
    with pytest.raises(PtzError, match="not executable"):
        ptz.command(zoom=100)
    port.silent = True
    with pytest.raises(PtzError, match="did not answer"):
        ptz.pose()
