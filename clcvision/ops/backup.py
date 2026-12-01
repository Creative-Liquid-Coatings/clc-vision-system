"""Backup and restore of everything an engineer set up: programs (all revisions), settings, CAD library, drawings,
camera bindings and default profiles, PTZ models, paint library (+ optional reference picture library), plus an audit
export and optional result data (export only, never restored).

A backup is one zip in <data_dir>/backups: manifest.json (format, software version and commit, database schema,
station, what is inside, SHA-256 and size of every file) + db/programs.json, db/settings.json, db/audit.jsonl,
[db/results.jsonl], files/<data folder path>.

Restore is careful because it replaces the station's setup:
1. verify: refuses another backup format or database schema, a different software version line, and any file whose
   SHA-256 or size differs from the manifest (a changed byte = refused), or files the manifest does not list;
2. preview: what comes back, what changes, what goes (per program revision and per file);
3. stage: a safety backup of the current state first, then the backup is staged in <data_dir>/ops/restore-pending;
4. apply at the next start of the server (before any service opens the database or the camera files), then the
   restore is audited. Restored categories are rolled back to the backup: program revisions that are not in the
   backup are removed (they are in the safety backup), replaced folders are moved to <data_dir>/ops/replaced/<time>
   (never deleted). Station mode, counters and the audit trail are never restored.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import io
import json
import logging
import os
import re
import shutil
import sqlite3
import threading
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from .. import __version__
from ..model.program import Program
from ..model.required_checks import config_errors, required_checks
from ..runtime.services import ServiceError

log = logging.getLogger(__name__)

FORMAT = "clcv-backup"
FORMAT_VERSION = 1
DB_FILENAME = "clcvision.db"
NAME = re.compile(r"^clcv-backup-[A-Za-z0-9_.-]+?-\d{8}-\d{6}(?:-\d+)?-(manual|daily|safety|upload)\.zip$")
UPLOAD = re.compile(r"^[A-Za-z0-9_.() -]{1,120}\.zip$")

# category -> (data folder, label); folders are copied whole
DIRS: dict[str, tuple[str, str]] = {
    "cad": ("cad_models", "CAD library"),
    "drawings": ("drawings", "Drawings"),
    "cameras": ("fleet", "Camera bindings and default profiles"),
    "ptz": ("ptz", "PTZ camera models"),
    "paints": ("paints", "Paint library"),
    "reports": ("reports", "Report and shift settings"),
    "library": ("library", "Reference pictures (image library)"),
}
LABELS = {"programs": "Programs (all revisions)", "settings": "Station settings (shifts, policies, retention)",
          "audit": "Audit trail export (read only)", "results": "Result data, no pictures (read only)",
          **{k: v[1] for k, v in DIRS.items()}}
DEFAULT = ("programs", "settings", "cad", "drawings", "cameras", "ptz", "paints", "reports", "audit")
OPTIONAL = ("library", "results")
RESTORABLE = ("programs", "settings", "cad", "drawings", "cameras", "ptz", "paints", "reports", "library")
OPS_FILES = ("ops/settings.json", "ops/pins.json")
# station state that a restore must never bring back (mode: a restore never switches to Production)
KV_SKIP = frozenset({"audit.head", "seq.inspection_id", "station.counters", "station.test_counters", "station.faults",
                     "station.trial_program", "station.stats_cleared", "challenge.last_pass", "challenge.promoted",
                     "program.last_activation", "station.mode"})
SKIP_FILES = re.compile(r"(\.tmp|\.lock|~)$|(^|/)(thumbs\.db|desktop\.ini)$", re.IGNORECASE)

_lock = threading.Lock()


# ---------------------------------------------------------------- helpers
def backups_dir(data_dir: str | Path) -> Path:
    return Path(data_dir) / "backups"


def _now() -> dt.datetime:
    return dt.datetime.now()


def software_commit() -> str | None:
    from .health import git_commit
    return git_commit()


def _version_line(v: str) -> str:
    parts = str(v or "").split(".")
    return ".".join(parts[:2])


def _ro(db: Path) -> sqlite3.Connection:
    c = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=15.0)
    c.row_factory = sqlite3.Row
    return c


def schema_of(db: Path) -> int:
    if not db.is_file():
        return 0
    with contextlib.closing(_ro(db)) as c:
        return int(c.execute("PRAGMA user_version").fetchone()[0])


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file_sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _safe_arc(name: str) -> bool:
    p = PurePosixPath(name)
    return not p.is_absolute() and ".." not in p.parts and ":" not in name and "\\" not in name


def _dir_files(data_dir: Path, folder: str) -> list[Path]:
    base = data_dir / folder
    if not base.is_dir():
        return []
    out = []
    for p in sorted(base.rglob("*")):
        rel = p.relative_to(data_dir).as_posix()
        if p.is_file() and not SKIP_FILES.search(rel):
            out.append(p)
    return out


# ---------------------------------------------------------------- reading the database
def _db_export(db: Path, categories: set[str]) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    if not db.is_file():
        return out
    with contextlib.closing(_ro(db)) as c:
        c.execute("BEGIN")                      # one consistent snapshot of every table
        if "programs" in categories:
            rows = [dict(r) for r in c.execute("SELECT * FROM programs ORDER BY number, revision")]
            out["db/programs.json"] = json.dumps(rows, indent=0, ensure_ascii=False).encode("utf-8")
        if "settings" in categories:
            rows = [dict(r) for r in c.execute("SELECT key, value, updated_at FROM kv ORDER BY key")]
            out["db/settings.json"] = json.dumps(rows, indent=0, ensure_ascii=False).encode("utf-8")
        if "audit" in categories:
            buf = io.StringIO()
            for r in c.execute("SELECT * FROM audit ORDER BY id"):
                buf.write(json.dumps(dict(r), ensure_ascii=False) + "\n")
            out["db/audit.jsonl"] = buf.getvalue().encode("utf-8")
        if "results" in categories:
            buf = io.StringIO()
            for r in c.execute("SELECT * FROM results ORDER BY id"):
                buf.write(json.dumps(dict(r), ensure_ascii=False) + "\n")
            out["db/results.jsonl"] = buf.getvalue().encode("utf-8")
        c.execute("COMMIT")
    return out


# ---------------------------------------------------------------- create
def create_backup(data_dir: str | Path, *, reason: str = "manual", user: str = "system", station: str = "station-1",
                  include: tuple[str, ...] | list[str] | None = None, dest: str | Path | None = None,
                  keep: int | None = None, extra_dir: str | None = None) -> dict[str, Any]:
    """Write a backup zip; returns its summary (name, path, bytes, files, sha256, categories, counts)."""
    data_dir = Path(data_dir)
    cats = set(include or DEFAULT)
    unknown = cats - set(LABELS)
    if unknown:
        raise ServiceError("bad_backup", f"Unknown backup part(s): {', '.join(sorted(unknown))}.",
                           f"Choose from: {', '.join(LABELS)}.")
    dest_dir = Path(dest) if dest else backups_dir(data_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    stamp = _now().strftime("%Y%m%d-%H%M%S")
    safe_station = re.sub(r"[^A-Za-z0-9_.-]+", "-", station or "station")[:40] or "station"
    name = f"clcv-backup-{safe_station}-{stamp}-{reason}.zip"
    path = dest_dir / name
    n = 1
    while path.exists():                    # two backups in the same second
        n += 1
        name = f"clcv-backup-{safe_station}-{stamp}-{n}-{reason}.zip"
        path = dest_dir / name
    tmp = path.with_suffix(".zip.tmp")
    db = data_dir / DB_FILENAME
    entries: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    with _lock:
        blobs = _db_export(db, cats)
        try:
            with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
                for arc, data in blobs.items():
                    zf.writestr(arc, data)
                    cat = {"db/programs.json": "programs", "db/settings.json": "settings", "db/audit.jsonl": "audit",
                           "db/results.jsonl": "results"}[arc]
                    entries.append({"path": arc, "size": len(data), "sha256": _sha(data), "category": cat})
                if "settings" in cats:
                    for rel in OPS_FILES:
                        p = data_dir / rel
                        if p.is_file():
                            data = p.read_bytes()
                            zf.writestr(f"files/{rel}", data)
                            entries.append({"path": f"files/{rel}", "size": len(data), "sha256": _sha(data),
                                            "category": "settings"})
                for cat, (folder, _label) in DIRS.items():
                    if cat not in cats:
                        continue
                    for p in _dir_files(data_dir, folder):
                        rel = p.relative_to(data_dir).as_posix()
                        arc = f"files/{rel}"
                        h = hashlib.sha256()
                        size = 0
                        stored = p.suffix.lower() in (".png", ".jpg", ".jpeg", ".zip", ".npz", ".gz")
                        info = zipfile.ZipInfo(arc, date_time=dt.datetime.fromtimestamp(p.stat().st_mtime).timetuple()[:6])
                        info.compress_type = zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED
                        with open(p, "rb") as src, zf.open(info, "w", force_zip64=True) as out:
                            for chunk in iter(lambda: src.read(1 << 20), b""):
                                h.update(chunk)
                                size += len(chunk)
                                out.write(chunk)
                        entries.append({"path": arc, "size": size, "sha256": h.hexdigest(), "category": cat})
                for e in entries:
                    counts[e["category"]] = counts.get(e["category"], 0) + 1
                if "programs" in cats and "db/programs.json" in blobs:
                    counts["program_revisions"] = len(json.loads(blobs["db/programs.json"]))
                manifest = {
                    "format": FORMAT, "format_version": FORMAT_VERSION, "created": _now().isoformat(timespec="seconds"),
                    "reason": reason, "user": user, "station": station, "app_version": __version__,
                    "commit": software_commit(), "schema_version": schema_of(db), "categories": sorted(cats),
                    "counts": counts, "files": entries,
                }
                zf.writestr("manifest.json", json.dumps(manifest, indent=1))
            os.replace(tmp, path)
        except BaseException:
            with contextlib.suppress(OSError):
                tmp.unlink()
            raise
    summary = {"name": path.name, "path": str(path), "bytes": path.stat().st_size, "files": len(entries),
               "sha256": _file_sha(path), "categories": sorted(cats), "counts": counts, "reason": reason,
               "created": manifest["created"], "user": user}
    if extra_dir:
        try:
            ex = Path(extra_dir)
            ex.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, ex / path.name)
            summary["extra_copy"] = str(ex / path.name)
            if keep:
                prune(ex, keep)
        except OSError as exc:
            summary["extra_error"] = f"Copy to {extra_dir} failed: {exc}"
            log.warning("backup: extra copy failed: %s", exc)
    if keep:
        summary["pruned"] = prune(dest_dir, keep)
    return summary


def prune(folder: str | Path, keep: int) -> list[str]:
    """Keep the newest 'keep' backups of each kind (daily, manual, upload) and the newest 5 safety backups."""
    folder = Path(folder)
    removed: list[str] = []
    by: dict[str, list[Path]] = {}
    for p in folder.glob("clcv-backup-*.zip"):
        m = NAME.match(p.name)
        if m:
            by.setdefault(m.group(1), []).append(p)
    for kind, items in by.items():
        limit = 5 if kind == "safety" else max(1, int(keep))
        for p in sorted(items, key=lambda x: x.name, reverse=True)[limit:]:
            with contextlib.suppress(OSError):
                p.unlink()
                removed.append(p.name)
    return removed


def list_backups(data_dir: str | Path) -> list[dict[str, Any]]:
    out = []
    for p in sorted(backups_dir(data_dir).glob("*.zip"), key=lambda x: x.stat().st_mtime, reverse=True):
        item: dict[str, Any] = {"name": p.name, "bytes": p.stat().st_size,
                                "modified": dt.datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds")}
        try:
            with zipfile.ZipFile(p) as zf:
                m = json.loads(zf.read("manifest.json"))
            item.update({k: m.get(k) for k in ("created", "reason", "user", "station", "app_version", "commit",
                                               "categories", "counts")})
            item["files"] = len(m.get("files") or [])
        except (OSError, KeyError, ValueError, zipfile.BadZipFile) as exc:
            item["problem"] = f"not a readable backup ({type(exc).__name__})"
        out.append(item)
    return out


def resolve(data_dir: str | Path, name: str) -> Path:
    if not (NAME.match(name or "") or UPLOAD.match(name or "")) or "/" in name or "\\" in name:
        raise ServiceError("bad_backup", "Unknown backup name.", "Pick a backup from the list.")
    p = backups_dir(data_dir) / name
    if not p.is_file():
        raise ServiceError("not_found", f"Backup {name} was not found.", "Refresh the list.")
    return p


# ---------------------------------------------------------------- verify / preview
def verify(path: str | Path, data_dir: str | Path | None = None) -> dict[str, Any]:
    """{ok, problems, manifest}. Refuses other formats, database schemas and software lines, and damaged files."""
    problems: list[str] = []
    manifest: dict[str, Any] = {}
    try:
        with zipfile.ZipFile(path) as zf:
            try:
                manifest = json.loads(zf.read("manifest.json"))
            except KeyError:
                return {"ok": False, "problems": ["This is not a station backup (no manifest.json)."], "manifest": {}}
            if manifest.get("format") != FORMAT:
                problems.append("This is not a station backup (unknown format).")
            if manifest.get("format_version") != FORMAT_VERSION:
                problems.append(f"Backup format version {manifest.get('format_version')} cannot be restored by this "
                                f"software (version {FORMAT_VERSION}).")
            if _version_line(manifest.get("app_version", "")) != _version_line(__version__):
                problems.append(f"Backup is from software {manifest.get('app_version')}; this station runs "
                                f"{__version__}. Restore it on the same software version.")
            if data_dir is not None:
                cur = schema_of(Path(data_dir) / DB_FILENAME)
                if cur and manifest.get("schema_version") != cur:
                    problems.append(f"Backup database schema v{manifest.get('schema_version')} differs from this "
                                    f"station's v{cur}.")
            listed = {e.get("path"): e for e in manifest.get("files") or []}
            names = set(zf.namelist()) - {"manifest.json"}
            for extra in sorted(names - set(listed)):
                problems.append(f"Damaged backup: {extra} is not listed in the manifest.")
            for arc, e in listed.items():
                if not isinstance(arc, str) or not _safe_arc(arc) or not arc.startswith(("db/", "files/")):
                    problems.append(f"Damaged backup: unsafe file name {arc!r}.")
                    continue
                if arc not in names:
                    problems.append(f"Damaged backup: {arc} is missing.")
                    continue
                h = hashlib.sha256()
                size = 0
                try:
                    with zf.open(arc) as f:
                        for chunk in iter(lambda: f.read(1 << 20), b""):
                            h.update(chunk)
                            size += len(chunk)
                except (zipfile.BadZipFile, OSError, EOFError) as exc:
                    problems.append(f"Damaged backup: {arc} cannot be read ({exc}).")
                    continue
                if h.hexdigest() != e.get("sha256") or size != e.get("size"):
                    problems.append(f"Damaged backup: {arc} does not match its checksum.")
    except (zipfile.BadZipFile, OSError) as exc:
        return {"ok": False, "problems": [f"The file is not a readable zip backup ({exc})."], "manifest": {}}
    return {"ok": not problems, "problems": problems[:50], "manifest": manifest}


def _program_label(row: dict[str, Any]) -> str:
    try:
        name = json.loads(row.get("json") or "{}").get("name") or ""
    except ValueError:
        name = ""
    return f"No.{int(row['number']):03d} rev {row['revision']}" + (f" {name}" if name else "")


def _required_restore_problems(current: Any, incoming: Any) -> list[str]:
    """A factory rollback must not erase a registered inspection requirement."""
    def latest(rows: Any) -> dict[int, Any]:
        newest: dict[int, Any] = {}
        for row in rows:
            n = row["number"]
            if n not in newest or row["revision"] > newest[n]["revision"]:
                newest[n] = row
        return newest

    new = latest(incoming)
    problems = []
    for n, row in latest(current).items():
        current_program = Program.model_validate_json(row["json"])
        previous = required_checks(current_program)
        if not previous:
            continue
        candidate = new.get(n)
        restored_program = Program.model_validate_json(candidate["json"]) if candidate else None
        restored = required_checks(restored_program) if restored_program is not None else {}
        configured = set(previous) - config_errors(current_program).keys()
        if (any(key not in restored or not restored[key].preserves(rule) for key, rule in previous.items())
                or (restored_program is not None and configured.intersection(config_errors(restored_program)))):
            problems.append(f"Backup would remove or weaken required checks for program {n}.")
    return problems


def preview(path: str | Path, data_dir: str | Path, categories: list[str] | None = None) -> dict[str, Any]:
    """What a restore would change, per category: comes_back (only in the backup), changes, goes (only on the
    station now; kept in the safety backup), same."""
    data_dir = Path(data_dir)
    v = verify(path, data_dir)
    m = v["manifest"]
    avail = [c for c in (m.get("categories") or []) if c in RESTORABLE]
    cats = [c for c in (categories or avail) if c in avail]
    out: dict[str, Any] = {"ok": v["ok"], "problems": v["problems"], "backup": Path(path).name,
                           "created": m.get("created"), "app_version": m.get("app_version"), "commit": m.get("commit"),
                           "current_commit": software_commit(), "station": m.get("station"),
                           "categories": cats, "available": avail, "changes": {}}
    if not v["ok"]:
        return out
    with zipfile.ZipFile(path) as zf:
        listed = {e["path"]: e for e in m.get("files") or []}
        if "programs" in cats:
            new = ({(int(r["number"]), int(r["revision"])): r for r in json.loads(zf.read("db/programs.json"))}
                   if "db/programs.json" in listed else {})
            cur: dict[tuple[int, int], dict[str, Any]] = {}
            db = data_dir / DB_FILENAME
            if db.is_file():
                with contextlib.closing(_ro(db)) as c:
                    cur = {(int(r["number"]), int(r["revision"])): dict(r) for r in c.execute("SELECT * FROM programs")}
            required_problems = _required_restore_problems(cur.values(), new.values())
            if required_problems:
                out["ok"] = False
                out["problems"].extend(required_problems)
                return out
            ch = {"comes_back": [], "changes": [], "goes": [], "same": 0}
            for k in sorted(set(new) | set(cur)):
                a, b = cur.get(k), new.get(k)
                if a is None:
                    ch["comes_back"].append(_program_label(b))
                elif b is None:
                    ch["goes"].append(_program_label(a))
                elif a.get("sha256") != b.get("sha256") or a.get("state") != b.get("state") \
                        or a.get("approved_sha256") != b.get("approved_sha256"):
                    ch["changes"].append(_program_label(b) + (f" ({a.get('state')} -> {b.get('state')})"
                                                              if a.get("state") != b.get("state") else ""))
                else:
                    ch["same"] += 1
            out["changes"]["programs"] = ch
        if "settings" in cats:
            rows = json.loads(zf.read("db/settings.json")) if "db/settings.json" in listed else []
            cur_kv: dict[str, str] = {}
            db = data_dir / DB_FILENAME
            if db.is_file():
                with contextlib.closing(_ro(db)) as c:
                    cur_kv = {r["key"]: r["value"] for r in c.execute("SELECT key, value FROM kv")}
            ch = {"comes_back": [], "changes": [], "goes": [], "same": 0}
            for r in rows:
                k = r["key"]
                if k in KV_SKIP:
                    continue
                if k not in cur_kv:
                    ch["comes_back"].append(k)
                elif cur_kv[k] != r["value"]:
                    ch["changes"].append(k)
                else:
                    ch["same"] += 1
            for rel in OPS_FILES:
                arc = f"files/{rel}"
                p = data_dir / rel
                if arc in listed:
                    if not p.is_file():
                        ch["comes_back"].append(rel)
                    elif _file_sha(p) != listed[arc]["sha256"]:
                        ch["changes"].append(rel)
                    else:
                        ch["same"] += 1
            out["changes"]["settings"] = ch
        for cat, (folder, _label) in DIRS.items():
            if cat not in cats:
                continue
            want = {a[len("files/"):]: e for a, e in listed.items() if e.get("category") == cat}
            have = {p.relative_to(data_dir).as_posix(): p for p in _dir_files(data_dir, folder)}
            ch = {"comes_back": [], "changes": [], "goes": [], "same": 0}
            for rel in sorted(set(want) | set(have)):
                if rel not in have:
                    ch["comes_back"].append(rel)
                elif rel not in want:
                    ch["goes"].append(rel)
                elif _file_sha(have[rel]) != want[rel]["sha256"]:
                    ch["changes"].append(rel)
                else:
                    ch["same"] += 1
            out["changes"][cat] = ch
    total = {"comes_back": 0, "changes": 0, "goes": 0, "same": 0}
    for ch in out["changes"].values():
        for k in ("comes_back", "changes", "goes"):
            total[k] += len(ch[k])
        total["same"] += ch["same"]
    out["total"] = total
    return out


# ---------------------------------------------------------------- stage / apply
def pending_dir(data_dir: str | Path) -> Path:
    return Path(data_dir) / "ops" / "restore-pending"


def pending(data_dir: str | Path) -> dict[str, Any] | None:
    p = pending_dir(data_dir) / "pending.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def stage_restore(data_dir: str | Path, path: str | Path, *, user: str, station: str = "station-1",
                  categories: list[str] | None = None, safety_include: list[str] | None = None) -> dict[str, Any]:
    """Verify, make the safety backup, and stage the restore for the next server start."""
    data_dir = Path(data_dir)
    pv = preview(path, data_dir, categories)
    if not pv["ok"]:
        raise ServiceError("backup_refused", "This backup cannot be restored: " + " ".join(pv["problems"][:3]),
                           "Use a backup made by this software version, copied without changes.")
    if not pv["categories"]:
        raise ServiceError("bad_restore", "Nothing to restore: choose at least one part.", "Tick what to restore.")
    safety_cats = sorted(set(DEFAULT) | set(pv["categories"]) | set(safety_include or []))
    safety = create_backup(data_dir, reason="safety", user=user, station=station, include=safety_cats, keep=5)
    pd = pending_dir(data_dir)
    if pd.exists():
        shutil.rmtree(pd, ignore_errors=True)
    pd.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, pd / "backup.zip")
    info = {"backup": Path(path).name, "user": user, "at": _now().isoformat(timespec="seconds"),
            "categories": pv["categories"], "safety_backup": safety["name"], "total": pv.get("total")}
    (pd / "pending.json").write_text(json.dumps(info, indent=1), encoding="utf-8")
    return {**info, "preview": pv, "safety": safety}


def cancel_pending(data_dir: str | Path) -> bool:
    pd = pending_dir(data_dir)
    if not (pd / "pending.json").exists():
        return False
    shutil.rmtree(pd, ignore_errors=True)
    return True


def result_path(data_dir: str | Path) -> Path:
    return Path(data_dir) / "ops" / "restore-result.json"


def apply_pending(data_dir: str | Path) -> dict[str, Any] | None:
    """Apply a staged restore (server start, before the runtime opens anything). Returns the result or None."""
    data_dir = Path(data_dir)
    info = pending(data_dir)
    if info is None:
        return None
    zpath = pending_dir(data_dir) / "backup.zip"
    result: dict[str, Any] = {**info, "applied_at": _now().isoformat(timespec="seconds"), "ok": False, "audited": False}
    try:
        v = verify(zpath, data_dir)
        if not v["ok"]:
            raise ServiceError("backup_refused", "Staged backup failed verification: " + " ".join(v["problems"][:3]), "")
        result["counts"] = _apply(data_dir, zpath, set(info.get("categories") or []))
        result["ok"] = True
    except Exception as exc:
        log.exception("restore failed")
        result["error"] = getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}"
    rp = result_path(data_dir)
    rp.parent.mkdir(parents=True, exist_ok=True)
    rp.write_text(json.dumps(result, indent=1), encoding="utf-8")
    shutil.rmtree(pending_dir(data_dir), ignore_errors=True)
    return result


def _apply(data_dir: Path, zpath: Path, cats: set[str]) -> dict[str, Any]:
    counts: dict[str, Any] = {}
    stamp = _now().strftime("%Y%m%d-%H%M%S")
    replaced = data_dir / "ops" / "replaced" / stamp
    with zipfile.ZipFile(zpath) as zf:
        m = json.loads(zf.read("manifest.json"))
        listed = {e["path"]: e for e in m.get("files") or []}
        if cats & {"programs", "settings"}:
            db = data_dir / DB_FILENAME
            c = sqlite3.connect(str(db), timeout=30.0, isolation_level=None)
            try:
                cols = {r[1] for r in c.execute("PRAGMA table_info(programs)")}
                c.execute("BEGIN IMMEDIATE")
                try:
                    if "programs" in cats and "db/programs.json" in listed:
                        rows = json.loads(zf.read("db/programs.json"))
                        c.row_factory = sqlite3.Row
                        problems = _required_restore_problems(c.execute("SELECT * FROM programs"), rows)
                        if problems:
                            raise ServiceError("backup_refused", " ".join(problems), "Use a backup with the required checks.")
                        c.execute("DELETE FROM programs")
                        for r in rows:
                            keys = [k for k in r if k in cols]
                            c.execute(f"INSERT INTO programs({', '.join(keys)}) VALUES ({', '.join('?' * len(keys))})",
                                      [r[k] for k in keys])
                        counts["program_revisions"] = len(rows)
                    if "settings" in cats and "db/settings.json" in listed:
                        n = 0
                        for r in json.loads(zf.read("db/settings.json")):
                            if r["key"] in KV_SKIP:
                                continue
                            c.execute("INSERT INTO kv(key, value, updated_at) VALUES(?, ?, ?) ON CONFLICT(key) DO "
                                      "UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                                      (r["key"], r["value"], r.get("updated_at") or _now().isoformat()))
                            n += 1
                        counts["settings_keys"] = n
                    c.execute("COMMIT")
                except BaseException:
                    c.execute("ROLLBACK")
                    raise
            finally:
                c.close()
        if "settings" in cats:
            for rel in OPS_FILES:
                arc = f"files/{rel}"
                if arc in listed:
                    p = data_dir / rel
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_bytes(zf.read(arc))
        for cat, (folder, _label) in DIRS.items():
            if cat not in cats:
                continue
            cur = data_dir / folder
            if cur.exists():
                replaced.mkdir(parents=True, exist_ok=True)
                shutil.move(str(cur), str(replaced / folder))
            cur.mkdir(parents=True, exist_ok=True)
            n = 0
            for arc, e in listed.items():
                if e.get("category") != cat or not _safe_arc(arc):
                    continue
                rel = arc[len("files/"):]
                target = (data_dir / rel).resolve()
                if not str(target).startswith(str(cur.resolve())):
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(arc) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
                n += 1
            counts[cat] = n
    if replaced.exists():
        counts["replaced_folder"] = str(replaced)
    return counts


def take_result_for_audit(data_dir: str | Path) -> dict[str, Any] | None:
    """The last restore result if it was not audited yet (marks it audited)."""
    rp = result_path(data_dir)
    try:
        res = json.loads(rp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if res.get("audited"):
        return None
    res["audited"] = True
    rp.write_text(json.dumps(res, indent=1), encoding="utf-8")
    return res


def last_result(data_dir: str | Path) -> dict[str, Any] | None:
    try:
        return json.loads(result_path(data_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
