"""Station runtime: state machine, readiness gating and trigger -> exactly one stored result.

Lane 08 sections 2.2.1 and 4.4, lane 10 sections 2.6 and 4.1, QA lane 13 section 3. Rules (fail closed):
* Every accepted trigger stores exactly one InspectionResult, whatever happens (camera error, engine exception,
  evidence failure). Station-level failures are reported as NOT_EVALUATED with a pseudo tool "_station" whose
  message/action carry the reason, so the operator always sees *why*.
* Modes: "production" (the PLC triggers; only approved programs on verified industrial cameras pass parts) and
  "test" (setting up and trying parts on the real cameras, USB and network cameras included; the PLC and the
  software trigger both work and every result is a TEST result). Only production-mode, non-test, non-challenge
  results count as production and can pass a part. Older names are accepted as input: run -> production,
  setup / simulation -> test.
* In production mode a production trigger while not ready yields NOT_EVALUATED with the not-ready reasons; it never
  grabs, never runs tools and never passes.
* Not-ready reasons are computed live and carry the lane 10 fault code and NotReadyReasons bit, so the web
  diagnostics page and the PLC interface explain the same thing with the same numbers.
"""
from __future__ import annotations

import logging
import threading
import time
from types import SimpleNamespace
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from pathlib import Path
from typing import Any

import numpy as np

from ..acquisition.base import Frame, FrameStatus
from ..model.camera import BindingState, CameraProfile
from ..model.program import Program, ROISpec, format_signature
from ..model.required_checks import config_errors, required_checks, result_errors
from ..model.results import InspectionResult, ToolResult
from ..model.status import ToolStatus, TotalStatus
from ..plc.map import (NR_CAMERA, NR_CHALLENGE, NR_FAULT, NR_HEARTBEAT, NR_OFFLINE, NR_PROGRAM, NR_SETTINGS,
                       NR_STARTING, NR_STORAGE, fault)
from ..store.codec import to_jsonable
from ..store.db import (KV_ACTIVE_PROGRAM, KV_COUNTERS, KV_FAULTS, KV_LAST_ACTIVATION, KV_MODE, KV_TEST_COUNTERS,
                        Store, iso, utc_now)
from .aim import (AimShooter, aimed_roles, closeup_overlap, focus_with_move, home_ahead, off_target, overview_program,
                  quick_focus, target_ok, target_point)
from .autoselect import AutoSelect
from .autotrigger import AutoTrigger
from .evidence import BackgroundEvidence, EvidenceWriter, overlay_path
from .services import ServiceError

log = logging.getLogger(__name__)

STATION_TOOL_ID = "_station"
KV_TRIAL = "station.trial_program"   # setup / trial: {number, revision, user, ts, state}
KV_TRIAL_ENDED = "station.trial_ended"   # OPSFIX: the trial a switch to Production ended (Run screen notice)
KV_EVIDENCE_AFTER = "station.evidence_after"   # "Save pictures after the result" (lane SPEED2), default off
FAULT_PICTURE_NOT_SAVED = 5004
KV_IMAGING_PIN = "station.imaging_pin"   # lane PIN: serial -> imaging settings the station last left on that camera
PIN_CLEARED = "_cleared"                 # lane PIN2: in that memory: settings were changed by hand on the Cameras page
PIN_RETRY_S = 5.0                        # a camera that did not take its settings: retried this often (status poll)
PIN_RETRY_LOST_S = 120.0                 # ... but with nothing changed only this often, and only for outside changes
MODES = ("production", "test")
MODE_ALIASES = {"run": "production", "setup": "test", "simulation": "test", "trial": "test"}
DEFAULT_MODE = "test"           # a fresh install stays out of production until someone deliberately selects it


def normalise_mode(mode: Any) -> str:
    """Canonical mode name, "production" or "test"; older names (run / setup / simulation) are accepted."""
    m = str(mode or "").strip().lower()
    return MODE_ALIASES.get(m, m)
CYCLE_WINDOW = 200
PRODUCTION, CHALLENGE, ENGINEERING = "production", "challenge", "engineering"
# ServiceError codes raised by load_program -> lane 10 fault codes (used by the PLC interface)
LOAD_FAULTS = {"program-not-found": 3001, "program-not-approved": 3002, "signature-mismatch": 3003,
               "program-incomplete": 3004}


class StationState(str, Enum):
    INITIALIZING = "INITIALIZING"
    NOT_READY = "NOT_READY"
    READY = "READY"
    BUSY = "BUSY"
    FAULT = "FAULT"


@dataclass(frozen=True)
class Reason:
    """One not-ready reason: lane 10 fault code (0 = mode/status, no fault), NotReadyReasons bit, text, action."""
    code: int
    bit: int
    text: str
    action: str = ""
    role: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"code": self.code, "bit": self.bit, "text": self.text, "action": self.action}
        if self.role:
            d["role"] = self.role
        return d


def reason(code: int, bit: int, text: str, action: str | None = None, role: str | None = None) -> Reason:
    """Reason with the corrective action from the fault table unless one is given."""
    return Reason(code, bit, text, action if action is not None else (fault(code).action if code else ""), role)


@dataclass
class _Run:
    """Bookkeeping for one trigger or replay while its result is being built."""
    iid: int
    started: str
    t0: float
    day: date
    part_seq: int
    variant: int
    is_test: bool
    challenge_part: str | None
    source: str
    context: dict[str, str] = field(default_factory=dict)
    triggered: bool = True
    serials: dict[str, str] = field(default_factory=dict)
    hashes: dict[str, str] = field(default_factory=dict)
    timings: dict[str, float] = field(default_factory=dict)
    live_ok: bool = False
    identified: bool = False       # auto-select already decided for this trigger (re-grab after a switch)
    phase1: Any = None             # (program, {tool id: result}) of the aim target search, reused by _execute
    closeups: list[Any] = field(default_factory=list)   # closeup_overlap: (role, thread, outcome) analysed early


def _settings_key(cam: Any) -> str:
    """A camera role's stored settings as one comparable value. A draft is edited in place (same number and
    revision), so the profile cache must also notice a changed exposure (2026-11-22: an exposure edit on a draft ran
    the next trigger with the old exposure, and the result recorded the old settings hash)."""
    return repr((cam.imaging_class, sorted(cam.features.items()), sorted(cam.strobe.items())))


def _focus_overshoot(program: Program, cam: Any) -> int:
    """How far above its manual overview focus a camera role is sent before coming down onto it: the largest focus
    overshoot of the program's aimed shots taken with that camera (0 = the focus is written directly)."""
    focus = cam.features.get("Focus")
    if isinstance(focus, bool) or not isinstance(focus, (int, float)):
        return 0
    if str(cam.features.get("FocusAuto", "Off")).strip().lower() not in ("off", "false", "0", "manual"):
        return 0
    return max((int(c.aim.focus_overshoot or 0) for c in program.cameras
                if c.aim is not None and c.aim.camera_role == cam.role), default=0)


FOCUS_LAND_S = 4.0       # at most this long for a PTZ camera's focus to reach a value written on its own
MOTION_KEYS = ("Pan", "Tilt", "Zoom", "Focus")
# Lane CAM2: keys a station default may never write under a program (they move the camera, or the program decides them)
_DEFAULT_NEVER = frozenset({"Pan", "Tilt", "Zoom", "Roll", "Iris", "GevSCPSPacketSize", "GevSCPD",
                            "DeviceLinkThroughputLimit"})
_GEOMETRY = frozenset({"Width", "Height", "OffsetX", "OffsetY"})


def _feature_group(name: str) -> str:
    """Settings that belong together (ExposureTime / ExposureAuto, Gain / GainAuto, Focus / FocusAuto, white balance,
    the picture area): when a program sets one of them, the station default supplies none of that group, so an auto
    mode from the default can never block the program's own value."""
    if name in _GEOMETRY:
        return "geometry"
    n = name
    for prefix in ("BalanceWhite", "BalanceRatio", "WhiteBalance"):
        if n.startswith(prefix):
            return "whitebalance"
    changed = True
    while changed:
        changed = False
        for suffix in ("Selector", "Auto", "Abs", "Raw", "Mode", "Time"):
            if n.endswith(suffix) and len(n) > len(suffix):
                n = n[: -len(suffix)]
                changed = True
    return n


def default_part(program_features: dict[str, Any], default_features: dict[str, Any]) -> dict[str, Any]:
    """The station default's settings a program role does not set itself (lane CAM2).

    applied profile = station default overlaid with the program's own settings: the default part is written first, the
    program's own settings last (unchanged, so their read-back, mismatch check and settings hash are exactly as
    before). Never in the default part: pan / tilt / zoom (and focus on a program that moves the camera), network keys,
    and any group of settings the program sets one member of."""
    moving = any(k in program_features for k in ("Pan", "Tilt", "Zoom"))
    groups = {_feature_group(k) for k in program_features}
    out: dict[str, Any] = {}
    for k, v in (default_features or {}).items():
        if k in program_features or k in _DEFAULT_NEVER or _feature_group(k) in groups:
            continue
        if moving and k in ("Focus", "FocusAuto"):
            continue
        out[k] = v
    return out


def _motion_keys(features: dict[str, Any], read_back: Any) -> list[str]:
    """Pan/Tilt/Zoom/Focus settings of a profile that the camera really has (it reads them back). A fixed camera
    bound to a PTZ program's role reports them unsupported (USB: read_back["_unsupported"]) or unreadable (GenICam:
    None): nothing moves, so there is nothing to wait for. No read-back at all (a fake or an older driver): every
    requested key counts, as before."""
    wanted = [k for k in MOTION_KEYS if k in features]
    if not wanted or not isinstance(read_back, dict) or not read_back:
        return wanted
    unsupported = {str(k) for k in (read_back.get("_unsupported") or [])}
    return [k for k in wanted if k not in unsupported and read_back.get(k) is not None]


def _focus_close(got: Any, value: Any) -> bool:
    """True when a focus read back is the value asked for (the camera reports 14899 for 14900)."""
    try:
        return abs(float(got) - float(value)) <= max(3.0, 0.001 * abs(float(value)))
    except (TypeError, ValueError):
        return False


def _fleet_epoch(fleet: Any, serial: str) -> Any:
    """fleet.camera_epoch(serial): changes whenever the camera was reopened (lane PIN); None: unknown / not open."""
    fn = getattr(fleet, "camera_epoch", None)
    if not callable(fn):
        return None
    try:
        return fn(serial)
    except Exception:  # noqa: BLE001
        return None


