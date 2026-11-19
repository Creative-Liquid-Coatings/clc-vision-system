"""Challenge (red-rabbit) parts: IATF 16949 section 10.2.4 verification of the error-proofing."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel

from ..deps import get_ctx
from ._common import active_program_key, clean_text, require_at_least
from ._views import jsonable

router = APIRouter(prefix="/api/challenge", tags=["challenge"])


class RunBody(BaseModel):
    part_id: str
    image_id: str | None = None


@router.get("")
def overview(request: Request) -> dict[str, Any]:
    ctx = get_ctx(request)
    active = active_program_key(ctx)
    return {
        "status": jsonable(ctx.challenges.status()),
        "program": {"number": active[0], "revision": active[1]} if active else None,
        "catalogue": jsonable(ctx.challenges.catalogue(active[0])) if active else [],
        "records": jsonable(ctx.challenges.records(50)),
    }


@router.post("/run")
def run(body: RunBody, request: Request) -> dict[str, Any]:
    """Run one challenge part (live trigger, or a library image when image_id is given)."""
    user = require_at_least(request, "technician")
    part_id = clean_text(body.part_id, "part_id", max_len=40, required=True)
    image_id = clean_text(body.image_id, "image_id", max_len=200) or None
    return jsonable(get_ctx(request).challenges.run(part_id, user["name"], image_id=image_id))


@router.get("/records")
def records(request: Request, limit: int = Query(50, ge=1, le=500)) -> dict[str, Any]:
    return {"items": jsonable(get_ctx(request).challenges.records(limit))}
