"""Lane P: the PLC-side Modbus TCP client (plc/client.py) against the real Modbus server and interface engine with a
fake station on an ephemeral port: start-up, handshake with part-seq echo, NG, changeover with the signature check
(3003) and recovery, missing program (3001), heartbeat loss (1001) and recovery, Test mode (TEST results only), the
ownership rule (exception 04), the tag trace and the PLC page's view of the master."""
from __future__ import annotations

import csv
import socket
from pathlib import Path
from types import SimpleNamespace

import pytest

from clcvision.plc import map as m
from clcvision.plc.client import ModbusPlcClient, PlcClientError, PlcOwnedError, TagTrace, describe, register_ref
from clcvision.plc.interface import InterfaceEngine
from clcvision.plc.modbus import ModbusMirror
from clcvision.web.routes._views import plc_view
from clcvision.web.routes.plc import _master_info
from tests.test_runtime_fakes import NG_LEVEL, Rig, make_program

HB_TIMEOUT_S = 0.4          # the device's heartbeat timeout in these tests (1 s in production)


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Bench:
    """Rig (fake station) + interface engine with its scan thread + Modbus server + the PLC-side client."""

    def __init__(self, tmp_path: Path, mode: str = "run", connect: bool = True) -> None:
        self.rig = Rig(tmp_path, mode=mode)
        self.engine = InterfaceEngine(self.rig.station, self.rig.programs, hb_timeout_s=HB_TIMEOUT_S)
        self.engine.step()                              # a complete input image before the first client read
        self.engine.start(period_s=0.002)
        self.mirror = ModbusMirror(self.engine, port=_free_port())
        self.mirror.start()
        self.sig = self.rig.program.plc_signature()
        self.client = ModbusPlcClient("127.0.0.1", self.mirror.port, hb_period_s=0.05, poll_s=0.001)
        if connect:
            self.client.connect()

    def close(self) -> None:
        self.client.close()
        self.mirror.stop()
        self.engine.stop()
        self.rig.close()


@pytest.fixture()
def bench(tmp_path):
    b = Bench(tmp_path)
    yield b
    b.close()


def test_wire_references_and_decoding():
    assert register_ref("Trigger", True) == "HR 0.1"
    assert register_ref("PLCHeartbeatOK", False) == "IR 1.11"           # DINT 0 bit 27 = high word bit 11
    assert register_ref("Res.TotalStatusCode", False) == "IR 46-47"
    assert register_ref("PLC_Heartbeat", True) == "HR 2-3"
    assert describe("NotReadyReasons", 1 << m.NR_HEARTBEAT) == "PLC heartbeat lost"
    assert describe("FaultCode", 3003).startswith("3003 ") and describe("FaultCode", 0) == "none"
    assert describe("ActiveProgramSignature", 0x36C2779A) == "16#36C2779A"
    assert describe("Res.TotalStatusCode", 6) == "TEST"
    assert describe("OfflineReason", 6) == m.OFFLINE_REASONS[6]


def test_startup_handshake_echo_and_ng(bench):
    c = bench.client
    sel = c.startup(7, bench.sig)
    assert sel.ok and sel.signature == bench.sig and sel.fault == 0
    assert bench.engine.owner == "modbus" and c.outputs()["TriggerEnable"]
    recs = [c.inspect() for _ in range(3)]
    assert [r.verdict for r in recs] == ["PASS"] * 3
    assert all(r.accepted and r.echo_ok and 0 < r.trigger_ack_ms < 200 and r.ack_drop_ms > 0 for r in recs)
    ids = [r.inspection_id for r in recs]
    assert ids == sorted(set(ids))
    res = c.last_result
    assert res.result_ok and not res.result_ng and res.total == "OK" and res.part_seq_echo == recs[-1].part_seq
    bench.rig.fleet.level["main"] = NG_LEVEL
    rec = c.inspect(4711)
    res = c.last_result
    assert rec.verdict == "REJECT" and res.part_seq_echo == 4711 and res.result_ng and not res.result_ok
    assert res.total == "NG" and res.fail_mask == 0b10 and res.first_fail_check == 2 and res.reason_code == 201
    seen = {(e.dir, e.tag) for e in c.trace.events}
    assert {("PLC->VIS", "Trigger"), ("VIS->PLC", "TriggerAck"), ("VIS->PLC", "ResultValid"),
            ("PLC->VIS", "ResultAck"), ("VIS->PLC", "Res.PartSeqEcho")} <= seen


def test_close_with_zero_outputs_writes_an_all_zero_image(bench):
    """2026-11-22 (live, lane B): close(zero_outputs=True) after a session raised TypeError on the array outputs
    (encode() got 0 for a DINT[n] member), so the PLC never went to 'Program mode' cleanly."""
    c = bench.client
    assert c.startup(7, bench.sig).ok and c.outputs()["TriggerEnable"]
    assert c.inspect().verdict == "PASS"
    c.close(zero_outputs=True)
    assert c._written == [0] * m.OUT_DINTS and not c.comm_errors