def _short(value: Any) -> str:
    """A setting value in a sentence (5000.0 -> 5000, 2.25 -> 2.25)."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, float):
        return f"{value:.4g}"
    return str(value)


def _ms(t0: float) -> float:
    return round((time.perf_counter() - t0) * 1000.0, 2)


def _cycle_stats(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"n": 0, "p50": None, "p95": None, "max": None}
    arr = np.asarray(values, dtype=np.float64)
    return {"n": int(arr.size), "p50": round(float(np.percentile(arr, 50)), 1),
            "p95": round(float(np.percentile(arr, 95)), 1), "max": round(float(arr.max()), 1)}


def _counters_view(raw: dict[str, Any] | None) -> dict[str, Any]:
    c = dict(raw or {})
    total = int(c.get("total", 0))
    view = {k: int(c.get(k, 0)) for k in ("total", "ok", "ng", "not_evaluated", "timeout", "aborted",
                                          "challenge_pass", "challenge_fail")}
    view["yield_pct"] = round(100.0 * view["ok"] / total, 2) if total else None
    view["cycle_max_ms"] = round(float(c.get("cycle_max_ms", 0.0)), 1)
    view["cycle_avg_ms"] = round(float(c.get("cycle_sum_ms", 0.0)) / total, 1) if total else 0.0
    view["since"] = c.get("since")
    return view


class StationServiceImpl:
    """StationService Protocol implementation (plus hooks used by the PLC interface and challenge service)."""

    def __init__(self, settings: Any, fleet: Any, programs: Any, store: Store, audit: Any, engine: Any,
                 library: Any, challenges: Any = None, *, clock: Callable[[], datetime] | None = None,
                 evidence: EvidenceWriter | None = None) -> None:
        self._initialized = False
        self._settings = settings
        self._station_id = str(getattr(settings, "station_id", "station-1"))
        self._fleet = fleet
        self._programs = programs
        self._store = store
        from .shadow import ShadowPilot

        self._shadow = ShadowPilot(store)
        self._audit = audit
        self._engine = engine
        self._library = library
        self._clock = clock or utc_now
        self._evidence = evidence or EvidenceWriter(Path(settings.data_dir))
        self._evidence_bg = BackgroundEvidence(self._evidence, self._picture_not_saved)
        self._aim = AimShooter(fleet, self._station_id, models=self._ptz_model)   # aimed shots (CameraRole.aim)
        self.auto_select = AutoSelect(store, audit, programs)   # optional program identification on trigger
        self._lock = threading.RLock()          # in-memory state below
        self._trigger_lock = threading.Lock()   # held for a whole trigger: BUSY
        self._listeners: list[Callable[[str, dict[str, Any]], None]] = []
        self._plc_health: Callable[[], bool | None] | None = None
        self._challenges: Any = None
        self._busy = False
        self._abort = threading.Event()
        self._pool: ThreadPoolExecutor | None = None
        self._pending_grabs: dict[str, Future[Frame]] = {}
        self._cycle: deque[float] = deque(store.recent_cycle_times(CYCLE_WINDOW), maxlen=CYCLE_WINDOW)
        last = store.query_results(1)
        self._last: dict[str, Any] | None = self._summary(last[0]) if last else None
        stored = store.kv_get(KV_MODE, DEFAULT_MODE)
        mode = normalise_mode(stored)
        self._mode = mode if mode in MODES else DEFAULT_MODE
        if stored != self._mode:            # older installs stored run / setup / simulation
            with store.transaction():
                store.kv_set(KV_MODE, self._mode)
            log.info("station mode %r migrated to %r", stored, self._mode)
        if challenges is not None:
            self.attach_challenges(challenges)
        self.auto_trigger = AutoTrigger(self, Path(settings.data_dir))   # hands-free trigger, Test mode, off at start
        self._initialized = True

    # ------------------------------------------------------------------ wiring
    @property
    def station_id(self) -> str:
        return self._station_id

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._busy

    def _trigger_source(self) -> str:
        """What starts inspections now (bottom status bar)."""
        if self._mode == "production":
            return "PLC"
        at = getattr(self, "auto_trigger", None)
        if at is not None and at.status().get("enabled"):
            return "Automatic (part in holder) + F5"
        return "Software (F5) + PLC"

    def watch_role(self) -> str:
        """The camera role the automatic trigger watches: the selected program's first role without aimed shots."""
        try:
            program, _ = self._resolve_program()
        except Exception:  # noqa: BLE001
            program = None
        for cam in (program.cameras if program is not None else []):
            if cam.aim is None:
                return cam.role
        return "main"

    def attach_challenges(self, challenges: Any) -> None:
        """Challenge service hooks: due() for gating, evaluate()/commit() for challenge triggers."""
        self._challenges = challenges

    def set_plc_health(self, fn: Callable[[], bool | None] | None) -> None:
        """fn() -> None when no PLC owns the interface, True when its heartbeat is alive, False when lost."""
        self._plc_health = fn

    def add_listener(self, fn: Callable[[str, dict[str, Any]], None]) -> Callable[[], None]:
        """fn(event, payload) for "status", "result" and "acquired"; payloads are JSON-ready dicts.
        Called on the trigger thread: listeners must be quick. Returns an unsubscribe function."""
        with self._lock:
            self._listeners.append(fn)

        def remove() -> None:
            with self._lock:
                if fn in self._listeners:
                    self._listeners.remove(fn)
        return remove

    def _emit(self, event: str, payload: dict[str, Any]) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for fn in listeners:
            try:
                fn(event, payload)
            except Exception:  # noqa: BLE001 - a broken listener must never break the station
                log.exception("station listener failed on %s", event)

    def _emit_status(self) -> None:
        with self._lock:
            if not self._listeners:
                return
        self._emit("status", self.status())

    def close(self) -> None:
        self._shadow.close()
        if hasattr(self, "auto_trigger"):
            self.auto_trigger.stop()
        if hasattr(self, "_evidence_bg"):
            self._evidence_bg.close(timeout_s=30.0)
        with self._lock:
            pool, self._pool = self._pool, None
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)

    # ------------------------------------------------------------------ status
    def status(self) -> dict[str, Any]:
        program, prog_reasons = self._resolve_program()
        reasons = self._reasons(program, prog_reasons, PRODUCTION) + self._pin_fault_reasons(program)
        faults = self.faults()
        with self._lock:
            busy, last, cycle, mode = self._busy, self._last, list(self._cycle), self._mode
        if not self._initialized:
            state = StationState.INITIALIZING
        elif busy:
            state = StationState.BUSY
        elif faults:
            state = StationState.FAULT
        elif reasons:
            state = StationState.NOT_READY
        else:
            state = StationState.READY
        mask = 0
        for r in reasons:
            mask |= 1 << r.bit
        return {
            "station_id": self._station_id,
            "state": state.value,
            "mode": mode,
            "busy": busy,
            "ready": not reasons and not busy,
            "active_program": self._program_info(program),
            "not_ready_reasons": [r.to_dict() for r in reasons],
            "not_ready_mask": mask,
            "faults": faults,
            "counters": _counters_view(self._store.kv_get(KV_COUNTERS)),
            "test_counters": _counters_view(self._store.kv_get(KV_TEST_COUNTERS)),
            "cycle_ms": _cycle_stats(cycle),
            "trial": self._trial_view(),
            "trial_ended": self.trial_ended(),
            "auto_trigger": self.auto_trigger.status() if hasattr(self, "auto_trigger") else None,
            "trigger_source": self._trigger_source(),
            "test_set": self.auto_select.test_set(),
            "evidence_after": self.evidence_after(),
            "pictures_pending": self._evidence_bg.pending() if hasattr(self, "_evidence_bg") else 0,
            "last_result": last,
            # QA3-B #27 / QA4-C p10: the newest result's id, also on the real station (links to /results/<id>)
            "last_result_id": last.get("inspection_id") if isinstance(last, dict) else None,
            "challenge": self._challenge_due() if self._challenges is not None else None,
            "camera_notice": self.camera_notice(),        # lane PIN: settings changed outside the station, put back
            "ts": iso(self._clock()),
        }

    @staticmethod
    def _program_info(p: Program | None) -> dict[str, Any] | None:
        if p is None:
            return None
        sig = p.plc_signature()
        return {"number": p.number, "revision": p.revision, "name": p.name, "state": p.state, "signature": sig,
                "trial": p.state != "active",
                "signature_hex": format_signature(sig), "sha256": p.content_sha256(),
                "max_cycle_ms": p.max_cycle_ms, "roles": [c.role for c in p.cameras], "tools": len(p.tools)}

    def trial(self) -> dict[str, Any] | None:
        """The revision on trial (test mode only), or None."""
        entry = self._store.kv_get(KV_TRIAL)
        return dict(entry) if entry and self._mode == "test" else None

    def _production_program(self) -> dict[str, Any] | None:
        """What Production would run now: the station's active program when it has an active approved revision."""
        number = self._store.kv_get(KV_ACTIVE_PROGRAM)
        if number is None:
            return None
        try:
            prog = self._programs.get(int(number))
        except ServiceError:
            return None
        if prog.state != "active":
            return None
        return {"number": prog.number, "revision": prog.revision, "name": prog.name}

    def _trial_view(self) -> dict[str, Any] | None:
        """trial() plus what a switch to Production would run instead (the Run screen's confirm box says it)."""
        t = self.trial()
        if t is not None:
            t["production_program"] = self._production_program()
        return t

    @staticmethod
    def _trial_end_text(ended: dict[str, Any], user: str, mode: str, after: dict[str, Any] | None) -> str:
        what = f"No.{int(ended['number']):03d} rev {ended['revision']}"
        text = f"The trial of {what} ended when {user} switched the station to {mode.capitalize()}."
        if after:
            return text + (f" {mode.capitalize()} runs No.{int(after['number']):03d} rev {after['revision']} "
                           f"({after['name']}).")
        return text + (" No approved program is active, so the station stays NOT READY until Quality approves a "
                       "program and it is activated on the Programs page (or switch back to Test to go on trying).")

    def trial_ended(self) -> dict[str, Any] | None:
        """The trial a switch to Production ended (shown on the Run screen while the station stays in Production)."""
        entry = self._store.kv_get(KV_TRIAL_ENDED)
        return dict(entry) if entry and self._mode != "test" else None

    def set_trial(self, number: int, revision: int, user: str) -> dict[str, Any]:
        """Test mode: run one specific revision (draft or verified, not approved yet) on the real cameras.

        This is how a new part is tried before Quality approves it: results are test results (never a released part),
        the PLC can load the program number in test mode, and switching to production mode or loading another program ends
        the trial. Production still needs the approved, active revision.
        """
        if self._mode != "test":
            raise ServiceError("trial-needs-test-mode", "A trial runs in Test mode only.",
                               "Switch the station to Test mode on the Run page first.")
        prog = self._programs.get(int(number), int(revision))
        if prog.state == "retired":                  # lane OPSFIX: a retired program never runs (Bring back first)
            raise ServiceError("program-retired", f"No.{int(number):03d} is retired.",
                               "Bring it back on the Programs page (More > Bring back) to try it again.")
        check_errors = config_errors(prog)
        if check_errors:
            raise ServiceError("required-checks", " ".join(check_errors.values()), fault(3004).action)
        if not any(t.enabled and t.gating for t in prog.tools):
            raise ServiceError("program-incomplete", f"No.{int(number):03d} rev {revision} has no enabled gating "
                               "checks.", fault(3004).action)
        entry = {"number": prog.number, "revision": prog.revision, "user": user, "ts": iso(self._clock()),
                 "state": prog.state, "signature_hex": format_signature(prog.plc_signature())}
        with self._store.transaction():
            self._store.kv_set(KV_TRIAL, entry)
            self._store.kv_set(KV_TRIAL_ENDED, None)
            self._audit.log("station.trial_start", user, entry)
        self._emit_status()
        self._prepare_cameras(prog)
        return self.status()

    def _prepare_cameras(self, program: Program) -> None:
        """Write the program's camera settings when it is armed instead of on the first trigger, so the first part
        does not wait for the changeover. Skipped while an inspection runs; the trigger checks again and reports."""
        busy = [b.serial for b in (self._binding_or_none(c.role) for c in program.cameras if c.aim is None)
                if b is not None and self._ptz_job(b.serial)]
        if busy:
            log.info("camera settings for P%s r%s not written when armed: %s in use by a PTZ job", program.number,
                     program.revision, ", ".join(busy))
            return
        if not self._trigger_lock.acquire(blocking=False):
            return
        try:
            problems = self._ensure_profiles(program, self._mode)
            if problems:
                log.info("camera settings for P%s r%s not ready when armed: %s", program.number, program.revision,
                         "; ".join(str(getattr(p, "message", p)) for p in problems))
        except Exception as exc:  # noqa: BLE001 - the trigger retries and reports the camera problem
            log.warning("could not prepare the cameras for P%s r%s: %s", program.number, program.revision, exc)
        finally:
            self._trigger_lock.release()

    def clear_trial(self, user: str, why: str = "ended") -> bool:
        entry = self._store.kv_get(KV_TRIAL)
        if not entry:
            return False
        with self._store.transaction():
            self._store.kv_set(KV_TRIAL, None)
            self._audit.log("station.trial_end", user, {**dict(entry), "why": why})
        self._emit_status()
        return True

    def _resolve_program(self) -> tuple[Program | None, list[Reason]]:
        trial = self.trial()
        if trial:
            try:
                prog = self._programs.get(int(trial["number"]), int(trial["revision"]))
            except ServiceError:
                prog = None
            if prog is not None:
                if not any(t.enabled and t.gating for t in prog.tools):
                    return prog, [reason(3004, NR_PROGRAM, f"Program {prog.number} rev {prog.revision} has no enabled "
                                         "gating checks")]
                return prog, []
        number = self._store.kv_get(KV_ACTIVE_PROGRAM)
        if number is None:
            return None, [reason(3001, NR_PROGRAM, "No program is selected for this station",
                                 "Activate an approved program on the Programs page, or load it from the PLC")]
        try:
            prog = self._programs.get(int(number))
        except ServiceError:
            return None, [reason(3001, NR_PROGRAM, f"Program {number} not found")]
        reasons: list[Reason] = []
        if prog.state != "active":
            reasons.append(reason(3002, NR_PROGRAM, f"Program {number} has no active approved revision "
                                  f"(latest rev {prog.revision} is {prog.state})"))
        else:
            integrity = getattr(self._programs, "integrity", None)
            if callable(integrity) and not integrity(prog.number, prog.revision).get("ok"):
                reasons.append(reason(3003, NR_PROGRAM, f"Program {number} rev {prog.revision} does not match "
                                      "its approved signature"))
        if not any(t.enabled and t.gating for t in prog.tools):
            reasons.append(reason(3004, NR_PROGRAM, f"Program {number} rev {prog.revision} has no enabled "
                                  "gating checks"))
        return prog, reasons

    def _reasons(self, program: Program | None, prog_reasons: list[Reason], purpose: str) -> list[Reason]:
        """Live not-ready reasons for a production or challenge trigger (engineering triggers are not gated)."""
        required = [reason(3004, NR_PROGRAM, message, fault(3004).action)
                    for message in config_errors(program).values()] if program is not None else []
        if purpose == ENGINEERING:
            if not self._initialized:
                return [reason(0, NR_STARTING, "Station is starting")]
            return required + self._ptz_job_reasons(program)     # never mid-PTZ-job, even in Test mode
        out: list[Reason] = []
        if not self._initialized:
            out.append(reason(0, NR_STARTING, "Station is starting", "Wait for start-up to finish"))
        mode = self._mode
        # Test mode is a choice, not a problem: it adds no reason. The PLC interface decides whether a test-mode
        # station is online for the PLC (only while a PLC owns the outputs), and every test-mode result is TEST.
        out.extend(prog_reasons)
        out.extend(required)
        out.extend(reason(int(f["code"]), NR_FAULT, str(f["text"]), str(f.get("action", ""))) for f in self.faults())
        if program is not None:
            out.extend(self._camera_reasons(program, purpose, mode))
        elif mode == "production":
            # no program yet: still say what is wrong with the cameras this station has, so Production shows every
            # blocking reason at once (real cameras 2026-11-25: a PENDING development webcam showed only "No program")
            out.extend(self._camera_reasons(self._bound_roles_view(), purpose, mode))
        if purpose == PRODUCTION and mode == "production" and self._challenges is not None:
            due = self._challenge_due()
            if due.get("required"):
                why = "; ".join(str(w.get("text", w)) if isinstance(w, dict) else str(w) for w in due.get("why", []))
                out.append(reason(6001, NR_CHALLENGE, "Challenge parts required" + (f": {why}" if why else "")))
        low_disk = self._disk_low()
        if low_disk:
            out.append(reason(5001, NR_STORAGE, low_disk, "Free disk space: move or archive old evidence (Diagnostics "
                              "shows the free space); old OK images are deleted automatically by the retention policy"))
        if self._plc_health is not None:
            try:
                healthy = self._plc_health()
            except Exception:  # noqa: BLE001 - an unknown PLC state is a lost PLC
                healthy = False
            if healthy is False:
                out.append(reason(1001, NR_HEARTBEAT, "PLC heartbeat lost"))
        return out

    def _disk_low(self) -> str | None:
        """Free space where evidence is written, read at most every 10 s. Below CLCV_MIN_FREE_GB [2] the station is
        Not Ready (5001): no evidence means no pass, so it stops before a write fails mid-shift."""
        cache = self.__dict__.setdefault("_disk_cache", [-1e9, None])
        now = time.monotonic()
        if now - cache[0] < 10.0:
            return cache[1]
        msg: str | None = None
        try:
            from . import housekeeping
            from ..ops.disk import readiness_text      # warning / critical limits from the Health page (lane OPS)
            free = housekeeping.free_bytes(Path(self._settings.data_dir))
            msg = readiness_text(self._settings.data_dir, free=free)
        except Exception as exc:  # noqa: BLE001 - an unreadable disk is a storage problem as well
            msg = f"Free disk space could not be read: {exc}"
        cache[0], cache[1] = now, msg
        return msg

    def _bound_roles_view(self) -> Any:
        """The roles bound to this station, shaped like a program's camera list (role, no aim)."""
        try:
            roles = sorted({b.role for b in (self._fleet.bindings() or []) if b.station == self._station_id})
        except Exception:  # noqa: BLE001 - no binding list: nothing to add
            roles = []
        cams = [SimpleNamespace(role=r, aim=None) for r in roles]
        return SimpleNamespace(cameras=cams)

    def _camera_reasons(self, program: Program, purpose: str, mode: str) -> list[Reason]:
        out: list[Reason] = []
        index: dict[str, str] | None = None
        recheck = getattr(self._fleet, "recheck_held", None)
        if callable(recheck) and not self._busy:
            try:          # a USB camera another program holds is found before a trigger (fleet, in the background)
                recheck(self._station_id, [c.role for c in program.cameras], busy=lambda: self._busy)
            except Exception:  # noqa: BLE001 - only a readiness hint
                log.debug("held-camera check failed", exc_info=True)
        for cam in program.cameras:
            role = cam.role
            if cam.aim is not None:          # taken by the camera of the aim's overview role, checked there
                continue
            try:
                b = self._fleet.binding(self._station_id, role)
            except Exception as exc:  # noqa: BLE001
                out.append(reason(2001, NR_CAMERA, f"Camera service unavailable for role '{role}': {exc}", role=role))
                continue
            if b is None:
                out.append(reason(2001, NR_CAMERA, f"No camera is bound to role '{role}'",
                                  "Diagnostics > Cameras: bind a camera to this role", role))
                continue
            state = BindingState(b.state)
            if state == BindingState.PENDING:
                # a new or swapped camera is exactly what Test mode is for; only Production needs it accepted
                if mode == "production":
                    out.append(reason(2003, NR_CAMERA, f"Camera {b.serial} on role '{role}' is pending acceptance "
                                      "(new or swapped camera)", role=role))
            elif state == BindingState.FAULT:
                out.append(reason(2001, NR_CAMERA, f"Camera {b.serial} on role '{role}' is faulted"
                                  + (f": {b.reason}" if b.reason else ""), role=role))
            elif state != BindingState.VERIFIED and purpose == PRODUCTION:
                out.append(reason(6001, NR_CHALLENGE, f"Camera {b.serial} on role '{role}' is {state.value}: "
                                  "challenge parts must pass before production",
                                  "Run the challenge parts (Challenge page)", role))
            if index is None:
                index = self._camera_index()
            seen = index.get(b.serial)
            held = self.__dict__.get("_held_text", {}).get(b.serial) if seen == "held" else None
            job = self._ptz_job(b.serial)
            if job:
                # a PTZ job (calibration, panorama, ...) moves this camera: a trigger now would write the program's
                # view in the middle of it and judge a picture of wherever the job points (lane PTZ2 open item 1)
                out.append(reason(2001, NR_CAMERA, f"Camera {b.serial} (role '{role}') is in use by a PTZ job ({job})",
                                  "Wait for the job to finish or cancel it on the camera's PTZ page", role))
            elif held is not None:
                # connected, but another program on this PC holds it (live station 2026-11-25: READY, then every
                # grab failed); clears by itself once the fleet opens the camera
                out.append(reason(2001, NR_CAMERA, held[0], held[1], role))
            elif seen == "offline" or (seen is None and mode == "production"):
                # Test mode too (night 2): an unplugged camera showed READY and every trigger failed on its grab
                out.append(reason(2001, NR_CAMERA, f"Camera {b.serial} (role '{role}') is not connected",
                                  "Plug the camera in (same USB port), or plug in the new camera and press 'Use for "
                                  "this station' on the Cameras page", role))
            elif (lost := _camera_lost(self._fleet, b.serial)) is not None:
                # bound camera dropped out while the station holds it (lane OPS): reconnecting in the background
                out.append(reason(2001, NR_CAMERA, lost[0], lost[1], role))
            elif mode == "production":
                if seen == "dev":
                    out.append(reason(2003, NR_CAMERA, f"Camera {b.serial} (role '{role}') is a development "
                                      "camera and not allowed in production",
                                          "Bind an industrial (GenICam) camera to this role", role))
        return out

    def _camera_index(self) -> dict[str, str]:
        """serial -> "ok" | "dev" | "offline" from fleet.cameras(); identity unknown means not allowed."""
        watch = getattr(self._fleet, "watch", None)
        if callable(watch) and not self._busy:
            try:
                watch(self._station_id)      # plug-in check (device names, about 2 ms; rate-limited by the fleet)
            except Exception:  # noqa: BLE001 - presence then stays as last seen
                log.debug("camera plug-in check failed", exc_info=True)
        try:
            entries = self._fleet.cameras() or []
        except Exception:  # noqa: BLE001
            log.exception("fleet.cameras() failed")
            return {}
        out: dict[str, str] = {}
        held_text: dict[str, tuple[str, str]] = {}
        self._held_text = held_text
        for e in entries:
            if not isinstance(e, dict):
                continue
            ident = e.get("identity") if isinstance(e.get("identity"), dict) else e
            serial = ident.get("serial") or e.get("serial")
            if not serial:
                continue
            if (e.get("reachable") is False or e.get("present") is False
                    or str(e.get("status", "ok")) in ("not-detected", "offline")):
                out[str(serial)] = "offline"
            elif isinstance(e.get("held"), dict) and not e.get("open"):
                out[str(serial)] = "held"
                held_text[str(serial)] = (str(e["held"].get("message") or f"Camera {serial} is in use by another "
                                              "program on this PC - close that program."),
                                          str(e["held"].get("action") or ""))
            else:
                allowed = ident.get("production_allowed", e.get("production_allowed"))
                out[str(serial)] = "ok" if allowed is True else "dev"
        return out

    def _challenge_due(self) -> dict[str, Any]:
        due = getattr(self._challenges, "due", None)
        if not callable(due):
            return {"required": False, "why": []}
        try:
            return dict(due())
        except Exception as exc:  # noqa: BLE001 - unknown challenge state blocks production
            log.exception("challenge due() failed")
            return {"required": True, "why": [{"reason": "error", "text": f"challenge status unavailable: {exc}"}]}

    # ------------------------------------------------------------------ faults
    def faults(self) -> list[dict[str, Any]]:
        return list(self._store.kv_get(KV_FAULTS, []) or [])

    def raise_fault(self, code: int, text: str = "", action: str = "", *, source: str = "station",
                    plc_reset: bool = False, user: str = "system", details: dict[str, Any] | None = None) -> None:
        """Latch a station fault (e.g. 6002 challenge failed). plc_reset=False: only the app can clear it."""
        entry = {"code": int(code), "text": text or fault(code).text, "action": action or fault(code).action,
                 "ts": iso(self._clock()), "source": source, "plc_reset": bool(plc_reset), "details": details or {}}

        def add(cur: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
            items = list(cur or [])
            if not any(int(f["code"]) == int(code) for f in items):
                items.append(entry)
            return items
        with self._store.transaction():
            self._store.kv_update(KV_FAULTS, add, [])
            self._audit.log("station.fault", user, entry)
        self._emit_status()

    def clear_faults(self, user: str, *, codes: list[int] | None = None, plc: bool = False) -> list[dict[str, Any]]:
        """Clear latched faults (all, or the given codes). plc=True clears only PLC-resettable faults."""
        cleared: list[dict[str, Any]] = []

        def keep(cur: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
            kept = []
            for f in cur or []:
                match = codes is None or int(f["code"]) in codes
                if match and (not plc or f.get("plc_reset")):
                    cleared.append(f)
                else:
                    kept.append(f)
            return kept
        with self._store.transaction():
            self._store.kv_update(KV_FAULTS, keep, [])
            if cleared:
                self._audit.log("station.fault_reset", user, {"cleared": [f["code"] for f in cleared],
                                                              "by_plc": plc})
        if cleared:
            self._emit_status()
        return cleared

    # ------------------------------------------------------------------ mode / program selection
    def set_mode(self, mode: str, user: str) -> dict[str, Any]:
        mode = normalise_mode(mode)
        if mode not in MODES:
            raise ServiceError("invalid-mode", f"Unknown station mode '{mode}'.", "Use production or test.")
        with self._lock:
            old, self._mode = self._mode, mode
        if old != mode:
            # QA4-B m1 / QA3 #19: a switch to Production ends a running trial - audited with the mode change, said on
            # the Run screen afterwards (trial_ended) and in the confirm box before (status trial.production_program)
            ended = self._store.kv_get(KV_TRIAL) if mode != "test" else None
            details: dict[str, Any] = {"from": old, "to": mode}
            notice = None
            if ended:
                after = self._production_program()
                notice = {"number": ended.get("number"), "revision": ended.get("revision"),
                          "state": ended.get("state"), "user": user, "ts": iso(self._clock()), "mode": mode,
                          "production_program": after,
                          "text": self._trial_end_text(ended, user, mode, after)}
                details["trial_ended"] = {k: notice[k] for k in ("number", "revision", "state")}
                details["production_program"] = after
            with self._store.transaction():
                self._store.kv_set(KV_MODE, mode)
                self._store.kv_set(KV_TRIAL_ENDED, notice)
                self._audit.log("station.mode", user, details)
            if mode != "test":
                self.clear_trial(user, f"station switched to {mode} mode")
                if hasattr(self, "auto_trigger"):
                    self.auto_trigger.pause(f"the station switched to {mode} mode")
        self._emit_status()
        return self.status()

    def load_program(self, number: int, user: str = "plc") -> Program:
        """Select the active revision of number for this station (PLC ProgramLoadReq / command 24).

        Setup / trial: when number is the program on trial, the trial revision stays selected (the PLC can drive a
        trial); loading any other number ends the trial."""
        number = int(number)
        trial = self.trial()
        if trial and int(trial["number"]) == number:
            prog = self._programs.get(number, int(trial["revision"]))
            self._audit.log("station.program_select", user, {"to": number, "revision": prog.revision, "trial": True,
                                                             "signature_hex": format_signature(prog.plc_signature())})
            self._emit_status()
            return prog
        try:
            prog = self._programs.get(number)
        except ServiceError:
            raise ServiceError("program-not-found", f"Program {number} not found.", fault(3001).action) from None
        if prog.state != "active":
            raise ServiceError("program-not-approved", f"Program {number} has no active approved revision "
                               f"(latest rev {prog.revision} is {prog.state}).", fault(3002).action)
        integrity = getattr(self._programs, "integrity", None)
        if callable(integrity) and not integrity(prog.number, prog.revision).get("ok"):
            raise ServiceError("signature-mismatch", f"Program {number} rev {prog.revision} does not match its "
                               "approved signature.", fault(3003).action)
        if not any(t.enabled and t.gating for t in prog.tools):
            raise ServiceError("program-incomplete", f"Program {number} has no enabled gating checks.",
                               fault(3004).action)
        if trial:                      # only a program that really loads ends the trial; a failed load keeps it
            self.clear_trial(user, f"program {number} loaded")
        previous = self._store.kv_get(KV_ACTIVE_PROGRAM)
        with self._store.transaction():
            self._store.kv_set(KV_ACTIVE_PROGRAM, number)
            if previous != number:
                self._store.kv_set(KV_LAST_ACTIVATION, {"ts": iso(self._clock()), "number": number,
                                                        "revision": prog.revision, "user": user, "source": "select"})
            self._audit.log("station.program_select", user, {
                "from": previous, "to": number, "revision": prog.revision,
                "signature_hex": format_signature(prog.plc_signature())})
        self._emit_status()
        return prog

    def abort(self, user: str = "plc") -> bool:
        """Mark the running inspection as aborted (lane 10 AbortInspection): its result becomes ABORTED."""
        with self._lock:
            if not self._busy:
                return False
            self._abort.set()
        self._audit.log("station.abort", user, {})
        return True

    # ------------------------------------------------------------------ triggers
    def trigger(self, *, source: str = "software", part_seq: int | None = None, test: bool = False,
                challenge_part: str | None = None, variant: int = 0, user: str = "") -> InspectionResult:
        if not self._trigger_lock.acquire(blocking=False):
            raise ServiceError("busy", "An inspection is already running.",
                               "Wait for the current result, then trigger again.")
        try:
            with self._lock:
                self._busy = True
                self._abort.clear()
            self._emit_status()
            return self._run_trigger(source, part_seq, test, challenge_part, variant, user)
        finally:
            with self._lock:
                self._busy = False
            self._trigger_lock.release()
            self._emit_status()

    def shadow_result(self, inspection_id: int) -> dict[str, Any] | None:
        return self._shadow.read(inspection_id)

    def quality_context(self) -> dict[str, str]:
        from .quality_watch import CONTEXT_KEY

        return dict(self._store.kv_get(CONTEXT_KEY) or {})

    def set_quality_context(self, context: dict[str, str], user: str) -> dict[str, str]:
        from .quality_watch import CONTEXT_KEY

        with self._store.transaction():
            before = self.quality_context()
            self._store.kv_set(CONTEXT_KEY, context)
            self._audit.log("quality.context", user, {"before": before, "after": context})
        return context

    def quality_notes(self) -> dict[str, Any]:
        from .quality_watch import NOTES_KEY

        return dict(self._store.kv_get(NOTES_KEY) or {})

    def acknowledge_quality_alert(self, alert_id: str, note: str, user: str) -> dict[str, Any]:
        from .quality_watch import NOTES_KEY

        with self._store.transaction():
            notes = self.quality_notes()
            if alert_id in notes:
                raise ServiceError("already-acknowledged", "This quality alert already has a response.")
            entry = {"at": iso(self._clock()), "by": user, "note": note}
            notes[alert_id] = entry
            self._store.kv_set(NOTES_KEY, dict(sorted(notes.items(), key=lambda item: item[1]["at"])[-500:]))
            self._audit.log("quality.alert_response", user, {"id": alert_id, **entry})
        return entry

    def _new_run(self, *, part_seq: int | None, variant: int, is_test: bool, challenge_part: str | None,
                 source: str, triggered: bool) -> _Run:
        now = self._clock()
        return _Run(iid=self._store.allocate_result_id(), started=iso(now), t0=time.perf_counter(),
                    day=now.astimezone().date(), part_seq=int(part_seq or 0), variant=int(variant or 0),
                    is_test=is_test, challenge_part=challenge_part, source=source, triggered=triggered,
                    context=self.quality_context() if triggered and not challenge_part else {})

    def _run_trigger(self, source: str, part_seq: int | None, test: bool, challenge_part: str | None,
                     variant: int, user: str) -> InspectionResult:
        mode = self._mode
        purpose = CHALLENGE if challenge_part else (ENGINEERING if (test or mode != "production") else PRODUCTION)
        run = self._new_run(part_seq=part_seq, variant=variant, is_test=bool(test) or mode != "production",
                            challenge_part=challenge_part, source=source,
                            triggered=True)
        program: Program | None = None
        try:
            program, prog_reasons = self._resolve_program()
            if program is None:
                result = self._not_evaluated(run, None, prog_reasons)
            else:
                blocking = self._reasons(program, prog_reasons, purpose)
                if blocking:
                    result = self._not_evaluated(run, program, blocking)
                else:
                    result = self._acquire_and_execute(run, program, purpose, mode)
        except Exception as exc:  # noqa: BLE001 - any surprise becomes a stored NOT_EVALUATED, never a crash
            log.exception("trigger %s failed", run.iid)
            result = self._not_evaluated(run, program, [reason(
                4002, NR_FAULT, f"Internal error: {type(exc).__name__}: {exc}",
                "Part goes NG. If it repeats, call engineering (details in the station log)")])
        if result.total == TotalStatus.NOT_EVALUATED:
            # The camera settings are written again on the next trigger: a camera that was moved, refocused or power
            # cycled since heals itself instead of staying NOT EVALUATED until the program changes (2026-11-22).
            self.__dict__.setdefault("_profile_keys", {}).clear()
        counts = purpose == CHALLENGE and mode == "production" and run.live_ok and not run.is_test
        return self._finish(run, program, result, purpose, user, counts)

    def _grab_all(self, roles: list[str], timeout_ms: int) -> dict[str, Frame | BaseException]:
        def grab(role: str) -> Frame:
            return self._fleet.grab(self._station_id, role, timeout_ms=timeout_ms)
        out: dict[str, Frame | BaseException] = {}
        futures: dict[str, tuple[Future[Frame], float]] = {}
        with self._lock:
            if self._pool is None:
                self._pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="clcv-grab")
            for role in roles:
                previous = self._pending_grabs.get(role)
                if previous is not None and not previous.done():
                    out[role] = TimeoutError(f"the previous capture for {role} is still waiting for its camera")
                    continue
                deadline = time.monotonic() + self._grab_wait_s(role, timeout_ms)
                future = self._pool.submit(grab, role)
                self._pending_grabs[role] = future
                futures[role] = (future, deadline)
        for role, (future, deadline) in futures.items():
            try:
                out[role] = future.result(timeout=max(0.0, deadline - time.monotonic()))
            except Exception as exc:  # noqa: BLE001 (TimeoutError included)
                future.cancel()
                out[role] = exc
            finally:
                if future.done():
                    self._pending_grabs.pop(role, None)
        return out

    def _grab_wait_s(self, role: str, timeout_ms: int) -> float:
        """Hang guard for one role's grab (the driver bounds its own wait): the program's time + 5 s, and twice the
        camera's own budget + 5 s for a camera that needs longer (In-Sight, watch folder)."""
        budget = int(timeout_ms)
        fn = getattr(self._fleet, "grab_budget_ms", None)
        if callable(fn):
            try:
                budget = max(budget, int(fn(self._station_id, role, timeout_ms)))
            except Exception:  # noqa: BLE001 - the plain guard then
                log.debug("grab budget of role %s unknown", role, exc_info=True)
        return timeout_ms / 1000.0 + 5.0 if budget <= int(timeout_ms) else 2.0 * budget / 1000.0 + 5.0

    @staticmethod
    def _grab_fault(role: str, exc: BaseException) -> Reason:
        if isinstance(exc, ServiceError):
            return reason(2001, NR_CAMERA, f"Camera role '{role}': {exc.message}", exc.action or None, role)
        if isinstance(exc, TimeoutError):
            return reason(2004, NR_CAMERA, f"No image after trigger from role '{role}' (timeout)", role=role)
        return reason(2001, NR_CAMERA, f"Camera role '{role}' grab failed: {type(exc).__name__}: {exc}", role=role)

    def _frame_problem(self, role: str, frame: Frame, mode: str, purpose: str) -> Reason | None:
        meta = frame.meta if isinstance(frame.meta, dict) else {}
        why, what = str(meta.get("error") or "").strip(), str(meta.get("action") or "").strip() or None
        if not isinstance(frame.image, np.ndarray) or frame.image.size == 0:
            if why:
                # the driver says why (camera held by another program, unplugged, packet loss...): real cameras
                # 2026-11-25 showed "No image data" + "check the trigger LED" for a webcam held by the old app
                code = 2004 if frame.status in (FrameStatus.TIMEOUT, FrameStatus.INCOMPLETE) else 2001
                return reason(code, NR_CAMERA, f"No image from role '{role}': {why}", what, role)
            return reason(2004, NR_CAMERA, f"No image data from role '{role}'", role=role)
        try:
            status = FrameStatus(int(frame.status))
        except (TypeError, ValueError):
            return reason(2004, NR_CAMERA, f"Unknown frame status {frame.status!r} from role '{role}'", role=role)
        if status == FrameStatus.OK:
            if mode == "production" and purpose != ENGINEERING:
                b = self._fleet.binding(self._station_id, role)
                if b is not None and frame.camera_serial and b.serial != frame.camera_serial:
                    return reason(2003, NR_CAMERA, f"Image came from camera {frame.camera_serial}, but role "
                                  f"'{role}' is bound to {b.serial}", role=role)
            return None
        if status == FrameStatus.NON_PRODUCTION:
            # USB / network cameras and stored images: fine for setting up and testing (results are TEST results),
            # never for production. Production mode refuses them here and in the readiness reasons.
            if mode == "test":
                return None
            return reason(2003, NR_CAMERA, f"Role '{role}' delivered an image from a USB or network camera: accepted "
                          "in Test mode only", "Production needs an industrial camera with a serial number (GigE "
                          "Vision / USB3 Vision); or switch to Test mode", role)
        if status == FrameStatus.TIMEOUT:
            return reason(2004, NR_CAMERA, f"No image after trigger from role '{role}' (timeout"
                          + (f": {why})" if why else ")"), what, role)
        if status == FrameStatus.CONFIG_MISMATCH:
            names = [str(n) for n in (frame.meta or {}).get("mismatches") or []]
            if names:
                shown = ", ".join(names[:6]) + (f" (+{len(names) - 6} more)" if len(names) > 6 else "")
                return reason(2002, NR_SETTINGS, f"Camera settings not applied on role '{role}': the camera did not "
                              f"take {shown}", "The program's settings may be for another camera: check them in "
                              "Cameras > Live view and use Save settings to program", role)
            return reason(2002, NR_SETTINGS, f"Camera settings not applied on role '{role}'", role=role)
        return reason(2004, NR_CAMERA, f"Incomplete image from role '{role}' ({status.name}"
                      + (f": {why})" if why else ")"), what, role)

    def _acquire_and_execute(self, run: _Run, program: Program, purpose: str, mode: str) -> InspectionResult:
        aims = aimed_roles(program)
        roles = [c.role for c in program.cameras if c.role not in aims]   # aimed roles come after phase 1
        self.__dict__["_trigger_ns"] = time.time_ns()     # lane PIN2: writes from here on belong to this inspection
        t_home = time.perf_counter()
        home_problems = self._wait_home(aims, program)
        home_ms = _ms(t_home)
        if home_ms >= 1.0:          # the wait for the camera's return from the last close-ups (lane SPEED: shown)
            run.timings["home"] = home_ms
        if home_problems:
            return self._save_evidence(run, program, self._not_evaluated(run, program, home_problems), {})
        t_settings = time.perf_counter()
        settings_problems = self._ensure_profiles(program, mode)
        settings_ms = _ms(t_settings)
        if settings_ms >= 1.0:
            run.timings["settings"] = settings_ms
        if self.__dict__.get("_pin_checked"):            # lane PIN: the camera's imaging read back and compared
            run.timings["camera_check"] = round(float(self.__dict__.get("_pin_ms", 0.0)), 2)
        # lane PIN2: a picture made WITH the settings just written (live #972 judged one made before the restore)
        settle_problems = [] if settings_problems else self._settle_pictures(run, program, roles)
        t_grab = time.perf_counter()
        grabs = self._grab_all(roles, timeout_ms=max(500, int(program.max_cycle_ms)))
        run.timings["grab"] = _ms(t_grab)
        problems: list[Reason] = list(settings_problems) + settle_problems
        images: dict[str, np.ndarray] = {}
        for role in roles:
            got = grabs[role]
            if isinstance(got, BaseException):
                problems.append(self._grab_fault(role, got))
                continue
            problem = self._frame_problem(role, got, mode, purpose)
            if problem is not None:
                problems.append(problem)
            if isinstance(got.image, np.ndarray) and got.image.size:
                images[role] = got.image
            run.serials[role] = str(got.camera_serial or "")
            run.hashes[role] = str(got.settings_hash or "")
        run.live_ok = not problems and all(
            isinstance(grabs[r], Frame) and int(grabs[r].status) == int(FrameStatus.OK) for r in roles)
        self._emit("acquired", {"inspection_id": run.iid, "part_seq": run.part_seq, "roles": sorted(images)})
        if problems:
            return self._save_evidence(run, program, self._not_evaluated(run, program, problems), images)
        decision = None
        if purpose != CHALLENGE and not run.identified:    # optional auto-select (runtime/autoselect.py)
            decision = self.auto_select.decide(self, program, images, mode)
            new = self.auto_select.apply(self, decision, purpose) if decision is not None else None
            if decision is not None and decision.action == "unrecognised":
                # the test set did not give this part to one of its programs: nobody judges it (lane REVIEW R2)
                problem = reason(2010, NR_PROGRAM, decision.text, "Check that the part is one of the test set's "
                                 "parts and sits in the holder, or switch part identification off on the Run page.")
                overview_label = self._label_read_from_overview(run, program, images)
                failed = self._not_evaluated(run, program, [problem])
                if overview_label is not None:
                    failed.tools.append(overview_label)
                return AutoSelect.record(self._save_evidence(run, program, failed, images), decision)
            if new is not None:
                run.identified = True
                if not AutoSelect.same_frame(program, new, before_aim=decision.kind == "test_set"):
                    return AutoSelect.record(self._acquire_and_execute(run, new, purpose, mode), decision)
                program = new
                aims = aimed_roles(program)
        overview_label = None
        if aims:
            aim_problems = self._aimed_shots(run, program, aims, images, mode, purpose)
            if aim_problems or any(role not in images for role in aims):
                overview_label = self._label_read_from_overview(run, program, images)
            if aim_problems:
                failed = self._not_evaluated(run, program, aim_problems)
                if overview_label is not None:
                    failed.tools.append(overview_label)
                return self._save_evidence(run, program, failed, images)
        # writing a new program's camera settings (exposure, white balance, PTZ view: about 2 s on the ValueHD) is a
        # changeover, not inspection time: the first part after a program change failed as TIMEOUT (budget 1 ms)
        # (the wait for the camera's return from the last close-ups is not inspection time either; lane REVIEW F9)
        budget = max(1, int(program.max_cycle_ms - ((time.perf_counter() - run.t0) * 1000.0 - settings_ms - home_ms)))
        return AutoSelect.record(self._execute(run, program, images, budget, overview_label=overview_label), decision)

    def _label_read_from_overview(self, run: _Run, program: Program,
                                  images: dict[str, np.ndarray]) -> ToolResult | None:
        """Try the current overview when the required close-up can't run; never use this to pass a part."""
        label = next((program.tool(key) for key, rule in required_checks(program).items()
                      if rule.type == "code.read"), None)
        if label is None:
            return None
        detail = next((cam for cam in program.cameras if cam.role == label.camera_role), None)
        if detail is None or detail.aim is None or detail.aim.camera_role not in images:
            return None
        role = detail.aim.camera_role
        height, width = images[role].shape[:2]
        scan = label.model_copy(update={
            "id": "_label_overview", "name": "Overview label read (diagnostic)", "camera_role": role,
            "fixture": None, "gating": False, "limits": {},
            "roi": ROISpec(cx=width / 2, cy=height / 2, w=width, h=height),
            "params": {"formats": label.params.get("formats", ["DataMatrix"]), "search": "labels"},
        })
        probe = program.model_copy(update={"tools": [scan], "resources": {}, "expressions": {}})
        t0 = time.perf_counter()
        try:
            return self._engine.execute(probe, {role: images[role]}, px_per_mm={role: 1.0},
                                        time_budget_ms=None).tools[0]
        except Exception:  # diagnostic errors must not replace the original inspection failure
            log.exception("overview label read failed for inspection %s", run.iid)
            return ToolResult(tool_id=scan.id, status=ToolStatus.ERROR,
                              gating=False, message="Overview label read could not run.")
        finally:
            run.timings["label_overview"] = _ms(t0)

    def _ptz_job_reasons(self, program: Program | None) -> list[Reason]:
        """A role whose camera a PTZ job holds: not ready, in every mode (a test trigger would write the program's
        view in the middle of the job and judge a picture of wherever it points)."""
        out: list[Reason] = []
        for cam in (program.cameras if program is not None else []):
            if cam.aim is not None:
                continue
            b = self._binding_or_none(cam.role)
            job = self._ptz_job(b.serial) if b is not None else None
            if job:
                out.append(reason(2001, NR_CAMERA, f"Camera {b.serial} (role '{cam.role}') is in use by a PTZ job "
                                  f"({job})", "Wait for the job to finish or cancel it on the camera's PTZ page",
                                  cam.role))
        return out

    def _binding_or_none(self, role: str) -> Any:
        try:
            return self._fleet.binding(self._station_id, role)
        except Exception:  # noqa: BLE001 - no binding
            return None

    def _ptz_job(self, serial: str) -> str | None:
        """The PTZ job that holds this camera now (fleet.ptz_job), or None. While one does, the station neither writes
        camera settings nor triggers on it (lane RUNTIME2, PTZ2 open item 1)."""
        probe = getattr(self._fleet, "ptz_job", None)
        if not callable(probe):
            return None
        try:
            job = probe(serial)
        except Exception:  # noqa: BLE001 - only a readiness hint
            return None
        return job if isinstance(job, str) and job else None

    def _ptz_model(self, role: str) -> Any:
        """The saved PTZ model (data_dir/ptz/<serial>.json) of the camera bound to a role, or None; reloaded when the
        file changes (a recalibration). Aimed shots use it when it is calibrated (runtime/aim.py model_problem)."""
        try:
            b = self._fleet.binding(self._station_id, role)
        except Exception:  # noqa: BLE001 - no binding: no model
            return None
        if b is None:
            return None
        from ..ptz.model import PtzModel, safe_name
        folder = Path(self._settings.data_dir) / "ptz"
        try:
            st = (folder / f"{safe_name(b.serial)}.json").stat()
        except OSError:
            return None
        key = (b.serial, st.st_mtime_ns, st.st_size)
        cache: dict[str, Any] = self.__dict__.setdefault("_ptz_models", {})
        hit = cache.get(role)
        if hit is not None and hit[0] == key:
            return hit[1]
        model = PtzModel.load(folder, b.serial)
        cache[role] = (key, model)
        return model

    def _wait_home(self, aims: dict[str, Any], program: Program | None = None) -> list[Reason]:
        """A camera that took an aimed shot must be back at its overview settings, and still, before the next
        overview grab (it returns while the result is reported)."""
        problems: list[Reason] = []
        for role in sorted({a.camera_role for a in aims.values()} | set(self._aim.homing())):
            current = next((c.features for c in program.cameras if c.role == role), None) if program else None
            err = self._aim.wait_home(role, current)
            if err:
                self.__dict__.setdefault("_profile_keys", {}).pop(role, None)
                problems.append(reason(2004, NR_CAMERA, f"No overview image: {err}",
                                       "Check that nothing blocks the camera's movement, then trigger again", role))
        return problems

    def _aimed_shots(self, run: _Run, program: Program, aims: dict[str, Any], images: dict[str, np.ndarray],
                     mode: str, purpose: str) -> list[Reason]:
        """Phase 1 finds each aim target in the overview images; the camera then takes the aimed shots, which
        join images. The full program runs afterwards on all images (see runtime/aim.py)."""
        t0 = time.perf_counter()
        try:
            first = self._engine.execute(overview_program(program), images, px_per_mm=None, time_budget_ms=None)
            run.timings["aim_search"] = _ms(t0)         # phase 1 (the overview tools), part of "aim"
        except Exception as exc:  # engine failure is a fault, never a crash
            log.exception("aim target search failed")
            return [reason(4002, NR_FAULT, f"Inspection engine error while looking for the aim target: "
                           f"{type(exc).__name__}: {exc}")]
        found = {r.tool_id: r for r in first.tools}
        run.phase1 = (program, found)
        cams = {c.role: c for c in program.cameras}
        problems: list[Reason] = []
        plan: list[tuple[str, Any, tuple[float, float], Any]] = []
        for role, aim in aims.items():
            target = found.get(aim.target_tool)
            if target is None or not target_ok(target):
                continue                       # nothing to aim at: the executor reports this role's tools
            point = target_point(target, aim.target_offset_mm)
            home = cams.get(aim.camera_role)
            if point is None or home is None or aim.camera_role not in images:
                problems.append(reason(4002, NR_FAULT, f"Aim target '{aim.target_tool}' gives no position on role "
                                       f"'{aim.camera_role}'", "Aim at a locating tool on the overview role, such as "
                                       "code.find", role))
                continue
            plan.append((role, aim, point, home))
        homed: set[str] = set()
        ahead = home_ahead(program)           # program options of the aimed shots (runtime/aim.py aim_option)
        try:
            for i, (role, aim, point, home) in enumerate(plan):
                # a tour: the camera stays zoomed in between targets and goes home after its last one
                last = all(later.camera_role != aim.camera_role for _, later, _, _ in plan[i + 1:])
                frame, shot = self._aim.shoot(cams[role], home, point, images[aim.camera_role].shape, go_home=last,
                                              quick=quick_focus(program), focus_move=focus_with_move(program),
                                              ahead=ahead)
                if shot.homed:
                    homed.add(aim.camera_role)
                run.timings[f"aim_{role}"] = float(shot.total_ms)
                run.timings[f"aim_{role}_settle"] = float(shot.settle_ms or 0.0)
                if shot.lens_ms:
                    run.timings[f"aim_{role}_lens"] = float(shot.lens_ms)
                if shot.imaging_ms is not None:      # lane PIN3: waited for this shot's own picture settings
                    run.timings[f"aim_{role}_imaging"] = float(shot.imaging_ms)
                if shot.home_imaging_ms is not None:  # ... and for the overview's, written back before going home
                    run.timings["aim_home_imaging"] = float(shot.home_imaging_ms)
                if shot.home_error:
                    self.__dict__.setdefault("_profile_keys", {}).pop(aim.camera_role, None)
                    log.warning("role %s did not return cleanly after the aimed shot: %s", aim.camera_role,
                                shot.home_error)
                if frame is None and shot.imaging_failed:
                    # lane PIN3: never a close-up made before its own settings were in the picture
                    problems.append(reason(2002, NR_SETTINGS, f"Close-up '{role}': {shot.error}: not judged",
                                           "Trigger again. If it repeats, check the camera on Cameras > Live view "
                                           "(another program may be changing it).", role))
                    continue
                if frame is None and shot.error.startswith("close-up not sharp"):
                    # never judged: a blurred close-up made false NGs (holes, lane AIMLIVE); it was retaken once
                    problems.append(reason(2004, NR_CAMERA, f"Close-up '{role}' not sharp: {shot.error}",
                                           "Check that the part sits in its place and nothing blocks or fogs the "
                                           "camera, then trigger again; if it keeps happening, re-teach this "
                                           "close-up's focus", role))
                    continue
                if frame is None:
                    problems.append(reason(2004, NR_CAMERA, f"No aimed image for role '{role}': {shot.error}",
                                           "Check the camera's aim settings in the program and that nothing blocks "
                                           "the camera, then trigger again", role))
                    continue
                problem = self._frame_problem(aim.camera_role, frame, mode, purpose)
                if problem is not None:
                    problems.append(problem)
                    continue
                images[role] = frame.image
                run.serials[role] = str(frame.camera_serial or "")
                run.hashes[role] = str(frame.settings_hash or "")
                run.live_ok = run.live_ok and int(frame.status) == int(FrameStatus.OK)
                if i + 1 < len(plan) and closeup_overlap(program):
                    self._analyse_early(run, program, role, dict(images), found)
        finally:
            for _, aim, _, home in plan:
                if aim.camera_role not in homed:      # a tour cut short: never leave the camera zoomed in
                    homed.add(aim.camera_role)
                    if self._aim.return_home(aim.camera_role, home, aim, ahead=ahead):
                        self.__dict__.setdefault("_profile_keys", {}).pop(aim.camera_role, None)
        run.timings["aim"] = _ms(t0)
        return problems

    def _analyse_early(self, run: _Run, program: Program, role: str, images: dict[str, np.ndarray],
                       found: dict[str, ToolResult]) -> None:
        """closeup_overlap: run the program on the pictures taken so far while the camera moves on; the close-up
        tools of 'role' that the executor may take over (engine.execute closeups) are not computed again."""
        outcome: dict[str, Any] = {}

        def work() -> None:
            try:
                outcome["ex"] = self._engine.execute(program, images, px_per_mm=None, time_budget_ms=None, reuse=found)
            except Exception:  # the final run computes these tools itself
                log.warning("early close-up analysis of role %s failed", role, exc_info=True)
        thread = threading.Thread(target=work, name=f"clcv-closeup-{role}", daemon=True)
        thread.start()
        run.closeups.append((role, thread, outcome))

    def _early_closeups(self, run: _Run, program: Program) -> dict[str, ToolResult]:
        """The close-up tool results of the early analyses (closeup_overlap), once they are done."""
        out: dict[str, ToolResult] = {}
        roles = {c.role: c for c in program.cameras}
        for role, thread, outcome in run.closeups:
            thread.join()
            ex = outcome.get("ex")
            tool_roles = {t.id: t.camera_role for t in program.tools}
            if ex is None or role not in roles:
                continue
            out.update({r.tool_id: r for r in ex.tools if tool_roles.get(r.tool_id) == role})
        return out

    def _ensure_profiles(self, program: Program, mode: str) -> list[Reason]:
        """Settings follow the program: write each camera role's stored settings (exposure, gain, ...) to its camera
        once per change of program revision or camera, before the grab. A camera that reads back different values
        is a 2002 fault in production mode (retried on every trigger) and a logged warning in test mode."""
        keys: dict[str, tuple[Any, ...]] = self.__dict__.setdefault("_profile_keys", {})
        problems: list[Reason] = []
        self.__dict__["_pin_events"] = {}
        self.__dict__["_pin_full"] = set()               # lane PIN2: roles written in full by this call
        self.__dict__["_pin_ms"] = 0.0
        self.__dict__["_pin_checked"] = False
        for cam in program.cameras:
            if cam.aim is not None:                          # aimed roles: settings per shot (runtime/aim.py)
                continue
            if not cam.features:
                # no program settings: the camera's own (lane FIX), kept like a program profile (lane PIN)
                problems.extend(self._ensure_station_default(cam, keys, program, mode) or [])
                continue
            try:
                b = self._fleet.binding(self._station_id, cam.role)
            except Exception:  # noqa: BLE001 - reported by the camera readiness reasons
                continue
            if b is None:
                continue
            base = self._default_for(cam)
            key = (program.number, program.revision, cam.role, b.serial, _settings_key(cam), repr(sorted(base.items())))
            if (self.__dict__.get("_own_settings") or {}).get(cam.role) == key + (self._camera_epoch(b.serial),) \
                    and mode != "production":
                # lane CAMFIX (QA4-B M3): this camera did not take the settings the program was taught with on
                # another camera; nothing changed since: it keeps its own settings (no rewrite, no audit row)
                problems.extend(self._ensure_station_default(cam, keys, None, mode) or [])
                continue
            # lane PIN: a camera reopened since (keeper, reconnect, restart) has unknown settings: written in full
            outside: dict[str, tuple[Any, Any]] | None = None
            if keys.get(cam.role) == key + (self._camera_epoch(b.serial),):
                kept, outside = self._keep_image(cam, b.serial, program)
                if kept and self._camera_still_set(cam, b.serial):
                    continue
                keys.pop(cam.role, None)   # moved since: power cycle, another program or a change on the Cameras page
            if outside is None:
                outside = self._pin_before_write(b.serial, cam)
            self.__dict__["_pin_full"].add(cam.role)
            profile = CameraProfile(role=cam.role, imaging_class=cam.imaging_class, features=dict(cam.features),
                                    strobe=dict(cam.strobe))
            epoch = self.__dict__.get("_settings_epoch", 0)
            self._write_default_part(cam, base)     # the station default under the program's settings (lane CAM2)
            try:
                applied = self._fleet.apply_profile(self._station_id, cam.role, profile)
            except Exception as exc:  # noqa: BLE001
                problems.append(reason(2002, NR_SETTINGS, f"Camera settings for role '{cam.role}' could not be "
                                       f"written: {exc}", "Check the camera on the Cameras page, then retry.",
                                       cam.role))
                continue
            motion = _motion_keys(cam.features, getattr(applied, "read_back", None))
            if motion and not self._aim.settle(cam.role):
                problems.append(reason(2004, NR_CAMERA, f"The camera of role '{cam.role}' was still moving after "
                                       "turning to the program's view", "Check that nothing blocks the camera, then "
                                       "trigger again", cam.role))
                continue
            # a camera without pan/tilt/zoom/focus (a fixed industrial camera bound to a PTZ program's role, real
            # Cognex 2026-11-25) has nothing to wait for: settling it waited 8 s per trigger for a still image
            landed = self._land_focus(cam, program, b.serial) if motion else None
            if landed is not None:
                got, still = landed
                if not still:
                    problems.append(reason(2004, NR_CAMERA, f"The camera of role '{cam.role}' was still moving after "
                                           "its focus was set", "Check that nothing blocks the camera, then trigger "
                                           "again", cam.role))
                    continue
                try:
                    # the program's own settings are the last ones written: each frame records their hash and the
                    # camera's health compares against them (lane REVIEW F7); pan, tilt, zoom and focus are already
                    # there, so nothing moves
                    applied = self._fleet.apply_profile(self._station_id, cam.role, profile)
                except Exception as exc:  # noqa: BLE001
                    problems.append(reason(2002, NR_SETTINGS, f"Camera settings for role '{cam.role}' could not be "
                                           f"written: {exc}", "Check the camera on the Cameras page, then retry.",
                                           cam.role))
                    continue
                if isinstance(applied.mismatches, dict):
                    if _focus_close(got, cam.features["Focus"]):
                        applied.mismatches.pop("Focus", None)
                    elif got is not None:              # lane REVIEW F6: a focus that never landed is a mismatch
                        applied.mismatches["Focus"] = (cam.features["Focus"], got)
            if (applied.ok or mode != "production") and self.__dict__.get("_settings_epoch", 0) == epoch:
                keys[cam.role] = key + (self._camera_epoch(b.serial),)
            if not applied.ok:
                bad = "; ".join(f"{k}: this camera has no {k}" if v[1] is None else
                                f"{k}: asked {v[0]}, camera reports {v[1]}" for k, v in sorted(applied.mismatches.items()))
                log.warning("camera settings for P%s r%s role %s read back differently: %s", program.number,
                            program.revision, cam.role, bad)
                if mode == "production":
                    other = self._taught_on_other(program, cam, b.serial)
                    problems.append(reason(2002, NR_SETTINGS, f"Camera settings not applied on role '{cam.role}' "
                                           f"({bad})" + (f"; the program was taught on camera {other}" if other else ""),
                                           (f"Switch the role back to camera {other}, or teach the settings on this "
                                            "camera: Cameras > Live view > Save settings to program" if other else
                                            "Open Cameras > Live view, check the settings, then retry."), cam.role))
            pinned = self._pin_settle(program, cam, b.serial, mode, applied, outside)
            other = self._taught_on_other(program, cam, b.serial) if pinned else None
            if pinned and other is not None and mode != "production":
                problems.extend(self._use_own_settings(program, cam, b.serial, other, applied, keys,
                                                       key + (self._camera_epoch(b.serial),), mode))
                continue
            (self.__dict__.get("_own_settings") or {}).pop(cam.role, None)
            if pinned:
                problems.extend(pinned)
                keys.pop(cam.role, None)               # written in full again on the next trigger
        return problems

    def _taught_on_other(self, program: Program, cam: Any, serial: str) -> str | None:
        """The camera the program's pinned settings of this role were taught on, when it is not the bound camera."""
        from ..fleet import imaging as pin
        entry = (getattr(program, "resources", None) or {}).get(pin.PIN_KEY)
        if not isinstance(entry, dict) or cam.role not in {str(r) for r in entry.get("roles") or []}:
            return None
        taught = entry.get("camera")
        return str(taught) if taught and str(taught) != serial else None

    def _use_own_settings(self, program: Program, cam: Any, serial: str, other: str, applied: Any,
                          keys: dict[str, Any], state: tuple[Any, ...], mode: str) -> list[Reason]:
        """Lane CAMFIX (QA4-B M3): after a switch to another camera (Test mode) the program's settings were taught on
        a different camera and this one does not take them (another camera type has none of the UVC names; another
        USB camera other ranges). The station then gives this camera its own settings (its station default, or none),
        stays READY, and says it once on the Run screen and in the audit trail - instead of NOT READY 2002, which
        refused the very Test picture needed to re-teach. Production keeps 2002 (with the plain reason)."""
        self.__dict__.setdefault("_pin_faults", {}).pop(cam.role, None)
        self.__dict__.setdefault("_pin_fault_state", {}).pop(cam.role, None)
        self.__dict__.setdefault("_pin", {}).pop(cam.role, None)
        self.__dict__.setdefault("_own_settings", {})[cam.role] = state
        keys.pop(cam.role, None)
        problems = self._ensure_station_default(cam, keys, None, mode) or []
        bad = dict(getattr(applied, "mismatches", None) or {})
        unsupported = set((getattr(applied, "read_back", None) or {}).get("_unsupported") or []) & set(cam.features)
        has_no = sorted({k for k, v in bad.items() if v[1] is None} | unsupported)
        differ = sorted(k for k, v in bad.items() if v[1] is not None)
        parts = []
        if has_no:
            parts.append("this camera has no " + ", ".join(has_no[:6]) + (" ..." if len(has_no) > 6 else ""))
        if differ:
            parts.append("it does not take " + ", ".join(f"{k} {_short(bad[k][0])} (reports {_short(bad[k][1])})"
                                                         for k in differ[:4]) + (" ..." if len(differ) > 4 else ""))
        why = "; ".join(parts) or "it does not take them"
        rec = (self.__dict__.get("_applied_profiles") or {}).get(cam.role) or {}
        own = "its station default" if rec.get("default_keys") else "its settings as they are (no station default)"
        text = (f"Role '{cam.role}' now uses camera {serial}; program No.{program.number} rev {program.revision} was "
                f"taught on camera {other} and {why}. Test pictures use this camera's own settings ({own}). To use "
                f"this camera in Production, teach the program's settings on it (Cameras > Live view > Save settings "
                f"to program), or switch the role back to {other}.")
        log.warning("%s", text)
        details = {"role": cam.role, "serial": serial, "taught_on": other, "program": program.number,
                   "revision": program.revision, "has_no": has_no, "differ": differ}
        audit, store = self.__dict__.get("_audit"), self.__dict__.get("_store")
        if audit is not None:
            try:
                if store is not None:
                    with store.transaction():
                        audit.log("station.camera_own_settings", "system", details)
                else:
                    audit.log("station.camera_own_settings", "system", details)
            except Exception:  # noqa: BLE001 - logged above; never fails the trigger
                log.warning("audit of the camera's own settings failed", exc_info=True)
        n = int((self.__dict__.get("_pin_notice") or {}).get("id") or 0) + 1
        at = iso(self._clock()) if callable(self.__dict__.get("_clock")) else None
        self.__dict__["_pin_notice"] = {"id": n, "at": at, "role": cam.role, "serial": serial, "text": text,
                                        "changes": {}, "restored": False, "own_settings": True}
        return problems

    def _default_for(self, cam: Any) -> dict[str, Any]:
        """The part of the role camera's station default this program role does not set (see default_part)."""
        fn = getattr(self._fleet, "station_default_profile", None)
        if not callable(fn):
            return {}
        try:
            profile = fn(self._station_id, cam.role)
        except Exception:  # noqa: BLE001 - no default: the program's own settings only, as before
            log.debug("station default of role %s not available", cam.role, exc_info=True)
            return {}
        return default_part(dict(cam.features), dict(profile.features)) if profile is not None else {}

    def _write_default_part(self, cam: Any, base: dict[str, Any]) -> None:
        """Write the station default part before the program's own settings. Only logged when the camera does not take
        it: the production mismatch check compares the program's own keys, exactly as before (lane CAM2)."""
        rec = {"features": {**base, **dict(cam.features)}, "program_keys": sorted(cam.features),
               "default_keys": sorted(base)}
        self.__dict__.setdefault("_applied_profiles", {})[cam.role] = rec
        if not base:
            return
        try:
            applied = self._fleet.apply_profile(self._station_id, cam.role, CameraProfile(
                role=cam.role, imaging_class="station-default", features=dict(base)))
        except Exception as exc:  # noqa: BLE001 - the program's own settings are still written and checked
            log.warning("station default part for role %s not written: %s", cam.role, exc)
            rec["default_not_taken"] = sorted(base)
            return
        if not applied.ok:
            rec["default_not_taken"] = sorted(applied.mismatches)
            log.info("station default part for role %s read back differently: %s", cam.role,
                     ", ".join(sorted(applied.mismatches)))

    def _ensure_station_default(self, cam: Any, keys: dict[str, Any], program: Any = None,
                                mode: str = "test") -> list[Reason]:
        """A program without camera settings for a role gets the camera's station default (fleet/station_defaults.py)
        instead of whatever the previous program left on the camera (real Cognex 2026-11-25: a USB-PTZ program's
        1920x1080 / 15.6 ms / gain 2 stayed for the next program). Written once per camera and default, like a
        program profile; it never moves a camera and never makes the station not ready: a camera that does not take
        it is only logged, because the program asked for nothing."""
        fn = getattr(self._fleet, "station_default_profile", None)
        if not callable(fn):
            return []
        try:
            b = self._fleet.binding(self._station_id, cam.role)
            profile = fn(self._station_id, cam.role) if b is not None else None
        except Exception:  # noqa: BLE001 - reported by the camera readiness reasons
            log.debug("station default of role %s not available", cam.role, exc_info=True)
            return []
        if profile is None:
            self.__dict__.setdefault("_applied_profiles", {})[cam.role] = {
                "features": {}, "program_keys": [], "default_keys": [], "note": "no station default: camera as it is"}
            return []
        self.__dict__.setdefault("_applied_profiles", {})[cam.role] = {
            "features": {k: v for k, v in profile.features.items() if k not in _DEFAULT_NEVER}, "program_keys": [],
            "default_keys": sorted(k for k in profile.features if k not in _DEFAULT_NEVER)}
        key = ("station-default", cam.role, b.serial, profile.settings_sha256())
        outside: dict[str, tuple[Any, Any]] | None = None
        if keys.get(cam.role) == key + (_fleet_epoch(self._fleet, b.serial),):
            if program is None:
                return []
            kept, outside = self._keep_image(cam, b.serial, program)     # lane PIN: still the default's image?
            if kept:
                return []
            keys.pop(cam.role, None)
        if outside is None:
            outside = self._pin_before_write(b.serial, cam) if program is not None else {}
        self.__dict__.setdefault("_pin_full", set()).add(cam.role)
        epoch = self.__dict__.get("_settings_epoch", 0)
        try:
            applied = self._fleet.apply_profile(self._station_id, cam.role, profile)
        except Exception as exc:  # noqa: BLE001 - the grab reports a camera that cannot be used
            log.warning("station default settings for role %s not written: %s", cam.role, exc)
            return []
        if not applied.ok:
            log.info("station default for role %s read back differently: %s", cam.role,
                     ", ".join(sorted(applied.mismatches)))
            self.__dict__["_applied_profiles"][cam.role]["default_not_taken"] = sorted(applied.mismatches)
        if self.__dict__.get("_settings_epoch", 0) == epoch:
            keys[cam.role] = key + (_fleet_epoch(self._fleet, b.serial),)
        if program is None:
            return []
        # the default's own keys never make the station not ready (CAM2); one changed outside and not put back does
        problems = self._pin_settle(program, cam, b.serial, mode, None, outside)
        if problems:
            keys.pop(cam.role, None)
        return problems

    # ------------------------------------------------------------------ the station owns the image (lane PIN)
    def _camera_epoch(self, serial: str) -> Any:
        """Changes whenever the fleet or the driver reopened the camera (fleet.camera_epoch); None: unknown."""
        return _fleet_epoch(self._fleet, serial)

    def _imaging_now(self, serial: str, *, open_camera: bool = False) -> dict[str, Any] | None:
        """The camera's imaging controls now (fleet.imaging_readback: USB one cheap read); None: cannot tell."""
        fn = getattr(self._fleet, "imaging_readback", None)
        if not callable(fn):
            return None
        try:
            got = fn(serial, open=True) if open_camera else fn(serial)
        except Exception:  # noqa: BLE001 - cannot tell: nothing is judged changed
            log.debug("imaging read-back of %s failed", serial, exc_info=True)
            return None
        if not isinstance(got, dict) or not isinstance(got.get("features"), dict):
            return None
        return got

    @staticmethod
    def _aim_keys(program: Program, role: str) -> set[str]:
        """Settings the station's own aimed shots write on role's camera (AimSpec.features, e.g. a close-up gain)."""
        out: set[str] = set()
        for c in program.cameras:
            if c.aim is not None and c.aim.camera_role == role:
                out.update(str(k) for k in (c.aim.features or {}))
        return out

    def _pin_memory(self) -> dict[str, Any]:
        """serial -> the imaging settings the station last left on that camera {role, want, program, at}; kept in the
        store so that a station restart can tell what someone else changed while it was not running."""
        mem = self.__dict__.get("_pin_mem")
        if mem is None:
            store = self.__dict__.get("_store")
            try:
                mem = dict(store.kv_get(KV_IMAGING_PIN) or {}) if store is not None else {}
            except Exception:  # noqa: BLE001
                mem = {}
            self.__dict__["_pin_mem"] = mem
        return mem

    def _pin_remember(self, serial: str, role: str, want: dict[str, Any], program: Program) -> None:
        mem = self._pin_memory()
        entry = {"role": role, "want": to_jsonable(dict(want)), "program": [int(program.number), int(program.revision)]}
        old = mem.get(serial)
        if old and old.get("want") == entry["want"] and old.get("role") == role:
            return
        mem[serial] = {**entry, "at": iso(self._clock()) if callable(self.__dict__.get("_clock")) else None}
        store = self.__dict__.get("_store")
        if store is None:
            return
        try:
            with store.transaction():
                store.kv_set(KV_IMAGING_PIN, mem)
        except Exception:  # noqa: BLE001 - memory only: the next restart cannot tell what changed meanwhile
            log.warning("imaging settings of camera %s not stored", serial, exc_info=True)

    def _pin_before_write(self, serial: str, cam: Any = None) -> dict[str, tuple[Any, Any]]:
        """Before a full write: what differs on the camera from the imaging settings the station last left on it
        (another program on this PC while the station restarted, a driver default after a reopen).

        Lane PIN2 (live 23:03, result #961: exposure changed from outside after the restart that deployed lane PIN,
        restored by the full write but never named): with nothing remembered for this camera yet (first start of this
        version, a camera newly bound), the reference is the camera's station default - its own state when the station
        first opened it, stored in the fleet - for the settings this role takes from that default. Not after a change
        by hand on the Cameras page (forget_camera_settings): that is the station's own change."""
        mem = self._pin_memory()
        last = mem.get(serial) or {}
        want = dict(last.get("want") or {})
        if not want and cam is not None and not mem.get(PIN_CLEARED):
            want = self._default_reference(cam)
        if not want:
            return {}
        t0 = time.perf_counter()
        try:
            now = self._imaging_now(serial, open_camera=True)
            if now is None:
                return {}
            from ..fleet import imaging as pin
            return pin.differences(want, now["features"], now.get("controls"))
        finally:
            self.__dict__["_pin_ms"] = self.__dict__.get("_pin_ms", 0.0) + _ms(t0)

    def _default_reference(self, cam: Any) -> dict[str, Any]:
        """The imaging part of the role camera's station default that this role leaves to the default (lane PIN2)."""
        fn = getattr(self._fleet, "station_default_profile", None)
        if not callable(fn):
            return {}
        try:
            profile = fn(self._station_id, cam.role)
        except Exception:  # noqa: BLE001 - no default: nothing to compare with
            return {}
        if profile is None:
            return {}
        from ..fleet import imaging as pin
        feats = {k: v for k, v in dict(profile.features).items() if k not in _DEFAULT_NEVER}
        if cam.features:
            feats = default_part(dict(cam.features), feats)
        moving = any(k in (cam.features or {}) for k in ("Pan", "Tilt", "Zoom"))
        return pin.imaging_part(feats, moving)

    def _settle_pictures(self, run: _Run, program: Program, roles: list[str]) -> list[Reason]:
        """Lane PIN2 (live 2026-11-25 23:05, result #972: the exposure was restored 19 ms before the grab and the judged
        picture was still the dark one, paint NG dE00 16.09). After any write that changed a picture setting of a
        role's camera - the per-trigger restore, a full write after a reopen, a program or role profile switch, the
        return home - the driver waits for frames made with it (uvc.settle_imaging: newer than the write + exposure +
        two frame periods, level steady and moved as the new exposure moves it, at most 1.5 s). Never settled: NOT
        EVALUATED with the reason, never a judged wrong picture. Nothing written: no call costs more than a lock, and no
        timing key. The wait is timings_ms.settings_settle."""
        fn = getattr(self._fleet, "settle_imaging", None)
        if not callable(fn):
            return []
        t0 = time.perf_counter()
        waited = False
        problems: list[Reason] = []
        for role in roles:
            try:
                got = fn(self._station_id, role)
            except Exception:  # noqa: BLE001 - the grab reports a camera that cannot be used
                log.debug("settle of role %s failed", role, exc_info=True)
                continue
            if not isinstance(got, dict):
                continue
            waited = True
            self._pin_name_overwritten(program, role, got)
            changed = ", ".join(sorted(got.get("changes") or {}))
            if got.get("settled"):
                log.info("role %s: picture settled %.0f ms after the settings write (%s; level %s -> %s)", role,
                         float(got.get("waited_ms") or 0.0), changed, _short(got.get("level_before")),
                         got.get("levels"))
                continue
            # lane PIN3: an outside write and the station's within one frame never show the move the rules ask for -
            # write the settings again (and prove the camera applies them) once before giving up on the picture
            t_retry = time.perf_counter()
            again = self._resettle(role)
            run.timings["settings_settle_retry"] = _ms(t_retry)
            if isinstance(again, dict) and again.get("settled"):
                log.info("role %s: picture settled on the second try (%s): %s", role, again.get("retry"),
                         {k: again.get(k) for k in ("waited_ms", "levels", "level_before", "checked")})
                continue
            if isinstance(again, dict):
                got = {**got, "why": f"{got.get('why') or 'picture not steady'}; written again once: "
                                     f"{again.get('why') or 'not settled'}"}
            log.warning("role %s: picture not settled after the settings write: %s", role, got)
            problems.append(reason(2002, NR_SETTINGS, f"The camera of role '{role}' had not applied its new settings "
                                   f"({changed}) to the picture {float(got.get('waited_ms') or 0.0):.0f} ms after they "
                                   f"were written ({got.get('why') or 'picture not steady'}): not judged",
                                   "Trigger again. If it repeats, check the camera on Cameras > Live view (another "
                                   "program may be changing it).", role))
        if waited:
            run.timings["settings_settle"] = _ms(t0)
        return problems

    def _resettle(self, role: str) -> dict[str, Any] | None:
        """fleet.resettle_imaging (lane PIN3), None when the fleet or the camera's driver has none."""
        fn = getattr(self._fleet, "resettle_imaging", None)
        if not callable(fn):
            return None
        try:
            got = fn(self._station_id, role)
        except Exception:  # noqa: BLE001 - the first settle's reason stands
            log.debug("second settle of role %s failed", role, exc_info=True)
            return None
        return got if isinstance(got, dict) else None

    def _pin_name_overwritten(self, program: Program, role: str, got: dict[str, Any]) -> None:
        """A write in this inspection that the station's check did not make (the return home of a pinned role writes
        the overview's imaging before the check runs) can put back a setting someone else had changed. The driver
        knows what the camera had before that write: name it like any other outside change (lane PIN2)."""
        state = (self.__dict__.get("_pin") or {}).get(role)
        if not state or not state.get("want") or role in (self.__dict__.get("_pin_full") or set()):
            return                       # a full write names what it found itself (_pin_before_write)
        from ..fleet import imaging as pin
        since = int(self.__dict__.get("_trigger_ns") or 0)
        want = dict(state["want"])
        own = self._aim_keys(program, role)
        named = set(((self.__dict__.get("_pin_events") or {}).get(role) or {}).get("changes") or {})
        found: dict[str, tuple[Any, Any]] = {}
        for k, change in (got.get("changes") or {}).items():
            was = change[0] if len(change) > 0 else None
            at = int(change[2]) if len(change) > 2 and change[2] is not None else 0
            if k in want and k not in own and k not in named and at >= since and was is not None \
                    and not pin.matches(k, want[k], was):
                found[k] = (want[k], was)
        if found:
            self._pin_report(role, str(state.get("serial") or ""), found, {})

    def _keep_image(self, cam: Any, serial: str, program: Program) -> tuple[bool, dict[str, tuple[Any, Any]]]:
        """Before every inspection whose settings are already on the camera: are its imaging controls still the role's
        applied profile? One read (USB ~3-10 ms on the reused DirectShow device); what differs is written back alone
        (frames keep the program's settings hash). Returns (kept, changed outside); kept False: write the role in full."""
        pin_state = (self.__dict__.get("_pin") or {}).get(cam.role)
        if not pin_state or pin_state.get("serial") != serial or not pin_state.get("want"):
            return True, {}
        from ..fleet import imaging as pin
        t0 = time.perf_counter()
        try:
            now = self._imaging_now(serial)
            if now is None:
                return True, {}
            self.__dict__["_pin_checked"] = True
            want = dict(pin_state["want"])
            diff = pin.differences(want, now["features"], now.get("controls"))
            if not diff:
                return True, {}
            own = self._aim_keys(program, cam.role)
            outside = {k: v for k, v in diff.items() if k not in own}
            restore = getattr(self._fleet, "restore_imaging", None)
            if not callable(restore):
                return False, outside
            try:
                applied = restore(self._station_id, cam.role, pin.with_partners(want, set(diff)))
            except Exception as exc:  # noqa: BLE001 - the full write reports it
                log.warning("role %s: changed camera settings not written back (%s); writing the profile in full",
                            cam.role, exc)
                return False, outside
            if applied is None or not applied.ok:
                return False, outside
            if outside:
                self._pin_report(cam.role, serial, outside, {})
            else:
                log.info("role %s: the close-up settings %s put back to the overview's", cam.role, sorted(diff))
            self.__dict__.setdefault("_pin_faults", {}).pop(cam.role, None)
            return True, {}
        finally:
            self.__dict__["_pin_ms"] = self.__dict__.get("_pin_ms", 0.0) + _ms(t0)

    def _pin_settle(self, program: Program, cam: Any, serial: str, mode: str, applied: Any,
                    outside: dict[str, tuple[Any, Any]] | None) -> list[Reason]:
        """After a role's profile was written in full: remember the imaging settings the camera took (checked before
        every inspection from now on), report what had been changed outside the station, and make the station
        NOT READY when a setting does not take that the program was taught with (pinned roles, Test mode too) or that
        someone else changed and the station could not put back (any program)."""
        from ..fleet import imaging as pin
        rec = (self.__dict__.get("_applied_profiles") or {}).get(cam.role) or {}
        features = dict(rec.get("features") or cam.features or {})
        t0 = time.perf_counter()
        now = self._imaging_now(serial)
        self.__dict__["_pin_ms"] = self.__dict__.get("_pin_ms", 0.0) + _ms(t0)
        moving = any(k in features for k in ("Pan", "Tilt", "Zoom")) or any(
            c.aim is not None and c.aim.camera_role == cam.role for c in program.cameras) or \
            bool(now and pin.moves(now.get("controls")))
        want = pin.imaging_part(features, moving)
        own_bad = dict(getattr(applied, "mismatches", None) or {}) if applied is not None else {}
        not_taken = set(own_bad) | set(rec.get("default_not_taken") or [])
        if now is not None:
            not_taken |= set(pin.differences(want, now["features"], now.get("controls")))
            got = dict(now["features"])
        else:
            got = dict(getattr(applied, "read_back", None) or {})
        missing = {k for k in not_taken if k in want}
        # what this profile writes: a setting changed outside that the new profile does not set is not put back
        outside = {k: v for k, v in (outside or {}).items() if k in want}
        lost = {k: (want.get(k, v[0]), got.get(k, v[1])) for k, v in outside.items() if k in missing}
        if outside:
            self._pin_report(cam.role, serial, {k: v for k, v in outside.items() if k not in lost}, lost)
        strict = cam.role in pin.pinned_roles(program)
        taught = {k: (want[k], got.get(k)) for k in sorted(missing) if strict and k in (cam.features or {})}
        problems: list[Reason] = []
        faults = self.__dict__.setdefault("_pin_faults", {})
        if lost or taught:
            words = "; ".join(f"{k}: this camera has no {k}" if v[1] is None else
                              f"{k}: asked {_short(v[0])}, camera reports {_short(v[1])}"
                              for k, v in sorted({**taught, **lost}.items()))
            if lost:
                r = reason(2002, NR_SETTINGS, f"Camera settings of role '{cam.role}' were changed outside the station "
                           f"and could not be put back ({words})", "Close any other program that uses this camera "
                           "(a camera app, the old inspection app), check it on Cameras > Live view, then trigger again",
                           cam.role)
            else:
                other = self._taught_on_other(program, cam, serial)
                r = reason(2002, NR_SETTINGS, f"Camera settings not applied on role '{cam.role}': the camera did not "
                           f"take the settings the program was taught with" + (f" on camera {other}" if other else "")
                           + f" ({words})", (f"Switch the role back to camera {other}, or teach" if other else
                                             "Check that the program's camera is the one bound to this role (Cameras "
                                             "page); for another camera teach") + " the settings on this camera: "
                           "Cameras > Live view > Save settings to program", cam.role)
            faults[cam.role] = r
            # QA4-B M2: retried in the background only when something changed since (camera, reopen, settings)
            self.__dict__.setdefault("_pin_fault_state", {})[cam.role] = {
                "state": self._pin_state(program, cam.role), "kind": "lost" if lost else "taught"}
            reported = set(own_bad) if mode == "production" else set()   # the production 2002 above names these
            if set(lost) | set(taught) - reported:
                problems.append(r)
        else:
            faults.pop(cam.role, None)
            self.__dict__.setdefault("_pin_fault_state", {}).pop(cam.role, None)
        keep = {k: v for k, v in want.items() if k not in missing}
        state = self.__dict__.setdefault("_pin", {})
        if keep:
            state[cam.role] = {"serial": serial, "want": keep}
            self._pin_remember(serial, cam.role, keep, program)
        else:
            state.pop(cam.role, None)
        return problems

    def _pin_report(self, role: str, serial: str, restored: dict[str, tuple[Any, Any]],
                    lost: dict[str, tuple[Any, Any]]) -> None:
        """Audit once and tell the Run screen once: the camera's settings were changed by something outside the station
        (station value, value found) and put back - or not."""
        if not restored and not lost:
            return
        changes = {k: [to_jsonable(v[0]), to_jsonable(v[1])] for k, v in sorted({**restored, **lost}.items())}
        words = ", ".join(f"{k} {_short(v[0])} (found {_short(v[1])})" for k, v in changes.items())
        if lost:
            text = f"Camera settings of role '{role}' were changed outside the station and could not all be put back: {words}"
        else:
            text = f"Camera settings of role '{role}' were changed outside the station - restored: {words}"
        log.warning("%s (camera %s)", text, serial)
        details = {"role": role, "serial": serial, "changes": changes, "restored": sorted(restored),
                   "not_restored": sorted(lost)}
        audit, store = self.__dict__.get("_audit"), self.__dict__.get("_store")
        if audit is not None:
            try:
                if store is not None:
                    with store.transaction():
                        audit.log("station.camera_settings_restored", "system", details)
                else:
                    audit.log("station.camera_settings_restored", "system", details)
            except Exception:  # noqa: BLE001 - logged above; never fails the trigger
                log.warning("audit of the restored camera settings failed", exc_info=True)
        n = int((self.__dict__.get("_pin_notice") or {}).get("id") or 0) + 1
        at = iso(self._clock()) if callable(self.__dict__.get("_clock")) else None
        self.__dict__["_pin_notice"] = {"id": n, "at": at, "role": role, "serial": serial, "text": text,
                                        "changes": changes, "restored": not lost}
        self.__dict__.setdefault("_pin_events", {})[role] = {"changes": changes, "restored": sorted(restored),
                                                             "not_restored": sorted(lost), "at": at}

    def _pin_fault_reasons(self, program: Program | None) -> list[Reason]:
        """Status only (never a trigger gate, so the next trigger still retries): a camera that did not take its
        settings. Retried in the background at most every PIN_RETRY_S while it lasts."""
        faults = self.__dict__.get("_pin_faults") or {}
        if not faults or program is None:
            return []
        roles = {c.role for c in program.cameras}
        out = [r for role, r in sorted(faults.items()) if role in roles]
        now = time.monotonic()
        last = self.__dict__.get("_pin_retry_at", -1e9)
        if out and not self.__dict__.get("_busy") and now - last >= PIN_RETRY_S and self._pin_retry_due(program, now):
            self.__dict__["_pin_retry_at"] = now
            threading.Thread(target=self._prepare_cameras, args=(program,), name="clcv-pin-retry", daemon=True).start()
        return out

    def _pin_state(self, program: Program, role: str) -> tuple[Any, ...]:
        """What a camera-settings fault depends on: program revision, bound camera, its reopen count, settings edits."""
        b = self._binding_or_none(role)
        serial = getattr(b, "serial", None)
        return (program.number, program.revision, serial, self._camera_epoch(serial) if serial else None,
                self.__dict__.get("_settings_epoch", 0))

    def _pin_retry_due(self, program: Program, now: float) -> bool:
        """QA4-B M2: a camera that cannot take the settings was written in full every 5 s (two audit rows each time).
        Retry in the background only when something changed since the fault (another camera, a reopen, settings
        edited), and a "changed outside the station" fault also every PIN_RETRY_LOST_S (the other program may have
        let go); the next trigger always tries again."""
        states = self.__dict__.get("_pin_fault_state") or {}
        faults = self.__dict__.get("_pin_faults") or {}
        for role in faults:
            rec = states.get(role)
            if rec is None or rec.get("state") != self._pin_state(program, role):
                return True
            if rec.get("kind") == "lost" and now - self.__dict__.get("_pin_retry_at", -1e9) >= PIN_RETRY_LOST_S:
                return True
        return False

    def camera_notice(self) -> dict[str, Any] | None:
        """The last "camera settings were changed outside the station" event (Run screen shows it once)."""
        n = self.__dict__.get("_pin_notice")
        return dict(n) if n else None

    def _execute(self, run: _Run, program: Program, images: dict[str, np.ndarray],
                 budget_ms: int | None, *, overview_label: ToolResult | None = None) -> InspectionResult:
        t_ex = time.perf_counter()
        try:
            # the aim target search already ran this program's overview tools on these images: the tools before the
            # first close-up tool are taken over (engine.execute reuse; only for the very same program object)
            reuse = run.phase1[1] if run.phase1 is not None and run.phase1[0] is program else None
            # closeup_overlap: close-ups already analysed while the camera moved on (taken over only when identical)
            early = self._early_closeups(run, program) if reuse and run.closeups else {}
            ex = self._engine.execute(program, images, px_per_mm=None, time_budget_ms=budget_ms,
                                      **({"reuse": reuse} if reuse else {}), **({"closeups": early} if early else {}))
            run.timings["process"] = _ms(t_ex)
            try:
                total = TotalStatus(int(ex.total))
            except (TypeError, ValueError):
                total = TotalStatus.NOT_EVALUATED
            result = self._base_result(run, program, total)
            result.tools = list(ex.tools)
            result.first_fail = ex.first_fail
            result.reason_code = ex.reason_code
            if total == TotalStatus.OK:
                errors = result_errors(program, result.tools)
                if errors:
                    result = self._not_evaluated(run, program, [
                        reason(3004, NR_PROGRAM, message, fault(3004).action) for message in errors.values()])
        except Exception as exc:  # noqa: BLE001 - engine failure: NOT_EVALUATED, evidence still kept
            log.exception("engine failed on inspection %s", run.iid)
            run.timings["process"] = _ms(t_ex)
            result = self._not_evaluated(run, program, [reason(
                4002, NR_FAULT, f"Inspection engine error: {type(exc).__name__}: {exc}")])
        if overview_label is not None:
            result.tools.append(overview_label)
        return self._save_evidence(run, program, result, images)

    def _base_result(self, run: _Run, program: Program | None, total: TotalStatus) -> InspectionResult:
        number = program.number if program is not None else int(self._store.kv_get(KV_ACTIVE_PROGRAM) or 0)
        return InspectionResult(
            inspection_id=run.iid, part_seq=run.part_seq, program_number=number,
            program_revision=program.revision if program is not None else 0,
            program_signature=program.plc_signature() if program is not None else 0,
            variant=run.variant, total=total, camera_serials=dict(run.serials), settings_hashes=dict(run.hashes),
            started_at=run.started, is_test=run.is_test, challenge_part=run.challenge_part, source=run.source,
            camera_profiles=self._profiles_record(program))

    def _profiles_record(self, program: Program | None) -> dict[str, dict[str, Any]]:
        """The full camera profile each role ran with (lane CAM2): station default part + the program's own settings,
        and which keys came from where. Aimed roles carry the program's settings (their shots set their own)."""
        if program is None:
            return {}
        known = self.__dict__.get("_applied_profiles") or {}
        out: dict[str, dict[str, Any]] = {}
        for cam in program.cameras:
            rec = known.get(cam.role)
            if rec is None or rec.get("program_keys") != sorted(cam.features):
                rec = {"features": dict(cam.features), "program_keys": sorted(cam.features), "default_keys": []}
            event = (self.__dict__.get("_pin_events") or {}).get(cam.role)
            if event:                       # lane PIN: this inspection's camera was put back to these settings first
                rec = {**rec, "restored": event}
            out[cam.role] = {k: (dict(v) if isinstance(v, dict) else list(v) if isinstance(v, list) else v)
                             for k, v in rec.items()}
        return out

    def _not_evaluated(self, run: _Run, program: Program | None, reasons: list[Reason]) -> InspectionResult:
        result = self._base_result(run, program, TotalStatus.NOT_EVALUATED)
        result.tools = [ToolResult(
            tool_id=STATION_TOOL_ID, status=ToolStatus.ERROR, gating=True,
            values={"fault_codes": [r.code for r in reasons], "reasons": [r.to_dict() for r in reasons]},
            message="; ".join(r.text for r in reasons) or "Not evaluated",
            action=next((r.action for r in reasons if r.action), ""))]
        result.first_fail = STATION_TOOL_ID
        return result

    def forget_camera_settings(self) -> None:
        """Camera settings were changed by hand (Cameras page): the program's own settings are written again before
        the next inspection, instead of judging parts with the hand-set ones (2026-11-22). The epoch keeps a trigger
        that is writing settings right now from storing them as done (lane REVIEW F2)."""
        self.__dict__["_settings_epoch"] = self.__dict__.get("_settings_epoch", 0) + 1
        self.__dict__.setdefault("_profile_keys", {}).clear()
        # lane PIN: settings changed by hand on the station's own Cameras page are not "changed outside the station"
        self.__dict__["_pin"] = {}
        cleared = {PIN_CLEARED: iso(self._clock()) if callable(self.__dict__.get("_clock")) else True}
        self.__dict__["_pin_mem"] = dict(cleared)       # lane PIN2: no station-default reference after a hand change
        store = self.__dict__.get("_store")
        if store is not None:
            try:
                with store.transaction():
                    store.kv_set(KV_IMAGING_PIN, cleared)
            except Exception:  # noqa: BLE001
                log.debug("imaging memory not cleared", exc_info=True)

    def _camera_still_set(self, cam: Any, serial: str) -> bool:
        """For a PTZ camera this station already set up: are pan, tilt, zoom and the manual focus still where the
        program put them? One read-only control read, about 50 ms. A power cycle sends the ValueHD to its own home
        with autofocus on, and the station kept judging that view as "no part in the fixture" until the program
        changed (2026-11-22). True when it cannot tell: the grab and the image quality check still judge the result."""
        f = cam.features
        if not any(k in f for k in ("Pan", "Tilt", "Zoom")):
            return True
        read = getattr(self._fleet, "controls", None)
        if not callable(read):
            return True

        def live() -> dict[str, Any]:
            ctl = (read(serial) or {}).get("controls") or {}
            return {k: (ctl.get(k) or {}).get("value") for k in ("Pan", "Tilt", "Zoom", "Focus")}

        try:
            now = live()
            readable = {k: f[k] for k in ("Pan", "Tilt", "Zoom") if k in f and now.get(k) is not None}
            if not readable:
                return True                                # lane REVIEW F4: nothing readable, cannot tell
            if off_target(now, readable):
                return False
            focus = f.get("Focus") if now.get("Focus") is not None else None
            manual = str(f.get("FocusAuto", "Off")).strip().lower() in ("off", "false", "0", "manual")
            if manual and isinstance(focus, (int, float)) and not isinstance(focus, bool):
                deadline = time.monotonic() + 0.8      # a focus still coming home from above gets there
                while not _focus_close(now.get("Focus"), focus):
                    if time.monotonic() > deadline:
                        return False
                    time.sleep(0.1)
                    now = live()
        except Exception:  # noqa: BLE001
            log.debug("camera position check for role %s failed", cam.role, exc_info=True)
            return True
        return True

    def _land_focus(self, cam: Any, program: Program, serial: str) -> Any:
        """Write a PTZ camera's manual overview focus last and on its own, and wait until the camera reports it.

        Written in one batch with the other settings, the ValueHD's focus move was cut short by the pan, tilt and zoom
        writes that follow it (asked 14900, the camera stopped at 14230): the overview was blurred and every trigger
        was NOT EVALUATED (2026-11-22). With aimed shots on the same camera the focus first lands above its value and
        comes down onto it, as the aimed shots do. Returns the focus the camera reports last (None: nothing to do)."""
        focus = cam.features.get("Focus")
        if (isinstance(focus, bool) or not isinstance(focus, (int, float))
                or not any(k in cam.features for k in ("Pan", "Tilt", "Zoom"))
                or str(cam.features.get("FocusAuto", "Off")).strip().lower() not in ("off", "false", "0", "manual")):
            return None
        overshoot = _focus_overshoot(program, cam)
        got: Any = None
        # returns (the focus the camera reports last, whether the image is still afterwards)
        for value in ([int(focus) + overshoot] if overshoot else []) + [int(focus)]:
            applied = self._fleet.apply_profile(self._station_id, cam.role, CameraProfile(
                role=cam.role, imaging_class=cam.imaging_class, features={"FocusAuto": "Off", "Focus": value},
                strobe=dict(cam.strobe)))
            got = self._wait_focus(serial, value, (applied.read_back or {}).get("Focus"))
            if got is None:
                break                                      # the focus cannot be read: nothing to wait for
        # the lens reports its focus before the picture is sharp (live: focus 14899 reported, image still blurred)
        time.sleep(0.3)
        return got, bool(self._aim.settle(cam.role))      # lane REVIEW F5: a camera still moving is reported

    def _wait_focus(self, serial: str, value: int, got: Any) -> Any:
        """Poll the camera's focus (read only) until it reports value, at most FOCUS_LAND_S."""
        read = getattr(self._fleet, "controls", None)
        if not callable(read):
            return got
        deadline = time.monotonic() + FOCUS_LAND_S
        while not _focus_close(got, value) and time.monotonic() < deadline:
            time.sleep(0.12)
            try:
                got = (((read(serial) or {}).get("controls") or {}).get("Focus") or {}).get("value")
            except Exception:  # noqa: BLE001 - the grab and its image quality check still judge the result
                break
            if got is None:
                break                                      # lane REVIEW F4: no focus to read, do not wait 4 s
        return got

    def _encode_evidence(self, run: _Run, images: dict[str, np.ndarray]) -> dict[str, Any]:
        """The lossless PNG of every role, written side by side (OpenCV releases the GIL while encoding): one after
        the other, three 1080p images took 0.34-0.42 s of a good part's cycle (2026-11-22). Role -> path, or the
        exception that role raised."""
        def save(role: str) -> Any:
            try:
                return self._evidence.save_image(run.iid, role, images[role], run.day)
            except Exception as exc:  # noqa: BLE001 - reported per role by _save_evidence
                return exc
        roles = list(images)
        if len(roles) < 2:
            return {role: save(role) for role in roles}
        with ThreadPoolExecutor(max_workers=min(4, len(roles)), thread_name_prefix="evidence") as pool:
            return dict(zip(roles, pool.map(save, roles)))

    # ------------------------------------------------------------------ evidence after the result (lane SPEED2)
    def evidence_after(self) -> bool:
        """Station setting "Save pictures after the result" (default off: the pictures are written before the result
        is published, and a failed picture makes the result NOT_EVALUATED)."""
        try:
            return self._store.kv_get(KV_EVIDENCE_AFTER, False) is True
        except Exception:  # noqa: BLE001 - unreadable setting: the strict default
            return False

    def set_evidence_after(self, on: bool, user: str) -> dict[str, Any]:
        on = bool(on)
        with self._store.transaction():
            before = self._store.kv_get(KV_EVIDENCE_AFTER, False) is True
            self._store.kv_set(KV_EVIDENCE_AFTER, on)
            self._audit.log("station.evidence_after", user or "system", {"before": before, "after": on})
        self._emit_status()
        return {"evidence_after": on}

    def _picture_not_saved(self, inspection_id: int, role: str, error: str) -> None:
        """A picture of an already published result could not be written: latch the fault (audited); the verdict
        stays as published."""
        self.raise_fault(FAULT_PICTURE_NOT_SAVED, "Picture not saved",
                         "Check the disk where pictures are stored (free space, permissions), then reset the fault. "
                         "The result was published; its picture is missing.",
                         plc_reset=True, details={"inspection_id": int(inspection_id), "role": role,
                                                  "error": str(error)[:300]})

    def _save_evidence_after(self, run: _Run, program: Program | None, result: InspectionResult,
                             images: dict[str, np.ndarray]) -> InspectionResult:
        t0 = time.perf_counter()
        for role in images:
            result.evidence[role] = str(self._evidence.png_path(run.iid, role, run.day))
        render = getattr(self._engine, "render_overlays", None)
        tools, total = list(result.tools), result.total

        def overlay(role: str, image: Any) -> Any:
            role_tools = [t for t in tools if program is not None and program.tool(t.tool_id) is not None
                          and program.tool(t.tool_id).camera_role == role]
            return render(image, role_tools, total=total)

        try:
            self._evidence_bg.submit(run.iid, run.day, images, overlay if callable(render) else None)
        except Exception as exc:  # noqa: BLE001 - the writer is closed or stuck: the result still goes out
            log.exception("pictures of %s not queued", run.iid)
            self._picture_not_saved(run.iid, ",".join(images), f"not queued: {exc}")
        run.timings["evidence"] = _ms(t0)
        return result

    def _save_evidence(self, run: _Run, program: Program | None, result: InspectionResult,
                       images: dict[str, np.ndarray]) -> InspectionResult:
        """Lossless PNG per role (+ overlay thumbnail). A failed PNG turns any verdict into NOT_EVALUATED.
        With "Save pictures after the result" on, the pictures are written after the result is published instead."""
        if images and self.evidence_after():
            return self._save_evidence_after(run, program, result, images)
        t0 = time.perf_counter()
        pngs = self._encode_evidence(run, images)
        for role, image in images.items():
            try:
                png = pngs[role]
                if isinstance(png, BaseException):
                    raise png
            except Exception as exc:  # noqa: BLE001
                log.exception("evidence write failed for %s/%s", run.iid, role)
                if result.total != TotalStatus.NOT_EVALUATED:
                    failed = self._not_evaluated(run, program, [reason(
                        5002, NR_STORAGE, f"Evidence image for role '{role}' could not be saved: {exc}")])
                    failed.tools.extend(result.tools)
                    failed.evidence.update(result.evidence)
                    result = failed
                continue
            result.evidence[role] = str(png)
            render = getattr(self._engine, "render_overlays", None)
            if callable(render):
                try:
                    role_tools = [t for t in result.tools if program is not None and program.tool(t.tool_id)
                                  is not None and program.tool(t.tool_id).camera_role == role]
                    self._evidence.save_overlay(png, render(image, role_tools, total=result.total))
                except Exception:  # noqa: BLE001 - the thumbnail is a convenience, the PNG is the record
                    log.warning("overlay thumbnail failed for %s/%s", run.iid, role, exc_info=True)
        run.timings["evidence"] = _ms(t0)
        return result

    def _finish(self, run: _Run, program: Program | None, result: InspectionResult, purpose: str, user: str,
                counts: bool) -> InspectionResult:
        """Abort/challenge handling, store (exactly once), counters, statistics, listeners."""
        if run.triggered and self._abort.is_set() and result.total in (TotalStatus.OK, TotalStatus.NG):
            result.total = TotalStatus.ABORTED
            result.tools.append(ToolResult(tool_id=STATION_TOOL_ID, status=ToolStatus.ERROR,
                                           message="Inspection aborted by the PLC", gating=True))
        if run.triggered:
            run.timings["cycle"] = _ms(run.t0)
        result.timings_ms = {**run.timings, **result.timings_ms}
        result.finished_at = iso(self._clock())
        evaluation = None
        if run.challenge_part and self._challenges is not None and program is not None:
            try:
                evaluation = self._challenges.evaluate(program, result)
                result.total = TotalStatus(int(evaluation["total"]))
            except Exception:  # noqa: BLE001 - an unjudged challenge is not a pass
                log.exception("challenge evaluation failed for %s", run.iid)
                evaluation = None
                result.total = TotalStatus.NOT_EVALUATED
        result.context = run.context
        self._store.add_result(result)
        self._count(result, purpose == PRODUCTION and not run.is_test, run)
        if evaluation is not None:
            try:
                self._challenges.commit(result, evaluation, user=user or "operator", counts=counts)
            except Exception:  # noqa: BLE001
                log.exception("challenge commit failed for %s", run.iid)
        with self._lock:
            if run.triggered and "cycle" in result.timings_ms:
                self._cycle.append(float(result.timings_ms["cycle"]))
            self._last = self._summary(result)
        self._emit("result", to_jsonable(result.to_dict()))
        if (run.triggered and result.is_test and self._mode == "test"
                and self._shadow.enabled and not self.evidence_after()):
            try:
                shadow_program = self._programs.get(result.program_number, result.program_revision) if run.identified else program
                self._shadow.submit(shadow_program, result)
            except Exception:
                log.exception("Shadow pilot could not accept inspection %s", result.inspection_id)
        return result

    def _count(self, result: InspectionResult, production: bool, run: _Run) -> None:
        cycle = float(result.timings_ms.get("cycle", 0.0)) if run.triggered else 0.0

        def bump(cur: dict[str, Any] | None) -> dict[str, Any]:
            c = dict(cur or {})
            c.setdefault("since", iso(self._clock()))
            c["total"] = int(c.get("total", 0)) + 1
            key = result.total.name.lower()
            c[key] = int(c.get(key, 0)) + 1
            c["cycle_sum_ms"] = float(c.get("cycle_sum_ms", 0.0)) + cycle
            c["cycle_max_ms"] = max(float(c.get("cycle_max_ms", 0.0)), cycle)
            return c
        self._store.kv_update(KV_COUNTERS if production else KV_TEST_COUNTERS, bump, {})

    @staticmethod
    def _summary(r: InspectionResult) -> dict[str, Any]:
        failing = next((t for t in r.tools if t.tool_id == r.first_fail), None)
        return {"inspection_id": r.inspection_id, "total": int(r.total), "total_name": r.total.name,
                "part_seq": r.part_seq, "program": r.program_number, "revision": r.program_revision,
                "signature_hex": format_signature(r.program_signature), "first_fail": r.first_fail,
                "reason_code": r.reason_code, "message": failing.message if failing else "",
                "cycle_ms": r.timings_ms.get("cycle"), "finished_at": r.finished_at, "is_test": r.is_test,
                "challenge_part": r.challenge_part, "source": r.source}

    # ------------------------------------------------------------------ replay
    def run_on_images(self, program_number: int, images: dict[str, str], *, revision: int | None = None,
                      source: str = "replay", challenge_part: str | None = None,
                      user: str = "") -> InspectionResult:
        """Run a program on library images: a test result (never production), stored with evidence."""
        if self._library is None:
            raise ServiceError("library-unavailable", "The image library is not available.",
                               "Restart the runtime with the image library enabled.")
        program = self._programs.get(int(program_number), revision)
        roles = [c.role for c in program.cameras]
        missing = [r for r in roles if r not in images]
        if missing:
            raise ServiceError("missing-image", f"Program {program.number} needs an image for camera role(s): "
                               f"{', '.join(missing)}.", "Pick an image for every camera role.")
        loaded: dict[str, np.ndarray] = {}
        for role in roles:
            try:
                img = self._library.load(images[role])
            except ServiceError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise ServiceError("image-not-found", f"Image {images[role]} could not be loaded: {exc}",
                                   "Pick another image in the Library.") from exc
            if not isinstance(img, np.ndarray) or img.size == 0:
                raise ServiceError("image-not-found", f"Image {images[role]} has no pixel data.",
                                   "Pick another image in the Library.")
            loaded[role] = img
        run = self._new_run(part_seq=0, variant=0, is_test=True, challenge_part=challenge_part, source=source,
                            triggered=False)
        run.serials = {role: f"library:{images[role]}" for role in roles}
        result = self._execute(run, program, loaded, None)
        return self._finish(run, program, result, CHALLENGE if challenge_part else ENGINEERING, user, False)

    # ------------------------------------------------------------------ queries
    def results(self, limit: int = 100, offset: int = 0,
                filters: dict[str, Any] | None = None) -> list[InspectionResult]:
        try:
            return self._store.query_results(limit, offset, filters)
        except (KeyError, ValueError) as exc:
            raise ServiceError("bad-filter", f"Invalid result filter: {exc}",
                               "Use total=OK|NG|NOT_EVALUATED..., ISO dates for since/until.") from exc

    def count_results(self, filters: dict[str, Any] | None = None) -> int:
        try:
            return int(self._store.count_results(filters))
        except (KeyError, ValueError) as exc:
            raise ServiceError("bad-filter", f"Invalid result filter: {exc}",
                               "Use total=OK|NG|NOT_EVALUATED..., ISO dates for since/until.") from exc

    # ------------------------------------------------------------------ statistics window ("Clear statistics")
    def stats_cleared(self, program: int) -> dict[str, Any] | None:
        """The last 'clear statistics' of a program: {after_id, at, by} or None. Statistics count only results with a
        larger id; stored results and evidence are never touched."""
        marks = self._store.kv_get("station.stats_cleared") or {}
        mark = marks.get(str(int(program))) if isinstance(marks, dict) else None
        return dict(mark) if isinstance(mark, dict) else None

    def clear_stats(self, program: int, user: str) -> dict[str, Any]:
        newest = self._store.query_results(1, 0, {"program": int(program)})
        mark = {"after_id": int(newest[0].inspection_id) if newest else 0, "by": user,
                "at": self._clock().isoformat(timespec="seconds")}
        with self._store.transaction():
            marks = dict(self._store.kv_get("station.stats_cleared") or {})
            marks[str(int(program))] = mark
            self._store.kv_set("station.stats_cleared", marks)
            self._audit.log("station.stats_clear", user, {"program": int(program), **mark})
        return dict(mark)

    def result(self, inspection_id: int) -> InspectionResult:
        r = self._store.get_result(int(inspection_id))
        if r is None:
            raise ServiceError("not-found", f"Inspection {inspection_id} not found.",
                               "Check the inspection id on the Results page.")
        return r

    def evidence_files(self, inspection_id: int) -> dict[str, dict[str, str | None]]:
        """role -> {"image": lossless PNG, "overlay": JPEG thumbnail or None} for one result."""
        out: dict[str, dict[str, str | None]] = {}
        self._evidence_bg.wait_for(inspection_id, 5.0)     # pictures still being written after the result
        for role, png in self.result(inspection_id).evidence.items():
            ovl = overlay_path(png)
            out[role] = {"image": png, "overlay": str(ovl) if ovl.exists() else None}
        return out

    def reset_counters(self, user: str) -> dict[str, Any]:
        fresh = {"since": iso(self._clock())}
        with self._store.transaction():
            previous = {"production": _counters_view(self._store.kv_get(KV_COUNTERS)),
                        "test": _counters_view(self._store.kv_get(KV_TEST_COUNTERS))}
            self._store.kv_set(KV_COUNTERS, fresh)
            self._store.kv_set(KV_TEST_COUNTERS, fresh)
            self._audit.log("station.counters_reset", user, {"previous": previous})
        self._emit_status()
        return _counters_view(fresh)


def _camera_lost(fleet: Any, serial: str) -> tuple[str, str] | None:
    """(text, action) while the camera keeper reports this bound camera lost (clcvision.fleet.reconnect, lane OPS)."""
    try:
        from ..fleet.reconnect import lost_reason
        return lost_reason(fleet, serial)
    except Exception:  # noqa: BLE001 - only a readiness hint
        return None
