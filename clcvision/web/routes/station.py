"""Station API: status, mode, software trigger, counters and the aggregated Run-screen view."""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel

from ...runtime.services import ServiceError
from ..deps import get_ctx
from ._common import log, program_or_none, require_at_least
from ._views import cycle_stats, jsonable, result_summary, result_view, station_view

router = APIRouter(prefix="/api", tags=["station"])

TRIGGER_MODES = ("test",)   # in production mode only the PLC triggers (lane 10 section 2.6.5)


class ModeBody(BaseModel):
    mode: Literal["production", "test", "run", "setup", "simulation"]   # older names accepted


class TriggerBody(BaseModel):
    test: bool = False


class TrialBody(BaseModel):
    number: int
    revision: int


@router.get("/station/status")
def status(request: Request) -> dict[str, Any]:
    return station_view(get_ctx(request).station.status())


@router.post("/station/mode")
def set_mode(body: ModeBody, request: Request) -> dict[str, Any]:
    user = require_at_least(request, "technician")
    ctx = get_ctx(request)
    ctx.station.set_mode(body.mode, user["name"])
    return station_view(ctx.station.status())


@router.post("/station/trigger")
def trigger(body: TriggerBody, request: Request) -> dict[str, Any]:
    """Software trigger for Test mode; refused in Production mode even if the service would accept it."""
    require_at_least(request, "technician")
    ctx = get_ctx(request)
    mode = station_view(ctx.station.status())["mode"]
    if mode not in TRIGGER_MODES:
        raise ServiceError("trigger_mode", "The software trigger only works in Test mode.",
                           "A technician switches the station to Test mode; in Production mode the PLC triggers.")
    result = ctx.station.trigger(source="software", test=body.test)
    return result_view(result, program_or_none(ctx, result.program_number, result.program_revision))


@router.post("/station/trial")
def start_trial(body: TrialBody, request: Request) -> dict[str, Any]:
    """Setup / trial: run one draft or verified revision on the real cameras before Quality approves it."""
    user = require_at_least(request, "engineer")
    ctx = get_ctx(request)
    fn = getattr(ctx.station, "set_trial", None)
    if not callable(fn):
        raise ServiceError("trial_unavailable", "This station does not support trials.", "Update the station runtime.")
    fn(int(body.number), int(body.revision), user["name"])
    return station_view(ctx.station.status())


@router.delete("/station/trial")
def end_trial(request: Request) -> dict[str, Any]:
    user = require_at_least(request, "technician")
    ctx = get_ctx(request)
    fn = getattr(ctx.station, "clear_trial", None)
    if callable(fn):
        fn(user["name"])
    return station_view(ctx.station.status())


@router.post("/station/reset-counters")
def reset_counters(request: Request) -> dict[str, Any]:
    user = require_at_least(request, "technician")
    ctx = get_ctx(request)
    ctx.station.reset_counters(user["name"])
    return station_view(ctx.station.status())


@router.get("/run")
def run_view(request: Request) -> dict[str, Any]:
    """Everything the Run screen needs in one round trip: status, last result with evidence, cycle statistics,
    challenge state and a short history strip. Only the station status is mandatory; the challenge block reports
    its own error so a challenge-store problem cannot blank the operator screen."""
    ctx = get_ctx(request)
    st = station_view(ctx.station.status())
    recent = ctx.station.results(limit=200)
    last = recent[0] if recent else None
    cycle = dict(st.get("cycle_ms") or {})
    if cycle.get("p50") is None or cycle.get("p95") is None:
        cycle = {**cycle_stats(recent), **{k: v for k, v in cycle.items() if v is not None}}
    try:
        challenge: Any = jsonable(ctx.challenges.status())
    except ServiceError as exc:
        challenge = {"error": exc.message, "action": exc.action}
    except Exception as exc:  # noqa: BLE001 - see docstring
        log.exception("challenge status failed")
        challenge = {"error": f"Challenge status unavailable: {exc}", "action": "Open Diagnostics."}
    return {
        "status": st,
        "result": result_view(last, program_or_none(ctx, last.program_number, last.program_revision)) if last else None,
        "cycle": cycle,
        "challenge": challenge,
        "recent": [result_summary(r) for r in recent[:16]],
    }
