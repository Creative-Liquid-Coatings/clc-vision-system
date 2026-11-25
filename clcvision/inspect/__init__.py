"""Inspect workspace (2026-11-25): look at any area of any part, as closely as the camera allows.

Shared foundation used by the analysis modules (PTZ extents and scour, part map, drawing comparison, surface defects):
- captures (clcvision.inspect.captures): pictures kept for analysis, with their artifacts;
- jobs (clcvision.inspect.jobs): slow work in the background with progress, cancel and partial results.

get_captures(ctx) / get_jobs(ctx) return the one store / job manager of an app context (one per data folder).
"""
from __future__ import annotations

import tempfile
import threading
from pathlib import Path
from typing import Any

from .captures import CaptureError, CaptureNotFound, CaptureStore
from .jobs import JobCancelled, JobContext, JobManager

__all__ = ["CaptureError", "CaptureNotFound", "CaptureStore", "JobCancelled", "JobContext", "JobManager",
           "data_dir_of", "get_captures", "get_jobs"]

_lock = threading.Lock()
_stores: dict[str, CaptureStore] = {}
_managers: dict[str, JobManager] = {}
_tmp: dict[int, str] = {}


def data_dir_of(ctx: Any) -> Path:
    """The station's data folder (a temporary folder for a context without one, e.g. some tests)."""
    settings = getattr(ctx, "settings", None)
    d = getattr(settings, "data_dir", None)
    if d:
        return Path(d)
    with _lock:
        key = id(ctx)
        if key not in _tmp:
            _tmp[key] = tempfile.mkdtemp(prefix="clcv-inspect-")
        return Path(_tmp[key])


def _key(ctx: Any) -> str:
    return str(data_dir_of(ctx).resolve())


def get_captures(ctx: Any) -> CaptureStore:
    key = _key(ctx)
    with _lock:
        store = _stores.get(key)
        if store is None:
            store = _stores[key] = CaptureStore(Path(key) / "captures")
        return store


def get_jobs(ctx: Any) -> JobManager:
    key = _key(ctx)
    with _lock:
        mgr = _managers.get(key)
        if mgr is None:
            mgr = _managers[key] = JobManager(workers=2)
        return mgr
