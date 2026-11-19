"""External PLC test client: drives the vision app over Modbus TCP exactly like a line PLC, and records tag traces.

    python -m clcvision.plc.testclient [startup|handshake|changeover|heartbeat-loss|soak|hold|all ...] --out <folder>
        [--host 127.0.0.1] [--port 1502] [--http http://127.0.0.1:8780 | --no-http] [--program 1]
        [--signature auto|16#36C2779A] [--alt-program N] [--cycles 10] [--soak-cycles 200] [--hold-s 30]

Why: plc/client.py is the PLC side of the lane 10 handshake; this runs the acceptance scenarios with it over the
real wire and writes evidence a controls engineer can read: <scenario>.trace.csv / .trace.md (every tag change in
both directions with time and decoded meaning) plus summary.json / summary.md (checks, latency p50/p95/max).

Ownership: the app refuses Modbus writes with exception 04 while its internal virtual PLC owns the output image, so
the test client first stops it over HTTP (POST /api/plc/virtual {"action": "stop"} as a technician). The first
accepted write then makes "modbus" the owner and starts heartbeat supervision. Exit code 0 = every check passed.
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from ..model.program import format_signature
from . import map as m
from .client import IN_TO_PLC, OUT_TO_VIS, CycleRecord, ModbusPlcClient, PlcClientError, TagTrace, describe

SCENARIOS = ("handshake", "changeover", "heartbeat-loss", "soak", "hold")
DEFAULT_SCENARIOS = ("handshake", "changeover", "heartbeat-loss", "soak")
TITLES = {
    "startup": "Start-up (4.1.5 A): take the output assembly, heartbeat, program select + signature check, arm",
    "handshake": "Handshake (4.1.5 B/C): trigger with PartSeq, result, verify, acknowledge",
    "changeover": "Changeover (4.1.5 D): missing program, program switch, wrong signature (3003) and recovery",
    "heartbeat-loss": "Heartbeat loss (4.1.3): PLC heartbeat stops, device faults 1001, recovery",
    "soak": "Soak: repeated cycles, latency statistics, lost / duplicated results by PartSeq echo",
    "hold": "Hold: master stays connected (heartbeat running) for screenshots",
}
SIM_USER = "PLC-SIM"
WRONG_SIGNATURE_XOR = 0x0BADF00D
TEST_MODES = ("test", "simulation", "setup", "trial")     # station modes whose results are always TEST (older names too)


class AppHttp:
    """Minimal JSON client for the app's web API (stdlib only), authenticated with the user cookie."""

    def __init__(self, base: str, user: str = SIM_USER, role: str = "technician", timeout_s: float = 5.0) -> None:
        self.base = base.rstrip("/")
        self.cookie = "clcv_user=" + urllib.parse.quote(f"{user}|{role}", safe="")
        self.timeout_s = timeout_s
        self.errors: list[str] = []

    def _req(self, method: str, path: str, body: Any = None) -> Any:
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, method=method, headers={
            "Cookie": self.cookie, "Content-Type": "application/json", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                return json.loads(resp.read().decode("utf-8") or "null")
        except urllib.error.HTTPError as exc:
            self.errors.append(f"{method} {path}: HTTP {exc.code} {exc.read().decode('utf-8', 'replace')[:300]}")
        except (urllib.error.URLError, OSError, ValueError) as exc:
            self.errors.append(f"{method} {path}: {exc}")
        return None

    def get(self, path: str) -> Any:
        return self._req("GET", path)

    def post(self, path: str, body: Any) -> Any:
        return self._req("POST", path, body)


def stats(values: list[float]) -> dict[str, Any]:
    """n, min, p50, p95 (nearest rank), max, mean of a list of milliseconds."""
    v = sorted(float(x) for x in values)
    if not v:
        return {"n": 0}

    def pct(p: float) -> float:
        return v[min(len(v), max(1, math.ceil(p / 100.0 * len(v)))) - 1]
    return {"n": len(v), "min": round(v[0], 2), "p50": round(pct(50), 2), "p95": round(pct(95), 2),
            "max": round(v[-1], 2), "mean": round(statistics.fmean(v), 2)}


def cycle_stats(recs: list[CycleRecord]) -> dict[str, Any]:
    acc = [r for r in recs if r.accepted and r.inspection_id]
    return {"trigger_ack_ms": stats([r.trigger_ack_ms for r in recs]),
            "trigger_result_ms": stats([r.trigger_result_ms for r in acc]),
            "ack_drop_ms": stats([r.ack_drop_ms for r in acc]),
            "cycle_ms": stats([r.cycle_ms for r in acc]),
            "device_cycle_ms": stats([float(r.device_cycle_ms) for r in acc]),
            "ready_wait_ms": stats([r.ready_wait_ms for r in recs])}


def fault_code(value: Any) -> int:
    """/api/plc gives fault_code as {"code": 1001, "text": ...} (plc_view) or a plain number."""
    if isinstance(value, dict):
        value = value.get("code")
    return int(value or 0)


def parse_signature(text: str | None) -> int | None:
    """'auto' / '' -> None; '16#36C2779A', '0x36C2779A' or decimal -> signed DINT."""
    if text is None or str(text).strip().lower() in ("", "auto"):
        return None
    t = str(text).strip().upper().replace("_", "")
    if t.startswith("16#"):
        return m.to_int32(int(t[3:], 16))
    return m.to_int32(int(t, 0) if t.startswith("0X") else int(t))


class Scenario:
    """One scenario: its own tag trace, checks, data; saved as <name>.trace.csv/.md."""

    def __init__(self, run: Run, name: str) -> None:
        self.run, self.name, self.title = run, name, TITLES.get(name, name)
        self.checks: list[dict[str, Any]] = []
        self.data: dict[str, Any] = {}
        self.t0 = time.perf_counter()
        client = run.client
        if client.connected:
            client.read_inputs(full=True)            # flush pending changes into the previous trace
        self.trace = TagTrace(name=self.title)
        client.trace = self.trace
        self.trace.note(f"scenario {name}: {self.title}")
        if client.connected:                         # baseline: what both assemblies hold at the start
            for f in m.IN_FIELDS:
                v = client.inputs[f.name]
                if v and not (isinstance(v, list) and not any(v)):
                    self.trace.change(IN_TO_PLC, f.name, None, v, note="state at scenario start", kind="initial")
            for f in m.OUT_FIELDS:
                v = client.outputs()[f.name]
                if v and not (isinstance(v, list) and not any(v)):
                    self.trace.change(OUT_TO_VIS, f.name, None, v, note="state at scenario start", kind="initial")
        print(f"\n== {name}: {self.title}", flush=True)

    def step(self, text: str) -> None:
        self.trace.note(text)
        print(f"  - {text}", flush=True)

    def check(self, name: str, ok: Any, detail: str = "") -> bool:
        ok = bool(ok)
        self.checks.append({"check": name, "ok": ok, "detail": detail})
        self.trace.note(f"CHECK {'PASS' if ok else 'FAIL'}: {name}" + (f" ({detail})" if detail else ""),
                        kind="check", tag="PASS" if ok else "FAIL")
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" - {detail}" if detail else ""), flush=True)
        return ok

    def finish(self, error: str | None) -> dict[str, Any]:
        if error:
            self.check("scenario ran to the end without an exception", False, error)
        files = self.trace.save(self.run.out, self.name, title=self.title)
        heartbeat_rows = sum(1 for e in self.trace.events if e.kind == "heartbeat")
        return {"name": self.name, "title": self.title, "ok": bool(self.checks) and all(c["ok"] for c in self.checks),
                "duration_s": round(time.perf_counter() - self.t0, 2), "checks": self.checks, **self.data,
                "trace": {**files, "events": len(self.trace.events), "heartbeat_ticks": heartbeat_rows}}


