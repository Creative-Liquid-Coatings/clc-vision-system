"""Report data: a compact statistics cache next to the station database, and the two report queries.

Why a cache: a stored result is the full result JSON (about 15 kB on the station, overlays included). Reading the tool
values of 100 000 results straight from that JSON means parsing 1.5 GB, far too slow for a report that must appear in
under 2 s. Results never change after they are written (ids only grow), so the values are extracted ONCE, in batches,
into data_dir/reports/stats.db:
  rv  one row per result: id, ts, program, revision, total, flags, first fail, reason code, cycle time, cameras, roles
  gd  one row per (program, revision, tool, value name) - "" is the tool's own status row; ref = a typical value
  tv  (result id, gd) -> tool status and number
The extraction runs in SQLite (json_each over the station database ATTACHed read-only), so the station's store, its
single connection and its lock are never used: a long report cannot delay an inspection.

Hourly sums are kept as well (filled in the same batch, results only ever get added):
  hr  per (UTC hour, kind, program, revision, judgement, first fail, reason, cameras): parts, newest id,
      cycle n / sum / max
  hv  per (UTC hour, kind, cameras, value group): n, sum and sum of squares around gd.ref, min, max, NG, not run
so a report reads (A) hr and (B) hv for the whole hours of its period - a few thousand rows even for a month - and
the raw rows only for the part-hours at its two ends. 100 000 results take well under a second instead of seconds of
joins over 1.6 million value rows. "cameras" is the result's role=serial list (it changes only when a camera is
swapped), so the camera filter also works on the hourly sums. Extra small queries: the cycle-time p95 (one ORDER BY
over a covering index of the period),
the newest NG results (worst pictures) and one value's points (histogram / trend).

Stations without the SQLite store (the camera-free demo app) use the GenericSource: the same numbers from
StationService.results().

The cache notices a replaced station database (the newest cached id has another timestamp in the store) and rebuilds.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import math
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..store.db import iso

log = logging.getLogger("clcvision.reports")

CACHE_FILE = "stats.db"
CACHE_VERSION = "3"
BATCH = 2000
VALID_ST = (1, 2, 4)          # ToolStatus OK, NG, REPORT_ONLY: the value means something
OK_TOTALS = (1, 7)            # TotalStatus OK, CHALLENGE_PASS

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS rv (
  id INTEGER PRIMARY KEY, ts TEXT NOT NULL, program INTEGER NOT NULL, revision INTEGER NOT NULL, total INTEGER NOT NULL,
  is_test INTEGER NOT NULL, challenge INTEGER NOT NULL, source TEXT NOT NULL DEFAULT '', first_fail TEXT,
  reason INTEGER, cycle_ms REAL, cams TEXT NOT NULL DEFAULT '', roles TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS ix_rv_ts ON rv(ts);
CREATE INDEX IF NOT EXISTS ix_rv_cycle ON rv(ts, is_test, challenge, program, revision, cams, cycle_ms);
CREATE TABLE IF NOT EXISTS gd (
  g INTEGER PRIMARY KEY, program INTEGER NOT NULL, revision INTEGER NOT NULL, tool TEXT NOT NULL, key TEXT NOT NULL,
  ref REAL, UNIQUE(program, revision, tool, key));
CREATE TABLE IF NOT EXISTS tv (id INTEGER NOT NULL, g INTEGER NOT NULL, st INTEGER, v REAL, PRIMARY KEY (id, g))
  WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS hr (
  hour TEXT NOT NULL, cls INTEGER NOT NULL, program INTEGER NOT NULL, revision INTEGER NOT NULL, total INTEGER NOT NULL,
  first_fail TEXT NOT NULL, reason INTEGER NOT NULL, cams TEXT NOT NULL, n INTEGER NOT NULL, last_id INTEGER NOT NULL,
  cyc_n INTEGER NOT NULL, cyc_sum REAL NOT NULL, cyc_max REAL,
  PRIMARY KEY (hour, cls, program, revision, total, first_fail, reason, cams)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS hv (
  hour TEXT NOT NULL, cls INTEGER NOT NULL, cams TEXT NOT NULL, g INTEGER NOT NULL, n INTEGER NOT NULL,
  s1 REAL NOT NULL, s2 REAL NOT NULL, mn REAL, mx REAL, ng INTEGER NOT NULL, nr INTEGER NOT NULL, rows INTEGER NOT NULL,
  PRIMARY KEY (hour, cls, cams, g)) WITHOUT ROWID;
"""
CLS = {"production": (0,), "test": (1,), "challenge": (2, 3), "all": (0, 1, 2, 3)}   # is_test + 2 * challenge
CACHE_VERSION = CACHE_VERSION + "-" + hashlib.sha1(_SCHEMA.encode()).hexdigest()[:10]   # any layout change rebuilds


