"""Virtual PLC: an in-process CompactLogix running the AOI_CLCVision handshake against the InterfaceEngine.

Why: the line PLC is not available at night, on a laptop or in CI, but the handshake must still be exercised end to
end (lane 10 section 2.6.5 "safe simulate modes"). The virtual PLC owns the output assembly like a real scanner
would (owner "virtual"), runs the PLC side of section 4.1.5 (heartbeat, program select with signature check, trigger
with part number, result verification and ack, fault reset, challenge mode, inhibit) and writes every AOI decision
to the shared timeline so the diagnostics page shows both sides of the conversation.

AOI checks (what the real AOI does, QA 13 section 3.5): TriggerAck within 200 ms (else 1204); after a load, the
echoed ActiveProgramNumber and ActiveProgramSignature must match the PLC's approved table (else 3003, triggers
inhibited); every result must echo the PartSeq of the trigger it belongs to (else 1202) and carry the approved
signature (else 3003). A signature the table does not know yet is learned once ("teach-in") and logged.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from ..model.program import format_signature
from ..runtime.challenge import part_number
from ..runtime.services import ServiceError
from . import map as m
from .interface import InterfaceEngine

OWNER = "virtual"


def _fault_words(code: Any) -> str:
    """The station's fault code in words ("" for none / unknown)."""
    try:
        n = int(code or 0)
    except (TypeError, ValueError):
        return ""
    if not n:
        return ""
    try:
        return f"{m.fault(n).text.rstrip('.')} (fault {n})"
    except Exception:  # noqa: BLE001 - an unknown code is shown as a number
        return f"fault {n}"


