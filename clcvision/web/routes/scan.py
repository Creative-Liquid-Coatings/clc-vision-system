"""Auto-detect API (Program Studio): scan a new part, list candidates / tool proposals, show the overlay and heat
map, and turn a scan into a draft program or into tools added to the draft open in the studio.

POST /api/scan                      {image_ids? | camera?: {role, frames}, region?, program?, max_candidates?}
GET  /api/scan/{scan_id}            stored result (candidates, proposals, region, timing)
GET  /api/scan/{scan_id}/overlay.png | /heat.png
POST /api/scan/{scan_id}/program    {number?, name, part_numbers?, selected?, teach?} -> saved draft program
POST /api/scan/{scan_id}/apply      {program, selected, teach?} -> the program with the new tools (not saved)
All endpoints need the engineer role (the studio's), like the studio editing endpoints.
"""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

import numpy as np
from fastapi import APIRouter, Body, Request
from fastapi.responses import FileResponse, JSONResponse

from ...acquisition.base import FrameStatus
from ...runtime.services import AppContext, ServiceError
from ...scan import scan_features
from ...scan.build import apply_to_program, build_program
from ...scan.propose import program_scale, propose
from ...scan.store import ScanStore
from ..deps import get_ctx
from ._common import not_found, require_at_least, station_id
from .studio import (_engine_slot, _load_image, _next_number, _revisions, parse_program, program_payload,
                     program_problems, to_jsonable)

log = logging.getLogger(__name__)
router = APIRouter()
MAX_FRAMES = 12
SCAN_CAP = 8


def _store(ctx: AppContext) -> ScanStore:
    return ScanStore(Path(ctx.settings.data_dir) / "scans", cap=SCAN_CAP)


def _role(body: dict[str, Any], program: Any = None) -> str:
    cam = body.get("camera") if isinstance(body.get("camera"), dict) else {}
    role = body.get("role") or cam.get("role")
    if not role and program is not None and getattr(program, "cameras", None):
        role = program.cameras[0].role
    role = str(role or "main").strip()
    if not role or len(role) > 40:
        raise ServiceError("bad-request", "Invalid camera role.", "Use the role of the program camera, e.g. main.")
    return role


def _frames(ctx: AppContext, body: dict[str, Any], role: str) -> tuple[list[np.ndarray], dict[str, Any]]:
    ids = body.get("image_ids")
    if ids:
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise ServiceError("bad-request", "'image_ids' must be a list of library image ids.")
        ids = list(dict.fromkeys(i.strip() for i in ids if i.strip()))[:MAX_FRAMES]
        return [_load_image(ctx, i) for i in ids], {"source": "library", "image_ids": ids}
    cam = body.get("camera")
    if isinstance(cam, dict):
        try:
            n = int(cam.get("frames", 5))
        except (TypeError, ValueError):
            raise ServiceError("bad-request", "'camera.frames' must be a number.") from None
        n = max(1, min(MAX_FRAMES, n))
        station = station_id(ctx)
        frames = []
        provenance = []
        for _ in range(n):
            frame = ctx.fleet.grab(station, role)
            img = getattr(frame, "image", None)
            if frame.status not in (FrameStatus.OK, FrameStatus.NON_PRODUCTION) or not isinstance(img, np.ndarray) or not img.size:
                raise ServiceError("no-image", "The camera did not return a usable image.",
                                   "Check the camera, then scan again.")
            info = {"camera_serial": frame.camera_serial, "frame_id": frame.frame_id,
                    "timestamp_ns": frame.timestamp_ns, "status": frame.status.name,
                    "settings_sha256": frame.settings_hash}
            if frames and (info["camera_serial"] != provenance[0]["camera_serial"]
                           or info["settings_sha256"] != provenance[0]["settings_sha256"]
                           or img.shape != frames[0].shape):
                raise ServiceError("camera-changed", "The camera, its settings, or the frame size changed during the scan.",
                                   "Wait for the camera to settle, then scan again.")
            frames.append(img)
            provenance.append(info)
        return frames, {"source": "camera", "station": station, "role": role, "captures": provenance}
    raise ServiceError("bad-request", "Give 'image_ids' (library images) or 'camera' ({role, frames}).",
                       "Pick an image in the library or use the live camera.")


def _scan_or_404(ctx: AppContext, scan_id: str) -> tuple[ScanStore, dict[str, Any]]:
    store = _store(ctx)
    try:
        return store, store.meta(scan_id)
    except (KeyError, OSError, ValueError):
        raise not_found(f"Scan {scan_id} does not exist (scans are kept for the last {SCAN_CAP} runs).") from None


def _public(meta: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in meta.items() if k not in ("region_raw",)}
    sid = meta["scan_id"]
    out["overlay_url"] = f"/api/scan/{sid}/overlay.png"
    out["heat_url"] = f"/api/scan/{sid}/heat.png"
    return out


@router.post("/api/scan")
def scan_create(request: Request, body: dict[str, Any] = Body(...)) -> JSONResponse:
    require_at_least(request, "engineer")
    ctx = get_ctx(request)
    program = parse_program(body["program"]) if body.get("program") is not None else None
    role = _role(body, program)
    t0 = time.perf_counter()
    frames, source = _frames(ctx, body, role)
    capture_ms = round((time.perf_counter() - t0) * 1000, 1)
    options = dict(body.get("options") or {}) if isinstance(body.get("options"), (dict, type(None))) else {}
    if body.get("max_candidates") is not None:
        options["max_candidates"] = body["max_candidates"]
    try:
        with _engine_slot():
            scan = scan_features(frames, region=body.get("region"), options=options)
    except ValueError as exc:
        raise ServiceError("bad-scan", f"Cannot scan: {exc}", "Check the region and the images.") from exc
    scan.timing_ms["capture" if source["source"] == "camera" else "load_images"] = capture_ms
    s = program_scale(program, role) if program is not None else 1.0
    proposals = propose(scan, px_per_mm=s)
    meta = {"role": role, "px_per_mm": s, "source": source,
            "program": {"number": program.number, "revision": program.revision} if program is not None else None}
    scan_id = _store(ctx).save(scan, frames, proposals, meta)
    _, stored = _scan_or_404(ctx, scan_id)
    stored["timing_ms"]["request"] = round((time.perf_counter() - t0) * 1000, 1)
    return JSONResponse(to_jsonable(_public(stored)))


