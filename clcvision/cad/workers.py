"""CAD fits side by side in worker processes (lane SPEED3, 2026-11-25).

The 3D registration tries up to six candidate views of the drawing, one after the other: each fit renders the
model's silhouette tens of times and runs a least-squares solver - Python-heavy work that threads cannot share (the
GIL; concurrent BLAS calls also hung once). Here the independent pieces run in a small pool of worker processes and
the caller combines the results in their original order, exactly as the one-after-the-other loop would: every piece
is the same computation on the same inputs, so the outcome is identical (bench_speed3.py checks it on every stored
picture).

pmap(fn, items) == [fn(*args) for args in items]. CLCV_CAD_PROCS sets the pool size (default: half the CPU threads,
at most 6; 0 or 1 = one after the other in this process). A pool that cannot start or breaks falls back to the loop.
Workers are started with 'spawn': a script that registers drawings needs the usual if __name__ == "__main__" guard
(the station, the scripts and pytest have it).
"""
from __future__ import annotations

import atexit
import logging
import multiprocessing
import os
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from typing import Any

log = logging.getLogger(__name__)


def _env_procs() -> int:
    raw = os.environ.get("CLCV_CAD_PROCS")
    if raw is not None:
        try:
            return max(0, min(16, int(raw)))
        except ValueError:
            pass
    return max(1, min(6, (os.cpu_count() or 2) // 2))


PROCS = _env_procs()
_POOL: ProcessPoolExecutor | None = None
_LOCK = threading.Lock()
_BROKEN = False
_IN_WORKER = False


def _mark_worker() -> None:
    global _IN_WORKER
    _IN_WORKER = True
    os.environ.setdefault("OMP_NUM_THREADS", "1")


def _pool() -> ProcessPoolExecutor | None:
    global _POOL
    with _LOCK:
        owner = os.environ.get("CLCV_CAD_POOL_OWNER")
        if _BROKEN or PROCS <= 1 or _IN_WORKER or (owner and owner != str(os.getpid())):
            # a worker (or anything started by a process that owns a pool) never starts its own pool: spawn imports
            # the parent's main module in every worker, and a script without a main guard would recurse
            return None
        if _POOL is None:
            os.environ["CLCV_CAD_POOL_OWNER"] = str(os.getpid())
            _POOL = ProcessPoolExecutor(max_workers=PROCS, mp_context=multiprocessing.get_context("spawn"),
                                        initializer=_mark_worker)
        return _POOL


def shutdown() -> None:
    global _POOL
    with _LOCK:
        if _POOL is not None:
            _POOL.shutdown(wait=False, cancel_futures=True)
            _POOL = None


atexit.register(shutdown)


def pmap(fn: Callable[..., Any], items: Sequence[tuple[Any, ...]]) -> list[Any]:
    """[fn(*args) for args in items], in worker processes when there are two or more and a pool is allowed.

    fn must be a module-level function (it is sent by name). Exceptions are raised in item order, as the loop would.
    """
    global _BROKEN
    items = list(items)
    pool = _pool() if len(items) >= 2 else None
    if pool is None:
        return [fn(*args) for args in items]
    try:
        futures = [pool.submit(fn, *args) for args in items]
    except (BrokenProcessPool, RuntimeError, OSError) as exc:
        log.warning("CAD worker pool unavailable (%s): fitting one after the other", exc)
        with _LOCK:
            _BROKEN = True
        return [fn(*args) for args in items]
    out: list[Any] = []
    for fut, args in zip(futures, items, strict=True):
        try:
            out.append(fut.result())
        except BrokenProcessPool as exc:
            log.warning("CAD worker pool broke (%s): fitting one after the other", exc)
            with _LOCK:
                _BROKEN = True
            shutdown()
            out.append(fn(*args))
    return out


def warm() -> None:
    """Start the workers now (they take ~1-2 s to import numpy / OpenCV / SciPy) - e.g. when the station starts."""
    pool = _pool()
    if pool is not None:
        for f in [pool.submit(os.getpid) for _ in range(PROCS)]:
            f.result()
