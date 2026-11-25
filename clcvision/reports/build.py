"""Assemble a report from the period's data: KPI, NG causes (Pareto), capability per measured value, hourly trend,
cycle time and the worst NG pictures. Plain words everywhere: an operator reads "T004 Trim edge: Trim edge out of
tolerance", never a reason code alone.

NG means every judgement that is not OK (NG, not evaluated, timeout, aborted, no checks); the KPI also splits them.
The measured values are the numbers the tools report (OK, NG and report-only tool results; a tool that did not run
has no number). Limits and names come from the program revision of the results: the same value of two revisions is
two rows, because its limits can differ.
"""
from __future__ import annotations

import datetime as dt
import math
import time
from typing import Any

from ..model.status import TotalStatus
from .data import OK_TOTALS, Count, Data, Filters, Group, Row
from .shifts import ShiftConfig, Window
from .stats import MIN_N, capability, moments

TOTAL_WORDS = {
    int(TotalStatus.NONE): "No checks ran",
    int(TotalStatus.NG): "NG",
    int(TotalStatus.NOT_EVALUATED): "Not judged: a check could not run",
    int(TotalStatus.TIMEOUT): "Time limit exceeded",
    int(TotalStatus.ABORTED): "Inspection aborted",
    int(TotalStatus.TEST): "Test result",
    int(TotalStatus.CHALLENGE_FAIL): "Challenge part judged wrong",
}
FLAG_WORDS = {"production": "Production", "test": "Test", "challenge": "Challenge parts", "all": "All results"}
WORST_N = 8


def tool_no(index: int) -> str:
    return "T" + str(index + 1).zfill(3)


class Programs:
    """Program revisions by (number, revision), read once per report; a missing program never breaks the report."""

    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self._cache: dict[tuple[int, int], Any] = {}

    def get(self, number: int, revision: int) -> Any:
        key = (int(number), int(revision))
        if key not in self._cache:
            try:
                self._cache[key] = self.ctx.programs.get(number, revision)
            except Exception:  # noqa: BLE001 - deleted / unreadable program: report without names and limits
                self._cache[key] = None
        return self._cache[key]

    def tool(self, number: int, revision: int, tool_id: str) -> tuple[int | None, Any]:
        prog = self.get(number, revision)
        if prog is None:
            return None, None
        for i, t in enumerate(prog.tools):
            if t.id == tool_id:
                return i, t
        return None, None

    def tool_label(self, number: int, revision: int, tool_id: str) -> str:
        i, t = self.tool(number, revision, tool_id)
        if t is None:
            return tool_id
        return f"{tool_no(i)} {t.name or t.id}"

    def name(self, number: int, revision: int) -> str:
        prog = self.get(number, revision)
        return prog.name if prog is not None else ""


def _limits(progs: Programs, g: Group) -> tuple[float | None, float | None, str, bool, bool]:
    """(lo, hi, unit, has limits, is the tool's judged value) of one value."""
    _, t = progs.tool(g.program, g.revision, g.tool)
    if t is None:
        return None, None, "", False, False
    lim = t.limits.get(g.key)
    judged = next(iter(t.limits), None) == g.key
    if lim is None:
        return None, None, "", False, judged
    return lim.lo, lim.hi, lim.unit or "", lim.lo is not None or lim.hi is not None, judged


