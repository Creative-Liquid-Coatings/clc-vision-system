"""JSON views: turn service objects into the stable shapes the browser code reads.

Why a view layer: the services return dataclasses, pydantic models and loosely specified dicts (station status,
PLC snapshot) that other lanes implement in parallel. Every route goes through these helpers so the browser sees
one shape, optional keys get safe defaults, and nothing here can invent a passing state (fail closed: an unknown
or contradictory station state is NOT READY, and a value of a tool that did not run is never shown as a number).
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import enum
import math
from collections.abc import Iterable, Mapping
from pathlib import PurePath
from typing import Any
from urllib.parse import quote

from pydantic import BaseModel

from ...model.geometry import Pose2D
from ...model.program import Program, ToolSpec, format_signature
from ...model.results import InspectionResult, ToolResult
from ...model.status import ToolStatus, TotalStatus, value_is_valid
from ._common import finite_number

OVERLAY_STYLES = ("ok", "ng", "warn", "info")
PRODUCTION_KEYS = ("ok", "ng", "not_evaluated", "timeout", "aborted")

# Headline + corrective action per total status, used when a result carries no tool-specific reason.
TOTAL_TEXT: dict[TotalStatus, tuple[str, str]] = {
    TotalStatus.NONE: ("No judgement was produced", "Re-trigger the inspection; if it repeats, open Diagnostics."),
    TotalStatus.OK: ("Part OK", ""),
    TotalStatus.NG: ("Part rejected (NG)", "Inspect the part at the marked area; reject or rework per the control plan."),
    TotalStatus.NOT_EVALUATED: ("Not evaluated: a gating check could not run",
                                "Re-seat the part and re-inspect; if it repeats, check lighting and focus (Diagnostics)."),
    TotalStatus.TIMEOUT: ("Inspection exceeded the maximum cycle time",
                          "Check part presentation and Diagnostics > timing; raise MaxCycle only with engineering approval."),
    TotalStatus.ABORTED: ("Inspection aborted", "The PLC or an operator aborted the cycle; the part counts as NG."),
    TotalStatus.TEST: ("Test result: never releases a part", "Leave test mode before production."),
    TotalStatus.CHALLENGE_PASS: ("Challenge part judged as expected", ""),
    TotalStatus.CHALLENGE_FAIL: ("Challenge part NOT judged as expected",
                                 "Reaction plan: contain all parts since the last passed challenge; call Quality and "
                                 "Engineering; do not run production."),
}

GENERIC_TOOL_ACTION: dict[ToolStatus, str] = {
    ToolStatus.NG: "Inspect the part at the marked area; reject or rework per the control plan.",
    ToolStatus.ERROR: "The check could not evaluate this image: check part presentation, lighting and focus; "
                      "call engineering if it repeats.",
    ToolStatus.NOT_EXECUTED: "Not run because the tool it follows (its fixture) did not pass: fix that tool first.",
}


def jsonable(obj: Any) -> Any:
    """Convert service objects to JSON-ready values. Non-finite floats become None (JSON has no NaN)."""
    if isinstance(obj, enum.Enum):
        value = obj.value
        return value if isinstance(value, (str, int, float, bool)) else obj.name
    if obj is None or isinstance(obj, (bool, int, str)):
        return obj
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, Pose2D):
        return obj.to_dict()
    if isinstance(obj, BaseModel):
        return obj.model_dump(mode="json")
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: jsonable(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, Mapping):
        return {str(k): jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [jsonable(v) for v in obj]
    if isinstance(obj, (dt.datetime, dt.date)):
        return obj.isoformat()
    if isinstance(obj, PurePath):
        return str(obj)
    if isinstance(obj, (bytes, bytearray)):
        return None
    tolist = getattr(obj, "tolist", None)       # numpy scalars and arrays
    if callable(tolist):
        return jsonable(tolist())
    return str(obj)


def sig_hex(sig: Any) -> str:
    return format_signature(int(sig)) if isinstance(sig, int) and not isinstance(sig, bool) else "-"


# ---------------------------------------------------------------- programs
def program_summary(p: Program, active: tuple[int, int] | None = None) -> dict[str, Any]:
    """List row for a program revision; 'active' follows the station when it is known, else the stored state."""
    sig = p.plc_signature()
    is_active = active == (p.number, p.revision) if active is not None else p.state == "active"
    return {
        "number": p.number, "revision": p.revision, "name": p.name, "state": p.state,
        "author": p.author, "approved_by": p.approved_by, "approved_at": p.approved_at,
        "signature": sig, "signature_hex": format_signature(sig), "sha256": p.content_sha256(),
        "part_numbers": list(p.part_numbers), "tools": len(p.tools), "cameras": [c.role for c in p.cameras],
        "challenge_parts": len(p.challenge_parts), "max_cycle_ms": p.max_cycle_ms,
        "notes": p.notes, "revision_note": p.revision_note, "active": bool(is_active),
    }


def program_ref(p: Any) -> dict[str, Any] | None:
    """Normalise the station's notion of the active program (a Program, a dict or nothing)."""
    if not p:
        return None
    if isinstance(p, Program):
        sig = p.plc_signature()
        return {"number": p.number, "revision": p.revision, "name": p.name, "signature": sig,
                "signature_hex": format_signature(sig), "state": p.state}
    if isinstance(p, Mapping):
        sig = p.get("signature")
        if not isinstance(sig, int) or isinstance(sig, bool):
            sig = None
        hex_text = sig_hex(sig) if sig is not None else str(p.get("signature_hex") or "-")
        return {"number": p.get("number"), "revision": p.get("revision"), "name": str(p.get("name") or ""),
                "signature": sig, "signature_hex": hex_text, "state": p.get("state")}
    return None