def test_changeover_signature_check_and_recovery(bench):
    c = bench.client
    assert c.startup(7, bench.sig).ok
    p8 = bench.rig.activate(make_program(8))
    sel = c.select_program(8, p8.plc_signature())
    assert sel.ok and sel.number == 8
    assert c.inspect().verdict == "PASS" and c.last_result.program_number == 8
    sel = c.select_program(55, None, arm=False)                       # not on the station: device refuses
    assert not sel.ok and sel.fault == 3001 and sel.fault_source == "device"
    assert c.fault_reset()["cleared"]
    sel = c.select_program(7, bench.sig ^ 0x1234)                      # wrong approved signature: PLC side 3003
    assert not sel.ok and sel.fault == 3003 and sel.fault_source == "plc" and c.aoi_fault["code"] == 3003
    inp = c.read_inputs()
    assert not c.outputs()["TriggerEnable"] and not inp["TriggerReady"]
    assert (inp["NotReadyReasons"] >> m.NR_TRIGGER_ENABLE) & 1
    with pytest.raises(PlcClientError):
        c.arm()                                                        # fail closed until a fault reset
    tr = c.trigger(wait_ready_s=None)                                  # a rogue trigger is answered but refused
    assert not tr.accepted and tr.missed and c.read_inputs()["WarningCode"] == 2101
    fr = c.fault_reset()
    assert fr["cleared"] and not fr["missed_trigger"] and c.aoi_fault is None
    sel = c.select_program(7, bench.sig)
    assert sel.ok and c.outputs()["TriggerEnable"]
    rec = c.inspect()
    assert rec.verdict == "PASS" and c.last_result.program_number == 7 and c.last_result.signature_ok


def test_heartbeat_loss_faults_1001_and_recovers(bench):
    c = bench.client
    assert c.startup(7, bench.sig).ok
    c.wait_for("TriggerReady", True, 2.0)
    c.pause_heartbeat()
    ms = c.wait_for("PLCHeartbeatOK", False, 3.0)
    assert ms >= HB_TIMEOUT_S * 1000 * 0.5
    inp = c.read_inputs()
    assert inp["Fault"] and inp["FaultCode"] == 1001 and inp["OfflineReason"] == 6 and not inp["Online"]
    assert not inp["TriggerReady"] and (inp["NotReadyReasons"] >> m.NR_HEARTBEAT) & 1
    assert 1001 in [r["code"] for r in bench.rig.station.status()["not_ready_reasons"]]
    fr = c.fault_reset(hold_max_s=0.3)                                 # cause persists: the fault stays
    assert not fr["cleared"] and fr["fault_code"] == 1001
    c.resume_heartbeat()
    c.wait_for("PLCHeartbeatOK", True, 2.0)
    assert c.read_inputs()["Fault"]                                    # latched until FaultReset
    assert c.fault_reset()["cleared"]
    c.wait_for("TriggerReady", True, 2.0)
    assert c.inspect().verdict == "PASS"
    assert c.status()["max_echo_lag_counts"] <= 3


def test_test_mode_master_gets_test_results_only(tmp_path):
    b = Bench(tmp_path, mode="test")
    try:
        c = b.client
        assert c.startup(7, b.sig).ok
        inp, _ = c.wait_until(lambda i: i["TriggerReady"], 2.0, "TriggerReady")
        assert inp["Online"] and inp["OfflineReason"] == 0
        rec = c.inspect()
        res = c.last_result
        assert rec.accepted and res.total == "TEST" and res.is_test and not res.result_ok and res.result_ng
        assert not res.passed and rec.verdict == "REJECT" and res.echo_ok
    finally:
        b.close()


def test_other_owner_refuses_the_master_with_exception_04(bench):
    bench.engine.attach("virtual")
    with pytest.raises(PlcOwnedError):
        bench.client.go_online()
    bench.engine.detach("virtual")
    assert bench.client.go_online() >= 0 and bench.engine.owner == "modbus"


def test_trace_files(bench, tmp_path):
    c = bench.client
    assert c.startup(7, bench.sig).ok
    c.inspect(42)
    files = c.trace.save(tmp_path / "out", "t", title="Test trace")
    with open(files["csv"], encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert rows and set(rows[0]) == set(TagTrace.COLUMNS)
    trig = [r for r in rows if r["tag"] == "Trigger" and r["dir"] == "PLC->VIS"]
    assert trig and trig[0]["registers"] == "HR 0.1" and trig[0]["old"] == "0" and trig[0]["new"] == "1"
    echo = [r for r in rows if r["tag"] == "Res.PartSeqEcho" and r["new"] == "42"]
    assert echo and echo[0]["dir"] == "VIS->PLC"
    assert any(r["kind"] == "heartbeat" for r in rows)
    md = Path(files["md"]).read_text(encoding="utf-8")
    assert md.startswith("# Test trace") and "| t ms | dir | tag |" in md and "heartbeat counter ticks" in md


def test_page_view_names_the_modbus_master(bench):
    c = bench.client
    assert c.startup(7, bench.sig).ok
    info = _master_info(SimpleNamespace(modbus=bench.mirror, interface=bench.engine))
    port = c._mb.socket.getsockname()[1] if getattr(c._mb, "socket", None) else None
    assert info["peers"] and all(p.startswith("127.0.0.1:") for p in info["peers"])
    if port:
        assert f"127.0.0.1:{port}" in info["peers"]
    assert info["writes"] > 0 and info["last_write_age_ms"] is not None and info["last_write_age_ms"] < 1000
    diag = bench.engine.diagnostics()
    raw = {"owner": "modbus", "plc_heartbeat_ok": True, "heartbeat_ages_ms": {"plc": 12.0, "vision": 3.0},
           "output": {"PLC_Heartbeat": 42}, "modbus": {"running": True, "host": "127.0.0.1", "port": 1512},
           "master_info": info, "fault_code": {"code": 1001, "text": "PLC heartbeat lost"},
           "virtual_plc": {"heartbeat": 7}, "owner_diag": diag["owner"]}
    v = plc_view(raw)
    assert v["master"]["kind"] == "Modbus TCP master" and v["master"]["heartbeat_counter"] == 42
    assert v["master"]["endpoint"] == "127.0.0.1:1512" and v["master"]["peers"] == info["peers"]
    assert v["fault"]["code"] == 1001 and "master_info" not in v
    assert plc_view({**raw, "owner": "virtual"})["master"]["heartbeat_counter"] == 7
    assert plc_view({})["master"]["owner"] is None
