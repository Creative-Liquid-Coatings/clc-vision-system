from pathlib import Path
from threading import Event

import pytest

from clcvision.acquisition.base import FrameStatus
from clcvision.model.camera import BindingState
from clcvision.model.status import ToolStatus, TotalStatus
from clcvision.runtime.services import ServiceError
from clcvision.runtime.station import STATION_TOOL_ID, StationState
from clcvision.store.db import KV_ACTIVE_PROGRAM
from tests.test_runtime_fakes import BOOM_LEVEL, NG_LEVEL, Rig


@pytest.fixture()
def rig(tmp_path):
    r = Rig(tmp_path, mode="run")
    yield r
    r.close()


def _codes(result):
    return result.tools[0].values.get("fault_codes", []) if result.first_fail == STATION_TOOL_ID else []


def test_ready_status_and_ok_trigger_with_evidence(rig):
    st = rig.station.status()
    assert st["state"] == StationState.READY.value and st["ready"] and st["not_ready_reasons"] == []
    ap = st["active_program"]
    assert ap["number"] == 7 and ap["signature_hex"].startswith("16#") and len(ap["sha256"]) == 64
    r = rig.station.trigger(part_seq=41)
    assert r.total == TotalStatus.OK and r.part_seq == 41 and r.passed()
    assert r.camera_serials == {"main": "SN0001"} and r.settings_hashes == {"main": "abc123"}
    png = Path(r.evidence["main"])
    assert png.exists() and png.suffix == ".png" and png.parent.parent.name == "evidence"
    assert png.with_name(png.stem + "_ovl.jpg").exists()
    assert rig.station.evidence_files(r.inspection_id)["main"]["overlay"]
    assert set(r.timings_ms) >= {"grab", "process", "evidence", "cycle"}
    assert rig.engine.budgets[-1] is not None and rig.engine.budgets[-1] <= 1500
    stored = rig.station.result(r.inspection_id)
    assert stored.total == TotalStatus.OK and stored.evidence == r.evidence
    c = rig.station.status()["counters"]
    assert (c["total"], c["ok"], c["yield_pct"]) == (1, 1, 100.0)


def test_ng_result_counts(rig):
    rig.fleet.level["main"] = NG_LEVEL
    r = rig.station.trigger(part_seq=2)
    assert r.total == TotalStatus.NG and r.first_fail == "clip" and r.reason_code == 201
    c = rig.station.status()["counters"]
    assert (c["total"], c["ng"], c["yield_pct"]) == (1, 1, 0.0)


def test_grab_error_gives_stored_not_evaluated(rig):
    rig.fleet.errors["main"] = ServiceError("camera-offline", "Camera SN0001 is not reachable", "check cable")
    calls = rig.engine.calls
    r = rig.station.trigger()
    assert r.total == TotalStatus.NOT_EVALUATED and 2001 in _codes(r)
    assert "not reachable" in r.tools[0].message and r.tools[0].status == ToolStatus.ERROR
    assert rig.station.result(r.inspection_id).total == TotalStatus.NOT_EVALUATED
    assert rig.engine.calls == calls      # the engine never ran on a missing image


def test_stalled_single_camera_does_not_hang_or_queue_another_grab(rig, monkeypatch):
    release = Event()
    calls = []
    original = rig.fleet.grab

    def stuck(*args, **kwargs):
        calls.append(args)
        release.wait(2)
        return original(*args, **kwargs)

    monkeypatch.setattr(rig.fleet, "grab", stuck)
    monkeypatch.setattr(rig.station, "_grab_wait_s", lambda *_: 0.1)
    try:
        first = rig.station.trigger()
        second = rig.station.trigger()
        assert first.total == second.total == TotalStatus.NOT_EVALUATED
        assert 2004 in _codes(first) and 2004 in _codes(second)
        assert len(calls) == 1 and not rig.station.status()["busy"]
    finally:
        release.set()


def test_frame_timeout_and_config_mismatch(rig):
    rig.fleet.status["main"] = FrameStatus.TIMEOUT
    assert 2004 in _codes(rig.station.trigger())
    rig.fleet.status["main"] = FrameStatus.CONFIG_MISMATCH
    assert 2002 in _codes(rig.station.trigger())


def test_engine_exception_is_stored_not_evaluated_with_evidence(rig):
    rig.fleet.level["main"] = BOOM_LEVEL
    r = rig.station.trigger(part_seq=9)
    assert r.total == TotalStatus.NOT_EVALUATED and "tool exploded" in r.tools[0].message
    assert Path(r.evidence["main"]).exists()
    assert rig.station.result(r.inspection_id).total == TotalStatus.NOT_EVALUATED