# ---------------------------------------------------------------- results
def cycle_of(r: InspectionResult) -> Any:
    """Trigger-to-result time: the station records "cycle"; the bare engine reports "total"."""
    t = r.timings_ms or {}
    return t.get("cycle", t.get("total"))


def result_summary(r: InspectionResult) -> dict[str, Any]:
    total = TotalStatus(int(r.total))
    return {
        "id": r.inspection_id, "part_seq": r.part_seq, "program_number": r.program_number,
        "program_revision": r.program_revision, "program_signature": r.program_signature,
        "signature_hex": sig_hex(r.program_signature), "variant": r.variant,
        "total": int(total), "total_name": total.name, "first_fail": r.first_fail, "reason_code": r.reason_code,
        "cycle_ms": finite_number(cycle_of(r)), "started_at": r.started_at,
        "finished_at": r.finished_at, "is_test": bool(r.is_test), "challenge_part": r.challenge_part,
        "source": r.source, "context": dict(r.context), "roles": sorted(r.evidence or {}), "passed": r.passed(),
    }


def overlay_dict(o: Any) -> dict[str, Any] | None:
    """Overlay as JSON; malformed points are dropped rather than drawn in the wrong place."""
    if isinstance(o, Mapping):
        kind, points, label, style = o.get("kind"), o.get("points"), o.get("label"), o.get("style")
    else:
        kind, points = getattr(o, "kind", None), getattr(o, "points", None)
        label, style = getattr(o, "label", ""), getattr(o, "style", "info")
    if not kind:
        return None
    pts: list[list[float]] = []
    for p in points or []:
        if not isinstance(p, (list, tuple)) or not p:
            continue
        nums = [finite_number(v) for v in p]
        if any(n is None for n in nums):
            continue
        pts.append([float(n) for n in nums if n is not None])
    return {"kind": str(kind), "points": pts, "label": str(label or ""),
            "style": style if style in OVERLAY_STYLES else "info"}


def tool_view(tr: ToolResult, spec: ToolSpec | None, default_role: str) -> dict[str, Any]:
    """One tool row: checks (value vs limits) only carry numbers when the status makes values meaningful."""
    status = ToolStatus(int(tr.status))
    valid = value_is_valid(status)
    checks: list[dict[str, Any]] = []
    limited: set[str] = set()
    if spec is not None:
        for name, lim in spec.limits.items():
            limited.add(name)
            value = finite_number(tr.values.get(name)) if valid else None
            checks.append({"name": name, "value": value, "lo": lim.lo, "hi": lim.hi, "unit": lim.unit,
                           "valid": value is not None, "ok": lim.check(value) if value is not None else None})
    extras = {k: jsonable(v) for k, v in (tr.values or {}).items() if k not in limited} if valid else {}
    reason_text = reason_action = ""
    if spec is not None and tr.reason:
        reason = next((x for x in spec.reasons if x.code == tr.reason), None)
        if reason is not None:
            reason_text, reason_action = reason.text, reason.action
    message = tr.message or reason_text
    action = tr.action or reason_action or GENERIC_TOOL_ACTION.get(status, "")
    overlays = [d for d in (overlay_dict(o) for o in tr.overlays or []) if d is not None]
    return {
        "tool_id": tr.tool_id, "name": (spec.name if spec is not None and spec.name else tr.tool_id),
        "type": spec.type if spec is not None else "",
        "camera_role": spec.camera_role if spec is not None else default_role,
        "gating": bool(tr.gating), "enabled": spec.enabled if spec is not None else True,
        "status": int(status), "status_name": status.name, "checks": checks, "values": extras,
        "reason": tr.reason, "message": message, "action": action, "time_ms": finite_number(tr.time_ms),
        "pose": tr.pose.to_dict() if tr.pose else None, "overlays": overlays,
        "cp_char": spec.cp_char if spec is not None else None,
    }


