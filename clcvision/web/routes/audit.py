"""Audit trail: hash-chain status and recent events (quality and admin)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request

from ..deps import get_ctx
from ._common import require_at_least
from ._views import jsonable

router = APIRouter(prefix="/api/audit", tags=["audit"])


@router.get("")
def overview(request: Request, limit: int = Query(200, ge=1, le=2000)) -> dict[str, Any]:
    require_at_least(request, "quality")
    ctx = get_ctx(request)
    return {"chain": jsonable(ctx.audit.verify_chain()), "events": jsonable(ctx.audit.recent(limit))}


@router.get("/verify")
def verify(request: Request) -> dict[str, Any]:
    require_at_least(request, "quality")
    return jsonable(get_ctx(request).audit.verify_chain())
