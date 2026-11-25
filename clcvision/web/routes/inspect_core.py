"""Inspect workspace basics (2026-11-25): captures (pictures kept for analysis) and background jobs.

GET    /api/inspect/captures?limit=&kind=            newest first
GET    /api/inspect/captures/{cid}                   metadata (with the list of artifacts)
GET    /api/inspect/captures/{cid}/image.png         the picture, lossless
GET    /api/inspect/captures/{cid}/preview.jpg?w=    downscaled JPEG for the UI
GET    /api/inspect/captures/{cid}/artifact/{file}   <name>.json or <name>.png written by an analysis
POST   /api/inspect/captures/upload                  multipart "file" (+ "title"); technician and above
POST   /api/inspect/captures/from-camera             {serial, title?}: a fresh picture of any known camera
POST   /api/inspect/captures/from-result             {inspection_id, role?}: the evidence picture of an inspection
POST   /api/inspect/captures/{cid}/update            {title?, px_per_mm?, pinned?}; technician and above
DELETE /api/inspect/captures/{cid}                   engineer and above, audited
GET    /api/jobs?limit=&kind=                        recent background jobs
GET    /api/jobs/{job_id}?partial_since=N            state, progress, text, log, partial results since N, result
POST   /api/jobs/{job_id}/cancel                     technician and above
Job results must be plain JSON (dict/list/str/int/float/bool/None).
"""
from __future__ import annotations

from typing import Any

import cv2
import numpy as np
from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from ...acquisition.base import FrameStatus
from ...inspect import CaptureError, CaptureNotFound, CaptureStore, get_captures, get_jobs
from ...runtime.services import ServiceError
from ..deps import get_ctx
from ._common import not_found, require_at_least

router = APIRouter()
MAX_UPLOAD = 80 * 1024 * 1024
IMMUTABLE = "private, max-age=31536000, immutable"


def _store(request: Request) -> CaptureStore:
    return get_captures(get_ctx(request))


def _guard(fn: Any, *args: Any, **kw: Any) -> Any:
    try:
        return fn(*args, **kw)
    except CaptureNotFound as exc:
        raise not_found(f"Capture {exc.args[0] if exc.args else ''} not found.") from exc
    except CaptureError as exc:
        raise HTTPException(400, detail=str(exc)) from exc


def _small(meta: Any) -> dict[str, Any]:
    """The scalar (and small dict) entries of a frame's meta, for the capture's source."""
    out: dict[str, Any] = {}
    for k, v in dict(meta or {}).items():
        if len(out) >= 40:
            break
        if isinstance(v, (str, int, float, bool)) or v is None:
            out[str(k)] = v if not isinstance(v, str) else v[:300]
        elif isinstance(v, dict) and len(v) <= 12 and all(isinstance(x, (str, int, float, bool)) or x is None
                                                            for x in v.values()):
            out[str(k)] = dict(v)
    return out


def _ptz_pose(ctx: Any, serial: str) -> dict[str, Any] | None:
    """pan / tilt / zoom / focus of a PTZ camera right now, or None (not a PTZ camera, or no PTZ support)."""
    try:
        from ...ptz.service import get_ptz   # noqa: PLC0415 - optional package
        pose = get_ptz(ctx).control(serial).pose()
    except Exception:  # noqa: BLE001 - a picture is still a picture without its pose
        return None
    if not isinstance(pose, dict):
        return None
    return {k: v for k, v in pose.items() if isinstance(v, (int, float, bool, str)) or v is None}


def _audit(request: Request, event: str, user: str, details: dict[str, Any]) -> None:
    audit = getattr(get_ctx(request), "audit", None)
    if audit is not None:
        audit.log(event, user, details)


# ------------------------------------------------------------------------------------------------ captures
@router.get("/api/inspect/captures")
def list_captures(request: Request, limit: int = Query(50, ge=1, le=500), kind: str | None = None) -> dict[str, Any]:
    return {"items": _store(request).list(limit=limit, kind=kind)}


@router.get("/api/inspect/captures/{cid}")
def capture_meta(cid: str, request: Request) -> dict[str, Any]:
    return _guard(_store(request).meta, cid)


@router.get("/api/inspect/captures/{cid}/image.png")
def capture_image(cid: str, request: Request) -> FileResponse:
    store = _store(request)
    _guard(store.meta, cid)
    return FileResponse(store.root / cid / "image.png", media_type="image/png", headers={"Cache-Control": IMMUTABLE})


@router.get("/api/inspect/captures/{cid}/preview.jpg")
def capture_preview(cid: str, request: Request, w: int = Query(1600, ge=32, le=8192)) -> Response:
    data = _guard(_store(request).preview_jpeg, cid, w)
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": IMMUTABLE})


@router.get("/api/inspect/captures/{cid}/artifact/{filename}")
def capture_artifact(cid: str, filename: str, request: Request) -> FileResponse:
    path = _guard(_store(request).artifact_path, cid, filename)
    media = "application/json" if path.suffix == ".json" else "image/png"
    return FileResponse(path, media_type=media, headers={"Cache-Control": "no-store"})


