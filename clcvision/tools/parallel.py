"""Side-by-side evaluation of independent pieces of one tool (lane SPEED, 2026-11-25).

pmap(fn, items) == [fn(x) for x in items], with the calls spread over a small shared thread pool. Only for pure
pieces (no shared mutable state): the results are the same objects one-after-the-other evaluation gives, in the same
order, so callers that combine them in order produce identical results. OpenCV and zxing-cpp do their work outside the
GIL, so this pays for matchTemplate scores and code decodes.

A pmap inside a pmap piece runs one after the other on that worker (no pool starvation / deadlock).
CLCV_TOOL_THREADS (default 4; 1 = always one after the other).
"""
from __future__ import annotations

import os
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from typing import Any


def _env_threads() -> int:
    try:
        return max(1, min(32, int(os.environ.get("CLCV_TOOL_THREADS", "4"))))
    except ValueError:
        return 4


THREADS = _env_threads()
_POOL: ThreadPoolExecutor | None = None
_POOL_SIZE = 0
_LOCK = threading.Lock()
_LOCAL = threading.local()


def _pool() -> ThreadPoolExecutor:
    global _POOL, _POOL_SIZE
    with _LOCK:
        if _POOL is None or _POOL_SIZE != THREADS:
            _POOL, _POOL_SIZE = ThreadPoolExecutor(max_workers=THREADS, thread_name_prefix="clcv-piece"), THREADS
        return _POOL


def pmap(fn: Callable[[Any], Any], items: Iterable[Any]) -> list[Any]:
    """[fn(x) for x in items], side by side when THREADS > 1; results in the order of items; the first exception
    (in item order) is raised, as the one-after-the-other loop would."""
    items = list(items)
    if THREADS <= 1 or len(items) < 2 or getattr(_LOCAL, "inside", False):
        return [fn(x) for x in items]

    def call(x: Any) -> Any:
        _LOCAL.inside = True
        try:
            return fn(x)
        finally:
            _LOCAL.inside = False

    return list(_pool().map(call, items))

