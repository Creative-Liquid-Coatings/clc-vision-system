"""Insights and the AI interface over HTTP: why a part failed, baselines per program and check, cycle-time phases, the
AI manifest and program report, and automatic program identification (+ its auto-select-on-trigger setting).

Everything here reads the results store and stored evidence; the only write is POST /api/identify/settings (engineer,
quality for production; audited). The logic lives in clcvision/insights (pure, tested on its own); this module only
loads records, checks roles and shapes JSON/JPEG responses.
"""
from __future__ import annotations

import threading
from typing import Any

import numpy as np
from fastapi import APIRouter, Body, Query, Request
from fastapi.responses import HTMLResponse, Response

from ...insights.baselines import (
    MAX_HISTORY,
    check_baselines,
    cycle_phases,
    load_results,
)
from ...insights.crops import crop_image, jpeg
from ...insights.failure import failure_report
from ...insights.manifest import manifest
from ...insights.report import program_report
from ...model.program import Program
from ...model.results import InspectionResult
from ...model.status import TotalStatus
from ...runtime.services import ServiceError
from ..deps import current_user, get_ctx, render
from ._common import not_found, program_or_none, require_at_least, role_at_least
from ._imaging import BytesLRU, read_image_file
from .results import get_result, missing_text

router = APIRouter()

_CROPS = BytesLRU(256)          # evidence never changes for an inspection id, so crops never go stale
_BASELINES: dict[tuple[int, int, int | None], dict[str, Any]] = {}
_BASE_LOCK = threading.Lock()
_IDENTIFY = threading.Lock()    # one identification at a time from the web (the trigger path has its own budget)
HISTORY_FOR_WHY = 1000


# ---------------------------------------------------------------- helpers
def _program_for(ctx: Any, number: int, revision: int | None = None) -> Program | None:
    try:
        return program_or_none(ctx, number, revision)
    except ServiceError:
        return None


def _baselines(ctx: Any, program: Program, limit: int = HISTORY_FOR_WHY) -> dict[str, Any]:
    """check_baselines over the newest results, cached until a newer result of the program arrives."""
    results = load_results(ctx.station, program.number, limit=limit)
    newest = results[0].inspection_id if results else None
    key = (program.number, program.revision, newest)
    with _BASE_LOCK:
        hit = _BASELINES.get(key)
    if hit is not None and hit.get("_limit") == limit:
        return hit
    out = check_baselines(results, program)
    out["_limit"] = limit
    with _BASE_LOCK:
        if len(_BASELINES) > 32:
            _BASELINES.clear()
        _BASELINES[key] = out
    return out


def _latest(ctx: Any, total: TotalStatus | None = TotalStatus.NG) -> InspectionResult | None:
    filters = {"total": int(total)} if total is not None else None
    rows = ctx.station.results(limit=50, offset=0, filters=filters)
    for r in rows:
        if total is None or int(r.total) == int(total):
            return r
    return None


def _resolve_id(ctx: Any, raw: Any) -> InspectionResult:
    if raw in (None, "", "latest", "latest-ng"):
        r = _latest(ctx)
        if r is None:
            raise not_found("No NG result on record yet.")
        return get_result(ctx, r.inspection_id)      # the full record (list rows may be summaries)
    if raw == "latest-any":
        r = _latest(ctx, None)
        if r is None:
            raise not_found("No result on record yet.")
        return get_result(ctx, r.inspection_id)
    try:
        iid = int(raw)
    except (TypeError, ValueError):
        raise ServiceError("bad-id", f"'{raw}' is not an inspection id.", "Use a number or 'latest'.") from None
    return get_result(ctx, iid)


def _image_loader(result: InspectionResult):
    cache: dict[str, np.ndarray | None] = {}

    def load(role: str) -> np.ndarray | None:
        if role not in cache:
            path = (result.evidence or {}).get(role)
            cache[role] = read_image_file(path) if path else None
        return cache[role]
    return load


def _strip(d: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in d.items() if not k.startswith("_")}


# ---------------------------------------------------------------- why it failed
def why_payload(ctx: Any, result: InspectionResult) -> dict[str, Any]:
    program = _program_for(ctx, result.program_number, result.program_revision)
    base = _baselines(ctx, program) if program is not None else None
    iid = result.inspection_id
    report = failure_report(result, program, base, load_image=_image_loader(result),
                            crop_url=lambda tool_id, role: f"/api/insights/failure/{iid}/crop/{tool_id}.jpg")
    report["links"] = {
        "result": f"/results/{iid}", "why": f"/why/{iid}",
        "insights": f"/insights?program={result.program_number}",
        "images": {role: f"/api/results/{iid}/image/{role}.png" for role in report["evidence_roles"]},
    }
    return report


