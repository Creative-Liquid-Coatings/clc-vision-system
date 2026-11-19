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
        raise not_found(f"Program {number} revision {revision} does not exist.") from exc


@router.get("")
def list_programs(request: Request) -> dict[str, Any]:
    """Latest revision of every program; when the station runs an older revision it is reported alongside."""
    ctx = get_ctx(request)
    active = active_program_key(ctx)
    items = []
    for p in sorted(ctx.programs.list(), key=lambda p: p.number):
        row = program_summary(p, active)
        row["active_revision"] = active[1] if active and active[0] == p.number else None
        items.append(row)
    return {"items": items, "active": {"number": active[0], "revision": active[1]} if active else None}


@router.get("/{number}/revisions")
def revisions(number: int, request: Request) -> dict[str, Any]:
    ctx = get_ctx(request)
    active = active_program_key(ctx)
    try:
        revs = ctx.programs.revisions(number)
    except (KeyError, LookupError) as exc:
        raise not_found(f"Program {number} does not exist.") from exc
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
