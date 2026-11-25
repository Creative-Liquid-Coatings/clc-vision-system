"""Stored results keep the camera profile each role really ran with (lane CAM2, 2026-11-25): reading a result back
from the store must not drop it."""
from __future__ import annotations

from clcvision.store.codec import inspection_result_from_dict


def test_camera_profiles_survive_a_round_trip():
    prof = {"main": {"ExposureTime": 5000.0, "Gain": 1.0, "Width": 4096}}
    r = inspection_result_from_dict({"inspection_id": 7, "program_number": 12, "camera_profiles": prof})
    assert r.camera_profiles == prof
    again = inspection_result_from_dict(r.to_dict())
    assert again.camera_profiles == prof


def test_old_results_without_profiles_still_load():
    r = inspection_result_from_dict({"inspection_id": 8, "program_number": 12})
    assert r.camera_profiles == {}
