"""Program Studio: the engineer's teach / edit screen (pages + JSON API, lane N4b).

Pages: GET /programs/{n}/studio?rev= (latest revision by default) and GET /programs/new/studio (blank draft).
JSON under /api/studio: tool-types, programs (get / save draft), run (instant feedback, stores nothing), teach,
regression (unsaved program over its OK/NG sets), verify / approve / activate, diff, library. Image upload and
import live on the Library page (lane N4a); the studio links there when the library is empty.

Why the route re-checks rules the services also enforce: the browser is untrusted and the services are written by
other lanes, so role, author != approver and approval state are checked here too (defence in depth, fail closed).
Nothing here persists except through ProgramService and ImageLibrary.
"""
from __future__ import annotations

import copy
import dataclasses
import enum
import json
import logging
import math
import threading
import time
import weakref
from collections import OrderedDict
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import PurePath
from typing import Any, Callable, Iterator

import numpy as np
from fastapi import APIRouter, Body, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, ValidationError

from ...model.geometry import Pose2D
from ...model.program import Program, ToolSpec, format_signature
from ...model.required_checks import config_errors
from ...model.status import ToolStatus, TotalStatus, value_is_valid
from ...runtime.services import AppContext, ServiceError
from ..deps import current_user, get_ctx, render, require_role
from ._common import active_program_key

log = logging.getLogger("clcvision.web.studio")
router = APIRouter()

EDIT_ROLES = ("engineer", "quality")                 # admin is always allowed by require_role
APPROVE_ROLES = ("quality",)
NEAR_FRACTION = 0.10          # inside 10 % of the margin scale = "near threshold" (lane 07 feedback loop)
MAX_TEACH_IMAGES = 200
MAX_REGRESSION_IMAGES = 300
MAX_TOOL_ID_LEN = 40
ENGINE_WAIT_S = 30.0
DIFF_LIMIT = 400
_MISSING_CODES = ("not-found", "unknown-program", "no-such-program", "unknown-revision")


# --------------------------------------------------------------------------------------------- JSON helpers
def to_jsonable(obj: Any, _depth: int = 0) -> Any:
    """Strict JSON from engine output: Starlette serialises with allow_nan=False and FastAPI's encoder does not know
    numpy, so one numpy float or NaN in a tool value would turn an instant-feedback run into a 500."""
    if _depth > 64:
        return "<nested too deep>"
    if obj is None or isinstance(obj, (bool, str)):
        return obj
    if isinstance(obj, enum.Enum):
        return to_jsonable(obj.value, _depth + 1)
    if isinstance(obj, int):
        return int(obj)
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, np.generic):
        return to_jsonable(obj.item(), _depth + 1)
    if isinstance(obj, np.ndarray):
        return to_jsonable(obj.tolist(), _depth + 1)
    if isinstance(obj, Pose2D):
        return to_jsonable(obj.to_dict(), _depth + 1)
    if isinstance(obj, BaseModel):
        return to_jsonable(obj.model_dump(mode="json"), _depth + 1)
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return to_jsonable(dataclasses.asdict(obj), _depth + 1)
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v, _depth + 1) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [to_jsonable(v, _depth + 1) for v in obj]
    if isinstance(obj, (bytes, bytearray)):
        return f"<{len(obj)} bytes>"
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, PurePath):
        return str(obj)
    return str(obj)


def _json(payload: Any) -> JSONResponse:
    return JSONResponse(to_jsonable(payload))


def _finite(value: Any) -> float | None:
    """Numeric view of a tool value for margin maths; None for text, missing or non-finite values."""
    if isinstance(value, (bool, np.bool_)):
        return float(value)
    if isinstance(value, (int, float, np.integer, np.floating)):
        f = float(value)
        return f if math.isfinite(f) else None
    return None


# --------------------------------------------------------------------------------------------- engine access
_ENGINE_LOCK = threading.Lock()


@contextmanager
def _engine_slot() -> Iterator[None]:
    """One studio engine call at a time: the studio usually runs on the production PC, so this keeps several
    engineers' auto-runs from starving the inspection cycle and protects engines that are not re-entrant."""
    if not _ENGINE_LOCK.acquire(timeout=ENGINE_WAIT_S):
        raise ServiceError("busy", "The studio engine is busy with another run or teach.", "Try again in a moment.")
    try:
        yield
    finally:
        _ENGINE_LOCK.release()


def _require_engine(ctx: AppContext, function: str) -> Any:
    engine = getattr(ctx, "engine", None)
    if engine is None or not callable(getattr(engine, function, None)):
        raise ServiceError("engine-unavailable", "The inspection engine is not loaded on this server.",
                           "Tools can still be edited and saved; ask the integrator to enable clcvision.engine.")
    return engine


def _call_engine(code: str, what: str, fn: Callable[[], Any]) -> Any:
    """Engine call whose unexpected exceptions become a readable 409: tools never raise by contract, so this is a
    program/engine defect the engineer must see verbatim (fail closed: no result is fabricated)."""
    try:
        return fn()
    except ServiceError:
        raise
    except Exception as exc:  # noqa: BLE001 - shown to the user with the exception text, logged with traceback
        log.exception("studio %s failed", code)
        raise ServiceError(code, f"The engine could not {what}: {type(exc).__name__}: {exc}",
                           "Check the tool settings; the full error is in the server log.") from exc


def _engine_flags(ctx: AppContext) -> dict[str, bool]:
    engine = getattr(ctx, "engine", None)
    return {name: engine is not None and callable(getattr(engine, fn, None))
            for name, fn in (("run", "execute"), ("teach", "teach_tool"), ("types", "tool_types"))}


def normalise_tool_type(raw: Any) -> dict[str, Any] | None:
    """Pass a tool_types() entry through, filling the keys the form generator needs; drop unnamed entries."""
    if not isinstance(raw, dict) or not raw.get("type"):
        return None
    out = dict(raw)
    out["type"] = str(raw["type"])
    out["label"] = str(raw.get("label") or raw["type"])
    out["category"] = str(raw.get("category") or "Other")
    out["params"] = [p for p in (raw.get("params") or []) if isinstance(p, dict) and p.get("name")]
    out["values"] = [v for v in (raw.get("values") or []) if isinstance(v, dict) and v.get("name")]
    return out


# --------------------------------------------------------------------------------------------- image access
class _ImageCache:
    """Per-library LRU of decoded images: every edit triggers a debounced run, and re-decoding a 5 MP PNG each time
    costs more than the inspection. Keys include (mtime, bytes) so a replaced file reloads; callers get copies so a
    misbehaving tool cannot alter a cached frame."""

    def __init__(self, budget_bytes: int = 192 * 1024 * 1024) -> None:
        self._lock = threading.Lock()
        self._per_library: weakref.WeakKeyDictionary[Any, OrderedDict[tuple, np.ndarray]] = \
            weakref.WeakKeyDictionary()
        self._budget = budget_bytes

    def load(self, library: Any, image_id: str) -> np.ndarray:
        meta = library.get(image_id)
        meta = meta if isinstance(meta, dict) else {}
        key = (image_id, meta.get("mtime"), meta.get("bytes"))
        with self._lock:
            try:
                items = self._per_library.setdefault(library, OrderedDict())
            except TypeError:          # library object cannot be weak-referenced: no caching
                items = None
            if items is not None and key in items:
                items.move_to_end(key)
                return items[key].copy()
        img = library.load(image_id)
        if not isinstance(img, np.ndarray) or img.size == 0:
            raise ServiceError("image-unreadable", f"Image {image_id} has no pixels.", "Pick another image.")
        if items is not None:
            with self._lock:
                items[key] = img
                while len(items) > 1 and sum(a.nbytes for a in items.values()) > self._budget:
                    items.popitem(last=False)
        return img.copy()