def result_view(r: InspectionResult, program: Program | None) -> dict[str, Any]:
    """Full evidence view: summary + every tool + images + an explanation of the judgement."""
    roles = sorted(r.evidence or {})
    default_role = roles[0] if len(roles) == 1 else "main"
    specs = {t.id: t for t in program.tools} if program is not None else {}
    tools = [tool_view(tr, specs.get(tr.tool_id), default_role) for tr in r.tools]
    total = TotalStatus(int(r.total))
    headline, action = TOTAL_TEXT.get(total, ("", ""))
    first = None
    if r.first_fail:
        t = next((t for t in tools if t["tool_id"] == r.first_fail), None)
        first = {"tool_id": r.first_fail, "name": t["name"] if t else r.first_fail,
                 "status_name": t["status_name"] if t else "", "message": t["message"] if t else "",
                 "action": (t["action"] if t else "") or action, "reason_code": r.reason_code}
    rid = r.inspection_id
    if first and t and t["camera_role"] in roles:
        first["camera_role"] = t["camera_role"]
        if any(o["points"] for o in t["overlays"] if o["label"] != "search"):
            first["crop_url"] = f"/api/results/{rid}/first-failure.jpg"
    images = [{"role": role,
               "image_url": f"/api/results/{rid}/image/{quote(role, safe='')}.png",
               "overlay_url": f"/api/results/{rid}/overlay/{quote(role, safe='')}.jpg",
               "camera_serial": (r.camera_serials or {}).get(role),
               "settings_hash": (r.settings_hashes or {}).get(role)} for role in roles]
    view = result_summary(r)
    view.update({
        "tools": tools,
        "timings_ms": {k: finite_number(v) for k, v in (r.timings_ms or {}).items()},
        "camera_serials": dict(r.camera_serials or {}), "settings_hashes": dict(r.settings_hashes or {}),
        "images": images, "headline": headline, "action": action, "first_fail_detail": first,
        "program": {
            "found": program is not None,
            "name": program.name if program is not None else "",
            "signature_matches": (program.plc_signature() == r.program_signature) if program is not None else None,
        },
    })
    return view


def cycle_stats(results: Iterable[InspectionResult]) -> dict[str, Any]:
    """Cycle-time statistics over production results (tests and challenges excluded), nearest-rank percentiles."""
    values: list[float] = []
    last = None
    for r in results:
        if r.is_test or r.challenge_part is not None:
            continue
        v = finite_number(cycle_of(r))
        if v is None:
            continue
        if last is None:
            last = v
        values.append(v)
    if not values:
        return {"n": 0, "last": None, "p50": None, "p95": None, "max": None, "mean": None}
    values.sort()

    def pct(q: float) -> float:
        return values[max(0, math.ceil(q / 100.0 * len(values)) - 1)]

    return {"n": len(values), "last": last, "p50": pct(50), "p95": pct(95), "max": values[-1],
            "mean": sum(values) / len(values)}


# ---------------------------------------------------------------- station
def normalize_items(items: Any) -> list[dict[str, Any]]:
    """Reasons/faults may arrive as strings or dicts with varying key names: always return code/text/action."""
    out: list[dict[str, Any]] = []
    if isinstance(items, (str, Mapping)):
        items = [items]
    for item in items or []:
        if isinstance(item, str):
            out.append({"code": "", "text": item, "action": ""})
        elif isinstance(item, Mapping):
            d = jsonable(item)
            code = d.get("code", d.get("id", ""))
            text = d.get("text") or d.get("message") or d.get("label") or d.get("reason") or str(code)
            action = d.get("action") or d.get("corrective_action") or ""
            out.append({**d, "code": "" if code is None else code, "text": str(text), "action": str(action)})
    return out


