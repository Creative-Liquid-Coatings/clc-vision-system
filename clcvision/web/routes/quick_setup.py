"""Guided quick setup API (night 2, lane SETUP, 2026-11-23): the step flow of the "New part" page for a fixed camera
(1 Camera -> 2 Master images -> 3 Part position -> 4 Checks -> 5 Test -> 6 Save & run) with the arch liner recipe.

POST /api/quick-setup/readability     {image_ids, region?} -> plain-words readability of each master (no OCR)
POST /api/quick-setup                 {image_ids, region?, clips?, paint?, name?, camera_serial?} -> a setup session:
                                      the proposed, taught program (not saved yet), its report and the check boxes
GET  /api/quick-setup/{sid}           the session
POST /api/quick-setup/{sid}/test      {image_ids?} -> OK / NG per image (masters + extra library images) with the
                                      first failing check
GET  /api/quick-setup/{sid}/view/{image_id}.jpg   the picture with the program's overlays
POST /api/quick-setup/{sid}/tool/{tool_id}        {roi?: {x, y, w, h} image px on master 1, limits?, enabled?}
POST /api/quick-setup/{sid}/reteach   {add_image_ids?} -> re-teach the locator, clips and paint on the masters
POST /api/quick-setup/{sid}/save      {number?, name?, part_numbers?, trial?} -> saved draft (+ on trial)
Engineer role, like the studio editing endpoints. Sessions live in <data_dir>/quick_setup/<sid>/ (newest 6 kept).
"""
from __future__ import annotations

import json
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import numpy as np
from fastapi import APIRouter, Body, Request
from fastapi.responses import JSONResponse, Response

from ...inspect.orientation_training import OrientationViewError, require_proof, review_map
from ...inspect.partmap import PartMapError, analyze
from ...model.program import Program
from ...runtime.services import AppContext, ServiceError
from ...setup import arch_liner as A
from ...setup import readability as R
from ..deps import get_ctx
from ._common import not_found, require_at_least
from .studio import (
    _engine_slot,
    _load_image,
    _next_number,
    _revisions,
    program_payload,
    program_problems,
    to_jsonable,
)

router = APIRouter()
MAX_MASTERS = 8
MAX_TEST = 24
KEEP = 6
_LOCK = threading.Lock()
_VIEWS: dict[tuple[str, str, str], bytes] = {}


def _root(ctx: AppContext) -> Path:
    return Path(ctx.settings.data_dir) / "quick_setup"


def _ids(raw: Any, field: str, limit: int, required: bool = True) -> list[str]:
    if raw is None and not required:
        return []
    if not isinstance(raw, list) or not all(isinstance(i, str) for i in raw):
        raise ServiceError("bad-request", f"'{field}' must be a list of library image ids.")
    ids = list(dict.fromkeys(i.strip() for i in raw if i.strip()))
    if required and not ids:
        raise ServiceError("bad-request", "Take or pick at least one picture of a good part.",
                           "Use 'Take pictures' in step 2, or pick pictures from the library.")
    if len(ids) > limit:
        raise ServiceError("bad-request", f"At most {limit} pictures here.")
    return ids


def _frames(ctx: AppContext, ids: list[str]) -> list[np.ndarray]:
    return [_load_image(ctx, i) for i in ids]


def _sid_dir(ctx: AppContext, sid: str) -> Path:
    if not sid or not all(c in "0123456789abcdef" for c in sid) or len(sid) != 12:
        raise not_found("No such setup.")
    d = _root(ctx) / sid
    if not (d / "meta.json").exists():
        raise not_found("No such setup (it may have been replaced by newer ones).")
    return d


def _load(ctx: AppContext, sid: str) -> tuple[dict[str, Any], Program]:
    d = _sid_dir(ctx, sid)
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    program = Program.model_validate_json((d / "program.json").read_text(encoding="utf-8"))
    return meta, program


