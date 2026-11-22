"""PLC side of the CLC PLC interface v1.0 over Modbus TCP: a master that behaves like the line PLC + AOI_CLCVision.

Why: plc/modbus.py makes the app a Modbus TCP server; this is the other end of the wire, so the lane 10 4.1.5
handshake (heartbeat, program select with signature check, trigger with part number, result verify + ack, fault
reset, test/challenge mode) is proven over a real protocol without a CompactLogix. plc/testclient.py runs the scenarios;
docs/PLC-MODBUS-TEST.md walks a real master through the same steps.

Wire rules: tags by name via plc/map.py; DINT i = registers 2i (LOW word) and 2i + 1 (HIGH word). The whole output
assembly (64 holding registers) goes out in one FC16 write, data words in an earlier write than the flag that uses
them (PartSeq before Trigger). Inputs are polled with FC4; every observed change is traced with its meaning.
AOI rules (lane 10 4.2.2, as plc/virtual.py): TriggerAck <= 200 ms (1204); part-seq echo (1202); program echo and
signature after a load (3003, TriggerEnable stays off); PassCond = ResultOK, not ResultNG, code 1, echo, not test.
"""
from __future__ import annotations

import csv
import io
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pymodbus.client import ModbusTcpClient

from ..model.program import format_signature
from ..model.status import ToolStatus, TotalStatus
from . import map as m
from .modbus import HR_OUT_BASE, IR_BASE, dints_to_registers, registers_to_dints

HB_PERIOD_S = 0.1             # PLC_Heartbeat increment period (spec: every 100-250 ms)
POLL_S = 0.002                # input poll period while waiting for a handshake bit
BLOCK_DINTS = 50              # one FC4 read = 100 registers = 50 DINTs (Modbus allows 125 registers)
OUT_TO_VIS, IN_TO_PLC = "PLC->VIS", "VIS->PLC"
HEARTBEAT_TAGS = frozenset({"PLC_Heartbeat", "HeartbeatEcho", "VisionHeartbeat"})
FAULT_RESET_MIN_HOLD_S = 0.05  # > 2 device scans, so the device always sees the FaultReset edge
_IN_BLOCK1 = frozenset(f.name for f in m.IN_FIELDS if f.dint + max(1, f.size_dints) <= BLOCK_DINTS)
_PACKML_NAMES = {v: k for k, v in m.PACKML.items()}


class PlcClientError(RuntimeError):
    """Modbus or handshake failure. code is the lane 10 fault code the AOI would raise (0 = communication)."""

    def __init__(self, message: str, code: int = 0) -> None:
        super().__init__(message)
        self.code = int(code)


class PlcTimeout(PlcClientError):
    """A handshake bit did not arrive in time."""


class PlcOwnedError(PlcClientError):
    """Exception 04 on a write: another master (e.g. the internal virtual PLC) owns the output assembly."""


# ---------------------------------------------------------------------------------------------- decoding helpers
def tag_field(tag: str) -> m.Field | None:
    """Assembly member by tag name (output assembly first; 'Spare' exists in both)."""
    return m.OUT.get(tag) or m.IN.get(tag)


def register_ref(tag: str, output: bool) -> str:
    """Where a tag lives on the wire: 'HR 0.1' (holding register 0 bit 1) or 'IR 46-47' (low, high word)."""
    f = (m.OUT if output else m.IN).get(tag)
    if f is None:
        return ""
    table, base = ("HR", HR_OUT_BASE) if output else ("IR", IR_BASE)
    if f.type == "BOOL":
        return f"{table} {base + 2 * f.dint + f.bit // 16}.{f.bit % 16}"
    first = base + 2 * f.dint
    return f"{table} {first}-{first + 2 * max(1, f.size_dints) - 1}"


def _checks(mask: int) -> str:
    bits = [str(i + 1) for i in range(32) if (int(mask) >> i) & 1]
    return "none" if not bits else "check " + ", ".join(bits)


def describe(tag: str, value: Any) -> str:
    """Decoded meaning of one tag value (fault texts, not-ready reasons, status names, signatures)."""
    f = tag_field(tag)
    if f is None:
        return ""
    try:
        if f.type == "BOOL":
            return f.description
        if tag == "NotReadyReasons":
            return "ready (no reason)" if not value else "; ".join(m.not_ready_text(int(value)))
        if tag == "OfflineReason":
            return m.OFFLINE_REASONS.get(int(value), "?")
        if tag == "VisionStatePackML":
            return _PACKML_NAMES.get(int(value), "?")
        if tag in ("FaultCode", "WarningCode"):
            return "none" if not value else f"{int(value)} {m.fault(int(value)).text}"
        if tag in ("Res.TotalStatusCode", "Cnt.ChallengeLastResultCode"):
            return TotalStatus(int(value)).name
        if tag in ("ActiveProgramSignature", "Res.ProgramSignature"):
            return format_signature(int(value))
        if tag == "CmdResultCode":
            return m.CMD_RESULT.get(int(value), "?")
        if tag == "CmdCode":
            cmd = m.COMMAND_CODES.get(int(value))
            return cmd.name if cmd else ("none" if not value else "unknown command")
        if tag in ("InterfaceVersion", "InterfaceVersionExpected"):
            return f"16#{int(value) & 0xFFFF:04X}"
        if tag in ("Res.FailMask", "Res.ErrorMask"):
            return ("NG: " if tag == "Res.FailMask" else "not evaluated: ") + _checks(int(value))
        if tag == "Res.CheckStatus":
            parts = [f"{i + 1}={ToolStatus(int(v)).name}" for i, v in enumerate(value) if v]
            return ", ".join(parts) or "no checks"
        if tag == "Res.Timestamp_us" and value:
            return datetime.fromtimestamp(int(value) / 1e6, tz=timezone.utc).isoformat(timespec="milliseconds")
    except (ValueError, TypeError, OverflowError, OSError):
        pass
    return f.description