class Run:
    """One test-client run: preflight over HTTP, Modbus connection, scenarios, summary files."""

    def __init__(self, args: argparse.Namespace, client: ModbusPlcClient | None = None,
                 http: AppHttp | None = None) -> None:
        self.args = args
        self.out = Path(args.out)
        self.http = http if http is not None else (None if args.no_http else AppHttp(args.http))
        self.client = client or ModbusPlcClient(args.host, args.port, hb_period_s=args.hb_ms / 1000.0,
                                                poll_s=args.poll_ms / 1000.0, clock=time.perf_counter,
                                                result_timeout_s=args.result_timeout_s)
        self.program = int(args.program)
        self.signature = parse_signature(args.signature)
        self.alt_program: int | None = args.alt_program
        self.signatures: dict[int, int] = {}
        self.mode = ""
        self.app: dict[str, Any] = {}

    # ------------------------------------------------------------------ HTTP helpers
    def plc_api(self) -> dict[str, Any]:
        return (self.http.get("/api/plc") if self.http else None) or {}

    def station_api(self) -> dict[str, Any]:
        return (self.http.get("/api/station/status") if self.http else None) or {}

    def stored_results(self) -> int | None:
        st = self.station_api()
        if not st:
            return None
        return int((st.get("counters") or {}).get("total", 0)) + int((st.get("test_counters") or {}).get("total", 0))

    def preflight(self) -> None:
        """Stop the internal virtual PLC (it would own the output image), learn mode, programs and signatures."""
        if not self.http:
            self.app = {"http": None}
            return
        plc = self.plc_api()
        virtual = plc.get("virtual_plc") or {}
        self.app = {"http": self.http.base, "owner_before": plc.get("owner"),
                    "virtual_running_before": bool(virtual.get("running")), "modbus": plc.get("modbus")}
        if virtual.get("running") or plc.get("owner") == "virtual":
            self.app["virtual_stop"] = self.http.post("/api/plc/virtual", {"action": "stop", "params": {}}) is not None
            self.app["owner_after_stop"] = self.plc_api().get("owner")
        st = self.station_api()
        self.mode = str(st.get("mode", ""))
        self.app["station"] = {k: st.get(k) for k in ("station_id", "mode", "state", "ready", "active_program")}
        items = ((self.http.get("/api/programs") or {}).get("items")) or []
        self.app["programs"] = [{k: p.get(k) for k in ("number", "revision", "state", "signature_hex", "active")}
                                for p in items]
        for p in items:
            if p.get("active") and p.get("signature") is not None:
                self.signatures[int(p["number"])] = m.to_int32(int(p["signature"]))
        if self.signature is None:
            self.signature = self.signatures.get(self.program)
        if self.alt_program is None:
            others = sorted(n for n in self.signatures if n != self.program)
            self.alt_program = others[0] if others else None

    # ------------------------------------------------------------------ execution
    def execute(self, names: list[str]) -> dict[str, Any]:
        started = datetime.now()
        summary: dict[str, Any] = {"tool": "clcvision.plc.testclient", "interface_version": "16#0100",
                                   "started": started.isoformat(timespec="seconds"),
                                   "target": {"modbus": f"{self.client.host}:{self.client.port}",
                                              "http": self.http.base if self.http else None},
                                   "scenarios": {}}
        self.out.mkdir(parents=True, exist_ok=True)
        self.preflight()
        summary["app"] = self.app
        results: dict[str, Any] = summary["scenarios"]
        try:
            self.client.connect()
        except PlcClientError as exc:
            summary["error"] = f"connect: {exc}"
            names = []
        try:
            for name in (["startup"] + [n for n in names if n != "startup"]) if names else []:
                sc = Scenario(self, name)
                error = None
                try:
                    FUNCS[name](self, sc)
                except PlcClientError as exc:
                    error = f"{type(exc).__name__} (code {exc.code}): {exc}"
                except Exception as exc:  # noqa: BLE001 - the summary must still be written
                    error = f"{type(exc).__name__}: {exc}"
                results[name] = sc.finish(error)
                if name == "startup" and not results[name]["ok"]:
                    break                              # nothing else can run without a verified program
        finally:
            if self.client.connected:
                try:
                    self.client.inhibit("end of run: TriggerEnable off")
                except PlcClientError:
                    pass
            summary["client"] = self.client.status()
            self.client.close()
        plc = self.plc_api()
        if plc:
            summary["app_after"] = {"owner": plc.get("owner"), "plc_heartbeat_ok": plc.get("plc_heartbeat_ok"),
                                    "fault_code": fault_code(plc.get("fault_code")), "master": plc.get("master"),
                                    "connection": plc.get("connection")}
        summary["http_errors"] = self.http.errors[-20:] if self.http else []
        summary["finished"] = datetime.now().isoformat(timespec="seconds")
        summary["duration_s"] = round((datetime.now() - started).total_seconds(), 1)
        summary["ok"] = bool(results) and all(r["ok"] for r in results.values()) and "error" not in summary
        (self.out / "summary.json").write_text(json.dumps(summary, indent=2, default=str), encoding="utf-8")
        (self.out / "summary.md").write_text(summary_markdown(summary), encoding="utf-8")
        return summary


