"""Lane REVIEW (night 2, 2026-11-23): tests for the Test-mode test set, written against commit 28b1077 (all failed there;
fixed by the lead the same night). Merged by Jarvis.

Run from the repository root (clcvision imports from the current directory):
    python -m pytest -o addopts="" -q -p no:cacheprovider <this file>
Casey's rule: a wrong judgement fails safe (NG / NOT EVALUATED), never passes. Every test below builds a station
whose test-set programs all pass the part shown (the fake PTZ world), so an OK proves which program judged, not that
the part was good: each case is a part the test set did NOT positively give to the program that judged it.
"""
from __future__ import annotations

import os
from types import SimpleNamespace

os.environ.setdefault("CLCV_DEV_CAMERAS", "1")

import pytest

from clcvision.model.status import TotalStatus
from tests.test_runtime_aim import make_station, ptz_program, world  # noqa: F401 (fixture)


def identifier(best: int | None, confidence: float = 0.9, side_effect=None) -> SimpleNamespace:
    """Stands in for insights.identify.Identifier (same answer shape as the commit's own test)."""
    def identify(images, programs, prefer=None, **kw):
        if side_effect is not None:
            side_effect()
        return {"best": None if best is None else {"number": best, "name": f"P{best}"}, "confidence": confidence,
                "margin": 0.3 if confidence >= 0.6 else 0.02, "decided_by": "locator", "candidates": [],
                "text": "No program's locator found the part in this image." if best is None else "Ambiguous."}
    return SimpleNamespace(identify=identify)


def rig_with_test_set(make_station):
    """Station on trial with program 31 (the commit's own integration set-up) plus program 98; test set {31, 98}."""
    rig = make_station(world(), ptz_program())
    first = rig.station.trial()
    second = rig.programs.save_draft(ptz_program().model_copy(update={"number": 98, "name": "other part"}), "alice")
    rig.station.auto_select.update_test_set(
        {"enabled": True, "programs": [{"number": first["number"], "revision": first["revision"]},
                                       {"number": second.number, "revision": second.revision}]}, "eng", mode="test")
    return rig, first["number"], second.number


def judged(res) -> str:
    ident = next((t for t in res.tools if t.tool_id == "_identify"), None)
    return (f"total={res.total.name} program={res.program_number} r{res.program_revision}; "
            f"identify: {ident.values.get('action') if ident else None} - {ident.message if ident else ''}")


# ---------------------------------------------------------------------------------------------- F2 (High)
@pytest.mark.parametrize("case", ["ambiguous", "nothing_found", "weak_self_match"])
def test_a_part_the_test_set_did_not_recognise_is_not_judged_ok(make_station, case):
    """_decide_test_set keeps the current program (the one that judged the PREVIOUS part) when the identification is
    below min_confidence or finds nothing, and 'confirms' the current program at any confidence. With the white and
    the black program in the set that is a part judged by whichever colour came before it. Expected: in the test set
    only a recognised part is judged; anything else is NOT EVALUATED ('part not recognised')."""
    rig, current, other = rig_with_test_set(make_station)
    rig.station.auto_select.identifier = {
        "ambiguous": identifier(other, confidence=0.3),
        "nothing_found": identifier(None, confidence=0.0),
        "weak_self_match": identifier(current, confidence=0.05),
    }[case]
    res = rig.station.trigger(user="operator")
    assert res.total != TotalStatus.OK, judged(res)


def test_a_part_recognised_as_the_other_program_is_not_judged_by_the_current_one_when_the_switch_fails(make_station):
    """apply() turns any failure of the switch into 'kept': the program that did NOT recognise the part judges it.
    Here the station is switched to Production while the identification runs (set_trial refuses: 'A trial runs in
    Test mode only'); the part identified as program 98 with confidence 0.9 is judged OK by program 31."""
    rig, current, other = rig_with_test_set(make_station)
    rig.station.auto_select.identifier = identifier(
        other, 0.9, side_effect=lambda: rig.station.set_mode("production", "shift-lead"))
    res = rig.station.trigger(user="operator")
    assert not (res.total == TotalStatus.OK and res.program_number != other), judged(res)


def test_a_manual_trial_change_during_the_switch_does_not_make_the_old_program_judge(make_station):
    """Race between the auto-identify set_trial and _resolve_program: an engineer arms another trial (Programs page /
    Studio 'try on station') in that window. new.number != number -> 'kept' -> the program that did not recognise
    the part judges it, and the station is left on a third program."""
    rig, current, other = rig_with_test_set(make_station)
    third = rig.programs.save_draft(ptz_program().model_copy(update={"number": 99, "name": "engineer's"}), "eng")
    rig.station.auto_select.identifier = identifier(other, 0.9)
    original = rig.station.set_trial

    def set_trial(number, revision, user):
        out = original(number, revision, user)
        if user == "auto-identify":
            original(third.number, third.revision, "eng")              # lands between set_trial and _resolve_program
        return out
    rig.station.set_trial = set_trial
    res = rig.station.trigger(user="operator")
    assert not (res.total == TotalStatus.OK and res.program_number != other), judged(res)


# ---------------------------------------------------------------------------------------------- F6 (Medium)
def test_a_revision_put_on_trial_by_hand_is_not_silently_replaced_by_the_test_set(make_station):
    """The engineer edits a verified program (new draft revision 2) and puts revision 2 on trial to try it; the test
    set still lists revision 1. Every trigger 'switches' program 31 -> program 31 (revision 1): the part is judged by
    the old revision, the trial is overwritten, and the result reads 'program 31 OK'."""
    rig, current, other = rig_with_test_set(make_station)
    rev1 = rig.programs.get(current, 1)
    rig.store.program_save(rev1.model_copy(update={"state": "verified"}))   # rev 1 checked: an edit makes rev 2
    rev2 = rig.programs.save_draft(rev1.model_copy(update={"name": "Code anywhere (edited)"}), "eng")
    assert rev2.revision == 2
    rig.station.set_trial(current, 2, "eng")
    rig.station.auto_select.identifier = identifier(current, 0.9)
    res = rig.station.trigger(user="eng")
    assert rig.station.trial()["revision"] == 2, judged(res)
    assert res.program_revision == 2 or res.total != TotalStatus.OK, judged(res)