def _cause(progs: Programs, r: Row | Count, messages: dict[int, str]) -> tuple[tuple[Any, ...], dict[str, Any]]:
    """Group key and plain words of the cause of one NG result."""
    if r.first_fail:
        i, t = progs.tool(r.program, r.revision, r.first_fail)
        code = (r.reason % 100) if r.reason else 0
        reason_text = ""
        if t is not None and code:
            reason_text = next((x.text for x in t.reasons if x.code == code), "")
        label = progs.tool_label(r.program, r.revision, r.first_fail)
        key = (r.program, r.revision, r.first_fail, code, r.total if not reason_text else 0)
        return key, {"tool_id": r.first_fail, "tool_no": tool_no(i) if i is not None else "",
                     "tool_name": (t.name or t.id) if t is not None else r.first_fail, "reason_code": r.reason,
                     "reason": reason_text, "label": label, "total": TotalStatus(r.total).name
                     if r.total in TotalStatus._value2member_map_ else str(r.total)}
    key = (r.program, r.revision, None, 0, r.total)
    words = TOTAL_WORDS.get(r.total, f"Judgement {r.total}")
    return key, {"tool_id": None, "tool_no": "", "tool_name": "", "reason_code": r.reason, "reason": "",
                 "label": words, "total": TotalStatus(r.total).name if r.total in TotalStatus._value2member_map_
                 else str(r.total)}


def cause_key(key: tuple[Any, ...]) -> str:
    """The group key of a cause as text (kept in the report so exports can name each result's cause)."""
    return "|".join("" if x is None else str(x) for x in key)


def cause_of_row(progs: Programs, r: Row, lookup: dict[str, str]) -> str:
    if r.total in OK_TOTALS:
        return ""
    key, info = _cause(progs, r, {})
    return lookup.get(cause_key(key), info["label"])


def pareto(progs: Programs, counts: list[Count], source: Any = None) -> list[dict[str, Any]]:
    groups: dict[tuple[Any, ...], dict[str, Any]] = {}
    for r in counts:
        if r.total in OK_TOTALS:
            continue
        key, info = _cause(progs, r, {})
        g = groups.get(key)
        if g is None:
            g = groups[key] = {**info, "program": r.program, "revision": r.revision, "count": 0, "example_id": 0,
                               "key": cause_key(key)}
        g["count"] += r.n
        g["example_id"] = max(g["example_id"], r.last_id)          # the newest result with this cause
    out = sorted(groups.values(), key=lambda g: (-g["count"], g["label"]))
    total = sum(g["count"] for g in out) or 1
    cum = 0
    for g in out:
        if not g["reason"] and g["tool_id"] and source is not None:
            g["reason"] = _message(source, g["example_id"], g["tool_id"])
        cum += g["count"]
        g["pct"] = 100.0 * g["count"] / total
        g["cum_pct"] = 100.0 * cum / total
        g["cause"] = g["label"] + (": " + g["reason"] if g["reason"] else
                                   (" (" + g["total"].replace("_", " ").lower() + ")" if g["tool_id"] else ""))
    return out


def _message(source: Any, rid: int, tool_id: str) -> str:
    """The failing tool's own message of an example result (first sentence), when the program names no reason."""
    station = getattr(source, "station", None)
    if station is None:
        return ""
    try:
        r = station.result(rid)
    except Exception:  # noqa: BLE001
        return ""
    t = next((t for t in r.tools if t.tool_id == tool_id), None)
    text = (t.message if t is not None else "") or ""
    text = text.split(". ")[0].strip().rstrip(".")
    return text[:90]


def values(progs: Programs, groups: list[Group], *, min_n: int = MIN_N) -> list[dict[str, Any]]:
    status = {(g.program, g.revision, g.tool): g for g in groups if g.key == ""}
    out = []
    for g in groups:
        if g.key == "" or g.n == 0:
            continue
        mean, sigma = moments(g.n, g.s1, g.s2, g.ref)
        lo, hi, unit, limited, judged = _limits(progs, g)
        i, t = progs.tool(g.program, g.revision, g.tool)
        st = status.get((g.program, g.revision, g.tool))
        out.append({
            "program": g.program, "revision": g.revision, "program_name": progs.name(g.program, g.revision),
            "tool_id": g.tool, "tool_no": tool_no(i) if i is not None else "", "index": i if i is not None else 999,
            "tool_name": (t.name or t.id) if t is not None else g.tool, "key": g.key, "unit": unit, "lo": lo,
            "hi": hi, "limited": limited, "judged": judged, "n": g.n, "mean": mean, "sigma": sigma, "min": g.min,
            "max": g.max, "ng": st.ng if st else 0, "not_run": st.not_run if st else 0,
            **capability(g.n, mean, sigma, lo, hi, min_n),
        })
    out.sort(key=lambda v: (v["program"], v["revision"], not v["limited"], v["index"], not v["judged"], v["key"]))
    return out


