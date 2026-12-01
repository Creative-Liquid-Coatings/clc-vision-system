"""Results: filterable list, CSV export, evidence view and evidence images (raw PNG and overlay JPEG).

Filters passed to StationService.results(filters=...): total (int TotalStatus), program_number (int),
source (str), is_test (bool), challenge (bool: challenge results only / none), first_fail (str),
since / until (ISO-8601 strings, compared with started_at).
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from fastapi import APIRouter, Query, Request
from fastapi.responses import FileResponse, Response

from ...model.results import InspectionResult
from ...model.status import TotalStatus
from ...runtime.services import AppContext, ServiceError
from ...runtime.quality_watch import BATCH_FIELDS
from ..deps import get_ctx
from ._common import not_found, program_or_none, station_id
from ._imaging import draw_overlays, encode_jpeg, encode_png, read_image_file
from ._views import result_summary, result_view, sig_hex

router = APIRouter(prefix="/api", tags=["results"])

MAX_PAGE = 500
MAX_CSV_ROWS = 10_000
FLAGS = ("production", "test", "challenge")
EVIDENCE_CACHE = "private, max-age=86400"   # evidence never changes for a given inspection id


def build_filters(total: str | None, program: int | None, source: str | None, flag: str | None,
                  first_fail: str | None, since: str | None, until: str | None) -> dict[str, Any]:
    """Validate query parameters into the service filter dict; refuse unknown values instead of ignoring them."""
    f: dict[str, Any] = {}
    if total:
        key = total.strip().upper()
        if key == "NOT_OK":       # every judgement but OK (NG, not evaluated, ...): the image history's "NG only"
            f["total"] = [int(s) for s in TotalStatus if s != TotalStatus.OK]
        elif key.isdigit() and int(key) in TotalStatus._value2member_map_:
            f["total"] = int(key)
        elif key in TotalStatus.__members__:
            f["total"] = int(TotalStatus[key])
        else:
            raise ServiceError("bad_filter", f"Unknown total status '{total}'.",
                               "Use one of: " + ", ".join(TotalStatus.__members__) + ", NOT_OK.")
    if program is not None:
        f["program"] = program            # the station's database reads "program" (it was ignored there; 2026-11-25)
        f["program_number"] = program     # the stand-in station of the tests reads this one
    if source:
        f["source"] = source.strip()
    if flag:
        if flag not in FLAGS:
            raise ServiceError("bad_filter", f"Unknown flag '{flag}'.", "Use production, test or challenge.")
        f["is_test"] = flag == "test"
        f["challenge"] = flag == "challenge"
    if first_fail:
        f["first_fail"] = first_fail.strip()
    for name, value in (("since", since), ("until", until)):
        if value:
            try:
                dt.datetime.fromisoformat(value)
            except ValueError as exc:
                raise ServiceError("bad_filter", f"'{name}' is not an ISO date/time.", "Use YYYY-MM-DD or YYYY-MM-DDTHH:MM.") from exc
            f[name] = value
    return f


def get_result(ctx: AppContext, inspection_id: int) -> InspectionResult:
    try:
        return ctx.station.result(inspection_id)
    except (KeyError, LookupError) as exc:
        raise not_found(f"Inspection {inspection_id} does not exist (or was archived).") from exc


@router.get("/results")
def list_results(request: Request, limit: int = Query(50, ge=1, le=MAX_PAGE), offset: int = Query(0, ge=0),
                 total: str | None = None, program: int | None = None, source: str | None = None,
                 flag: str | None = None, first_fail: str | None = None, since: str | None = None,
                 until: str | None = None, count: bool = False) -> dict[str, Any]:
    ctx = get_ctx(request)
    filters = build_filters(total, program, source, flag, first_fail, since, until)
    rows = ctx.station.results(limit=limit + 1, offset=offset, filters=filters)   # one extra row = "has more"
    out = {"items": [result_summary(r) for r in rows[:limit]], "limit": limit, "offset": offset,
           "has_more": len(rows) > limit, "filters": filters}
    if count:                         # "12 of 340" in the image history
        counter = getattr(ctx.station, "count_results", None)
        out["total_count"] = counter(filters) if callable(counter) else None
    return out


def _csv_cell(value: Any) -> Any:
    """Neutralise spreadsheet formulas in text cells (CSV injection) - tool ids and part numbers are user-authored."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


