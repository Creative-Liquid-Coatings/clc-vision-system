"""Diagnostics: 'Why not ready?' plus the health of every subsystem on one page (lane 10 section 2.6.1).

Each section is gathered independently; a failing service shows its own error instead of blanking the page,
because this is the page a technician opens when something is already wrong.
"""
from __future__ import annotations

import platform
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import cv2
import fastapi
import numpy as np
from fastapi import APIRouter, Request

from ... import __version__
from ...runtime.services import AppContext, ServiceError
from ..deps import get_ctx
from ._common import log, station_id
from ._views import jsonable, plc_view, station_view
from .cameras import binding_view

router = APIRouter(prefix="/api", tags=["diagnostics"])

DISK_WARN_PCT = 15.0
DISK_FAULT_PCT = 5.0


def disk_status(data_dir: Path | None) -> dict[str, Any]:
    """Free space where evidence is written: no evidence means no pass, so low space is a readiness problem."""
    if data_dir is None:
        return {"path": None, "ok": False, "level": "fault", "text": "No data directory configured.",
                "action": "Set CLCV_DATA to the evidence/data folder and restart."}
    probe = Path(data_dir)
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    usage = shutil.disk_usage(probe)
    free_pct = 100.0 * usage.free / usage.total if usage.total else 0.0
    level = "ok" if free_pct >= DISK_WARN_PCT else ("warn" if free_pct >= DISK_FAULT_PCT else "fault")
    action = {"ok": "", "warn": "Run archive/cleanup and check the retention policy.",
              "fault": "Free disk space now: archive evidence or replace the disk (no evidence = no pass)."}[level]
    return {"path": str(data_dir), "exists": Path(data_dir).exists(), "total_gb": round(usage.total / 1e9, 1),
            "free_gb": round(usage.free / 1e9, 1), "free_pct": round(free_pct, 1), "ok": level == "ok",
            "level": level, "action": action}


def _section(errors: dict[str, str], name: str, fn: Callable[[], Any]) -> Any:
    try:
        return fn()
    except ServiceError as exc:
        errors[name] = f"{exc.message} {exc.action}".strip()
    except Exception as exc:  # noqa: BLE001 - see module docstring
        log.exception("diagnostics section %s failed", name)
        errors[name] = f"{type(exc).__name__}: {exc}"
    return None


@router.get("/diagnostics")
def diagnostics(request: Request) -> dict[str, Any]:
    ctx: AppContext = get_ctx(request)
    errors: dict[str, str] = {}
    data_dir = getattr(ctx.settings, "data_dir", None)
    status = _section(errors, "station", lambda: station_view(ctx.station.status()))
    plc = _section(errors, "plc", lambda: plc_view(ctx.plc.snapshot()))
    return {
        "station_id": station_id(ctx),
        "station": status,
        "conditions": (status or {}).get("conditions", []),
        "drivers": _section(errors, "drivers", lambda: jsonable(ctx.fleet.drivers())),
        "cameras": _section(errors, "cameras", lambda: jsonable(ctx.fleet.cameras())),
        "bindings": _section(errors, "bindings", lambda: [binding_view(b) for b in ctx.fleet.bindings()]),
        "plc": {k: (plc or {}).get(k) for k in ("connection", "heartbeat", "owner", "fault")} if plc else None,
        "audit": _section(errors, "audit", lambda: jsonable(ctx.audit.verify_chain())),
        "challenge": _section(errors, "challenge", lambda: jsonable(ctx.challenges.status())),
        "disk": _section(errors, "disk", lambda: disk_status(Path(data_dir) if data_dir else None)),
        "versions": {"clcvision": __version__, "web": request.app.version, "python": sys.version.split()[0],
                     "numpy": np.__version__, "opencv": cv2.__version__, "fastapi": fastapi.__version__,
                     "platform": platform.platform()},
        "web": {"route_errors": list(getattr(request.app.state, "route_errors", []))},
        "errors": errors,
    }