_IMAGES = _ImageCache()


def _load_image(ctx: AppContext, image_id: Any) -> np.ndarray:
    if not isinstance(image_id, str) or not image_id.strip():
        raise ServiceError("bad-image", "Image id must be a non-empty string.", "Pick an image in the library.")
    try:
        return _IMAGES.load(ctx.library, image_id.strip())
    except ServiceError:
        raise
    except (KeyError, LookupError, OSError, ValueError) as exc:
        raise ServiceError("image-missing", f"Image {image_id} could not be loaded ({exc}).",
                           "Pick another image or re-import it into the library.") from exc


def _samples(raw: Any, default_role: str, label: str) -> list[dict[str, str]]:
    """Normalise a list of image ids or {role: image id} maps (multi-camera samples) into role maps."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ServiceError("bad-request", f"'{label}' must be a list of image ids.")
    out: list[dict[str, str]] = []
    for item in raw:
        if isinstance(item, str) and item.strip():
            sample = {default_role: item.strip()}
        elif isinstance(item, dict) and item and all(
                isinstance(k, str) and isinstance(v, str) and v.strip() for k, v in item.items()):
            sample = {k: v.strip() for k, v in item.items()}
        else:
            raise ServiceError("bad-request", f"Invalid image entry in '{label}': {item!r}.")
        if sample not in out:
            out.append(sample)
    return out


def _load_sample(ctx: AppContext, sample: dict[str, str]) -> dict[str, np.ndarray]:
    return {role: _load_image(ctx, image_id) for role, image_id in sample.items()}


def _public_meta(meta: Any) -> Any:
    """Library metadata without server file-system paths (the browser fetches pixels through image URLs)."""
    return {k: v for k, v in meta.items() if k != "path"} if isinstance(meta, dict) else meta


# --------------------------------------------------------------------------------------------- programs
def parse_program(raw: Any) -> Program:
    if not isinstance(raw, dict):
        raise ServiceError("invalid-program", "The request does not contain a program.", "Reload the studio.")
    try:
        return Program.model_validate(raw)
    except ValidationError as exc:
        parts = [".".join(str(p) for p in e.get("loc", ())) + ": " + str(e.get("msg", "invalid"))
                 for e in exc.errors()[:4]]
        raise ServiceError("invalid-program", "Program is not valid - " + "; ".join(parts),
                           "Correct the field named above and try again.") from exc


def regression_sets(program: Program) -> dict[str, list[Any]]:
    """The program's regression image sets: resources["regression"] = {"ok": [...], "ng": [...]}."""
    reg = program.resources.get("regression")
    if not isinstance(reg, dict):
        return {"ok": [], "ng": []}
    return {k: list(reg[k]) if isinstance(reg.get(k), list) else [] for k in ("ok", "ng")}


def _dups(items: list[Any]) -> list[Any]:
    seen: set[Any] = set()
    out: list[Any] = []
    for x in items:
        if x in seen and x not in out:
            out.append(x)
        seen.add(x)
    return out


def program_problems(program: Program) -> tuple[list[str], list[str]]:
    """(errors, warnings). Errors (duplicate ids, fixture cycles, lo > hi...) make a draft ambiguous - it could not
    be diffed or run deterministically - so they block saving; warnings do not."""
    errors: list[str] = []
    warnings: list[str] = []
    if program.number < 1:
        errors.append("Program number must be 1 or higher.")
    if not program.name.strip():
        errors.append("Program name is empty.")
    if program.max_cycle_ms <= 0:
        errors.append("Max cycle time must be positive.")
    roles = [c.role for c in program.cameras]
    if not roles:
        errors.append("The program needs at least one camera role.")
    errors += [f"Camera role '{r}' is defined more than once." for r in _dups(roles)]
    errors += [f"Camera role '{c.role}': nominal mm/px must be positive." for c in program.cameras
               if c.nominal_mm_per_px is not None and c.nominal_mm_per_px <= 0]
    by_id = {t.id: t for t in program.tools}
    errors += [f"Tool id '{t}' is used more than once." for t in _dups([t.id for t in program.tools])]
    cams = {c.role: c for c in program.cameras}
    for cam in program.cameras:             # aimed follow-up shots (runtime/aim.py)
        aim = cam.aim
        if aim is None:
            continue
        where = f"Camera role '{cam.role}' (aimed shot)"
        src = cams.get(aim.camera_role)
        if src is None:
            errors.append(f"{where}: overview role '{aim.camera_role}' is not a camera role of this program.")
        elif src.aim is not None:
            errors.append(f"{where}: overview role '{aim.camera_role}' is itself an aimed shot.")
        else:
            missing = [k for k in ("Pan", "Tilt", "Zoom") if k not in src.features]
            if missing:
                errors.append(f"{where}: overview role '{aim.camera_role}' must store {', '.join(missing)}: the "
                              "position the camera returns to.")
        target = by_id.get(aim.target_tool)
        if target is None:
            errors.append(f"{where}: aim target tool '{aim.target_tool}' does not exist.")
        elif target.camera_role != aim.camera_role:
            errors.append(f"{where}: aim target tool '{aim.target_tool}' is not on role '{aim.camera_role}'.")
        if program.max_cycle_ms < aim.max_settle_ms + 2000:
            warnings.append(f"{where}: max cycle time {program.max_cycle_ms:.0f} ms leaves little room for the "
                            f"camera move (up to {aim.max_settle_ms} ms) and the focus bracket.")
    for tool in program.tools:
        label = tool.id or "(no id)"
        if not tool.id.strip():
            errors.append("A tool has an empty id.")
        elif len(tool.id) > MAX_TOOL_ID_LEN:
            errors.append(f"Tool id '{tool.id[:20]}...' is longer than {MAX_TOOL_ID_LEN} characters.")
        if tool.fixture is not None:
            if tool.fixture == tool.id:
                errors.append(f"Tool '{label}' cannot use itself as its fixture.")
            elif tool.fixture not in by_id:
                warnings.append(f"Tool '{label}' follows fixture '{tool.fixture}', which does not exist; "
                                "it will not be executed.")
        if roles and tool.camera_role not in roles:
            warnings.append(f"Tool '{label}' uses camera role '{tool.camera_role}', which the program does not define.")
        errors += [f"Tool '{label}' value '{n}': low limit {lim.lo} is above high limit {lim.hi}."
                   for n, lim in tool.limits.items() if lim.lo is not None and lim.hi is not None and lim.lo > lim.hi]
        codes = [r.code for r in tool.reasons]
        errors += [f"Tool '{label}': reason code {c} is outside 1..99." for c in codes if not 1 <= c <= 99]
        errors += [f"Tool '{label}': reason code {c} is used more than once." for c in _dups(codes)]
    for tool in program.tools:            # fixture cycles longer than one hop
        chain = [tool.id]
        cur = tool.fixture
        while cur is not None and cur in by_id and cur != tool.id and cur not in chain:
            chain.append(cur)
            cur = by_id[cur].fixture
        if cur == tool.id and len(chain) > 1:
            errors.append("Fixture chain " + " -> ".join(chain + [tool.id]) + " is circular.")
    errors += [f"Challenge part '{p}' is listed more than once." for p in _dups([c.id for c in program.challenge_parts])]
    warnings += [f"Challenge part '{part.id}' expects a result from unknown tool '{tid}'."
                 for part in program.challenge_parts for tid in part.expected_checks if tid not in by_id]
    warnings.extend(config_errors(program).values())
    reg = regression_sets(program)
    overlap = {json.dumps(s, sort_keys=True) for s in reg["ok"]} & {json.dumps(s, sort_keys=True) for s in reg["ng"]}
    if overlap:
        warnings.append(f"{len(overlap)} image(s) are in both the OK and the NG regression set.")
    return list(dict.fromkeys(errors)), list(dict.fromkeys(warnings))


