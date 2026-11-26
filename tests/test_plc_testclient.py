"""Lane P: the PLC test client (plc/testclient.py) runs every scenario in-process over real Modbus TCP and writes its evidence;
the generated Modbus register map; the PLC page's master block, register-map downloads and action aliases."""
from __future__ import annotations

import csv
import io
import json
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from clcvision.plc import export
from clcvision.plc import testclient as sim
from clcvision.runtime.services import ServiceError
from clcvision.web.app import create_app
from clcvision.web.fakes import build_fake_context
from tests.test_plc_client import HB_TIMEOUT_S, Bench
from tests.test_runtime_fakes import make_program


def test_parse_args_and_helpers():
    a = sim.parse_args(["all", "hold", "--out", "x"])
    assert a.scenarios == ["handshake", "changeover", "heartbeat-loss", "soak", "hold"] and a.port == 1502
    assert sim.parse_args(["--out", "x"]).scenarios == list(sim.DEFAULT_SCENARIOS)
    with pytest.raises(SystemExit):
        sim.parse_args(["nonsense", "--out", "x"])
    assert sim.parse_signature("16#36C2779A") == 0x36C2779A and sim.parse_signature("auto") is None
    assert sim.parse_signature("0xFFFFFFFF") == -1 and sim.parse_signature("12345") == 12345
    s = sim.stats([5.0, 1.0, 2.0, 3.0, 4.0])
    assert (s["n"], s["min"], s["p50"], s["p95"], s["max"]) == (5, 1.0, 3.0, 5.0, 5.0)
    assert sim.stats([]) == {"n": 0}
    assert sim.fault_code({"code": 1001, "text": "x"}) == 1001 and sim.fault_code(None) == 0


def test_test_client_runs_every_scenario_in_process(tmp_path):
    b = Bench(tmp_path / "rig", connect=False)
    try:
        b.rig.activate(make_program(8))
        out = tmp_path / "trace"
        args = sim.parse_args(["handshake", "changeover", "heartbeat-loss", "soak", "--out", str(out), "--no-http",
                               "--port", str(b.mirror.port), "--program", "7", "--signature", str(b.sig),
                               "--alt-program", "8", "--cycles", "3", "--soak-cycles", "8", "--hb-ms", "50",
                               "--hb-timeout-s", str(HB_TIMEOUT_S), "--poll-ms", "1"])
        summary = sim.Run(args).execute(args.scenarios)
    finally:
        b.close()
    failed = [(n, c) for n, r in summary["scenarios"].items() for c in r["checks"] if not c["ok"]]
    assert summary["ok"], json.dumps(failed, indent=1)
    assert list(summary["scenarios"]) == ["startup", "handshake", "changeover", "heartbeat-loss", "soak"]
    soak = summary["scenarios"]["soak"]
    assert soak["completed"] == 8 and not soak["lost"] and not soak["duplicated_echo"] and not soak["duplicated_ids"]
    assert soak["stats"]["trigger_ack_ms"]["n"] == 8 and soak["stats"]["trigger_result_ms"]["p95"] > 0
    assert summary["scenarios"]["heartbeat-loss"]["loss_detected_ms"] >= HB_TIMEOUT_S * 1000 * 0.9
    names = {p.name for p in out.iterdir()}
    for scenario in summary["scenarios"]:
        assert {f"{scenario}.trace.csv", f"{scenario}.trace.md"} <= names
    assert {"summary.json", "summary.md"} <= names
    assert json.loads((out / "summary.json").read_text(encoding="utf-8"))["ok"] is True
    md = (out / "summary.md").read_text(encoding="utf-8")
    assert "ALL CHECKS PASSED" in md and "| soak | PASS |" in md
    trace = (out / "changeover.trace.md").read_text(encoding="utf-8")
    assert "AOI fault 3003" in trace and "ProgramLoadFailed" in trace


def test_register_map_rows():
    rows = export.modbus_register_map()
    by = {}
    for r in rows:
        by.setdefault(r["Tag"], []).append(r)
    trig = by["Trigger"][0]
    assert (trig["Register"], trig["Address_1based"], trig["Word"], trig["RegisterBit"], trig["Access"]) == \
        (0, 40001, "low", 1, "R/W")
    hb = by["PLCHeartbeatOK"][0]
    assert (hb["Register"], hb["Word"], hb["RegisterBit"], hb["DINTBit"], hb["MirrorHolding"], hb["Access"]) == \
        (1, "high", 11, 27, 1001, "R")
    assert [(r["Register"], r["Word"]) for r in by["Res.TotalStatusCode"]] == [(46, "low"), (47, "high")]
    assert [(r["Register"], r["Word"]) for r in by["PLC_Heartbeat"]] == [(2, "low"), (3, "high")]
    assert "Res.CodeText[0..3]" in by and "Res.CheckValue[15]" in by
    assert "bit 10 PLC heartbeat lost" in by["NotReadyReasons"][0]["Values"]
    out_regs = sorted({r["Register"] for r in rows if r["Table"] == "Holding"})
    assert out_regs == [0] + list(range(2, 64))          # register 1 = DINT 0 bits 16-31: no output bits defined
    files = export.register_map_files()
    assert set(files) == {"modbus_register_map.csv", "modbus_register_map.md"}
    assert "LOW word first" in files["modbus_register_map.md"]
    assert set(export.export_all()) == {"UDT_CLCVision_Out.L5X", "UDT_CLCVision_In.L5X", "tags.csv", "modbus_map.csv"}


@pytest.fixture()
def web():
    ctx = build_fake_context()
    return ctx, TestClient(create_app(ctx, version="test"))


def test_plc_page_master_block_and_register_map_download(web):
    ctx, client = web
    s = client.get("/api/plc").json()
    master = s["master"]
    assert master["owner"] and {"kind", "peers", "heartbeat_counter", "last_write_age_ms", "writes"} <= set(master)
    files = {f["filename"]: f["bytes"] for f in client.get("/api/plc/export").json()["files"]}
    assert {"modbus_register_map.csv", "modbus_register_map.md"} <= set(files)
    r = client.get("/api/plc/export/modbus_register_map.csv")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    assert len(r.content) == files["modbus_register_map.csv"]
    rows = list(csv.DictReader(io.StringIO(r.text)))
    trig = next(x for x in rows if x["Tag"] == "Trigger")
    assert (trig["Register"], trig["RegisterBit"], trig["Word"], trig["Access"]) == ("0", "1", "low", "R/W")
    md = client.get("/api/plc/export/modbus_register_map.md")
    assert md.status_code == 200 and md.headers["content-type"].startswith("text/markdown")
    assert client.get("/api/plc/export/..%5Cmodbus_register_map.md").status_code == 404


def test_virtual_action_alias_reaches_the_runtime_name(web):
    ctx, client = web
    calls = []

    def virtual_plc(action, **kw):
        calls.append((action, kw.get("number")))
        if action not in ("load", "challenge"):                         # the runtime's names only
            raise ServiceError("unknown-action", f"Unknown virtual PLC action '{action}'.", "")
        return {"ok": True}
    ctx.plc.virtual_plc = virtual_plc
    client.cookies.set("clcv_user", quote("t|technician", safe=""))
    assert client.post("/api/plc/virtual", json={"action": "load_program", "params": {"number": 3}}).status_code == 200
    assert calls == [("load_program", 3), ("load", 3)]
    r = client.post("/api/plc/virtual", json={"action": "nope_action"})
    assert r.status_code == 422 and calls[-1] == ("nope_action", None) and len(calls) == 3      # no alias, no retry