def test_exactly_one_stored_result_per_trigger(rig):
    outcomes = []
    for setup in (lambda: None, lambda: rig.fleet.errors.update(main=RuntimeError("x")),
                  lambda: rig.fleet.errors.clear() or rig.fleet.level.update(main=BOOM_LEVEL),
                  lambda: rig.fleet.level.update(main=NG_LEVEL)):
        setup()
        outcomes.append(rig.station.trigger().inspection_id)
    stored = rig.station.results(limit=50)
    assert sorted(r.inspection_id for r in stored) == sorted(outcomes) and len(set(outcomes)) == 4


def test_busy_trigger_refused(rig):
    rig.station._trigger_lock.acquire()
    try:
        with pytest.raises(ServiceError) as e:
            rig.station.trigger()
        assert e.value.code == "busy"
    finally:
        rig.station._trigger_lock.release()


def test_run_mode_not_ready_never_grabs_or_passes(rig):
    rig.fleet.bindings_["main"] = rig.fleet.bindings_["main"].__class__(
        "station-1", "main", "SN0001", BindingState.PENDING)
    st = rig.station.status()
    assert st["state"] == "NOT_READY" and st["not_ready_reasons"][0]["code"] == 2003
    assert st["not_ready_mask"] & (1 << 4)
    grabs = rig.fleet.grabs
    r = rig.station.trigger()
    assert r.total == TotalStatus.NOT_EVALUATED and 2003 in _codes(r) and rig.fleet.grabs == grabs
    assert rig.station.status()["counters"]["not_evaluated"] == 1


def test_development_camera_blocked_in_run_mode(tmp_path):
    rig = Rig(tmp_path, mode="run")
    rig.fleet.cams[0]["identity"]["production_allowed"] = False
    reasons = rig.station.status()["not_ready_reasons"]
    assert any(r["code"] == 2003 and "development" in r["text"] for r in reasons)
    rig.close()


def test_usb_and_network_frames_in_test_mode_never_in_production(tmp_path):
    rig = Rig(tmp_path, mode="setup")
    rig.fleet.status["main"] = FrameStatus.NON_PRODUCTION       # USB / network camera: fine for a trial
    r = rig.station.trigger()
    assert r.total == TotalStatus.OK and r.is_test and not r.passed()
    rig.station.set_mode("run", "eng")
    r = rig.station.trigger(test=True)
    assert r.total == TotalStatus.NOT_EVALUATED and 2003 in _codes(r)
    rig.station.set_mode("simulation", "eng")
    r = rig.station.trigger()
    assert r.total == TotalStatus.OK and r.source == "software" and r.is_test and not r.passed()
    st = rig.station.status()
    assert st["counters"]["total"] == 0 and st["test_counters"]["total"] == 3
    assert not any(x["bit"] == 1 for x in st["not_ready_reasons"])    # Test mode is not a not-ready reason
    rig.close()


def test_no_active_program(tmp_path):
    rig = Rig(tmp_path, mode="run", activate=False)
    st = rig.station.status()
    assert st["active_program"] is None and st["not_ready_reasons"][0]["code"] == 3001
    r = rig.station.trigger()
    assert r.total == TotalStatus.NOT_EVALUATED and 3001 in _codes(r)
    rig.close()


def test_load_program_checks(rig):
    with pytest.raises(ServiceError) as e:
        rig.station.load_program(55)
    assert e.value.code == "program-not-found"
    p = rig.programs.save_draft(rig.programs.get(7).model_copy(update={"name": "v2"}), "carol")
    assert p.revision == 2
    prog = rig.station.load_program(7)
    assert prog.revision == 1 and rig.store.kv_get(KV_ACTIVE_PROGRAM) == 7


def test_listeners_status_result_and_acquired(rig):
    events = []
    remove = rig.station.add_listener(lambda ev, payload: events.append((ev, payload)))
    rig.station.add_listener(lambda ev, payload: 1 / 0)          # a broken listener must not matter
    rig.station.trigger(part_seq=3)
    kinds = [e[0] for e in events]
    assert kinds.count("result") == 1 and "acquired" in kinds and "status" in kinds
    res = next(p for k, p in events if k == "result")
    assert res["part_seq"] == 3 and res["total_name"] == "OK"
    remove()
    n = len(events)
    rig.station.trigger()
    assert len(events) == n


def test_run_on_images_is_test_and_not_counted(rig):
    r = rig.station.run_on_images(7, {"main": "ng1"})
    assert r.total == TotalStatus.NG and r.is_test and r.source == "replay"
    assert r.camera_serials["main"] == "library:ng1" and Path(r.evidence["main"]).exists()
    assert rig.station.status()["counters"]["total"] == 0
    with pytest.raises(ServiceError) as e:
        rig.station.run_on_images(7, {"main": "missing"})
    assert e.value.code == "image-not-found"
    with pytest.raises(ServiceError) as e:
        rig.station.run_on_images(7, {})
    assert e.value.code == "missing-image"


def test_test_trigger_never_counts_as_production(rig):
    r = rig.station.trigger(test=True)
    assert r.total == TotalStatus.OK and r.is_test and not r.passed()
    assert rig.station.status()["counters"]["total"] == 0


