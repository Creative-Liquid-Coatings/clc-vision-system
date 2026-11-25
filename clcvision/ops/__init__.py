r"""Station operations (lane OPS, 2026-11-25): keep the station running for months without an engineer.

* supervisor.py  watchdog process (scripts\start.ps1): starts the server, restarts it when it exits or stops
                 answering /api/health for 60 s, backoff 5 s / 15 s / 60 s, never two servers on the port
* serve.py       server entry used by the watchdog: rotating logs, crash dumps, ops services, staged restores
* settings.py    disk / retention / backup settings (<data_dir>/ops/settings.json)
* disk.py        disk-space guard (warning / critical; critical = station NOT READY)
* janitor.py     picture retention (hourly, low priority, never during an inspection)
* backup.py      backup / verify / preview / staged restore of programs and configuration
* health.py      the Health page and GET /api/health
* logs.py        rotating log files, last errors, faulthandler crash dumps

get_ops(ctx) returns the OpsServices of the context's data folder (one per folder, created on first use). Only the
real server (serve.py) starts the background threads; pages and tests use the same objects on demand.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

PROCESS_STARTED = time.time()

_lock = threading.Lock()
_services: dict[str, Any] = {}


def data_dir_of(ctx: Any) -> Path:
    settings = getattr(ctx, "settings", None)
    d = getattr(settings, "data_dir", None)
    if d is None:
        raise RuntimeError("no data folder configured")
    return Path(d)


def get_ops(ctx: Any) -> Any:
    """The OpsServices for ctx's data folder (created on first use; background threads only via start())."""
    from .services import OpsServices
    key = str(data_dir_of(ctx).resolve())
    with _lock:
        svc = _services.get(key)
        if svc is None:
            svc = _services[key] = OpsServices(ctx)
        else:
            svc.ctx = ctx
        return svc


def forget(ctx: Any) -> None:
    """Drop the cached services of a data folder (tests)."""
    key = str(data_dir_of(ctx).resolve())
    with _lock:
        svc = _services.pop(key, None)
    if svc is not None:
        svc.stop()
