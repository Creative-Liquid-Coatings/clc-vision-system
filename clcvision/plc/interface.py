"""Device side of the CLC PLC interface v1.0 (lane 10 sections 4.1.5 and 4.3.2; QA lane 13 section 3.5).

InterfaceEngine owns both assembly images and is transport-agnostic: an owner (virtual PLC, Modbus client, later
an EtherNet/IP adapter) calls write_output() with the PLC's 32 DINTs and read_input() for the device's 100 DINTs.
step() is one scan: it never blocks (inspections, program loads and commands run on worker threads) and always
publishes one consistent input image.

Fail-closed rules implemented here:
* ResultOK only for a valid, presented production pass (InspectionResult.passed()); test results report total
  code 6, challenge results 7/8, and ResultOK = 0 for both. The interface never upgrades a result.
* TriggerAck answers every trigger edge, also a refused one (MissedTrigger + warning 2101), so the PLC never hangs.
* PLC heartbeat stale for 1 s (or the owner detaches): PLCHeartbeatOK = 0, fault 1001, TriggerReady = 0, and the
  queued/presented results are discarded (they stay in the results database; the timeline lists them as
  undelivered). FaultReset clears faults only when their cause is gone.
* Strict lock-step by default (BufferResultsEnable = 0): TriggerReady stays 0 until the result is acknowledged.
* CheckValue[n] is written only when CheckStatus[n] is OK/NG/REPORT_ONLY, otherwise 0.0 (never NaN).
"""
from __future__ import annotations

import logging
import math
import os
import threading
import time
from collections import deque
from collections.abc import Callable
from datetime import datetime
from typing import Any

from ..model.results import InspectionResult
from ..model.status import ToolStatus, TotalStatus, value_is_valid
from ..runtime.services import ServiceError
from ..runtime.station import LOAD_FAULTS
from ..store.db import iso, parse_ts, utc_now
from . import map as m

log = logging.getLogger(__name__)

_TRACE_WORDS = {"ProgramNumberReq", "PartSeq", "CmdCode", "ChallengePartID", "VariantNumber", "NotReadyReasons",
                "OfflineReason", "VisionStatePackML", "ActiveProgramNumber", "ActiveProgramRevision",
                "ActiveProgramSignature", "FaultCode", "WarningCode", "CmdResultCode", "LatchedPartSeq",
                "Res.InspectionID", "Res.TotalStatusCode", "Res.PartSeqEcho", "InterfaceVersionExpected"}
_PRIMARY_KEYS = ("value", "score", "area", "distance", "width", "position")
SOFTWARE_VERSION = 100        # 0.1.0 as major * 10000 + minor * 100 + patch (command 82)


class Timeline:
    """Ring buffer of interface transitions: the "logic analyser" (lane 10 section 2.6.2)."""

    def __init__(self, maxlen: int = 200) -> None:
        self._events: deque[dict[str, Any]] = deque(maxlen=maxlen)
        self._lock = threading.Lock()
        self._t0 = time.monotonic()
        self._seq = 0

    def add(self, source: str, name: str, value: Any, note: str = "") -> None:
        with self._lock:
            self._seq += 1
            self._events.append({"seq": self._seq, "t_ms": round((time.monotonic() - self._t0) * 1000.0, 1),
                                 "ts": iso(utc_now()), "source": source, "name": name, "value": value,
                                 "note": note})

    def recent(self, n: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._events)[-n:]


def _primary_value(values: dict[str, Any]) -> float:
    """The REAL reported in CheckValue: a named primary value, else the first finite number."""
    for key in _PRIMARY_KEYS:
        v = values.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)):
            return float(v)
    for v in values.values():
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)):
            return float(v)
    return 0.0