@router.post("/api/inspect/captures/upload")
async def upload_capture(request: Request, file: UploadFile = File(...), title: str = Form("")) -> dict[str, Any]:
    user = require_at_least(request, "technician")
    data = await file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, detail="Picture larger than 80 MB.")
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_UNCHANGED)
    if img is None:
        raise HTTPException(400, detail="Not a picture this station can read (PNG, JPEG, BMP or TIFF).")
    name = (file.filename or "")[:200]
    meta = _guard(_store(request).create, img, kind="upload", user=user["name"], title=title or name,
                  source={"file": name})
    _audit(request, "inspect.capture_upload", user["name"], {"capture": meta["id"], "file": name})
    return meta


class FromCameraBody(BaseModel):
    serial: str
    title: str = ""


@router.post("/api/inspect/captures/from-camera")
def capture_from_camera(body: FromCameraBody, request: Request) -> dict[str, Any]:
    user = require_at_least(request, "technician")
    ctx = get_ctx(request)
    frame = ctx.fleet.snapshot(body.serial)          # ServiceError when the camera gives no picture
    status = FrameStatus(int(getattr(frame, "status", FrameStatus.OK)))
    img = getattr(frame, "image", None)
    if img is None or not isinstance(img, np.ndarray) or img.size == 0 or status not in (FrameStatus.OK,
                                                                                            FrameStatus.NON_PRODUCTION):
        meta = dict(getattr(frame, "meta", None) or {})
        why = meta.get("message") or meta.get("error") or status.name
        raise ServiceError("capture-failed", f"Camera {body.serial} gave no picture: {why}",
                           str(meta.get("action") or "Check the camera on the Cameras page and retry."))
    src = {"camera": body.serial, "frame_id": int(frame.frame_id), "timestamp_ns": int(frame.timestamp_ns),
           "status": status.name, "frame_meta": _small(frame.meta)}
    if "ptz" not in src["frame_meta"]:
        pose = _ptz_pose(ctx, body.serial)       # USB frames do not carry the pose: ask the PTZ service (lane PTZ)
        if pose:
            src["frame_meta"]["ptz"] = pose
    return _guard(_store(request).create, img, kind="frame", user=user["name"],
                  title=body.title or f"Camera {body.serial}", source=src)


class FromResultBody(BaseModel):
    inspection_id: int
    role: str | None = None


@router.post("/api/inspect/captures/from-result")
def capture_from_result(body: FromResultBody, request: Request) -> dict[str, Any]:
    user = require_at_least(request, "technician")
    ctx = get_ctx(request)
    from .results import _evidence, get_result   # noqa: PLC0415 - only needed here
    role = body.role
    if not role:
        r = get_result(ctx, body.inspection_id)
        roles = list((r.evidence or {}).keys())
        if not roles:
            raise not_found(f"Inspection {body.inspection_id} has no picture.")
        role = roles[0]
    r, _, img = _evidence(ctx, body.inspection_id, role)
    total = getattr(getattr(r, "total", None), "name", None) or str(getattr(r, "total", ""))
    src = {"inspection_id": int(body.inspection_id), "role": role, "program": getattr(r, "program_number", None),
           "revision": getattr(r, "program_revision", None), "total": total}
    return _guard(_store(request).create, img, kind="result", user=user["name"],
                  title=f"Inspection #{body.inspection_id} ({role})", source=src)


class UpdateBody(BaseModel):
    title: str | None = None
    px_per_mm: float | None = None
    pinned: bool | None = None


@router.post("/api/inspect/captures/{cid}/update")
def update_capture(cid: str, body: UpdateBody, request: Request) -> dict[str, Any]:
    require_at_least(request, "technician")
    return _guard(_store(request).update, cid, title=body.title, px_per_mm=body.px_per_mm, pinned=body.pinned)


@router.delete("/api/inspect/captures/{cid}")
def delete_capture(cid: str, request: Request) -> dict[str, Any]:
    user = require_at_least(request, "engineer")
    store = _store(request)
    meta = _guard(store.meta, cid)
    _audit(request, "inspect.capture_delete", user["name"], {"capture": cid, "kind": meta.get("kind"),
                                                              "title": meta.get("title")})
    _guard(store.delete, cid)
    return {"deleted": cid}


# ------------------------------------------------------------------------------------------------ jobs
@router.get("/api/jobs")
def list_jobs(request: Request, limit: int = Query(30, ge=1, le=100), kind: str | None = None) -> dict[str, Any]:
    return {"items": get_jobs(get_ctx(request)).list(limit=limit, kind=kind)}


@router.get("/api/jobs/{job_id}")
def job_state(job_id: str, request: Request, partial_since: int = Query(0, ge=0)) -> dict[str, Any]:
    job = get_jobs(get_ctx(request)).get(job_id)
    if job is None:
        raise not_found(f"Job {job_id} not found (finished jobs are kept for a while only).")
    return job.view(partial_since=partial_since)


@router.post("/api/jobs/{job_id}/cancel")
def job_cancel(job_id: str, request: Request) -> dict[str, Any]:
    user = require_at_least(request, "technician")
    mgr = get_jobs(get_ctx(request))
    job = mgr.get(job_id)
    if job is None:
        raise not_found(f"Job {job_id} not found.")
    ok = mgr.cancel(job_id)
    if ok:
        _audit(request, "inspect.job_cancel", user["name"], {"job": job_id, "kind": job.kind})
    return {"cancelled": ok, "job": job.view(with_result=False)}
