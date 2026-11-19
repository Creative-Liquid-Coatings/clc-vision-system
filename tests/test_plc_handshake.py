import pytest

from clcvision.plc import map as m
from clcvision.plc.interface import InterfaceEngine
from clcvision.plc.virtual import VirtualPLC
from clcvision.runtime.services import ServiceError
from tests.test_runtime_fakes import NG_LEVEL, Rig, wait_for


class Mono:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class Bench:
    """Station + interface + virtual PLC, scanned by hand on a fake monotonic clock (10 ms per cycle)."""

    def __init__(self, tmp_path, *, approved=None, mode="run") -> None:
        self.rig = Rig(tmp_path, mode=mode)
        self.mono = Mono()
        self.engine = InterfaceEngine(self.rig.station, self.rig.programs, clock=self.mono)
        self.plc = VirtualPLC(self.engine, clock=self.mono, approved_signatures=approved)
        self.plc.start(threaded=False)

    def cycle(self) -> None:
        self.mono.t += 0.01
        self.plc.scan()
        self.engine.step()

    def inp(self) -> dict:
        return m.decode_input(self.engine.read_input())

    def until(self, pred, timeout=5.0) -> None:
        assert wait_for(pred, self.cycle, timeout), "condition not reached"

    def run_cycles(self, n: int) -> None:
        for _ in range(n):
            self.cycle()

    def close(self) -> None:
        self.plc.stop()
        self.rig.close()


@pytest.fixture()
def bench(tmp_path):
    b = Bench(tmp_path)
    b.until(lambda: b.inp()["PLCHeartbeatOK"])
    yield b
    b.close()


def _trigger(b, part_seq=None):
    before = len(b.plc.state()["results"])
    b.plc.trigger(part_seq)
    b.until(lambda: len(b.plc.state()["results"]) > before)
    b.until(lambda: not b.inp()["ResultValid"])
    return b.plc.state()["last_result"]


def test_load_trigger_result_ack(bench):
    b = bench
    prog = b.rig.programs.get(7)
    b.plc.load(7)
    b.until(lambda: "7" in b.plc.state()["approved_signatures"])
    i = b.inp()
    assert (i["ActiveProgramNumber"], i["ActiveProgramRevision"]) == (7, 1)
    assert i["ActiveProgramSignature"] == prog.plc_signature() and i["InterfaceVersion"] == 0x0100
    b.until(lambda: b.inp()["TriggerReady"])
    i = b.inp()
    assert i["Online"] and i["SystemReady"] and i["OfflineReason"] == 0 and i["NotReadyReasons"] == 0
    r = _trigger(b, 41)
    assert (r["part_seq"], r["verdict"], r["total_code"], r["ok"], r["is_test"]) == (41, "PASS", 1, True, False)
    assert b.inp()["LatchedPartSeq"] == 41 and b.inp()["Cnt.TotalCount"] == 1
    stored = b.rig.station.result(r["inspection_id"])
    assert stored.part_seq == 41 and stored.source == "plc"
    b.rig.fleet.level["main"] = NG_LEVEL
    b.until(lambda: b.inp()["TriggerReady"])
    r = _trigger(b)
    assert (r["part_seq"], r["verdict"], r["total_code"], r["reason_code"], r["first_fail_check"]) == \
        (42, "REJECT", 2, 201, 2)
    i = b.inp()
    assert i["Res.FailMask"] == 0b10 and i["Res.CheckStatus"][:3] == [1, 2, 0]
    assert i["Res.CheckValue"][1] == 3.0 and i["Cnt.NGCount"] == 1
    assert b.plc.state()["aoi_fault"] is None
    names = [e["name"] for e in b.engine.timeline.recent(200)]
    for expected in ("Trigger", "TriggerAck", "ResultValid", "ResultAck", "result latched", "signature learned"):
        assert expected in names


