"""Tool statistics for the Run screen tabs Statistics / Trend / Histogram (operation-screen pass, lane RUN, 2026-11-25).

Read-only. For one program revision it returns, over the last N stored results (N <= 1000):
* per tool (program order, numbered T001, T002, ...): the judged value series (points [result id, value, tool status];
  the time of each result is in "results") and its statistics (n, min, max, mean, sigma, Cpk, NG count),
* the window totals (count, OK, NG, not evaluated, NG rate) and cycle time (last, average, max).

The judged value of a tool is its first limited value (ToolSpec.limits, in the order the program lists them): the value
the Result tab shows against the lower/upper limit. A value only counts when the tool status makes it meaningful (OK,
NG, REPORT_ONLY), exactly like the result view, so a tool that did not run never shows up as a number.

Challenge results are left out (they are deliberately bad parts); TEST results are kept (Test mode is how a new program
is tried) and flagged per point.

Speed: on the station's SQLite store everything comes from ONE query that pulls only the tool id, status and the one
judged number per tool out of the stored JSON (json_each / json_extract in SQLite), so N = 1000 never builds 1000
InspectionResult objects with their overlays. Other stores (the camera-free fake app) fall back to
StationService.results(). sigma is the sample standard deviation (n - 1).
"""
from __future__ import annotations

import math
import sqlite3
from typing import Any

from ...model.program import Program
from ...model.status import ToolStatus, TotalStatus
from ...runtime.services import AppContext
from ._common import finite_number, log

MAX_LIMIT = 1000
VALID = {int(ToolStatus.OK), int(ToolStatus.NG), int(ToolStatus.REPORT_ONLY)}
OK_TOTALS = {int(TotalStatus.OK), int(TotalStatus.CHALLENGE_PASS)}
NG_TOTALS = {int(TotalStatus.NG), int(TotalStatus.TIMEOUT), int(TotalStatus.ABORTED), int(TotalStatus.CHALLENGE_FAIL)}
NE_TOTALS = {int(TotalStatus.NOT_EVALUATED)}

# One row per (result, tool): result id, time, total, cycle ms, is_test, then tool id, tool status and the one judged
# number of that tool (tool id None for a result without tools).
Row = tuple[int, str, int, Any, bool, Any, Any, Any]


def tool_no(index: int) -> str:
    """Tool number as the operator reads it: T001 is the first tool in program order."""
    return "T" + str(index + 1).zfill(3)


def judged_keys(program: Program) -> dict[str, str | None]:
    """tool id -> name of its judged value (first limited value), None when the tool has no limits."""
    return {t.id: next(iter(t.limits), None) for t in program.tools}


def _json_label(key: str) -> str | None:
    """JSON path of tools[i].values[key] for SQLite; None for a key SQLite paths cannot quote."""
    if not key or '"' in key or "\\" in key:
        return None
    return '$.values."' + key + '"'


def _rows_sql(store: Any, program: Program, revision: int, limit: int, keys: dict[str, str | None],
             after_id: int = 0) -> list[Row]:
    cases: list[str] = []
    params: list[Any] = []
    for tool_id, key in keys.items():
        path = _json_label(key) if key else None
        if path is None:
            continue
        cases.append("WHEN ? THEN CASE WHEN json_type(t.value, ?) IN ('integer', 'real') THEN json_extract(t.value, ?) END")
        params += [tool_id, path, path]
    value = ("CASE json_extract(t.value, '$.tool_id') " + " ".join(cases) + " END") if cases else "NULL"
    sql = ("WITH r AS (SELECT id, ts, total, cycle_ms, is_test, json FROM results "
           "WHERE program = ? AND revision = ? AND challenge_part IS NULL AND id > ? ORDER BY id DESC LIMIT ?) "
           "SELECT r.id, r.ts, r.total, r.cycle_ms, r.is_test, json_extract(t.value, '$.tool_id') AS tool, "
           "json_extract(t.value, '$.status') AS st, " + value + " AS v "
           "FROM r LEFT JOIN json_each(r.json, '$.tools') AS t ORDER BY r.id, t.key")
    rows = store._query(sql, [int(program.number), int(revision), int(after_id), int(limit), *params])
    return [(int(x[0]), str(x[1] or ""), int(x[2]), x[3], bool(x[4]), x[5], x[6], x[7]) for x in rows]


def _rows_generic(ctx: AppContext, program: Program, revision: int, limit: int, keys: dict[str, str | None],
                 after_id: int = 0) -> list[Row]:
    filters = {"program": program.number, "program_number": program.number, "revision": revision, "challenge": False}
    results = [r for r in ctx.station.results(limit=limit, offset=0, filters=filters)
               if r.program_number == program.number and r.program_revision == revision and r.challenge_part is None
               and r.inspection_id > after_id]
    out: list[Row] = []
    for r in sorted(results[:limit], key=lambda x: x.inspection_id):
        t = r.timings_ms or {}
        cycle = t.get("cycle", t.get("total"))
        ts = r.finished_at or r.started_at or ""
        if not r.tools:
            out.append((r.inspection_id, ts, int(r.total), cycle, bool(r.is_test), None, None, None))
        for tr in r.tools:
            key = keys.get(tr.tool_id)
            v = (tr.values or {}).get(key) if key else None
            out.append((r.inspection_id, ts, int(r.total), cycle, bool(r.is_test), tr.tool_id, int(tr.status), v))
    return out


