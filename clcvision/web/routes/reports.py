"""Reports page and API (Casey's item 8: statistics and shift reports).

Technician and above read reports; engineer and above edit the shifts and the automatic report settings (audited).
Operators see the RUN-mode lock screen on /reports, and the API refuses them.

GET  /reports                                   the page
GET  /api/reports/config                        shifts, settings, periods, PDF availability, writer status
POST /api/reports/config                        save shifts + settings (engineer+)
GET  /api/reports/summary?period=&since=&until=&program=&revision=&flag=&camera=
                                                the report (KPI, NG causes, Cp/Cpk, hours, cycle, worst NG) + filter lists
GET  /api/reports/value?...&vprogram=&vrevision=&tool=&key=    histogram + trend of one measured value
GET  /api/reports/results.csv | summary.csv | report.html | report.pdf      exports of the same period and filters
GET  /api/reports/saved                         automatic shift reports on disk
GET  /api/reports/saved/{day}/{file}            one saved file
POST /api/reports/saved/write {period}          write a shift report now (engineer+; e.g. after changing shifts)

The automatic shift report writer is a background thread started by this router's lifespan (the web app's startup),
only on a station with its database (not in the camera-free demo app).
"""
from __future__ import annotations

import datetime as dt
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import cv2
from fastapi import APIRouter, FastAPI, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from ...reports import FLAGS, PERIOD_LABELS, PERIODS, ReportService, ShiftError, get_reports
from ...runtime.services import ServiceError
from ..deps import get_ctx, render
from ._common import log, program_or_none, require_at_least, role_at_least, station_id
from ._imaging import draw_overlays, encode_jpeg, read_image_file
from ._views import jsonable, result_view

THUMB_W = 360


def _picture_fn(ctx: Any):
    def picture(inspection_id: int, role: str) -> bytes | None:
        r = ctx.station.result(int(inspection_id))
        path = (r.evidence or {}).get(role)
        if not path:
            return None
        img = read_image_file(path)
        if img is None:
            return None
        view = result_view(r, program_or_none(ctx, r.program_number, r.program_revision))
        pic = draw_overlays(img, [o for t in view["tools"] if t["camera_role"] == role for o in t["overlays"]])
        h0, w0 = pic.shape[:2]
        if w0 > THUMB_W:
            pic = cv2.resize(pic, (THUMB_W, max(1, round(h0 * THUMB_W / w0))), interpolation=cv2.INTER_AREA)
        return encode_jpeg(pic, 80)
    return picture


def service(ctx: Any) -> ReportService:
    svc = get_reports(ctx)
    if svc.picture is None:
        svc.picture = _picture_fn(ctx)
    return svc


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    svc = None
    try:
        ctx = getattr(app.state, "ctx", None)
        if ctx is not None:
            svc = service(ctx)
            if svc.start():
                log.info("automatic shift reports: writer started (%s)", svc.folder)
    except Exception:  # noqa: BLE001 - reports must never stop the station's web app from starting
        log.exception("automatic shift reports could not start")
    try:
        yield
    finally:
        if svc is not None:
            svc.stop()


router = APIRouter(tags=["reports"], lifespan=_lifespan)


def _bad(exc: ShiftError) -> ServiceError:
    return ServiceError("reports_bad_input", exc.message, exc.action)


def _resolve(request: Request, period: str, since: str | None, until: str | None, program: int | None,
             revision: int | None, flag: str, camera: str | None) -> tuple[ReportService, Any, Any]:
    require_at_least(request, "technician")
    svc = service(get_ctx(request))
    try:
        window = svc.window(period, since=since, until=until)
        f = svc.filters(window, program=program, revision=revision, flag=flag, camera=camera)
    except ShiftError as exc:
        raise _bad(exc) from exc
    return svc, window, f


def _stamp(rep: dict[str, Any]) -> str:
    p = rep["period"]
    return (p.get("start_local") or "")[:16].replace("-", "").replace(":", "").replace("T", "-")


@router.get("/reports", include_in_schema=False)
def reports_page(request: Request) -> HTMLResponse:
    return render(request, "reports.html", page="reports", title="Reports")


