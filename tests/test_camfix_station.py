"""Lane CAMFIX: the station after a camera switch (QA4-B M2 / M3) and status.last_result_id (QA3-B #27).

M3: after switching main to the Cognex in Test mode the station was NOT READY 2002 ("camera reports None" for the HD
Camera's UVC names) and refused the very Test picture needed to re-teach. M2: a camera that cannot take the program's
settings was written in full every 5 s with two audit rows each time (~1400 rows an hour).
"""
from __future__ import annotations

import time

from clcvision.fleet import imaging as pin
from clcvision.model.status import TotalStatus
from tests.test_pin_station import (  # noqa: F401
    SERIAL,
    Audit,
    PinFleet,
    _program,
    _station,
    _taught,
    handle,
    world,
)
from tests.test_runtime_aim import make_station, ptz_program  # noqa: F401
from tests.test_runtime_aim import world as aim_world


def _taught_on(prog, serial):
    prog.resources[pin.PIN_KEY]["camera"] = serial
    return prog


class NoHueFleet(PinFleet):
    """A camera of another type: it has no Hue at all (a GenICam camera reports None for the UVC names)."""

    def apply_profile(self, station, role, profile):
        applied = super().apply_profile(station, role, profile)
        if "Hue" in profile.features:
            applied.mismatches["Hue"] = (profile.features["Hue"], None)
        return applied


def _own_audits(audit):
    return [d for e, _, d in audit.entries if e == "station.camera_own_settings"]


def test_a_switch_to_a_camera_without_the_programs_settings_uses_its_own_and_stays_ready_in_test_mode(world, handle):  # noqa: F811
    taught = _taught(handle)                  # this camera has no Hue (the Cognex has none of the UVC names)
    world.cam.stuck.add("Gamma")
    taught["Gamma"] = 150                     # ... and does not take this Gamma
    fleet = NoHueFleet(handle, default={"Gain": 3})
    audit = Audit()
    st = _station(fleet, audit=audit)
    prog = _taught_on(_program(taught), "UVC-HD-OLD")
    assert st._ensure_profiles(prog, "test") == []                       # READY: no 2002 in Test mode
    assert fleet.writes[-1] == {"Gain": 3}                               # the camera's own settings (its default)
    note = st.camera_notice()
    assert "taught on camera UVC-HD-OLD" in note["text"] and "this camera has no Hue" in note["text"]
    assert "Gamma 150" in note["text"] and "Save settings to program" in note["text"]
    assert len(_own_audits(audit)) == 1
    assert not st.__dict__.get("_pin_faults")
    writes = len(fleet.writes)
    for _ in range(5):                        # the readiness passes / next triggers: no rewrite, no audit, no notice
        assert st._ensure_profiles(prog, "test") == []
    assert len(fleet.writes) == writes and len(_own_audits(audit)) == 1
    assert st.camera_notice()["id"] == note["id"]
    fleet.gen += 1                            # the camera was reopened: its own settings are written again
    assert st._ensure_profiles(prog, "test") == []
    assert fleet.writes[-1] == {"Gain": 3}


def test_the_same_switch_in_production_is_not_ready_with_the_plain_reason(world, handle):  # noqa: F811
    taught = _taught(handle)
    st = _station(NoHueFleet(handle))
    problems = st._ensure_profiles(_taught_on(_program(taught), "UVC-HD-OLD"), "production")
    texts = " ".join(p.text for p in problems)
    assert problems and all(p.code == 2002 for p in problems)
    assert "this camera has no Hue" in texts and "camera reports None" not in texts
    assert "taught on camera UVC-HD-OLD" in texts and "Save settings to program" in " ".join(p.action for p in problems)


def test_the_teach_camera_itself_still_gets_its_settings(world, handle):  # noqa: F811
    st = _station(PinFleet(handle))
    assert st._ensure_profiles(_taught_on(_program(_taught(handle)), SERIAL), "test") == []
    assert st.camera_notice() is None


def test_a_camera_that_cannot_take_its_settings_is_not_rewritten_every_5_s(world, handle):  # noqa: F811
    taught = _taught(handle)
    world.cam.stuck.add("Gain")
    taught["Gain"] = 40
    fleet = PinFleet(handle)
    st = _station(fleet)
    st._busy = False
    prog = _taught_on(_program(taught), SERIAL)                         # its own camera: a real 2002
    problems = st._ensure_profiles(prog, "test")
    assert len(problems) == 1 and problems[0].code == 2002
    now = time.monotonic()
    assert st._pin_retry_due(prog, now) is False                        # nothing changed: no background rewrite
    assert [r.code for r in st._pin_fault_reasons(prog)] == [2002]
    assert "_pin_retry_at" not in st.__dict__                           # no retry thread was started
    fleet.gen += 1                                                       # reopened: try again once
    assert st._pin_retry_due(prog, now) is True


def test_status_names_the_last_result_id(make_station):  # noqa: F811
    rig = make_station(aim_world(), ptz_program())
    res = rig.station.trigger(user="alice")
    assert res.total in (TotalStatus.OK, TotalStatus.NG)
    st = rig.station.status()
    assert st["last_result_id"] == res.inspection_id == st["last_result"]["inspection_id"]