# ---------------------------------------------------------------------------------------------- scenarios
def result_checks(sc: Scenario, recs: list[CycleRecord], results: list[Any]) -> None:
    """Checks every cycle scenario shares: ack timing, echo, unique increasing IDs, fail-closed result bits."""
    accepted = [r for r in recs if r.accepted]
    sc.check("every trigger accepted (AcqCount +1, no MissedTrigger)", len(accepted) == len(recs),
             f"{len(accepted)}/{len(recs)}")
    worst = max((r.trigger_ack_ms for r in recs), default=0.0)
    sc.check("TriggerAck within 200 ms", worst <= m.TRIGGER_ACK_TIMEOUT_S * 1000.0, f"max {worst:.1f} ms")
    sc.check("every result echoes its PartSeq (Res.PartSeqEcho, LatchedPartSeq)",
             all(r.echo_ok for r in accepted) and bool(accepted), f"{sum(r.echo_ok for r in accepted)} echoes OK")
    ids = [r.inspection_id for r in accepted]
    sc.check("InspectionID unique and increasing", all(b > a for a, b in zip(ids, ids[1:])),
             f"{ids[0]}..{ids[-1]}" if ids else "none")
    sc.check("exactly one of ResultOK / ResultNG per result", all(res.result_ok != res.result_ng for res in results))
    sc.check("fail closed: ResultOK only with TotalStatusCode 1 and not a test result",
             all((not res.result_ok) or (res.total_code == 1 and not res.is_test) for res in results))
    if sc.run.mode in TEST_MODES:
        sc.check(f"{sc.run.mode} mode: every result is TEST (code 6, ResultIsTest 1) and the AOI rejects it",
                 all(res.total_code == 6 and res.is_test and not res.passed for res in results),
                 ", ".join(sorted({f"{res.total_code} {res.total}" for res in results})))
    else:
        sc.check("PASS exactly when TotalStatusCode is 1 (OK)",
                 all(res.passed == (res.total_code == 1) for res in results))
    worst_drop = max((r.ack_drop_ms for r in accepted), default=0.0)
    sc.check("ResultValid dropped after every ResultAck", all(r.ack_drop_ms > 0 for r in accepted),
             f"max {worst_drop:.1f} ms")