class InterfaceEngine:
    """Lane 10 v1.0 interface state machine, driven by station listeners and the PLC output image."""

    def __init__(self, station: Any, programs: Any = None, challenges: Any = None, *,
                 clock: Callable[[], float] = time.monotonic, hb_timeout_s: float = m.HEARTBEAT_TIMEOUT_S,
                 buffer_depth: int = m.RESULT_BUFFER_DEPTH, status_refresh_s: float = 0.25,
                 timeline: Timeline | None = None, owner_release_s: float | None = None) -> None:
        self._station = station
        self._programs = programs
        self._challenges = challenges
        self._mono = clock
        self._hb_timeout = float(hb_timeout_s)
        # a master that stops writing for this long is released (CLCV_PLC_RELEASE_S, default 5 s)
        self._release_s = float(owner_release_s if owner_release_s is not None
                                else os.environ.get("CLCV_PLC_RELEASE_S", "5"))
        self._depth = int(buffer_depth)
        self._refresh = float(status_refresh_s)
        self.timeline = timeline or Timeline()
        self._lock = threading.RLock()
        self._out = [0] * m.OUT_DINTS
        self._prev_out = [0] * m.OUT_DINTS
        self._in = [0] * m.IN_DINTS
        self._prev_in = [0] * m.IN_DINTS
        self._owner: str | None = None
        self._hb_value: int | None = None
        self._hb_changed = self._mono()
        self._hb_seen = False
        self._hb_ok = False
        self._last_write: float | None = None   # monotonic time of the owner's last accepted write
        self._writes = 0
        self._vhb, self._vhb_t = 0, self._mono()
        self._queue: deque[InspectionResult] = deque()
        self._presented: InspectionResult | None = None
        self._block: dict[str, Any] = {}
        self._toggle = 0
        self._acq = 0
        self._latched_seq = 0
        self._trig_ack = False
        self._job_busy = False
        self._exposure = False
        self._missed_latch = False
        self._missed = 0
        self._overruns = 0
        self._overrun_latch = False
        self._faults: list[int] = []          # interface fault queue (codes)
        self._warning = 0
        self._load = ""                       # "" | "loading" | "done" | "failed"
        self._cmd = "ready"                   # ready | busy | done | error
        self._cmd_result, self._cmd_data = 0, (0, 0)
        self._cmd_token = 0
        self._status: dict[str, Any] = {}
        self._status_t = -1e9
        self._dirty = True
        self._program_cache: dict[tuple[int, int], Any] = {}
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        station.set_plc_health(self.plc_health)
        station.add_listener(self._on_station_event)

    # ------------------------------------------------------------------ transport side
    @property
    def owner(self) -> str | None:
        return self._owner

    def attach(self, owner: str) -> None:
        """An owner (one at a time) takes the output assembly. Heartbeat supervision starts now."""
        with self._lock:
            if self._owner not in (None, owner):
                raise PermissionError(f"output assembly is owned by {self._owner}")
            if self._owner == owner:
                return
            self._owner = owner
            self._hb_value, self._hb_changed, self._hb_seen, self._hb_ok = self._out[1], self._mono(), False, False
            self.timeline.add("ENG", "owner", owner, "connection opened")
            self._dirty = True

    def detach(self, owner: str) -> None:
        """Connection closed: outputs go to 0 (like a PLC in Program mode); results in flight are not delivered."""
        with self._lock:
            if self._owner != owner:
                return
            self._owner = None
            self._out = [0] * m.OUT_DINTS
            self._discard("connection closed")
            self.timeline.add("ENG", "owner", None, f"{owner} connection closed")
            self._dirty = True

    def write_output(self, values: list[int], *, owner: str) -> None:
        with self._lock:
            if self._owner is None:
                self.attach(owner)
            elif self._owner != owner:
                raise PermissionError(f"output assembly is owned by {self._owner}")
            if len(values) != m.OUT_DINTS:
                raise ValueError(f"output assembly needs {m.OUT_DINTS} DINTs, got {len(values)}")
            self._out = [m.to_int32(v) for v in values]
            self._last_write, self._writes = self._mono(), self._writes + 1

    def output_image(self) -> list[int]:
        with self._lock:
            return list(self._out)

    def read_input(self) -> list[int]:
        with self._lock:
            return list(self._in)

    def plc_health(self) -> bool | None:
        """Station hook: None without an owner, else whether the PLC heartbeat is alive."""
        with self._lock:
            return None if self._owner is None else self._hb_ok

    # ------------------------------------------------------------------ background loop
    def start(self, period_s: float = 0.005) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()

        def loop() -> None:
            while not self._stop.wait(period_s):
                try:
                    self.step()
                except Exception:  # noqa: BLE001 - a scan error must not kill the interface thread
                    log.exception("interface scan failed")
        self._thread = threading.Thread(target=loop, name="clcv-plc-interface", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    # ------------------------------------------------------------------ station events
    def _on_station_event(self, event: str, payload: dict[str, Any]) -> None:
        self._dirty = True                 # no lock: called on the trigger thread, must never wait
        if event == "acquired" and self._job_busy:
            self._exposure = True

    def _station_status(self, now: float) -> dict[str, Any]:
        if self._dirty or now - self._status_t >= self._refresh:
            self._dirty = False
            self._status = self._station.status()
            self._status_t = now
        return self._status

    # ------------------------------------------------------------------ helpers
    def _raise(self, code: int) -> None:
        if code not in self._faults:
            self._faults.append(code)
            self.timeline.add("ENG", "fault", code, m.fault(code).text)

    def _warn(self, code: int) -> None:
        self._warning = code
        self.timeline.add("ENG", "warning", code, m.fault(code).text)

    def _discard(self, why: str) -> None:
        ids = [r.inspection_id for r in ([self._presented] if self._presented else []) + list(self._queue)]
        if ids:
            self.timeline.add("ENG", "undelivered", ids, f"results discarded: {why}")
        self._queue.clear()
        self._presented = None

    def _program(self, number: int, revision: int) -> Any:
        key = (number, revision)
        if key not in self._program_cache and self._programs is not None:
            try:
                self._program_cache[key] = self._programs.get(number, revision)
            except ServiceError:
                self._program_cache[key] = None
        return self._program_cache.get(key)

    # ------------------------------------------------------------------ the scan
    def _release_silent_owner(self, now: float) -> None:
        """A master that stopped writing (socket closed, PLC switched off, cable pulled) is released after
        owner_release_s, so the next master or the test panel can take over without restarting the app. Latched
        faults (1001 heartbeat lost) stay until a PLC resets them, as on a real line."""
        if self._owner is None or self._last_write is None or now - self._last_write < self._release_s:
            return
        gone = self._owner
        self.detach(gone)
        self._last_write = None
        self.timeline.add("ENG", "owner", None, f"{gone} released: no writes for {self._release_s:g} s")

    def step(self) -> None:
        with self._lock:
            now = self._mono()
            self._release_silent_owner(now)
            out, prev = list(self._out), self._prev_out
            ctl, pctl = out[0] & 0xFFFFFFFF, prev[0] & 0xFFFFFFFF

            def level(name: str) -> bool:
                return bool((ctl >> m.OUT[name].bit) & 1)

            def rise(name: str) -> bool:
                b = m.OUT[name].bit
                return bool((ctl >> b) & 1) and not (pctl >> b) & 1

            self._trace("PLC", m.OUT_FIELDS, prev, out)
            # 1) PLC liveness: the counter must change and the connection must be open
            if self._owner is not None:
                if out[1] != self._hb_value:
                    self._hb_value, self._hb_changed, self._hb_seen = out[1], now, True
                alive = (now - self._hb_changed) < self._hb_timeout
                if not alive and (self._hb_ok or 1001 not in self._faults):
                    self._raise(1001)
                    self._discard("PLC heartbeat lost")
                self._hb_ok = alive and self._hb_seen
            else:
                self._hb_ok = False
            if now - self._vhb_t >= 0.1:
                self._vhb, self._vhb_t = self._vhb + 1, now
            st = self._station_status(now)
            mode = st.get("mode", "test")
            version_ok = out[31] == m.INTERFACE_VERSION
            if not version_ok and self._owner is not None:
                self._raise(1003)
            # 2) edge requests
            if rise("FaultReset"):
                self._fault_reset(version_ok)
            if rise("ResetCounters"):
                self._reset_counters()
            if rise("AbortInspection"):
                self._station.abort("plc")
            if level("ClearExposureComplete"):
                self._exposure = False
            if rise("ProgramLoadReq"):
                self._start_load(out[2])
            elif not level("ProgramLoadReq") and self._load in ("done", "failed"):
                self._load = ""
            if rise("CmdReq"):
                self._start_command(out)
            elif not level("CmdReq") and self._cmd != "ready":
                self._cmd_token += 1          # dropping CmdReq aborts a running command / ends the handshake
                self._cmd = "ready"
            # 3) readiness
            mask = int(st.get("not_ready_mask", 0))
            if mode == "test" and self._owner is not None:
                mask &= ~(1 << m.NR_OFFLINE)              # any PLC owner may drive test mode: results are TEST
            if level("ChallengeMode") or level("TestMode"):
                mask &= ~(1 << m.NR_CHALLENGE)            # challenge/test runs are how the requirement is met
            if not level("TriggerEnable"):
                mask |= 1 << m.NR_TRIGGER_ENABLE
            if level("SetOffline"):
                mask |= 1 << m.NR_OFFLINE
            if not self._hb_ok:
                mask |= 1 << m.NR_HEARTBEAT
            if not version_ok:
                mask |= 1 << m.NR_VERSION
            if self._faults:
                mask |= 1 << m.NR_FAULT
            if self._load == "loading":
                mask |= 1 << m.NR_PROGRAM
            pending = len(self._queue) + (1 if self._presented is not None else 0)
            lock_step = not level("BufferResultsEnable")
            if pending >= self._depth or (lock_step and pending):
                mask |= 1 << m.NR_BUFFER
            if self._job_busy or st.get("busy"):
                mask |= 1 << m.NR_ACQUIRING
            ready = (mask & ~(1 << m.NR_ACQUIRING)) == 0 and not self._job_busy and not st.get("busy")
            # 4) software trigger: TriggerAck always answers; a refused trigger is a miss, never queued
            if rise("Trigger"):
                self._latched_seq = out[4]
                if ready:
                    self._acq += 1
                    self._start_trigger(out, level("TestMode"), level("ChallengeMode"))
                else:
                    self._missed += 1
                    self._missed_latch = True
                    self._warn(2101)
                self._trig_ack = True
            if not level("Trigger"):
                self._trig_ack = False
            # 5) results: data first, flags second; one presented at a time; the ack releases it
            if self._presented is not None and rise("ResultAck"):
                self.timeline.add("ENG", "delivered", self._presented.inspection_id, "acknowledged by the PLC")
                self._presented = None
            if self._presented is None and self._queue and self._hb_ok and not level("ResultAck"):
                self._presented = self._queue.popleft()
                self._toggle ^= 1
                self._block = self._result_block(self._presented)
            self._in = self._build_input(out, st, mask, ready, version_ok, level)
            self._trace("VIS", m.IN_FIELDS, self._prev_in, self._in)
            self._prev_in = list(self._in)
            self._prev_out = out

    def _trace(self, source: str, fields: tuple[m.Field, ...], before: list[int], after: list[int]) -> None:
        if before == after:
            return
        for f in fields:
            if f.type == "BOOL":
                a, b = (before[0] >> f.bit) & 1, (after[0] >> f.bit) & 1
                if a != b:
                    self.timeline.add(source, f.name, b)
            elif f.name in _TRACE_WORDS and before[f.dint] != after[f.dint]:
                self.timeline.add(source, f.name, m.to_int32(after[f.dint]))

    # ------------------------------------------------------------------ workers
    def _start_trigger(self, out: list[int], test: bool, challenge: bool) -> None:
        part_seq, variant, operator = out[4], out[3], out[11]
        part = None
        if challenge:
            finder = getattr(self._challenges, "part_for_number", None)
            part = (finder(out[10]) if callable(finder) else None) or f"#{out[10]}"
        self._job_busy, self._exposure = True, False

        def job() -> None:
            result = None
            try:
                result = self._station.trigger(source="plc", part_seq=part_seq, test=test, challenge_part=part,
                                               variant=variant, user=f"plc:{operator}" if operator else "plc")
            except Exception as exc:  # noqa: BLE001 - refused after the fact (e.g. web trigger raced us)
                log.warning("PLC trigger refused: %s", exc)
            with self._lock:
                self._job_busy = False
                self._exposure = True
                if result is None:
                    self._missed += 1
                    self._missed_latch = True
                    self._warn(2101)
                elif len(self._queue) + (self._presented is not None) >= self._depth:
                    self._overruns += 1
                    self._overrun_latch = True
                    self._raise(1203)
                    self.timeline.add("ENG", "undelivered", result.inspection_id, "result buffer overflow")
                elif not self._hb_ok:
                    self.timeline.add("ENG", "undelivered", result.inspection_id, "PLC heartbeat lost")
                else:
                    self._queue.append(result)
                self._dirty = True
        threading.Thread(target=job, name="clcv-plc-trigger", daemon=True).start()

    def _start_load(self, number: int) -> None:
        if self._job_busy or self._load == "loading":
            self._load = "failed"
            self._warn(1101)
            return
        self._load = "loading"

        def job() -> None:
            try:
                self._station.load_program(int(number), "plc")
                outcome, code = "done", 0
            except ServiceError as exc:
                outcome, code = "failed", LOAD_FAULTS.get(exc.code, 3001)
            except Exception:  # noqa: BLE001
                log.exception("program load %s failed", number)
                outcome, code = "failed", 3004
            with self._lock:
                if self._load == "loading":
                    self._load = outcome
                if code:
                    self._raise(code)
                self._dirty = True
        threading.Thread(target=job, name="clcv-plc-load", daemon=True).start()

    def _start_command(self, out: list[int]) -> None:
        if self._cmd != "ready":
            return
        code, params = out[5], out[6:10]
        self._cmd_token += 1
        token = self._cmd_token
        self._cmd = "busy"

        def job() -> None:
            try:
                result, data = self._execute_command(code, params)
            except Exception:  # noqa: BLE001
                log.exception("PLC command %s failed", code)
                result, data = m.CMD_NOT_ALLOWED, (0, 0)
            with self._lock:
                if token != self._cmd_token:
                    return                     # aborted: CmdReq dropped before CmdDone
                self._cmd_result, self._cmd_data = result, data
                self._cmd = "done" if result == m.CMD_OK else "error"
                if result == m.CMD_UNKNOWN:
                    self._warn(1102)
                elif result == m.CMD_PARAM:
                    self._warn(1103)
                elif result != m.CMD_OK:
                    self._warn(1101)
                self._dirty = True
        threading.Thread(target=job, name="clcv-plc-cmd", daemon=True).start()

    def _execute_command(self, code: int, params: list[int]) -> tuple[int, tuple[int, int]]:
        st = self._station.status()
        ap = st.get("active_program") or {}
        if code == 10:
            with self._lock:
                self._discard("reset runtime (command 10)")
                self._missed = self._overruns = 0
            if params[0] != 1:
                self._station.reset_counters("plc")
            return m.CMD_OK, (0, 0)
        if code == 13:
            with self._lock:
                self._fault_reset(self._out[31] == m.INTERFACE_VERSION)
            return m.CMD_OK, (0, 0)
        if code == 24:
            try:
                prog = self._station.load_program(int(params[0]), "plc")
            except ServiceError as exc:
                with self._lock:
                    self._raise(LOAD_FAULTS.get(exc.code, 3001))
                return m.CMD_NOT_ALLOWED, (0, 0)
            return m.CMD_OK, (prog.number, prog.revision)
        if code == 25:
            return (m.CMD_OK, (int(ap.get("number", 0)), int(ap.get("signature", 0)))) if ap else \
                (m.CMD_NOT_ALLOWED, (0, 0))
        if code == 45:
            return m.CMD_LOCKED, (0, 0)          # limit writes are disabled in v1.0 (approval required)
        if code == 64:
            self._reset_counters()
            return m.CMD_OK, (0, 0)
        if code == 68:
            last = st.get("last_result") or {}
            return (m.CMD_OK, (int(last.get("inspection_id", 0)), 0)) if last else (m.CMD_NOT_ALLOWED, (0, 0))
        if code == 80:
            return m.CMD_NOT_ALLOWED, (0, 0)     # the PC clock is owned by Windows time / SNTP
        if code == 82:
            return m.CMD_OK, (SOFTWARE_VERSION, m.INTERFACE_VERSION)
        if code == 100:
            finder = getattr(self._challenges, "part_for_number", None)
            part = finder(int(params[0])) if callable(finder) else None
            if part is None or not ap:
                return m.CMD_PARAM, (0, 0)
            prog = self._program(int(ap["number"]), int(ap["revision"]))
            spec = next((p for p in (prog.challenge_parts if prog else []) if p.id == part), None)
            return m.CMD_OK, (int(spec.expected_total) if spec else 0, 0)
        if code == 101:
            ch = st.get("challenge") or {}
            passed = 0 if ch.get("required", True) else 1
            return m.CMD_OK, (passed, 0)
        return m.CMD_UNKNOWN, (0, 0)

    def _fault_reset(self, version_ok: bool) -> None:
        keep = []
        for code in self._faults:
            if code == 1001 and not self._hb_ok:
                keep.append(code)              # cause persists: heartbeat still stale
            elif code == 1003 and not version_ok:
                keep.append(code)
        self._faults = keep
        self._warning = 0
        self._missed_latch = False
        self._overrun_latch = False
        self._station.clear_faults("plc", plc=True)
        self.timeline.add("ENG", "fault_reset", list(keep), "faults whose cause persists stay active")
        self._dirty = True

    def _reset_counters(self) -> None:
        self._station.reset_counters("plc")
        with self._lock:
            self._missed = self._overruns = 0

    # ------------------------------------------------------------------ image building
    def _result_block(self, r: InspectionResult) -> dict[str, Any]:
        prog = self._program(r.program_number, r.program_revision)
        order = [t.id for t in prog.tools] if prog is not None else [t.tool_id for t in r.tools
                                                                     if not t.tool_id.startswith("_")]
        by_id = {t.tool_id: t for t in r.tools}
        status = [0] * m.MAX_CHECKS
        values = [0.0] * m.MAX_CHECK_VALUES
        fail_mask = err_mask = 0
        for i, tid in enumerate(order[:m.MAX_CHECKS]):
            t = by_id.get(tid)
            code = int(t.status) if t is not None else int(ToolStatus.NOT_EXECUTED)
            status[i] = code
            if code == ToolStatus.NG:
                fail_mask |= 1 << i
            elif code == ToolStatus.ERROR:
                err_mask |= 1 << i
            if t is not None and i < m.MAX_CHECK_VALUES and value_is_valid(ToolStatus(code)):
                values[i] = _primary_value(t.values)
        total = TotalStatus(int(r.total))
        if r.is_test and r.challenge_part is None:
            total = TotalStatus.TEST
        ts = parse_ts(r.finished_at) if r.finished_at else None
        pose_tool = next((t for t in r.tools if t.pose is not None), None)
        color = next((t.values for t in r.tools if "color_index" in t.values or "color_code" in t.values), {})
        text = next((str(t.values.get("text") or t.values.get("code")) for t in r.tools
                     if t.values.get("text") or t.values.get("code")), "")
        roles = [c.role for c in prog.cameras] if prog is not None else sorted(r.camera_serials)
        block: dict[str, Any] = {
            "Res.PartSeqEcho": r.part_seq, "Res.InspectionID": r.inspection_id,
            "Res.ProgramNumber": r.program_number, "Res.ProgramSignature": r.program_signature,
            "Res.VariantNumber": r.variant, "Res.TotalStatusCode": int(total), "Res.FailMask": fail_mask,
            "Res.ErrorMask": err_mask,
            "Res.FirstFailCheck": order.index(r.first_fail) + 1 if r.first_fail in order else 0,
            "Res.ReasonCode": int(r.reason_code or 0),
            "Res.CycleTime_ms": int(round(r.timings_ms.get("cycle", 0.0))),
            "Res.ProcessTime_ms": int(round(r.timings_ms.get("process", 0.0))),
            "Res.Timestamp_us": int(ts.timestamp() * 1_000_000) if ts else 0,
            "Res.ColorIndex": int(color.get("color_index", 0) or 0),
            "Res.ColorCode": str(color.get("color_code", "") or "")[:4],
            "Res.ColorDeltaE": _primary_value({"v": color.get("delta_e")}),
            "Res.ColorConfidence": _primary_value({"v": color.get("confidence")}),
            "Res.CheckStatus": status, "Res.CheckValue": values,
            "Res.CodeLen": min(len(text), 40), "Res.CodeText": text[:40],
            "Res_CameraMask": sum(1 << i for i, role in enumerate(roles[:32]) if role in r.camera_serials),
            "_ok": r.passed(), "_is_test": bool(r.is_test or r.challenge_part is not None),
        }
        if pose_tool is not None and pose_tool.pose.scale:
            p = pose_tool.pose
            block.update({"Res.PoseX_mm": p.x / p.scale, "Res.PoseY_mm": p.y / p.scale,
                          "Res.PoseTheta_deg": math.degrees(p.theta),
                          "Res.PoseScore": _primary_value({"score": pose_tool.values.get("score")})})
        return block

    def _camera_masks(self, st: dict[str, Any]) -> dict[str, int]:
        ap = st.get("active_program") or {}
        roles = list(ap.get("roles") or [])
        bad_identity, faulted = set(), set()
        for r in st.get("not_ready_reasons", []):
            role = r.get("role")
            if role is None:
                continue
            if r.get("code") in (2003, 6001):
                bad_identity.add(role)
            if r.get("code") in (2001, 2002, 2004):
                faulted.add(role)
        required = sum(1 << i for i in range(min(len(roles), 32)))
        ident = sum(1 << i for i, role in enumerate(roles[:32]) if role not in bad_identity and role not in faulted)
        fault_mask = sum(1 << i for i, role in enumerate(roles[:32]) if role in faulted)
        return {"CameraRequiredMask": required, "CameraIdentityOKMask": ident, "CameraFaultMask": fault_mask,
                "Cnt.CameraStatusMask": ident}

    def _build_input(self, out: list[int], st: dict[str, Any], mask: int, ready: bool, version_ok: bool,
                     level: Callable[[str], bool]) -> list[int]:
        mode = st.get("mode", "test")
        initialized = st.get("state") != "INITIALIZING"
        station_faults = list(st.get("faults") or [])
        faulted = bool(self._faults or station_faults)
        # Test-mode results are always TEST (code 6, ResultOK = 0, ResultIsTest = 1), so letting any owner (test
        # panel or a Modbus master) drive test mode can never pass a part; it is how a real PLC is commissioned.
        mode_online = mode == "production" or (mode == "test" and self._owner is not None)
        online = initialized and mode_online and not level("SetOffline") and self._load != "loading" \
            and not faulted and self._hb_ok
        if online:
            offline_reason = 0
        elif not initialized:
            offline_reason = 1
        elif self._owner is not None and not self._hb_ok:
            offline_reason = 6
        elif self._load == "loading":
            offline_reason = 4
        elif level("SetOffline"):
            offline_reason = 3
        elif not mode_online:
            offline_reason = 2
        else:
            offline_reason = 5
        if not initialized:
            packml = m.PACKML["STARTING"]
        elif faulted:
            packml = m.PACKML["HELD"]
        elif online:
            packml = m.PACKML["EXECUTE"] if level("TriggerEnable") else m.PACKML["IDLE"]
        else:
            packml = m.PACKML["STOPPED"]
        ap = st.get("active_program") or {}
        counters = st.get("counters") or {}
        ch = st.get("challenge") or {}
        fault_codes = list(self._faults) + [int(f["code"]) for f in station_faults]
        presented = self._presented is not None
        storage_ok = not any(r.get("code") in (5001, 5002) for r in st.get("not_ready_reasons", []))
        last_pass_age = getattr(self._challenges, "last_pass_age_min", None)
        last_code = getattr(self._challenges, "last_result_code", None)
        values: dict[str, Any] = {
            "SystemReady": initialized, "Online": online, "TriggerReady": ready and online,
            "TriggerAck": self._trig_ack, "ExposureComplete": self._exposure,
            "Busy": self._job_busy or bool(st.get("busy")),
            "ResultValid": presented, "ResultToggle": bool(self._toggle),
            "ResultOK": presented and bool(self._block.get("_ok")),
            "ResultNG": presented and not self._block.get("_ok"),
            "ResultBufferOverrun": self._overrun_latch, "MissedTrigger": self._missed_latch,
            "CmdReady": self._cmd == "ready", "CmdBusy": self._cmd == "busy",
            "CmdDone": self._cmd in ("done", "error"), "CmdError": self._cmd == "error",
            "ProgramLoading": self._load == "loading", "ProgramLoadDone": self._load == "done",
            "ProgramLoadFailed": self._load == "failed", "Fault": faulted, "Warning": bool(self._warning),
            "TestModeActive": level("TestMode"), "ChallengeModeActive": level("ChallengeMode"),
            "ChallengeRequired": bool(ch.get("required")),
            "ChallengePassed": bool(ch) and not ch.get("required") and bool(ch.get("last_pass")),
            "ConfigLocked": mode == "production", "PLCHeartbeatOK": self._hb_ok, "StorageOK": storage_ok,
            "ResultIsTest": presented and bool(self._block.get("_is_test")),
            "NotReadyReasons": mask, "OfflineReason": offline_reason, "VisionStatePackML": packml,
            "HeartbeatEcho": out[1], "VisionHeartbeat": self._vhb,
            "ActiveProgramNumber": int(ap.get("number", 0)), "ActiveProgramRevision": int(ap.get("revision", 0)),
            "ActiveProgramSignature": int(ap.get("signature", 0)), "ActiveVariantNumber": out[3],
            "FaultCode": fault_codes[0] if fault_codes else 0, "WarningCode": self._warning,
            "ActiveFaultCount": len(fault_codes), "CmdResultCode": self._cmd_result if self._cmd != "ready" else 0,
            "CmdData1": self._cmd_data[0] if self._cmd != "ready" else 0,
            "CmdData2": self._cmd_data[1] if self._cmd != "ready" else 0,
            "AcqCount": self._acq, "LatchedPartSeq": self._latched_seq,
            "Cnt.TotalCount": int(counters.get("total", 0)), "Cnt.OKCount": int(counters.get("ok", 0)),
            "Cnt.NGCount": int(counters.get("ng", 0)),
            "Cnt.NotEvaluatedCount": sum(int(counters.get(k, 0)) for k in ("not_evaluated", "timeout", "aborted")),
            "Cnt.MissedTriggerCount": self._missed, "Cnt.BufferOverrunCount": self._overruns,
            "Cnt.CycleTimeMax_ms": int(round(float(counters.get("cycle_max_ms", 0.0)))),
            "Cnt.CycleTimeAvg_ms": int(round(float(counters.get("cycle_avg_ms", 0.0)))),
            "Cnt.ResultQueueDepth": len(self._queue) + (1 if presented else 0),
            "Cnt.ChallengeLastPassAge_min": last_pass_age() if callable(last_pass_age) else -1,
            "Cnt.ChallengeLastResultCode": last_code() if callable(last_code) else 0,
            "InterfaceVersion": m.INTERFACE_VERSION,
            **self._camera_masks(st),
        }
        values.update({k: v for k, v in self._block.items() if not k.startswith("_")})
        return m.encode_input(values)

    # ------------------------------------------------------------------ diagnostics
    def diagnostics(self) -> dict[str, Any]:
        with self._lock:
            now = self._mono()
            return {
                "owner": self._owner, "plc_heartbeat_ok": self._hb_ok,
                "plc_heartbeat_age_ms": round((now - self._hb_changed) * 1000.0, 1) if self._owner else None,
                "vision_heartbeat_age_ms": round((now - self._vhb_t) * 1000.0, 1),
                "queue_depth": len(self._queue) + (1 if self._presented is not None else 0),
                "presented": self._presented.inspection_id if self._presented is not None else None,
                "faults": [m.fault(c).to_dict() for c in self._faults],
                "warning": m.fault(self._warning).to_dict() if self._warning else None,
                "missed_triggers": self._missed, "buffer_overruns": self._overruns,
                "last_write_age_ms": round((now - self._last_write) * 1000.0, 1)
                if self._owner and self._last_write is not None else None,
                "writes": self._writes,
            }
