"""Station batch context and advisory results; no camera or PLC writes."""
from __future__ import annotations

from typing import Annotated
import math
import statistics

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, StringConstraints

from ...runtime.quality_watch import alerts, same_cohort
from ...runtime.services import ServiceError
from ..deps import get_ctx
from ._common import program_or_none, require_at_least

router = APIRouter(prefix="/api/quality", tags=["quality"])
Text = Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)]


class Batch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job: Text = ""
    lot: Text = ""
    cell: Text = ""
    cavity: Text = ""
    shift: Text = ""


class ResponseNote(BaseModel):
    id: Annotated[str, StringConstraints(min_length=1, max_length=250)]
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]


def _snapshot(request: Request) -> dict:
    ctx = get_ctx(request)
    service = ctx.station
    if not hasattr(service, "quality_context"):
        return {"available": False, "alerts": [], "context": {}}
    latest = service.results(limit=100, filters={"challenge": False})
    rows = [r for r in latest if "cycle" in r.timings_ms and not r.challenge_part]
    first = rows[0] if rows else None
    program = program_or_none(ctx, first.program_number, first.program_revision) if first else None
    if program and program.plc_signature() != first.program_signature:
        program = None
    notes = service.quality_notes()
    return {"available": True, "context": service.quality_context(), "is_test": first.is_test if first else None,
            "alerts": [{**a, "response": notes.get(a["id"])} for a in alerts(rows, program)]}


@router.get("")
def quality_watch(request: Request) -> dict:
    return _snapshot(request)


@router.put("/context")
def set_context(body: Batch, request: Request) -> dict:
    user = require_at_least(request, "technician")
    setter = getattr(get_ctx(request).station, "set_quality_context", None)
    if setter is None:
        raise ServiceError("quality-unavailable", "Batch context is unavailable on this station.")
    return {"context": setter({k: v for k, v in body.model_dump().items() if v}, user["name"])}


@router.post("/response")
def respond(body: ResponseNote, request: Request) -> dict:
    user = require_at_least(request, "technician")
    if not any(a["id"] == body.id for a in _snapshot(request)["alerts"]):
        raise ServiceError("alert-changed", "This advisory is no longer current. Refresh the Run screen.")
    return get_ctx(request).station.acknowledge_quality_alert(body.id, body.note, user["name"])


@router.get("/cycle")
def cycle_window(request: Request, target_ms: int = Query(6000, gt=0, le=60000)) -> dict:
    """Latest comparable bench cohort. Cycle includes strict evidence saving, not API round trip."""
    rows = get_ctx(request).station.results(limit=100, filters={"challenge": False})
    timings = []
    first = None
    for row in rows:
        cycle = row.timings_ms.get("cycle")
        if cycle is None or row.challenge_part or not math.isfinite(cycle):
            continue
        if first is None:
            first = row
        elif not same_cohort(first, row):
            break
        timings.append((row.inspection_id, cycle, row.total.name))
    values = sorted(ms for _, ms, _ in timings)
    return {"target_ms": target_ms, "count": len(values),
            "p50_ms": statistics.median(values) if values else None,
            "p95_ms": values[math.ceil(0.95 * len(values)) - 1] if values else None,
            "max_ms": values[-1] if values else None,
            "over_target": sum(v > target_ms for v in values),
            "results": [{"id": i, "cycle_ms": v, "total": total} for i, v, total in timings]}
