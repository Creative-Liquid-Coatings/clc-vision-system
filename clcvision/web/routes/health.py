"""Health page and operations API (lane OPS, Casey's item 9: reliability).

GET  /health                                   page (technician and above; operators see the RUN-mode lock)
GET  /api/health                               short JSON for monitoring, no sign-in: ok, status, level (green /
                                               yellow / red), version, commit, uptime, restarts; ?detail=1 adds
                                               everything (technician and above)
GET  /api/ops/banner                           disk / camera warning for the banner on every page (anyone)
GET  /api/ops/settings                         disk, retention and backup settings (technician and above)
POST /api/ops/settings                         change them (engineer and above; audited)
POST /api/ops/retention/run                    run the picture clean-up now (engineer and above; audited)
POST /api/ops/retention/pin                    {inspection_id, pinned}: keep a result's pictures forever (technician,
                                               engineer, quality; audited)
GET  /api/ops/retention/removed/{id}           "Picture removed by retention (date)" or 404
GET  /api/ops/backups                          backups in <data_dir>/backups (engineer and above)
POST /api/ops/backups                          back up now {include?} (engineer and above; audited)
POST /api/ops/backups/upload                   add a backup zip from elsewhere (multipart "file"; engineer and above)
GET  /api/ops/backups/{name}/download          the zip
GET  /api/ops/backups/{name}/preview           verify + what a restore would change (?parts=a,b)
POST /api/ops/backups/{name}/restore           {parts?, confirm: "RESTORE"}: safety backup, stage, restart
POST /api/ops/restore/cancel                   drop a staged restore that has not been applied yet
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Any

from fastapi import APIRouter, File, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from ...ops import backup as backup_mod
from ...ops import get_ops
from ...ops import health as health_mod
from ...ops import janitor as janitor_mod
from ...runtime.services import ServiceError
from ..deps import ROLE_RANK, current_user, get_ctx, render, require_role
from ._common import station_id

router = APIRouter()

ENGINEER = ("engineer", "quality")          # engineer and above (admin is always allowed)
TECH_UP = ("technician", "engineer", "quality")
MAX_UPLOAD = 4 * 1024 ** 3


def _ops(request: Request) -> Any:
    return get_ops(get_ctx(request))


def _is_tech(request: Request) -> bool:
    return ROLE_RANK.get(current_user(request)["role"], 0) >= ROLE_RANK["technician"]


@router.get("/health", response_class=HTMLResponse, include_in_schema=False)
def health_page(request: Request) -> HTMLResponse:
    return render(request, "health.html", page="health", title="Health")


@router.get("/api/health")
def health(request: Request, detail: int = 0) -> dict[str, Any]:
    """Short answer for monitoring (no sign-in) - the watchdog polls it; detail=1 for technicians and above."""
    errors = list(getattr(request.app.state, "route_errors", []) or [])
    ctx = get_ctx(request)
    base: dict[str, Any] = {"ok": not errors, "status": "degraded" if errors else "ok", "version": request.app.version,
                            "station_id": station_id(ctx), "route_errors": errors,
                            "time": dt.datetime.now(dt.UTC).isoformat(timespec="seconds")}
    if request.query_params.get("from") == "watchdog":
        return base                          # the watchdog only needs an answer: keep it cheap
    try:
        ops = _ops(request)
        short = health_mod.collect(ctx, ops, request.app, detail=bool(detail))
    except Exception as exc:  # noqa: BLE001 - the short answer must always come back
        return {**base, "level": "yellow", "problems": [{"level": "yellow", "area": "Health",
                                                        "text": f"Health facts failed: {exc}", "action": ""}]}
    if detail:
        if not _is_tech(request):
            require_role(request, *TECH_UP)
        return {**base, **short}
    return {**base, "level": short["level"], "commit": short["commit"], "uptime_s": short["uptime_s"],
            "restarts": (short.get("supervisor") or {}).get("restarts"),
            "supervised": bool((short.get("supervisor") or {}).get("running")),
            "disk": {k: (short.get("disk") or {}).get(k) for k in ("level", "free_gb", "free_pct")},
            "problems": [p["text"] for p in short["problems"]]}


@router.get("/api/ops/banner")
def banner(request: Request) -> dict[str, Any]:
    """The one line every page shows when the disk is low (cheap: cached disk level)."""
    d = _ops(request).disk.status()
    if d.get("level") in ("warn", "critical"):
        return {"level": d["level"], "text": d.get("text"), "action": d.get("action"), "href": "/health"}
    return {"level": "ok"}


# ---------------------------------------------------------------- settings
class SettingsBody(BaseModel):
    changes: dict[str, Any]


@router.get("/api/ops/settings")
def get_settings(request: Request) -> dict[str, Any]:
    require_role(request, *TECH_UP)
    from ...ops.settings import LABELS, LIMITS
    return {"settings": _ops(request).settings().to_dict(), "labels": LABELS,
            "limits": {k: list(v) for k, v in LIMITS.items()},
            "can_edit": ROLE_RANK[current_user(request)["role"]] >= ROLE_RANK["engineer"]}


@router.post("/api/ops/settings")
def set_settings(body: SettingsBody, request: Request) -> dict[str, Any]:
    user = require_role(request, *ENGINEER)
    return {"settings": _ops(request).update_settings(body.changes, user["name"]).to_dict()}


# ---------------------------------------------------------------- retention
@router.post("/api/ops/retention/run")
async def retention_run(request: Request) -> dict[str, Any]:
    user = require_role(request, *ENGINEER)
    return await run_in_threadpool(_ops(request).run_janitor, user["name"])


class PinBody(BaseModel):
    inspection_id: int
    pinned: bool = True


@router.post("/api/ops/retention/pin")
def retention_pin(body: PinBody, request: Request) -> dict[str, Any]:
    user = require_role(request, *TECH_UP)
    ops = _ops(request)
    ids = janitor_mod.set_pin(ops.data_dir, body.inspection_id, body.pinned)
    ops._audit("evidence.pin" if body.pinned else "evidence.unpin", user["name"], {"inspection_id": body.inspection_id})
    return {"inspection_id": body.inspection_id, "pinned": body.inspection_id in ids, "pinned_total": len(ids)}


@router.get("/api/ops/retention/pin/{inspection_id}")
def retention_pin_state(inspection_id: int, request: Request) -> dict[str, Any]:
    """QA4 (QA3 open item): the result page's "Keep these pictures" button needs to know whether a result is pinned."""
    return {"inspection_id": inspection_id, "pinned": inspection_id in janitor_mod.load_pins(_ops(request).data_dir)}