def hourly(rows: list[Count], tz: dt.tzinfo, window: Window, now: dt.datetime) -> list[dict[str, Any]]:
    """Parts / OK / NG per clock hour of the period (UTC hour buckets, labelled in local time)."""
    counts: dict[str, list[int]] = {}
    for r in rows:
        b = counts.setdefault(r.hour, [0, 0])
        b[0 if r.total in OK_TOTALS else 1] += r.n
    end = min(window.end, max(now, window.start))
    start = window.start.replace(minute=0, second=0, microsecond=0)
    span_h = (end - start).total_seconds() / 3600.0
    hours: list[str] = []
    if span_h <= 24 * 8:                           # every hour of a shift / day / week, also empty ones
        t = start
        while t < end:
            hours.append(t.strftime("%Y-%m-%dT%H"))
            t += dt.timedelta(hours=1)
    hours = sorted(set(hours) | set(counts))
    out = []
    for h in hours:
        ok, ng = counts.get(h, [0, 0])
        t_utc = dt.datetime.strptime(h, "%Y-%m-%dT%H").replace(tzinfo=dt.timezone.utc)
        loc = t_utc.astimezone(tz)
        out.append({"hour": t_utc.isoformat(timespec="minutes"), "label": loc.strftime("%H:00"),
                    "day": loc.strftime("%a %d"), "parts": ok + ng, "ok": ok, "ng": ng,
                    "ng_rate_pct": 100.0 * ng / (ok + ng) if ok + ng else None})
    return out


def worst(progs: Programs, source: Any, bad: list[Row], causes: dict[int, str], n: int = WORST_N) -> list[dict[str, Any]]:
    """The NG results that missed their limits the most (the newest 3000 NG results of the period are ranked).

    score = number of NG checks + how far the worst value lies outside its limits (in tolerance widths, max 10)
            + 0.5 per check that could not run."""
    if not bad:
        return []
    by_id = {r.id: r for r in bad}
    score: dict[int, float] = dict.fromkeys(by_id, 0.0)
    detail: dict[int, tuple[float, str]] = {}
    for h in source.tool_hits(list(by_id)):
        r = by_id.get(h.id)
        if r is None:
            continue
        if h.key == "":
            if h.st == 2:
                score[h.id] += 1.0
            elif h.st in (0, 3):
                score[h.id] += 0.5
            continue
        if h.v is None or h.st not in (1, 2, 4):
            continue
        _, t = progs.tool(r.program, r.revision, h.tool)
        lim = t.limits.get(h.key) if t is not None else None
        if lim is None or (lim.lo is None and lim.hi is None):
            continue
        tol = (lim.hi - lim.lo) if lim.lo is not None and lim.hi is not None else max(abs(lim.lo or lim.hi or 0.0), 1e-9)
        tol = tol if tol > 0 else 1.0
        over = max((lim.lo - h.v) if lim.lo is not None else 0.0, (h.v - lim.hi) if lim.hi is not None else 0.0, 0.0)
        if over > 0:
            x = min(10.0, over / tol)
            if x > detail.get(h.id, (-1.0, ""))[0]:
                limit = (f"{lim.lo:g} .. {lim.hi:g}" if lim.lo is not None and lim.hi is not None else
                         (f">= {lim.lo:g}" if lim.lo is not None else f"<= {lim.hi:g}"))
                detail[h.id] = (x, f"{progs.tool_label(r.program, r.revision, h.tool)} {h.key} {h.v:.4g}"
                                   f"{(' ' + lim.unit) if lim.unit else ''} (limit {limit})")
    for rid, (x, _) in detail.items():
        score[rid] += x
    ranked = sorted(by_id.values(), key=lambda r: (-score[r.id], -r.id))[:n]
    return [{"id": r.id, "ts": r.ts, "program": r.program, "revision": r.revision,
             "total": TotalStatus(r.total).name if r.total in TotalStatus._value2member_map_ else str(r.total),
             "cause": causes.get(r.id, ""), "score": round(score[r.id], 3), "detail": detail.get(r.id, (0, ""))[1],
             "roles": [x for x in r.roles.split(",") if x], "role": next((x for x in r.roles.split(",") if x), None)}
            for r in ranked]


