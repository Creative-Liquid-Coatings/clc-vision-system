"""Baselines per program and per check, from the results store: what good (OK) and rejected (NG) parts measured.

For every judged value of every tool (a check = tool id + value name with limits) this reports the distribution on OK
results and on NG results where that check failed (other NG results are kept apart: a part rejected for a missing clip
says nothing about its trim edge), the current limits, a suggested limit per side with the margin to the good and to
the rejected side, and plain-English red flags. It also reports where the cycle time goes, phase by phase.

Why this exists (ported from the original station's score_baselines / cycle_times): limits are taught on a handful of
images; the results store holds hundreds of real parts. Looking at that record before moving a limit is what stops
both false rejects (a limit inside the normal variation of good parts) and escapes (good and bad ranges overlapping).
Nothing here changes a program: suggestions are for an engineer to review in the Studio.
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ..model.program import Limits, Program, ToolSpec
from ..model.results import InspectionResult
from ..model.status import ToolStatus, TotalStatus, value_is_valid
from .stats import _round, finite, fmt, histogram, norm_margin, percentile, summary

MIN_OK_FOR_SUGGESTION = 5       # fewer good parts than this: no suggested limit (the original's rule)
MIN_NG_FOR_PLACEMENT = 3        # rejects needed before a limit is placed between good and bad
NEAR_FRACTION = 0.10            # same "near the limit" scale as the Studio (web/routes/studio.NEAR_FRACTION)
MAX_HISTORY = 2000              # newest results considered per report (bounded work per request)
PAGE = 500
MAX_IDS = 10                    # result ids listed per red flag

PHASES: tuple[tuple[str, str], ...] = (
    ("settings", "Writing camera settings (only after a program change)"),
    ("grab", "Taking the picture"),
    ("identify", "Identifying the program (auto-select)"),
    ("aim", "Aimed close-ups (turn, zoom, focus)"),
    ("process", "Running the checks"),
    ("evidence", "Saving the evidence images"),
    ("cycle", "Trigger to result (total)"),
)


# ---------------------------------------------------------------- loading
def load_results(station: Any, program_number: int | None = None, *, limit: int = MAX_HISTORY,
                 revision: int | None = None, include_test: bool = True) -> list[InspectionResult]:
    """Newest-first results of one program (or all), challenge results excluded.

    Both filter spellings are passed: the station store reads "program", the web layer's filter dict uses
    "program_number"; each service ignores the key it does not know, and the result is filtered again here.
    """
    filters: dict[str, Any] = {}
    if program_number is not None:
        filters = {"program": int(program_number), "program_number": int(program_number)}
    out: list[InspectionResult] = []
    offset = 0
    while len(out) < limit:
        rows = station.results(limit=PAGE, offset=offset, filters=filters or None)
        for r in rows:
            if program_number is not None and r.program_number != program_number:
                continue
            if revision is not None and r.program_revision != revision:
                continue
            if r.challenge_part is not None or (r.is_test and not include_test):
                continue
            out.append(r)
        if len(rows) < PAGE:
            break
        offset += len(rows)
    return out[:limit]


# ---------------------------------------------------------------- checks of a program
def tool_class(spec: ToolSpec) -> Any:
    """The registered tool class (None for types this build does not know, e.g. the web fakes' demo types)."""
    try:
        from ..tools.common import TOOL_CLASSES
    except ImportError:  # pragma: no cover - tools always ship with the station
        return None
    return TOOL_CLASSES.get(spec.type)


def tool_limits(spec: ToolSpec) -> dict[str, Limits]:
    """Limits that actually judge the tool: the program's limits merged over the tool type's defaults (a pattern
    locator judges score >= 0.6 even when the program lists no limit). Invalid limit sets fall back to the program's."""
    cls = tool_class(spec)
    if cls is not None:
        try:
            return dict(cls(spec).effective_limits())
        except (ValueError, TypeError):
            pass
    return dict(spec.limits)


def value_unit(spec: ToolSpec, name: str, limits: Limits) -> str:
    if limits.unit:
        return limits.unit
    cls = tool_class(spec)
    for v in getattr(cls, "VALUES", ()) or ():
        if getattr(v, "name", None) == name:
            return str(getattr(v, "unit", "") or "")
    return ""


def program_checks(program: Program) -> list[dict[str, Any]]:
    """(tool, value name, limits) of every enabled tool, in program order."""
    out = []
    for spec in program.tools:
        if not spec.enabled:
            continue
        for name, lim in tool_limits(spec).items():
            out.append({"key": f"{spec.id}.{name}", "tool_id": spec.id, "tool_name": spec.name or spec.id,
                        "tool_type": spec.type, "name": name, "gating": spec.gating,
                        "unit": value_unit(spec, name, lim), "lo": lim.lo, "hi": lim.hi, "camera_role": spec.camera_role})
    return out


# ---------------------------------------------------------------- suggestions
def _side_values(values: list[float], lo: float | None, hi: float | None, ok_median: float | None,
                 side: str) -> list[float]:
    """Failing values that belong to one side of the band (below the low limit, above the high limit)."""
    out = []
    for v in values:
        if lo is not None and v < lo:
            belongs = "lo"
        elif hi is not None and v > hi:
            belongs = "hi"
        elif ok_median is not None:
            belongs = "lo" if v < ok_median else "hi"
        else:
            continue
        if belongs == side:
            out.append(v)
    return out


def suggest_side(side: str, ok: list[float], bad: list[float], current: float | None) -> dict[str, Any]:
    """Where the low (side='lo') or high (side='hi') limit could sit, given what good and rejected parts measured.

    With enough rejects on that side and a clean separation: halfway between the weakest good part (p05 / p95) and
    the strongest reject. Overlap: no suggestion - the view or the reference has to improve first. Too few rejects:
    half a good-part spread of margin beyond the weakest good part (the original station's rule)."""
    lower = side == "lo"
    if len(ok) < MIN_OK_FOR_SUGGESTION:
        return {"available": False, "side": side, "current": current,
                "basis": f"Needs at least {MIN_OK_FOR_SUGGESTION} good parts with a value (has {len(ok)})."}
    p05, p95 = percentile(ok, 0.05), percentile(ok, 0.95)
    good_edge = p05 if lower else p95
    spread = p95 - p05
    if spread <= 0:
        spread = max(abs(good_edge) * 0.02, 1e-6)
    out: dict[str, Any] = {"available": True, "side": side, "current": current, "good_edge": good_edge,
                           "suggested": None, "margin_to_ok": None, "margin_to_ng": None, "separated": None}
    if len(bad) >= MIN_NG_FOR_PLACEMENT:
        bad_edge = percentile(bad, 0.95) if lower else percentile(bad, 0.05)
        separated = bad_edge < good_edge if lower else bad_edge > good_edge
        out.update(bad_edge=bad_edge, separated=separated)
        if separated:
            limit = (good_edge + bad_edge) / 2.0
            out.update(suggested=limit, margin_to_ok=abs(good_edge - limit), margin_to_ng=abs(limit - bad_edge),
                       basis="Halfway between the weakest good parts and the closest rejects.")
        else:
            out["basis"] = ("Good parts and rejects overlap on this value, so no limit separates them: improve the "
                            "view (lighting, focus, ROI) or the taught reference before moving the limit.")
    else:
        margin = max(0.5 * spread, 0.03 * abs(good_edge))
        limit = good_edge - margin if lower else good_edge + margin
        out.update(suggested=limit, margin_to_ok=margin,
                   basis=(f"Only {len(bad)} reject(s) on this side, too few to place the limit between good and bad: "
                          "half a good-part spread of margin beyond the weakest good part. Add known-bad parts to "
                          "tighten it."))
    if current is not None:
        out["current_margin_to_ok"] = (good_edge - current) if lower else (current - good_edge)
        out["ok_beyond_current"] = sum(1 for v in ok if (v < current if lower else v > current))
    if out["suggested"] is not None:
        s = out["suggested"]
        out["ok_rejected_by_suggestion"] = sum(1 for v in ok if (v < s if lower else v > s))
        out["ng_missed_by_suggestion"] = sum(1 for v in bad if (v >= s if lower else v <= s))
    for key in ("good_edge", "bad_edge", "suggested", "margin_to_ok", "margin_to_ng", "current_margin_to_ok"):
        if isinstance(out.get(key), float):          # display precision; counts above used the exact values
            out[key] = _round(out[key], 5)
    return out


# ---------------------------------------------------------------- red flags
def _flags(check: dict[str, Any], ok: list[tuple[float, int]], bad_lo: list[float], bad_hi: list[float],
           suggestion: dict[str, Any]) -> list[dict[str, Any]]:
    lo, hi, unit = check["lo"], check["hi"], check["unit"]
    flags: list[dict[str, Any]] = []
    near = [(v, rid, norm_margin(v, lo, hi)) for v, rid in ok]
    close = sorted([x for x in near if x[2] is not None and 0 <= x[2] < NEAR_FRACTION], key=lambda x: x[2])
    if close:
        v, _, _ = close[0]
        flags.append({"kind": "near_limit", "severity": "warn", "ids": [rid for _, rid, _ in close[:MAX_IDS]],
                      "text": f"{len(close)} good part(s) measured within 10 % of a limit (closest {fmt(v, unit)}, "
                              f"limits {limits_text(lo, hi, unit)}): expect false rejects."})
    outside = [rid for v, rid, m in near if m is not None and m < 0]
    if outside:
        flags.append({"kind": "ok_outside_limits", "severity": "warn", "ids": outside[:MAX_IDS],
                      "text": f"{len(outside)} good part(s) measured outside the current limits: they were judged "
                              "under an older revision (the limits changed since) or the check was report-only."})
    ok_vals = [v for v, _ in ok]
    if ok_vals and bad_lo and max(bad_lo) >= min(ok_vals):
        flags.append({"kind": "overlap", "severity": "bad", "ids": [],
                      "text": f"Good parts and rejects overlap on the low side (good down to {fmt(min(ok_vals), unit)}, "
                              f"rejects up to {fmt(max(bad_lo), unit)}): this check cannot separate them as set up."})
    if ok_vals and bad_hi and min(bad_hi) <= max(ok_vals):
        flags.append({"kind": "overlap", "severity": "bad", "ids": [],
                      "text": f"Good parts and rejects overlap on the high side (good up to {fmt(max(ok_vals), unit)}, "
                              f"rejects down to {fmt(min(bad_hi), unit)}): this check cannot separate them as set up."})
    for side in ("lo", "hi"):
        s = suggestion.get(side) or {}
        margin = s.get("current_margin_to_ok")
        if not s.get("available") or margin is None or margin < 0:
            continue
        spread = percentile(ok_vals, 0.95) - percentile(ok_vals, 0.05)
        if spread > 0 and margin < 0.25 * spread:
            flags.append({"kind": "tight_limit", "severity": "warn", "ids": [],
                          "text": f"The {'low' if side == 'lo' else 'high'} limit sits inside the normal variation of "
                                  f"good parts (margin {fmt(margin, unit)}, good-part spread {fmt(spread, unit)}): "
                                  "expect false rejects."})
    if len(ok_vals) < MIN_OK_FOR_SUGGESTION:
        flags.append({"kind": "few_results", "severity": "info", "ids": [],
                      "text": f"Only {len(ok_vals)} good result(s) on record: limits cannot be judged on so few parts."})
    return flags


def limits_text(lo: float | None, hi: float | None, unit: str = "") -> str:
    """'1800 to 4200 px', 'at least 0.6', 'at most 2.5 dE' - the wording operators read."""
    if lo is not None and hi is not None:
        return f"{fmt(lo)} to {fmt(hi, unit)}"
    if lo is not None:
        return f"at least {fmt(lo, unit)}"
    if hi is not None:
        return f"at most {fmt(hi, unit)}"
    return "no limit"


# ---------------------------------------------------------------- baselines
def _valid(status: Any) -> bool:
    try:
        return value_is_valid(ToolStatus(int(status)))
    except (TypeError, ValueError):
        return False


def check_baselines(results: Iterable[InspectionResult], program: Program) -> dict[str, Any]:
    """Distribution, limits, suggestion and red flags for every check of program over results."""
    checks = program_checks(program)
    by_key = {c["key"]: c for c in checks}
    ok: dict[str, list[tuple[float, int]]] = {k: [] for k in by_key}
    ng_failed: dict[str, list[tuple[float, int]]] = {k: [] for k in by_key}
    ng_other: dict[str, list[tuple[float, int]]] = {k: [] for k in by_key}
    counts = {"results": 0, "ok": 0, "ng": 0, "other": 0, "revisions": set()}
    for r in results:
        counts["results"] += 1
        counts["revisions"].add(r.program_revision)
        total = TotalStatus(int(r.total))
        if total == TotalStatus.OK:
            counts["ok"] += 1
        elif total == TotalStatus.NG:
            counts["ng"] += 1
        else:
            counts["other"] += 1
            continue
        for tr in r.tools:
            if not _valid(tr.status):
                continue
            for name, raw in (tr.values or {}).items():
                key = f"{tr.tool_id}.{name}"
                c = by_key.get(key)
                v = finite(raw)
                if c is None or v is None:
                    continue
                if total == TotalStatus.OK:
                    ok[key].append((v, r.inspection_id))
                elif int(tr.status) == int(ToolStatus.NG) and not Limits(lo=c["lo"], hi=c["hi"]).check(v):
                    ng_failed[key].append((v, r.inspection_id))
                else:
                    ng_other[key].append((v, r.inspection_id))
    out = []
    for c in checks:
        key = c["key"]
        ok_vals = [v for v, _ in ok[key]]
        bad_vals = [v for v, _ in ng_failed[key]]
        med = percentile(ok_vals, 0.5) if ok_vals else None
        bad_lo = _side_values(bad_vals, c["lo"], c["hi"], med, "lo")
        bad_hi = _side_values(bad_vals, c["lo"], c["hi"], med, "hi")
        suggestion: dict[str, Any] = {}
        if c["lo"] is not None or c["hi"] is None:
            suggestion["lo"] = suggest_side("lo", ok_vals, bad_lo, c["lo"]) if c["lo"] is not None else None
        if c["hi"] is not None:
            suggestion["hi"] = suggest_side("hi", ok_vals, bad_hi, c["hi"])
        suggestion = {k: v for k, v in suggestion.items() if v is not None}
        groups = {"ok": ok_vals, "ng_failed": bad_vals, "ng_other": [v for v, _ in ng_other[key]]}
        out.append({
            **c,
            "ok": summary(ok_vals), "ng_failed": summary(bad_vals), "ng_other": summary(groups["ng_other"]),
            "histogram": histogram(groups, extra=(c["lo"], c["hi"])),
            "suggestion": suggestion,
            "flags": _flags(c, ok[key], bad_lo, bad_hi, suggestion),
            "good_range": [summary(ok_vals)["p05"], summary(ok_vals)["p95"]] if len(ok_vals) >= 3 else None,
        })
    revisions = sorted(counts.pop("revisions"))
    return {"program": {"number": program.number, "revision": program.revision, "name": program.name,
                        "state": program.state},
            "counts": {**counts, "revisions": revisions}, "checks": out}


# ---------------------------------------------------------------- cycle time
def cycle_phases(results: Iterable[InspectionResult]) -> dict[str, Any]:
    """Median and p90 per phase from the timings the station records with every result (ms)."""
    values: dict[str, list[float]] = {name: [] for name, _ in PHASES}
    n = 0
    for r in results:
        n += 1
        t = r.timings_ms or {}
        for name, _ in PHASES:
            v = finite(t.get(name))
            if v is not None:
                values[name].append(v)
    phases = []
    for name, label in PHASES:
        vals = values[name]
        if not vals:
            continue
        phases.append({"phase": name, "label": label, "count": len(vals),
                       "median_ms": round(percentile(vals, 0.5), 1), "p90_ms": round(percentile(vals, 0.9), 1),
                       "max_ms": round(max(vals), 1)})
    by = {p["phase"]: p for p in phases}
    notes: list[str] = []
    if "settings" in by:
        notes.append(f"Camera settings were written on {by['settings']['count']} inspection(s) (program changes), "
                     f"typically {by['settings']['median_ms']:g} ms: changeover time, kept out of the inspection budget.")
    if "process" in by and "cycle" in by and by["cycle"]["median_ms"] > 0:
        share = by["process"]["median_ms"] / by["cycle"]["median_ms"]
        if share < 0.3:
            notes.append(f"The checks take only {share:.0%} of the cycle ({by['process']['median_ms']:g} of "
                         f"{by['cycle']['median_ms']:g} ms typical): the time goes to the camera and the evidence.")
    if "evidence" in by and "process" in by and by["evidence"]["median_ms"] > by["process"]["median_ms"]:
        notes.append(f"Saving the evidence ({by['evidence']['median_ms']:g} ms typical) takes longer than the checks "
                     f"({by['process']['median_ms']:g} ms).")
    for p in phases:
        if p["count"] >= 5 and p["median_ms"] > 0 and p["p90_ms"] > 2.5 * p["median_ms"] and p["p90_ms"] > 50:
            notes.append(f"{p['label']} is erratic: {p['median_ms']:g} ms typical but {p['p90_ms']:g} ms in the slow "
                         "tenth.")
    return {"inspections": n, "phases": phases, "notes": notes}