@router.get("/api/insights/failure")
def api_failure(request: Request, id: str | None = Query(None)) -> dict[str, Any]:
    """Why a result failed (id omitted or 'latest': the latest NG)."""
    ctx = get_ctx(request)
    return why_payload(ctx, _resolve_id(ctx, id))


@router.get("/api/insights/failure/{inspection_id}/crop/{tool_id}.jpg")
def api_failure_crop(inspection_id: int, tool_id: str, request: Request) -> Response:
    key = f"{inspection_id}/{tool_id}"
    data = _CROPS.get(key)
    if data is None:
        ctx = get_ctx(request)
        result = get_result(ctx, inspection_id)
        program = _program_for(ctx, result.program_number, result.program_revision)
        spec = program.tool(tool_id) if program is not None else None
        role = spec.camera_role if spec is not None else next(iter(result.evidence or {}), None)
        path = (result.evidence or {}).get(role) if role else None
        img = read_image_file(path) if path else None
        if img is None:
            raise not_found(missing_text(ctx, result, role or "main"))
        crop = crop_image(img, result, program, tool_id)
        if crop is None:
            raise not_found(f"Tool '{tool_id}' has no region on record in inspection {inspection_id}.")
        data = jpeg(crop)
        _CROPS.put(key, data)
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


# ---------------------------------------------------------------- baselines / cycle times
@router.get("/api/insights/baselines")
def api_baselines(request: Request, program: int = Query(..., ge=0), revision: int | None = Query(None, ge=1),
                  limit: int = Query(MAX_HISTORY, ge=10, le=MAX_HISTORY)) -> dict[str, Any]:
    ctx = get_ctx(request)
    prog = _program_for(ctx, program, revision)
    if prog is None:
        raise not_found(f"Program No.{program:03d} not found.")
    return _strip(_baselines(ctx, prog, limit))


@router.get("/api/insights/cycle-times")
def api_cycle_times(request: Request, program: int | None = Query(None, ge=0),
                    limit: int = Query(500, ge=10, le=MAX_HISTORY)) -> dict[str, Any]:
    ctx = get_ctx(request)
    out = cycle_phases(load_results(ctx.station, program, limit=limit))
    out["program"] = program
    return out


# ---------------------------------------------------------------- AI interface
@router.get("/api/ai/manifest")
def api_ai_manifest() -> dict[str, Any]:
    return manifest()


@router.get("/api/ai/program-report")
def api_program_report(request: Request, number: int = Query(..., ge=0), revision: int | None = Query(None, ge=1),
                       limit: int = Query(MAX_HISTORY, ge=10, le=MAX_HISTORY)) -> dict[str, Any]:
    ctx = get_ctx(request)
    prog = _program_for(ctx, number, revision)
    if prog is None:
        raise not_found(f"Program No.{number:03d} not found.")
    return program_report(prog, load_results(ctx.station, number, limit=limit))


# ---------------------------------------------------------------- identification
def _identifier(ctx: Any) -> Any:
    auto = getattr(ctx.station, "auto_select", None)
    if auto is not None:
        return auto.identifier
    ident = getattr(ctx, "_insights_identifier", None)
    if ident is None:
        from ...insights.identify import Identifier
        ident = Identifier()
        try:
            ctx._insights_identifier = ident
        except AttributeError:  # pragma: no cover - frozen context
            pass
    return ident


def _candidates(ctx: Any, numbers: list[int] | None, drafts: bool) -> list[Program]:
    out = []
    for p in ctx.programs.list():
        if numbers is not None and p.number not in numbers:
            continue
        if drafts:
            out.append(p)
            continue
        prog = _program_for(ctx, p.number)
        if prog is not None and prog.state == "active":
            out.append(prog)
    return out


