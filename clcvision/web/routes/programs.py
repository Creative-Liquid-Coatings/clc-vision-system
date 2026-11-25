"""Program list, revisions, approval and activation (Program Studio editing lives in studio.py, lane N4b)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from ...model.program import Program
from ...runtime.services import AppContext, ServiceError
from ..deps import get_ctx
from ._common import active_program_key, not_found, require_at_least
from ._views import program_summary

router = APIRouter(prefix="/api/programs", tags=["programs"])


def _get(ctx: AppContext, number: int, revision: int | None) -> Program:
    try:
        return ctx.programs.get(number, revision)
    except (KeyError, LookupError) as exc:
        raise not_found(f"Program No.{number:03d} revision {revision} does not exist.") from exc


@router.get("")
def list_programs(request: Request) -> dict[str, Any]:
    """Latest revision of every program; when the station runs an older revision it is reported alongside.

    During a set-up trial the station runs a draft: that revision is marked trial, and 'active' keeps meaning the
    approved, activated revisions (it showed the draft on trial as ACTIVE; night UI lane, 2026-11-22)."""
    ctx = get_ctx(request)
    running = active_program_key(ctx)
    trial = _trial_key(ctx)
    active = None if trial is not None and running == trial else running
    items = []
    for p in sorted(ctx.programs.list(), key=lambda p: p.number):
        row = program_summary(p, active)
        row["active_revision"] = active[1] if active and active[0] == p.number else None
        row["trial"] = trial == (p.number, p.revision)
        items.append(row)
    return {"items": items, "active": {"number": active[0], "revision": active[1]} if active else None,
            "trial": {"number": trial[0], "revision": trial[1]} if trial else None}


def _trial_key(ctx: Any) -> tuple[int, int] | None:
    """(number, revision) of the set-up trial the station runs, or None."""
    trial = getattr(ctx.station, "trial", None)
    try:
        t = trial() if callable(trial) else None
    except Exception:  # noqa: BLE001 - no trial information: nothing is marked as a trial
        return None
    if isinstance(t, dict) and isinstance(t.get("number"), int) and isinstance(t.get("revision"), int):
        return t["number"], t["revision"]
    return None


@router.get("/{number}/revisions")
def revisions(number: int, request: Request) -> dict[str, Any]:
    ctx = get_ctx(request)
    active = active_program_key(ctx)
    try:
        revs = ctx.programs.revisions(number)
    except (KeyError, LookupError) as exc:
        raise not_found(f"Program No.{number:03d} does not exist.") from exc
    return {"items": [program_summary(p, active) for p in sorted(revs, key=lambda p: -p.revision)]}


@router.post("/{number}/{revision}/approve")
def approve(number: int, revision: int, request: Request) -> dict[str, Any]:
    """Quality approval. The author check is repeated here (defence in depth); the service enforces it too."""
    user = require_at_least(request, "quality")
    ctx = get_ctx(request)
    program = _get(ctx, number, revision)
    if program.author and program.author.strip().lower() == user["name"].strip().lower():
        raise ServiceError("own_program", "You cannot approve a program revision you authored.",
                           "Ask another quality approver to review and approve it.")
    return program_summary(ctx.programs.approve(number, revision, user["name"]), active_program_key(ctx))


@router.post("/{number}/{revision}/activate")
def activate(number: int, revision: int, request: Request) -> dict[str, Any]:
    user = require_at_least(request, "engineer")
    ctx = get_ctx(request)
    _get(ctx, number, revision)
    activated = ctx.programs.activate(number, revision, user["name"])
    return program_summary(activated, active_program_key(ctx))