class VirtualPLC:
    """CompactLogix + AOI simulation. Drive it with start(threaded=True) or call scan() yourself (tests)."""

    def __init__(self, engine: InterfaceEngine, *, clock: Callable[[], float] = time.monotonic,
                 hb_period_s: float = 0.1, scan_period_s: float = 0.01, auto_ack: bool = True,
                 approved_signatures: dict[int, int] | None = None, ack_timeout_s: float = m.TRIGGER_ACK_TIMEOUT_S,
                 load_timeout_s: float = m.PROGRAM_LOAD_TIMEOUT_S) -> None:
        self._engine = engine
        self._mono = clock
        self._hb_period = float(hb_period_s)
        self._scan_period = float(scan_period_s)
        self._ack_timeout = float(ack_timeout_s)
        self._load_timeout = float(load_timeout_s)
        self._lock = threading.RLock()
        self._approved: dict[int, int] = dict(approved_signatures or {})
        self._v: dict[str, Any] = {}
        self._running = False
        self._hb_on = True
        self._hb, self._hb_t = 0, 0.0
        self._auto_ack = bool(auto_ack)
        self._inhibit = False
        self._aoi_fault: dict[str, Any] | None = None
        self._part_seq = 0
        self._pending: deque[int] = deque()
        self._trigger_t: float | None = None
        self._acq_before = 0
        self._load_t: float | None = None
        self._fr_t = 0.0
        self._fr_rearm = 0                 # scans until FaultReset is raised again (0 = idle)
        self._last_toggle: bool | None = None
        self._results: deque[dict[str, Any]] = deque(maxlen=20)
        # outcome of the last Load / Trigger in words, for the PLC test panel's message (QA3-B #17: failures showed
        # only in the trace): {"seq": n, "done": bool, "ok": bool, "text": str}
        self._last_load: dict[str, Any] = {"seq": 0, "done": True, "ok": True, "text": ""}
        self._last_trigger: dict[str, Any] = {"seq": 0, "done": True, "ok": True, "text": ""}
        self._last_cmd: dict[str, Any] | None = None
        self._pulses: dict[str, int] = {}
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._reset_outputs()

    # ------------------------------------------------------------------ lifecycle
    def _reset_outputs(self) -> None:
        self._v = {"TriggerEnable": True, "BufferResultsEnable": False,
                   "InterfaceVersionExpected": m.INTERFACE_VERSION, "PLC_Heartbeat": self._hb}

    @property
    def running(self) -> bool:
        return self._running

    def start(self, *, threaded: bool = True) -> None:
        """Take the output assembly (refused while another owner holds it) and start scanning."""
        with self._lock:
            if self._running:
                return
            try:
                self._engine.attach(OWNER)
            except PermissionError as exc:
                raise ServiceError("plc-owned", str(exc), "Disconnect the other PLC client first.") from exc
            self._running = True
            self._reset_outputs()
            self._write()
            self._event("RUN", "virtual PLC started")
        if threaded:
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="clcv-virtual-plc", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        with self._lock:
            if self._running:
                self._running = False
                self._engine.detach(OWNER)
                self._event("PROGRAM", "virtual PLC stopped (outputs to 0)")

    def _loop(self) -> None:
        while not self._stop.wait(self._scan_period):
            self.scan()

    # ------------------------------------------------------------------ helpers
    def _event(self, name: str, note: str = "", value: Any = None) -> None:
        self._engine.timeline.add("AOI", name, value, note)

    def _fault(self, code: int, note: str) -> None:
        self._aoi_fault = {"code": code, "text": m.fault(code).text, "note": note}
        self._event("AOI fault", note, code)

    def _write(self) -> None:
        values = dict(self._v)
        values["PLC_Heartbeat"] = self._hb
        values["TriggerEnable"] = bool(self._v.get("TriggerEnable")) and not self._inhibit and \
            self._aoi_fault is None
        self._engine.write_output(m.encode_output(values), owner=OWNER)

    def _require_running(self) -> None:
        if not self._running:
            raise ServiceError("virtual-plc-stopped", "The PLC test panel is stopped.",
                               "Press Start on the PLC test panel (PLC page) first.")

    # ------------------------------------------------------------------ one PLC scan
    def scan(self) -> None:
        with self._lock:
            if not self._running:
                return
            now = self._mono()
            if self._hb_on and now - self._hb_t >= self._hb_period:
                self._hb, self._hb_t = m.to_int32(self._hb + 1), now
            inp = m.decode_input(self._engine.read_input())
            self._scan_trigger(inp, now)
            self._scan_load(inp, now)
            self._scan_result(inp)
            if self._fr_rearm:              # a new reset while the old one was held: low for one scan, then high
                self._fr_rearm -= 1
                if self._fr_rearm == 0:
                    self._v["FaultReset"], self._fr_t = True, now
            elif self._v.get("FaultReset") and (not inp["Fault"] or now - self._fr_t > 1.0):
                self._v["FaultReset"] = False
            if self._v.get("CmdReq") and inp["CmdDone"]:
                self._last_cmd = {"code": self._v.get("CmdCode"), "result": inp["CmdResultCode"],
                                  "data": [inp["CmdData1"], inp["CmdData2"]]}
                self._event("command done", f"code {self._v.get('CmdCode')} -> result {inp['CmdResultCode']}")
                self._v["CmdReq"] = False
            for edge in list(self._pulses):
                self._pulses[edge] -= 1
                if self._pulses[edge] <= 0:
                    self._v[edge] = False
                    del self._pulses[edge]
            self._write()

    def _scan_trigger(self, inp: dict[str, Any], now: float) -> None:
        if not self._v.get("Trigger") or self._trigger_t is None:
            return
        if inp["TriggerAck"]:
            self._v["Trigger"] = False
            waited = round((now - self._trigger_t) * 1000.0, 1)
            if inp["AcqCount"] == self._acq_before:
                if self._pending:
                    self._pending.pop()
                self._event("trigger refused", f"MissedTrigger after {waited} ms: part {self._part_seq} rejected")
                why = _fault_words(inp.get("FaultCode"))
                self._outcome(self._last_trigger, False,
                              f"Part {self._part_seq} was not inspected: the station refused the trigger"
                              + (f" ({why})" if why else " (is it ready, with a program loaded?)") + ".")
            else:
                self._event("trigger acknowledged", f"TriggerAck after {waited} ms", self._part_seq)
                self._outcome(self._last_trigger, True, f"Part {self._part_seq} triggered: the station took the "
                                                        f"picture after {waited:g} ms.")
            self._trigger_t = None
        elif now - self._trigger_t > self._ack_timeout:
            self._v["Trigger"] = False
            self._trigger_t = None
            if self._pending:
                self._pending.pop()
            self._fault(1204, "TriggerAck not received within 200 ms: part rejected")
            self._outcome(self._last_trigger, False, f"Part {self._part_seq} was not inspected: the station did not "
                                                     "acknowledge the trigger within 200 ms (fault 1204). Press "
                                                     "Fault reset, then trigger again.")

    def _scan_load(self, inp: dict[str, Any], now: float) -> None:
        if not self._v.get("ProgramLoadReq") or self._load_t is None:
            return
        number = int(self._v.get("ProgramNumberReq", 0))
        if inp["ProgramLoadDone"]:
            self._v["ProgramLoadReq"] = False
            self._load_t = None
            echo_n, echo_sig = inp["ActiveProgramNumber"], inp["ActiveProgramSignature"]
            approved = self._approved.get(number)
            no = f"No.{number:03d}"
            if echo_n != number:
                self._fault(3001, f"requested program {number}, device reports {echo_n}")
                self._outcome(self._last_load, False, f"{no} was not loaded: the station reports No.{echo_n:03d} "
                                                      "(fault 3001).")
            elif approved is None:
                self._approved[number] = echo_sig
                self._event("signature learned", f"program {number}: {format_signature(echo_sig)} (teach-in)")
                self._outcome(self._last_load, True, f"{no} rev {inp['ActiveProgramRevision']} loaded.")
            elif approved != echo_sig:
                self._fault(3003, f"program {number}: echo {format_signature(echo_sig)} != approved "
                                  f"{format_signature(approved)}; triggers inhibited")
                self._outcome(self._last_load, False, f"{no} loaded, but its signature is not the approved one "
                                                      "(fault 3003): triggers are inhibited.")
            else:
                self._event("program verified", f"program {number} rev {inp['ActiveProgramRevision']} "
                                                f"{format_signature(echo_sig)}")
                self._outcome(self._last_load, True, f"{no} rev {inp['ActiveProgramRevision']} loaded and verified.")
        elif inp["ProgramLoadFailed"]:
            self._v["ProgramLoadReq"] = False
            self._load_t = None
            self._event("program load failed", f"program {number}: FaultCode {inp['FaultCode']}")
            why = _fault_words(inp.get("FaultCode"))
            self._outcome(self._last_load, False, f"No.{number:03d} was not loaded"
                          + (f": {why}" if why else ": the station refused it (does it have an approved revision?)")
                          + ".")
        elif now - self._load_t > self._load_timeout:
            self._v["ProgramLoadReq"] = False
            self._load_t = None
            self._fault(3006, f"program {number}: no Done/Failed within {self._load_timeout:g} s")
            self._outcome(self._last_load, False, f"No.{number:03d} was not loaded: the station did not answer "
                                                  f"within {self._load_timeout:g} s (fault 3006).")

    def _scan_result(self, inp: dict[str, Any]) -> None:
        if self._v.get("ResultAck") and not inp["ResultValid"]:
            self._v["ResultAck"] = False
        if not inp["ResultValid"] or self._v.get("ResultAck") or inp["ResultToggle"] == self._last_toggle:
            return
        self._last_toggle = inp["ResultToggle"]
        expected = self._pending.popleft() if self._pending else None
        number, sig = inp["Res.ProgramNumber"], inp["Res.ProgramSignature"]
        verdict = "PASS" if inp["ResultOK"] and not inp["ResultNG"] else "REJECT"
        record = {"inspection_id": inp["Res.InspectionID"], "part_seq": inp["Res.PartSeqEcho"],
                  "expected_part_seq": expected, "total_code": inp["Res.TotalStatusCode"],
                  "ok": inp["ResultOK"], "ng": inp["ResultNG"], "is_test": inp["ResultIsTest"],
                  "program": number, "signature_hex": format_signature(sig), "verdict": verdict,
                  "first_fail_check": inp["Res.FirstFailCheck"], "reason_code": inp["Res.ReasonCode"],
                  "cycle_ms": inp["Res.CycleTime_ms"]}
        if expected is None or inp["Res.PartSeqEcho"] != expected:
            record["verdict"] = "REJECT"
            self._fault(1202, f"result echoes part {inp['Res.PartSeqEcho']}, expected {expected}: part rejected")
        elif self._approved.get(number) not in (None, sig):
            record["verdict"] = "REJECT"
            self._fault(3003, f"result signature {format_signature(sig)} is not the approved "
                              f"{format_signature(self._approved[number])}: part rejected")
        self._results.appendleft(record)
        self._event("result latched", f"part {record['part_seq']}: {verdict} (code {record['total_code']})",
                    record["inspection_id"])
        if self._auto_ack:
            self._v["ResultAck"] = True

    @staticmethod
    def _outcome(box: dict[str, Any], ok: bool, text: str) -> None:
        box.update(done=True, ok=bool(ok), text=text)

    @staticmethod
    def _begin(box: dict[str, Any]) -> int:
        box.update(seq=int(box.get("seq", 0)) + 1, done=False, ok=True, text="")
        return int(box["seq"])

    def outcome(self, what: str) -> dict[str, Any]:
        """The last Load ("load") or Trigger ("trigger") outcome: {seq, done, ok, text}."""
        with self._lock:
            return dict(self._last_load if what == "load" else self._last_trigger)

    # ------------------------------------------------------------------ operator actions
    def heartbeat(self, on: bool) -> None:
        with self._lock:
            self._hb_on = bool(on)
            self._event("heartbeat", "PLC heartbeat " + ("running" if on else "stopped"), int(bool(on)))

    def load(self, number: int, signature: int | None = None) -> None:
        with self._lock:
            self._require_running()
            if signature is not None:
                self._approved[int(number)] = m.to_int32(signature)
            self._v.update(ProgramNumberReq=int(number), ProgramLoadReq=True)
            self._load_t = self._mono()
            self._begin(self._last_load)
            self._event("load requested", f"program {number}", int(number))
            self._write()

    def trigger(self, part_seq: int | None = None, variant: int | None = None) -> int:
        with self._lock:
            self._require_running()
            if self._v.get("Trigger"):
                raise ServiceError("trigger-pending", "The previous trigger is still waiting for TriggerAck.",
                                   "Wait for TriggerAck, then trigger again.")
            self._part_seq = int(part_seq) if part_seq is not None else self._part_seq + 1
            if variant is not None:
                self._v["VariantNumber"] = int(variant)
            self._acq_before = m.decode_input(self._engine.read_input())["AcqCount"]
            self._pending.append(self._part_seq)
            self._v.update(PartSeq=self._part_seq, Trigger=True)
            self._trigger_t = self._mono()
            self._begin(self._last_trigger)
            self._event("trigger", f"part {self._part_seq}", self._part_seq)
            self._write()
            return self._part_seq

    def ack(self) -> None:
        with self._lock:
            self._require_running()
            if not m.decode_input(self._engine.read_input())["ResultValid"]:
                raise ServiceError("no-result", "There is no result to acknowledge.", "Wait for ResultValid.")
            self._v["ResultAck"] = True
            self._write()

    def reset(self) -> None:
        """AOI reset: clears the AOI fault and every pending request (the PLC-side state machine)."""
        with self._lock:
            self._aoi_fault = None
            self._pending.clear()
            self._trigger_t = self._load_t = None
            for k in ("Trigger", "ResultAck", "ProgramLoadReq", "CmdReq", "FaultReset"):
                self._v[k] = False
            self._event("AOI reset", "requests cleared")
            if self._running:
                self._write()

    def fault_reset(self) -> None:
        with self._lock:
            self._require_running()
            self._aoi_fault = None
            if self._v.get("FaultReset"):
                self._v["FaultReset"], self._fr_rearm = False, 2
            else:
                self._v["FaultReset"] = True
            self._fr_t = self._mono()
            self._event("fault reset", "FaultReset requested")
            self._write()

    def challenge(self, part: str | int | None = None, enable: bool = True) -> None:
        with self._lock:
            self._require_running()
            number = part if isinstance(part, int) else part_number(str(part or ""))
            if enable and number is None:
                if part is None or not str(part).strip():
                    raise ServiceError("bad-part", "Enter the challenge part number (for example CH-101).",
                                       "Type it in the Challenge part box, then press Request challenge.")
                raise ServiceError("bad-part", f"\"{str(part).strip()}\" is not a challenge part number.",
                                   "Enter it as CH-101 or 101.")
            self._v.update(ChallengeMode=bool(enable), ChallengePartID=int(number or 0))
            self._event("challenge mode", f"part {part}" if enable else "off", int(bool(enable)))
            self._write()

    def inhibit(self, on: bool = True) -> None:
        with self._lock:
            self._inhibit = bool(on)
            self._event("inhibit", "TriggerEnable forced off" if on else "TriggerEnable released", int(bool(on)))
            if self._running:
                self._write()

    def set_flag(self, name: str, on: bool) -> None:
        """Level outputs: TestMode, SetOffline, BufferResultsEnable, LaunchMode."""
        if name not in ("TestMode", "SetOffline", "BufferResultsEnable", "LaunchMode"):
            raise ServiceError("bad-flag", f"{name} is not a settable level output.",
                               "Use TestMode, SetOffline, BufferResultsEnable or LaunchMode.")
        with self._lock:
            self._require_running()
            self._v[name] = bool(on)
            self._write()

    def pulse(self, name: str) -> None:
        """One-scan edge outputs: ResetCounters, AbortInspection."""
        if name not in ("ResetCounters", "AbortInspection"):
            raise ServiceError("bad-edge", f"{name} is not a pulse output.", "Use ResetCounters or AbortInspection.")
        with self._lock:
            self._require_running()
            self._v[name] = True
            self._pulses[name] = 2          # high for the next scan too, so the device sees the edge
            self._write()

    def command(self, code: int, params: list[int] | None = None) -> None:
        with self._lock:
            self._require_running()
            p = [int(x) for x in (params or [])][:4]
            self._v.update(CmdCode=int(code), CmdParam=p + [0] * (4 - len(p)), CmdReq=True)
            self._write()

    def set_auto_ack(self, on: bool) -> None:
        with self._lock:
            self._auto_ack = bool(on)

    def state(self) -> dict[str, Any]:
        with self._lock:
            outputs = m.decode_output(m.encode_output({**self._v, "PLC_Heartbeat": self._hb}))
            return {"running": self._running, "heartbeat_on": self._hb_on, "heartbeat": self._hb,
                    "auto_ack": self._auto_ack, "inhibit": self._inhibit, "aoi_fault": self._aoi_fault,
                    "pending_parts": list(self._pending), "part_seq": self._part_seq,
                    "approved_signatures": {str(k): format_signature(v) for k, v in self._approved.items()},
                    "last_result": self._results[0] if self._results else None, "results": list(self._results),
                    "last_command": self._last_cmd, "outputs": outputs}