def counters_view(raw: Any) -> dict[str, Any]:
    counters = dict(jsonable(raw) or {}) if isinstance(raw, Mapping) else {}
    if "yield_pct" not in counters:
        nums = {k: counters.get(k) for k in PRODUCTION_KEYS}
        judged = sum(int(v) for v in nums.values() if isinstance(v, (int, float)) and not isinstance(v, bool))
        ok = counters.get("ok")
        counters["yield_pct"] = (round(100.0 * float(ok) / judged, 2)
                                 if judged and isinstance(ok, (int, float)) and not isinstance(ok, bool) else None)
    return counters


BLOCKING_STATES = {"FAULT", "NOT_READY", "OFFLINE", "STARTING", "STOPPED", "HELD", "UNKNOWN", "ABORTED"}


def station_view(raw: Any) -> dict[str, Any]:
    """Normalise StationService.status(). READY requires an explicit ready flag (or state READY when the flag is
    absent) AND no reasons AND no faults; anything else is reported as NOT_READY/FAULT, never as ready."""
    data: dict[str, Any] = jsonable(dict(raw)) if isinstance(raw, Mapping) else {}
    reasons = normalize_items(next((data[k] for k in ("not_ready", "not_ready_reasons", "reasons", "blockers")
                                    if data.get(k)), []))
    faults = normalize_items(data.get("faults"))
    state = str(data.get("state") or "UNKNOWN").upper().replace(" ", "_").replace("-", "_")
    flag = data.get("ready")
    ready = (flag is True or (flag is None and state in ("READY", "BUSY"))) and not reasons and not faults \
        and state not in BLOCKING_STATES
    if not ready and state in ("READY", "BUSY", "IDLE"):
        state = "FAULT" if faults else "NOT_READY"
    if not ready and state == "UNKNOWN":
        state = "NOT_READY"
        if not reasons:
            reasons = [{"code": "status_unknown", "text": "Station status is not available.",
                        "action": "Check that the inspection service is running (Diagnostics)."}]
    conditions = normalize_conditions(data.get("conditions") or data.get("ready_conditions"), reasons)
    view = dict(data)
    view.update({
        "state": state, "ready": ready, "mode": str(data.get("mode") or "unknown").lower(),
        "active_program": program_ref(data.get("active_program") or data.get("program")),
        "not_ready": reasons, "faults": faults, "conditions": conditions,
        "counters": counters_view(data.get("counters")),
        "cycle_ms": dict(data.get("cycle_ms") or data.get("cycle") or {}),
        "last_result_id": data.get("last_result_id"),
    })
    # the top bar's TIME is the last part's processing time: the station's statistics have no "last", so the top bar
    # showed "- ms" while the Run screen showed the cycle (real station 2026-11-25); take it from the last result
    last = data.get("last_result") if isinstance(data.get("last_result"), Mapping) else {}
    if view["cycle_ms"].get("last") is None and isinstance(last.get("cycle_ms"), (int, float)) \
            and not isinstance(last.get("cycle_ms"), bool):
        view["cycle_ms"]["last"] = float(last["cycle_ms"])
    # QA3-B #27: the real runtime sends last_result (with its inspection_id) but no last_result_id
    if view.get("last_result_id") is None and isinstance(last.get("inspection_id"), int) \
            and not isinstance(last.get("inspection_id"), bool):
        view["last_result_id"] = int(last["inspection_id"])
    return view


