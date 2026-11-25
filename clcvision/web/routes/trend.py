"""Run-screen statistics API (operation-screen pass, lane RUN, 2026-11-25): per-tool value series and statistics over the last
N results of one program revision, for the Statistics / Trend / Histogram tabs. Read-only; any signed-in role."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel

from ...runtime.services import ServiceError
from ..deps import get_ctx
from ._common import log, program_or_none, require_at_least
from ._common import active_program_key, not_found, program_or_none
from ._trend import MAX_LIMIT, tool_stats

router = APIRouter(prefix="/api", tags=["trend"])


@router.get("/stats/tools")
def stats_tools(request: Request, program: int | None = Query(None, ge=0, le=999), revision: int | None = Query(None, ge=0),
                limit: int = Query(200, ge=1, le=MAX_LIMIT)) -> dict[str, Any]:
    """program/revision default to the station's active program (a trial revision included)."""
    ctx = get_ctx(request)
    if program is None:
        key = active_program_key(ctx)
        if key is None:
            return {"program": None, "revision": None, "name": "", "limit": limit, "count": 0, "ok": 0, "ng": 0,
                    "not_evaluated": 0, "tests": 0, "ng_rate_pct": None,
                    "cycle": {"n": 0, "last": None, "avg": None, "max": None},
                    "window": {"first_id": None, "last_id": None, "since": None, "until": None}, "tools": []}
        program, revision = key
    prog = program_or_none(ctx, program, revision)
    if prog is None:
        raise not_found(f"Program No.{int(program):03d}" + (f" revision {revision}" if revision is not None else "") + " does not exist.")
    out = tool_stats(ctx, prog, prog.revision if revision is None else revision, limit)
    marker = getattr(ctx.station, "stats_cleared", None)
    out["cleared"] = marker(prog.number) if callable(marker) else None
    return out


class ClearBody(BaseModel):
    program: int | None = None


@router.post("/stats/clear")
def stats_clear(body: ClearBody, request: Request) -> dict[str, Any]:
    """Clear statistics (engineer and above, audited): the statistics, trend and histogram start again from the next
    result of this program. Stored results and their pictures are kept."""
    user = require_at_least(request, "engineer")
    ctx = get_ctx(request)
    program = body.program
    if program is None:
        key = active_program_key(ctx)
        if key is None:
            raise ServiceError("stats-no-program", "No program is selected on the station.", "Select a program first.")
        program = key[0]
    clear = getattr(ctx.station, "clear_stats", None)
    if not callable(clear):
        raise ServiceError("stats-clear-unavailable", "Clearing statistics is not available on this station.",
                           "Update the station software.")
    return {"program": int(program), "cleared": clear(int(program), user["name"])}