def one_cycle(sc: Scenario, what: str, *, program: int | None = None) -> None:
    c = sc.run.client
    rec = c.inspect()
    res = c.last_result if rec.accepted else None
    ok = rec.accepted and res is not None and rec.echo_ok and res.signature_ok is True and (
        program is None or res.program_number == program)
    detail = (f"part {rec.part_seq} -> inspection {rec.inspection_id}, code {rec.total_code}, program "
              f"{res.program_number if res else '?'}") if rec.accepted else "trigger refused"
    sc.check(what, ok, detail)


def run_startup(run: Run, sc: Scenario) -> None:
    c = run.client
    inp = c.inputs
    sc.step(f"device before: Online {int(inp['Online'])}, {describe('NotReadyReasons', inp['NotReadyReasons'])}; "
            f"web owner before: {run.app.get('owner_before')!r}")
    ms = c.go_online()
    sc.check("first write accepted: this master owns the output assembly", True)
    sc.check("PLCHeartbeatOK after the first heartbeat changes", True, f"{ms:.0f} ms")
    inp = c.read_inputs(full=True)
    sc.check("InterfaceVersion 16#0100", inp["InterfaceVersion"] == m.INTERFACE_VERSION,
             describe("InterfaceVersion", inp["InterfaceVersion"]))
    if inp["Fault"] or inp["Warning"] or inp["MissedTrigger"]:
        fr = c.fault_reset()
        sc.check("stale faults / latches from before cleared by FaultReset", fr["cleared"],
                 f"FaultCode {fr['fault_code']}, held {fr['held_ms']} ms")
    sel = c.select_program(run.program, run.signature)
    how = "approved signature from the program list" if run.signature is not None else "teach-in"
    sc.check(f"program {run.program} loaded, number and signature verified ({how})", sel.ok, sel.detail)
    sc.data["selection"] = sel.to_dict()
    if sel.ok:
        _, ms = c.wait_until(lambda i: i["TriggerReady"], 5.0, "TriggerReady")
        sc.check("TriggerReady after TriggerEnable", True, f"{ms:.0f} ms")
    plc = run.plc_api()
    if plc:
        master = plc.get("master") or {}
        sc.data["app_master"] = master or {"owner": plc.get("owner"), "connection": plc.get("connection")}
        sc.check("web API reports owner 'modbus'", plc.get("owner") == "modbus", f"owner {plc.get('owner')!r}")


def run_handshake(run: Run, sc: Scenario) -> None:
    c = run.client
    n = int(run.args.cycles)
    sc.step(f"{n} cycles: TriggerReady -> PartSeq -> Trigger -> TriggerAck -> drop Trigger -> ResultValid -> "
            "verify -> ResultAck -> ResultValid drops -> drop ResultAck")
    recs, results = [], []
    for _ in range(n):
        rec = c.inspect()
        recs.append(rec)
        if rec.accepted and c.last_result is not None:
            results.append(c.last_result)
    result_checks(sc, recs, results)
    sc.data["stats"] = cycle_stats(recs)
    sc.data["cycles"] = [r.to_dict() for r in recs]
    sc.data["results"] = [r.to_dict() for r in results[:20]]


