"""Challenge-part ("red rabbit") verification, IATF 16949 section 10.2.4 (lane 10 4.1.8, lane 08 2.4.6, QA 13).

* Catalogue = the active program's challenge_parts (versioned with the program).
* Due rules (each listed in status()["why"]): start of each shift (default 06:00, 14:00, 22:00 local), program
  activation or PLC program change, any camera-binding change of the program's roles (and bindings still in
  CALIBRATED/CHALLENGED), N hours since the last pass (default 8), and "never passed" for this revision.
* A part passes only if the total matches (red rabbit: NG, golden master: OK) *and* every expected check has its
  expected status: each red rabbit must be rejected for *its* reason, not just any reason.
* Only live, production-mode triggers on production frames count toward the requirement. Stored-image or test runs
  are recorded as practice (counts = False). When every catalogue part has a counting pass since the due point,
  the requirement clears and the program's bindings are promoted CALIBRATED -> CHALLENGED -> VERIFIED.
* A counting FAIL latches fault 6002 on the station (held; only an app user can clear it, not the PLC).
"""
from __future__ import annotations

import re
import threading
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from ..model.camera import BindingState
from ..model.program import ChallengePartSpec, Program, format_signature
from ..model.results import InspectionResult
from ..model.status import ToolStatus, TotalStatus
from ..store.db import KV_ACTIVE_PROGRAM, KV_LAST_ACTIVATION, Store, iso, parse_ts, utc_now
from .services import ServiceError

KV_LAST_PASS = "challenge.last_pass"
KV_PROMOTED = "challenge.promoted"
KV_POLICY = "challenge.policy"
DEFAULT_SHIFT_STARTS = ("06:00", "14:00", "22:00")
DEFAULT_INTERVAL_H = 8.0
DUE_SOON_MIN = 30
_NOT_JUDGED = (TotalStatus.NONE, TotalStatus.NOT_EVALUATED, TotalStatus.TIMEOUT, TotalStatus.ABORTED)


def _parse_shifts(values: Any) -> list[tuple[int, int]]:
    out = []
    for v in values or []:
        hh, mm = str(v).strip().split(":")
        h, m = int(hh), int(mm)
        if not (0 <= h < 24 and 0 <= m < 60):
            raise ValueError(f"invalid shift start {v!r}")
        out.append((h, m))
    return sorted(set(out))


def _status_name(enum_cls: Any, value: Any) -> str:
    try:
        return enum_cls(int(value)).name
    except (TypeError, ValueError):
        return str(value)


def part_number(part_id: str) -> int | None:
    """Numeric part of a challenge id ("CH-101" -> 101): what the PLC writes into ChallengePartID."""
    digits = re.findall(r"\d+", part_id or "")
    return int(digits[-1]) if digits else None


