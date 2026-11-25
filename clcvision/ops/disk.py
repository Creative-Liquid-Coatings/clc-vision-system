"""Disk-space guard: pictures are evidence, and no evidence means no pass - so the station stops cleanly (NOT READY)
before a write fails mid-shift.

Levels (ops settings): warning below disk_warn_pct % or disk_warn_gb GB free (banner + Health yellow); critical below
disk_crit_pct % or disk_crit_gb GB free (Health red, station NOT READY with code 5001). The older CLCV_MIN_FREE_GB
variable still raises the critical limit when it is higher.
"""
from __future__ import annotations

import os
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import settings as ops_settings

CRITICAL_TEXT = "Disk almost full - free space or lower the picture retention"
CRITICAL_ACTION = ("Free space on the station disk, or lower the picture retention ('Keep OK pictures' on the Health "
                   "page): old pictures are then removed automatically and the result records stay.")
WARN_ACTION = "Free space soon, or lower the picture retention on the Health page."


def probe_path(path: str | Path) -> Path:
    p = Path(path)
    while not p.exists() and p.parent != p:
        p = p.parent
    return p


def usage(path: str | Path) -> tuple[int, int]:
    """(total, free) bytes of the volume that holds path."""
    u = shutil.disk_usage(probe_path(path))
    return int(u.total), int(u.free)


def _env_min_gb() -> float:
    try:
        return float(os.environ.get("CLCV_MIN_FREE_GB", "0") or 0)
    except ValueError:
        return 0.0


def evaluate(free: int, total: int, s: ops_settings.OpsSettings | None = None) -> dict[str, Any]:
    """Level ok / warn / critical with plain text for a volume with free of total bytes."""
    s = s or ops_settings.OpsSettings()
    free_gb = free / 1e9
    pct = 100.0 * free / total if total > 0 else 0.0
    crit_gb = max(s.disk_crit_gb, _env_min_gb())
    where = f"{free_gb:.1f} GB free of {total / 1e9:.0f} GB, {pct:.1f} %"     # QA3: no nested brackets in the banner
    if pct < s.disk_crit_pct or free_gb < crit_gb:
        level, text, action = "critical", f"{CRITICAL_TEXT} ({where}).", CRITICAL_ACTION
    elif pct < s.disk_warn_pct or free_gb < s.disk_warn_gb:
        level, text, action = "warn", f"Disk space is getting low: {where}.", WARN_ACTION
    else:
        level, text, action = "ok", f"Disk OK: {where}.", ""
    return {"level": level, "free_gb": round(free_gb, 2), "total_gb": round(total / 1e9, 1),
            "free_pct": round(pct, 1), "text": text, "action": action,
            "limits": {"warn_pct": s.disk_warn_pct, "warn_gb": s.disk_warn_gb, "crit_pct": s.disk_crit_pct,
                       "crit_gb": crit_gb}}


class DiskGuard:
    """Cached disk level of a data folder (read at most every CACHE_S)."""

    CACHE_S = 10.0

    def __init__(self, data_dir: str | Path, *, usage_fn: Callable[[Path], tuple[int, int]] | None = None,
                 settings_fn: Callable[[], ops_settings.OpsSettings] | None = None) -> None:
        self.data_dir = Path(data_dir)
        self._usage = usage_fn or usage
        self._settings = settings_fn or (lambda: ops_settings.load(self.data_dir))
        self._lock = threading.Lock()
        self._at = -1e9
        self._last: dict[str, Any] | None = None

    def status(self, *, fresh: bool = False) -> dict[str, Any]:
        with self._lock:
            if not fresh and self._last is not None and time.monotonic() - self._at < self.CACHE_S:
                return dict(self._last)
        try:
            total, free = self._usage(self.data_dir)
            out = evaluate(free, total, self._settings())
        except Exception as exc:  # noqa: BLE001 - an unreadable disk is a storage problem as well
            out = {"level": "critical", "free_gb": None, "total_gb": None, "free_pct": None,
                   "text": f"Free disk space could not be read: {exc}", "action": "Check the data folder and disk."}
        out["path"] = str(self.data_dir)
        with self._lock:
            self._last, self._at = dict(out), time.monotonic()
        return out


def readiness_text(data_dir: str | Path, free: int | None = None) -> str | None:
    """The station's NOT READY text when the disk is critical, else None (runtime/station.py hook, code 5001).
    free overrides the measured free bytes (the station reads it through runtime.housekeeping.free_bytes)."""
    total, measured = usage(data_dir)
    st = evaluate(measured if free is None else int(free), total, ops_settings.load(data_dir))
    return st["text"] if st["level"] == "critical" else None
