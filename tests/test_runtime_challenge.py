import pytest

from clcvision.model.camera import BindingState
from clcvision.model.status import TotalStatus
from clcvision.runtime.challenge import ChallengeServiceImpl, part_number
from clcvision.runtime.services import ServiceError
from tests.test_runtime_fakes import NG_LEVEL, OK_LEVEL, Rig


def _setup(tmp_path, **kw):
    rig = Rig(tmp_path, mode=kw.pop("mode", "run"))
    ch = ChallengeServiceImpl(rig.settings, rig.store, rig.audit, rig.station, rig.programs, rig.fleet,
                              rig.library, clock=rig.clock, **kw)
    return rig, ch


def _run(rig, ch, part, level, minutes=1):
    rig.clock.advance(minutes=minutes)
    rig.fleet.level["main"] = level
    return ch.run(part, "olga")


def test_due_after_activation_blocks_production_until_all_parts_pass(tmp_path):
    rig, ch = _setup(tmp_path)
    st = ch.status()
    reasons = {w["reason"] for w in st["why"]}
    assert st["required"] and {"never", "shift_start", "program_change"} <= reasons
    assert [p["id"] for p in st["parts"]] == ["CH-100", "CH-101"]
    assert any(r["code"] == 6001 for r in rig.station.status()["not_ready_reasons"])
    blocked = rig.station.trigger()
    assert blocked.total == TotalStatus.NOT_EVALUATED

    rec = _run(rig, ch, "CH-101", NG_LEVEL)
    assert rec["outcome"] == "PASS" and rec["counts"] and rec["method"] == "live"
    assert rec["checks"] == [{"tool_id": "clip", "expected": "NG", "actual": "NG", "ok": True}]
    assert rig.station.result(rec["inspection_id"]).total == TotalStatus.CHALLENGE_PASS
    assert ch.status()["required"]                      # golden master still missing

    rec = _run(rig, ch, "ch-100", OK_LEVEL)
    assert rec["outcome"] == "PASS"
    st = ch.status()
    assert not st["required"] and st["last_pass"] and all(p["passed_in_window"] for p in st["parts"])
    assert st["next_due"] is not None
    assert rig.station.status()["ready"]
    ok = rig.station.trigger(part_seq=5)
    assert ok.total == TotalStatus.OK and ok.passed()
    counters = rig.station.status()["counters"]
    assert counters["total"] == 2 and counters["ok"] == 1          # challenges never count as production
    assert ch.last_result_code() == int(TotalStatus.CHALLENGE_PASS) and ch.last_pass_age_min() == 0
    assert any(e["event"] == "challenge.window_passed" for e in rig.audit.recent(20))
    rig.close()


def test_challenge_pass_promotes_bindings_without_retriggering_due(tmp_path):
    rig, ch = _setup(tmp_path)
    rig.fleet.set_binding_state("station-1", "main", BindingState.CALIBRATED, "swap", "tech")
    assert any(r["code"] == 6001 and r.get("role") == "main" for r in rig.station.status()["not_ready_reasons"])
    _run(rig, ch, "CH-101", NG_LEVEL)
    _run(rig, ch, "CH-100", OK_LEVEL)
    assert rig.fleet.binding("station-1", "main").state == BindingState.VERIFIED
    assert not ch.status()["required"] and rig.station.status()["ready"]
    rig.close()


def test_counting_failure_latches_6002_and_blocks_retry(tmp_path):
    rig, ch = _setup(tmp_path)
    rec = _run(rig, ch, "CH-101", OK_LEVEL)              # red rabbit not detected
    assert rec["outcome"] == "FAIL" and rig.station.result(rec["inspection_id"]).total == TotalStatus.CHALLENGE_FAIL
    st = rig.station.status()
    assert st["state"] == "FAULT" and st["faults"][0]["code"] == 6002
    assert "contain all parts" in st["faults"][0]["action"]
    assert ch.status()["failed"]
    retry = _run(rig, ch, "CH-101", NG_LEVEL)
    assert retry["outcome"] == "NOT_EVALUATED" and not retry["counts"]
    rig.station.clear_faults("quality")
    assert _run(rig, ch, "CH-101", NG_LEVEL)["outcome"] == "PASS"
    rig.close()


def test_wrong_reason_is_a_failure(tmp_path):
    rig, ch = _setup(tmp_path)
    prog = rig.programs.get(7)
    parts = [p.model_copy(update={"expected_checks": {"locator": 2}}) if p.id == "CH-101" else p
             for p in prog.challenge_parts]
    rig.activate(prog.model_copy(update={"challenge_parts": parts}), author="carol")
    rec = _run(rig, ch, "CH-101", NG_LEVEL)
    assert rec["outcome"] == "FAIL" and rec["checks"][0]["actual"] == "OK"
    rig.close()


def test_shift_start_and_interval_make_it_due_again(tmp_path):
    rig, ch = _setup(tmp_path)
    _run(rig, ch, "CH-101", NG_LEVEL)
    _run(rig, ch, "CH-100", OK_LEVEL)
    assert not ch.status()["required"]
    rig.clock.set_local(2026, 11, 18, 14, 30)
    st = ch.status()
    assert st["required"] and [w["reason"] for w in st["why"]] == ["shift_start"]
    rig.close()


def test_interval_rule_without_shifts(tmp_path):
    rig, ch = _setup(tmp_path, shift_starts=[], interval_hours=8)
    _run(rig, ch, "CH-101", NG_LEVEL)
    _run(rig, ch, "CH-100", OK_LEVEL)
    rig.clock.advance(hours=7, minutes=45)
    st = ch.status()
    assert not st["required"] and st["due_soon"]
    rig.clock.advance(minutes=20)
    st = ch.status()
    assert st["required"] and [w["reason"] for w in st["why"]] == ["interval"]
    rig.close()


def test_stored_image_and_simulation_runs_are_practice_only(tmp_path):
    rig, ch = _setup(tmp_path)
    rec = ch.run("CH-101", "olga", image_id="ng1")
    assert rec["outcome"] == "PASS" and not rec["counts"] and rec["method"] == "image"
    rig.station.set_mode("simulation", "eng")
    rec = _run(rig, ch, "CH-100", OK_LEVEL)
    assert rec["outcome"] == "PASS" and not rec["counts"]
    rig.station.set_mode("run", "eng")
    assert ch.status()["required"]
    assert len(ch.records(10)) == 2
    rig.close()


def test_unknown_part_and_catalogue(tmp_path):
    rig, ch = _setup(tmp_path)
    with pytest.raises(ServiceError) as e:
        ch.run("CH-999", "olga")
    assert e.value.code == "unknown-part"
    cat = ch.catalogue(7)
    assert cat[1]["expected_name"] == "NG" and cat[1]["expected_checks"] == {"clip": "NG"}
    assert part_number("CH-101") == 101 and ch.part_for_number(101) == "CH-101"
    rig.close()


def test_program_without_parts_stays_required(tmp_path):
    rig = Rig(tmp_path, mode="run", parts=False)
    ch = ChallengeServiceImpl(rig.settings, rig.store, rig.audit, rig.station, rig.programs, rig.fleet,
                              clock=rig.clock)
    st = ch.status()
    assert st["required"] and any(w["reason"] == "no_parts" for w in st["why"])
    rig.close()