def normalize_conditions(raw: Any, reasons: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ready conditions with pass/fail. When the station gives none, the not-ready reasons become failing rows."""
    out: list[dict[str, Any]] = []
    for item in raw or []:
        if not isinstance(item, Mapping):
            continue
        d = jsonable(item)
        cid = str(d.get("id") or d.get("code") or d.get("name") or "")
        out.append({**d, "id": cid, "label": str(d.get("label") or d.get("name") or cid),
                    "ok": d.get("ok") is True, "reason": str(d.get("reason") or d.get("text") or ""),
                    "action": str(d.get("action") or "")})
    if not out:
        out = [{"id": str(r.get("code") or i), "label": r["text"], "ok": False, "reason": r["text"],
                "action": r["action"]} for i, r in enumerate(reasons)]
    return out


# ---------------------------------------------------------------- PLC
def _split_assembly(raw: Any) -> dict[str, list[dict[str, Any]]]:
    """An assembly as {'bits': [...], 'words': [...]}; a flat {name: value} dict is split by value type."""
    data = jsonable(raw) if raw is not None else {}
    if isinstance(data, Mapping) and ("bits" in data or "words" in data):
        return {"bits": [b for b in data.get("bits") or [] if isinstance(b, Mapping)],
                "words": [w for w in data.get("words") or [] if isinstance(w, Mapping)]}
    bits: list[dict[str, Any]] = []
    words: list[dict[str, Any]] = []
    if isinstance(data, Mapping):
        for name, value in data.items():
            if isinstance(value, bool):
                bits.append({"name": name, "value": value})
            else:
                words.append({"name": name, "value": value})
    return {"bits": bits, "words": words}


def plc_view(raw: Any) -> dict[str, Any]:
    """Page shape for the PLC snapshot. Accepts the runtime's shape (plc/service.py: decoded 'input' / 'output'
    dicts, 'connection' as a transport string, 'plc_heartbeat_ok' + 'heartbeat_ages_ms', timeline events with
    source PLC / VIS / AOI / ENG) as well as the page-native shape."""
    data: dict[str, Any] = jsonable(dict(raw)) if isinstance(raw, Mapping) else {}
    view = dict(data)
    view["inputs"] = _split_assembly(data.get("inputs") or data.get("input"))
    view["outputs"] = _split_assembly(data.get("outputs") or data.get("output"))
    timeline = []
    for t in data.get("timeline") or []:
        if not isinstance(t, Mapping):
            continue
        src = str(t.get("source", ""))
        if "signal" in t:
            timeline.append(dict(t))
        elif src in ("PLC", "VIS") and isinstance(t.get("value"), (int, float, bool)):
            timeline.append({**t, "signal": t.get("name"), "dir": "out" if src == "PLC" else "in"})
    view["timeline"] = timeline
    view["events"] = [t for t in data.get("timeline") or [] if isinstance(t, Mapping) and t.get("source") in ("AOI", "ENG")]
    ages = data.get("heartbeat_ages_ms") if isinstance(data.get("heartbeat_ages_ms"), Mapping) else {}
    hb_ok = data.get("plc_heartbeat_ok")
    conn = data.get("connection")
    if not isinstance(conn, Mapping):
        owner = data.get("owner")
        state = "connected" if (owner and hb_ok) else ("heartbeat lost" if owner else "no PLC")
        conn = {"state": state, "transport": conn or None, "owner": owner, "rpi_ms": None,
                "last_packet_age_ms": ages.get("plc")}
    view["connection"] = conn
    hb = data.get("heartbeat")
    owner = data.get("owner") or (conn.get("owner") if isinstance(conn, Mapping) else None)
    if not isinstance(hb, Mapping) or not hb:
        vplc = data.get("virtual_plc") if isinstance(data.get("virtual_plc"), Mapping) else {}
        out = data.get("output") if isinstance(data.get("output"), Mapping) else {}
        hb = {"plc_ok": bool(hb_ok), "plc_age_ms": ages.get("plc"), "vision_age_ms": ages.get("vision"),
              "plc_counter": vplc.get("heartbeat") if owner == "virtual" else out.get("PLC_Heartbeat")}
    view["heartbeat"] = hb
    if not view.get("fault") and isinstance(data.get("fault_code"), Mapping):
        view["fault"] = data["fault_code"]               # the page reads 'fault'; the runtime calls it fault_code
    # Who drives the output assembly (lane P): the page shows it first so a second master is never a surprise.
    info = data.get("master_info") if isinstance(data.get("master_info"), Mapping) else {}
    modbus = data.get("modbus") if isinstance(data.get("modbus"), Mapping) else {}
    view.pop("master_info", None)
    view["master"] = {
        "owner": owner or None,
        "kind": {"modbus": "Modbus TCP master", "virtual": "PLC test panel (built in)"}.get(str(owner), str(owner))
        if owner else "none",
        "peers": info.get("peers"),
        "endpoint": f"{modbus.get('host')}:{modbus.get('port')}" if modbus.get("running") else None,
        "heartbeat_ok": hb.get("plc_ok"), "heartbeat_counter": hb.get("plc_counter"),
        "heartbeat_age_ms": hb.get("plc_age_ms"), "last_write_age_ms": info.get("last_write_age_ms"),
        "writes": info.get("writes"),
    }
    return view
