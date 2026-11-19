"""Image library: collections, thumbnails, full images, uploads and OK/NG labels."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, File, Form, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from ...runtime.services import AppContext, ServiceError
from ..deps import get_ctx
from ._common import clean_text, not_found, require_at_least, station_id
from ._imaging import BytesLRU, encode_jpeg, encode_png, thumbnail
from ._views import jsonable

router = APIRouter(prefix="/api/library", tags=["library"])

MAX_UPLOAD_BYTES = 64 * 1024 * 1024
MAX_FILES = 50
LABEL_FILTERS = ("ok", "ng", "unlabelled")
THUMBS = BytesLRU(512)


class LabelBody(BaseModel):
    label: Literal["ok", "ng", ""]


class CaptureBody(BaseModel):
    collection: str
    role: str | None = "main"
    serial: str | None = None
    count: int = 1
    interval_ms: int = 300
    label: Literal["ok", "ng", ""] = ""
    note: str = ""


def _meta(ctx: AppContext, image_id: str) -> dict[str, Any]:
    try:
        return ctx.library.get(image_id)
    except (KeyError, LookupError) as exc:
        raise not_found(f"Library image '{image_id}' does not exist.") from exc


def _load(ctx: AppContext, image_id: str) -> Any:
    try:
        img = ctx.library.load(image_id)
    except (KeyError, LookupError, FileNotFoundError) as exc:
        raise not_found(f"Library image '{image_id}' does not exist or its file is missing.") from exc
    if img is None:
        raise not_found(f"Library image '{image_id}' could not be read.")
    return img


@router.get("/collections")
def collections(request: Request) -> dict[str, Any]:
    return {"items": jsonable(get_ctx(request).library.collections())}


@router.get("/images")
def images(request: Request, collection: str | None = None, label: str | None = None,
           limit: int = Query(500, ge=1, le=5000)) -> dict[str, Any]:
    if label and label not in LABEL_FILTERS:
        raise ServiceError("bad_filter", f"Unknown label filter '{label}'.", "Use ok, ng or unlabelled.")
    items = jsonable(get_ctx(request).library.list(collection or None, limit=limit))
    if label:
        want = "" if label == "unlabelled" else label
        items = [i for i in items if (i.get("label") or "") == want]
    return {"items": items}


@router.get("/images/{image_id:path}/meta")
def image_meta(image_id: str, request: Request) -> dict[str, Any]:
    return jsonable(_meta(get_ctx(request), image_id))


@router.get("/images/{image_id:path}/thumb.jpg")
def image_thumb(image_id: str, request: Request) -> Response:
    """Max 320 px JPEG, cached in memory: the grid asks for dozens at once while scrolling."""
    ctx = get_ctx(request)
    key = f"{id(ctx.library)}:{image_id}"
    data = THUMBS.get(key)
    if data is None:
        data = encode_jpeg(thumbnail(_load(ctx, image_id), 320), quality=80)
        THUMBS.put(key, data)
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@router.post("/images/{image_id:path}/label")
def set_label(image_id: str, body: LabelBody, request: Request) -> dict[str, Any]:
    user = require_at_least(request, "technician")
    ctx = get_ctx(request)
    _meta(ctx, image_id)
    return jsonable(ctx.library.set_label(image_id, body.label, user["name"]))


@router.get("/images/{image_id:path}.png")
def image_png(image_id: str, request: Request) -> Response:
    ctx = get_ctx(request)
    meta = _meta(ctx, image_id)
    path = str(meta.get("path") or "")
    if path.lower().endswith(".png") and Path(path).is_file():
        return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})
    return Response(encode_png(_load(ctx, image_id)), media_type="image/png",
                    headers={"Cache-Control": "private, max-age=3600"})


@router.post("/capture")
def capture(body: CaptureBody, request: Request) -> dict[str, Any]:
    """Grab fresh images from a station camera role (or any camera by serial) and keep them losslessly (PNG).

    This is how a new part gets its teach and regression images: put a good part in the nest, capture a few,
    label them OK; make the defects (remove a clip, wrong colour...), capture, label NG.
    """
    import time

    user = require_at_least(request, "technician")
    ctx = get_ctx(request)
    collection = clean_text(body.collection, "collection", max_len=60, required=True)
    note = clean_text(body.note or "", "note", max_len=200)
    count = max(1, min(int(body.count or 1), 50))
    serial = clean_text(body.serial or "", "serial", max_len=80)
    role = clean_text(body.role or "main", "role", max_len=40)
    if serial:
        ctx.fleet.preview(serial)                     # opens and keeps the camera for the following snapshots
    added: list[Any] = []
    for i in range(count):
        if i:
            time.sleep(max(0, min(int(body.interval_ms or 0), 10_000)) / 1000.0)
        frame = ctx.fleet.snapshot(serial) if serial else ctx.fleet.grab(station_id(ctx), role, timeout_ms=3000)
        if frame.image.size == 0:
            raise ServiceError("capture_failed", f"No image from {serial or 'role ' + role}: "
                               f"{frame.meta.get('error', frame.status.name)}", frame.meta.get("action") or
                               "Check the camera on the Cameras page (Live view).")
        src = frame.camera_serial or serial or role
        item = ctx.library.add(encode_png(frame.image), f"{collection}_{src}.png", collection, body.label, user["name"])
        ctx.library.write_meta(item["collection"], {item["filename"]: {
            "source": "camera", "camera": src, "role": None if serial else role, "frame_id": frame.frame_id,
            "frame_status": frame.status.name, "note": note}})
        added.append(jsonable(ctx.library.get(item["id"])))
    return {"items": added}


@router.post("/upload")
async def upload(request: Request, files: list[UploadFile] = File(...), collection: str = Form("uploads"),
                 label: str = Form("")) -> dict[str, Any]:
    """Add images to a collection. Size is bounded before reading the next file; the library validates content."""
    user = require_at_least(request, "technician")
    collection = clean_text(collection, "collection", max_len=60, required=True)
    if label not in ("ok", "ng", ""):
        raise ServiceError("bad_label", f"Unknown label '{label}'.", "Use ok, ng or leave it empty.")
    if len(files) > MAX_FILES:
        raise ServiceError("too_many_files", f"At most {MAX_FILES} files per upload.", "Upload in smaller batches.")
    ctx = get_ctx(request)
    added: list[Any] = []
    for f in files:
        data = await f.read(MAX_UPLOAD_BYTES + 1)
        if len(data) > MAX_UPLOAD_BYTES:
            raise ServiceError("too_large", f"{f.filename} is larger than 64 MB.", "Upload a smaller image.")
        name = clean_text(f.filename or "upload.png", "filename", max_len=200, required=True)
        added.append(jsonable(ctx.library.add(data, name, collection, label, user["name"])))
    return {"items": added}
