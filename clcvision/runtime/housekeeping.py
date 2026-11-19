"""Evidence retention and disk-space guard: a station that runs for months must never fill its disk.

Evidence (clcvision.runtime.evidence) is one lossless PNG per camera role and inspection, about 2.5 MB at 1920x1080:
1000 parts a day is 2.5 GB a day. Policy (environment, defaults in brackets):

* CLCV_KEEP_OK_DAYS [30]    evidence of OK results older than this is deleted (the result record and numbers stay)
* CLCV_KEEP_NG_DAYS [365]   evidence of NG / NOT_EVALUATED / challenge results older than this is deleted
* CLCV_TARGET_FREE_GB [10]  while free space is below this, OK evidence is deleted oldest first, never from the last
                            CLCV_PROTECT_DAYS [7] days
* CLCV_MIN_FREE_GB [2]      below this the station is Not Ready (fault 5001, StorageOK = 0 to the PLC): no evidence
                            means no pass, so the station stops cleanly before a write fails mid-shift

Housekeeper.run_once() runs at start-up and every hour in a background thread; a run that deletes anything is
audited (files, bytes, why). Only files that follow the evidence naming convention (<inspection id>_<role>.png and
_ovl.jpg inside YYYY-MM-DD folders) are touched.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import threading
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_FILE = re.compile(r"^(\d+)_.+\.(png|jpg)$", re.I)
OK_CODE = 1                       # TotalStatus.OK


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return float(default)


@dataclass
class RetentionPolicy:
    keep_ok_days: float = 30
    keep_ng_days: float = 365
    target_free_gb: float = 10
    min_free_gb: float = 2
    protect_days: float = 7

    @classmethod
    def from_env(cls) -> "RetentionPolicy":
        return cls(keep_ok_days=_env_float("CLCV_KEEP_OK_DAYS", 30), keep_ng_days=_env_float("CLCV_KEEP_NG_DAYS", 365),
                   target_free_gb=_env_float("CLCV_TARGET_FREE_GB", 10), min_free_gb=_env_float("CLCV_MIN_FREE_GB", 2),
                   protect_days=_env_float("CLCV_PROTECT_DAYS", 7))


def free_bytes(path: str | Path) -> int:
    """Free bytes on the volume that holds path (or its nearest existing parent)."""
    probe = Path(path)
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    return int(shutil.disk_usage(probe).free)


class Housekeeper:
    """Deletes expired evidence and keeps free space above the target. classify(ids) -> {id: (total code, challenge)}."""

    INTERVAL_S = 3600.0

    def __init__(self, data_dir: str | Path, classify: Callable[[list[int]], dict[int, tuple[int, bool]]], *,
                 audit: Any = None, policy: RetentionPolicy | None = None, free: Callable[[], int] | None = None,
                 today: Callable[[], date] | None = None) -> None:
        self._data_dir = Path(data_dir)
        self.root = self._data_dir / "evidence"
        self._classify = classify
        self._audit = audit
        self.policy = policy or RetentionPolicy.from_env()
        self._free = free or (lambda: free_bytes(self._data_dir))
        self._today = today or date.today
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.last: dict[str, Any] = {}

    # ------------------------------------------------------------------ one pass
    def run_once(self) -> dict[str, Any]:
        with self._lock:
            return self._run()

    def _days(self) -> list[tuple[date, Path]]:
        out: list[tuple[date, Path]] = []
        if not self.root.is_dir():
            return out
        for d in self.root.iterdir():
            if d.is_dir() and _DAY.match(d.name):
                try:
                    out.append((date.fromisoformat(d.name), d))
                except ValueError:
                    continue
        return sorted(out)

    @staticmethod
    def _files(folder: Path) -> dict[int, list[Path]]:
        by: dict[int, list[Path]] = {}
        if not folder.is_dir():
            return by
        for f in folder.iterdir():
            m = _FILE.match(f.name)
            if m and f.is_file():
                by.setdefault(int(m.group(1)), []).append(f)
        return by

    def _is_ok(self, classes: dict[int, tuple[int, bool]], iid: int) -> bool:
        total, challenge = classes.get(iid, (OK_CODE, False))      # orphan files follow the OK rule
        return int(total) == OK_CODE and not challenge

    def _run(self) -> dict[str, Any]:
        p = self.policy
        today = self._today()
        deleted = {"ok_age": 0, "ng_age": 0, "disk": 0}
        freed = 0
        days = self._days()
        for day, folder in days:                                     # 1) age limits
            age = (today - day).days
            if age <= min(p.keep_ok_days, p.keep_ng_days):
                continue
            files = self._files(folder)
            if not files:
                continue
            classes = self._classify(sorted(files))
            for iid, paths in files.items():
                ok = self._is_ok(classes, iid)
                if age > (p.keep_ok_days if ok else p.keep_ng_days):
                    freed += self._delete(paths)
                    deleted["ok_age" if ok else "ng_age"] += len(paths)
        target = p.target_free_gb * 1e9                              # 2) free-space target, oldest OK first
        if self._free() < target:
            for day, folder in days:
                if (today - day).days < p.protect_days:
                    break
                files = self._files(folder)
                classes = self._classify(sorted(files)) if files else {}
                for iid, paths in sorted(files.items()):
                    if self._is_ok(classes, iid):
                        freed += self._delete(paths)
                        deleted["disk"] += len(paths)
                if self._free() >= target * 1.05:
                    break
        for _day, folder in days:                                    # 3) tidy empty day folders
            try:
                if folder.is_dir() and not any(folder.iterdir()):
                    folder.rmdir()
            except OSError:
                pass
        free_now = self._free()
        summary = {"ts": datetime.now().isoformat(timespec="seconds"), "deleted_files": sum(deleted.values()),
                   "by_reason": deleted, "freed_mb": round(freed / 1e6, 1), "free_gb": round(free_now / 1e9, 2),
                   "low_disk": free_now < p.min_free_gb * 1e9, "policy": asdict(p)}
        self.last = summary
        if summary["deleted_files"]:
            log.info("evidence retention: deleted %d files (%.1f MB); %.1f GB free", summary["deleted_files"],
                     summary["freed_mb"], summary["free_gb"])
            if self._audit is not None:
                try:
                    self._audit.log("evidence.retention", "system", summary)
                except Exception:  # noqa: BLE001 - never let auditing stop the cleanup
                    log.exception("evidence retention: audit entry failed")
        return summary

    @staticmethod
    def _delete(paths: Iterable[Path]) -> int:
        n = 0
        for f in paths:
            try:
                size = f.stat().st_size
                f.unlink()
                n += size
            except OSError as exc:
                log.warning("evidence retention: could not delete %s: %s", f, exc)
        return n

    # ------------------------------------------------------------------ background thread
    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="clcv-housekeeping", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception:  # noqa: BLE001 - try again next hour
                log.exception("evidence retention run failed")
            self._stop.wait(self.INTERVAL_S)

    def close(self) -> None:
        self._stop.set()
        t = self._thread
        if t is not None:
            t.join(timeout=5.0)
        self._thread = None
