"""Station-local SQLite store (lane 08 section 2.4.2: SQLite in WAL mode, one small transaction per inspection).

Design notes (why):
* One connection, check_same_thread=False, guarded by an RLock. The runtime writes from the trigger thread, the PLC
  interface and the web workers; a single serialised connection is simpler and faster than a pool for a station
  that writes a few rows per second, and WAL keeps external readers (backups, SQL browsers) unblocked.
* Autocommit connection plus explicit BEGIN IMMEDIATE transactions. transaction() can be nested: inner blocks join
  the outer one, so a service can save a program and append its audit entry atomically.
* Schema migrations are keyed by PRAGMA user_version. A database newer than this software is refused (fail closed)
  instead of being written with an older idea of the schema.
* The audit table is append-only at the database level (UPDATE/DELETE triggers abort). The hash chain in
  runtime/audit.py detects anyone who removes the triggers and edits rows anyway.
* Inspection ids come from a persisted sequence (kv "seq.inspection_id"), never reused, so evidence file names and
  the PLC's Res.InspectionID stay unique even if result rows are archived.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Any

from ..model.program import Program
from ..model.results import InspectionResult
from ..model.status import TotalStatus
from .codec import dumps, inspection_result_from_dict

SCHEMA_VERSION = 1
DB_FILENAME = "clcvision.db"
GENESIS_HASH = "0" * 64

# kv keys shared by the runtime services (one place, so lanes do not invent spellings)
KV_ACTIVE_PROGRAM = "station.active_program"      # int program number selected for the station
KV_MODE = "station.mode"                          # "production" | "test" (older run / setup / simulation are migrated)
KV_COUNTERS = "station.counters"                  # production counters
KV_TEST_COUNTERS = "station.test_counters"        # test-mode and stored-image counters (never production)
KV_FAULTS = "station.faults"                      # latched station faults
KV_LAST_ACTIVATION = "program.last_activation"    # {ts, number, revision, user}
KV_AUDIT_HEAD = "audit.head"                      # {id, hash} anchor: detects truncation of the chain
KV_RESULT_SEQ = "seq.inspection_id"

_MIGRATIONS: dict[int, str] = {
    1: """