@router.get("/results.csv")
def export_csv(request: Request, total: str | None = None, program: int | None = None, source: str | None = None,
               flag: str | None = None, first_fail: str | None = None, since: str | None = None,
               until: str | None = None) -> Response:
    ctx = get_ctx(request)
    filters = build_filters(total, program, source, flag, first_fail, since, until)
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\r\n")
    w.writerow(["inspection_id", "started_at", "finished_at", "program", "revision", "signature", "variant",
                "part_seq", "total", "first_fail", "reason_code", "source", "is_test", "challenge_part", "cycle_ms",
                "camera_serials", "settings_hashes", *BATCH_FIELDS])
    offset = 0
    while offset < MAX_CSV_ROWS:
        rows = ctx.station.results(limit=min(MAX_PAGE, MAX_CSV_ROWS - offset), offset=offset, filters=filters)
        for r in rows:
            s = result_summary(r)
            w.writerow([_csv_cell(v) for v in (
                s["id"], s["started_at"], s["finished_at"], s["program_number"], s["program_revision"],
                sig_hex(r.program_signature), s["variant"], s["part_seq"], s["total_name"], s["first_fail"] or "",
                "" if s["reason_code"] is None else s["reason_code"], s["source"], int(s["is_test"]),
                s["challenge_part"] or "", "" if s["cycle_ms"] is None else round(s["cycle_ms"], 1),
                ";".join(f"{k}={v}" for k, v in sorted((r.camera_serials or {}).items())),
                ";".join(f"{k}={v}" for k, v in sorted((r.settings_hashes or {}).items())),
                *(r.context.get(key, "") for key in BATCH_FIELDS))])
        if len(rows) < MAX_PAGE:
            break
        offset += len(rows)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M")
    name = f"results-{station_id(ctx)}-{stamp}.csv"
    return Response(out.getvalue().encode("utf-8-sig"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/results/{inspection_id}")
def result_detail(inspection_id: int, request: Request) -> dict[str, Any]:
    ctx = get_ctx(request)
    r = get_result(ctx, inspection_id)
    view = result_view(r, program_or_none(ctx, r.program_number, r.program_revision))
    view["pinned"] = _is_pinned(ctx, inspection_id)
    shadow = getattr(ctx.station, "shadow_result", None)
    view["cosmetic_shadow"] = shadow(inspection_id) if callable(shadow) else None
    return view


def _is_pinned(ctx: AppContext, inspection_id: int) -> bool | None:
    """Lane TIDYA (OPS "Keep this picture"): whether the retention clean-up skips this result's pictures
    (POST /api/ops/retention/pin sets it); None when the station has no operations part."""
    try:
        from ...ops import get_ops
        from ...ops.janitor import load_pins
        return int(inspection_id) in load_pins(get_ops(ctx).data_dir)
    except Exception:  # noqa: BLE001 - the flag is a convenience; the result itself must still load
        return None


def _evidence(ctx: AppContext, inspection_id: int, role: str) -> tuple[InspectionResult, str, np.ndarray]:
    r = get_result(ctx, inspection_id)
    path = (r.evidence or {}).get(role)
    if not path:
        raise not_found(f"Inspection {inspection_id} has no image for camera role '{role}'.")
    img = read_image_file(path)
    if img is None:
        raise not_found(missing_text(ctx, r, role))
    return r, str(path), img


def missing_text(ctx: AppContext, r: InspectionResult, role: str, now: dt.datetime | None = None) -> str:
    """Why an evidence picture is gone, in the words the image viewer uses: removed by the retention clean-up
    (ledger), older than the retention (OK pictures after keep_ok_days, NG after keep_ng_days) or plainly unreadable."""
    from ...ops import data_dir_of
    from ...ops import janitor as janitor_mod
    from ...ops import settings as ops_settings
    stays = "The result record stays; old pictures are cleared to keep the disk free (retention: Health page)."
    try:
        data_dir = data_dir_of(ctx)
        note = janitor_mod.removed_note(data_dir, r.inspection_id)
        if note:
            return f"{note['text']}. {stays}"
        s = ops_settings.load(data_dir)
        keep_ok, keep_ng = int(s.keep_ok_days), int(s.keep_ng_days)
    except Exception:   # noqa: BLE001 - no ops folder (tests, tools): fall back to the defaults
        keep_ok, keep_ng = 30, 180
    age_days = None
    try:
        started = dt.datetime.fromisoformat(str(r.started_at).replace("Z", "+00:00"))
        ref = now or (dt.datetime.now(started.tzinfo) if started.tzinfo else dt.datetime.now())
        age_days = (ref - started).total_seconds() / 86400.0
    except (TypeError, ValueError):
        pass
    keep = keep_ok if r.total == TotalStatus.OK else keep_ng
    if age_days is not None and age_days > keep:
        return (f"The picture of inspection {r.inspection_id} (camera '{role}') is older than the retention: OK pictures "
                f"are removed after {keep_ok} days, NG pictures after {keep_ng} days. {stays}")
    return (f"The picture of inspection {r.inspection_id} (camera '{role}') could not be read from the disk. "
            "The judgement record is still valid; check the evidence store (Diagnostics > disk).")


@router.get("/results/{inspection_id}/image/{role}.png")
def evidence_png(inspection_id: int, role: str, request: Request) -> Response:
    """The lossless evidence image exactly as stored (PNG files are streamed untouched)."""
    _, path, img = _evidence(get_ctx(request), inspection_id, role)
    if Path(path).suffix.lower() == ".png":
        return FileResponse(path, media_type="image/png", headers={"Cache-Control": EVIDENCE_CACHE})
    return Response(encode_png(img), media_type="image/png", headers={"Cache-Control": EVIDENCE_CACHE})


# Thumbnails for the image history grid: small JPEGs with the judgement burned in, kept in memory (evidence never
# changes for an inspection id). The grid loaded 48 full-size overlay JPEGs per page before (2026-11-25).
THUMB_MAX = 600
_thumbs: OrderedDict[tuple[int, str, int], bytes] = OrderedDict()
_thumbs_lock = threading.Lock()


@router.get("/results/{inspection_id}/thumb/{role}.jpg")
def evidence_thumb(inspection_id: int, role: str, request: Request, w: int = Query(360, ge=64, le=960)) -> Response:
    key = (int(inspection_id), role, int(w))
    with _thumbs_lock:
        data = _thumbs.get(key)
        if data is not None:
            _thumbs.move_to_end(key)
    if data is None:
        ctx = get_ctx(request)
        r, _, img = _evidence(ctx, inspection_id, role)
        view = result_view(r, program_or_none(ctx, r.program_number, r.program_revision))
        overlays = [o for t in view["tools"] if t["camera_role"] == role for o in t["overlays"]]
        pic = draw_overlays(img, overlays)
        h0, w0 = pic.shape[:2]
        if w0 > w:
            pic = cv2.resize(pic, (int(w), max(1, round(h0 * w / w0))), interpolation=cv2.INTER_AREA)
        data = encode_jpeg(pic, 80)
        with _thumbs_lock:
            _thumbs[key] = data
            while len(_thumbs) > THUMB_MAX:
                _thumbs.popitem(last=False)
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": EVIDENCE_CACHE})


@router.get("/results/{inspection_id}/overlay/{role}.jpg")
def evidence_overlay(inspection_id: int, role: str, request: Request) -> Response:
    """Evidence with the judgement burned in, for export and sharing (the UI draws SVG overlays itself)."""
    ctx = get_ctx(request)
    r, _, img = _evidence(ctx, inspection_id, role)
    view = result_view(r, program_or_none(ctx, r.program_number, r.program_revision))
    overlays = [o for t in view["tools"] if t["camera_role"] == role for o in t["overlays"]]
    return Response(encode_jpeg(draw_overlays(img, overlays)), media_type="image/jpeg",
                    headers={"Cache-Control": EVIDENCE_CACHE})


@router.get("/results/{inspection_id}/first-failure.jpg")
def failure_crop(inspection_id: int, request: Request) -> Response:
    """Crop the failed tool's recorded image coordinates, not a new camera frame."""
    ctx = get_ctx(request)
    result = get_result(ctx, inspection_id)
    view = result_view(result, program_or_none(ctx, result.program_number, result.program_revision))
    first = view["first_fail_detail"] or {}
    if not first.get("crop_url"):
        raise not_found("No failure crop was recorded for this inspection.")
    _, _, image = _evidence(ctx, inspection_id, first["camera_role"])
    tool = next(t for t in view["tools"] if t["tool_id"] == result.first_fail)
    overlays = [o for o in tool["overlays"] if o["label"] != "search"]
    points = np.array([p[:2] for o in overlays for p in o["points"] if len(p) >= 2], dtype=float)
    if not points.size:
        raise not_found("The failed check has no usable image coordinates.")
    height, width = image.shape[:2]
    left, top = np.floor(np.clip(points.min(axis=0) - 24, 0, [width, height])).astype(int)
    right, bottom = np.ceil(np.clip(points.max(axis=0) + 25, 0, [width, height])).astype(int)
    if left >= right or top >= bottom:
        raise not_found("The failed check is outside the recorded image.")
    crop = image[top:bottom, left:right]
    if crop.shape[1] > 520:
        crop = cv2.resize(crop, (520, max(1, round(520 * crop.shape[0] / crop.shape[1]))),
                          interpolation=cv2.INTER_AREA)
    return Response(encode_jpeg(crop), media_type="image/jpeg", headers={"Cache-Control": EVIDENCE_CACHE})


@router.get("/results/{inspection_id}/shadow-crop.jpg")
def shadow_crop(inspection_id: int, request: Request) -> Response:
    from ...runtime.shadow import Pilot, aligned_crop

    ctx = get_ctx(request)
    result = get_result(ctx, inspection_id)
    read = getattr(ctx.station, "shadow_result", None)
    prediction = read(inspection_id) if callable(read) else None
    program = program_or_none(ctx, result.program_number, result.program_revision)
    if (not prediction or prediction["status"] != "complete" or not program
            or result.program_signature != program.plc_signature()):
        raise not_found("No matching AI crop is available.")
    pilot = Pilot.model_validate(program.resources["cosmetic_shadow"])
    check = next(t for t in result.tools if t.tool_id == pilot.locator)
    _, _, image = _evidence(ctx, inspection_id, program.tool(pilot.locator).camera_role)
    crop = aligned_crop(image, check.pose, pilot.box)
    # Confirm this is the exact crop sent to the model before displaying its boxes.
    import hashlib

    ok, png = cv2.imencode(".png", crop)
    if not ok or hashlib.sha256(png.tobytes()).hexdigest() != prediction["crop_sha256"]:
        raise not_found("The stored evidence no longer matches the AI input.")
    h, w = crop.shape[:2]
    overlays = [{"kind": "polygon", "style": "warn", "label": "AI",
                 "points": [[x*w, y*h], [(x+dx)*w, y*h], [(x+dx)*w, (y+dy)*h], [x*w, (y+dy)*h]]}
                for x, y, dx, dy in prediction["regions"]]
    return Response(encode_jpeg(draw_overlays(crop, overlays)), media_type="image/jpeg",
                    headers={"Cache-Control": EVIDENCE_CACHE})