class ChallengeServiceImpl:
    """ChallengeService Protocol implementation; registers itself with the station (gating and judgement)."""

    def __init__(self, settings: Any, store: Store, audit: Any, station: Any, programs: Any, fleet: Any,
                 library: Any = None, *, shift_starts: list[str] | tuple[str, ...] | None = None,
                 interval_hours: float | None = None, clock: Callable[[], datetime] | None = None) -> None:
        self._settings = settings
        self._station_id = str(getattr(settings, "station_id", "station-1"))
        self._store = store
        self._audit = audit
        self._station = station
        self._programs = programs
        self._fleet = fleet
        self._library = library
        self._clock = clock or utc_now
        self._lock = threading.RLock()
        policy = store.kv_get(KV_POLICY) or {}
        self._shifts = _parse_shifts(shift_starts if shift_starts is not None
                                     else policy.get("shift_starts", DEFAULT_SHIFT_STARTS))
        self._interval = timedelta(hours=float(interval_hours if interval_hours is not None
                                               else policy.get("interval_hours", DEFAULT_INTERVAL_H)))
        attach = getattr(station, "attach_challenges", None)
        if callable(attach):
            attach(self)

    # ------------------------------------------------------------------ policy
    def policy(self) -> dict[str, Any]:
        return {"shift_starts": [f"{h:02d}:{m:02d}" for h, m in self._shifts],
                "interval_hours": self._interval.total_seconds() / 3600.0}

    def set_policy(self, user: str, *, shift_starts: list[str] | None = None,
                   interval_hours: float | None = None) -> dict[str, Any]:
        """Control-plan settings (audited). An interval <= 0 is refused: it would disable the time rule."""
        with self._lock:
            shifts = _parse_shifts(shift_starts) if shift_starts is not None else self._shifts
            hours = float(interval_hours) if interval_hours is not None else self._interval.total_seconds() / 3600
            if hours <= 0:
                raise ServiceError("invalid-policy", "The challenge interval must be positive.",
                                   "Enter the control-plan interval in hours (e.g. 8).")
            old = self.policy()
            self._shifts, self._interval = shifts, timedelta(hours=hours)
            new = self.policy()
            with self._store.transaction():
                self._store.kv_set(KV_POLICY, new)
                self._audit.log("challenge.policy", user, {"from": old, "to": new})
            return new

    # ------------------------------------------------------------------ helpers
    def _active_program(self) -> Program | None:
        number = self._store.kv_get(KV_ACTIVE_PROGRAM)
        if number is None:
            return None
        try:
            return self._programs.get(int(number))
        except ServiceError:
            return None

    def _find_part(self, program: Program, part_id: str | None) -> ChallengePartSpec | None:
        if not part_id:
            return None
        key = str(part_id).strip().casefold()
        return next((p for p in program.challenge_parts if p.id.casefold() == key), None)

    def part_for_number(self, number: int) -> str | None:
        """Challenge id in the active catalogue whose numeric part equals number (PLC ChallengePartID)."""
        program = self._active_program()
        if program is None:
            return None
        return next((p.id for p in program.challenge_parts if part_number(p.id) == int(number)), None)

    def _shift_times(self, now: datetime) -> tuple[datetime | None, datetime | None]:
        """(last shift start <= now, next shift start > now), computed in local wall-clock time."""
        if not self._shifts:
            return None, None
        local = now.astimezone()
        cands = []
        for d in (local.date() - timedelta(days=1), local.date(), local.date() + timedelta(days=1)):
            for h, m in self._shifts:
                cands.append(datetime(d.year, d.month, d.day, h, m).astimezone())
        past = [c for c in cands if c <= local]
        future = [c for c in cands if c > local]
        return (max(past).astimezone(timezone.utc) if past else None,
                min(future).astimezone(timezone.utc) if future else None)

    def _last_pass(self, program: Program) -> dict[str, Any] | None:
        lp = self._store.kv_get(KV_LAST_PASS)
        if not lp or int(lp.get("program", -1)) != program.number or int(lp.get("revision", -1)) != \
                program.revision or int(lp.get("signature", 0)) != program.plc_signature():
            return None
        return lp

    def _due_state(self, program: Program) -> dict[str, Any]:
        now = self._clock().astimezone(timezone.utc)
        lp = self._last_pass(program)
        lp_ts = parse_ts(lp["ts"]) if lp else None
        events: list[tuple[datetime | None, str, str]] = []
        last_shift, next_shift = self._shift_times(now)
        if last_shift is not None:
            events.append((last_shift, "shift_start",
                           f"Shift started at {last_shift.astimezone().strftime('%H:%M')}"))
        act = self._store.kv_get(KV_LAST_ACTIVATION)
        if act and int(act.get("number", -1)) == program.number and parse_ts(act.get("ts")):
            events.append((parse_ts(act["ts"]), "program_change", f"Program {program.number} rev "
                           f"{act.get('revision')} activated at {parse_ts(act['ts']).astimezone():%Y-%m-%d %H:%M}"))
        promoted = self._store.kv_get(KV_PROMOTED) or {}
        pending_bindings = []
        for cam in program.cameras:
            try:
                b = self._fleet.binding(self._station_id, cam.role)
            except Exception:  # noqa: BLE001 - the station reports camera problems; not a due rule
                continue
            if b is None:
                continue
            ts = parse_ts(b.updated_at) if b.updated_at else None
            state = BindingState(b.state)
            if state in (BindingState.CALIBRATED, BindingState.CHALLENGED):
                pending_bindings.append((ts, "binding", f"Camera {b.serial} on role '{cam.role}' is {state.value}: "
                                         "a challenge pass is needed to verify it"))
            elif ts is not None and promoted.get(b.key) != b.updated_at:
                events.append((ts, "binding", f"Camera binding for role '{cam.role}' changed at "
                               f"{ts.astimezone():%Y-%m-%d %H:%M}"))
        if lp_ts is not None and lp_ts + self._interval <= now:
            events.append((lp_ts + self._interval, "interval",
                           f"{self._interval.total_seconds() / 3600:g} h since the last challenge pass"))
        if lp_ts is None:
            why = [e for e in events if e[0] is None or e[0] <= now]
            why.insert(0, (None, "never", f"No challenge pass recorded for program {program.number} rev "
                           f"{program.revision}"))
        else:
            why = [e for e in events if e[0] is not None and lp_ts < e[0] <= now]
        why.extend(pending_bindings)
        if not program.challenge_parts:
            why.append((None, "no_parts", f"Program {program.number} rev {program.revision} defines no challenge "
                        "parts (Program Studio > Challenge parts)"))
        stamps = [e[0] for e in why if e[0] is not None]
        window_start = max(stamps) if stamps else lp_ts      # None: every counting pass of this revision counts
        next_due = None
        if not why:
            cands = [t for t in (next_shift, lp_ts + self._interval if lp_ts else None) if t is not None]
            next_due = min(cands) if cands else None
        return {
            "required": bool(why),
            "why": [{"reason": r, "text": t, "since": iso(ts) if ts else None} for ts, r, t in why],
            "window_start": iso(window_start) if window_start else None,
            "last_pass": lp,
            "next_due": iso(next_due) if next_due else None,
            "due_soon": bool(next_due and next_due - now <= timedelta(minutes=DUE_SOON_MIN)),
        }

    def _window_passes(self, program: Program, window_start: str | None) -> dict[str, dict[str, Any]]:
        """part id -> newest counting PASS record of this program revision since window_start."""
        out: dict[str, dict[str, Any]] = {}
        for rec in self._store.challenge_list(1000, program=program.number, since=window_start, counts_only=True):
            if int(rec["revision"]) != program.revision or int(rec["signature"]) != program.plc_signature():
                continue
            if rec["outcome"] == "PASS":
                out.setdefault(str(rec["part_id"]).casefold(), rec)
        return out

    # ------------------------------------------------------------------ Protocol
    def due(self) -> dict[str, Any]:
        """Light status for station gating: {"required", "why", "window_start", "next_due", "due_soon"}."""
        program = self._active_program()
        if program is None:
            return {"required": False, "why": [], "window_start": None, "next_due": None, "due_soon": False}
        return self._due_state(program)

    def status(self) -> dict[str, Any]:
        program = self._active_program()
        base = {"policy": self.policy(), "failed": any(int(f["code"]) == 6002 for f in self._station.faults())
                if hasattr(self._station, "faults") else False}
        if program is None:
            return {**base, "required": False, "why": [], "program": None, "parts": [], "last_pass": None,
                    "next_due": None, "window_start": None, "due_soon": False}
        state = self._due_state(program)
        if state["required"]:
            passes = self._window_passes(program, state["window_start"])
        else:       # the window that the last pass closed is still current: show the records that closed it
            ids = set((state["last_pass"] or {}).get("records", []))
            passes = {str(r["part_id"]).casefold(): r for r in self._store.challenge_list(500, program=program.number)
                      if r["id"] in ids}
        return {**base, **state,
                "program": {"number": program.number, "revision": program.revision, "name": program.name,
                            "signature_hex": format_signature(program.plc_signature())},
                "parts": self._parts(program, passes)}

    def _parts(self, program: Program, passes: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        recent = self._store.challenge_list(500, program=program.number)
        out = []
        for p in program.challenge_parts:
            last = next((r for r in recent if str(r["part_id"]).casefold() == p.id.casefold()), None)
            out.append({
                "id": p.id, "number": part_number(p.id), "description": p.description, "storage": p.storage,
                "variant": p.variant, "expected_total": p.expected_total,
                "expected_name": _status_name(TotalStatus, p.expected_total),
                "expected_checks": {k: _status_name(ToolStatus, v) for k, v in p.expected_checks.items()},
                "passed_in_window": p.id.casefold() in passes,
                "last": None if last is None else {k: last.get(k) for k in (
                    "ts", "outcome", "inspection_id", "counts", "user", "method", "id")},
            })
        return out

    def catalogue(self, program_number: int) -> list[dict[str, Any]]:
        program = self._programs.get(int(program_number))
        return self._parts(program, {})

    def records(self, limit: int = 50) -> list[dict[str, Any]]:
        return self._store.challenge_list(limit)

    def run(self, part_id: str, user: str, image_id: str | None = None) -> dict[str, Any]:
        """Run one challenge part live (station trigger) or on a stored image (practice only)."""
        program = self._active_program()
        if program is None:
            raise ServiceError("no-program", "No program is active on this station.",
                               "Activate the program before running challenge parts.")
        part = self._find_part(program, part_id)
        if part is None:
            raise ServiceError("unknown-part", f"Challenge part {part_id} is not in the catalogue of program "
                               f"{program.number} rev {program.revision}.",
                               "Pick a part from the catalogue on the Challenge page.")
        if image_id:
            roles = [c.role for c in program.cameras]
            if len(roles) != 1:
                raise ServiceError("multi-camera", "Stored-image challenge runs need one image per camera role.",
                                   "Run the challenge live on the station instead.")
            result = self._station.run_on_images(program.number, {roles[0]: image_id}, revision=program.revision,
                                                 source="challenge-image", challenge_part=part.id, user=user)
        else:
            result = self._station.trigger(source="challenge", challenge_part=part.id, user=user)
        rec = next((r for r in self._store.challenge_list(20) if r.get("inspection_id") == result.inspection_id),
                   None)
        if rec is not None:
            return rec
        return {"part_id": part.id, "inspection_id": result.inspection_id, "outcome": "NOT_EVALUATED",
                "actual_total": int(result.total), "counts": False,
                "message": "The station did not judge this challenge run; see the inspection result."}

    # ------------------------------------------------------------------ station hooks
    def evaluate(self, program: Program, result: InspectionResult) -> dict[str, Any]:
        """Compare actual vs expected; returns the total to report (7 pass / 8 fail, or the not-judged total)."""
        part = self._find_part(program, result.challenge_part)
        actual = TotalStatus(int(result.total))
        base = {"part_id": result.challenge_part, "actual_total": int(actual), "actual_name": actual.name,
                "checks": [], "warnings": []}
        if part is None:
            return {**base, "total": int(TotalStatus.NOT_EVALUATED), "outcome": "NOT_EVALUATED",
                    "expected_total": 0, "expected_name": "UNKNOWN",
                    "message": f"Challenge part {result.challenge_part} is not in the catalogue of program "
                               f"{program.number} rev {program.revision}"}
        expected = int(part.expected_total)
        base.update(part_id=part.id, expected_total=expected, expected_name=_status_name(TotalStatus, expected))
        if actual in _NOT_JUDGED:
            return {**base, "total": int(actual), "outcome": "NOT_EVALUATED",
                    "message": "The inspection could not be evaluated; the challenge is not judged"}
        statuses = {t.tool_id: int(t.status) for t in result.tools}
        checks = []
        for tool_id, exp in part.expected_checks.items():
            act = statuses.get(tool_id)
            checks.append({"tool_id": tool_id, "expected": _status_name(ToolStatus, exp),
                           "actual": _status_name(ToolStatus, act) if act is not None else "MISSING",
                           "ok": act is not None and act == int(exp)})
        passed = int(actual) == expected and all(c["ok"] for c in checks)
        warnings = []
        if expected == int(TotalStatus.NG) and not part.expected_checks:
            warnings.append("No expected checks defined: any NG passes this red rabbit")
        failing = next((t for t in result.tools if t.tool_id == result.first_fail), None)
        return {**base, "checks": checks, "warnings": warnings,
                "total": int(TotalStatus.CHALLENGE_PASS if passed else TotalStatus.CHALLENGE_FAIL),
                "outcome": "PASS" if passed else "FAIL",
                "message": failing.message if failing is not None else ""}

    def commit(self, result: InspectionResult, evaluation: dict[str, Any], *, user: str,
               counts: bool) -> dict[str, Any]:
        """Persist the challenge record (with evidence paths) and apply its consequences."""
        method = "image" if any(s.startswith("library:") for s in result.camera_serials.values()) else "live"
        record = {
            "ts": result.finished_at or iso(self._clock()), "part_id": evaluation.get("part_id") or "",
            "program": result.program_number, "revision": result.program_revision,
            "signature": result.program_signature, "signature_hex": format_signature(result.program_signature),
            "user": user, "inspection_id": result.inspection_id, "outcome": evaluation["outcome"],
            "expected_total": int(evaluation.get("expected_total", 0)),
            "actual_total": int(evaluation.get("actual_total", 0)),
            "counts": bool(counts and evaluation["outcome"] != "NOT_EVALUATED"), "method": method,
            "mode": getattr(self._station, "mode", ""), "source": result.source,
            "checks": evaluation.get("checks", []), "warnings": evaluation.get("warnings", []),
            "message": evaluation.get("message", ""), "evidence": dict(result.evidence),
        }
        with self._lock:
            with self._store.transaction():
                record["id"] = self._store.challenge_add(record)
                self._audit.log("challenge.run", user, {k: record[k] for k in (
                    "id", "part_id", "program", "revision", "signature_hex", "inspection_id", "outcome",
                    "counts", "method")})
            if record["counts"] and record["outcome"] == "FAIL":
                self._on_fail(record, user)
            elif record["counts"] and record["outcome"] == "PASS":
                self._check_window(result, user)
        return record

    def _on_fail(self, record: dict[str, Any], user: str) -> None:
        lp = self._store.kv_get(KV_LAST_PASS)
        since = parse_ts(lp["ts"]).astimezone().strftime("%Y-%m-%d %H:%M") if lp else "the last recorded pass"
        raise_fault = getattr(self._station, "raise_fault", None)
        if callable(raise_fault):
            raise_fault(6002, f"Challenge part {record['part_id']} failed",
                        f"Reaction plan: contain all parts since the last passed challenge ({since}); call Quality "
                        "and Engineering; do not run", source="challenge", plc_reset=False, user=user,
                        details={"record": record["id"], "inspection_id": record["inspection_id"]})

    def _check_window(self, result: InspectionResult, user: str) -> None:
        program = self._active_program()
        if program is None or program.number != result.program_number or program.revision != \
                result.program_revision or program.plc_signature() != result.program_signature:
            return
        state = self._due_state(program)
        if not state["required"] or not program.challenge_parts:
            return
        passes = self._window_passes(program, state["window_start"])
        if any(p.id.casefold() not in passes for p in program.challenge_parts):
            return
        now = iso(self._clock())
        last_pass = {"ts": now, "program": program.number, "revision": program.revision,
                     "signature": program.plc_signature(), "user": user,
                     "records": [passes[p.id.casefold()]["id"] for p in program.challenge_parts]}
        with self._store.transaction():
            self._store.kv_set(KV_LAST_PASS, last_pass)
            self._audit.log("challenge.window_passed", user, {**last_pass, "why": state["why"]})
        self._promote_bindings(program, user)

    def _promote_bindings(self, program: Program, user: str) -> None:
        """CALIBRATED -> CHALLENGED -> VERIFIED for the program's roles; remembers our own updates so they are not
        mistaken for a binding change that makes the challenge due again."""
        for cam in program.cameras:
            b = self._fleet.binding(self._station_id, cam.role)
            if b is None:
                continue
            state = BindingState(b.state)
            if state == BindingState.CALIBRATED:
                b = self._fleet.set_binding_state(self._station_id, cam.role, BindingState.CHALLENGED,
                                                  "challenge parts passed", user)
                state = BindingState(b.state)
            if state == BindingState.CHALLENGED:
                b = self._fleet.set_binding_state(self._station_id, cam.role, BindingState.VERIFIED,
                                                  "challenge window passed", user)
                self._audit.log("challenge.binding_verified", user, {"role": cam.role, "serial": b.serial})
            self._store.kv_update(KV_PROMOTED, lambda cur, k=b.key, ts=b.updated_at: {**(cur or {}), k: ts}, {})

    # ------------------------------------------------------------------ PLC helpers
    def last_pass_age_min(self) -> int:
        lp = self._store.kv_get(KV_LAST_PASS)
        if not lp:
            return -1
        return max(0, int((self._clock() - parse_ts(lp["ts"])).total_seconds() // 60))

    def last_result_code(self) -> int:
        recs = self._store.challenge_list(1, counts_only=True)
        if not recs:
            return 0
        return {"PASS": int(TotalStatus.CHALLENGE_PASS), "FAIL": int(TotalStatus.CHALLENGE_FAIL)}.get(
            recs[0]["outcome"], int(TotalStatus.NOT_EVALUATED))
