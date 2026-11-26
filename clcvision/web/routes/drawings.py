"""Engineering drawings (2026-11-25, lane DRAW): import, compare a part with its drawing, measured drawings.

GET    /drawings                                     the Drawings page (?capture=&drawing= opens the compare viewer)
GET    /api/drawings                                 list (newest first)
POST   /api/drawings                                 multipart "file" (one drawing: DXF / SVG / PNG / JPEG / STEP, or a
                                                     3D CAD archive: .npz + .json [+ cad_feature_sites.json, .stp]) +
                                                     "title", "units" (auto|mm|cm|m|inch|ft), "mm_per_px", "dpi";
                                                     engineer and above, audited
GET    /api/drawings/cad-library                     part numbers in the station's CAD library (3D models)
POST   /api/drawings/import-cad                      {part_number}: copy a CAD library model in; engineer+, audited
GET    /api/drawings/{id}                            {meta, model}
GET    /api/drawings/{id}/preview.svg                what the drawing looks like
GET    /api/drawings/{id}/file                       the uploaded file
DELETE /api/drawings/{id}                            engineer and above, audited
POST   /api/inspect/compare                          {capture_id, drawing_id, polygon?, tolerance_mm?, mirror?,
                                                     px_per_mm?, check_hand?} -> {job_id}; the job writes the capture
                                                     artifacts drawing-compare.json and drawing-overlay.png
GET    /api/inspect/captures/{cid}/measured.json     measured drawing of the part (part map when present, else
                                                     ?area=x,y;x,y;... drawn round the part, else the whole picture)
GET    /api/inspect/captures/{cid}/measured.dxf      ... as R12 ASCII DXF (mm)
GET    /api/inspect/captures/{cid}/measured.svg      ... as SVG
"""
from __future__ import annotations

import math
import os
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, Form, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from ...inspect import (
    CaptureError,
    CaptureNotFound,
    data_dir_of,
    get_captures,
    get_jobs,
)
from ...inspect.drawing import (
    DrawingError,
    DrawingNotFound,
    compare,
    get_drawings,
    render_overlay,
    reverse,
    to_dxf,
    to_svg,
)
from ...runtime.services import ServiceError
from ..deps import get_ctx, render
from ._common import not_found, require_at_least

router = APIRouter()
MAX_FILE = 64 * 1024 * 1024
MAX_FILES = 6


def _audit(request: Request, event: str, user: str, details: dict[str, Any]) -> None:
    audit = getattr(get_ctx(request), "audit", None)
    if audit is not None:
        audit.log(event, user, details)


def _refuse(exc: DrawingError) -> ServiceError:
    return ServiceError("drawing-refused", str(exc), getattr(exc, "action", "") or
                        "Export the drawing as DXF (ASCII), SVG or PNG and upload that file.")


def _guard(fn: Any, *args: Any, **kw: Any) -> Any:
    try:
        return fn(*args, **kw)
    except DrawingNotFound as exc:
        raise not_found(f"Drawing {exc.args[0] if exc.args else ''} not found.") from exc
    except CaptureNotFound as exc:
        raise not_found(f"Capture {exc.args[0] if exc.args else ''} not found.") from exc
    except CaptureError as exc:                     # a malformed capture id (QA2: was an internal error)
        raise not_found("That picture was not found.") from exc
    except DrawingError as exc:
        raise _refuse(exc) from exc


def _num(v: Any) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) and x > 0 else None


def _cad_library_dir(request: Request) -> Path:
    env = os.environ.get("CLCV_CAD_DIR")
    return Path(env) if env else Path(data_dir_of(get_ctx(request))) / "cad_models"


# ------------------------------------------------------------------------------------------------ page
@router.get("/drawings")
def drawings_page(request: Request) -> Any:
    return render(request, "drawings.html", page="drawings", title="Drawings")


# ------------------------------------------------------------------------------------------------ store
@router.get("/api/drawings")
def list_drawings(request: Request, limit: int = Query(200, ge=1, le=1000)) -> dict[str, Any]:
    return {"items": get_drawings(get_ctx(request)).list(limit=limit)}