def run_changeover(run: Run, sc: Scenario) -> None:
    c = run.client
    main = run.program
    sig = c.approved.get(main, run.signature)
    missing = int(run.args.missing_program)
    sc.step(f"1. request program {missing}, which does not exist on the station")
    sel = c.select_program(missing, None, arm=False)
    sc.check(f"program {missing}: ProgramLoadFailed with device fault 3001", not sel.ok and sel.fault == 3001
             and sel.fault_source == "device", sel.detail)
    fr = c.fault_reset()
    sc.check("FaultReset clears 3001", fr["cleared"], f"held {fr['held_ms']} ms")
    alt = run.alt_program
    if alt is not None and alt != main:
        sc.step(f"2. changeover to program {alt}")
        sel = c.select_program(alt, run.signatures.get(alt))
        sc.check(f"program {alt} loaded; number and signature echoed and verified", sel.ok, sel.detail)
        if sel.ok:
            one_cycle(sc, f"a cycle on program {alt}: result carries program {alt} and its signature", program=alt)
    else:
        sc.step("2. skipped: no second approved program on the station (pass --alt-program N)")
    wrong = m.to_int32((sig or 0) ^ WRONG_SIGNATURE_XOR)
    sc.step(f"3. changeover to program {main} with a WRONG expected signature {format_signature(wrong)}")
    sel = c.select_program(main, wrong)
    sc.check("PLC (AOI) raises fault 3003: echoed signature is not the approved one",
             not sel.ok and sel.fault == 3003 and sel.fault_source == "plc", sel.detail)
    sc.check("TriggerEnable stays off (triggers inhibited)", not c.outputs()["TriggerEnable"])
    inp = c.read_inputs(full=True)
    sc.check("device: TriggerReady 0 with NotReadyReasons 'TriggerEnable off'",
             not inp["TriggerReady"] and (inp["NotReadyReasons"] >> m.NR_TRIGGER_ENABLE) & 1,
             describe("NotReadyReasons", inp["NotReadyReasons"]))
    sc.step("3b. a rogue trigger while inhibited: must be refused (no image, no result)")
    acq = inp["AcqCount"]
    tr = c.trigger(wait_ready_s=None)
    inp = c.read_inputs(full=True)
    sc.check("refused: TriggerAck answered, MissedTrigger latched, AcqCount unchanged",
             tr.missed and not tr.accepted and inp["AcqCount"] == acq, f"TriggerAck after {tr.ack_ms:.1f} ms")
    sc.check("WarningCode 2101 (trigger while not ready)", inp["WarningCode"] == 2101,
             describe("WarningCode", inp["WarningCode"]))
    time.sleep(0.3)
    inp = c.read_inputs(full=True)
    sc.check("no result presented for the refused trigger", not inp["ResultValid"])
    fr = c.fault_reset()
    sc.check("FaultReset clears the AOI fault, the MissedTrigger latch and the warning",
             fr["cleared"] and not fr["missed_trigger"] and not fr["warning"] and c.aoi_fault is None)
    sc.step(f"4. recover: program {main} with the approved signature {format_signature(sig) if sig else '(teach-in)'}")
    sel = c.select_program(main, sig)
    sc.check("program verified, TriggerEnable back on", sel.ok and c.outputs()["TriggerEnable"], sel.detail)
    one_cycle(sc, "a cycle after recovery: accepted, echo, program and signature OK", program=main)