@router.post("/api/identify")
def api_identify(request: Request, body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """Which program does the part in an image belong to? Stores nothing, changes nothing."""
    ctx = get_ctx(request)
    image_id, result_id = body.get("image_id"), body.get("result_id")
    if (image_id is None) == (result_id is None):
        raise ServiceError("identify-input", "Give exactly one of image_id (library) or result_id (a stored "
                           "inspection, or 'latest').", "Pick an image in the library or a result.")
    drafts = bool(body.get("include_drafts"))
    if drafts:
        require_at_least(request, "engineer")
    numbers = body.get("programs")
    if numbers is not None and (not isinstance(numbers, list)
                                or not all(isinstance(n, int) and not isinstance(n, bool) for n in numbers)):
        raise ServiceError("identify-input", "programs must be a list of program numbers.", "")
    stop = body.get("stop_score")
    if stop is not None and (not isinstance(stop, (int, float)) or isinstance(stop, bool) or not 0 < stop <= 1):
        raise ServiceError("identify-input", "stop_score must be a number in (0, 1].", "")
    role = body.get("role")
    source: dict[str, Any]
    if image_id is not None:
        from .studio import _load_image
        image: Any = _load_image(ctx, image_id)
        source = {"image_id": image_id}
    else:
        result = _resolve_id(ctx, "latest-any" if result_id == "latest" else result_id)
        roles = sorted((result.evidence or {}).keys())
        if not roles:
            raise not_found(f"Inspection {result.inspection_id} has no evidence image.")
        image = {}
        for r in ([role] if role else roles):
            img = read_image_file((result.evidence or {}).get(r, "")) if r in roles else None
            if img is not None:
                image[r] = img
        if not image:
            raise not_found(missing_text(ctx, result, role or roles[0]))
        source = {"result_id": result.inspection_id, "roles": sorted(image)}
    if role and not isinstance(image, dict):
        image = {role: image}
    programs = _candidates(ctx, numbers, drafts)
    if not _IDENTIFY.acquire(timeout=10):
        raise ServiceError("busy", "Another identification is running.", "Try again in a moment.")
    try:
        out = _identifier(ctx).identify(image, programs, stop_score=stop)
    finally:
        _IDENTIFY.release()
    out["source"] = source
    out["candidates_considered"] = [p.number for p in programs]
    settings = getattr(getattr(ctx.station, "auto_select", None), "settings", None)
    min_conf = settings()["min_confidence"] if callable(settings) else 0.6
    out["confident"] = bool(out["best"]) and out["confidence"] >= min_conf
    out["min_confidence"] = min_conf
    return out


@router.get("/api/identify/settings")
def api_identify_settings(request: Request) -> dict[str, Any]:
    ctx = get_ctx(request)
    auto = getattr(ctx.station, "auto_select", None)
    if auto is None:
        return {"available": False, "enabled": False, "min_confidence": 0.6, "allow_in_production": False}
    return {"available": True, **auto.settings(), "mode": ctx.station.status().get("mode")}


@router.post("/api/identify/settings")
def api_identify_settings_set(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    user = require_at_least(request, "engineer")
    ctx = get_ctx(request)
    auto = getattr(ctx.station, "auto_select", None)
    if auto is None:
        raise ServiceError("auto-select-unavailable", "This station has no automatic program selection.", "")
    mode = str(ctx.station.status().get("mode") or "")
    new = auto.update(dict(body), user["name"], mode=mode, may_allow_production=role_at_least(user, "quality"))
    return {"available": True, **new, "mode": mode}


# ---------------------------------------------------------------- pages
@router.get("/why", response_class=HTMLResponse, include_in_schema=False)
def why_latest_page(request: Request) -> HTMLResponse:
    return render(request, "why.html", page="results", title="Why it failed", inspection_id="latest")


# FIX2: the page title fits the result (a CHALLENGE PASS page was titled "Why it failed"); page-why.js uses the same words
WHY_TITLES = {"OK": "Why it passed", "CHALLENGE_PASS": "Challenge part caught: what was found",
              "CHALLENGE_FAIL": "Why the challenge part was missed", "NOT_EVALUATED": "Why it was not judged",
              "TIMEOUT": "Why it was not finished", "ABORTED": "Why it was not finished", "NONE": "Why no check ran",
              "TEST": "Test result explained"}


def why_title(total_name: str | None) -> str:
    return WHY_TITLES.get(str(total_name or ""), "Why it failed")


@router.get("/why/{inspection_id}", response_class=HTMLResponse, include_in_schema=False)
def why_page(inspection_id: str, request: Request) -> HTMLResponse:
    if not inspection_id.strip().isdigit():          # FIX2: /why/abc showed the raw 422 JSON
        resp = render(request, "error.html", page="results", title="No such inspection", status=404,
                      message=f"There is no inspection '{inspection_id[:40]}'. Inspection numbers are whole numbers, "
                              "for example /why/10042: open it from Results.")
        resp.status_code = 404
        return resp
    number = int(inspection_id)
    total = None
    try:
        total = TotalStatus(get_ctx(request).station.result(number).total).name
    except Exception:   # noqa: BLE001 - unknown id: the page itself says so
        total = None
    heading = why_title(total)
    title = f"{heading} - inspection {number}" if total else f"Why inspection {number} failed"
    return render(request, "why.html", page="results", title=title, heading=heading, inspection_id=number)


@router.get("/insights", response_class=HTMLResponse, include_in_schema=False)
def insights_page(request: Request, program: int | None = Query(None, ge=0)) -> HTMLResponse:
    current_user(request)
    return render(request, "insights.html", page="insights", title="Insights",
                  program_number="" if program is None else program)