@router.get("/api/reports/config")
def get_config(request: Request) -> dict[str, Any]:
    user = require_at_least(request, "technician")
    svc = service(get_ctx(request))
    cfg = svc.config()
    now = dt.datetime.now(dt.timezone.utc)
    cur = cfg.current_shift(now)
    return {"config": cfg.to_dict(), "shifts": [s.to_dict() for s in cfg.shifts], "timezone": cfg.tz_name,
            "periods": [{"key": k, "label": PERIOD_LABELS[k]} for k in PERIODS],
            "flags": list(FLAGS), "current_shift": cur.to_dict(cfg.tz) if cur else None,
            "can_edit": role_at_least(user, "engineer"), "pdf_available": svc.pdf_available(),
            "writer": {**svc.status, "enabled": svc.cache is not None}, "folder": str(svc.folder)}


class ShiftIn(BaseModel):
    id: str = ""
    name: str
    start: str
    end: str


class ConfigIn(BaseModel):
    shifts: list[ShiftIn] = Field(min_length=1, max_length=6)
    auto: bool = True
    keep_days: int = 90
    extra_folder: str = ""
    pdf: bool = True
    timezone: str = ""


@router.post("/api/reports/config")
def save_config(body: ConfigIn, request: Request) -> dict[str, Any]:
    user = require_at_least(request, "engineer")
    svc = service(get_ctx(request))
    try:
        cfg = svc.save_config(body.model_dump(), user["name"])
    except ShiftError as exc:
        raise _bad(exc) from exc
    return {"config": cfg.to_dict(), "shifts": [s.to_dict() for s in cfg.shifts], "timezone": cfg.tz_name}


@router.get("/api/reports/summary")
def summary(request: Request, period: str = "this_shift", since: str | None = None, until: str | None = None,
            program: int | None = Query(None, ge=0, le=999), revision: int | None = Query(None, ge=0),
            flag: str = "production", camera: str | None = None) -> dict[str, Any]:
    svc, window, f = _resolve(request, period, since, until, program, revision, flag, camera)
    rep = svc.report(window, f)
    rep["options"] = svc.options(window)
    names = camera_names(get_ctx(request))
    for cam in rep["options"].get("cameras") or []:     # FIX2: the camera filter showed the serial only
        if isinstance(cam, dict) and names.get(str(cam.get("serial"))):
            cam["name"] = names[str(cam["serial"])]
    return rep


def camera_names(ctx: Any) -> dict[str, str]:
    """serial -> the name people know the camera by (device name, else the camera's own id, else its model)."""
    out: dict[str, str] = {}
    try:
        cams = jsonable(ctx.fleet.cameras()) or []
    except Exception:   # noqa: BLE001 - names are a nicety; the filter still works with serials
        return out
    for cam in cams:
        if not isinstance(cam, dict):
            continue
        ident = cam.get("identity") or {}
        serial = str(cam.get("serial") or ident.get("serial") or "")
        if not serial:
            continue
        for name in (cam.get("name"), (cam.get("details") or {}).get("name"), ident.get("user_id"),
                     cam.get("model"), ident.get("model")):
            if name and str(name).strip() and str(name).strip() != serial:
                out[serial] = str(name).strip()
                break
    return out


@router.get("/api/reports/value")
def value_detail(request: Request, tool: str, key: str, vprogram: int = Query(ge=0, le=999),
                 vrevision: int = Query(ge=0), period: str = "this_shift", since: str | None = None,
                 until: str | None = None, program: int | None = None, revision: int | None = None,
                 flag: str = "production", camera: str | None = None) -> dict[str, Any]:
    svc, window, f = _resolve(request, period, since, until, program, revision, flag, camera)
    return svc.value_detail(f, vprogram, vrevision, tool, key)