def run_heartbeat_loss(run: Run, sc: Scenario) -> None:
    c = run.client
    timeout_ms = float(run.args.hb_timeout_s) * 1000.0
    c.wait_until(lambda i: i["TriggerReady"], 5.0, "TriggerReady")
    sc.step("1. stop the PLC heartbeat (PLC logic frozen: connection open, outputs unchanged)")
    t_last = c.pause_heartbeat()
    inp, _ = c.wait_until(lambda i: not i["PLCHeartbeatOK"], timeout_ms / 1000.0 + 4.0, "PLCHeartbeatOK drop")
    detect = (time.perf_counter() - t_last) * 1000.0
    sc.data["loss_detected_ms"] = round(detect, 1)
    sc.check(f"device declares the heartbeat lost after its {timeout_ms:.0f} ms timeout",
             timeout_ms * 0.9 <= detect <= timeout_ms + 1000.0, f"{detect:.0f} ms after the last heartbeat write")
    inp = c.read_inputs(full=True)
    sc.check("Fault with FaultCode 1001 (PLC heartbeat lost)", inp["Fault"] and inp["FaultCode"] == 1001,
             describe("FaultCode", inp["FaultCode"]))
    sc.check("not ready: TriggerReady 0, Online 0, OfflineReason 6, NotReadyReasons 'PLC heartbeat lost'",
             not inp["TriggerReady"] and not inp["Online"] and inp["OfflineReason"] == 6
             and (inp["NotReadyReasons"] >> m.NR_HEARTBEAT) & 1, describe("NotReadyReasons", inp["NotReadyReasons"]))
    plc, st = run.plc_api(), run.station_api()
    if plc:
        reasons = [r.get("text") for r in st.get("not_ready_reasons") or [] if r.get("code") == 1001]
        sc.data["app_during_loss"] = {"plc_heartbeat_ok": plc.get("plc_heartbeat_ok"), "fault_code":
                                      fault_code(plc.get("fault_code")), "connection": plc.get("connection"),
                                      "master": plc.get("master"), "station_state": st.get("state"),
                                      "station_reasons": reasons}
        sc.check("the app shows it: /api/plc heartbeat not OK + fault 1001, station not ready 'PLC heartbeat lost'",
                 plc.get("plc_heartbeat_ok") is False and fault_code(plc.get("fault_code")) == 1001 and bool(reasons),
                 f"station {st.get('state')}: {reasons}")
    sc.step("2. FaultReset while the heartbeat is still stopped (cause persists)")
    fr = c.fault_reset()
    sc.check("fault stays active while the cause persists", not fr["cleared"] and fr["fault_code"] == 1001,
             f"FaultCode {fr['fault_code']} after {fr['held_ms']} ms")
    sc.step("3. resume the heartbeat")
    t_res = time.perf_counter()
    c.resume_heartbeat()
    inp, _ = c.wait_until(lambda i: i["PLCHeartbeatOK"], 3.0, "PLCHeartbeatOK")
    sc.data["heartbeat_ok_after_resume_ms"] = round((time.perf_counter() - t_res) * 1000.0, 1)
    sc.check("PLCHeartbeatOK returns", True, f"{sc.data['heartbeat_ok_after_resume_ms']:.0f} ms after resuming")
    sc.check("fault stays latched until FaultReset (no silent recovery)", inp["Fault"] and inp["FaultCode"] == 1001)
    fr = c.fault_reset()
    sc.check("FaultReset clears 1001", fr["cleared"], f"held {fr['held_ms']} ms")
    _, ms = c.wait_until(lambda i: i["TriggerReady"], 5.0, "TriggerReady")
    sc.data["ready_after_reset_ms"] = round(ms, 1)
    sc.check("TriggerReady again", True, f"{ms:.0f} ms after the reset")
    one_cycle(sc, "a cycle after recovery: accepted, echo and signature OK", program=run.program)
    plc = run.plc_api()
    if plc:
        sc.check("the app shows the PLC healthy again (/api/plc heartbeat OK, no fault)",
                 plc.get("plc_heartbeat_ok") is True and not fault_code(plc.get("fault_code")),
                 f"owner {plc.get('owner')!r}")


def run_soak(run: Run, sc: Scenario) -> None:
    c = run.client
    n = int(run.args.soak_cycles)
    before = run.stored_results()
    sc.step(f"{n} cycles back to back")
    recs, results, lost, errors = [], [], [], []
    echoes: dict[int, int] = {}
    ids: dict[int, int] = {}
    t0 = time.perf_counter()
    for k in range(n):
        try:
            rec = c.inspect()
        except PlcClientError as exc:
            lost.append({"part_seq": c.outputs()["PartSeq"], "error": str(exc), "code": exc.code})
            recover(c)
            continue
        recs.append(rec)
        if rec.accepted and c.last_result is not None:
            res = c.last_result
            results.append(res)
            echoes[res.part_seq_echo] = echoes.get(res.part_seq_echo, 0) + 1
            ids[res.inspection_id] = ids.get(res.inspection_id, 0) + 1
            errors += res.errors
        if (k + 1) % 25 == 0 or k + 1 == n:
            print(f"    {k + 1}/{n} cycles, {len(lost)} lost, last cycle {rec.cycle_ms:.0f} ms", flush=True)
    elapsed = time.perf_counter() - t0
    after = run.stored_results()
    dup_echo = sorted(e for e, k in echoes.items() if k > 1)
    dup_ids = sorted(i for i, k in ids.items() if k > 1)
    sent = {r.part_seq for r in recs if r.accepted}
    missing = sorted(sent - set(echoes))
    sc.data.update(cycles=n, completed=len(results), lost=lost, duplicated_echo=dup_echo, duplicated_ids=dup_ids,
                   missing_echo=missing, elapsed_s=round(elapsed, 1),
                   cycles_per_min=round(len(results) / elapsed * 60.0, 1) if elapsed else 0.0,
                   stats=cycle_stats(recs), totals={str(code): sum(1 for r in results if r.total_code == code)
                                                    for code in sorted({r.total_code for r in results})},
                   station_results_delta=None if before is None or after is None else after - before)
    sc.check("zero lost results (every accepted part got its result)", not lost and not missing,
             f"{len(results)}/{n} results")
    sc.check("zero duplicated results (PartSeq echo and InspectionID unique)", not dup_echo and not dup_ids)
    sc.check("zero PLC-side errors (echo / signature / timing)", not errors, str(sorted(set(errors))))
    result_checks(sc, recs, results)
    if sc.data["station_results_delta"] is not None:
        sc.check("the station stored exactly one result per cycle", sc.data["station_results_delta"] == len(results),
                 f"+{sc.data['station_results_delta']} results in the station counters")