def merge_resources(base: dict[str, Any], update: dict[str, Any]) -> dict[str, Any]:
    """Deep-merge taught resources (inputs not mutated). Teach results sit per tool inside shared catalogues
    ({"templates": {"locator": ...}}), so a shallow update would drop every other tool's entries."""
    out = copy.deepcopy(base)
    for key, value in update.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = merge_resources(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _same_person(a: str | None, b: str | None) -> bool:
    return bool(a and b and a.strip() and a.strip().casefold() == b.strip().casefold())


def _revisions(ctx: AppContext, number: int) -> list[Program]:
    try:
        return list(ctx.programs.revisions(number))
    except (KeyError, LookupError):
        return []
    except ServiceError as exc:
        if exc.code in _MISSING_CODES:
            return []
        raise


def _stored_or_none(ctx: AppContext, number: int, revision: int) -> Program | None:
    try:
        return ctx.programs.get(number, revision)
    except (KeyError, LookupError):
        return None
    except ServiceError as exc:
        if exc.code in _MISSING_CODES:
            return None
        raise


def _load_program(ctx: AppContext, number: int, revision: int | None) -> Program:
    """Studio default is the LATEST revision (the draft in progress), not the active one ProgramService.get returns."""
    if revision is None:
        revs = _revisions(ctx, number)
        if not revs:
            raise ServiceError("not-found", f"Program No.{number:03d} does not exist.",
                               "Open the Programs page or create a new program.")
        return max(revs, key=lambda p: p.revision)
    found = _stored_or_none(ctx, number, revision)
    if found is None:
        raise ServiceError("not-found", f"Program No.{number:03d} revision {revision} does not exist.",
                           "Pick an existing revision in the revision selector.")
    return found


def _next_number(ctx: AppContext) -> int:
    try:
        return max((p.number for p in ctx.programs.list()), default=0) + 1
    except ServiceError:
        return 1


def _gate(ok: bool, why: str) -> dict[str, Any]:
    return {"ok": ok, "why": "" if ok else why}


def permissions(user: dict[str, str], program: Program | None) -> dict[str, dict[str, Any]]:
    """What the current user may do with this revision, with the reason when not (shown as button tooltips)."""
    role, name = user["role"], user["name"]
    editor = role == "admin" or role in EDIT_ROLES
    approver = role == "admin" or role in APPROVE_ROLES
    state = program.state if program else "draft"
    rev = program.revision if program else 1
    perms = {
        "edit": _gate(editor, "Editing programs needs the engineer role (top-right user menu)."),
        "teach": _gate(editor, "Teaching needs the engineer role."),
    }
    perms["save"] = perms["edit"]
    perms["verify"] = (_gate(False, "Verification needs the engineer role.") if not editor else
                       _gate(state in ("draft", "verified"),
                             f"Revision {rev} is {state}; only draft or verified revisions are verified."))
    if not approver:
        perms["approve"] = _gate(False, "Approval needs the quality role.")
    elif program is not None and _same_person(program.author, name):
        perms["approve"] = _gate(False, f"You ({name}) are the author of revision {rev}; a different person must "
                                         "approve it (IATF 16949 separation of duties).")
    elif state == "draft":
        perms["approve"] = _gate(False, "Run Verify first: approval needs a passing regression.")
    else:
        perms["approve"] = _gate(state == "verified", f"Revision {rev} is already {state}.")
    perms["activate"] = (_gate(False, "Activation needs the engineer role.") if not editor else
                         _gate(state == "approved", f"Revision {rev} is {state}; only an approved revision "
                                                    "can be activated."))
    return perms


def program_payload(ctx: AppContext, user: dict[str, str], program: Program) -> dict[str, Any]:
    sig = program.plc_signature()
    revisions = sorted(_revisions(ctx, program.number) or [program], key=lambda p: p.revision)
    errors, warnings = program_problems(program)
    return {
        "program": program.model_dump(mode="json"),
        "sha256": program.content_sha256(),
        "signature": sig,
        "signature_text": format_signature(sig),
        "revisions": [{"revision": p.revision, "state": p.state, "author": p.author, "approved_by": p.approved_by,
                       "approved_at": p.approved_at, "revision_note": p.revision_note,
                       "signature_text": format_signature(p.plc_signature())} for p in revisions],
        "permissions": permissions(user, program),
        "problems": {"errors": errors, "warnings": warnings},
    }


# --------------------------------------------------------------------------------------------- run results
def px_per_mm_for(program: Program) -> dict[str, float]:
    """Per-role px/mm exactly as the engine contract defaults (1 / nominal mm/px, else 1.0); passed explicitly so
    the browser's ROI px <-> mm conversion uses the same scale as the run."""
    out: dict[str, float] = {}
    for cam in program.cameras:
        mm = cam.nominal_mm_per_px
        out[cam.role] = 1.0 / mm if mm is not None and mm > 0 else 1.0
    for tool in program.tools:
        out.setdefault(tool.camera_role, 1.0)
    return out


def margin(value: float, lo: float | None, hi: float | None) -> tuple[float | None, float | None]:
    """(margin, normalised margin) of a value against limits; negative when outside.

    Two-sided: distance to the nearer limit over the half band (1 = centred, 0 = on the limit).
    One-sided: distance to the limit over |limit| (or 1 when the limit is 0), so "near" is relative to size.
    """
    if lo is not None and hi is not None:
        m = min(value - lo, hi - value)
        half = (hi - lo) / 2.0
        return m, (m / half if half > 0 else (0.0 if m >= 0 else -1.0))
    if lo is not None:
        return value - lo, (value - lo) / (abs(lo) or 1.0)
    if hi is not None:
        return hi - value, (hi - value) / (abs(hi) or 1.0)
    return None, None


def judge_checks(spec: ToolSpec | None, result: Any) -> list[dict[str, Any]]:
    """Per judged value: limits, margin and display state (ok/near/ng/nv). Display only - the engine's tool status
    stays authoritative; this explains it (controller-style value-vs-limit bars)."""
    if spec is None:
        return []
    try:
        valid = value_is_valid(ToolStatus(int(result.status)))
    except ValueError:
        valid = False
    values = result.values if isinstance(result.values, dict) else {}
    checks = []
    for name, lim in spec.limits.items():
        raw = values.get(name)
        num = _finite(raw)
        entry: dict[str, Any] = {"name": name, "value": num if num is not None else to_jsonable(raw),
                                 "lo": lim.lo, "hi": lim.hi, "unit": lim.unit}
        if not valid or num is None:
            entry.update(ok=None, margin=None, margin_frac=None, state="nv")
        else:
            ok = lim.check(num)
            m, frac = margin(num, lim.lo, lim.hi)
            state = "ng" if not ok else ("near" if frac is not None and frac < NEAR_FRACTION else "ok")
            entry.update(ok=ok, margin=m, margin_frac=frac, state=state)
        checks.append(entry)
    return checks


def execution_payload(program: Program, execution: Any, ppm: dict[str, float], wall_ms: float) -> dict[str, Any]:
    if not hasattr(execution, "total") or not hasattr(execution, "tools"):
        raise ServiceError("run-failed", "The engine returned no execution result.", "Report this engine defect.")
    specs = {t.id: t for t in program.tools}
    tools = []
    poses: dict[str, Any] = {k: v.to_dict() for k, v in (getattr(execution, "poses", None) or {}).items()
                             if isinstance(v, Pose2D)}
    for res in execution.tools:
        d = res.to_dict()
        spec = specs.get(res.tool_id)
        d["name"] = (spec.name or spec.id) if spec else res.tool_id
        d["type"] = spec.type if spec else ""
        d["checks"] = judge_checks(spec, res)
        if isinstance(res.pose, Pose2D):
            poses.setdefault(res.tool_id, res.pose.to_dict())
        tools.append(d)
    total = TotalStatus(int(execution.total))
    timings = dict(getattr(execution, "timings_ms", None) or {})
    first_fail = getattr(execution, "first_fail", None)
    return {
        "total": int(total), "total_name": total.name, "first_fail": first_fail,
        "first_fail_name": (specs[first_fail].name or first_fail) if first_fail in specs else first_fail,
        "reason_code": getattr(execution, "reason_code", None), "tools": tools, "poses": poses,
        "px_per_mm": ppm, "values": dict(getattr(execution, "values", None) or {}), "timings_ms": timings,
        "cycle_ms": timings.get("total", wall_ms), "wall_ms": wall_ms, "max_cycle_ms": program.max_cycle_ms,
    }


def _execute(engine: Any, program: Program, frames: dict[str, np.ndarray],
             ppm: dict[str, float]) -> tuple[Any, float]:
    with _engine_slot():
        t0 = time.perf_counter()
        execution = _call_engine("run-failed", "run the program",
                                 lambda: engine.execute(program, frames, px_per_mm=ppm))
        return execution, (time.perf_counter() - t0) * 1000.0


# --------------------------------------------------------------------------------------------- diff
def _brief(value: Any) -> Any:
    """Keep diff rows readable: long strings and big structures (templates, catalogues) are summarised."""
    if isinstance(value, str) and len(value) > 160:
        return value[:80] + f"... ({len(value)} chars)"
    if isinstance(value, (dict, list)):
        text = json.dumps(value, sort_keys=True, default=str)
        if len(text) > 400:
            return f"<{'object' if isinstance(value, dict) else 'list'} with {len(value)} entries, {len(text)} chars>"
    return value


def _list_key(a: list[Any], b: list[Any]) -> str | None:
    items = a + b
    for key in ("id", "role"):
        if items and all(isinstance(x, dict) and isinstance(x.get(key), (str, int)) for x in items):
            if len({x[key] for x in a}) == len(a) and len({x[key] for x in b}) == len(b):
                return key
    return None


def structural_diff(a: Any, b: Any, path: str = "", out: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Field-level differences between two program dumps. Lists of tools / cameras / challenge parts are matched
    by id (or role) so a reorder reads as "reordered" instead of every field changing."""
    out = [] if out is None else out
    if len(out) >= DIFF_LIMIT:
        return out

    def row(p: str, change: str, va: Any, vb: Any) -> None:
        out.append({"path": p, "change": change, "a": _brief(va), "b": _brief(vb)})

    if isinstance(a, dict) and isinstance(b, dict):
        for key in sorted(set(a) | set(b), key=str):
            p = f"{path}.{key}" if path else str(key)
            if key not in a:
                row(p, "added", None, b[key])
            elif key not in b:
                row(p, "removed", a[key], None)
            else:
                structural_diff(a[key], b[key], p, out)
        return out
    key = _list_key(a, b) if isinstance(a, list) and isinstance(b, list) else None
    if key is None:
        if a != b:
            row(path, "changed", a, b)
        return out
    am = {x[key]: x for x in a}
    bm = {x[key]: x for x in b}
    for k in [x[key] for x in a] + [x[key] for x in b if x[key] not in am]:
        if k not in am:
            row(f"{path}[{k}]", "added", None, bm[k])
        elif k not in bm:
            row(f"{path}[{k}]", "removed", am[k], None)
        else:
            structural_diff(am[k], bm[k], f"{path}[{k}]", out)
    order_a = [x[key] for x in a if x[key] in bm]
    order_b = [x[key] for x in b if x[key] in am]
    if order_a != order_b:
        out.append({"path": path, "change": "reordered", "a": order_a, "b": order_b})
    return out


# --------------------------------------------------------------------------------------------- pages
def _boot(request: Request, *, mode: str, number: int | None, revision: int | None,
          error: dict[str, str] | None = None) -> dict[str, Any]:
    ctx = get_ctx(request)
    user = current_user(request)
    return {"mode": mode, "number": number, "revision": revision, "engine": _engine_flags(ctx), "user": user,
            "next_number": _next_number(ctx), "error": error, "permissions": permissions(user, None),
            "near_fraction": NEAR_FRACTION}


@router.get("/studio", include_in_schema=False)
def studio_home(request: Request) -> RedirectResponse:
    """SETUP: Program Studio of the program on the station, else the program list (bare /studio was a 404)."""
    key = active_program_key(get_ctx(request))
    return RedirectResponse(f"/programs/{key[0]}/studio?rev={key[1]}" if key else "/programs", status_code=303)


@router.get("/programs/new/studio", response_class=HTMLResponse)
def studio_new_page(request: Request):
    boot = _boot(request, mode="new", number=None, revision=None)
    return render(request, "studio.html", page="programs", boot=boot, studio_title="New program")


@router.get("/programs/{number:int}/studio", response_class=HTMLResponse)
def studio_page(request: Request, number: int, rev: int | None = None):
    ctx = get_ctx(request)
    error = None
    revision = rev
    try:
        revision = _load_program(ctx, number, rev).revision
    except ServiceError as exc:
        error = exc.to_dict()
    boot = _boot(request, mode="edit", number=number, revision=revision, error=error)
    resp = render(request, "studio.html", page="programs", boot=boot, studio_title=f"No.{number:03d}")
    if error:
        resp.status_code = 404 if error["error"] == "not-found" else 409   # (TIDYA: page title No.012, QA1 #18)
    return resp


# --------------------------------------------------------------------------------------------- JSON API
@router.get("/api/studio/tool-types")
def studio_tool_types(request: Request) -> JSONResponse:
    ctx = get_ctx(request)
    flags = _engine_flags(ctx)
    if not flags["types"]:
        return _json({"engine": flags, "types": [],
                      "message": "No inspection engine is loaded; existing tools can be edited but not run."})
    raw = _call_engine("tool-types-failed", "list its tool types", ctx.engine.tool_types)
    types = [t for t in (normalise_tool_type(x) for x in (raw or [])) if t is not None]
    return _json({"engine": flags, "types": types})


SOURCE_COLLECTION = "inspect-captures"


def source_capture_id(ctx: AppContext, program: Program) -> str | None:
    """The Inspect capture a program was made from (QA2 #4, lane CAM2): resources["source_capture"] (the contract for
    the Inspect page and the 'Build a full program' wizard), else the capture named in the draft's notes ("Made from the
    part map of capture <id>"), else the newest capture that links back to this program number."""
    import re

    from ...inspect import get_captures
    try:
        store = get_captures(ctx)
    except Exception:  # noqa: BLE001 - no capture store on this station
        return None
    res = program.resources if isinstance(program.resources, dict) else {}
    cands: list[str] = []
    if isinstance(res.get("source_capture"), str):
        cands.append(res["source_capture"])
    hit = re.search(r"part map of capture ([A-Za-z0-9_.-]+)", program.notes or "")
    if hit:
        cands.append(hit.group(1))
    for cid in cands:
        try:
            if cid and store.exists(cid):
                return cid
        except Exception:  # noqa: BLE001 - a malformed id
            continue
    try:
        for meta in store.list(limit=200):
            link = (meta.get("extra") or {}).get("program") or {}
            if int(link.get("number") or -1) == int(program.number) and meta.get("id"):
                return str(meta["id"])
    except Exception:  # noqa: BLE001
        log.debug("capture lookup for program %s failed", program.number, exc_info=True)
    return None


def source_image_id(ctx: AppContext, program: Program, user: str = "", *, copy: bool = False,
                    cid: str | None = None) -> str | None:
    """Library id of the program's source picture in the 'inspect-captures' collection (studio runs, teaching and the
    regression sets work on library images), found again by its capture id. Reading never copies (QA3-B #9: opening
    a program in Studio copied its picture silently): the copy is made only with copy=True - when the program is made
    from a capture, or when someone who may edit opens it in Studio (POST .../source-image) - and is then labelled in the library and recorded in the audit trail as studio.source_copied."""
    cid = cid or source_capture_id(ctx, program)
    lib = getattr(ctx, "library", None)
    if not cid or lib is None:
        return None
    try:
        # QA4 (QA4-C M1): list only a collection that exists - a real library refuses an unknown one, and that refusal
        # ended here before the collection was ever made: every Studio open of a wizard / Inspect draft said
        # "source-copy-failed" on a real station
        known = {c.get("id") for c in lib.collections()}
        if SOURCE_COLLECTION in known:
            for meta in lib.list(SOURCE_COLLECTION, limit=1000):
                if cid in str(meta.get("filename") or meta.get("id") or ""):
                    return str(meta["id"])
        if not copy:
            return None
        import cv2

        from ...inspect import get_captures
        ok, buf = cv2.imencode(".png", np.asarray(get_captures(ctx).image(cid)))
        if not ok:
            return None
        ensure = getattr(lib, "ensure_collection", None)
        if callable(ensure) and SOURCE_COLLECTION not in known:
            ensure(SOURCE_COLLECTION, "Inspect captures", "upload", "Pictures programs were made from on the Inspect page")
        who = user or "studio"
        added = lib.add(buf.tobytes(), f"{cid}.png", SOURCE_COLLECTION, user=who)
        note = (f"Copy of Inspect picture {cid}, the picture program No.{int(program.number):03d} was made from "
                f"(copied for Studio by {who})")
        write_meta = getattr(lib, "write_meta", None)
        if callable(write_meta):
            write_meta(SOURCE_COLLECTION, {f"{cid}.png": {"source": "inspect-capture", "capture_id": cid,
                                                          "program": int(program.number), "note": note}})
        audit = getattr(ctx, "audit", None)
        if audit is not None:
            audit.log("studio.source_copied", who, {"program": int(program.number), "capture": cid,
                                                    "image": added["id"], "collection": SOURCE_COLLECTION,
                                                    "note": note})
        return str(added["id"])
    except Exception:  # noqa: BLE001 - the studio still opens, on its usual first picture
        log.warning("source picture %s of program %s not available", cid, program.number, exc_info=True)
        return None


@router.get("/api/studio/programs/{number}")
def studio_get_program(request: Request, number: int, rev: int | None = None) -> JSONResponse:
    ctx = get_ctx(request)
    user = current_user(request)
    prog = _load_program(ctx, number, rev)
    payload = program_payload(ctx, user, prog)
    cid = source_capture_id(ctx, prog)
    payload["source_capture_id"] = cid
    payload["source_image_id"] = source_image_id(ctx, prog, cid=cid) if cid else None    # never copies on a read
    return _json(payload)


@router.post("/api/studio/programs/{number}/source-image")
def studio_copy_source_image(request: Request, number: int, rev: int | None = None) -> JSONResponse:
    """Copy the program's Inspect capture into the library (labelled, audited) so Studio can open on it."""
    user = require_role(request, *EDIT_ROLES)
    ctx = get_ctx(request)
    prog = _load_program(ctx, number, rev)
    cid = source_capture_id(ctx, prog)
    if not cid:
        raise ServiceError("no-source-picture", f"Program No.{number:03d} was not made from an Inspect picture.",
                           "Open a library picture in Studio instead.")
    before = source_image_id(ctx, prog, cid=cid)
    image = before or source_image_id(ctx, prog, user["name"], copy=True, cid=cid)
    if not image:
        raise ServiceError("source-copy-failed", f"The source picture {cid} could not be copied to the library.",
                           "Open a library picture in Studio instead; see Health > Last errors.")
    return _json({"source_image_id": image, "source_capture_id": cid, "copied": before is None})


@router.post("/api/studio/programs")
def studio_save(request: Request, body: dict[str, Any] = Body(...)) -> JSONResponse:
    """Save a draft. Approval metadata is never taken from the browser: it is copied from the stored revision
    (or reset for a new program), so a client cannot smuggle state="approved" past the service."""
    user = require_role(request, *EDIT_ROLES)
    ctx = get_ctx(request)
    program = parse_program(body.get("program"))
    errors, _ = program_problems(program)
    if errors:
        raise ServiceError("invalid-program", "Cannot save: " + " ".join(errors[:3]),
                           "Fix the listed problems; the draft is still open in the studio.")
    if body.get("create"):
        if _revisions(ctx, program.number):
            raise ServiceError("number-in-use", f"Program number {program.number} already exists.",
                               "Choose a free program number in Program settings.")
        program = program.model_copy(update={"revision": 1, "state": "draft", "approved_by": None,
                                             "approved_at": None, "author": user["name"]})
    else:
        stored = _stored_or_none(ctx, program.number, program.revision)
        if stored is None:
            raise ServiceError("not-found", f"Program No.{program.number:03d} revision {program.revision} does not exist.",
                               "Use New program to create a program.")
        base = body.get("base_sha256")
        if stored.state == "draft" and isinstance(base, str) and base and stored.content_sha256() != base:
            raise ServiceError("stale", f"Revision {stored.revision} was changed by someone else since you opened it.",
                               "Reload the studio to see their changes (note your edits first).")
        if stored.state != "draft":
            newer = [p for p in _revisions(ctx, program.number) if p.revision > stored.revision and p.state == "draft"]
            if newer:
                raise ServiceError("draft-exists", f"Revision {newer[0].revision} is already an open draft of "
                                                   f"program No.{program.number:03d}.",
                                   "Open that draft (revision selector) instead of editing an older revision.")
        program = program.model_copy(update={k: getattr(stored, k)
                                             for k in ("state", "author", "approved_by", "approved_at")})
    saved = ctx.programs.save_draft(program, user["name"])
    return _json(program_payload(ctx, user, saved))


@router.post("/api/studio/run")
def studio_run(request: Request, body: dict[str, Any] = Body(...)) -> JSONResponse:
    """Instant feedback while editing: run the unsaved program on library images. Stores nothing."""
    ctx = get_ctx(request)
    engine = _require_engine(ctx, "execute")
    program = parse_program(body.get("program"))
    images = body.get("images")
    if not isinstance(images, dict) or not images:
        raise ServiceError("no-image", "Pick an image first.", "Click a thumbnail in the image library (left).")
    frames: dict[str, np.ndarray] = {}
    meta: dict[str, Any] = {}
    for role, image_id in images.items():
        img = _load_image(ctx, image_id)
        frames[str(role)] = img
        meta[str(role)] = {"id": image_id, "width": int(img.shape[1]), "height": int(img.shape[0]),
                           "channels": 1 if img.ndim == 2 else int(img.shape[2])}
    ppm = px_per_mm_for(program)
    execution, wall_ms = _execute(engine, program, frames, ppm)
    payload = execution_payload(program, execution, ppm, wall_ms)
    errors, warnings = program_problems(program)
    payload["images"] = meta
    payload["problems"] = {"errors": errors, "warnings": warnings}
    return _json(payload)


def _coerce_spec(raw: Any, original: ToolSpec) -> ToolSpec:
    try:
        spec = raw if isinstance(raw, ToolSpec) else ToolSpec.model_validate(to_jsonable(raw))
    except ValidationError as exc:
        raise ServiceError("teach-failed", f"The engine returned an invalid tool spec: {exc.errors()[:1]}",
                           "Report this engine defect.") from exc
    if spec.id != original.id or spec.type != original.type:
        raise ServiceError("teach-failed", "The engine changed the tool id or type while teaching.",
                           "Report this engine defect; nothing was changed.")
    return spec


@router.post("/api/studio/teach")
def studio_teach(request: Request, body: dict[str, Any] = Body(...)) -> JSONResponse:
    """Auto-teach one tool from OK (and optional NG) images. Returns the taught spec, the merged resources, the
    engine's report and the updated program; the browser applies it as an unsaved edit."""
    user = require_role(request, *EDIT_ROLES)
    ctx = get_ctx(request)
    engine = _require_engine(ctx, "teach_tool")
    program = parse_program(body.get("program"))
    tool_id = str(body.get("tool_id") or "")
    spec = program.tool(tool_id)
    if spec is None:
        raise ServiceError("unknown-tool", f"Tool '{tool_id}' is not in the program.", "Select a tool and try again.")
    ok = _samples(body.get("ok"), spec.camera_role, "ok")
    ng = _samples(body.get("ng"), spec.camera_role, "ng")
    if not ok:
        raise ServiceError("no-ok-images", "Teach needs at least one OK image.",
                           "Mark known-good images OK in the image library, then teach again.")
    if len(ok) + len(ng) > MAX_TEACH_IMAGES:
        raise ServiceError("too-many-images", f"Teach accepts at most {MAX_TEACH_IMAGES} images.",
                           "Deselect some images.")
    ok_frames = [_load_sample(ctx, s) for s in ok]
    ng_frames = [_load_sample(ctx, s) for s in ng]
    with _engine_slot():
        outcome = _call_engine("teach-failed", "teach the tool",
                               lambda: engine.teach_tool(program, tool_id, ok_frames, ng_frames or None))
    new_spec = _coerce_spec(getattr(outcome, "spec", None), spec)
    taught_resources = to_jsonable(getattr(outcome, "resources", None) or {})
    if not isinstance(taught_resources, dict):
        raise ServiceError("teach-failed", "The engine returned resources that are not a mapping.",
                           "Report this engine defect.")
    resources = merge_resources(program.resources, taught_resources)
    taught = dict(resources["taught"]) if isinstance(resources.get("taught"), dict) else {}
    taught[tool_id] = {"by": user["name"], "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                       "ok": ok, "ng": ng}
    resources["taught"] = taught
    data = program.model_dump(mode="json")
    data["tools"] = [new_spec.model_dump(mode="json") if t.id == tool_id else t.model_dump(mode="json")
                     for t in program.tools]
    data["resources"] = resources
    updated = parse_program(data)
    return _json({"tool_id": tool_id, "spec": new_spec.model_dump(mode="json"),
                  "previous": spec.model_dump(mode="json"), "resources": updated.resources,
                  "resource_keys": sorted(taught_resources), "report": to_jsonable(getattr(outcome, "report", {})),
                  "program": updated.model_dump(mode="json")})


# --------------------------------------------------------------------------------------------- lane FLASH
OUTLINE_MAX_RESULTS = 60
OUTLINE_SCAN = 500
OUTLINE_CAD_GROSS = 10.0     # a new outline check's drawing values: worst good + 10 points (wrong part, big errors)


def _outline_results(ctx: AppContext, prog: Program, ids: list[int] | None, limit: int) -> list[Any]:
    """Good (OK, not test-challenge) results of exactly this program revision, newest first, or the given ids."""
    if ids:
        out = []
        for rid in dict.fromkeys(int(i) for i in ids):
            try:
                r = ctx.station.result(rid)
            except (KeyError, LookupError) as exc:
                raise ServiceError("not-found", f"Result #{rid} does not exist (or was archived).",
                                   "Pick results that are still stored.") from exc
            if int(r.program_number) != prog.number or int(r.program_revision) != prog.revision:
                raise ServiceError("wrong-result", f"Result #{rid} is not of No.{prog.number:03d} rev {prog.revision}.",
                                   "Pick good results of this program revision only.")
            if TotalStatus(int(r.total)) != TotalStatus.OK:
                raise ServiceError("not-good", f"Result #{rid} is not OK.", "Teach the outline from good parts only.")
            out.append(r)
        return out[:limit]
    filters = {"program": prog.number, "program_number": prog.number, "revision": prog.revision, "challenge": False}
    rows = ctx.station.results(limit=OUTLINE_SCAN, offset=0, filters=filters)
    return [r for r in rows if int(r.program_revision) == prog.revision
            and TotalStatus(int(r.total)) == TotalStatus.OK][:limit]


def _outline_tool(prog: Program, tool_id: str, add: bool) -> tuple[Program, ToolSpec, bool]:
    """The outline check to teach; with add=True a new one (fixtured on the first locate.cad tool) when there is
    none (e.g. the builder left it out because the position was not unique)."""
    if tool_id:
        spec = prog.tool(tool_id)
        if spec is None or spec.type != "inspect.silhouette":
            raise ServiceError("unknown-tool", f"'{tool_id}' is not an outline check of this program.",
                               "Pick the program's outline check (inspect.silhouette).")
        return prog, spec, False
    found = [t for t in prog.tools if t.type == "inspect.silhouette"]
    if found:
        return prog, found[0], False
    loc = next((t for t in prog.tools if t.type == "locate.cad"), None)
    if not add or loc is None:
        raise ServiceError("no-outline-check", f"No.{prog.number:03d} has no outline check"
                           + ("" if loc is not None else " and no CAD locator") + ".",
                           "Add an outline check (inspect.silhouette) fixtured on the CAD locator first.")
    used = {t.id for t in prog.tools}
    new_id = next(i for i in ("outline", "outline_2", "outline_3", "outline_good") if i not in used)
    spec = ToolSpec.model_validate({"id": new_id, "type": "inspect.silhouette", "camera_role": loc.camera_role,
                                    "name": "Outline vs good part (flash / short shot)", "fixture": loc.id,
                                    "roi": {"shape": "rect", "cx": 0, "cy": 0, "w": 10, "h": 10},
                                    "params": {"cad_tool": loc.id}})
    data = prog.model_dump(mode="json")
    tools = data["tools"]
    at = next(i for i, t in enumerate(tools) if t["id"] == loc.id) + 1
    tools.insert(at, spec.model_dump(mode="json"))
    return parse_program(data), spec, True


@router.post("/api/studio/programs/{number}/teach-outline")
def studio_teach_outline(request: Request, number: int, body: dict[str, Any] = Body(default={})) -> JSONResponse:
    """Teach outline from good pictures (lane FLASH, engineer+, audited): the outline check learns the part's own
    outline from the program's good results (or the given result ids) and judges flash / short shots against it.
    Saved in place on a draft (an approved revision gets a new draft revision). With no outline check yet, one is
    added (add_tool, default on); its drawing limits are then set wide (worst good + 10 points)."""
    user = require_role(request, *EDIT_ROLES)
    ctx = get_ctx(request)
    _require_engine(ctx, "teach_tool")                 # the engine must be loaded; teach_good_outline is its function
    rev = body.get("revision")
    prog = _load_program(ctx, int(number), int(rev) if rev is not None else None)
    base = body.get("base_sha256")
    if prog.state == "draft" and isinstance(base, str) and base and prog.content_sha256() != base:
        raise ServiceError("stale", f"Revision {prog.revision} was changed since you opened it.",
                           "Reload the studio, then teach the outline again.")
    if prog.state != "draft":
        newer = [p for p in _revisions(ctx, prog.number) if p.revision > prog.revision and p.state == "draft"]
        if newer:
            raise ServiceError("draft-exists", f"Revision {newer[0].revision} is already an open draft of "
                                               f"program No.{prog.number:03d}.", "Teach the outline on that draft.")
    limit = max(1, min(int(body.get("limit") or 40), OUTLINE_MAX_RESULTS))
    ids = body.get("result_ids") or None
    rows = _outline_results(ctx, prog, [int(i) for i in ids] if ids else None, limit)
    if len(rows) < 2:
        raise ServiceError("too-few-good", f"Only {len(rows)} good result(s) of No.{prog.number:03d} rev "
                           f"{prog.revision} are stored.", "Run a few good parts (Test is fine), then teach again.")
    work, spec, added = _outline_tool(prog, str(body.get("tool_id") or ""), bool(body.get("add_tool", True)))
    roles = {spec.camera_role} | {t.camera_role for t in work.tools if t.id == spec.fixture}
    from ._imaging import read_image_file
    frames, used, skipped = [], [], []
    for r in rows:
        imgs = {}
        for role in roles:
            path = (r.evidence or {}).get(role)
            img = read_image_file(path) if path else None
            if img is None:
                break
            imgs[role] = img
        if len(imgs) == len(roles):
            frames.append(imgs)
            used.append(int(r.inspection_id))
        else:
            skipped.append(int(r.inspection_id))
    if len(frames) < 2:
        raise ServiceError("no-pictures", "The good results' pictures are no longer stored.",
                           "Run a few good parts again, then teach the outline.")
    from ...engine.teach import teach_good_outline
    with _engine_slot():
        outcome = _call_engine("teach-failed", "teach the outline", lambda: teach_good_outline(work, spec.id, frames))
    new_spec = _coerce_spec(outcome.spec, spec)
    report = to_jsonable(outcome.report)
    if added:
        rows_cad = (report.get("good_outline") or {}).get("cad_values") or []
        cad = dict(new_spec.limits)
        for name in ("missing_pct", "extra_pct", "largest_missing_pct", "largest_extra_pct"):
            worst = max((float(x[name]) for x in rows_cad), default=0.0)
            cad[name] = {"hi": round(min(100.0, worst + OUTLINE_CAD_GROSS), 2), "unit": "%"}
        oov = max((float(x["out_of_view_pct"]) for x in rows_cad), default=0.0)
        cad["out_of_view_pct"] = {"hi": round(max(1.0, oov + 1.0), 2), "unit": "%"}
        new_spec = ToolSpec.model_validate({**new_spec.model_dump(mode="json"), "limits": {
            k: (v.model_dump(mode="json", exclude_none=True) if hasattr(v, "model_dump") else v)
            for k, v in cad.items()}})
    resources = merge_resources(work.resources, to_jsonable(outcome.resources))
    taught = dict(resources["taught"]) if isinstance(resources.get("taught"), dict) else {}
    taught[f"{spec.id}:outline"] = {"by": user["name"], "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                    "results": used}
    resources["taught"] = taught
    data = work.model_dump(mode="json")
    data["tools"] = [new_spec.model_dump(mode="json") if t.id == spec.id else t.model_dump(mode="json")
                     for t in work.tools]
    data["resources"] = resources
    note = f"Outline taught from {len(used)} good results" + (" (outline check added)" if added else "")
    if "revision_note" in data:
        data["revision_note"] = note[:200]
    updated = parse_program(data)
    updated = updated.model_copy(update={k: getattr(prog, k) for k in ("state", "author", "approved_by", "approved_at")})
    saved = ctx.programs.save_draft(updated, user["name"])
    audit = getattr(ctx, "audit", None)
    if audit is not None:
        audit.log("program.outline_taught", user["name"], {
            "number": prog.number, "from_revision": prog.revision, "revision": saved.revision, "tool_id": spec.id,
            "tool_added": added, "results": used, "skipped": skipped,
            "limits": {k: new_spec.limits[k].model_dump(exclude_none=True) for k in ("flash_mm2", "short_mm2")
                       if k in new_spec.limits}})
    payload = program_payload(ctx, user, saved)
    payload["outline"] = {"tool_id": spec.id, "added": added, "results": used, "skipped": skipped,
                          "report": report, "limits": {k: new_spec.limits[k].model_dump(exclude_none=True)
                                                       for k in new_spec.limits}}
    return _json(payload)


def _regression_row(expected: str, sample: dict[str, str], payload: dict[str, Any] | None,
                    error: str | None = None) -> dict[str, Any]:
    row: dict[str, Any] = {"image": sample, "image_id": next(iter(sample.values())), "expected": expected,
                           "total": None, "total_name": "ERROR", "pass": False, "near": False, "first_fail": None,
                           "reason_code": None, "cycle_ms": None, "worst": None, "error": error}
    if payload is None:
        return row
    total = payload["total_name"]
    passed = total == "OK" if expected == "ok" else total == "NG"
    fracs = [(c["margin_frac"], t["tool_id"], c["name"]) for t in payload["tools"] if t.get("gating", True)
             for c in t["checks"] if c.get("margin_frac") is not None]
    worst = min(fracs, default=None)
    if expected == "ok":
        near = passed and worst is not None and worst[0] < NEAR_FRACTION
    else:
        near = passed and worst is not None and -NEAR_FRACTION < worst[0] < 0
    row.update(total=payload["total"], total_name=total, **{"pass": passed}, near=near,
               first_fail=payload["first_fail"], reason_code=payload["reason_code"], cycle_ms=payload["cycle_ms"],
               worst={"margin_frac": worst[0], "tool_id": worst[1], "value": worst[2]} if worst else None)
    return row


@router.post("/api/studio/regression")
def studio_regression(request: Request, body: dict[str, Any] = Body(...)) -> JSONResponse:
    """Run the unsaved program over its OK/NG sets: false rejects, escapes and near-threshold images at a glance.
    Formal verification of a saved revision stays with ProgramService.verify."""
    ctx = get_ctx(request)
    engine = _require_engine(ctx, "execute")
    program = parse_program(body.get("program"))
    reg = regression_sets(program)
    role = program.cameras[0].role if program.cameras else "main"
    sets = {"ok": _samples(reg["ok"], role, "ok"), "ng": _samples(reg["ng"], role, "ng")}
    count = len(sets["ok"]) + len(sets["ng"])
    if count == 0:
        raise ServiceError("no-regression-images", "The regression set is empty.",
                           "Mark images OK or NG in the image library (left pane).")
    if count > MAX_REGRESSION_IMAGES:
        raise ServiceError("too-many-images", f"The studio runs at most {MAX_REGRESSION_IMAGES} regression images.",
                           "Use Verify for the formal run.")
    ppm = px_per_mm_for(program)
    rows = []
    for expected in ("ok", "ng"):
        for sample in sets[expected]:
            try:
                frames = _load_sample(ctx, sample)
                execution, wall_ms = _execute(engine, program, frames, ppm)
                rows.append(_regression_row(expected, sample, execution_payload(program, execution, ppm, wall_ms)))
            except ServiceError as exc:
                if exc.code == "busy":
                    raise
                rows.append(_regression_row(expected, sample, None, exc.message))
    ok_rows = [r for r in rows if r["expected"] == "ok"]
    ng_rows = [r for r in rows if r["expected"] == "ng"]
    summary = {
        "ok_total": len(ok_rows), "ok_pass": sum(r["pass"] for r in ok_rows),
        "ng_total": len(ng_rows), "ng_caught": sum(r["pass"] for r in ng_rows),
        "false_rejects": [r["image_id"] for r in ok_rows if not r["pass"] and not r["error"]],
        "escapes": [r["image_id"] for r in ng_rows if not r["pass"] and not r["error"]],
        "errors": [r["image_id"] for r in rows if r["error"]],
        "near": [r["image_id"] for r in rows if r["near"]],
        "verdict": "PASS" if all(r["pass"] for r in rows) else "FAIL",
    }
    return _json({"rows": rows, "summary": summary})


@router.post("/api/studio/programs/{number}/{revision}/verify")
def studio_verify(request: Request, number: int, revision: int) -> JSONResponse:
    user = require_role(request, *EDIT_ROLES)
    ctx = get_ctx(request)
    report = ctx.programs.verify(number, revision, user["name"])
    payload = program_payload(ctx, user, ctx.programs.get(number, revision))
    payload["report"] = to_jsonable(report)
    return _json(payload)


@router.post("/api/studio/programs/{number}/{revision}/approve")
def studio_approve(request: Request, number: int, revision: int) -> JSONResponse:
    user = require_role(request, *APPROVE_ROLES)
    ctx = get_ctx(request)
    program = ctx.programs.get(number, revision)
    if _same_person(program.author, user["name"]):
        raise ServiceError("self-approval", f"{user['name']} is the author of program No.{number:03d} revision {revision} "
                                            "and cannot approve it.",
                           "Ask a different quality approver to review and approve it (separation of duties).")
    return _json(program_payload(ctx, user, ctx.programs.approve(number, revision, user["name"])))


@router.post("/api/studio/programs/{number}/{revision}/activate")
def studio_activate(request: Request, number: int, revision: int) -> JSONResponse:
    user = require_role(request, *EDIT_ROLES)
    ctx = get_ctx(request)
    program = ctx.programs.get(number, revision)
    if program.state in ("draft", "verified"):
        raise ServiceError("not-approved", f"Revision {revision} is {program.state}; only an approved revision can "
                                           "be activated.", "Verify it, then have quality approve it.")
    return _json(program_payload(ctx, user, ctx.programs.activate(number, revision, user["name"])))


@router.get("/api/studio/programs/{number}/diff")
def studio_diff(request: Request, number: int, a: int | None = None, b: int | None = None) -> JSONResponse:
    """Diff two revisions; defaults compare the latest revision with the one before it."""
    ctx = get_ctx(request)
    revs = sorted(p.revision for p in _revisions(ctx, number))
    if not revs:
        raise ServiceError("not-found", f"Program No.{number:03d} does not exist.", "Save the program first.")
    b = revs[-1] if b is None else b
    if a is None:
        earlier = [r for r in revs if r < b]
        if not earlier:
            raise ServiceError("no-previous-revision", f"Revision {b} is the first revision of program No.{number:03d}.",
                               "There is nothing to compare yet.")
        a = earlier[-1]
    pa, pb = ctx.programs.get(number, a), ctx.programs.get(number, b)
    service = ctx.programs.diff(number, a, b)
    return _json({"number": number, "a": a, "b": b, "signature_a": format_signature(pa.plc_signature()),
                  "signature_b": format_signature(pb.plc_signature()),
                  "sha256_a": pa.content_sha256(), "sha256_b": pb.content_sha256(),
                  "changes": structural_diff(pa.model_dump(mode="json"), pb.model_dump(mode="json")),
                  "service": to_jsonable(service)})


@router.get("/api/studio/library")
def studio_library(request: Request, collection: str | None = None, limit: int = 400) -> JSONResponse:
    ctx = get_ctx(request)
    limit = max(1, min(int(limit), 2000))
    return _json({"collections": [_public_meta(c) for c in ctx.library.collections()],
                  "images": [_public_meta(m) for m in ctx.library.list(collection or None, limit=limit)],
                  "collection": collection or None})

