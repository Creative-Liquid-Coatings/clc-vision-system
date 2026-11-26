"""OPSFIX (QA4-B m7): the PLC test panel's Trigger in Test mode runs the part as a TEST part or says plainly why not,
and an accepted trigger answers with the result."""
from __future__ import annotations

from pathlib import Path

import pytest

from clcvision.model.camera import BindingState
from clcvision.plc.service import PlcServiceImpl
from tests.test_runtime_fakes import Rig, wait_for

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def svc(tmp_path):
    rig = Rig(tmp_path, mode="test")
    s = PlcServiceImpl(rig.settings, rig.station, rig.programs)
    s.start()
    yield rig, s
    s.stop()
    rig.close()


def _ready_panel(s):
    s.virtual_plc("start")
    assert wait_for(lambda: s.snapshot()["plc_heartbeat_ok"])
    s.virtual_plc("load", number=7)


def test_accepted_trigger_answers_with_the_result(svc):
    rig, s = svc
    _ready_panel(s)
    assert wait_for(lambda: s.snapshot()["input"]["TriggerReady"])
    out = s.virtual_plc("trigger", part_seq=11)
    assert out["ok"] is True
    assert out["message"].startswith("Part 11 triggered and inspected: "), out["message"]
    assert "TEST result" in out["message"] and "inspection #" in out["message"] and "Image history" in out["message"]
    assert len(rig.station.results(10)) == 1


def test_camera_not_verified_in_test_mode_runs_as_a_test_part(svc):
    rig, s = svc
    for b in rig.fleet.bindings():
        b.state = BindingState.CALIBRATED                      # Production would need challenge parts first
    _ready_panel(s)
    assert wait_for(lambda: any(n["bit"] == 7 for n in s.snapshot()["not_ready"]))
    out = s.virtual_plc("trigger", part_seq=3)
    assert out["ok"] is True, out["message"]
    assert out["message"].startswith("The station is in Test mode, so the part was sent as a TEST part")
    assert "Part 3 triggered and inspected" in out["message"]
    assert out["outputs"]["TestMode"] is True
    assert len(rig.station.results(10)) == 1 and rig.station.results(10)[0].is_test


def test_refused_trigger_says_why_in_words(svc):
    rig, s = svc
    _ready_panel(s)
    s.virtual_plc("inhibit")                                   # TriggerEnable off
    assert wait_for(lambda: any(n["bit"] == 2 for n in s.snapshot()["not_ready"]))
    out = s.virtual_plc("trigger", part_seq=5)
    assert out["ok"] is False
    assert out["message"].startswith("Part 5 was not inspected: the station is not ready for the PLC: ")
    assert "TriggerEnable off" in out["message"] and "press Enable" in out["message"]
    assert "is it ready" not in out["message"]
    assert rig.station.results(10) == []


def test_heartbeat_off_is_named(svc):
    rig, s = svc
    _ready_panel(s)
    s.virtual_plc("heartbeat_off")
    assert wait_for(lambda: any(n["bit"] == 10 for n in s.snapshot()["not_ready"]), timeout=6.0)
    out = s.virtual_plc("trigger", part_seq=6)
    assert out["ok"] is False and out["message"].startswith("Part 6 was not inspected")
    assert "PLC heartbeat lost" in out["message"]                # the station's fault, in words


def test_panel_keeps_the_last_answer_and_warns_on_a_refusal():
    js = (ROOT / "clcvision" / "web" / "static" / "js" / "page-plc.js").read_text(encoding="utf-8")
    assert 'r.ok === false ? "warn" : "ok"' in js and "plc-last-action" in js and "Last action: " in js