def recover(c: ModbusPlcClient) -> None:
    """After a lost cycle: acknowledge a late result, reset faults, re-arm (what the AOI does after a reject)."""
    try:
        inp = c.read_inputs(full=True)
        if inp["ResultValid"]:
            c.ack()
        if inp["Fault"] or inp["Warning"] or inp["MissedTrigger"] or c.aoi_fault:
            c.fault_reset()
        if c.program is not None and not c.outputs()["TriggerEnable"]:
            c.arm()
    except PlcClientError:
        pass


def run_hold(run: Run, sc: Scenario) -> None:
    c = run.client
    secs, every = float(run.args.hold_s), float(run.args.hold_cycle_s)
    sc.step(f"holding the connection {secs:g} s, heartbeat running" + (f", a cycle every {every:g} s" if every else ""))
    end = time.perf_counter() + secs
    nxt = time.perf_counter()
    cycles = 0
    while time.perf_counter() < end:
        if every and time.perf_counter() >= nxt:
            c.inspect()
            cycles += 1
            nxt += every
        else:
            c.read_inputs(full=True)
            time.sleep(0.2)
    inp = c.read_inputs(full=True)
    sc.data["hold_cycles"] = cycles
    sc.check("heartbeat supervised the whole time (PLCHeartbeatOK, no fault)", inp["PLCHeartbeatOK"]
             and not inp["Fault"], f"{cycles} cycles while holding")


FUNCS: dict[str, Callable[[Run, Scenario], None]] = {
    "startup": run_startup, "handshake": run_handshake, "changeover": run_changeover,
    "heartbeat-loss": run_heartbeat_loss, "soak": run_soak, "hold": run_hold}


# ---------------------------------------------------------------------------------------------- reporting
def _key(r: dict[str, Any]) -> str:
    s = r.get("stats") or {}
    lat = []
    for name, label in (("trigger_ack_ms", "trigger->ack"), ("trigger_result_ms", "trigger->result")):
        if (s.get(name) or {}).get("n"):
            lat.append(f"{label} p50 {s[name]['p50']:.1f} / p95 {s[name]['p95']:.1f} / max {s[name]['max']:.1f} ms")
    if r["name"] == "soak":
        lat.insert(0, f"{r.get('completed')}/{r.get('cycles')} results, {len(r.get('lost') or [])} lost, "
                      f"{len(r.get('duplicated_echo') or []) + len(r.get('duplicated_ids') or [])} duplicated, "
                      f"{r.get('cycles_per_min')} cycles/min")
    if r["name"] == "heartbeat-loss" and "loss_detected_ms" in r:
        lat.append(f"loss detected after {r['loss_detected_ms']:.0f} ms; heartbeat OK "
                   f"{r.get('heartbeat_ok_after_resume_ms', 0):.0f} ms after resume")
    if r["name"] == "startup" and r.get("selection"):
        lat.append(f"program {r['selection']['number']} {r['selection']['signature_hex']} load "
                   f"{r['selection']['load_ms']:.0f} ms")
    return "; ".join(lat)


