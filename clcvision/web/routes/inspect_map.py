"""Inspect workspace: the part map, identification and "make a program" (lane MAP, 2026-11-25).

GET  /inspect                                      the Inspect page (operators see the lock screen)
POST /api/inspect/analyze      {capture_id, polygon?, options?}  technician+ -> job; writes the capture artifacts
                                                    partmap.json and partmap-overlay.png
GET  /api/inspect/captures/{cid}/partmap           the stored part map (404 when the picture was not analysed)
POST /api/inspect/identify     {capture_id}        technician+ -> job; ranks the programs / drawings, stored in
                                                    the part map's "identify"
GET  /api/inspect/captures/{cid}/program-plan      the tools a program would get (one row per usable feature)
POST /api/inspect/make-program {capture_id, feature_ids?, name, number?}  engineer+, audited -> {number, revision,
                                                    url, report}: a DRAFT program (never approved or activated)
"""
from __future__ import annotations

import json
from typing import Any

import numpy as np
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from ...inspect import CaptureError, CaptureNotFound, get_captures, get_jobs
from ...inspect.autoprogram import AutoProgramError, make_program, plan
from ...inspect.identify import build_library, cad_library, identify
from ...inspect.partmap import KINDS, PartMapError, analyze, render_overlay
from ...runtime.services import ServiceError
from ..deps import get_ctx, render
from ._common import not_found, require_at_least

router = APIRouter()
PARTMAP = "partmap"
OVERLAY = "partmap-overlay"


class AnalyzeBody(BaseModel):
    capture_id: str
    polygon: list[list[float]] | None = None
    options: dict[str, Any] = Field(default_factory=dict)


class IdentifyBody(BaseModel):
    capture_id: str


class MakeProgramBody(BaseModel):
    capture_id: str
    name: str = Field(min_length=1, max_length=80)
    feature_ids: list[str] | None = None
    number: int | None = Field(default=None, ge=1, le=9999)
    part_numbers: list[str] | None = None


def _meta(request: Request, cid: str) -> dict[str, Any]:
    try:
        return get_captures(get_ctx(request)).meta(cid)
    except CaptureNotFound as exc:
        raise not_found(f"Capture {cid} not found.") from exc
    except CaptureError as exc:
        raise HTTPException(400, detail=str(exc)) from exc


def _partmap(request: Request, cid: str) -> dict[str, Any]:
    _meta(request, cid)
    pm = get_captures(get_ctx(request)).load_json(cid, PARTMAP)
    if not isinstance(pm, dict):
        raise ServiceError("no-partmap", f"Picture {cid} has not been analysed yet.",
                           "Draw the area and press Analyse first.")
    return pm


def _paints(ctx: Any) -> list[dict[str, Any]] | None:
    try:
        path = ctx.settings.path("paints", "catalogue.json")
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    except Exception:  # noqa: BLE001 - the default catalogue is used instead
        return None


def _audit(ctx: Any, event: str, user: str, details: dict[str, Any]) -> None:
    audit = getattr(ctx, "audit", None)
    if audit is not None:
        audit.log(event, user, details)


@router.get("/inspect", response_class=HTMLResponse)
def inspect_page(request: Request) -> HTMLResponse:
    return render(request, "inspect.html", page="inspect", title="Inspect")


@router.post("/api/inspect/analyze")
def analyze_capture(body: AnalyzeBody, request: Request) -> dict[str, Any]:
    user = require_at_least(request, "technician")
    ctx = get_ctx(request)
    meta = _meta(request, body.capture_id)
    if body.polygon is not None and len(body.polygon) < 3:
        raise HTTPException(400, detail="The area needs at least 3 corner points (or none for the whole picture).")
    opts = {k: v for k, v in (body.options or {}).items() if k in ("kinds", "sensitivity", "read_text", "defect_kinds")}
    if "kinds" in opts:
        opts["kinds"] = [k for k in opts["kinds"] or [] if k in KINDS] or list(KINDS)
    paints = _paints(ctx)
    if paints:
        opts["paints"] = paints
    store = get_captures(ctx)
    cid = body.capture_id
    polygon = body.polygon
    px_per_mm = meta.get("px_per_mm")

    def run(jc: Any) -> dict[str, Any]:
        jc.progress(0.02, "Loading the picture")
        image = store.image(cid)
        jc.check()

        def progress(f: float, text: str) -> None:
            jc.check()
            jc.progress(0.05 + 0.85 * f, text)

        try:
            pm = analyze(image, region=polygon, px_per_mm=px_per_mm, options=opts, capture_id=cid,
                         progress=progress)
        except PartMapError as exc:
            raise ServiceError("bad-region", str(exc), "Draw the area inside the picture, at least 3 points.") \
                from exc
        old = store.load_json(cid, PARTMAP)
        if isinstance(old, dict) and old.get("identify") and old.get("region") == pm.get("region"):
            pm["identify"] = old["identify"]
        store.save_json(cid, PARTMAP, pm)
        store.save_image(cid, OVERLAY, render_overlay(image, pm))
        jc.log(f"{len(pm['features'])} features in {pm['timings_ms'].get('total', 0):.0f} ms")
        return {"capture_id": cid, "summary": pm["summary"]["text"], "counts": pm["summary"]["counts"],
                "features": len(pm["features"]), "timings_ms": pm["timings_ms"]}

    job = get_jobs(ctx).submit("partmap", run, user=user["name"], params={"capture_id": cid})
    return {"job_id": job.id, "job": job.view()}