def fmt(tag: str, value: Any) -> str:
    """Compact text of a value for traces: BOOL 0/1, REAL 4 significant digits, arrays without trailing zeros."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, float):
        return f"{value:.4g}"
    if isinstance(value, list):
        items = list(value)
        while items and not items[-1]:
            items.pop()
        return "[" + ",".join(f"{v:.4g}" if isinstance(v, float) else str(v) for v in items) + "]"
    f = tag_field(tag)
    if f is not None and f.kind == "text":
        return repr(value)
    return str(value)


# ---------------------------------------------------------------------------------------------- trace
@dataclass
class TraceEvent:
    seq: int
    t_ms: float               # since the trace started
    time: str                 # local wall clock
    dir: str                  # PLC->VIS | VIS->PLC | PLC (AOI) | SIM
    tag: str
    old: str
    new: str
    registers: str
    meaning: str
    note: str = ""
    kind: str = ""            # "" tag change | heartbeat | initial | step | aoi | check


class TagTrace:
    """Every tag change in both directions, plus scenario steps and AOI decisions, in arrival order."""

    COLUMNS = ("seq", "t_ms", "time", "dir", "tag", "old", "new", "registers", "meaning", "note", "kind")

    def __init__(self, clock: Callable[[], float] = time.perf_counter, name: str = "") -> None:
        self._clock = clock
        self._t0 = clock()
        self._lock = threading.Lock()
        self.name = name
        self.events: list[TraceEvent] = []

    def t_ms(self, at: float | None = None) -> float:
        return round(((self._clock() if at is None else at) - self._t0) * 1000.0, 2)

    def _add(self, direction: str, tag: str, old: str, new: str, registers: str, meaning: str, note: str,
             kind: str, at: float | None) -> TraceEvent:
        with self._lock:
            ev = TraceEvent(len(self.events) + 1, self.t_ms(at), datetime.now().isoformat(timespec="milliseconds"),
                            direction, tag, old, new, registers, meaning, note, kind)
            self.events.append(ev)
            return ev

    def change(self, direction: str, tag: str, old: Any, new: Any, *, note: str = "", kind: str = "",
               at: float | None = None) -> TraceEvent:
        if not kind and tag in HEARTBEAT_TAGS:
            kind = "heartbeat"
        return self._add(direction, tag, fmt(tag, old), fmt(tag, new), register_ref(tag, direction == OUT_TO_VIS),
                         describe(tag, new), note, kind, at)

    def note(self, text: str, *, kind: str = "step", direction: str = "SIM", tag: str = "", value: Any = None,
             at: float | None = None) -> TraceEvent:
        return self._add(direction, tag, "", "" if value is None else str(value), "", "", text, kind, at)

    def rows(self, *, heartbeats: bool = True) -> list[TraceEvent]:
        with self._lock:
            return [e for e in self.events if heartbeats or e.kind != "heartbeat"]

    def csv_text(self) -> str:
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\r\n")
        w.writerow(self.COLUMNS)
        for e in self.rows():
            w.writerow([getattr(e, c) for c in self.COLUMNS])
        return buf.getvalue()

    def markdown(self, title: str = "", *, heartbeats: bool = False, limit: int = 800) -> str:
        rows = self.rows(heartbeats=heartbeats)
        hidden = len(self.events) - len(rows)
        lines = [f"# {title or self.name or 'Tag trace'}", "",
                 f"{len(self.events)} events; t = ms since start. PLC->VIS = written by the master (write confirmed); "
                 "VIS->PLC = seen in the input assembly (poll time); PLC = AOI decision; SIM = step or check. "
                 "HR = holding registers (outputs), IR = input registers; 'HR 0.1' = register 0 bit 1."]
        if hidden:
            lines.append(f"{hidden} heartbeat counter ticks (PLC_Heartbeat, HeartbeatEcho, VisionHeartbeat) are in the "
                         "CSV only.")
        lines += ["", "| t ms | dir | tag | old -> new | registers | meaning | note |",
                  "|---:|---|---|---|---|---|---|"]

        def cell(text: Any) -> str:
            return str(text).replace("|", "\\|").replace("\n", " ")
        for e in rows[:limit]:
            change = f"{e.old} -> {e.new}" if (e.old or e.new) and e.kind not in ("step", "check") else e.new
            tag = f"**{e.tag}**" if e.kind in ("aoi", "check") and e.tag else e.tag
            note = f"**{e.note}**" if e.kind in ("step", "aoi", "check") else e.note
            lines.append(f"| {e.t_ms:.1f} | {e.dir} | {cell(tag)} | {cell(change)} | {cell(e.registers)} | "
                         f"{cell(e.meaning)} | {cell(note)} |")
        if len(rows) > limit:
            lines += ["", f"... {len(rows) - limit} more rows in the CSV."]
        return "\n".join(lines) + "\n"

    def save(self, folder: str | Path, stem: str, *, title: str = "", md_limit: int = 800) -> dict[str, str]:
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        csv_path, md_path = folder / f"{stem}.trace.csv", folder / f"{stem}.trace.md"
        csv_path.write_text(self.csv_text(), encoding="utf-8", newline="")
        md_path.write_text(self.markdown(title, limit=md_limit), encoding="utf-8")
        return {"csv": str(csv_path), "md": str(md_path)}


# ---------------------------------------------------------------------------------------------- results
@dataclass
class ProgramSelection:
    number: int
    ok: bool
    revision: int = 0
    signature: int = 0
    expected_signature: int | None = None
    fault: int = 0                 # device FaultCode or the AOI's own code
    fault_source: str = ""         # device | plc
    load_ms: float = 0.0
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["signature_hex"] = format_signature(self.signature)
        d["expected_hex"] = None if self.expected_signature is None else format_signature(self.expected_signature)
        return d


@dataclass
class TriggerReply:
    part_seq: int
    accepted: bool                 # AcqCount moved: the device took an image
    ack_ms: float                  # Trigger write -> TriggerAck observed
    latched_part_seq: int
    acq_count: int
    missed: bool                   # MissedTrigger latched (a refused trigger)
    t0: float = field(default=0.0, repr=False)
    error: int = 0


@dataclass
class PlcResult:
    part_seq: int | None           # what the PLC expected (its own tracking)
    part_seq_echo: int
    inspection_id: int
    program_number: int
    program_signature: int
    variant: int
    total_code: int
    total: str
    result_ok: bool
    result_ng: bool
    is_test: bool
    fail_mask: int
    error_mask: int
    first_fail_check: int
    reason_code: int
    check_status: list[int]
    check_values: list[float]
    device_cycle_ms: int
    device_process_ms: int
    code_text: str
    echo_ok: bool
    signature_ok: bool | None
    passed: bool                   # AOI PassCond
    verdict: str                   # PASS | REJECT
    errors: list[int] = field(default_factory=list)
    t_valid: float = field(default=0.0, repr=False)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d.pop("t_valid", None)
        d["signature_hex"] = format_signature(self.program_signature)
        n = max((i + 1 for i, v in enumerate(self.check_status) if v), default=0)
        d["check_status"], d["check_values"] = self.check_status[:n], [round(v, 4) for v in self.check_values[:n]]
        return d


@dataclass
class CycleRecord:
    part_seq: int
    accepted: bool
    inspection_id: int = 0
    verdict: str = "REJECT"
    total_code: int = 0
    echo: int | None = None
    echo_ok: bool = False
    ready_wait_ms: float = 0.0
    trigger_ack_ms: float = 0.0
    trigger_result_ms: float = 0.0
    ack_drop_ms: float = 0.0
    cycle_ms: float = 0.0          # Trigger write -> ResultValid dropped after the ack
    device_cycle_ms: int = 0
    fail_mask: int = 0
    errors: list[int] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------------------------- the client
class ModbusPlcClient:
    """Modbus TCP master running the PLC side of the v1.0 handshake against the vision app's Modbus server."""

    def __init__(self, host: str = "127.0.0.1", port: int = 1502, *, device_id: int = 1, timeout_s: float = 1.0,
                 hb_period_s: float = HB_PERIOD_S, poll_s: float = POLL_S, trace: TagTrace | None = None,
                 clock: Callable[[], float] = time.perf_counter, ack_timeout_s: float = m.TRIGGER_ACK_TIMEOUT_S,
                 result_timeout_s: float = 5.0, valid_drop_timeout_s: float = 1.0,
                 approved: dict[int, int] | None = None) -> None:
        self.host, self.port, self.device_id = host, int(port), int(device_id)
        self.timeout_s, self.hb_period_s, self.poll_s = float(timeout_s), float(hb_period_s), float(poll_s)
        self.ack_timeout_s, self.result_timeout_s = float(ack_timeout_s), float(result_timeout_s)
        self.valid_drop_timeout_s = float(valid_drop_timeout_s)
        self._clock = clock
        self.trace = trace if trace is not None else TagTrace(clock)
        self.approved: dict[int, int] = {int(k): m.to_int32(v) for k, v in (approved or {}).items()}
        self._mb: ModbusTcpClient | None = None
        self._io = threading.RLock()                 # one Modbus transaction at a time (heartbeat + caller)
        self._out: dict[str, Any] = {"InterfaceVersionExpected": m.INTERFACE_VERSION, "PLC_Heartbeat": 0}
        self._written: list[int] | None = None
        self._raw_in = [0] * m.IN_DINTS
        self._inputs: dict[str, Any] | None = None
        self._hb_thread: threading.Thread | None = None
        self._hb_stop = threading.Event()
        self._hb_paused = False
        self.hb_writes = 0
        self.last_hb_write: float | None = None
        self.comm_errors: list[str] = []
        self.aoi_fault: dict[str, Any] | None = None
        self.program: dict[str, Any] | None = None   # the verified selection (AOI ProgramOK)
        self.last_result: PlcResult | None = None
        self._expected: deque[int] = deque()
        self._part_seq = 0
        self._last_toggle: bool | None = None
        self._last_iid = 0
        self._vis_hb: int | None = None
        self._vis_hb_t: float | None = None
        self.max_vision_hb_gap_ms = 0.0
        self.max_echo_lag = 0
        self.polls = 0
        self.writes = 0

    # ------------------------------------------------------------------ connection
    def connect(self) -> dict[str, Any]:
        """Open TCP and read both assemblies. Writes nothing (the first write takes ownership); the heartbeat and
        PartSeq continue from what the device holds."""
        self._mb = ModbusTcpClient(self.host, port=self.port, timeout=self.timeout_s, retries=1)
        if not self._mb.connect():
            self._mb = None
            raise PlcClientError(f"cannot connect to the Modbus server {self.host}:{self.port}")
        self.trace.note(f"TCP connection to {self.host}:{self.port} (unit {self.device_id}) opened")
        with self._io:
            self._written = self._read_output_image()
            current = m.decode_output(self._written)
            self._out["PLC_Heartbeat"] = current["PLC_Heartbeat"]
            self._part_seq = int(current["PartSeq"])
        return self.read_inputs(full=True)

    def close(self, *, zero_outputs: bool = False) -> None:
        """Stop the heartbeat, close. zero_outputs: write 0 to every output first (PLC to Program)."""
        self.stop_heartbeat()
        with self._io:
            if self._mb is not None and zero_outputs:
                try:
                    self._out = {}       # every output 0: absent fields encode as 0 (arrays and text included)
                    self._flush("outputs to 0 (like a PLC going to Program mode)")
                except PlcClientError as exc:
                    self.comm_errors.append(str(exc))
            if self._mb is not None:
                self._mb.close()
                self.trace.note("TCP connection closed")
            self._mb = None

    def __enter__(self) -> ModbusPlcClient:
        self.connect()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    @property
    def connected(self) -> bool:
        return self._mb is not None

    # ------------------------------------------------------------------ Modbus primitives
    def _call(self, fn: str, *args: Any, **kw: Any) -> Any:
        with self._io:
            if self._mb is None:
                raise PlcClientError("not connected")
            try:
                rr = getattr(self._mb, fn)(*args, device_id=self.device_id, **kw)
            except Exception as exc:  # noqa: BLE001 - pymodbus raises ModbusException / ConnectionException
                raise PlcClientError(f"Modbus {fn} failed: {exc}") from exc
            if rr.isError():
                code = getattr(rr, "exception_code", None)
                if fn == "write_registers" and code == 4:
                    raise PlcOwnedError("write refused with exception 04: another master owns the output assembly "
                                        "(stop the internal virtual PLC first)")
                raise PlcClientError(f"Modbus {fn} answered exception {code}")
            return rr

    def _read_output_image(self) -> list[int]:
        rr = self._call("read_holding_registers", HR_OUT_BASE, count=2 * m.OUT_DINTS)
        return registers_to_dints(rr.registers)

    def _flush(self, note: str = "", *, kind: str = "") -> list[int]:
        """Write the whole output assembly (64 holding registers, one FC16) and trace what changed."""
        with self._io:
            image = m.encode_output(self._out)
            self._call("write_registers", HR_OUT_BASE, dints_to_registers(image))
            at = self._clock()
            before, self._written = self._written, image
            self.writes += 1
            old = m.decode_output(before) if before is not None else {}
            new = m.decode_output(image)
            for f in m.OUT_FIELDS:
                if old.get(f.name) != new[f.name]:
                    self.trace.change(OUT_TO_VIS, f.name, old.get(f.name), new[f.name], note=note,
                                      kind=kind if f.name == "PLC_Heartbeat" else "", at=at)
            return image

    def read_inputs(self, full: bool = True) -> dict[str, Any]:
        """Poll the input assembly (FC4). full=False reads DINT 0-49 only (handshake bits, result header)."""
        with self._io:
            raw = list(self._raw_in)
            raw[:BLOCK_DINTS] = registers_to_dints(self._call("read_input_registers", IR_BASE,
                                                              count=2 * BLOCK_DINTS).registers)
            if full:
                raw[BLOCK_DINTS:] = registers_to_dints(self._call("read_input_registers", IR_BASE + 2 * BLOCK_DINTS,
                                                                  count=2 * (m.IN_DINTS - BLOCK_DINTS)).registers)
            at = self._clock()
            decoded = m.decode_input(raw)
            prev, self._raw_in, self._inputs = self._inputs, raw, decoded
            self.polls += 1
            self._supervise(decoded, at)
            for f in m.IN_FIELDS:
                new = decoded[f.name]
                if prev is None:
                    if new and not (isinstance(new, list) and not any(new)):
                        self.trace.change(IN_TO_PLC, f.name, None, new, note="initial value", kind="initial", at=at)
                elif prev[f.name] != new:
                    self.trace.change(IN_TO_PLC, f.name, prev[f.name], new, at=at)
            return decoded

    @property
    def inputs(self) -> dict[str, Any]:
        """Last polled input assembly (decoded)."""
        return dict(self._inputs or m.decode_input([0] * m.IN_DINTS))

    def outputs(self) -> dict[str, Any]:
        """The output assembly as the client holds it (decoded)."""
        with self._io:
            return m.decode_output(m.encode_output(self._out))

    def _supervise(self, inp: dict[str, Any], at: float) -> None:
        """AOI heartbeat-in checks: VisionHeartbeat must move, HeartbeatEcho must follow PLC_Heartbeat."""
        vh = inp["VisionHeartbeat"]
        if vh != self._vis_hb:
            if self._vis_hb_t is not None:
                self.max_vision_hb_gap_ms = max(self.max_vision_hb_gap_ms, (at - self._vis_hb_t) * 1000.0)
            self._vis_hb, self._vis_hb_t = vh, at
        if not self._hb_paused and self._hb_thread is not None:
            lag = m.to_int32(int(self._out.get("PLC_Heartbeat", 0)) - inp["HeartbeatEcho"])
            self.max_echo_lag = max(self.max_echo_lag, lag)

    def vision_alive(self) -> bool:
        return self._vis_hb_t is not None and (self._clock() - self._vis_hb_t) < m.HEARTBEAT_TIMEOUT_S

    def device_ok(self, inp: dict[str, Any] | None = None) -> bool:
        """AOI DeviceOK (lane 10 4.2.2): SystemReady, Online, VisionHeartbeat moving, version, no Fault."""
        i = inp or self.inputs
        return bool(i["SystemReady"] and i["Online"] and self.vision_alive() and not i["Fault"]
                    and i["InterfaceVersion"] == m.INTERFACE_VERSION)

    # ------------------------------------------------------------------ outputs by tag name
    def set(self, note: str = "", **values: Any) -> None:
        """Set output tags by name and write, e.g. set("arm", TriggerEnable=True)."""
        with self._io:
            for name, value in values.items():
                if name not in m.OUT:
                    raise KeyError(f"{name} is not a tag of the output assembly")
                self._out[name] = value
            self._flush(note)

    def set_bit(self, name: str, note: str = "") -> None:
        self._require_bool(name)
        self.set(note, **{name: True})

    def clear_bit(self, name: str, note: str = "") -> None:
        self._require_bool(name)
        self.set(note, **{name: False})

    def write_words(self, note: str = "", **values: Any) -> None:
        for name in values:
            if name in m.OUT and m.OUT[name].type == "BOOL":
                raise KeyError(f"{name} is a BOOL; use set_bit / clear_bit")
        self.set(note, **values)

    @staticmethod
    def _require_bool(name: str) -> None:
        if name not in m.OUT or m.OUT[name].type != "BOOL":
            raise KeyError(f"{name} is not a BOOL of the output assembly")

    def _edge(self, name: str, note: str) -> None:
        """Raise an edge request (dropped first if still high)."""
        if self._out.get(name):
            self.set(f"{name} low first (new edge)", **{name: False})
        self.set(note, **{name: True})

    # ------------------------------------------------------------------ waiting
    def wait_until(self, predicate: Callable[[dict[str, Any]], bool], timeout_s: float, what: str, *,
                   full: bool = False, code: int = 0) -> tuple[dict[str, Any], float]:
        """Poll until predicate(inputs); returns (inputs, ms). Raises PlcTimeout(code)."""
        t0 = self._clock()
        while True:
            inp = self.read_inputs(full=full)
            if predicate(inp):
                return inp, (self._clock() - t0) * 1000.0
            if self._clock() - t0 >= timeout_s:
                raise PlcTimeout(f"{what} not reached within {timeout_s * 1000.0:.0f} ms", code)
            time.sleep(self.poll_s)

    def wait_for(self, tag: str, value: Any = True, timeout_s: float = 1.0) -> float:
        """Wait until input tag == value (or value(tag) if callable); returns ms."""
        pred = value if callable(value) else (lambda v: v == value)
        _, ms = self.wait_until(lambda i: bool(pred(i[tag])), timeout_s, f"{tag} == {value!r}",
                                full=tag not in _IN_BLOCK1)
        return ms

    # ------------------------------------------------------------------ heartbeat
    def start_heartbeat(self) -> None:
        self._hb_paused = False
        if self._hb_thread is not None and self._hb_thread.is_alive():
            return
        self._hb_stop.clear()
        self._hb_thread = threading.Thread(target=self._hb_loop, name="plc-client-heartbeat", daemon=True)
        self._hb_thread.start()

    def pause_heartbeat(self, note: str = "heartbeat stopped (PLC logic frozen, connection still open)") -> float:
        """Freeze PLC_Heartbeat, connection stays open. Returns the last heartbeat write time."""
        with self._io:
            self._hb_paused = True
            self.trace.note(note)
            return self.last_hb_write if self.last_hb_write is not None else self._clock()

    def resume_heartbeat(self, note: str = "heartbeat running again") -> None:
        with self._io:
            self._hb_paused = False
            self.trace.note(note)
        self.start_heartbeat()

    def stop_heartbeat(self) -> None:
        self._hb_stop.set()
        if self._hb_thread is not None:
            self._hb_thread.join(timeout=2.0)
            self._hb_thread = None

    @property
    def heartbeat_running(self) -> bool:
        return self._hb_thread is not None and self._hb_thread.is_alive() and not self._hb_paused

    def _hb_loop(self) -> None:
        nxt = self._clock()
        while True:
            nxt += self.hb_period_s
            now = self._clock()
            if nxt < now - self.hb_period_s:
                nxt = now                              # fell behind: no burst
            if self._hb_stop.wait(max(0.0, nxt - now)):
                return
            if self._hb_paused or self._mb is None:
                continue
            try:
                with self._io:
                    if self._hb_paused or self._mb is None:
                        continue
                    self._out["PLC_Heartbeat"] = m.to_int32(int(self._out.get("PLC_Heartbeat", 0)) + 1)
                    self._flush(kind="heartbeat")
                    self.hb_writes += 1
                    self.last_hb_write = self._clock()
            except PlcClientError as exc:
                self.comm_errors.append(f"heartbeat: {exc}")
                if len(self.comm_errors) > 200:
                    del self.comm_errors[:100]

    # ------------------------------------------------------------------ AOI decisions
    def _aoi(self, code: int, note: str, *, latch: bool = True) -> None:
        """AOI decision: logged; a latched code keeps TriggerEnable off until fault_reset()."""
        self.trace.note(note, kind="aoi", direction="PLC", tag=f"AOI fault {code}" if latch else f"AOI {code}",
                        value=code)
        if latch:
            self.aoi_fault = {"code": code, "text": m.fault(code).text, "note": note}
            if self._out.get("TriggerEnable"):
                self.set(f"AOI fault {code}: TriggerEnable off", TriggerEnable=False)

    # ------------------------------------------------------------------ high-level PLC steps
    def go_online(self, timeout_s: float = 3.0) -> float:
        """Take the output assembly and start the heartbeat (lane 10 4.1.5 A). Returns ms until PLCHeartbeatOK."""
        with self._io:
            self._out.update(InterfaceVersionExpected=m.INTERFACE_VERSION, TriggerEnable=False,
                             PLC_Heartbeat=m.to_int32(int(self._out.get("PLC_Heartbeat", 0)) + 1))
            self._flush("A: take the output assembly (InterfaceVersionExpected 16#0100, heartbeat, TriggerEnable 0)")
        self.start_heartbeat()
        _, ms = self.wait_until(lambda i: i["PLCHeartbeatOK"], timeout_s, "PLCHeartbeatOK", code=1001)
        inp = self.read_inputs(full=True)
        if inp["InterfaceVersion"] != m.INTERFACE_VERSION:
            self._aoi(1003, f"device reports interface version 16#{inp['InterfaceVersion']:04X}, expected 16#0100")
            raise PlcClientError("interface version mismatch", 1003)
        return ms

    def startup(self, program: int, signature: int | None = None, *, timeout_s: float = 30.0) -> ProgramSelection:
        """Power-up sequence: online, clear stale faults and latches, select and verify the program, arm."""
        self.go_online()
        inp = self.read_inputs(full=True)
        if inp["Fault"] or inp["MissedTrigger"] or inp["Warning"]:
            self.fault_reset()
        return self.select_program(program, signature, timeout_s=timeout_s)

    def arm(self, note: str = "TriggerEnable on (re-arm)") -> None:
        """TriggerEnable on; refused while an AOI fault is latched or no program is verified."""
        if self.aoi_fault is not None:
            raise PlcClientError(f"AOI fault {self.aoi_fault['code']} is latched: fault reset first",
                                 self.aoi_fault["code"])
        if self.program is None:
            raise PlcClientError("no verified program: select_program() first", 3001)
        self.set(note, TriggerEnable=True)

    def inhibit(self, note: str = "TriggerEnable off (inhibit)") -> None:
        self.set(note, TriggerEnable=False)

    def select_program(self, number: int, signature: int | None = None, *,
                       timeout_s: float = m.PROGRAM_LOAD_TIMEOUT_S, arm: bool = True) -> ProgramSelection:
        """Program change (4.1.5 D) + AOI signature check (None = approved table, else teach-in); a mismatch is
        AOI fault 3003 with TriggerEnable left off."""
        number = int(number)
        expected = m.to_int32(signature) if signature is not None else self.approved.get(number)
        self.wait_until(lambda i: not i["Busy"] and i["Cnt.ResultQueueDepth"] == 0, 10.0, "idle before changeover",
                        full=True)
        self.set(f"D.1 changeover to program {number}: TriggerEnable off", TriggerEnable=False)
        self.program = None
        self.write_words(f"D.2 ProgramNumberReq = {number}", ProgramNumberReq=number)
        t0 = self._clock()
        self._edge("ProgramLoadReq", f"D.2 ProgramLoadReq (program {number})")
        sel = ProgramSelection(number, False, expected_signature=expected)
        try:
            inp, _ = self.wait_until(lambda i: i["ProgramLoadDone"] or i["ProgramLoadFailed"], timeout_s,
                                     "ProgramLoadDone/Failed", code=3006)
        except PlcTimeout:
            sel.fault, sel.fault_source = 3006, "plc"
            sel.detail = f"no ProgramLoadDone/Failed within {timeout_s:g} s"
            self._aoi(3006, f"program {number}: {sel.detail}")
            self.set("D.5 drop ProgramLoadReq", ProgramLoadReq=False)
            return sel
        sel.load_ms = round((self._clock() - t0) * 1000.0, 1)
        if inp["ProgramLoadFailed"]:
            sel.fault, sel.fault_source = inp["FaultCode"] or inp["WarningCode"], "device"
            sel.detail = f"ProgramLoadFailed: {describe('FaultCode', sel.fault)}"
            self.trace.note(f"program {number} refused by the device: {sel.detail}", kind="aoi", direction="PLC",
                            tag="load failed", value=sel.fault)
        else:
            sel.revision, sel.signature = inp["ActiveProgramRevision"], inp["ActiveProgramSignature"]
            echo = inp["ActiveProgramNumber"]
            if echo != number:
                sel.fault, sel.fault_source = 3001, "plc"
                sel.detail = f"requested program {number}, device reports {echo}"
                self._aoi(3001, sel.detail)
            elif expected is None:
                self.approved[number] = sel.signature
                sel.ok, sel.detail = True, f"signature learned (teach-in): {format_signature(sel.signature)}"
                self.trace.note(f"program {number}: {sel.detail}", kind="aoi", direction="PLC", tag="teach-in")
            elif sel.signature != expected:
                sel.fault, sel.fault_source = 3003, "plc"
                sel.detail = (f"program {number}: echo {format_signature(sel.signature)} != approved "
                              f"{format_signature(expected)}; triggers inhibited")
                self._aoi(3003, sel.detail)
            else:
                self.approved[number] = expected
                sel.ok = True
                sel.detail = f"program {number} rev {sel.revision} {format_signature(sel.signature)} verified"
                self.trace.note(sel.detail, kind="aoi", direction="PLC", tag="program verified")
        self.set("D.5 drop ProgramLoadReq", ProgramLoadReq=False)
        self.wait_until(lambda i: not i["ProgramLoadDone"] and not i["ProgramLoadFailed"], 2.0,
                        "ProgramLoadDone/Failed cleared")
        if sel.ok:
            self.program = {"number": number, "revision": sel.revision, "signature": sel.signature}
            if arm:
                self.arm("D.7 re-arm: TriggerEnable on")
        return sel

    def next_part_seq(self) -> int:
        self._part_seq = m.to_int32(self._part_seq + 1) or 1
        return self._part_seq

    def trigger(self, part_seq: int | None = None, *, variant: int | None = None, part_id: str | None = None,
                wait_ready_s: float | None = 5.0) -> TriggerReply:
        """Software trigger (4.1.5 C): PartSeq, then Trigger held until TriggerAck. wait_ready_s None = no wait."""
        seq = int(part_seq) if part_seq is not None else self.next_part_seq()
        self._part_seq = seq
        if wait_ready_s is not None:
            self.wait_until(lambda i: i["TriggerReady"], wait_ready_s, "TriggerReady")
        words: dict[str, Any] = {"PartSeq": seq}
        if variant is not None:
            words["VariantNumber"] = int(variant)
        if part_id is not None:
            words.update(PartID=str(part_id)[:28], PartIDLen=min(len(str(part_id)), 28))
        self.write_words(f"C: part {seq}: PartSeq written before the trigger", **words)
        acq_before = self.read_inputs(full=False)["AcqCount"]
        if self._out.get("Trigger"):
            self.set("Trigger low first (new edge)", Trigger=False)
        t0 = self._clock()
        self.set(f"C: part {seq}: Trigger", Trigger=True)
        try:
            inp, _ = self.wait_until(lambda i: i["TriggerAck"], self.ack_timeout_s, "TriggerAck", code=1204)
        except PlcTimeout:
            self.set(f"part {seq}: drop Trigger (no TriggerAck)", Trigger=False)
            self._aoi(1204, f"part {seq}: TriggerAck not received within {self.ack_timeout_s * 1000:.0f} ms: "
                            "part rejected")
            raise
        ack_ms = round((self._clock() - t0) * 1000.0, 2)
        accepted = inp["AcqCount"] != acq_before
        reply = TriggerReply(seq, accepted, ack_ms, inp["LatchedPartSeq"], inp["AcqCount"], inp["MissedTrigger"], t0)
        self.set(f"C: part {seq}: drop Trigger after TriggerAck", Trigger=False)
        if not accepted:
            self.trace.note(f"part {seq}: trigger refused (MissedTrigger, no image): part rejected", kind="aoi",
                            direction="PLC", tag="trigger refused")
        elif reply.latched_part_seq != seq:
            reply.error = 1202
            self._aoi(1202, f"LatchedPartSeq {reply.latched_part_seq} != part {seq}: part rejected")
        else:
            self._expected.append(seq)
        return reply

    def wait_result(self, part_seq: int | None = None, timeout_s: float | None = None) -> PlcResult:
        """Wait for a NEW result (toggle / InspectionID), read the block, verify like the AOI. No ack."""
        timeout = self.result_timeout_s if timeout_s is None else float(timeout_s)
        try:
            self.wait_until(lambda i: i["ResultValid"] and (i["ResultToggle"] != self._last_toggle
                                                           or i["Res.InspectionID"] != self._last_iid),
                            timeout, "ResultValid (new result)", code=1201)
        except PlcTimeout:
            self._aoi(1201, f"no result within {timeout * 1000:.0f} ms: part rejected", latch=False)
            raise
        t_valid = self._clock()
        inp = self.read_inputs(full=True)            # the block is frozen until ResultAck: one consistent result
        self._last_toggle, self._last_iid = inp["ResultToggle"], inp["Res.InspectionID"]
        if part_seq is None:
            expected = self._expected.popleft() if self._expected else None
        else:
            expected = int(part_seq)
            if expected in self._expected:
                self._expected.remove(expected)
        number, sig = inp["Res.ProgramNumber"], inp["Res.ProgramSignature"]
        approved = self.approved.get(number)
        echo_ok = expected is not None and inp["Res.PartSeqEcho"] == expected
        sig_ok = None if approved is None else approved == sig
        program_ok = self.program is not None and self.program["number"] == number
        passed = bool(inp["ResultOK"] and not inp["ResultNG"] and inp["Res.TotalStatusCode"] == TotalStatus.OK
                      and echo_ok and sig_ok is True and program_ok and not inp["ResultIsTest"])
        res = PlcResult(expected, inp["Res.PartSeqEcho"], inp["Res.InspectionID"], number, sig,
                        inp["Res.VariantNumber"], inp["Res.TotalStatusCode"],
                        describe("Res.TotalStatusCode", inp["Res.TotalStatusCode"]), inp["ResultOK"], inp["ResultNG"],
                        inp["ResultIsTest"], inp["Res.FailMask"], inp["Res.ErrorMask"], inp["Res.FirstFailCheck"],
                        inp["Res.ReasonCode"], list(inp["Res.CheckStatus"]), list(inp["Res.CheckValue"]),
                        inp["Res.CycleTime_ms"], inp["Res.ProcessTime_ms"], inp["Res.CodeText"], echo_ok, sig_ok,
                        passed, "PASS" if passed else "REJECT", t_valid=t_valid)
        if not echo_ok:
            res.errors.append(1202)
            self._aoi(1202, f"result echoes part {inp['Res.PartSeqEcho']}, expected {expected}: part rejected")
        if sig_ok is False:
            res.errors.append(3003)
            self._aoi(3003, f"result signature {format_signature(sig)} is not the approved "
                            f"{format_signature(approved)}: part rejected")
        self.trace.note(f"part {expected}: {res.verdict} (TotalStatusCode {res.total_code} {res.total}, inspection "
                        f"{res.inspection_id})", kind="aoi", direction="PLC", tag="result latched",
                        value=res.inspection_id)
        self.last_result = res
        return res

    def ack(self, timeout_s: float | None = None) -> float:
        """ResultAck until ResultValid drops, then drop ResultAck (steps B.7-B.9). Returns ack -> drop ms."""
        timeout = self.valid_drop_timeout_s if timeout_s is None else float(timeout_s)
        t0 = self._clock()
        self._edge("ResultAck", "B.7 ResultAck")
        try:
            self.wait_until(lambda i: not i["ResultValid"], timeout, "ResultValid drop after ResultAck", code=1205)
        except PlcTimeout:
            self._aoi(1205, f"ResultValid did not drop within {timeout * 1000:.0f} ms of ResultAck")
            raise
        ms = round((self._clock() - t0) * 1000.0, 2)
        self.set("B.9 drop ResultAck", ResultAck=False)
        return ms

    def inspect(self, part_seq: int | None = None, *, variant: int | None = None, part_id: str | None = None,
                ready_timeout_s: float = 5.0) -> CycleRecord:
        """One complete cycle: wait TriggerReady, trigger, wait for the result, verify, acknowledge."""
        t_ready = self._clock()
        self.wait_until(lambda i: i["TriggerReady"], ready_timeout_s, "TriggerReady")
        ready_ms = round((self._clock() - t_ready) * 1000.0, 2)
        trig = self.trigger(part_seq, variant=variant, part_id=part_id, wait_ready_s=None)
        rec = CycleRecord(trig.part_seq, trig.accepted, ready_wait_ms=ready_ms, trigger_ack_ms=trig.ack_ms,
                          errors=[trig.error] if trig.error else [])
        if not trig.accepted:
            return rec
        res = self.wait_result(trig.part_seq)
        rec.trigger_result_ms = round((res.t_valid - trig.t0) * 1000.0, 2)
        rec.ack_drop_ms = self.ack()
        rec.cycle_ms = round((self._clock() - trig.t0) * 1000.0, 2)
        rec.inspection_id, rec.verdict, rec.total_code = res.inspection_id, res.verdict, res.total_code
        rec.echo, rec.echo_ok, rec.device_cycle_ms, rec.fail_mask = (res.part_seq_echo, res.echo_ok,
                                                                     res.device_cycle_ms, res.fail_mask)
        rec.errors += res.errors
        return rec

    def fault_reset(self, hold_max_s: float = 2.0) -> dict[str, Any]:
        """FaultReset held until Fault = 0 or 2 s (4.1.5 F); clears the AOI fault. Persisting causes stay."""
        self.aoi_fault = None
        t0 = self._clock()
        self._edge("FaultReset", "F: FaultReset (clears faults whose cause is gone)")
        time.sleep(FAULT_RESET_MIN_HOLD_S)
        try:
            inp, _ = self.wait_until(lambda i: not i["Fault"] and not i["Warning"] and not i["MissedTrigger"],
                                     max(0.0, hold_max_s - FAULT_RESET_MIN_HOLD_S), "Fault cleared")
        except PlcTimeout:
            inp = self.inputs
        held = round((self._clock() - t0) * 1000.0, 1)
        self.set("F: drop FaultReset", FaultReset=False)
        out = {"cleared": not inp["Fault"], "fault_code": inp["FaultCode"], "held_ms": held,
               "warning": inp["WarningCode"], "missed_trigger": inp["MissedTrigger"]}
        state = "cleared" if out["cleared"] else "still active: " + describe("FaultCode", inp["FaultCode"])
        self.trace.note(f"fault reset {state}", kind="aoi", direction="PLC", tag="fault reset", value=inp["FaultCode"])
        return out

    def set_test_mode(self, on: bool = True) -> None:
        self.set("TestMode " + ("on: results are flagged test" if on else "off"), TestMode=bool(on))

    def set_challenge_mode(self, on: bool = True, part_id: int = 0) -> None:
        self.set("ChallengeMode " + (f"on, part {part_id}" if on else "off"), ChallengeMode=bool(on),
                 ChallengePartID=int(part_id) if on else 0)

    def status(self) -> dict[str, Any]:
        """Client-side state for summaries."""
        return {"host": self.host, "port": self.port, "connected": self.connected,
                "heartbeat_running": self.heartbeat_running, "plc_heartbeat": self._out.get("PLC_Heartbeat", 0),
                "hb_period_ms": round(self.hb_period_s * 1000.0, 1), "hb_writes": self.hb_writes,
                "writes": self.writes, "polls": self.polls, "aoi_fault": self.aoi_fault, "program": self.program,
                "approved": {str(k): format_signature(v) for k, v in self.approved.items()},
                "max_echo_lag_counts": self.max_echo_lag,
                "max_vision_heartbeat_gap_ms": round(self.max_vision_hb_gap_ms, 1),
                "comm_errors": self.comm_errors[-10:]}