@dataclass
class Filters:
    """What a report covers. flag: production | test | challenge | all. camera: a camera serial."""
    start: dt.datetime
    end: dt.datetime
    program: int | None = None
    revision: int | None = None
    flag: str = "production"
    camera: str | None = None

    def key(self) -> tuple[Any, ...]:
        return (iso(self.start), iso(self.end), self.program, self.revision, self.flag, self.camera)


@dataclass
class Row:
    """One result of the period (query A)."""
    id: int
    ts: str
    program: int
    revision: int
    total: int
    first_fail: str | None
    reason: int | None
    cycle_ms: float | None
    roles: str


@dataclass
class Count:
    """Results of one (UTC hour, program, revision, judgement, first fail, reason) - query A."""
    hour: str
    program: int
    revision: int
    total: int
    first_fail: str | None
    reason: int | None
    n: int
    last_id: int
    cyc_n: int = 0
    cyc_sum: float = 0.0
    cyc_max: float | None = None


@dataclass
class Group:
    """Aggregates of one (program, revision, tool, value) - key "" holds the tool's status counts (query B)."""
    program: int
    revision: int
    tool: str
    key: str
    ref: float
    n: int = 0
    s1: float = 0.0
    s2: float = 0.0
    min: float | None = None
    max: float | None = None
    ng: int = 0
    not_run: int = 0
    rows: int = 0


@dataclass
class ToolHit:
    """One tool of one NG result, for ranking the worst NG pictures."""
    id: int
    tool: str
    key: str
    st: int | None
    v: float | None


@dataclass
class Data:
    counts: list[Count]
    groups: list[Group]
    cycle_p95: float | None
    ng_rows: list[Row]                  # the newest NG results (at most NG_ROWS), oldest first
    source: str
    timings_ms: dict[str, float] = field(default_factory=dict)


NG_ROWS = 3000


def merge_groups(parts: Iterator[Group] | list[Group]) -> list[Group]:
    """Combine aggregates of the same value group (sums share the group's ref, so they simply add)."""
    out: dict[tuple[int, int, str, str], Group] = {}
    for g in parts:
        k = (g.program, g.revision, g.tool, g.key)
        m = out.get(k)
        if m is None:
            out[k] = Group(**g.__dict__)
            continue
        m.n += g.n
        m.s1 += g.s1
        m.s2 += g.s2
        m.min = g.min if m.min is None else (m.min if g.min is None else min(m.min, g.min))
        m.max = g.max if m.max is None else (m.max if g.max is None else max(m.max, g.max))
        m.ng += g.ng
        m.not_run += g.not_run
        m.rows += g.rows
    return list(out.values())


def merge_counts(parts: list[Count]) -> list[Count]:
    out: dict[tuple[Any, ...], Count] = {}
    for c in parts:
        k = (c.hour, c.program, c.revision, c.total, c.first_fail, c.reason)
        m = out.get(k)
        if m is None:
            out[k] = Count(**c.__dict__)
            continue
        m.n += c.n
        m.last_id = max(m.last_id, c.last_id)
        m.cyc_n += c.cyc_n
        m.cyc_sum += c.cyc_sum
        m.cyc_max = c.cyc_max if m.cyc_max is None else (m.cyc_max if c.cyc_max is None else max(m.cyc_max, c.cyc_max))
    return list(out.values())


def _where(f: Filters, alias: str = "rv", start: dt.datetime | None = None,
           end: dt.datetime | None = None) -> tuple[str, list[Any]]:
    w = [f"{alias}.ts >= ?", f"{alias}.ts < ?"]
    p: list[Any] = [iso(start or f.start), iso(end or f.end)]
    if f.program is not None:
        w.append(f"{alias}.program = ?")
        p.append(int(f.program))
    if f.revision is not None:
        w.append(f"{alias}.revision = ?")
        p.append(int(f.revision))
    if f.flag == "production":
        w.append(f"{alias}.is_test = 0 AND {alias}.challenge = 0")
    elif f.flag == "test":
        w.append(f"{alias}.is_test = 1 AND {alias}.challenge = 0")
    elif f.flag == "challenge":
        w.append(f"{alias}.challenge = 1")
    if f.camera:
        w.append(f"instr({alias}.cams, ?) > 0")
        p.append("=" + f.camera + ";")
    return " AND ".join(w), p