@router.get("/api/ops/retention/removed/{inspection_id}")
def retention_removed(inspection_id: int, request: Request) -> dict[str, Any]:
    note = janitor_mod.removed_note(_ops(request).data_dir, inspection_id)
    if note is None:
        raise ServiceError("not_found", f"The pictures of inspection {inspection_id} were not removed by retention.",
                           "")
    return note


# ---------------------------------------------------------------- backups
class BackupBody(BaseModel):
    include: list[str] | None = None


class RestoreBody(BaseModel):
    parts: list[str] | None = None
    confirm: str = ""


@router.get("/api/ops/backups")
def backups(request: Request) -> dict[str, Any]:
    require_role(request, *ENGINEER)
    ops = _ops(request)
    return {"backups": backup_mod.list_backups(ops.data_dir), "folder": str(backup_mod.backups_dir(ops.data_dir)),
            "state": ops.backup_state(), "pending_restore": backup_mod.pending(ops.data_dir),
            "last_restore": backup_mod.last_result(ops.data_dir),
            "parts": {k: backup_mod.LABELS[k] for k in backup_mod.LABELS},
            "default": list(backup_mod.DEFAULT), "optional": list(backup_mod.OPTIONAL),
            "restorable": list(backup_mod.RESTORABLE)}


@router.post("/api/ops/backups")
async def backup_now(request: Request, body: BackupBody | None = None) -> dict[str, Any]:
    user = require_role(request, *ENGINEER)
    ops = _ops(request)
    return await run_in_threadpool(ops.make_backup, user["name"], reason="manual",
                                   include=(body.include if body and body.include else None))