@router.get("/api/reports/results.csv")
def results_csv(request: Request, period: str = "this_shift", since: str | None = None, until: str | None = None,
                program: int | None = None, revision: int | None = None, flag: str = "production",
                camera: str | None = None) -> StreamingResponse:
    svc, window, f = _resolve(request, period, since, until, program, revision, flag, camera)
    rep = svc.report(window, f)
    name = f"results-{station_id(get_ctx(request))}-{_stamp(rep)}.csv"
    return StreamingResponse((chunk.encode("utf-8") for chunk in svc.results_csv(rep, f)),
                             media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/api/reports/summary.csv")
def summary_csv(request: Request, period: str = "this_shift", since: str | None = None, until: str | None = None,
                program: int | None = None, revision: int | None = None, flag: str = "production",
                camera: str | None = None) -> Response:
    svc, window, f = _resolve(request, period, since, until, program, revision, flag, camera)
    rep = svc.report(window, f)
    name = f"report-{station_id(get_ctx(request))}-{_stamp(rep)}.csv"
    return Response(svc.summary_csv(rep).encode("utf-8"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/api/reports/report.html")
def report_html(request: Request, period: str = "this_shift", since: str | None = None, until: str | None = None,
                program: int | None = None, revision: int | None = None, flag: str = "production",
                camera: str | None = None, print: bool = False) -> HTMLResponse:  # noqa: A002 - query name
    svc, window, f = _resolve(request, period, since, until, program, revision, flag, camera)
    rep = svc.report(window, f)
    text = svc.html(rep)
    if print:
        text = text.replace("</body>", "<script>window.addEventListener('load', () => setTimeout(() => window.print(), "
                                       "300));</script></body>")
    return HTMLResponse(text)


@router.get("/api/reports/report.pdf")
def report_pdf(request: Request, period: str = "this_shift", since: str | None = None, until: str | None = None,
               program: int | None = None, revision: int | None = None, flag: str = "production",
               camera: str | None = None) -> Response:
    svc, window, f = _resolve(request, period, since, until, program, revision, flag, camera)
    rep = svc.report(window, f)
    with tempfile.TemporaryDirectory(prefix="clcv-rep-") as tmp:
        out = Path(tmp) / "report.pdf"
        info = svc.pdf(rep, out)
        if not info.get("ok"):
            raise ServiceError("pdf_unavailable", info.get("error", "PDF printing failed."),
                               info.get("action", "Open the printable report and use Print -> Save as PDF."))
        data = out.read_bytes()
    name = f"report-{station_id(get_ctx(request))}-{_stamp(rep)}.pdf"
    return Response(data, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/api/reports/saved")
def saved(request: Request, limit: int = Query(200, ge=1, le=2000)) -> dict[str, Any]:
    require_at_least(request, "technician")
    svc = service(get_ctx(request))
    cfg = svc.config()
    return {"items": svc.saved(limit), "folder": str(svc.folder), "keep_days": cfg.settings["keep_days"],
            "extra_folder": cfg.settings["extra_folder"], "auto": cfg.settings["auto"],
            "writer": {**svc.status, "enabled": svc.cache is not None}}


@router.get("/api/reports/saved/{day}/{name}")
def saved_file(day: str, name: str, request: Request) -> Response:
    require_at_least(request, "technician")
    path = service(get_ctx(request)).saved_file(day, name)
    if path is None:
        return Response(b'{"error":"not_found","message":"This saved report does not exist (or was removed after its '
                        b'keep time).","action":""}', status_code=404, media_type="application/json")
    media = {"html": "text/html; charset=utf-8", "csv": "text/csv; charset=utf-8", "pdf": "application/pdf",
             "json": "application/json"}[path.suffix.lstrip(".")]
    inline = path.suffix in (".html", ".pdf")
    return FileResponse(path, media_type=media, filename=f"{day}-{path.name}",
                        content_disposition_type="inline" if inline else "attachment")


class WriteIn(BaseModel):
    period: str = "last_shift"


@router.post("/api/reports/saved/write")
def write_now(body: WriteIn, request: Request) -> dict[str, Any]:
    """Write (or rewrite) the saved report of this or the last shift now."""
    require_at_least(request, "engineer")
    svc = service(get_ctx(request))
    if body.period not in ("this_shift", "last_shift"):
        raise ServiceError("reports_bad_input", "Only a shift can be saved as a shift report.",
                           "Choose This shift or Last shift.")
    try:
        window = svc.window(body.period)
    except ShiftError as exc:
        raise _bad(exc) from exc
    if window.shift is None:
        raise ServiceError("reports_no_shift", "No shift is defined for this time.", "Check the shift times.")
    return svc.write_shift_report(window)
