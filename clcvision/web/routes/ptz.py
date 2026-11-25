"""PTZ routes: cameras that understand their extents, panorama, click-to-aim and scour (2026-11-25, lane PTZ).

GET  /api/ptz/cameras                 [{serial, name, ptz, ranges, calibrated, panorama, via}]           any user
GET  /api/ptz/{serial}                ranges, pose, model summary, panorama + current field of view on it   any user
GET  /api/ptz/{serial}/model          the full extents model                                               any user
POST /api/ptz/{serial}/move           {pan?, tilt?, zoom?, focus?, autofocus?, dpan?, dtilt?, dzoom?, dfocus?, wait?}
POST /api/ptz/{serial}/home           {wait?}
POST /api/ptz/{serial}/aim            {capture_id, x, y, zoom?, wait?}  or {fx, fy, zoom?} (fractions of the live view)
POST /api/ptz/{serial}/capture        {title?} -> capture kind "frame" that records its pose (extra.ptz_pose)
POST /api/ptz/{serial}/calibrate      {levels?} -> job (engineer and above, audited)
POST /api/ptz/{serial}/panorama       {zoom?, pan_range?, tilt_range?, overlap?} -> job -> {capture_id}
POST /api/inspect/scour               {serial, capture_id, polygon, detail, overlap, focus} -> {job_id, estimate}
POST /api/inspect/scour/plan          same body -> the plan and estimate, nothing moves
Moving (move, home, aim, capture, panorama, scour): technician and above. Calibrations and scours are audited.
Refusals are ServiceErrors (409): station-busy, production-camera, ptz-job-running, not-ptz, camera-busy.
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np
from fastapi import APIRouter, Request
from pydantic import BaseModel

from ...acquisition.base import FrameStatus
from ...inspect import CaptureNotFound, get_captures
from ...ptz.control import PtzError
from ...ptz.model import calibrate
from ...ptz.panorama import (
    aim_units,
    build_panorama,
    capture_angles,
    capture_pixels,
    fov_outline,
    grid_from_map,
)
from ...ptz.scour import (
    choose_detail,
    estimate_seconds,
    fixed_scour,
    plan_scour,
    polygon_angles,
    run_scour,
)
from ...ptz.service import get_ptz, service_error
from ...runtime.services import ServiceError
from ..deps import get_ctx
from ._common import not_found, require_at_least

router = APIRouter()


def _audit(request: Request, event: str, user: str, details: dict[str, Any]) -> None:
    audit = getattr(get_ctx(request), "audit", None)
    if audit is not None:
        audit.log(event, user, details)


def _svc(request: Request):
    return get_ptz(get_ctx(request))


def _meta(request: Request, cid: str) -> dict[str, Any]:
    try:
        return get_captures(get_ctx(request)).meta(cid)
    except (CaptureNotFound, KeyError, ValueError):
        raise not_found(f"Capture {cid} not found.") from None


def _err(exc: Exception) -> ServiceError:
    if isinstance(exc, PtzError):
        return ServiceError("ptz-error", str(exc), "Check the camera and the request.")
    return service_error(exc)


def _num(v: Any) -> float | None:
    if v is None:
        return None
    f = float(v)
    if not math.isfinite(f):
        raise ServiceError("bad-value", "Numbers must be finite.", "Correct the value.")
    return f


# ------------------------------------------------------------------------------------------------ read
@router.get("/api/ptz/cameras")
def ptz_cameras(request: Request) -> list[dict[str, Any]]:
    return _svc(request).cameras()


@router.get("/api/ptz/{serial}")
def ptz_camera(serial: str, request: Request) -> dict[str, Any]:
    svc = _svc(request)
    rec = svc._record(serial)
    if rec is None:
        raise not_found(f"Camera {serial} is not known to this station.")
    ptz, ranges = svc.is_ptz(rec)
    out: dict[str, Any] = {"serial": serial, "ptz": ptz, "ranges": ranges, "name": (rec.get("details") or {}).get("name")
                           or rec.get("model") or serial, "bound_roles": svc.bound_roles(serial)}
    busy, mode = svc.station_state()
    job = svc.active_job(serial)
    out["job"] = {"id": job[0], "kind": job[1]} if job else None
    out["station"] = {"busy": busy, "mode": mode}
    out["can_move"] = bool(ptz) and not job and not (out["bound_roles"] and (busy or mode == "production"))
    if out["bound_roles"] and mode == "production":
        out["why_not"] = "The station uses this camera in Production mode."
    elif job:
        out["why_not"] = f"A {job[1]} is running."
    if not ptz:
        return out
    try:
        ctl = svc.control(serial)
        out["ranges"] = ctl.ranges()
        pose = ctl.pose()
        out["pose"] = pose
        m = svc.model(serial, ctl)
        out["model"] = m.summary()
        out["table"] = m.table(5)
        out["hfov"] = round(m.hfov(pose.get("zoom")), 3)
        out["vfov"] = round(m.vfov(pose.get("zoom")), 3)
        out["px_per_deg"] = round(m.ppd(pose.get("zoom")), 3)
        az, el = fov_outline(m, pose, 4)
        out["fov"] = {"az_el": [[round(float(a), 3), round(float(e), 3)] for a, e in zip(az, el)]}
        if m.panorama:
            try:
                pm = get_captures(get_ctx(request)).meta(m.panorama)
                pmap = (pm.get("extra") or {}).get("ptz_map")
                if pmap:
                    g = grid_from_map(pmap)
                    x, y = g.pixels(az, el)
                    out["panorama"] = {"capture_id": m.panorama, "width": pm["width"], "height": pm["height"],
                                       "ptz_map": pmap}
                    out["fov"]["panorama"] = [[round(float(a), 1), round(float(b), 1)] for a, b in zip(x, y)]
            except Exception:  # noqa: BLE001 - panorama deleted: just not shown
                out["panorama"] = None
    except ServiceError as exc:
        out["error"] = exc.to_dict()
    except Exception as exc:  # noqa: BLE001
        out["error"] = _err(exc).to_dict()
    return out


@router.get("/api/ptz/{serial}/model")
def ptz_model(serial: str, request: Request) -> dict[str, Any]:
    svc = _svc(request)
    try:
        m = svc.model(serial)
    except Exception as exc:
        raise _err(exc) from exc
    return {**m.to_dict(), "summary": m.summary(), "table": m.table(9)}


# ------------------------------------------------------------------------------------------------ move
class MoveBody(BaseModel):
    pan: float | None = None
    tilt: float | None = None
    zoom: float | None = None
    focus: float | None = None
    autofocus: bool | None = None
    dpan: float | None = None
    dtilt: float | None = None
    dzoom: float | None = None
    dfocus: float | None = None
    wait: bool = False
    timeout_s: float = 10.0


@router.post("/api/ptz/{serial}/move")
def ptz_move(serial: str, body: MoveBody, request: Request) -> dict[str, Any]:
    require_at_least(request, "technician")
    svc = _svc(request)
    ctl = svc.control(serial)                 # "not-ptz" before any station refusal
    svc.guard(serial)
    try:
        kw: dict[str, Any] = {}
        rel = any(v is not None for v in (body.dpan, body.dtilt, body.dzoom, body.dfocus))
        pose = ctl.pose() if rel else {}
        for axis in ("pan", "tilt", "zoom", "focus"):
            absolute = _num(getattr(body, axis))
            delta = _num(getattr(body, "d" + axis))
            if absolute is not None:
                kw[axis] = absolute
            elif delta is not None and pose.get(axis) is not None:
                kw[axis] = float(pose[axis]) + delta
        if body.autofocus is not None:
            kw["autofocus"] = body.autofocus
        if not kw:
            raise ServiceError("bad-move", "Nothing to move.", "Give pan, tilt, zoom or focus.")
        res = ctl.move(**kw, wait=body.wait, timeout_s=min(max(body.timeout_s, 0.5), 30.0))
        return res.to_dict()
    except ServiceError:
        raise
    except Exception as exc:
        raise _err(exc) from exc


class WaitBody(BaseModel):
    wait: bool = False


@router.post("/api/ptz/{serial}/home")
def ptz_home(serial: str, request: Request, body: WaitBody | None = None) -> dict[str, Any]:
    require_at_least(request, "technician")
    svc = _svc(request)
    ctl = svc.control(serial)
    svc.guard(serial)
    try:
        return ctl.home(wait=bool(body and body.wait)).to_dict()
    except ServiceError:
        raise
    except Exception as exc:
        raise _err(exc) from exc


class AimBody(BaseModel):
    capture_id: str | None = None
    x: float | None = None
    y: float | None = None
    fx: float | None = None
    fy: float | None = None
    zoom: float | None = None
    wait: bool = False


@router.post("/api/ptz/{serial}/aim")
def ptz_aim(serial: str, body: AimBody, request: Request) -> dict[str, Any]:
    """Centre a picture point: a pixel of a capture that knows its pose (panorama, mosaic, PTZ frame), or a point
    of the live view given as fractions (fx, fy) of its width and height."""
    require_at_least(request, "technician")
    svc = _svc(request)
    ctl = svc.control(serial)
    svc.guard(serial)
    try:
        m = svc.model(serial, ctl)
        pose = ctl.pose()
        if body.capture_id:
            if body.x is None or body.y is None:
                raise ServiceError("bad-aim", "Give x and y on the picture.", "Click a point on the picture.")
            meta = _meta(request, body.capture_id)
            az, el = capture_angles(meta, m, _num(body.x), _num(body.y))
        else:
            if body.fx is None or body.fy is None:
                raise ServiceError("bad-aim", "Give capture_id with x, y, or fx, fy on the live view.",
                                   "Click a point on the picture.")
            v = m.view(float(pose["pan"]), float(pose["tilt"]), pose.get("zoom"))
            az, el = v.to_angles(_num(body.fx) * (v.width - 1), _num(body.fy) * (v.height - 1))
        zoom = _num(body.zoom) if body.zoom is not None else pose.get("zoom")
        pan, tilt = aim_units(m, float(az), float(el), zoom, pose)
        kw: dict[str, Any] = {"pan": pan, "tilt": tilt}
        if body.zoom is not None and ctl.ranges().get("zoom"):
            kw["zoom"] = zoom
        reach = {a: (ctl.ranges()[a]["min"] <= kw[a] <= ctl.ranges()[a]["max"]) for a in ("pan", "tilt")}
        res = ctl.move(**kw, wait=body.wait)
        return {**res.to_dict(), "az": round(float(az), 4), "el": round(float(el), 4),
                "reachable": all(reach.values())}
    except ServiceError:
        raise
    except Exception as exc:
        raise _err(exc) from exc


class CaptureBody(BaseModel):
    title: str = ""


@router.post("/api/ptz/{serial}/capture")
def ptz_capture(serial: str, body: CaptureBody, request: Request) -> dict[str, Any]:
    """A frame capture that records where the camera pointed: an overview for aim and scour."""
    user = require_at_least(request, "technician")
    svc = _svc(request)
    try:
        ctl = svc.control(serial)
        frame = ctl.grab()
        pose = ctl.pose()
    except ServiceError:
        raise
    except Exception as exc:
        raise _err(exc) from exc
    status = FrameStatus(int(getattr(frame, "status", FrameStatus.OK)))
    pose_small = {k: pose.get(k) for k in ("pan", "tilt", "zoom", "focus")}
    fm = {k: v for k, v in (frame.meta or {}).items() if isinstance(v, (str, int, float, bool)) or v is None}
    fm["ptz"] = pose_small
    return svc.save_capture(frame.image, kind="frame", user=user["name"], serial=serial,
                            title=body.title or f"Camera {serial} at pan {pose.get('pan')}, tilt {pose.get('tilt')}",
                            extra={"ptz_pose": pose_small},
                            source={"kind": "frame", "frame_id": int(frame.frame_id), "status": status.name,
                                    "timestamp_ns": int(frame.timestamp_ns), "frame_meta": fm})


# ------------------------------------------------------------------------------------------------ jobs
class CalibrateBody(BaseModel):
    levels: int = 5


@router.post("/api/ptz/{serial}/calibrate")
def ptz_calibrate(serial: str, request: Request, body: CalibrateBody | None = None) -> dict[str, Any]:
    user = require_at_least(request, "engineer")
    svc = _svc(request)
    levels = max(2, min(9, int(body.levels if body else 5)))
    ctl = svc.control(serial)
    prior = svc.model(serial, ctl)

    def run(jc: Any) -> dict[str, Any]:
        m = calibrate(ctl, prior, levels=levels, progress=jc.progress, log=jc.log, check=jc.check,
                      user=user["name"])
        m.panorama = prior.panorama
        svc.save_model(m)
        _audit(request, "ptz.calibrate", user["name"], {"camera": serial, "validation": m.validation,
                                                         "summary": {k: v for k, v in m.summary().items()
                                                                     if k in ("hfov_wide", "hfov_tele", "zoom_ratio",
                                                                              "backlash")}})
        return {"model": m.summary(), "table": m.table(9), "levels": m.calibration.get("levels"),
                "seconds": m.calibration.get("seconds")}

    _audit(request, "ptz.calibrate_start", user["name"], {"camera": serial, "levels": levels})
    job = svc.submit("ptz-calibrate", serial, run, user=user["name"], params={"serial": serial, "levels": levels})
    return {"job_id": job.id}


class PanoramaBody(BaseModel):
    zoom: float | None = None
    pan_range: list[float] | None = None
    tilt_range: list[float] | None = None
    overlap: float = 0.3
    title: str = ""
    around: bool = False          # "Around the current view": about 3 x 3 pictures centred on the current pose


@router.post("/api/ptz/{serial}/panorama")
def ptz_panorama(serial: str, request: Request, body: PanoramaBody | None = None) -> dict[str, Any]:
    user = require_at_least(request, "technician")
    body = body or PanoramaBody()
    svc = _svc(request)
    ctl = svc.control(serial)
    m = svc.model(serial, ctl)
    pr = tuple(body.pan_range[:2]) if body.pan_range and len(body.pan_range) >= 2 else None
    tr = tuple(body.tilt_range[:2]) if body.tilt_range and len(body.tilt_range) >= 2 else None
    if body.around and pr is None and tr is None:
        from ...ptz.model import around_view
        pose = ctl.pose()
        pr, tr = around_view(m, pose, body.zoom if body.zoom is not None else pose.get("zoom"))

    def run(jc: Any) -> dict[str, Any]:
        res = build_panorama(ctl, m, zoom=body.zoom, pan_range=pr, tilt_range=tr, overlap=body.overlap,
                             progress=jc.progress, check=jc.check, partial=jc.partial, guard=svc.job_guard(serial, jc),
                             log=jc.log)
        jc.progress(0.99, "Saving")
        meta = svc.save_capture(res["image"], kind="panorama", user=user["name"], serial=serial,
                                title=body.title or f"Panorama of {serial}",
                                extra={"ptz_map": res["ptz_map"], "tiles": res["tiles"],
                                       "registration": {k: v for k, v in res["registration"].items() if k != "pairs"},
                                       "model_calibrated": m.calibrated, "seconds": res["seconds"]},
                                source={"job": jc.job_id})
        m.panorama = meta["id"]
        svc.save_model(m)
        return {"capture_id": meta["id"], "tiles": len(res["tiles"]), "seconds": res["seconds"],
                "width": meta["width"], "height": meta["height"]}

    job = svc.submit("ptz-panorama", serial, run, user=user["name"],
                     params={"serial": serial, "zoom": body.zoom, "pan_range": pr, "tilt_range": tr})
    return {"job_id": job.id}


class ScourBody(BaseModel):
    serial: str
    capture_id: str
    polygon: list[list[float]]
    detail: Any = "fine"
    overlap: float = 0.25
    focus: str = "auto"
    title: str = ""


def _scour_plan(request: Request, body: ScourBody):
    svc = _svc(request)
    meta = _meta(request, body.capture_id)
    if len(body.polygon) < 3 or any(len(p) < 2 for p in body.polygon):
        raise ServiceError("bad-polygon", "Draw an area with at least three corners.", "Draw around the part.")
    for p in body.polygon:
        _num(p[0]), _num(p[1])
    if body.focus not in ("auto", "bracket"):
        raise ServiceError("bad-focus", "focus must be auto or bracket.", "Choose auto or bracket.")
    rec = svc._record(body.serial)
    if rec is None:
        raise not_found(f"Camera {body.serial} is not known to this station.")
    ptz, _ = svc.is_ptz(rec)
    if not ptz:
        return svc, meta, None, None, None, None
    ctl = svc.control(body.serial)
    if not ctl.ranges().get("zoom"):
        return svc, meta, None, None, None, None
    m = svc.model(body.serial, ctl)
    try:
        choice = choose_detail(m, body.detail, meta, body.polygon)
        plan = plan_scour(m, polygon_angles(meta, m, body.polygon), choice["zoom"], body.overlap)
    except PtzError as exc:
        raise ServiceError("scour-plan", str(exc), "Change the area or the detail.") from exc
    return svc, meta, ctl, m, choice, plan


def _plan_view(meta, m, ctl, choice, plan, focus) -> dict[str, Any]:
    pose = ctl.pose()
    outlines = []
    for t in plan["tiles"]:
        v = m.view(t["pan"], t["tilt"], plan["zoom"])
        az, el = v.outline(2)
        try:
            x, y = capture_pixels(meta, m, az, el)
            outlines.append([[round(float(a), 1), round(float(b), 1)] for a, b in zip(np.ravel(x), np.ravel(y))])
        except Exception:  # noqa: BLE001
            outlines.append(None)
    return {"tiles": len(plan["tiles"]), "seconds": estimate_seconds(m, plan, pose, focus), "zoom": plan["zoom"],
            "px_per_deg": round(choice["px_per_deg"], 3),
            "px_per_mm": round(choice["px_per_mm"], 4) if choice["px_per_mm"] else None,
            "mosaic_size": [plan["grid"].width, plan["grid"].height], "skipped": plan["skipped"],
            "clamped": plan["clamped"], "notes": choice["notes"], "outlines": outlines}


@router.post("/api/inspect/scour/plan")
def scour_plan(body: ScourBody, request: Request) -> dict[str, Any]:
    require_at_least(request, "technician")
    svc, meta, ctl, m, choice, plan = _scour_plan(request, body)
    if plan is None:
        return {"tiles": 1, "seconds": 1.0, "fixed": True, "notes": ["no zoom on this camera"]}
    return _plan_view(meta, m, ctl, choice, plan, body.focus)


@router.post("/api/inspect/scour")
def scour(body: ScourBody, request: Request) -> dict[str, Any]:
    user = require_at_least(request, "technician")
    svc, meta, ctl, m, choice, plan = _scour_plan(request, body)
    serial = body.serial
    title = body.title or f"Scour of {meta.get('title') or body.capture_id}"
    if plan is None:                                    # fixed camera: full-resolution crop of a fresh frame
        def run_fixed(jc: Any) -> dict[str, Any]:
            jc.progress(0.2, "Taking a full-resolution picture")
            frame = get_ctx(request).fleet.snapshot(serial)
            img = getattr(frame, "image", None)
            if img is None or getattr(img, "size", 0) == 0:
                raise ServiceError("capture-failed", f"Camera {serial} gave no picture.", "Check the camera.")
            res = fixed_scour(img, meta, body.polygon)
            out = svc.save_capture(res["image"], kind="mosaic", user=user["name"], serial=serial, title=title,
                                   parent=body.capture_id, px_per_mm=res["px_per_mm"],
                                   extra={"flags": res["flags"], "polygon": res["polygon"], "offset": res["offset"],
                                          "tiles": [], "coverage": 1.0, "detail": body.detail},
                                   source={"job": jc.job_id})
            _audit(request, "inspect.scour", user["name"], {"camera": serial, "overview": body.capture_id,
                                                            "mosaic": out["id"], "tiles": 1, "fixed": True})
            return {"capture_id": out["id"], "tiles": 1, "px_per_mm": res["px_per_mm"], "coverage": 1.0,
                    "sharpness": None, "flags": res["flags"]}
        job = svc.submit("scour", serial, run_fixed, user=user["name"], params={"serial": serial, "fixed": True},
                         moves=False)
        _audit(request, "inspect.scour_start", user["name"], {"camera": serial, "overview": body.capture_id,
                                                               "fixed": True})
        return {"job_id": job.id, "estimate": {"tiles": 1, "seconds": 1.0}, "flags": ["no zoom on this camera"]}

    view = _plan_view(meta, m, ctl, choice, plan, body.focus)

    def run(jc: Any) -> dict[str, Any]:
        res = run_scour(ctl, m, meta, body.polygon, detail=body.detail, overlap=body.overlap, focus=body.focus,
                        progress=jc.progress, check=jc.check, partial=jc.partial, guard=svc.job_guard(serial, jc),
                        log=jc.log, plan=plan, choice=choice)
        jc.progress(0.99, "Saving")
        extra = {"ptz_map": res["ptz_map"], "polygon": res["polygon"], "overview_polygon": body.polygon,
                 "detail": body.detail, "zoom": res["zoom"], "px_per_deg": res["px_per_deg"], "tiles": res["tiles"],
                 "coverage": res["coverage"], "sharpness": res["sharpness"], "focus": res["focus"],
                 "registration": {k: v for k, v in res["registration"].items() if k != "pairs"},
                 "estimate_seconds": res["estimate_seconds"], "seconds": res["seconds"], "notes": res["notes"],
                 "flags": [], "model_calibrated": m.calibrated}
        out = svc.save_capture(res["image"], kind="mosaic", user=user["name"], serial=serial, title=title,
                               parent=body.capture_id, px_per_mm=res["px_per_mm"], extra=extra,
                               source={"job": jc.job_id})
        get_captures(get_ctx(request)).save_json(out["id"], "scour", {"tiles": res["tiles"],
                                                                      "registration": res["registration"]})
        _audit(request, "inspect.scour", user["name"], {"camera": serial, "overview": body.capture_id,
                                                        "mosaic": out["id"], "tiles": len(res["tiles"]),
                                                        "coverage": res["coverage"], "seconds": res["seconds"]})
        return {"capture_id": out["id"], "tiles": len(res["tiles"]), "px_per_mm": res["px_per_mm"],
                "coverage": res["coverage"], "sharpness": res["sharpness"], "seconds": res["seconds"],
                "estimate_seconds": res["estimate_seconds"], "notes": res["notes"], "flags": []}

    job = svc.submit("scour", serial, run, user=user["name"],
                     params={"serial": serial, "capture_id": body.capture_id, "detail": body.detail,
                             "tiles": view["tiles"]})
    _audit(request, "inspect.scour_start", user["name"], {"camera": serial, "overview": body.capture_id,
                                                           "tiles": view["tiles"], "estimate_s": view["seconds"],
                                                           "detail": body.detail})
    return {"job_id": job.id, "estimate": {"tiles": view["tiles"], "seconds": view["seconds"]},
            "plan": {k: view[k] for k in ("zoom", "px_per_deg", "px_per_mm", "mosaic_size", "notes", "outlines")}}
