"""Lane CAM2 item 2: camera settings never leak from one program to the next.

applied profile for a role = the camera's station default overlaid with the program's own settings. The default part is
written first, the program's own settings last and exactly as before (so their read-back, the production 2002 check
and the settings hash on every frame are unchanged for approved programs). Pan / tilt / zoom never come from a default.
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from clcvision.model.camera import CameraProfile
from clcvision.model.results import InspectionResult
from clcvision.runtime.station import StationServiceImpl, default_part

DEFAULT = {"ExposureTime": 5000.0, "Gain": 0.0, "PixelFormat": "Mono8", "Width": 4096, "Height": 3000}


class FakeFleet:
    """One camera: remembers every value written; refuses the keys in 'refuse' (reads back something else)."""

    def __init__(self, default: dict[str, Any] | None = None, refuse: tuple[str, ...] = ()) -> None:
        self.default = default
        self.refuse = set(refuse)
        self.writes: list[CameraProfile] = []
        self.camera: dict[str, Any] = {}

    def binding(self, station: str, role: str) -> Any:
        return SimpleNamespace(serial="CAM-1", driver_id="gige")

    def station_default_profile(self, station: str, role: str) -> CameraProfile | None:
        if self.default is None:
            return None
        return CameraProfile(role=role, imaging_class="station-default", features=dict(self.default))

    def apply_profile(self, station: str, role: str, profile: CameraProfile) -> Any:
        self.writes.append(profile)
        mismatches = {}
        for k, v in profile.features.items():
            if k in self.refuse:
                mismatches[k] = (v, "something else")
            else:
                self.camera[k] = v
        return SimpleNamespace(ok=not mismatches, mismatches=mismatches, read_back=dict(self.camera))


def _station(fleet: FakeFleet) -> StationServiceImpl:
    st = object.__new__(StationServiceImpl)
    st._fleet = fleet
    st._station_id = "s1"
    st._aim = SimpleNamespace(settle=lambda role: True)
    return st


def _program(number: int, features: dict[str, Any], revision: int = 1) -> Any:
    cam = SimpleNamespace(role="main", aim=None, features=dict(features), imaging_class="dev", strobe={})
    return SimpleNamespace(number=number, revision=revision, cameras=[cam])


def test_partial_program_after_another_program_gets_the_station_default_not_the_leftovers() -> None:
    fleet = FakeFleet(DEFAULT)
    st = _station(fleet)
    first = _program(1, {"ExposureTime": 800.0, "Gain": 12.0, "Width": 1024, "Height": 768})
    second = _program(2, {"ExposureTime": 1200.0})        # says nothing about gain or the picture area
    assert st._ensure_profiles(first, "test") == []
    assert fleet.camera["Gain"] == 12.0 and fleet.camera["Width"] == 1024
    assert st._ensure_profiles(second, "test") == []
    # before lane CAM2 the camera kept gain 12 and the 1024x768 area of program 1
    assert fleet.camera["Gain"] == 0.0
    assert (fleet.camera["Width"], fleet.camera["Height"]) == (4096, 3000)
    assert fleet.camera["ExposureTime"] == 1200.0
    # the program's own settings are written last, exactly as the program stores them
    assert fleet.writes[-1].features == {"ExposureTime": 1200.0}
    assert fleet.writes[-1].imaging_class == "dev"
    rec = st._profiles_record(second)["main"]
    assert rec["features"] == {**DEFAULT, "ExposureTime": 1200.0}
    assert rec["program_keys"] == ["ExposureTime"]
    assert set(rec["default_keys"]) == {"Gain", "PixelFormat", "Width", "Height"}


def test_a_program_that_sets_a_group_member_gets_no_auto_mode_from_the_default() -> None:
    default = {"ExposureAuto": "Continuous", "ExposureTime": 5000.0, "GainAuto": "Off", "Gain": 0.0,
               "BalanceWhiteAuto": "Continuous", "OffsetX": 0}
    part = default_part({"ExposureTime": 800.0, "BalanceRatio": 1.2, "Width": 1024}, default)
    assert part == {"GainAuto": "Off", "Gain": 0.0}


def test_approved_program_in_production_is_unchanged_when_the_camera_refuses_a_default_key() -> None:
    own = {"ExposureTime": 800.0, "Gain": 6.0}
    plain, merged = FakeFleet(None), FakeFleet({**DEFAULT, "BlackLevel": 3.0}, refuse=("BlackLevel",))
    results = []
    for fleet in (plain, merged):
        st = _station(fleet)
        problems = st._ensure_profiles(_program(7, own, revision=4), "production")
        results.append((problems, fleet.writes[-1].settings_sha256(), dict(fleet.writes[-1].features)))
    # no new 2002 and the very same program profile (same hash on every frame)
    assert results[0] == results[1]
    assert results[1][0] == []
    st = _station(merged)
    st._ensure_profiles(_program(7, own, revision=4), "production")
    rec = st._profiles_record(_program(7, own, revision=4))["main"]
    assert rec["default_not_taken"] == ["BlackLevel"]


def test_production_still_reports_the_programs_own_key_the_camera_does_not_take() -> None:
    fleet = FakeFleet(DEFAULT, refuse=("Gain",))
    problems = _station(fleet)._ensure_profiles(_program(3, {"Gain": 30.0}), "production")
    assert [p.code for p in problems] == [2002]
    assert "Gain" in repr(vars(problems[0]))


def test_ptz_position_never_comes_from_a_profile_default() -> None:
    default = {"Pan": 5, "Tilt": 1, "Zoom": 100, "Roll": 0, "Iris": 2, "Focus": 300, "FocusAuto": "Off",
               "Brightness": 128, "GevSCPD": 800}
    # a program that aims the camera itself: its own pan / tilt / zoom, no default focus either
    assert default_part({"Pan": 0, "Tilt": 0, "Zoom": 200, "Exposure": -6}, default) == {"Brightness": 128}
    # a program that does not aim: still no pan / tilt / zoom from the default
    part = default_part({"Exposure": -6}, default)
    assert not {"Pan", "Tilt", "Zoom", "Roll", "Iris", "GevSCPD"} & set(part)
    fleet = FakeFleet(default)
    st = _station(fleet)
    assert st._ensure_profiles(_program(5, {"Exposure": -6}), "test") == []
    assert all(not {"Pan", "Tilt", "Zoom"} & set(w.features) for w in fleet.writes)


def test_unchanged_program_and_default_are_not_written_again() -> None:
    fleet = FakeFleet(DEFAULT)
    st = _station(fleet)
    prog = _program(1, {"ExposureTime": 900.0})
    st._ensure_profiles(prog, "test")
    n = len(fleet.writes)
    st._ensure_profiles(prog, "test")
    assert len(fleet.writes) == n
    fleet.default = {**DEFAULT, "Gain": 3.0}             # the station default changed: written again
    st._ensure_profiles(prog, "test")
    assert len(fleet.writes) == n + 2 and fleet.camera["Gain"] == 3.0


def test_the_result_records_the_full_profile() -> None:
    assert "camera_profiles" in InspectionResult.__dataclass_fields__
    fleet = FakeFleet(DEFAULT)
    st = _station(fleet)
    prog = _program(1, {"ExposureTime": 900.0})
    st._ensure_profiles(prog, "test")
    rec = st._profiles_record(prog)
    assert rec["main"]["features"]["ExposureTime"] == 900.0 and rec["main"]["features"]["Gain"] == 0.0
    # a program role without own settings records the station default it ran with
    bare = _program(2, {})
    st._ensure_station_default = lambda cam, keys: StationServiceImpl._ensure_station_default(st, cam, keys)
    assert st._profiles_record(bare)["main"]["program_keys"] == []
