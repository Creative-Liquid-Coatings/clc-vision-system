"""Picture retention janitor: old pictures go, the result records stay.

Evidence pictures live in <data_dir>/evidence/YYYY-MM-DD/<inspection id>_<role>.png (+ _ovl.jpg). Rules (ops settings):

1. Age: OK pictures older than keep_ok_days (30), NG / not-evaluated older than keep_ng_days (180).
2. Size cap (optional picture_cap_gb): oldest first - OK pictures, then NG - until the folder is under 95 % of the cap.
3. Disk critical: oldest OK pictures first until the disk is no longer critical.
Never removed: challenge-part pictures, pinned results (<data_dir>/ops/pins.json), anything younger than protect_days
for rules 2 and 3, and anything that is not an evidence picture (reference pictures live in the image library, which
the janitor never touches).

Runs hourly in a low-priority background thread (Windows background mode: low CPU and disk priority), pauses while
an inspection runs and gives up the pass when the station stays busy, so it never slows a part down. Every removed
picture is written to the ledger <data_dir>/ops/ops.db (table removed) so the image history can say "picture removed
by retention"; a pass that removed anything is audited ("evidence.retention") with a summary.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import logging
import os
import re
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from . import disk as disk_mod
from . import settings as ops_settings

log = logging.getLogger(__name__)

_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_FILE = re.compile(r"^(\d+)_(.+?)(_ovl)?\.(png|jpg)$", re.IGNORECASE)
OK_CODE = 1
REMOVED_TEXT = "Picture removed by retention"


# ---------------------------------------------------------------- ledger
def _db(data_dir: str | Path) -> sqlite3.Connection:
    p = Path(data_dir) / "ops" / "ops.db"
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(p), timeout=10.0)
    c.execute("CREATE TABLE IF NOT EXISTS removed (inspection_id INTEGER NOT NULL, role TEXT NOT NULL, "
              "day TEXT NOT NULL, rule TEXT NOT NULL, at TEXT NOT NULL, bytes INTEGER NOT NULL DEFAULT 0, "
              "PRIMARY KEY (inspection_id, role))")
    return c


def removed_note(data_dir: str | Path, inspection_id: int) -> dict[str, Any] | None:
    """{text, at, rule, roles} when the janitor removed pictures of this inspection, else None. For the image
    history: a missing picture of a kept result row then reads 'Picture removed by retention (date)'."""
    p = Path(data_dir) / "ops" / "ops.db"
    if not p.is_file():
        return None
    try:
        with contextlib.closing(_db(data_dir)) as c:
            rows = c.execute("SELECT role, rule, at FROM removed WHERE inspection_id = ?", (int(inspection_id),)).fetchall()
    except sqlite3.Error:
        return None
    if not rows:
        return None
    at = max(r[2] for r in rows)
    return {"text": f"{REMOVED_TEXT} ({at[:10]})", "at": at, "rule": rows[0][1], "roles": sorted({r[0] for r in rows})}


def removed_count(data_dir: str | Path) -> int:
    p = Path(data_dir) / "ops" / "ops.db"
    if not p.is_file():
        return 0
    try:
        with contextlib.closing(_db(data_dir)) as c:
            return int(c.execute("SELECT COUNT(DISTINCT inspection_id) FROM removed").fetchone()[0])
    except sqlite3.Error:
        return 0


# ---------------------------------------------------------------- pins
def pins_path(data_dir: str | Path) -> Path:
    return Path(data_dir) / "ops" / "pins.json"


def load_pins(data_dir: str | Path) -> set[int]:
    try:
        raw = json.loads(pins_path(data_dir).read_text(encoding="utf-8"))
        return {int(x) for x in raw.get("ids", [])}
    except (OSError, ValueError, AttributeError, TypeError):
        return set()


def set_pin(data_dir: str | Path, inspection_id: int, pinned: bool) -> set[int]:
    ids = load_pins(data_dir)
    (ids.add if pinned else ids.discard)(int(inspection_id))
    p = pins_path(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"ids": sorted(ids)}), encoding="utf-8")
    return ids


# ---------------------------------------------------------------- scanning
def picture_stats(data_dir: str | Path) -> dict[str, Any]:
    """Count and size of the evidence picture folder (all files), oldest and newest day."""
    root = Path(data_dir) / "evidence"
    files = size = 0
    days: list[str] = []
    if root.is_dir():
        for d in root.iterdir():
            if not d.is_dir():
                continue
            if _DAY.match(d.name):
                days.append(d.name)
            with contextlib.suppress(OSError):
                for e in _scan(d):
                    files += 1
                    size += e[1]
    days.sort()
    return {"files": files, "bytes": size, "gb": round(size / 1e9, 3), "days": len(days),
            "oldest": days[0] if days else None, "newest": days[-1] if days else None}


def _scan(folder: Path) -> Iterator[tuple[str, int]]:
    with os.scandir(folder) as it:
        for e in it:
            if e.is_file():
                try:
                    yield e.name, e.stat().st_size
                except OSError:
                    continue


def _background_thread() -> None:
    """Windows: CPU and disk priority of this thread to background (THREAD_MODE_BACKGROUND_BEGIN)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        k = ctypes.windll.kernel32
        k.SetThreadPriority(k.GetCurrentThread(), 0x00010000)
    except Exception:
        log.debug("background thread priority not set", exc_info=True)