@router.get("/api/inspect/captures/{cid}/partmap")
def get_partmap(cid: str, request: Request) -> dict[str, Any]:
    _meta(request, cid)
    pm = get_captures(get_ctx(request)).load_json(cid, PARTMAP)
    if not isinstance(pm, dict):
        raise not_found(f"Picture {cid} has no part map yet: analyse it first.")
    return pm


@router.post("/api/inspect/identify")
def identify_capture(body: IdentifyBody, request: Request) -> dict[str, Any]:
    user = require_at_least(request, "technician")
    ctx = get_ctx(request)
    pm = _partmap(request, body.capture_id)
    store = get_captures(ctx)
    cid = body.capture_id

    def run(jc: Any) -> dict[str, Any]:
        jc.progress(0.05, "Collecting the programs and drawings")
        library = build_library(ctx)
        jc.check()
        jc.progress(0.5, f"Comparing with {len(library)} programs and drawings")
        res = identify(pm, library, cad=cad_library(ctx))
        fresh = store.load_json(cid, PARTMAP)
        if isinstance(fresh, dict):
            fresh["identify"] = res
            store.save_json(cid, PARTMAP, fresh)
        return res

    job = get_jobs(ctx).submit("identify", run, user=user["name"], params={"capture_id": cid})
    return {"job_id": job.id, "job": job.view()}


@router.get("/api/inspect/captures/{cid}/program-plan")
def program_plan(cid: str, request: Request) -> dict[str, Any]:
    pm = _partmap(request, cid)
    return {"rows": plan(pm), "summary": pm["summary"].get("text", "")}


@router.post("/api/inspect/make-program")
def make_program_route(body: MakeProgramBody, request: Request) -> dict[str, Any]:
    user = require_at_least(request, "engineer")
    ctx = get_ctx(request)
    pm = _partmap(request, body.capture_id)
    from .studio import _next_number, _revisions, program_problems
    number = body.number or _next_number(ctx)
    if body.number and _revisions(ctx, number):
        raise ServiceError("program-exists", f"Program {number} already exists.",
                           "Leave the number empty to take the next free one, or pick another number.")
    image = get_captures(ctx).image(body.capture_id)
    try:
        prog, report = make_program(pm, np.asarray(image), features=body.feature_ids, name=body.name.strip(),
                                    number=number, part_numbers=body.part_numbers, author=user["name"],
                                    capture_id=body.capture_id)
    except AutoProgramError as exc:
        raise ServiceError("nothing-to-build", str(exc), "Accept at least one feature, then try again.") from exc
    errors, warnings = program_problems(prog)
    if errors:
        raise ServiceError("program-invalid", "; ".join(errors), "Report this: the generated draft is not valid.")
    saved = ctx.programs.save_draft(prog, user["name"])
    num, rev = int(getattr(saved, "number", number)), int(getattr(saved, "revision", 1))
    _audit(ctx, "inspect.make_program", user["name"],
           {"capture_id": body.capture_id, "number": num, "revision": rev, "tools": [t.id for t in prog.tools],
            "source_run": report["source_run"]["total"], "dropped": [d["id"] for d in report["dropped"]]})
    get_captures(ctx).update(body.capture_id, extra={"program": {"number": num, "revision": rev}})
    return {"number": num, "revision": rev, "url": f"/programs/{num}/studio?rev={rev}", "state": "draft",
            "report": report, "warnings": warnings}