def _write(ctx: AppContext, meta: dict[str, Any], program: Program) -> None:
    d = _root(ctx) / meta["setup_id"]
    d.mkdir(parents=True, exist_ok=True)
    meta["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    meta["program_sha"] = program.content_sha256()[:16]
    (d / "program.json.tmp").write_text(program.model_dump_json(), encoding="utf-8")
    (d / "program.json.tmp").replace(d / "program.json")
    (d / "meta.json.tmp").write_text(json.dumps(to_jsonable(meta)), encoding="utf-8")
    (d / "meta.json.tmp").replace(d / "meta.json")


def _prune(ctx: AppContext) -> None:
    root = _root(ctx)
    if not root.exists():
        return
    dirs = sorted((p for p in root.iterdir() if p.is_dir()), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in dirs[KEEP:]:
        shutil.rmtree(old, ignore_errors=True)


def _features(ctx: AppContext, serial: Any) -> dict[str, Any]:
    """The bound camera's own current settings (only features that camera has); {} without a camera."""
    if not isinstance(serial, str) or not serial.strip():
        return {}
    try:
        from ...acquisition.dshow import features_from_controls
        info = ctx.fleet.controls(serial.strip())
        return dict(features_from_controls(info.get("controls") or {}))
    except Exception:          # a camera that cannot report its controls: the program writes no settings
        return {}


def _state(meta: dict[str, Any], program: Program) -> dict[str, Any]:
    tools = [t for t in program.tools if not t.id.startswith(A.CLIP_TEMPLATE_PREFIX)]
    return {**meta, "program": {"name": program.name, "number": program.number,
                                "tools": [{"id": t.id, "name": t.name, "type": t.type, "enabled": t.enabled,
                                           "fixture": t.fixture, "required": t.id in (program.resources.get("required_checks") or {}),
                                           "limits": {k: v.model_dump() for k, v in t.limits.items()},
                                           "params": {k: v for k, v in t.params.items()
                                                      if isinstance(v, (int, float, str, bool)) or v is None}}
                                          for t in tools]}}


def _refresh(meta: dict[str, Any], program: Program, frames: list[np.ndarray]) -> None:
    """Re-run the masters: per-check summary, master results and the boxes on master 1."""
    results = [A.run_image(program, f) for f in frames]
    meta["report"]["masters"] = results
    meta["report"]["tools"] = A.describe(program, results)
    meta["report"]["all_ok"] = all(r["ok"] for r in results)
    meta["boxes"] = A.rois_on_image(program, frames[0])


@router.post("/api/quick-setup/readability")
def readability(request: Request, body: dict[str, Any] = Body(...)) -> JSONResponse:
    """Can this camera position work? Code module size, sticker print height, focus and exposure in plain words."""
    require_at_least(request, "engineer")
    ctx = get_ctx(request)
    ids = _ids(body.get("image_ids"), "image_ids", MAX_MASTERS)
    items = []
    with _engine_slot():
        for i, frame in zip(ids, _frames(ctx, ids)):
            try:
                items.append({"image_id": i, **R.check(frame, body.get("region"))})
            except ValueError as exc:
                raise ServiceError("bad-request", str(exc), "Draw the part box again in step 3.") from exc
    return JSONResponse(to_jsonable({"items": items}))


def _orientation(frame: np.ndarray, region: Any) -> dict[str, Any]:
    try:
        part_map = analyze(frame, region=region, options={"kinds": ["outline", "holes"]})
        return review_map(frame, part_map)
    except (OrientationViewError, PartMapError) as exc:
        raise ServiceError("orientation-view", str(exc),
                           "Retake the full part with a margin and its fixed mounting holes in focus.") from exc


@router.post("/api/quick-setup/orientation")
def orientation_preview(request: Request, body: dict[str, Any] = Body(...)) -> JSONResponse:
    require_at_least(request, "engineer")
    ids = _ids([body.get("image_id")], "image_id", 1)
    frame = _load_image(get_ctx(request), ids[0])
    with _engine_slot():
        view = _orientation(frame, body.get("region"))
    return JSONResponse(to_jsonable(view))


@router.post("/api/quick-setup")
def create(request: Request, body: dict[str, Any] = Body(...)) -> JSONResponse:
    """Propose and teach the arch liner program on the masters (nothing is saved to the program store yet)."""
    user = require_at_least(request, "engineer")
    ctx = get_ctx(request)
    ids = _ids(body.get("image_ids"), "image_ids", MAX_MASTERS)
    name = str(body.get("name") or "").strip()[:120]
    features = _features(ctx, body.get("camera_serial"))
    frames = _frames(ctx, ids)
    with _engine_slot():
        orientation = _orientation(frames[0], body.get("region")) if body.get("verify_orientation") is True else None
        try:
            program, report = A.propose(frames, name=name, number=_next_number(ctx), region=body.get("region"),
                                        clips=body.get("clips"), paint=body.get("paint"), camera_features=features)
        except A.RecipeError as exc:
            raise ServiceError("bad-request", str(exc), "Check the pictures and the part box.") from exc
        if orientation:
            try:
                require_proof(program, frames[0], orientation)
            except OrientationViewError as exc:
                raise ServiceError("orientation-view", str(exc)) from exc
            report["orientation_training"] = orientation
            # Gating checks in this new recipe cannot be switched off to get a good score.
            checks = program.resources["required_checks"]
            for tool in program.tools:
                if tool.id == "dm_code" or (tool.id.startswith("clip_") and tool.gating):
                    checks[tool.id] = {"type": tool.type, "camera_role": tool.camera_role,
                                       "fixture": tool.fixture, "minimums": {
                                           key: lim.lo for key, lim in tool.limits.items() if lim.lo is not None},
                                       "fixed_params": tool.params if tool.id == "dm_code" else {}}
            readiness = {"report": report}
            _refresh(readiness, program, frames)
            if not all(any(t["id"] == "locator" and t["status"] == "OK" for t in r["tools"])
                       for r in report["masters"]):
                raise ServiceError("orientation-view", "The taught pose does not pass on every master.",
                                   "Check the selected face, placement and lighting before training again.")
        boxes = A.rois_on_image(program, frames[0])
    program = program.model_copy(update={"author": user["name"]})
    meta = {"setup_id": uuid.uuid4().hex[:12], "image_ids": ids, "region": report["region"],
            "clips": report["clips"], "paint": body.get("paint") or "auto", "camera_serial": body.get("camera_serial"),
            "image_size": [int(frames[0].shape[1]), int(frames[0].shape[0])], "report": report, "boxes": boxes,
            "tests": [], "saved": None, "created": time.strftime("%Y-%m-%dT%H:%M:%S"), "user": user["name"]}
    with _LOCK:
        _write(ctx, meta, program)
        _prune(ctx)
    return JSONResponse(to_jsonable(_state(meta, program)))


@router.get("/api/quick-setup/{sid}")
def get_setup(request: Request, sid: str) -> JSONResponse:
    require_at_least(request, "engineer")
    meta, program = _load(get_ctx(request), sid)
    return JSONResponse(to_jsonable(_state(meta, program)))


@router.post("/api/quick-setup/{sid}/test")
def test(request: Request, sid: str, body: dict[str, Any] = Body(default={})) -> JSONResponse:
    """Run the proposed program on the masters and on extra library pictures."""
    require_at_least(request, "engineer")
    ctx = get_ctx(request)
    meta, program = _load(ctx, sid)
    extra = [i for i in _ids(body.get("image_ids"), "image_ids", MAX_TEST, required=False) if i not in meta["image_ids"]]
    results = []
    with _engine_slot():
        for i in meta["image_ids"] + extra:
            frame = _load_image(ctx, i)
            res = {"image_id": i, "master": i in meta["image_ids"]}
            if tuple(frame.shape[:2][::-1]) != tuple(meta["image_size"]):
                res.update({"ok": False, "total": "NOT_EVALUATED", "tools": [], "time_ms": 0.0,
                            "first_fail": {"id": "", "name": "Picture size",
                                           "message": f"This picture is {frame.shape[1]} x {frame.shape[0]}, the masters "
                                                      f"are {meta['image_size'][0]} x {meta['image_size'][1]}: "
                                                      "another camera or resolution.", "status": "NOT_EVALUATED",
                                           "action": "Test with pictures from the same camera."}})
            else:
                res.update(A.run_image(program, frame))
            results.append(res)
    meta["tests"] = [{k: v for k, v in r.items() if k != "tools"} | {"tools": r.get("tools", [])} for r in results]
    meta["extra_ids"] = extra
    with _LOCK:
        _write(ctx, meta, program)
    ok = sum(1 for r in results if r["ok"])
    return JSONResponse(to_jsonable({"results": results, "ok": ok, "n": len(results)}))


@router.get("/api/quick-setup/{sid}/view/{image_id}.jpg")
def view(request: Request, sid: str, image_id: str, w: int = 1600) -> Response:
    require_at_least(request, "engineer")
    ctx = get_ctx(request)
    meta, program = _load(ctx, sid)
    w = max(320, min(int(w), 3840))
    key = (sid, meta.get("program_sha", ""), f"{image_id}@{w}")
    data = _VIEWS.get(key)
    if data is None:
        frame = _load_image(ctx, image_id)
        with _engine_slot():
            data = A.overlay_jpeg(program, frame, max_w=w)
        with _LOCK:
            if len(_VIEWS) > 24:
                _VIEWS.clear()
            _VIEWS[key] = data
    return Response(content=data, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.post("/api/quick-setup/{sid}/tool/{tool_id}")
def edit_tool(request: Request, sid: str, tool_id: str, body: dict[str, Any] = Body(...)) -> JSONResponse:
    """Quick fixes without leaving the flow: move / resize a check's box on master 1, change a limit, switch a
    check on or off. Moving the part box (locator) re-teaches it."""
    require_at_least(request, "engineer")
    ctx = get_ctx(request)
    meta, program = _load(ctx, sid)
    spec = program.tool(tool_id)
    if spec is None or tool_id.startswith(A.CLIP_TEMPLATE_PREFIX):
        raise not_found(f"No check '{tool_id}' in this setup.")
    protected = (program.resources.get("required_checks") or {}).get(tool_id)
    if protected and (body.get("enabled") is False or body.get("roi") is not None or body.get("limits") is not None):
        raise ServiceError("required-check", "This check is required. Return to Teach Position to rebuild it.")
    frames = _frames(ctx, meta["image_ids"])
    with _engine_slot():
        try:
            if body.get("roi") is not None:
                program = A.set_roi(program, tool_id, body["roi"], frames[0])
                if tool_id == "locator" or tool_id.startswith("clip_"):
                    program = A.teach_all(program, frames, meta["report"])
            if body.get("limits") is not None:
                if not isinstance(body["limits"], dict):
                    raise A.RecipeError("limits must be {name: {lo, hi}}")
                program = A.set_limits(program, tool_id, body["limits"])
            if body.get("enabled") is not None:
                program.tool(tool_id).enabled = bool(body["enabled"])
        except A.RecipeError as exc:
            raise ServiceError("bad-request", str(exc)) from exc
        _refresh(meta, program, frames)
    with _LOCK:
        _write(ctx, meta, program)
    return JSONResponse(to_jsonable(_state(meta, program)))


@router.post("/api/quick-setup/{sid}/reteach")
def reteach(request: Request, sid: str, body: dict[str, Any] = Body(default={})) -> JSONResponse:
    """Re-teach the part, the clips and the paint on the masters (optionally adding more good-part pictures)."""
    require_at_least(request, "engineer")
    ctx = get_ctx(request)
    meta, program = _load(ctx, sid)
    add = [i for i in _ids(body.get("add_image_ids"), "add_image_ids", MAX_MASTERS, required=False)
           if i not in meta["image_ids"]]
    ids = (meta["image_ids"] + add)[:MAX_MASTERS]
    frames = _frames(ctx, ids)
    if any(f.shape[:2] != frames[0].shape[:2] for f in frames):
        raise ServiceError("bad-request", "All master pictures must come from the same camera and resolution.")
    with _engine_slot():
        try:
            program = A.teach_all(program, frames, meta["report"])
        except Exception as exc:          # TeachError and friends: say it plainly, keep the session
            raise ServiceError("teach-failed", f"Re-teach failed: {exc}", "Check the part box in step 3.") from exc
        meta["image_ids"] = ids
        _refresh(meta, program, frames)
    with _LOCK:
        _write(ctx, meta, program)
    return JSONResponse(to_jsonable(_state(meta, program)))


@router.post("/api/quick-setup/{sid}/save")
def save(request: Request, sid: str, body: dict[str, Any] = Body(default={})) -> JSONResponse:
    """Save the program as a draft and put it on trial on this station (Run then shows its results)."""
    user = require_at_least(request, "engineer")
    ctx = get_ctx(request)
    meta, program = _load(ctx, sid)
    try:
        number = int(body["number"]) if body.get("number") not in (None, "") else _next_number(ctx)
    except (TypeError, ValueError):
        raise ServiceError("bad-request", "'number' must be an integer.") from None
    if not 1 <= number <= 65535:
        raise ServiceError("bad-request", "'number' must be 1-65535 (the PLC program number).")
    saved_before = meta.get("saved") or {}
    if _revisions(ctx, number) and saved_before.get("number") != number:
        raise ServiceError("number-in-use", f"Program number {number} already exists.", "Choose a free number.")
    name = str(body.get("name") or program.name).strip()
    if not name or len(name) > 120:
        raise ServiceError("bad-request", "The program needs a name (1-120 characters).")
    parts = body.get("part_numbers") or []
    if not isinstance(parts, list) or not all(isinstance(p, str) for p in parts):
        raise ServiceError("bad-request", "'part_numbers' must be a list of strings.")
    program = program.model_copy(update={"number": number, "name": name, "author": user["name"],
                                         "part_numbers": [p.strip() for p in parts if p.strip()][:20] or
                                         program.part_numbers})
    if meta["report"].get("orientation_training") and not all(
        any(t["id"] == "locator" and t["status"] == "OK" for t in r["tools"])
        for r in meta["report"]["masters"]
    ):
        raise ServiceError("orientation-view", "Orientation must pass on every master before saving this new part.")
    errors, _ = program_problems(program)
    if errors:
        raise ServiceError("invalid-program", "The program is not valid: " + " ".join(errors[:3]))
    saved = ctx.programs.save_draft(program, user["name"])
    trial: dict[str, Any] = {"set": False, "why": ""}
    if body.get("trial", True):
        setter = getattr(ctx.station, "set_trial", None)
        if setter is None:
            trial["why"] = "This station cannot run a program on trial."
        else:
            try:
                setter(saved.number, saved.revision, user["name"])
                trial = {"set": True, "why": ""}
            except ServiceError as exc:
                trial["why"] = exc.message if hasattr(exc, "message") else str(exc)
    meta["saved"] = {"number": saved.number, "revision": saved.revision, "trial": trial}
    with _LOCK:
        _write(ctx, meta, program)
    return JSONResponse(to_jsonable({"saved": meta["saved"], "program": program_payload(ctx, user, saved),
                                     "run_url": "/run"}))