class Busy(Exception):
    """The station stayed busy: the pass stops and continues next time."""


class RetentionJanitor:
    """classify(ids) -> {id: (total code, challenge)}; busy() -> True while an inspection runs."""

    BUSY_WAIT_S = 30.0
    START_DELAY_S = 60.0

    def __init__(self, data_dir: str | Path, classify: Callable[[list[int]], dict[int, tuple[int, bool]]], *,
                 audit: Any = None, busy: Callable[[], bool] | None = None,
                 settings_fn: Callable[[], ops_settings.OpsSettings] | None = None,
                 usage_fn: Callable[[Path], tuple[int, int]] | None = None,
                 today: Callable[[], dt.date] | None = None) -> None:
        self.data_dir = Path(data_dir)
        self.root = self.data_dir / "evidence"
        self._classify = classify
        self._audit = audit
        self._busy = busy or (lambda: False)
        self._settings = settings_fn or (lambda: ops_settings.load(self.data_dir))
        self._usage = usage_fn or disk_mod.usage
        self._today = today or dt.date.today
        self._run_lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self.last: dict[str, Any] = {}
        self.next_at: float | None = None
        self.running = False

    # ------------------------------------------------------------------ one pass
    def run_once(self, trigger: str = "hourly", user: str | None = None) -> dict[str, Any]:
        """One clean-up pass. user: the person who pressed "Clean up now" (audited as that user); None = the
        hourly timer (audited as "system")."""
        if not self._run_lock.acquire(blocking=False):
            return {**self.last, "skipped": "a clean-up is already running"}
        self.running = True
        try:
            return self._run(trigger, user)
        finally:
            self.running = False
            self._run_lock.release()

    def _days(self) -> list[tuple[dt.date, Path]]:
        out: list[tuple[dt.date, Path]] = []
        if not self.root.is_dir():
            return out
        for d in self.root.iterdir():
            if d.is_dir() and _DAY.match(d.name):
                with contextlib.suppress(ValueError):
                    out.append((dt.date.fromisoformat(d.name), d))
        return sorted(out)

    @staticmethod
    def _files(folder: Path) -> dict[int, list[tuple[Path, str, int]]]:
        by: dict[int, list[tuple[Path, str, int]]] = {}
        if not folder.is_dir():
            return by
        for name, size in _scan(folder):
            m = _FILE.match(name)
            if m:
                by.setdefault(int(m.group(1)), []).append((folder / name, m.group(2), size))
        return by

    def _wait_idle(self) -> None:
        if not self._busy():
            return
        deadline = time.monotonic() + self.BUSY_WAIT_S
        while self._busy():
            if time.monotonic() > deadline or self._stop.is_set():
                raise Busy()
            time.sleep(0.1)

    def _run(self, trigger: str, user: str | None = None) -> dict[str, Any]:
        t0 = time.monotonic()
        s = self._settings()
        today = self._today()
        pins = load_pins(self.data_dir)
        counts = {"ok_age": 0, "ng_age": 0, "cap": 0, "disk": 0}
        kept = {"challenge": 0, "pinned": 0}
        state = {"freed": 0, "files": 0, "n": 0}
        ledger: list[tuple[int, str, str, str, str, int]] = []
        interrupted = None
        days = self._days()
        cache: dict[Path, tuple[dict[int, list[tuple[Path, str, int]]], dict[int, tuple[int, bool]]]] = {}

        def load(folder: Path) -> tuple[dict[int, list[tuple[Path, str, int]]], dict[int, tuple[int, bool]]]:
            if folder not in cache:
                files = self._files(folder)
                cache[folder] = (files, self._classify(sorted(files)) if files else {})
            return cache[folder]

        def kind(classes: dict[int, tuple[int, bool]], iid: int) -> str:
            if iid in pins:
                return "pinned"
            total, challenge = classes.get(iid, (OK_CODE, False))      # orphan pictures follow the OK rule
            if challenge:
                return "challenge"
            return "ok" if int(total) == OK_CODE else "ng"

        def remove(day: dt.date, iid: int, entries: list[tuple[Path, str, int]], rule: str) -> int:
            self._wait_idle()
            freed = 0
            now = dt.datetime.now().isoformat(timespec="seconds")
            for path, role, size in entries:
                try:
                    path.unlink()
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    log.warning("retention: could not remove %s: %s", path, exc)
                    continue
                freed += size
                state["files"] += 1
                if not path.name.lower().endswith("_ovl.jpg"):
                    ledger.append((iid, role, day.isoformat(), rule, now, size))
            state["freed"] += freed
            state["n"] += 1
            counts[rule] += 1
            if state["n"] % 25 == 0:
                time.sleep(0.01)                     # low priority: give the disk back to the station regularly
            return freed

        try:
            # 1) age limits
            for day, folder in days:
                age = (today - day).days
                if age <= min(s.keep_ok_days, s.keep_ng_days):
                    continue
                files, classes = load(folder)
                for iid in sorted(files):
                    k = kind(classes, iid)
                    if k in kept:
                        if age > s.keep_ok_days:
                            kept[k] += 1
                        continue
                    if age > (s.keep_ok_days if k == "ok" else s.keep_ng_days):
                        remove(day, iid, files.pop(iid), "ok_age" if k == "ok" else "ng_age")
            # 2) size cap, oldest first: OK, then NG
            if s.picture_cap_gb > 0:
                total = picture_stats(self.data_dir)["bytes"]
                cap = s.picture_cap_gb * 1e9
                for want in ("ok", "ng"):
                    if total <= cap:
                        break
                    for day, folder in days:
                        if (today - day).days < s.protect_days or total <= cap * 0.95:
                            break
                        files, classes = load(folder)
                        for iid in sorted(files):
                            if total <= cap * 0.95:
                                break
                            if kind(classes, iid) == want:
                                total -= remove(day, iid, files.pop(iid), "cap")
            # 3) disk critical: oldest OK first
            if self._disk_level(s) == "critical":
                for day, folder in days:
                    if (today - day).days < s.protect_days:
                        break
                    files, classes = load(folder)
                    for iid in sorted(files):
                        if kind(classes, iid) == "ok":
                            remove(day, iid, files.pop(iid), "disk")
                    if self._disk_level(s) != "critical":
                        break
        except Busy:
            interrupted = "the station stayed busy - continues next time"
        finally:
            self._write_ledger(ledger)
        for _day, folder in days:                    # tidy empty day folders
            with contextlib.suppress(OSError):
                if folder.is_dir() and not any(folder.iterdir()):
                    folder.rmdir()
        stats = picture_stats(self.data_dir)
        summary = {"ts": dt.datetime.now().isoformat(timespec="seconds"), "trigger": trigger,
                   "removed_results": sum(counts.values()), "removed_files": state["files"], "by_rule": counts,
                   "kept_old": kept, "freed_mb": round(state["freed"] / 1e6, 1),
                   "pictures": stats, "disk": self._disk_level(s), "seconds": round(time.monotonic() - t0, 2),
                   "interrupted": interrupted,
                   "policy": {"keep_ok_days": s.keep_ok_days, "keep_ng_days": s.keep_ng_days,
                              "picture_cap_gb": s.picture_cap_gb, "protect_days": s.protect_days}}
        self.last = summary
        if summary["removed_results"]:
            log.info("picture retention: removed %d pictures of %d results (%.1f MB)", state["files"],
                     summary["removed_results"], summary["freed_mb"])
            if self._audit is not None:
                try:
                    self._audit.log("evidence.retention", user or "system", summary)
                except Exception:
                    log.exception("picture retention: audit entry failed")
        return summary

    def _disk_level(self, s: ops_settings.OpsSettings) -> str:
        try:
            total, free = self._usage(self.data_dir)
        except OSError:
            return "unknown"
        return disk_mod.evaluate(free, total, s)["level"]

    def _write_ledger(self, rows: list[tuple[int, str, str, str, str, int]]) -> None:
        if not rows:
            return
        try:
            with contextlib.closing(_db(self.data_dir)) as c, c:
                c.executemany("INSERT OR REPLACE INTO removed(inspection_id, role, day, rule, at, bytes) "
                              "VALUES (?, ?, ?, ?, ?, ?)", rows)
        except sqlite3.Error:
            log.exception("picture retention: ledger not written")

    # ------------------------------------------------------------------ background thread
    def start(self, delay_s: float | None = None) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        first = self.START_DELAY_S if delay_s is None else delay_s
        self._thread = threading.Thread(target=self._loop, args=(first,), name="clcv-retention", daemon=True)
        self._thread.start()

    def wake(self) -> None:
        self._wake.set()

    def _loop(self, first: float) -> None:
        _background_thread()
        wait = first
        while True:
            self.next_at = time.time() + wait
            self._wake.wait(wait)
            self._wake.clear()
            if self._stop.is_set():
                return
            try:
                self.run_once("hourly")
            except Exception:
                log.exception("picture retention run failed")
            try:
                wait = max(300.0, float(self._settings().janitor_minutes) * 60.0)
            except Exception:  # noqa: BLE001
                wait = 3600.0

    def close(self) -> None:
        self._stop.set()
        self._wake.set()
        t = self._thread
        if t is not None:
            t.join(timeout=5.0)
        self._thread = None