CREATE TABLE programs (
  number INTEGER NOT NULL,
  revision INTEGER NOT NULL,
  state TEXT NOT NULL,
  json TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  signature INTEGER NOT NULL,
  author TEXT NOT NULL DEFAULT '',
  editors TEXT NOT NULL DEFAULT '[]',
  approved_by TEXT,
  approved_at TEXT,
  approved_sha256 TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (number, revision)
);
CREATE UNIQUE INDEX ux_programs_one_active ON programs(number) WHERE state = 'active';
CREATE TABLE results (
  id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL,
  program INTEGER NOT NULL,
  revision INTEGER NOT NULL,
  signature INTEGER NOT NULL,
  total INTEGER NOT NULL,
  is_test INTEGER NOT NULL DEFAULT 0,
  challenge_part TEXT,
  source TEXT NOT NULL DEFAULT '',
  part_seq INTEGER NOT NULL DEFAULT 0,
  first_fail TEXT,
  cycle_ms REAL,
  json TEXT NOT NULL
);
CREATE INDEX ix_results_ts ON results(ts);
CREATE INDEX ix_results_program_ts ON results(program, ts);
CREATE INDEX ix_results_total_ts ON results(total, ts);
CREATE TABLE audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  user TEXT NOT NULL,
  event TEXT NOT NULL,
  details_json TEXT NOT NULL,
  prev_hash TEXT NOT NULL,
  hash TEXT NOT NULL
);
CREATE TRIGGER audit_no_update BEFORE UPDATE ON audit BEGIN SELECT RAISE(ABORT, 'audit trail is append-only'); END;
CREATE TRIGGER audit_no_delete BEFORE DELETE ON audit BEGIN SELECT RAISE(ABORT, 'audit trail is append-only'); END;
CREATE TABLE challenge_records (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  part_id TEXT NOT NULL,
  program INTEGER NOT NULL,
  revision INTEGER NOT NULL,
  signature INTEGER NOT NULL,
  user TEXT NOT NULL DEFAULT '',
  inspection_id INTEGER,
  outcome TEXT NOT NULL,
  expected_total INTEGER NOT NULL,
  actual_total INTEGER NOT NULL,
  counts INTEGER NOT NULL DEFAULT 0,
  json TEXT NOT NULL
);
CREATE INDEX ix_challenge_ts ON challenge_records(ts);
CREATE TABLE kv (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
""",
}

_KEEP = object()   # sentinel: keep the stored approved_sha256 / editors


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    """UTC ISO-8601 with milliseconds; one fixed format so text comparison orders correctly."""
    if dt.tzinfo is None:
        dt = dt.astimezone()          # naive = local wall clock
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds")


def now_iso() -> str:
    return iso(utc_now())


def parse_ts(value: Any) -> datetime | None:
    """Parse a filter/record timestamp. Naive values are local time (what operators type); dates mean midnight."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        dt = datetime.combine(value, time())
    else:
        dt = datetime.fromisoformat(str(value).strip())
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt.astimezone(timezone.utc)


def _row_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


class Store:
    """SQLite store at <data_dir>/clcvision.db. Thread-safe; every public method is atomic."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None, timeout=15.0)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._migrate()

    @classmethod
    def for_settings(cls, settings: Any) -> "Store":
        """The station database inside Settings.data_dir."""
        return cls(Path(settings.data_dir) / DB_FILENAME)

    # ------------------------------------------------------------------ plumbing
    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def schema_version(self) -> int:
        with self._lock:
            return int(self._conn.execute("PRAGMA user_version").fetchone()[0])

    def _migrate(self) -> None:
        current = self.schema_version()
        if current > SCHEMA_VERSION:
            raise RuntimeError(f"database {self.path} has schema v{current}; this software supports up to "
                               f"v{SCHEMA_VERSION}. Refusing to open it (update the software).")
        for version in sorted(v for v in _MIGRATIONS if v > current):
            script = f"BEGIN IMMEDIATE;\n{_MIGRATIONS[version]}\nPRAGMA user_version = {version};\nCOMMIT;"
            try:
                self._conn.executescript(script)
            except Exception:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Atomic block. Nested calls on the same thread join the outer transaction."""
        with self._lock:
            if self._conn.in_transaction:
                yield self._conn
                return
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    def _query(self, sql: str, params: tuple | list = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def _one(self, sql: str, params: tuple | list = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(sql, params).fetchone()

    # ------------------------------------------------------------------ kv
    def kv_get(self, key: str, default: Any = None) -> Any:
        row = self._one("SELECT value FROM kv WHERE key = ?", (key,))
        return json.loads(row["value"]) if row is not None else default

    def kv_set(self, key: str, value: Any) -> None:
        with self.transaction() as c:
            c.execute("INSERT INTO kv(key, value, updated_at) VALUES(?, ?, ?) "
                      "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                      (key, dumps(value), now_iso()))

    def kv_update(self, key: str, fn: Callable[[Any], Any], default: Any = None) -> Any:
        """Atomic read-modify-write; returns the new value."""
        with self.transaction():
            new = fn(self.kv_get(key, default))
            self.kv_set(key, new)
            return new

    # ------------------------------------------------------------------ programs
    def program_save(self, program: Program, *, approved_sha256: Any = _KEEP, editors: Any = _KEEP) -> None:
        """Insert or update one revision. sha256/signature always come from the content (never trusted input)."""
        now = now_iso()
        with self.transaction() as c:
            old = c.execute("SELECT created_at, approved_sha256, editors FROM programs WHERE number = ? AND "
                            "revision = ?", (program.number, program.revision)).fetchone()
            appr = (old["approved_sha256"] if old is not None else None) if approved_sha256 is _KEEP \
                else approved_sha256
            eds = (json.loads(old["editors"]) if old is not None else []) if editors is _KEEP else list(editors)
            c.execute(
                "INSERT INTO programs(number, revision, state, json, sha256, signature, author, editors, approved_by,"
                " approved_at, approved_sha256, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(number, revision) DO UPDATE SET state=excluded.state, json=excluded.json, "
                "sha256=excluded.sha256, signature=excluded.signature, author=excluded.author, "
                "editors=excluded.editors, approved_by=excluded.approved_by, approved_at=excluded.approved_at, "
                "approved_sha256=excluded.approved_sha256, updated_at=excluded.updated_at",
                (program.number, program.revision, program.state, program.model_dump_json(),
                 program.content_sha256(), program.plc_signature(), program.author, json.dumps(eds),
                 program.approved_by, program.approved_at, appr,
                 old["created_at"] if old is not None else now, now))

    @staticmethod
    def _program(row: sqlite3.Row | None) -> Program | None:
        return Program.model_validate_json(row["json"]) if row is not None else None

    def program_get(self, number: int, revision: int) -> Program | None:
        return self._program(self._one("SELECT json FROM programs WHERE number = ? AND revision = ?",
                                       (number, revision)))

    def program_meta(self, number: int, revision: int) -> dict[str, Any] | None:
        """Row metadata without the JSON body: state, sha256, approved_sha256, editors, timestamps."""
        row = _row_dict(self._one(
            "SELECT number, revision, state, sha256, signature, author, editors, approved_by, approved_at, "
            "approved_sha256, created_at, updated_at FROM programs WHERE number = ? AND revision = ?",
            (number, revision)))
        if row is not None:
            row["editors"] = json.loads(row["editors"] or "[]")
        return row

    def program_revisions(self, number: int) -> list[Program]:
        rows = self._query("SELECT json FROM programs WHERE number = ? ORDER BY revision", (number,))
        return [Program.model_validate_json(r["json"]) for r in rows]

    def program_latest_all(self) -> list[Program]:
        rows = self._query("SELECT p.json FROM programs p JOIN (SELECT number, MAX(revision) AS rev FROM programs "
                           "GROUP BY number) m ON p.number = m.number AND p.revision = m.rev ORDER BY p.number")
        return [Program.model_validate_json(r["json"]) for r in rows]

    def program_active(self, number: int) -> Program | None:
        return self._program(self._one("SELECT json FROM programs WHERE number = ? AND state = 'active'",
                                       (number,)))

    def program_latest(self, number: int) -> Program | None:
        return self._program(self._one("SELECT json FROM programs WHERE number = ? ORDER BY revision DESC "
                                       "LIMIT 1", (number,)))

    # ------------------------------------------------------------------ results
    def allocate_result_id(self) -> int:
        """Next inspection id: monotonic, persisted, never reused."""
        with self.transaction() as c:
            row = c.execute("SELECT MAX(id) AS m FROM results").fetchone()
            last = max(int(self.kv_get(KV_RESULT_SEQ, 0) or 0), int(row["m"] or 0))
            self.kv_set(KV_RESULT_SEQ, last + 1)
            return last + 1

    def add_result(self, result: InspectionResult) -> None:
        """Insert one result (its id must come from allocate_result_id). Duplicate ids raise IntegrityError."""
        data = result.to_dict()
        ts = result.finished_at or result.started_at or now_iso()
        cycle = result.timings_ms.get("cycle", result.timings_ms.get("total"))
        with self.transaction() as c:
            c.execute("INSERT INTO results(id, ts, program, revision, signature, total, is_test, challenge_part, "
                      "source, part_seq, first_fail, cycle_ms, json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (result.inspection_id, ts, result.program_number, result.program_revision,
                       result.program_signature, int(result.total), int(bool(result.is_test)),
                       result.challenge_part, result.source, int(result.part_seq), result.first_fail,
                       float(cycle) if cycle is not None else None, dumps(data)))

    def get_result(self, inspection_id: int) -> InspectionResult | None:
        row = self._one("SELECT json FROM results WHERE id = ?", (int(inspection_id),))
        return inspection_result_from_dict(json.loads(row["json"])) if row is not None else None

    def query_results(self, limit: int = 100, offset: int = 0,
                      filters: dict[str, Any] | None = None) -> list[InspectionResult]:
        """Newest first. filters: total (int|name|list), program (int), revision (int), source (str|list),
        since/until (ISO text, date or datetime; naive = local), is_test (bool), challenge (bool)."""
        where, params = _result_where(filters or {})
        sql = "SELECT json FROM results" + (" WHERE " + " AND ".join(where) if where else "") + \
              " ORDER BY id DESC LIMIT ? OFFSET ?"
        rows = self._query(sql, [*params, max(0, int(limit)), max(0, int(offset))])
        return [inspection_result_from_dict(json.loads(r["json"])) for r in rows]

    def count_results(self, filters: dict[str, Any] | None = None) -> int:
        where, params = _result_where(filters or {})
        row = self._one("SELECT COUNT(*) AS n FROM results" + (" WHERE " + " AND ".join(where) if where else ""),
                        params)
        return int(row["n"]) if row is not None else 0

    def result_classes(self, ids: list[int]) -> dict[int, tuple[int, bool]]:
        """inspection id -> (total code, is a challenge result) for evidence retention; unknown ids are left out."""
        out: dict[int, tuple[int, bool]] = {}
        want = [int(i) for i in ids]
        for start in range(0, len(want), 500):
            chunk = want[start:start + 500]
            rows = self._query(f"SELECT id, total, challenge_part FROM results WHERE id IN ({','.join('?' * len(chunk))})",
                               chunk)
            for r in rows:
                out[int(r["id"])] = (int(r["total"]), bool(r["challenge_part"]))
        return out

    def recent_cycle_times(self, limit: int = 200) -> list[float]:
        """Cycle times of the newest triggered (non-replay) results, oldest first, to seed statistics."""
        rows = self._query("SELECT cycle_ms FROM results WHERE cycle_ms IS NOT NULL AND source NOT IN "
                           "('replay', 'challenge-image') ORDER BY id DESC LIMIT ?", (int(limit),))
        return [float(r["cycle_ms"]) for r in reversed(rows)]

    # ------------------------------------------------------------------ audit
    def audit_append(self, ts: str, user: str, event: str, details_json: str,
                     chain: Callable[[str], str]) -> dict[str, Any]:
        """Append one entry. chain(prev_hash) -> hash runs inside the transaction, so the chain cannot fork."""
        with self.transaction() as c:
            last = c.execute("SELECT hash FROM audit ORDER BY id DESC LIMIT 1").fetchone()
            prev = last["hash"] if last is not None else GENESIS_HASH
            digest = chain(prev)
            cur = c.execute("INSERT INTO audit(ts, user, event, details_json, prev_hash, hash) VALUES(?,?,?,?,?,?)",
                            (ts, user, event, details_json, prev, digest))
            entry_id = int(cur.lastrowid)
            self.kv_set(KV_AUDIT_HEAD, {"id": entry_id, "hash": digest})
            return {"id": entry_id, "ts": ts, "user": user, "event": event, "prev_hash": prev, "hash": digest}

    def audit_recent(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self._query("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (max(0, int(limit)),))
        return [dict(r) for r in rows]

    def audit_iter(self, batch: int = 500) -> Iterator[dict[str, Any]]:
        """All entries in id order, fetched in batches (the chain can hold years of events)."""
        last_id = 0
        while True:
            rows = self._query("SELECT * FROM audit WHERE id > ? ORDER BY id LIMIT ?", (last_id, batch))
            if not rows:
                return
            for r in rows:
                yield dict(r)
            last_id = int(rows[-1]["id"])

    # ------------------------------------------------------------------ challenge records
    def challenge_add(self, record: dict[str, Any]) -> int:
        with self.transaction() as c:
            cur = c.execute(
                "INSERT INTO challenge_records(ts, part_id, program, revision, signature, user, inspection_id, "
                "outcome, expected_total, actual_total, counts, json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (record["ts"], record["part_id"], int(record["program"]), int(record["revision"]),
                 int(record["signature"]), record.get("user", ""), record.get("inspection_id"),
                 record["outcome"], int(record["expected_total"]), int(record["actual_total"]),
                 int(bool(record.get("counts"))), dumps(record)))
            return int(cur.lastrowid)

    def challenge_list(self, limit: int = 50, *, program: int | None = None, since: str | None = None,
                       counts_only: bool = False) -> list[dict[str, Any]]:
        """Newest first; each record is the stored JSON plus its row id."""
        where: list[str] = []
        params: list[Any] = []
        if program is not None:
            where.append("program = ?")
            params.append(int(program))
        if since:
            where.append("ts >= ?")
            params.append(since)
        if counts_only:
            where.append("counts = 1")
        sql = "SELECT id, json FROM challenge_records" + (" WHERE " + " AND ".join(where) if where else "") + \
              " ORDER BY id DESC LIMIT ?"
        rows = self._query(sql, [*params, max(0, int(limit))])
        out = []
        for r in rows:
            rec = json.loads(r["json"])
            rec["id"] = int(r["id"])
            out.append(rec)
        return out


def _total_codes(value: Any) -> list[int]:
    values = value if isinstance(value, (list, tuple, set)) else [value]
    codes = []
    for v in values:
        if isinstance(v, str) and not v.strip().lstrip("-").isdigit():
            codes.append(int(TotalStatus[v.strip().upper()]))
        else:
            codes.append(int(v))
    return codes


def _result_where(filters: dict[str, Any]) -> tuple[list[str], list[Any]]:
    where: list[str] = []
    params: list[Any] = []
    if filters.get("total") not in (None, "", []):
        codes = _total_codes(filters["total"])
        where.append(f"total IN ({','.join('?' * len(codes))})")
        params.extend(codes)
    if filters.get("program") not in (None, ""):
        where.append("program = ?")
        params.append(int(filters["program"]))
    if filters.get("revision") not in (None, ""):
        where.append("revision = ?")
        params.append(int(filters["revision"]))
    if filters.get("source") not in (None, "", []):
        src = filters["source"]
        srcs = [str(s) for s in src] if isinstance(src, (list, tuple, set)) else [str(src)]
        where.append(f"source IN ({','.join('?' * len(srcs))})")
        params.extend(srcs)
    since, until = parse_ts(filters.get("since")), parse_ts(filters.get("until"))
    if since is not None:
        where.append("ts >= ?")
        params.append(iso(since))
    if until is not None:
        where.append("ts <= ?")
        params.append(iso(until))
    if filters.get("is_test") is not None and filters.get("is_test") != "":
        where.append("is_test = ?")
        params.append(int(_truthy(filters["is_test"])))
    if filters.get("challenge") is not None and filters.get("challenge") != "":
        where.append("challenge_part IS NOT NULL" if _truthy(filters["challenge"]) else "challenge_part IS NULL")
    return where, params


def _truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)
