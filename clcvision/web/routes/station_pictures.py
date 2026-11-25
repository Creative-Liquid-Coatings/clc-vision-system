"""Station setting "Save pictures after the result" (lane SPEED2, 2026-11-25).

GET  /api/station/evidence-after            -> {"evidence_after": bool, "help": str}
POST /api/station/evidence-after {"on": bool} (engineer and above, audited station.evidence_after)

Off (default): the pictures are written before the result is published; a picture that cannot be written makes the
result NOT_EVALUATED. On: the result is published first and the pictures are written right after it; a picture that
cannot be written raises the station fault 5004 "Picture not saved" (the published result is not changed).
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel

from ...runtime.services import ServiceError
from ..deps import get_ctx
from ._common import require_at_least

router = APIRouter(prefix="/api", tags=["station"])

HELP = ("Save pictures after the result: the OK/NG result goes out first and the pictures are written right after "
        "it (faster cycle). If a picture cannot be saved, the station stops with the fault 'Picture not saved' "
        "instead of failing that part. Off: the part is NOT EVALUATED when its picture cannot be saved.")


class EvidenceAfterBody(BaseModel):
    on: bool


def _station(request: Request) -> Any:
    st = get_ctx(request).station
    if not callable(getattr(st, "evidence_after", None)) or not callable(getattr(st, "set_evidence_after", None)):
        raise ServiceError("not_available", "This station cannot save pictures after the result.",
                           "Update the station software.")
    return st


@router.get("/station/evidence-after")
def get_evidence_after(request: Request) -> dict[str, Any]:
    require_at_least(request, "operator")
    return {"evidence_after": bool(_station(request).evidence_after()), "help": HELP}


@router.post("/station/evidence-after")
def set_evidence_after(body: EvidenceAfterBody, request: Request) -> dict[str, Any]:
    user = require_at_least(request, "engineer")
    out = _station(request).set_evidence_after(bool(body.on), user["name"])
    return {**out, "help": HELP}