def build(ctx: Any, source: Any, cfg: ShiftConfig, window: Window, f: Filters, *, now: dt.datetime | None = None,
          station_id: str = "", min_n: int = MIN_N) -> dict[str, Any]:
    t0 = time.perf_counter()
    now = now or dt.datetime.now(dt.timezone.utc)
    tz = cfg.tz
    data: Data = source.load(f)
    t1 = time.perf_counter()
    progs = Programs(ctx)
    counts = data.counts
    parts = sum(c.n for c in counts)
    ok = sum(c.n for c in counts if c.total in OK_TOTALS)
    split: dict[str, int] = {}
    for c in counts:
        if c.total not in OK_TOTALS:
            name = TotalStatus(c.total).name if c.total in TotalStatus._value2member_map_ else str(c.total)
            split[name] = split.get(name, 0) + c.n
    ng = parts - ok
    causes_list = pareto(progs, counts, source)
    lookup = {c["key"]: c["cause"] for c in causes_list}
    cause_of = {r.id: cause_of_row(progs, r, lookup) for r in data.ng_rows}
    cyc_n = sum(c.cyc_n for c in counts)
    cyc_max = max((c.cyc_max for c in counts if c.cyc_max is not None), default=None)
    per_prog: dict[tuple[int, int], list[int]] = {}
    for c in counts:
        p = per_prog.setdefault((c.program, c.revision), [0, 0])
        p[0 if c.total in OK_TOTALS else 1] += c.n
    hours = sorted({c.hour for c in counts})
    t2 = time.perf_counter()
    vals = values(progs, data.groups, min_n=min_n)
    worst_list = worst(progs, source, data.ng_rows, cause_of)
    t3 = time.perf_counter()
    return {
        "version": 1, "station_id": station_id, "generated_at": now.isoformat(timespec="seconds"),
        "generated_local": now.astimezone(tz).strftime("%Y-%m-%d %H:%M"), "timezone": cfg.tz_name,
        "period": window.to_dict(tz),
        "filters": {"program": f.program, "revision": f.revision, "flag": f.flag, "flag_label": FLAG_WORDS.get(f.flag, f.flag),
                    "camera": f.camera},
        "kpi": {"parts": parts, "ok": ok, "ng": ng, "ng_split": split,
                "yield_pct": 100.0 * ok / parts if parts else None, "ng_rate_pct": 100.0 * ng / parts if parts else None,
                "first_hour": hours[0] if hours else None, "last_hour": hours[-1] if hours else None},
        "cycle": {"n": cyc_n, "mean": sum(c.cyc_sum for c in counts) / cyc_n if cyc_n else None,
                  "p95": data.cycle_p95, "max": cyc_max},
        "programs": [{"program": p, "revision": v, "name": progs.name(p, v), "parts": a + b, "ok": a, "ng": b,
                      "yield_pct": 100.0 * a / (a + b) if a + b else None} for (p, v), (a, b) in sorted(per_prog.items())],
        "pareto": causes_list, "values": vals, "hourly": hourly(counts, tz, window, now), "worst": worst_list,
        "min_n": min_n, "source": data.source,
        "timings_ms": {**data.timings_ms, "load": round((t1 - t0) * 1000, 1), "figures": round((t2 - t1) * 1000, 1),
                       "values_worst": round((t3 - t2) * 1000, 1), "total": round((t3 - t0) * 1000, 1)},
    }