@router.post("/api/drawings")
async def upload_drawing(request: Request, file: list[UploadFile] = File(...), title: str = Form(""),
                         units: str = Form("auto"), mm_per_px: str = Form(""), dpi: str = Form("")) -> dict[str, Any]:
    user = require_at_least(request, "engineer")
    if len(file) > MAX_FILES:
        raise ServiceError("drawing-refused", f"At most {MAX_FILES} files in one upload.",
                           "Upload one drawing, or one 3D CAD archive (.npz + .json + sites + .stp).")
    files = []
    for f in file:
        data = await f.read(MAX_FILE + 1)
        if len(data) > MAX_FILE:
            raise ServiceError("drawing-refused", f"{f.filename} is larger than 64 MB.",
                               "Export only the part's view and upload again.")
        files.append(((f.filename or "drawing")[:200], data))
    u = (units or "auto").strip().lower()
    t0 = time.perf_counter()
    meta = _guard(get_drawings(get_ctx(request)).create_bundle, files, user=user["name"], title=title.strip()[:120],
                  units=None if u in ("", "auto") else u, mm_per_px=_num(mm_per_px), dpi=_num(dpi))
    meta["import_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
    _audit(request, "drawing.upload", user["name"], {"drawing": meta["id"], "file": meta["filename"],
                                                      "format": meta["format"], "title": meta["title"]})
    return meta


@router.get("/api/drawings/cad-library")
def cad_library(request: Request) -> dict[str, Any]:
    folder = _cad_library_dir(request)
    from ...cad.model import CadLibrary
    # QA2 #27: no server path in the answer (the dialog showed C:\Users\...); "folder" is a plain name now
    pns = CadLibrary(folder).part_numbers()
    store = get_drawings(get_ctx(request))
    have = {str(m.get("part_number") or ""): m.get("title") or m["id"] for m in store.list(limit=1000)
            if m.get("format") == "cad3d"}
    return {"folder": "CAD library", "part_numbers": pns,
            "items": [{"part_number": pn, "in_drawings": have.get(pn)} for pn in pns]}


class ImportCadBody(BaseModel):
    part_number: str


@router.post("/api/drawings/import-cad")
def import_cad(body: ImportCadBody, request: Request) -> dict[str, Any]:
    user = require_at_least(request, "engineer")
    meta = _guard(get_drawings(get_ctx(request)).import_cad_library, _cad_library_dir(request),
                  body.part_number.strip(), user=user["name"])
    if not meta.get("already"):                     # an identical model already stored is not imported again
        _audit(request, "drawing.upload", user["name"], {"drawing": meta["id"], "file": meta["filename"],
                                                          "format": meta["format"], "from": "cad library"})
    return meta


@router.get("/api/drawings/{did}")
def drawing_detail(did: str, request: Request) -> dict[str, Any]:
    store = get_drawings(get_ctx(request))
    return {"meta": _guard(store.meta, did), "model": _guard(store.model, did)}


@router.get("/api/drawings/{did}/preview.svg")
def drawing_preview(did: str, request: Request) -> FileResponse:
    path = _guard(get_drawings(get_ctx(request)).preview_path, did)
    return FileResponse(path, media_type="image/svg+xml", headers={"Cache-Control": "no-store"})


@router.get("/api/drawings/{did}/file")
def drawing_file(did: str, request: Request) -> FileResponse:
    store = get_drawings(get_ctx(request))
    meta = _guard(store.meta, did)
    path = _guard(store.original_path, did)
    return FileResponse(path, filename=meta.get("filename") or path.name, media_type="application/octet-stream")


@router.delete("/api/drawings/{did}")
def delete_drawing(did: str, request: Request) -> dict[str, Any]:
    user = require_at_least(request, "engineer")
    store = get_drawings(get_ctx(request))
    meta = _guard(store.meta, did)
    _audit(request, "drawing.delete", user["name"], {"drawing": did, "title": meta.get("title"),
                                                      "format": meta.get("format")})
    _guard(store.delete, did)
    return {"deleted": did}


# ------------------------------------------------------------------------------------------------ compare (job)
class CompareBody(BaseModel):
    capture_id: str
    drawing_id: str
    polygon: list[list[float]] | None = None
    tolerance_mm: float | None = None
    mirror: str = "auto"
    px_per_mm: float | None = None
    check_hand: bool = True
    use_partmap: str = "auto"          # 3D: "auto" (part map outline when it is confident), "yes", "no"


def _partmap(captures: Any, cid: str) -> dict[str, Any] | None:
    try:
        pm = captures.load_json(cid, "partmap")
    except (CaptureError, OSError, ValueError):
        return None
    return pm if isinstance(pm, dict) and pm.get("outline") else None


@router.post("/api/inspect/compare")
def start_compare(body: CompareBody, request: Request) -> dict[str, Any]:
    user = require_at_least(request, "technician")
    ctx = get_ctx(request)
    captures = get_captures(ctx)
    drawings = get_drawings(ctx)
    cmeta = _guard(captures.meta, body.capture_id)
    dmeta = _guard(drawings.meta, body.drawing_id)
    if dmeta.get("format") == "step":
        raise ServiceError("drawing-refused", "This drawing is a STEP source document only.",
                           "Upload the processed 3D mesh of the part (.npz + .json) and compare with that.")
    if body.polygon is not None and (len(body.polygon) < 3 or any(len(p) != 2 for p in body.polygon)):
        raise ServiceError("bad-area", "The area must be a polygon of at least 3 points.", "Draw round the part again.")
    is_cad = dmeta.get("format") == "cad3d"
    tol = body.tolerance_mm if body.tolerance_mm and body.tolerance_mm > 0 else (2.0 if is_cad else 1.0)
    mirror = body.mirror if body.mirror in ("auto", "no", "yes") else "auto"
    cid, did = body.capture_id, body.drawing_id
    params = {"capture_id": cid, "drawing_id": did, "tolerance_mm": tol, "mirror": mirror,
              "polygon": body.polygon, "px_per_mm": body.px_per_mm, "kind": dmeta.get("format")}

    def run(jc: Any) -> dict[str, Any]:
        t0 = time.perf_counter()
        jc.progress(0.01, "Loading the picture and the drawing")
        img = captures.image(cid)
        pm = _partmap(captures, cid)
        ppm, source = body.px_per_mm, "given"
        if ppm is None and cmeta.get("px_per_mm"):
            ppm, source = float(cmeta["px_per_mm"]), "capture"

        def prog(f: float, text: str) -> None:
            jc.check()
            jc.progress(0.05 + 0.85 * f, text)

        try:
            if is_cad:
                from ...inspect import cadpose
                from ...inspect.drawing.cad3d import compare_cad
                model = drawings.cad_model(did)
                size = (int(img.shape[1]), int(img.shape[0]))
                twin_id = drawings.twin(did) if body.check_hand else None
                twin = drawings.cad_model(twin_id) if twin_id else None
                upm = (body.use_partmap or "auto").strip().lower()
                rep = compare_cad(img, model, region=body.polygon, partmap=pm, tolerance_mm=tol, twin=twin,
                                  progress=prog, capture_kind=cmeta.get("kind"),
                                  use_partmap=True if upm in ("yes", "true", "on") else
                                  False if upm in ("no", "false", "off") else "auto",
                                  start_poses=cadpose.load(captures, cid, size),
                                  cancel_check=jc.check)          # lane CADFIX: Cancel stops between fit steps
                rep["hand"]["twin_drawing"] = twin_id
                cadpose.save(captures, cid, cadpose.from_compare(rep), size)   # SPEED3: the next compare refines it
            else:
                rep = compare(img, drawings.model(did), region=body.polygon, px_per_mm=ppm, partmap=pm,
                              tolerance_mm=tol, mirror=mirror, progress=prog, scale_source=source)
        except DrawingError as exc:
            raise _refuse(exc) from exc
        jc.check()
        if body.polygon is None and pm is None:
            # QA2: a first-time user presses Compare on a whole, cluttered picture; say how to fix a wrong fit
            rep.setdefault("warnings", []).insert(0, "Compared on the whole picture (no area drawn): if the outline "
                                                     "does not sit on the part, press Draw area, click round the "
                                                     "part and compare again.")
        jc.progress(0.92, "Saving the result")
        rep.update({"capture": cid, "drawing": did, "drawing_title": dmeta.get("title"),
                    "drawing_format": dmeta.get("format"), "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "user": user["name"], "region": body.polygon,
                    "used_partmap": pm is not None and (rep.get("part") or {}).get("source", "part map") == "part map"})
        captures.save_json(cid, "drawing-compare", rep)
        captures.save_image(cid, "drawing-overlay", render_overlay(img, rep))
        ms = round((time.perf_counter() - t0) * 1000.0, 1)
        jc.log(f"{rep['verdict']}: " + " ".join(rep["reasons"]))
        return {"capture_id": cid, "drawing_id": did, "verdict": rep["verdict"], "reasons": rep["reasons"],
                "summary": rep["summary"], "artifacts": ["drawing-compare.json", "drawing-overlay.png"],
                "timings_ms": {**rep.get("timings_ms", {}), "job_ms": ms}}

    job = get_jobs(ctx).submit("drawing-compare", run, user=user["name"], params=params)
    return {"job_id": job.id, "params": params}


# ------------------------------------------------------------------------------------------------ measured drawing
def _area(text: str | None) -> list[list[float]] | None:
    """'x,y;x,y;...' (picture px) -> polygon, or None."""
    if not text:
        return None
    try:
        pts = [[float(v) for v in p.split(",")] for p in text.split(";") if p.strip()]
    except ValueError as exc:
        raise ServiceError("bad-area", "The area is not a list of points.", "Draw round the part again.") from exc
    if len(pts) < 3 or any(len(p) != 2 or not all(math.isfinite(v) for v in p) for p in pts) or len(pts) > 500:
        raise ServiceError("bad-area", "The area must be a polygon of 3 to 500 points.", "Draw round the part again.")
    return pts


def _measured(request: Request, cid: str, refresh: bool, area: str | None = None) -> dict[str, Any]:
    captures = get_captures(get_ctx(request))
    meta = _guard(captures.meta, cid)
    pm = _partmap(captures, cid)
    poly = _area(area)
    if poly is not None and pm is None:
        # a drawn area (no part map): measured on the fly, cached under the same artifact with the area recorded
        cached = None if refresh else captures.load_json(cid, "measured-drawing")
        if cached is not None and cached.get("region") == poly and cached.get("px_per_mm") == meta.get("px_per_mm"):
            return cached
        try:
            m = reverse(captures.image(cid), region=poly, px_per_mm=float(meta["px_per_mm"]) if meta.get("px_per_mm")
                        else None, title=meta.get("title") or f"Capture {cid}", capture_id=cid, scale_source="capture")
        except DrawingError as exc:
            raise ServiceError("measure-failed", str(exc), exc.action) from exc
        m["region"] = poly
        captures.save_json(cid, "measured-drawing", m)
        return m
    cached = None if refresh else captures.load_json(cid, "measured-drawing")
    if cached is not None and cached.get("region") and pm is None:
        return cached                                   # measured earlier from a drawn area
    pm_path = captures.root / cid / "partmap.json"
    md_path = captures.root / cid / "measured-drawing.json"
    stale = cached is not None and pm is not None and pm_path.is_file() and md_path.is_file() and \
        pm_path.stat().st_mtime > md_path.stat().st_mtime
    if cached is not None and not stale and cached.get("px_per_mm") == (meta.get("px_per_mm") or cached.get("px_per_mm")):
        return cached
    ppm = meta.get("px_per_mm")
    region = (pm or {}).get("region") or ((meta.get("extra") or {}).get("region"))
    try:
        img = captures.image(cid) if pm is None else None
        m = reverse(img, partmap=pm, region=region, px_per_mm=float(ppm) if ppm else None,
                    title=meta.get("title") or f"Capture {cid}", capture_id=cid, scale_source="capture")
    except DrawingError as exc:
        raise ServiceError("measure-failed", str(exc), "Make a part map on the Inspect page first (draw round the "
                           "part), then export the measured drawing.") from exc
    captures.save_json(cid, "measured-drawing", m)
    return m


@router.get("/api/inspect/captures/{cid}/measured.json")
def measured_json(cid: str, request: Request, refresh: bool = False, area: str | None = None) -> dict[str, Any]:
    return _measured(request, cid, refresh, area)


@router.get("/api/inspect/captures/{cid}/measured.dxf")
def measured_dxf(cid: str, request: Request, refresh: bool = False, area: str | None = None) -> Response:
    m = _measured(request, cid, refresh, area)
    return Response(to_dxf(m).encode("ascii", "replace"), media_type="application/dxf",
                    headers={"Content-Disposition": f'attachment; filename="measured-{cid}.dxf"',
                             "Cache-Control": "no-store"})


@router.get("/api/inspect/captures/{cid}/measured.svg")
def measured_svg(cid: str, request: Request, refresh: bool = False, area: str | None = None) -> Response:
    m = _measured(request, cid, refresh, area)
    return Response(to_svg(m).encode("utf-8"), media_type="image/svg+xml",
                    headers={"Content-Disposition": f'inline; filename="measured-{cid}.svg"',
                             "Cache-Control": "no-store"})