def _stats(values: list[float], lo: float | None, hi: float | None) -> dict[str, Any]:
    n = len(values)
    if not n:
        return {"n": 0, "min": None, "max": None, "mean": None, "sigma": None, "cpk": None}
    mean = sum(values) / n
    sigma = math.sqrt(sum((v - mean) ** 2 for v in values) / (n - 1)) if n > 1 else None
    cpk = None
    if sigma and sigma > 0 and (lo is not None or hi is not None):
        sides = [x for x in ((hi - mean) if hi is not None else None, (mean - lo) if lo is not None else None) if x is not None]
        cpk = min(sides) / (3 * sigma)
    return {"n": n, "min": min(values), "max": max(values), "mean": mean, "sigma": sigma, "cpk": cpk}


def tool_stats(ctx: AppContext, program: Program, revision: int, limit: int) -> dict[str, Any]:
    """The /api/stats/tools answer (see the module docstring)."""
    limit = max(1, min(MAX_LIMIT, int(limit)))
    keys = judged_keys(program)
    marker = getattr(ctx.station, "stats_cleared", None)
    after_id = int(((marker(program.number) if callable(marker) else None) or {}).get("after_id") or 0)
    store = getattr(ctx.station, "_store", None)
    rows: list[Row] | None = None
    source = "generic"
    if store is not None and callable(getattr(store, "_query", None)):
        try:
            rows = _rows_sql(store, program, revision, limit, keys, after_id)
            source = "sql"
        except sqlite3.Error:
            log.warning("tool statistics: SQL path failed, falling back to the result list", exc_info=True)
    if rows is None:
        rows = _rows_generic(ctx, program, revision, limit, keys, after_id)

    order = {t.id: i for i, t in enumerate(program.tools)}
    series: dict[str, list[list[Any]]] = {t.id: [] for t in program.tools}
    ng = dict.fromkeys(series, 0)
    err = dict.fromkeys(series, 0)
    results: dict[int, tuple[str, int, Any, bool]] = {}
    for rid, ts, total, cycle, is_test, tool, st, v in rows:
        results.setdefault(rid, (ts, total, cycle, is_test))
        if tool is None or tool not in series or st is None:
            continue
        st = int(st)
        if st == int(ToolStatus.NG):
            ng[tool] += 1
        elif st in (int(ToolStatus.ERROR), int(ToolStatus.NOT_EXECUTED)):
            err[tool] += 1
        value = finite_number(v) if st in VALID else None
        series[tool].append([rid, value, st])

    tools = []
    for t in program.tools:
        key = keys[t.id]
        lim = t.limits.get(key) if key else None
        lo, hi = (lim.lo, lim.hi) if lim is not None else (None, None)
        vals = [p[1] for p in series[t.id] if p[1] is not None]
        tools.append({
            "no": tool_no(order[t.id]), "index": order[t.id], "tool_id": t.id, "name": t.name or t.id, "type": t.type,
            "camera_role": t.camera_role, "gating": t.gating, "enabled": t.enabled,
            "key": key, "unit": lim.unit if lim is not None else "", "lo": lo, "hi": hi,
            **_stats(vals, lo, hi), "ng": ng[t.id], "not_run": err[t.id], "points": series[t.id],
        })

    ids = sorted(results)
    totals = [results[i][1] for i in ids]
    count = len(ids)
    ok = sum(1 for x in totals if x in OK_TOTALS)
    bad = sum(1 for x in totals if x in NG_TOTALS)
    ne = sum(1 for x in totals if x in NE_TOTALS)
    cycles = [c for c in (finite_number(results[i][2]) for i in ids) if c is not None]
    return {
        "program": program.number, "revision": revision, "name": program.name, "limit": limit, "source": source,
        "count": count, "ok": ok, "ng": bad, "not_evaluated": ne, "tests": sum(1 for i in ids if results[i][3]),
        "ng_rate_pct": (100.0 * (bad + ne) / count) if count else None,
        "cycle": {"n": len(cycles), "last": cycles[-1] if cycles else None,
                  "avg": sum(cycles) / len(cycles) if cycles else None, "max": max(cycles) if cycles else None},
        "window": {"first_id": ids[0] if ids else None, "last_id": ids[-1] if ids else None,
                   "since": results[ids[0]][0] if ids else None, "until": results[ids[-1]][0] if ids else None},
        # the window, oldest first: [result id, time, total status name, is TEST]; tool points refer to these ids
        "results": [[i, results[i][0], TotalStatus(results[i][1]).name, results[i][3]] for i in ids],
        "tools": tools,
    }
