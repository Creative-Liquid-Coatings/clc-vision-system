"""Lane PIN: approved programs keep their verdict inputs - same program settings written last, same settings hash,
same production settings-mismatch check (2026-11-25).

A/B against the station as it was before lane PIN (git 219f509, loaded from git): both run _ensure_profiles for every
stored program of the SPEED/SPEED3 regression set (CLCV_SPEED_DATA: the station's programs in clcvision.db) plus a
built-in set, on recording camera stand-ins (a camera that takes everything, one that refuses a program setting, one
with a station default, a USB camera with the cheap read-back), in Production and Test mode, two triggers each. The
camera writes (imaging class, features, settings hash) and the NOT READY reasons must be identical. The only
difference lane PIN may make for these programs is when someone changes the camera from outside (not in this test).
"""
from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from clcvision.model.camera import CameraProfile
from clcvision.model.program import AimSpec, CameraRole, Program
from clcvision.runtime.station import StationServiceImpl as NewStation

ROOT = Path(__file__).resolve().parents[1]
BASE = "219f509"     # main before lane PIN (everything incl. DSHOW and TUNE)


def _old_station_class() -> Any:
    try:
        src = subprocess.run(["git", "show", f"{BASE}:clcvision/runtime/station.py"], cwd=str(ROOT),
                             capture_output=True, text=True, encoding="utf-8", timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        pytest.skip(f"git not available: {exc}")
    if src.returncode != 0 or "class StationServiceImpl" not in src.stdout:
        pytest.skip(f"the station before lane PIN ({BASE}) is not in this repository's history")
    name = "clcvision.runtime._station_before_pin"
    mod = types.ModuleType(name)
    mod.__package__ = "clcvision.runtime"
    mod.__file__ = str(ROOT / "clcvision" / "runtime" / "_station_before_pin.py")
    sys.modules[name] = mod
    exec(compile(src.stdout, mod.__file__, "exec"), mod.__dict__)
    return mod.StationServiceImpl


def _stored_programs() -> list[Program]:
    data = os.environ.get("CLCV_SPEED_DATA")
    if not data or not (Path(data) / "clcvision.db").is_file():
        return []
    con = sqlite3.connect(str(Path(data) / "clcvision.db"))
    try:
        rows = con.execute("SELECT number, revision, json FROM programs").fetchall()
    finally:
        con.close()
    return [Program.model_validate_json(js) for _, _, js in rows]


def _built_in() -> list[Program]:
    aim = AimSpec(camera_role="main", target_tool="locator", pan_px_per_deg=10.0, tilt_px_per_deg=10.0, zoom=8000)
    return [
        Program(number=801, name="GigE exposure + gain", tools=[], cameras=[
            CameraRole(role="main", features={"ExposureTime": 800.0, "Gain": 6.0, "Width": 1024, "Height": 768})]),
        Program(number=802, name="USB PTZ overview + close-ups (like No.102)", tools=[], cameras=[
            CameraRole(role="main", features={"Pan": 10, "Tilt": -20, "Zoom": 0, "FocusAuto": "Continuous"}),
            CameraRole(role="shot_01", aim=aim)]),
        Program(number=803, name="no camera settings", tools=[], cameras=[CameraRole(role="main")]),
        Program(number=804, name="USB fixed, full state", tools=[], cameras=[
            CameraRole(role="main", features={"ExposureAuto": "Off", "ExposureTime": 15625.0, "Gain": 2,
                                              "Brightness": 0, "BalanceWhiteAuto": "Continuous"})]),
    ]


class Recorder:
    """A camera that keeps what it is told, records every write; variants: refuses a key, has a station default,
    answers the cheap USB read-back."""

    def __init__(self, refuse: str | None = None, default: dict[str, Any] | None = None,
                 readback: bool = False) -> None:
        self.refuse, self.default, self.readback = refuse, default, readback
        self.camera: dict[str, Any] = {"ExposureTime": 5000.0, "Gain": 0.0, "Brightness": 0}
        self.writes: list[tuple[str, str, dict[str, Any], str]] = []

    def binding(self, station: str, role: str) -> Any:
        return SimpleNamespace(serial="CAM-1", key=f"{station}/{role}", driver_id="uvc" if self.readback else "gige")

    def station_default_profile(self, station: str, role: str) -> CameraProfile | None:
        if not self.default:
            return None
        return CameraProfile(role=role, imaging_class="station-default", features=dict(self.default))

    def apply_profile(self, station: str, role: str, profile: CameraProfile) -> Any:
        self.writes.append((role, profile.imaging_class, dict(profile.features), profile.settings_sha256()))
        bad = {}
        for k, v in profile.features.items():
            if k == self.refuse:
                bad[k] = (v, "something else")
            else:
                self.camera[k] = v
        return SimpleNamespace(ok=not bad, mismatches=bad, read_back=dict(self.camera))

    def controls(self, serial: str) -> dict[str, Any]:       # _land_focus polls this (manual-focus PTZ programs)
        return {"controls": {"Focus": {"value": self.camera.get("Focus")}}}

    def __getattr__(self, name: str) -> Any:
        if name in ("imaging_readback", "camera_epoch") and self.__dict__.get("readback"):
            if name == "camera_epoch":
                return lambda serial: (1, 0)
            return lambda serial, open=False: {"features": dict(self.camera), "controls": None}
        raise AttributeError(name)


def _station(cls: Any, fleet: Recorder) -> Any:
    st = object.__new__(cls)
    st._fleet = fleet
    st._station_id = "s1"
    st._aim = SimpleNamespace(settle=lambda role: True)
    return st


def _run(cls: Any, prog: Program, mode: str, fleet: Recorder) -> Any:
    st = _station(cls, fleet)
    out = []
    for _ in range(2):                                        # two triggers: the second writes nothing
        problems = st._ensure_profiles(prog, mode)
        out.append([(r.code, r.text) for r in problems])
    return out, list(fleet.writes)


VARIANTS = {
    "takes everything": dict(),
    "refuses a program key": dict(refuse="ExposureTime"),
    "station default": dict(default={"ExposureTime": 4000.0, "Gain": 1.0, "Brightness": 5, "Width": 1280}),
    "usb read-back": dict(readback=True),
}


def test_every_stored_and_built_in_program_gets_the_very_same_camera_writes_and_reasons(monkeypatch):
    import clcvision.runtime.station as new_mod
    monkeypatch.setattr(new_mod.time, "sleep", lambda s: None)        # _land_focus waits: not needed here
    old_cls = _old_station_class()
    monkeypatch.setattr(sys.modules[old_cls.__module__].time, "sleep", lambda s: None)
    programs = _stored_programs() + _built_in()
    compared = 0
    for prog in programs:
        for mode in ("production", "test"):
            for vname, kw in VARIANTS.items():
                old = _run(old_cls, prog, mode, Recorder(**kw))
                new = _run(NewStation, prog, mode, Recorder(**kw))
                assert new == old, (prog.number, prog.revision, mode, vname)
                compared += 1
    stored = _stored_programs()
    print(f"{len(programs)} programs ({len(stored)} stored) x 2 modes x {len(VARIANTS)} cameras: {compared} identical")
    if os.environ.get("CLCV_SPEED_DATA"):
        assert stored, "CLCV_SPEED_DATA names a folder without stored programs"


def test_the_program_profile_hash_is_the_stored_programs_own():
    for prog in _stored_programs() + _built_in():
        for cam in prog.cameras:
            if cam.aim is not None or not cam.features:
                continue
            fleet = Recorder()
            _station(NewStation, fleet)._ensure_profiles(prog, "production")
            own = [w for w in fleet.writes if w[0] == cam.role and w[1] == cam.imaging_class and w[2] == cam.features]
            expect = CameraProfile(role=cam.role, imaging_class=cam.imaging_class, features=dict(cam.features),
                                   strobe=dict(cam.strobe)).settings_sha256()
            assert own and own[0][3] == expect, (prog.number, cam.role)
