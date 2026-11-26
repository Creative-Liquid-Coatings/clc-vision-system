"""OPSFIX (QA4-B m1 / QA3 #19): switching to Production ends a trial - said before (confirm box data), after (Run
screen notice) and audited with the mode change."""
from __future__ import annotations

from pathlib import Path

from tests.test_runtime_fakes import Rig, make_program

ROOT = Path(__file__).resolve().parents[1]


def _audit_rows(rig, name):
    """Audit rows of one event, newest first, details as a dict."""
    return [r for r in rig.audit.recent(500) if r["event"] == name]


def test_production_with_an_active_program_says_what_runs_instead(tmp_path):
    rig = Rig(tmp_path, mode="test")                      # No.007 is active and approved
    try:
        draft = rig.programs.save_draft(make_program(8), "eng")
        rig.station.set_trial(8, draft.revision, "eng")
        st = rig.station.status()
        assert st["trial"]["number"] == 8
        pp = st["trial"]["production_program"]               # the confirm box names it before the switch
        assert pp["number"] == 7 and pp["name"] == "Fascia 7"
        assert st["trial_ended"] is None

        rig.station.set_mode("production", "tech1")
        st = rig.station.status()
        assert st["trial"] is None
        n = st["trial_ended"]
        assert n["number"] == 8 and n["revision"] == draft.revision and n["user"] == "tech1"
        assert "The trial of No.008 rev" in n["text"] and "tech1 switched the station to Production" in n["text"]
        assert "Production runs No.007" in n["text"]

        det = [r for r in _audit_rows(rig, "station.mode") if r["details"].get("to") == "production"][0]["details"]
        assert det["to"] == "production" and det["trial_ended"]["number"] == 8
        assert det["production_program"]["number"] == 7
        assert any(r["details"].get("why") == "station switched to production mode"
                   for r in _audit_rows(rig, "station.trial_end"))

        rig.station.set_mode("test", "tech1")                # back in Test: no notice
        assert rig.station.status()["trial_ended"] is None
    finally:
        rig.close()


def test_production_without_an_approved_program_says_not_ready(tmp_path):
    rig = Rig(tmp_path, mode="test", activate=False)
    try:
        draft = rig.programs.save_draft(make_program(9), "eng")
        rig.station.set_trial(9, draft.revision, "eng")
        assert rig.station.status()["trial"]["production_program"] is None
        rig.station.set_mode("production", "tech1")
        n = rig.station.status()["trial_ended"]
        assert "No approved program is active" in n["text"] and "NOT READY" in n["text"]
    finally:
        rig.close()


def test_a_new_trial_clears_the_old_notice(tmp_path):
    rig = Rig(tmp_path, mode="test")
    try:
        d8 = rig.programs.save_draft(make_program(8), "eng")
        rig.station.set_trial(8, d8.revision, "eng")
        rig.station.set_mode("production", "tech1")
        assert rig.station.status()["trial_ended"] is not None
        rig.station.set_mode("test", "tech1")
        rig.station.set_trial(8, d8.revision, "eng")
        rig.station.set_mode("production", "tech1")
        rig.station.set_mode("test", "tech1")
        rig.station.set_mode("production", "tech1")         # no trial this time: no notice
        assert rig.station.status()["trial_ended"] is None
    finally:
        rig.close()


def test_switch_without_a_trial_is_audited_as_before(tmp_path):
    rig = Rig(tmp_path, mode="test")
    try:
        rig.station.set_mode("production", "tech1")
        det = [r for r in _audit_rows(rig, "station.mode") if r["details"].get("to") == "production"][0]["details"]
        assert det == {"from": "test", "to": "production"}
        assert rig.station.status()["trial_ended"] is None
    finally:
        rig.close()


def test_run_screen_shows_it_and_the_confirm_box_names_the_production_program():
    js = (ROOT / "clcvision" / "web" / "static" / "js" / "page-run.js").read_text(encoding="utf-8")
    assert "function trialEndedStrip(st)" in js and "TRIAL ENDED" in js and "st.trial_ended" in js
    assert "t.production_program" in js and "stays NOT READY in Production" in js