def test_signature_echo_mismatch_faults_the_plc(tmp_path):
    b = Bench(tmp_path, approved={7: 12345})
    try:
        b.until(lambda: b.inp()["PLCHeartbeatOK"])
        b.plc.load(7)
        b.until(lambda: b.plc.state()["aoi_fault"] is not None)
        assert b.plc.state()["aoi_fault"]["code"] == 3003
        b.run_cycles(3)
        i = b.inp()
        assert not i["TriggerReady"] and i["NotReadyReasons"] & (1 << m.NR_TRIGGER_ENABLE)
        b.plc.trigger(5)
        b.until(lambda: b.inp()["MissedTrigger"])
        assert b.inp()["Cnt.MissedTriggerCount"] == 1 and b.inp()["WarningCode"] == 2101
    finally:
        b.close()


def test_heartbeat_loss_faults_and_blocks_until_reset(bench):
    b = bench
    b.plc.heartbeat(False)
    b.run_cycles(110)
    i = b.inp()
    assert not i["PLCHeartbeatOK"] and i["Fault"] and i["FaultCode"] == 1001 and not i["TriggerReady"]
    assert i["OfflineReason"] == 6
    assert any(r["code"] == 1001 for r in b.rig.station.status()["not_ready_reasons"])
    b.plc.fault_reset()
    b.run_cycles(5)
    assert b.inp()["FaultCode"] == 1001                     # cause persists: still stale
    b.plc.heartbeat(True)
    b.until(lambda: b.inp()["PLCHeartbeatOK"])
    b.plc.fault_reset()
    b.until(lambda: not b.inp()["Fault"])
    b.until(lambda: b.inp()["TriggerReady"])


def test_missed_trigger_when_not_ready(bench):
    b = bench
    b.plc.set_flag("SetOffline", True)                     # the PLC takes the station offline
    b.run_cycles(3)
    i = b.inp()
    assert not i["Online"] and i["OfflineReason"] == 3 and not i["TriggerReady"]
    b.plc.trigger(9)
    b.until(lambda: b.inp()["MissedTrigger"])
    b.run_cycles(3)
    assert b.plc.state()["pending_parts"] == []
    assert b.rig.station.results() == []                    # a refused trigger stores nothing


def test_station_test_mode_is_online_for_the_plc_and_every_result_is_test(bench):
    b = bench
    b.rig.station.set_mode("test", "eng")
    b.until(lambda: b.inp()["TriggerReady"])
    i = b.inp()
    assert i["Online"] and i["OfflineReason"] == 0 and not i["ConfigLocked"]
    r = _trigger(b, 78)
    assert (r["total_code"], r["ok"], r["is_test"], r["verdict"]) == (6, False, True, "REJECT")
    assert b.rig.station.status()["counters"]["total"] == 0


def test_test_mode_results_are_flagged_and_not_counted(bench):
    b = bench
    b.plc.set_flag("TestMode", True)
    b.until(lambda: b.inp()["TriggerReady"])
    r = _trigger(b, 77)
    assert (r["total_code"], r["ok"], r["is_test"], r["verdict"]) == (6, False, True, "REJECT")
    assert b.rig.station.status()["counters"]["total"] == 0


def test_program_load_failure_and_commands(bench):
    b = bench
    b.plc.load(55)
    b.until(lambda: b.inp()["ProgramLoadFailed"])
    assert b.inp()["FaultCode"] == 3001
    b.run_cycles(3)
    b.plc.fault_reset()
    b.until(lambda: not b.inp()["Fault"])
    b.plc.command(82)
    b.until(lambda: b.plc.state()["last_command"] is not None)
    assert b.plc.state()["last_command"] == {"code": 82, "result": 0, "data": [100, 0x0100]}
    b.run_cycles(3)
    b.plc.command(999)
    b.until(lambda: b.plc.state()["last_command"]["code"] == 999)
    assert b.plc.state()["last_command"]["result"] == m.CMD_UNKNOWN and b.inp()["WarningCode"] == 1102


def test_owner_exclusive_and_actions_need_running(tmp_path):
    b = Bench(tmp_path)
    try:
        with pytest.raises(PermissionError):
            b.engine.write_output([0] * 32, owner="modbus")
        b.plc.stop()
        assert b.engine.owner is None and b.engine.plc_health() is None
        with pytest.raises(ServiceError):
            b.plc.trigger()
    finally:
        b.rig.close()