@router.post("/api/ops/backups/upload")
async def backup_upload(request: Request, file: UploadFile = File(...)) -> dict[str, Any]:  # noqa: B008
    user = require_role(request, *ENGINEER)
    ops = _ops(request)
    raw = re.sub(r"[^A-Za-z0-9_.() -]+", "_", (file.filename or "backup.zip").rsplit("\\", 1)[-1].rsplit("/", 1)[-1])
    if not raw.lower().endswith(".zip"):
        raise ServiceError("bad_backup", "Only .zip backups made by this station software can be added.",
                           "Choose a clcv-backup-....zip file.")
    stem = raw[:-4][:80] or "backup"
    name = f"{stem}.zip" if backup_mod.NAME.match(f"{stem}.zip") else f"uploaded-{dt.datetime.now():%Y%m%d-%H%M%S}-{stem}.zip"
    target = backup_mod.backups_dir(ops.data_dir) / name
    target.parent.mkdir(parents=True, exist_ok=True)
    size = 0
    with open(target, "wb") as out:  # noqa: ASYNC230 - small local writes between awaited reads
        while chunk := await file.read(1 << 20):
            size += len(chunk)
            if size > MAX_UPLOAD:
                out.close()
                target.unlink(missing_ok=True)
                raise ServiceError("too_large", "The file is larger than 4 GB.", "Use a backup made by this station.")
            out.write(chunk)
    v = await run_in_threadpool(backup_mod.verify, target, ops.data_dir)
    ops._audit("ops.backup_uploaded", user["name"], {"name": name, "bytes": size, "ok": v["ok"],
                                                    "problems": v["problems"][:5]})
    return {"name": name, "bytes": size, "ok": v["ok"], "problems": v["problems"]}


@router.get("/api/ops/backups/{name}/download")
def backup_download(name: str, request: Request) -> FileResponse:
    require_role(request, *ENGINEER)
    p = backup_mod.resolve(_ops(request).data_dir, name)
    return FileResponse(p, media_type="application/zip", filename=p.name)


@router.get("/api/ops/backups/{name}/preview")
async def backup_preview(name: str, request: Request, parts: str = "") -> dict[str, Any]:
    require_role(request, *ENGINEER)
    ops = _ops(request)
    p = backup_mod.resolve(ops.data_dir, name)
    cats = [x for x in parts.split(",") if x] or None
    return await run_in_threadpool(backup_mod.preview, p, ops.data_dir, cats)


@router.post("/api/ops/backups/{name}/restore")
async def backup_restore(name: str, body: RestoreBody, request: Request) -> dict[str, Any]:
    user = require_role(request, *ENGINEER)
    if body.confirm != "RESTORE":
        raise ServiceError("confirm", "Type RESTORE to confirm the restore.", "The station restarts to finish it.")
    ops = _ops(request)
    out = await run_in_threadpool(ops.stage_restore, name, user["name"], body.parts or None)
    out.pop("preview", None)
    out["message"] = ("Safety backup made. The station restarts now and restores the backup while it starts "
                      "(about 30 s)." if out.get("restarting") else
                      "Safety backup made and the restore is staged. Restart the station to finish it "
                      "(scripts\\stop.ps1, then scripts\\start.ps1).")
    return out


@router.post("/api/ops/restore/cancel")
def restore_cancel(request: Request) -> dict[str, Any]:
    user = require_role(request, *ENGINEER)
    ops = _ops(request)
    info = backup_mod.pending(ops.data_dir)
    done = backup_mod.cancel_pending(ops.data_dir)
    if done:
        ops._audit("ops.restore_cancelled", user["name"], {"backup": (info or {}).get("backup")})
    return {"cancelled": done}