def summary_markdown(s: dict[str, Any]) -> str:
    scen = s.get("scenarios") or {}
    n_checks = sum(len(r["checks"]) for r in scen.values())
    n_pass = sum(c["ok"] for r in scen.values() for c in r["checks"])
    st = (s.get("app") or {}).get("station") or {}
    ap = st.get("active_program") or {}
    lines = [f"# PLC over Modbus TCP - test-client run {s.get('started')}", "",
             f"- Target: Modbus TCP {s['target']['modbus']}, web API {s['target']['http'] or '(not used)'}",
             f"- Station: {st.get('station_id', '?')}, mode {st.get('mode', '?')}, program {ap.get('number', '?')} rev "
             f"{ap.get('revision', '?')} {ap.get('signature_hex', '')}",
             f"- Result: **{'ALL CHECKS PASSED' if s.get('ok') else 'FAILED'}** ({n_pass}/{n_checks} checks), "
             f"{s.get('duration_s')} s"]
    if s.get("error"):
        lines.append(f"- Error: {s['error']}")
    lines += ["", "| scenario | result | checks | key measurements | trace |", "|---|---|---:|---|---|"]
    for r in scen.values():
        lines.append(f"| {r['name']} | {'PASS' if r['ok'] else 'FAIL'} | {sum(c['ok'] for c in r['checks'])}/"
                     f"{len(r['checks'])} | {_key(r)} | {Path(r['trace']['md']).name}, "
                     f"{Path(r['trace']['csv']).name} ({r['trace']['events']} events) |")
    for r in scen.values():
        lines += ["", f"## {r['name']}: {r['title']}", ""]
        lines += [f"- [{'PASS' if c['ok'] else 'FAIL'}] {c['check']}" + (f" - {c['detail']}" if c['detail'] else "")
                  for c in r["checks"]]
        if r.get("stats"):
            lines += ["", "| latency (ms) | n | min | p50 | p95 | max | mean |", "|---|---:|---:|---:|---:|---:|---:|"]
            for k, v in r["stats"].items():
                if v.get("n"):
                    lines.append(f"| {k} | {v['n']} | {v['min']} | {v['p50']} | {v['p95']} | {v['max']} | {v['mean']} |")
    c = s.get("client") or {}
    lines += ["", "## Master (this test client)", "",
              f"- heartbeat period {c.get('hb_period_ms')} ms, {c.get('hb_writes')} heartbeat writes, {c.get('writes')} "
              f"writes, {c.get('polls')} polls; max HeartbeatEcho lag {c.get('max_echo_lag_counts')} counts; max "
              f"VisionHeartbeat gap {c.get('max_vision_heartbeat_gap_ms')} ms",
              "- t = poll / write-confirm time on the master: latency includes the Modbus round trips (about 1 ms "
              "on localhost) and the device scan."]
    return "\n".join(lines) + "\n"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m clcvision.plc.testclient", description=__doc__.split("\n\n")[0])
    p.add_argument("scenarios", nargs="*", default=[], help=f"{', '.join(SCENARIOS)}, all (default: "
                   f"{' '.join(DEFAULT_SCENARIOS)}); startup always runs first")
    p.add_argument("--out", required=True, help="folder for traces and the summary")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=1502)
    p.add_argument("--http", default="http://127.0.0.1:8780", help="app web address (owner check, evidence)")
    p.add_argument("--no-http", action="store_true", help="Modbus only; the virtual PLC must already be stopped")
    p.add_argument("--program", type=int, default=1)
    p.add_argument("--signature", default="auto", help="approved signature, e.g. 16#36C2779A; auto = program list")
    p.add_argument("--alt-program", type=int, default=None, help="second program for the changeover")
    p.add_argument("--missing-program", type=int, default=999)
    p.add_argument("--cycles", type=int, default=10)
    p.add_argument("--soak-cycles", type=int, default=200)
    p.add_argument("--hold-s", type=float, default=30.0)
    p.add_argument("--hold-cycle-s", type=float, default=0.0)
    p.add_argument("--hb-ms", type=float, default=100.0)
    p.add_argument("--hb-timeout-s", type=float, default=m.HEARTBEAT_TIMEOUT_S, help="the device's timeout")
    p.add_argument("--poll-ms", type=float, default=2.0)
    p.add_argument("--result-timeout-s", type=float, default=5.0)
    args = p.parse_args(argv)
    names: list[str] = []
    for name in args.scenarios or list(DEFAULT_SCENARIOS):
        for n in (DEFAULT_SCENARIOS if name == "all" else (name,)):
            if n not in SCENARIOS and n != "startup":
                p.error(f"unknown scenario {n!r}; choose from {', '.join(SCENARIOS)}, all")
            if n not in names:
                names.append(n)
    args.scenarios = names
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    summary = Run(args).execute(args.scenarios)
    print(f"\n{'ALL CHECKS PASSED' if summary['ok'] else 'FAILED'}: summary in {Path(args.out) / 'summary.md'}")
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