def test_results_filters_and_reset_counters(rig):
    rig.station.trigger()
    rig.fleet.level["main"] = NG_LEVEL
    rig.station.trigger()
    assert [r.total for r in rig.station.results(filters={"total": "NG"})] == [TotalStatus.NG]
    with pytest.raises(ServiceError):
        rig.station.results(filters={"total": "BOGUS"})
    with pytest.raises(ServiceError):
        rig.station.result(999)
    c = rig.station.reset_counters("lead")
    assert c["total"] == 0 and rig.station.status()["counters"]["total"] == 0
    assert any(e["event"] == "station.counters_reset" for e in rig.audit.recent(5))


def test_mode_persisted_and_audited(rig):
    with pytest.raises(ServiceError):
        rig.station.set_mode("party", "x")
    rig.station.set_mode("test", "eng")
    assert rig.store.kv_get("station.mode") == "test"
    assert any(e["event"] == "station.mode" and e["details"]["to"] == "test" for e in rig.audit.recent(5))


def test_plc_heartbeat_hook_and_latched_fault(rig):
    rig.station.set_plc_health(lambda: False)
    assert any(r["code"] == 1001 for r in rig.station.status()["not_ready_reasons"])
    rig.station.set_plc_health(lambda: None)
    rig.station.raise_fault(6002, "Challenge part CH-101 failed", source="challenge")
    st = rig.station.status()
    assert st["state"] == "FAULT" and st["faults"][0]["code"] == 6002
    assert rig.station.clear_faults("plc", plc=True) == []           # not PLC-resettable
    assert [f["code"] for f in rig.station.clear_faults("quality")] == [6002]
    assert rig.station.status()["state"] == "READY"


def test_parallel_grab_for_two_roles(tmp_path):
    rig = Rig(tmp_path, mode="run", roles=("left", "right"))
    r = rig.station.trigger()
    assert r.total == TotalStatus.OK and set(r.evidence) == {"left", "right"}
    rig.fleet.errors["right"] = TimeoutError("no frame")
    r = rig.station.trigger()
    assert r.total == TotalStatus.NOT_EVALUATED and 2004 in _codes(r) and "left" in r.evidence
    rig.close()


def test_two_modes_and_older_names_are_accepted(tmp_path):
    rig = Rig(tmp_path, mode="setup")
    assert rig.station.mode == "test" and rig.station.status()["mode"] == "test"
    assert rig.station.set_mode("run", "eng")["mode"] == "production"
    assert rig.station.set_mode("simulation", "eng")["mode"] == "test"
    assert rig.station.set_mode("PRODUCTION", "eng")["mode"] == "production"
    with pytest.raises(ServiceError):
        rig.station.set_mode("demo", "eng")
    rig.close()


def test_an_older_stored_mode_is_migrated_on_start(tmp_path):
    from clcvision.runtime.station import StationServiceImpl
    from clcvision.store.db import KV_MODE
    rig = Rig(tmp_path, mode="test")
    rig.station.close()
    with rig.store.transaction():
        rig.store.kv_set(KV_MODE, "simulation")
    station = StationServiceImpl(rig.settings, rig.fleet, rig.programs, rig.store, rig.audit, rig.engine,
                                 rig.library, clock=rig.clock)
    try:
        assert station.mode == "test" and rig.store.kv_get(KV_MODE) == "test"
    finally:
        station.close()
        rig.store.close()


def test_a_failed_plc_program_load_keeps_the_trial(tmp_path):
    from tests.test_runtime_fakes import make_program
    rig = Rig(tmp_path, mode="test")
    draft = rig.programs.save_draft(make_program(8), "eng")
    rig.station.set_trial(8, draft.revision, "eng")
    with pytest.raises(ServiceError):
        rig.station.load_program(999, "plc")                  # missing program: 3001, the trial stays
    assert rig.station.trial()["number"] == 8
    assert rig.station.load_program(8, "plc").revision == draft.revision and rig.station.trial() is not None
    rig.station.load_program(7, "plc")                        # an approved program really loads: trial ends
    assert rig.station.trial() is None
    rig.close()


def test_passing_engine_result_cannot_omit_a_required_clip(rig, monkeypatch):
    from tests.test_runtime_programs import required_clip_plan

    rig.station.set_mode("test", "eng")
    draft = rig.programs.save_draft(required_clip_plan(rig.programs.get(7)), "eng")
    rig.station.set_trial(draft.number, draft.revision, "eng")
    execute = rig.engine.execute

    def incomplete(*args, **kwargs):
        result = execute(*args, **kwargs)
        result.tools = [t for t in result.tools if t.tool_id != "clip"]
        return result

    monkeypatch.setattr(rig.engine, "execute", incomplete)
    result = rig.station.trigger(test=True)
    assert result.total == TotalStatus.NOT_EVALUATED
    assert "did not return a gating OK" in result.tools[0].message