_VALID = "tv.v IS NOT NULL AND tv.st IN (1, 2, 4)"
_AGG = (f"SUM(CASE WHEN {_VALID} THEN 1 ELSE 0 END), "
        f"TOTAL(CASE WHEN {_VALID} THEN tv.v - COALESCE(gd.ref, 0) END), "
        f"TOTAL(CASE WHEN {_VALID} THEN (tv.v - COALESCE(gd.ref, 0)) * (tv.v - COALESCE(gd.ref, 0)) END), "
        f"MIN(CASE WHEN {_VALID} THEN tv.v END), MAX(CASE WHEN {_VALID} THEN tv.v END), "
        "SUM(tv.st = 2), SUM(tv.st IN (0, 3)), COUNT(*)")


def _hour_key(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H")


def _floor_hour(t: dt.datetime) -> dt.datetime:
    return t.astimezone(dt.timezone.utc).replace(minute=0, second=0, microsecond=0)


def _ceil_hour(t: dt.datetime) -> dt.datetime:
    f = _floor_hour(t)
    return f if f == t.astimezone(dt.timezone.utc) else f + dt.timedelta(hours=1)


def _hour_where(f: Filters, h0: dt.datetime, h1: dt.datetime, alias: str = "hr") -> tuple[str, list[Any]]:
    """Whole hours [h0, h1) of the hourly sums, with the kind / program / revision filters."""
    cls = CLS.get(f.flag, CLS["all"])
    w = [f"{alias}.hour >= ?", f"{alias}.hour < ?", f"{alias}.cls IN ({','.join('?' * len(cls))})"]
    p: list[Any] = [_hour_key(h0), _hour_key(h1), *cls]
    if f.camera:
        w.append(f"instr({alias}.cams, ?) > 0")
        p.append("=" + f.camera + ";")
    if alias == "hr":
        if f.program is not None:
            w.append("hr.program = ?")
            p.append(int(f.program))
        if f.revision is not None:
            w.append("hr.revision = ?")
            p.append(int(f.revision))
    else:
        if f.program is not None:
            w.append("gd.program = ?")
            p.append(int(f.program))
        if f.revision is not None:
            w.append("gd.revision = ?")
            p.append(int(f.revision))
    return " AND ".join(w), p


# ===================================================================================== SQLite cache
class StatsCache:
    """data_dir/reports/stats.db, filled from the station database (see the module docstring)."""

    def __init__(self, store_path: Path, cache_path: Path) -> None:
        self.store_path = Path(store_path)
        self.path = Path(cache_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.last_sync: dict[str, Any] = {}
        with self._connect() as c:
            c.executescript("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);")
            if self._meta(c, "version") != CACHE_VERSION:     # another layout: start over (it is only a cache)
                for t in ("rv", "gd", "tv", "hr", "hv"):
                    c.execute(f"DROP TABLE IF EXISTS {t}")
                c.executescript(_SCHEMA)
                self._reset(c)
            else:
                c.executescript(_SCHEMA)

    @contextmanager
    def _connect(self, uri: bool = False) -> Iterator[sqlite3.Connection]:
        """A short-lived connection that is always closed (Windows keeps files of open connections locked)."""
        c = sqlite3.connect(str(self.path), timeout=30.0, isolation_level=None, uri=uri, check_same_thread=False)
        try:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
            yield c
        finally:
            c.close()

    @staticmethod
    def _meta(c: sqlite3.Connection, k: str) -> str | None:
        row = c.execute("SELECT v FROM meta WHERE k = ?", (k,)).fetchone()
        return row[0] if row else None

    @staticmethod
    def _set_meta(c: sqlite3.Connection, k: str, v: Any) -> None:
        c.execute("INSERT INTO meta(k, v) VALUES(?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v", (k, str(v)))

    def _reset(self, c: sqlite3.Connection) -> None:
        c.execute("BEGIN IMMEDIATE")
        for t in ("rv", "gd", "tv", "hr", "hv", "meta"):
            c.execute(f"DELETE FROM {t}")
        self._set_meta(c, "version", CACHE_VERSION)
        self._set_meta(c, "last_id", 0)      # every id up to here is extracted
        self._set_meta(c, "check_id", 0)     # newest extracted result and its time: detects a replaced database
        self._set_meta(c, "check_ts", "")
        c.execute("COMMIT")

    # ---------------------------------------------------------------- sync
    def sync(self, max_seconds: float | None = None) -> dict[str, Any]:
        """Extract every result newer than the cache. Returns {added, last_id, behind, seconds}."""
        t0 = time.perf_counter()
        added = 0
        with self._lock, self._connect(uri=True) as c:
            c.execute("ATTACH DATABASE ? AS st", (self.store_path.resolve().as_uri() + "?mode=ro",))
            try:
                last = int(self._meta(c, "last_id") or 0)
                check = int(self._meta(c, "check_id") or 0)
                if check:
                    row = c.execute("SELECT ts FROM st.results WHERE id = ?", (check,)).fetchone()
                    if row is None or row[0] != self._meta(c, "check_ts"):
                        log.warning("report cache: the station database changed under the cache; rebuilding")
                        self._reset(c)
                        last = 0
                top = int(c.execute("SELECT COALESCE(MAX(id), 0) FROM st.results").fetchone()[0])
                if top < last:                       # fewer results than extracted: another database
                    self._reset(c)
                    last = 0
                while last < top:
                    hi = min(top, last + BATCH)
                    added += self._batch(c, last, hi)
                    last = hi
                    if max_seconds is not None and time.perf_counter() - t0 > max_seconds:
                        break
            finally:
                c.execute("DETACH DATABASE st")
        self.last_sync = {"added": added, "last_id": last, "behind": max(0, top - last),
                          "seconds": round(time.perf_counter() - t0, 3)}
        return self.last_sync

    def _batch(self, c: sqlite3.Connection, lo: int, hi: int) -> int:
        c.execute("BEGIN IMMEDIATE")
        try:
            n = c.execute(
                "INSERT OR IGNORE INTO rv(id, ts, program, revision, total, is_test, challenge, source, first_fail, "
                "reason, cycle_ms, cams, roles) "
                "SELECT r.id, r.ts, r.program, r.revision, r.total, r.is_test, r.challenge_part IS NOT NULL, r.source, "
                "r.first_fail, json_extract(r.json, '$.reason_code'), r.cycle_ms, "
                "COALESCE((SELECT group_concat(c.key || '=' || c.value, ';') FROM json_each(r.json, '$.camera_serials') c), '') "
                "|| ';', COALESCE((SELECT group_concat(e.key, ',') FROM json_each(r.json, '$.evidence') e), '') "
                "FROM st.results r WHERE r.id > ? AND r.id <= ?", (lo, hi)).rowcount
            c.execute("CREATE TEMP TABLE IF NOT EXISTS stage (id INTEGER, program INTEGER, revision INTEGER, tool TEXT, "
                      "st INTEGER, key TEXT, type TEXT, v)")
            c.execute("DELETE FROM temp.stage")
            c.execute(
                "INSERT INTO temp.stage SELECT r.id, r.program, r.revision, json_extract(t.value, '$.tool_id'), "
                "json_extract(t.value, '$.status'), v.key, v.type, v.value "
                "FROM st.results r JOIN json_each(r.json, '$.tools') t LEFT JOIN json_each(t.value, '$.values') v "
                "WHERE r.id > ? AND r.id <= ?", (lo, hi))
            c.execute("INSERT OR IGNORE INTO gd(program, revision, tool, key, ref) SELECT program, revision, tool, '', "
                      "NULL FROM temp.stage WHERE tool IS NOT NULL GROUP BY program, revision, tool")
            c.execute("INSERT OR IGNORE INTO gd(program, revision, tool, key, ref) SELECT program, revision, tool, key, "
                      "AVG(v) FROM temp.stage WHERE tool IS NOT NULL AND type IN ('integer', 'real') "
                      "GROUP BY program, revision, tool, key")
            c.execute("INSERT OR IGNORE INTO tv(id, g, st, v) SELECT s.id, g.g, MIN(s.st), NULL FROM temp.stage s "
                      "JOIN gd g ON g.program = s.program AND g.revision = s.revision AND g.tool = s.tool AND g.key = '' "
                      "GROUP BY s.id, g.g")
            c.execute("INSERT OR IGNORE INTO tv(id, g, st, v) SELECT s.id, g.g, s.st, s.v FROM temp.stage s "
                      "JOIN gd g ON g.program = s.program AND g.revision = s.revision AND g.tool = s.tool AND g.key = s.key "
                      "WHERE s.type IN ('integer', 'real')")
            c.execute("DELETE FROM temp.stage")
            c.execute(
                "INSERT INTO hr(hour, cls, program, revision, total, first_fail, reason, cams, n, last_id, cyc_n, "
                "cyc_sum, cyc_max) SELECT substr(ts, 1, 13), is_test + 2 * challenge, program, revision, total, "
                "COALESCE(first_fail, ''), COALESCE(reason, -1), cams, COUNT(*), MAX(id), COUNT(cycle_ms), "
                "TOTAL(cycle_ms), MAX(cycle_ms) FROM rv WHERE id > ? AND id <= ? GROUP BY 1, 2, 3, 4, 5, 6, 7, 8 "
                "ON CONFLICT(hour, cls, program, revision, total, first_fail, reason, cams) DO UPDATE SET "
                "n = n + excluded.n, "
                "last_id = max(last_id, excluded.last_id), cyc_n = cyc_n + excluded.cyc_n, "
                "cyc_sum = cyc_sum + excluded.cyc_sum, "
                "cyc_max = max(COALESCE(cyc_max, excluded.cyc_max), COALESCE(excluded.cyc_max, cyc_max))", (lo, hi))
            c.execute(
                "INSERT INTO hv(hour, cls, cams, g, n, s1, s2, mn, mx, ng, nr, rows) "
                "SELECT substr(rv.ts, 1, 13), rv.is_test + 2 * rv.challenge, rv.cams, tv.g, " + _AGG +
                " FROM tv JOIN rv ON rv.id = tv.id JOIN gd ON gd.g = tv.g WHERE tv.id > ? AND tv.id <= ? "
                "GROUP BY 1, 2, 3, 4 ON CONFLICT(hour, cls, cams, g) DO UPDATE SET n = n + excluded.n, "
                "s1 = s1 + excluded.s1, "
                "s2 = s2 + excluded.s2, mn = min(COALESCE(mn, excluded.mn), COALESCE(excluded.mn, mn)), "
                "mx = max(COALESCE(mx, excluded.mx), COALESCE(excluded.mx, mx)), ng = ng + excluded.ng, "
                "nr = nr + excluded.nr, rows = rows + excluded.rows", (lo, hi))
            newest = c.execute("SELECT id, ts FROM st.results WHERE id <= ? ORDER BY id DESC LIMIT 1", (hi,)).fetchone()
            self._set_meta(c, "last_id", hi)
            if newest is not None:
                self._set_meta(c, "check_id", int(newest[0]))
                self._set_meta(c, "check_ts", newest[1])
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise
        return int(n or 0)

    # ---------------------------------------------------------------- queries
    def load(self, f: Filters) -> Data:
        """Query A (results per hour / judgement / cause) and B (value aggregates), see the module docstring."""
        t0 = time.perf_counter()
        h0 = _ceil_hour(f.start)
        h1 = _floor_hour(f.end)
        use_hours = h0 < h1
        edges = [(f.start, h0), (h1, f.end)] if use_hours else [(f.start, f.end)]
        edges = [(a, b) for a, b in edges if a < b]
        counts: list[Count] = []
        groups: list[Group] = []
        with self._connect() as c:
            if use_hours:
                hw, hp = _hour_where(f, h0, h1)
                counts += [Count(r[0], r[1], r[2], r[3], r[4] or None, None if r[5] == -1 else r[5], *r[6:])
                           for r in c.execute(
                               "SELECT hour, program, revision, total, first_fail, reason, SUM(n), MAX(last_id), "
                               "SUM(cyc_n), TOTAL(cyc_sum), MAX(cyc_max) FROM hr WHERE " + hw +
                               " GROUP BY hour, program, revision, total, first_fail, reason", hp)]
            for a, b in edges:
                w, p = _where(f, start=a, end=b)
                counts += [Count(*r) for r in c.execute(
                    "SELECT substr(ts, 1, 13), program, revision, total, first_fail, reason, COUNT(*), MAX(id), "
                    "COUNT(cycle_ms), TOTAL(cycle_ms), MAX(cycle_ms) FROM rv WHERE " + w +
                    " GROUP BY 1, 2, 3, 4, 5, 6", p)]
            t1 = time.perf_counter()
            if use_hours:
                hw, hp = _hour_where(f, h0, h1, alias="hv")
                groups += [Group(*r) for r in c.execute(
                    "SELECT gd.program, gd.revision, gd.tool, gd.key, COALESCE(gd.ref, 0), SUM(hv.n), TOTAL(hv.s1), "
                    "TOTAL(hv.s2), MIN(hv.mn), MAX(hv.mx), SUM(hv.ng), SUM(hv.nr), SUM(hv.rows) FROM hv "
                    "JOIN gd ON gd.g = hv.g WHERE " + hw + " GROUP BY hv.g", hp)]
            for a, b in edges:
                w, p = _where(f, start=a, end=b)
                groups += [Group(*r) for r in c.execute(
                    "SELECT gd.program, gd.revision, gd.tool, gd.key, COALESCE(gd.ref, 0), " + _AGG +
                    " FROM rv JOIN tv ON tv.id = rv.id JOIN gd ON gd.g = tv.g WHERE " + w + " GROUP BY tv.g", p)]
            t2 = time.perf_counter()
            w, p = _where(f)
            cyc_n = sum(x.cyc_n for x in counts)
            p95 = None
            if cyc_n:
                k = max(0, math.ceil(0.95 * cyc_n) - 1)
                row = c.execute("SELECT cycle_ms FROM rv WHERE " + w + " AND cycle_ms IS NOT NULL ORDER BY cycle_ms "
                                "LIMIT 1 OFFSET ?", [*p, k]).fetchone()
                p95 = float(row[0]) if row else None
            t25 = time.perf_counter()
            ng_rows = [Row(*r) for r in c.execute(
                "SELECT id, ts, program, revision, total, first_fail, reason, cycle_ms, roles FROM rv WHERE " + w +
                " AND total NOT IN (1, 7) ORDER BY id DESC LIMIT ?", [*p, NG_ROWS])]
            ng_rows.reverse()
        t3 = time.perf_counter()
        return Data(merge_counts(counts), merge_groups(groups), p95, ng_rows, "sql" + ("+hours" if use_hours else ""),
                    {"query_results": round((t1 - t0) * 1000, 1), "query_values": round((t2 - t1) * 1000, 1),
                     "query_p95": round((t25 - t2) * 1000, 1), "query_ng": round((t3 - t25) * 1000, 1)})

    def rows(self, f: Filters) -> Iterator[Row]:
        """Every result of the period, oldest first (the results CSV)."""
        w, p = _where(f)
        with self._connect() as c:
            for r in c.execute("SELECT id, ts, program, revision, total, first_fail, reason, cycle_ms, roles FROM rv "
                               "WHERE " + w + " ORDER BY id", p):
                yield Row(*r)

    def tool_hits(self, ids: list[int]) -> list[ToolHit]:
        if not ids:
            return []
        with self._connect() as c:
            return [ToolHit(*r) for r in c.execute(
                "SELECT tv.id, gd.tool, gd.key, tv.st, tv.v FROM tv JOIN gd ON gd.g = tv.g "
                "WHERE tv.id IN (SELECT value FROM json_each(?))", (json.dumps([int(i) for i in ids]),))]

    def series(self, f: Filters, program: int, revision: int, tool: str, key: str) -> list[list[Any]]:
        """[[id, ts, value, tool status], ...] of one value in the period, oldest first."""
        where, params = _where(f)
        with self._connect() as c:
            return [list(r) for r in c.execute(
                "SELECT rv.id, rv.ts, tv.v, tv.st FROM gd JOIN tv ON tv.g = gd.g JOIN rv ON rv.id = tv.id "
                "WHERE gd.program = ? AND gd.revision = ? AND gd.tool = ? AND gd.key = ? AND tv.v IS NOT NULL "
                "AND tv.st IN (1, 2, 4) AND " + where + " ORDER BY rv.id", [program, revision, tool, key, *params])]

    def values_by_result(self, f: Filters) -> Iterator[tuple[int, int, str, str, float]]:
        """(result id, program, revision -> tool, value name, number) of every value in the period, by result id."""
        where, params = _where(f)
        with self._connect() as c:
            yield from c.execute(
                "SELECT rv.id, gd.program, gd.revision, gd.tool, gd.key, tv.v FROM rv JOIN tv ON tv.id = rv.id "
                "JOIN gd ON gd.g = tv.g WHERE tv.v IS NOT NULL AND " + where + " ORDER BY rv.id", params)

    def label_texts(self, f: Filters) -> dict[int, str]:
        """lane LABEL: result id -> what its label readers (label.read: values carry 'fields') read, ' | ' between
        labels - the results CSV's label_text column. Read from the station database (text is not in the cache)."""
        where, params = _where(f)
        out: dict[int, str] = {}
        with self._lock, self._connect(uri=True) as c:
            c.execute("ATTACH DATABASE ? AS st", (self.store_path.resolve().as_uri() + "?mode=ro",))
            try:
                for rid, txt in c.execute(
                        "SELECT rv.id, json_extract(t.value, '$.values.text') FROM rv JOIN st.results r ON r.id = rv.id "
                        "JOIN json_each(r.json, '$.tools') t WHERE json_extract(t.value, '$.values.fields') IS NOT NULL "
                        "AND " + where + " ORDER BY rv.id", params):
                    if txt:
                        out[int(rid)] = (out[int(rid)] + " | " if int(rid) in out else "") + str(txt)
            finally:
                c.execute("DETACH DATABASE st")
        return out

    def options(self, f: Filters) -> dict[str, Any]:
        """Programs / revisions and cameras seen in the period (all flags), for the filter lists."""
        g = Filters(f.start, f.end, flag="all")
        where, params = _where(g)
        with self._connect() as c:
            progs = [{"program": r[0], "revision": r[1], "count": r[2]} for r in c.execute(
                "SELECT program, revision, COUNT(*) FROM rv WHERE " + where + " GROUP BY program, revision "
                "ORDER BY program, revision", params)]
            cams = set()
            for (text,) in c.execute("SELECT DISTINCT cams FROM rv WHERE " + where, params):
                cams.update(p for p in (text or "").split(";") if "=" in p)
        return {"programs": progs, "cameras": _camera_list(cams)}


def _camera_list(pairs: set[str]) -> list[dict[str, str]]:
    out: dict[str, set[str]] = {}
    for p in pairs:
        role, _, serial = p.partition("=")
        if serial:
            out.setdefault(serial, set()).add(role)
    return [{"serial": s, "roles": sorted(r)} for s, r in sorted(out.items())]


# ===================================================================================== generic (no SQLite store)
class GenericSource:
    """The same Data from StationService.results() (the camera-free demo app and any non-SQLite station)."""

    MAX = 200_000

    def __init__(self, station: Any) -> None:
        self.station = station

    def _results(self, f: Filters) -> list[Any]:
        flt: dict[str, Any] = {"since": iso(f.start), "until": iso(f.end)}
        if f.program is not None:
            flt["program"] = flt["program_number"] = int(f.program)
        if f.flag in ("production", "test"):
            flt["is_test"], flt["challenge"] = f.flag == "test", False
        elif f.flag == "challenge":
            flt["challenge"] = True
        rows = self.station.results(limit=self.MAX, offset=0, filters=flt)
        lo, hi = iso(f.start), iso(f.end)
        out = []
        for r in rows:
            ts = _ts(r)
            if not lo <= ts < hi:
                continue
            if f.revision is not None and r.program_revision != f.revision:
                continue
            if f.program is not None and r.program_number != f.program:
                continue
            if f.flag == "production" and (r.is_test or r.challenge_part is not None):
                continue
            if f.flag == "test" and (not r.is_test or r.challenge_part is not None):
                continue
            if f.flag == "challenge" and r.challenge_part is None:
                continue
            if f.camera and f.camera not in (r.camera_serials or {}).values():
                continue
            out.append(r)
        return sorted(out, key=lambda r: r.inspection_id)

    def load(self, f: Filters) -> Data:
        t0 = time.perf_counter()
        results = self._results(f)
        rows = [Row(r.inspection_id, _ts(r), r.program_number, r.program_revision, int(r.total), r.first_fail,
                    r.reason_code, _cycle(r), ",".join((r.evidence or {}).keys())) for r in results]
        counts = merge_counts([Count(x.ts[:13], x.program, x.revision, x.total, x.first_fail, x.reason, 1, x.id,
                                     int(x.cycle_ms is not None), x.cycle_ms or 0.0, x.cycle_ms) for x in rows])
        groups: dict[tuple[int, int, str, str], Group] = {}
        for r in results:
            for t in r.tools:
                st = int(t.status)
                g = groups.setdefault((r.program_number, r.program_revision, t.tool_id, ""),
                                      Group(r.program_number, r.program_revision, t.tool_id, "", 0.0))
                g.rows += 1
                g.ng += st == 2
                g.not_run += st in (0, 3)
                for k, v in (t.values or {}).items():
                    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                        continue
                    key = (r.program_number, r.program_revision, t.tool_id, str(k))
                    g2 = groups.get(key)
                    if g2 is None:
                        g2 = groups[key] = Group(*key, float(v))
                    g2.rows += 1
                    g2.ng += st == 2
                    g2.not_run += st in (0, 3)
                    if st in VALID_ST:
                        d = float(v) - g2.ref
                        g2.n += 1
                        g2.s1 += d
                        g2.s2 += d * d
                        g2.min = v if g2.min is None else min(g2.min, v)
                        g2.max = v if g2.max is None else max(g2.max, v)
        cycles = sorted(x.cycle_ms for x in rows if x.cycle_ms is not None)
        p95 = cycles[max(0, math.ceil(0.95 * len(cycles)) - 1)] if cycles else None
        ng_rows = [x for x in rows if x.total not in OK_TOTALS][-NG_ROWS:]
        return Data(counts, list(groups.values()), p95, ng_rows, "generic",
                    {"query_results": round((time.perf_counter() - t0) * 1000, 1)})

    def rows(self, f: Filters) -> Iterator[Row]:
        for r in self._results(f):
            yield Row(r.inspection_id, _ts(r), r.program_number, r.program_revision, int(r.total), r.first_fail,
                      r.reason_code, _cycle(r), ",".join((r.evidence or {}).keys()))

    def tool_hits(self, ids: list[int]) -> list[ToolHit]:
        out = []
        for rid in ids:
            try:
                r = self.station.result(rid)
            except Exception:  # noqa: BLE001 - a missing result is left out
                continue
            for t in r.tools:
                out.append(ToolHit(rid, t.tool_id, "", int(t.status), None))
                for k, v in (t.values or {}).items():
                    if not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v):
                        out.append(ToolHit(rid, t.tool_id, str(k), int(t.status), float(v)))
        return out

    def series(self, f: Filters, program: int, revision: int, tool: str, key: str) -> list[list[Any]]:
        out = []
        for r in self._results(f):
            if r.program_number != program or r.program_revision != revision:
                continue
            for t in r.tools:
                v = (t.values or {}).get(key) if t.tool_id == tool else None
                if t.tool_id == tool and int(t.status) in VALID_ST and not isinstance(v, bool) \
                        and isinstance(v, (int, float)) and math.isfinite(v):
                    out.append([r.inspection_id, _ts(r), float(v), int(t.status)])
        return out

    def values_by_result(self, f: Filters) -> Iterator[tuple[int, int, int, str, str, float]]:
        for r in self._results(f):
            for t in r.tools:
                for k, v in (t.values or {}).items():
                    if not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v):
                        yield r.inspection_id, r.program_number, r.program_revision, t.tool_id, str(k), float(v)

    def label_texts(self, f: Filters) -> dict[int, str]:
        """lane LABEL: result id -> the text its label readers (values with 'fields') read, ' | ' between labels."""
        out: dict[int, str] = {}
        for r in self._results(f):
            texts = [str((t.values or {}).get("text")) for t in r.tools
                     if (t.values or {}).get("fields") is not None and (t.values or {}).get("text")]
            if texts:
                out[int(r.inspection_id)] = " | ".join(texts)
        return out

    def options(self, f: Filters) -> dict[str, Any]:
        results = self._results(Filters(f.start, f.end, flag="all"))
        progs: dict[tuple[int, int], int] = {}
        cams: set[str] = set()
        for r in results:
            progs[(r.program_number, r.program_revision)] = progs.get((r.program_number, r.program_revision), 0) + 1
            cams.update(f"{k}={v}" for k, v in (r.camera_serials or {}).items())
        return {"programs": [{"program": p, "revision": v, "count": n} for (p, v), n in sorted(progs.items())],
                "cameras": _camera_list(cams)}


def _ts(r: Any) -> str:
    raw = r.finished_at or r.started_at or ""
    try:
        return iso(dt.datetime.fromisoformat(raw)) if raw else ""
    except ValueError:
        return raw


def _cycle(r: Any) -> float | None:
    t = r.timings_ms or {}
    v = t.get("cycle", t.get("total"))
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None