@router.get("/api/scan/{scan_id}")
def scan_get(request: Request, scan_id: str) -> JSONResponse:
    require_at_least(request, "engineer")
    _, meta = _scan_or_404(get_ctx(request), scan_id)
    return JSONResponse(to_jsonable(_public(meta)))


def _image(request: Request, scan_id: str, name: str) -> FileResponse:
    require_at_least(request, "engineer")
    store, _ = _scan_or_404(get_ctx(request), scan_id)
    try:
        path = store.image_path(scan_id, name)
    except KeyError:
        raise not_found(f"Scan {scan_id} has no {name}.") from None
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


@router.get("/api/scan/{scan_id}/overlay.png")
def scan_overlay(request: Request, scan_id: str) -> FileResponse:
    return _image(request, scan_id, "overlay.png")


@router.get("/api/scan/{scan_id}/heat.png")
def scan_heat(request: Request, scan_id: str) -> FileResponse:
    return _image(request, scan_id, "heat.png")


def _selected(body: dict[str, Any]) -> list[str] | None:
    sel = body.get("selected")
    if sel is None:
        return None
    if not isinstance(sel, list) or not all(isinstance(s, str) for s in sel):
        raise ServiceError("bad-request", "'selected' must be a list of candidate ids.")
    return sel


def _teach_mode(body: dict[str, Any], default: str) -> str:
    mode = body.get("teach", default)
    mode = "all" if mode is True else "none" if mode is False else str(mode)
    if mode not in ("all", "required", "none"):
        raise ServiceError("bad-request", "'teach' must be all, required or none.")
    return mode


@router.post("/api/scan/{scan_id}/program")
def scan_program(request: Request, scan_id: str, body: dict[str, Any] = Body(...)) -> JSONResponse:
    """Draft program from the scan (quality gate + locator + selected checks), proven and taught on the scan
    frames, saved as revision 1 of a new program number. With "new_revision": true an existing number is rebuilt
    (after a lighting or camera change): a draft latest revision is replaced, otherwise a new draft revision is added
    and the approved / active revisions stay as they are."""
    user = require_at_least(request, "engineer")
    ctx = get_ctx(request)
    store, meta = _scan_or_404(ctx, scan_id)
    name = str(body.get("name") or "").strip()
    if not name or len(name) > 120:
        raise ServiceError("bad-request", "The program needs a name (1-120 characters).")
    try:
        number = int(body["number"]) if body.get("number") is not None else _next_number(ctx)
    except (TypeError, ValueError):
        raise ServiceError("bad-request", "'number' must be an integer.") from None
    if not 1 <= number <= 65535:
        raise ServiceError("bad-request", "'number' must be 1-65535 (the PLC program number).")
    if _revisions(ctx, number) and not body.get("new_revision"):
        raise ServiceError("number-in-use", f"No.{int(number):03d} already exists.",
                           "Choose a free number, or rebuild it as a new revision (new_revision).")
    parts = body.get("part_numbers") or []
    if not isinstance(parts, list) or not all(isinstance(p, str) for p in parts):
        raise ServiceError("bad-request", "'part_numbers' must be a list of strings.")
    scan = store.result(scan_id)
    role = str(meta.get("role") or "main")
    with _engine_slot():
        program, report = build_program(scan, store.frames(scan_id), number=number, name=name,
                                         part_numbers=[p.strip() for p in parts if p.strip()][:20],
                                         selected=_selected(body), role=role,
                                         px_per_mm=float(meta.get("px_per_mm") or 1.0),
                                         teach=_teach_mode(body, "all"), author=user["name"],
                                         proposals=meta.get("proposals"))
    errors, _ = program_problems(program)
    if errors:
        raise ServiceError("invalid-program", "The draft is not valid: " + " ".join(errors[:3]),
                           "Report this auto-detect defect; scan again with fewer candidates.")
    saved = ctx.programs.save_draft(program, user["name"])
    return JSONResponse(to_jsonable({"program": program_payload(ctx, user, saved), "report": report}))


@router.post("/api/scan/{scan_id}/apply")
def scan_apply(request: Request, scan_id: str, body: dict[str, Any] = Body(...)) -> JSONResponse:
    """Add selected proposals to the studio draft (sent as 'program'); nothing is saved - the studio commits the
    returned program as one undoable step."""
    require_at_least(request, "engineer")
    ctx = get_ctx(request)
    store, meta = _scan_or_404(ctx, scan_id)
    program = parse_program(body.get("program"))
    role = _role(body, program) if body.get("role") else str(meta.get("role") or "main")
    selected = _selected(body)
    if not selected:
        raise ServiceError("bad-request", "Select at least one candidate.", "Tick candidates in the list.")
    with _engine_slot():
        updated, report = apply_to_program(program, store.result(scan_id), store.frames(scan_id), selected,
                                           role=role, teach=_teach_mode(body, "required"))
    return JSONResponse(to_jsonable({"program": updated.model_dump(mode="json"), "report": report}))
