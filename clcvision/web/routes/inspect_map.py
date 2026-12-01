"""Inspect workspace: the part map, identification and "make a program" (lane MAP, 2026-11-25).

GET  /inspect                                      the Inspect page (operators see the lock screen)
POST /api/inspect/analyze      {capture_id, polygon?, options?}  technician+ -> job; writes the capture artifacts
                                                    partmap.json and partmap-overlay.png
GET  /api/inspect/captures/{cid}/partmap           the stored part map (404 when the picture was not analysed)
POST /api/inspect/identify     {capture_id}        technician+ -> job; ranks the programs / drawings (3D CAD
                                                    registration + hand), re-checks the drawing's clip sites,
                                                    stored in the part map's "identify"
POST /api/inspect/zoom-read    {capture_id, feature_id, dry_run?}  technician+: a code / label too small to read -
                                                    PTZ camera: job (aim + zoom to ~4 px per module, take a picture,
                                                    read it, merge into the part map); fixed camera: advice only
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
from ...inspect.detect import zoomread
from ...inspect.identify import build_library, cad_library, identify
from ...inspect.partmap import KINDS, PartMapError, analyze, render_overlay, summarize
from ...ptz.panorama import aim_units, capture_angles
from ...ptz.service import get_ptz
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


class ZoomReadBody(BaseModel):
    capture_id: str
    feature_id: str
    dry_run: bool = False


class MakeProgramBody(BaseModel):
    verify_orientation: bool = True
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


def _ptz_pose(meta: dict[str, Any]) -> dict[str, Any] | None:
    pose = (meta.get("extra") or {}).get("ptz_pose") or ((meta.get("source") or {}).get("frame_meta") or {}).get("ptz")
    return pose if isinstance(pose, dict) and pose.get("pan") is not None else None


def _ptz_of(ctx: Any, meta: dict[str, Any]) -> tuple[Any, str] | None:
    """(PTZ service, serial) when the capture's camera is a PTZ camera this station knows, else None."""
    serial = (meta.get("source") or {}).get("camera") or meta.get("camera")
    if not serial:
        return None
    try:
        svc = get_ptz(ctx)
        rec = svc._record(str(serial))
        if rec is None or not svc.is_ptz(rec)[0]:
            return None
        return svc, str(serial)
    except Exception:  # noqa: BLE001 - no PTZ service / camera gone: treat as fixed
        return None


def _focal(ctx: Any, meta: dict[str, Any], image: Any) -> float | None:
    """Focal length in px for the 3D registration: the PTZ model at the capture's zoom, else None (the
    registration's default for a normal lens)."""
    pose = _ptz_pose(meta)
    got = _ptz_of(ctx, meta) if pose else None
    if not got:
        return None
    try:
        m = got[0].model(got[1]).scaled_to(int(image.shape[1]), int(image.shape[0]))
        return float(m.f(pose.get("zoom")))
    except Exception:  # noqa: BLE001 - no model yet: default focal
        return None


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
    meta = _meta(request, body.capture_id)
    store = get_captures(ctx)
    cid = body.capture_id

    def run(jc: Any) -> dict[str, Any]:
        jc.progress(0.05, "Collecting the programs and drawings")
        library = build_library(ctx)
        jc.check()
        jc.progress(0.3, f"Comparing with {len(library)} programs and drawings")
        image = store.image(cid)

        def progress(f: float, text: str) -> None:
            jc.check()
            jc.progress(0.3 + 0.55 * f, text)

        res = identify(pm, library, cad=cad_library(ctx), image=image, focal=_focal(ctx, meta, image),
                       progress=progress)
        from ...inspect import cadpose          # SPEED3: the Drawing tab's 3D compare starts from these poses
        cadpose.save(store, cid, cadpose.from_inspect_identify(res), (int(image.shape[1]), int(image.shape[0])))
        fresh = store.load_json(cid, PARTMAP)
        if not isinstance(fresh, dict):
            return res
        if res.get("clip_sites"):           # look again for clips where the drawing has them
            jc.progress(0.9, "Checking the clip sites of the drawing")
            opts = dict(fresh.get("options") or {})
            opts["clip_sites"] = res["clip_sites"]
            paints = _paints(ctx)
            if paints:
                opts["paints"] = paints
            again = analyze(image, region=fresh.get("region"), px_per_mm=fresh.get("px_per_mm"), options=opts,
                            capture_id=cid)
            again["options"]["clip_sites"] = res["clip_sites"]
            fresh = again
            store.save_image(cid, OVERLAY, render_overlay(image, fresh))
            jc.log(f"Clip sites: {fresh['summary'].get('clip_sites', '')}")
        fresh["identify"] = res
        store.save_json(cid, PARTMAP, fresh)
        return res

    job = get_jobs(ctx).submit("identify", run, user=user["name"], params={"capture_id": cid})
    return {"job_id": job.id, "job": job.view()}


@router.post("/api/inspect/zoom-read")
def zoom_read(body: ZoomReadBody, request: Request) -> dict[str, Any]:
    """Smart zoom: aim a PTZ camera at a code / label of the part map, zoom so it reads (about 4 px per module or
    letter stroke), take a picture, read it and merge the reading into the part map. Fixed camera: how much closer."""
    user = require_at_least(request, "technician")
    ctx = get_ctx(request)
    cid = body.capture_id
    meta = _meta(request, cid)
    pm = _partmap(request, cid)
    f = next((x for x in pm.get("features", []) if x.get("id") == body.feature_id), None)
    if f is None:
        raise not_found(f"Feature {body.feature_id} is not on the part map of {cid}.")
    if f["type"] not in zoomread.READABLE_KINDS:
        raise ServiceError("not-readable", f"{body.feature_id} is a {f['type']}: nothing to read.",
                           "Pick a code, label or text.")
    need = zoomread.feature_need(pm, f)
    ptz = _ptz_of(ctx, meta)
    pose0 = _ptz_pose(meta)
    pmap = (meta.get("extra") or {}).get("ptz_map")
    stitched = pose0 is None and isinstance(pmap, dict)
    if stitched:
        # a deep-inspect mosaic or a panorama has no single pose: its ptz_map aims, its zoom is the tiles' zoom and its
        # pixels are camera pixels at that zoom (the live HD Camera mosaic got "This camera cannot zoom", lane LIVE1)
        pose0 = {"zoom": (meta.get("extra") or {}).get("zoom", pmap.get("zoom"))}
    if ptz is None or pose0 is None:
        return {"ptz": False, "need": need, "advice": zoomread.fixed_advice(need, meta), "job_id": None}
    svc, serial = ptz
    w, h = int(meta.get("width") or pm["image_size"][0]), int(meta.get("height") or pm["image_size"][1])
    try:
        model = svc.model(serial) if stitched else svc.model(serial).scaled_to(w, h)
        if stitched:
            w = int(model.width)                        # the camera frame the close-up is taken with
    except Exception as exc:
        raise ServiceError("ptz-no-model", f"Camera {serial} has no extents model yet: {exc}",
                           "Calibrate the camera on the PTZ page first.") from exc
    feature_px = float(max(f.get("size_px") or [40.0]))
    zplan = zoomread.plan_ptz_zoom(model, pose0.get("zoom"), float(need["factor"]), feature_px, w)
    out = {"ptz": True, "serial": serial, "need": need, "plan": zplan, "advice": None}
    if not zplan["enough"]:
        out["advice"] = (f"The camera reaches {zplan['factor']:.1f}x of the {need['factor']:.1f}x needed "
                         f"({zplan['limited_by']}); the close-up may still not read.")
    if body.dry_run:
        return {**out, "job_id": None}
    store = get_captures(ctx)
    fid = body.feature_id
    x, y = float(f["center"][0]), float(f["center"][1])

    def run(jc: Any) -> dict[str, Any]:
        guard = svc.job_guard(serial, jc)
        ctl = svc.control(serial)
        m = svc.model(serial, ctl)
        jc.progress(0.1, f"Aiming at {fid} and zooming {zplan['factor']:.1f}x")
        az, el = capture_angles(meta, m, x, y)
        pan, tilt = aim_units(m, float(az), float(el), zplan["zoom"], ctl.pose())
        guard()
        kw: dict[str, Any] = {"pan": pan, "tilt": tilt}
        if ctl.ranges().get("zoom"):
            kw["zoom"] = zplan["zoom"]
        ctl.move(**kw, wait=True, timeout_s=20.0)
        jc.check()
        jc.progress(0.45, "Taking the close-up")
        frame = ctl.grab()
        pose = ctl.pose()
        small = {k: pose.get(k) for k in ("pan", "tilt", "zoom", "focus")}
        fm = {k: v for k, v in (frame.meta or {}).items() if isinstance(v, (str, int, float, bool)) or v is None}
        fm["ptz"] = small
        cap = svc.save_capture(frame.image, kind="frame", user=user["name"], serial=serial, parent=cid,
                               title=f"Close-up of {fid} ({zplan['factor']:.1f}x) from {cid}",
                               extra={"ptz_pose": small, "zoom_read": {"capture_id": cid, "feature_id": fid}},
                               source={"kind": "frame", "frame_id": int(frame.frame_id), "frame_meta": fm})
        cid2 = cap["id"] if isinstance(cap, dict) else str(getattr(cap, "id", cap))
        img2 = frame.image
        jc.progress(0.6, "Reading the close-up")
        # the whole close-up: the feature fills up to half of it (a tight crop made the label too big a share of the
        # area for the label finder on the simulator's 4x close-up)
        pm2 = analyze(img2, region=None, options={"kinds": ["codes", "labels", "text"], "read_text": True},
                      capture_id=cid2)
        store.save_json(cid2, PARTMAP, pm2)
        reading = zoomread.reading_of(pm2)
        info = {"capture_id": cid2, "zoom": zplan["zoom"], "factor": zplan["factor"], "need": need}
        fresh = store.load_json(cid, PARTMAP)
        if isinstance(fresh, dict):
            zoomread.merge_reading(fresh, fid, reading, info)
            old = fresh["summary"]
            new = summarize(fresh, None, [], set(fresh.get("options", {}).get("kinds") or KINDS))
            for k in ("codes", "texts", "part_numbers"):
                if isinstance(new.get(k), list) or isinstance(old.get(k), list):
                    new[k] = list(dict.fromkeys(list(new.get(k) or []) + list(old.get(k) or [])))
            for k in ("zoom_reads", "clip_sites"):
                if old.get(k):
                    new[k] = old[k]
            extra = [old["clip_sites"]] if old.get("clip_sites") else []
            new["text"] = " ".join([str(new.get("text") or "").rstrip()] + extra + list(new.get("zoom_reads") or []))
            fresh["summary"] = new
            store.save_json(cid, PARTMAP, fresh)
            store.save_image(cid, OVERLAY, render_overlay(store.image(cid), fresh))
        jc.log(f"Close-up {cid2}: {reading['text'] or 'nothing read'}")
        return {"capture_id": cid, "closeup_id": cid2, "feature_id": fid, "reading": reading, "plan": zplan,
                "need": need}

    job = svc.submit("zoom-read", serial, run, user=user["name"], params={"capture_id": cid, "feature_id": fid})
    return {**out, "job_id": job.id, "job": job.view()}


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
        raise ServiceError("program-exists", f"No.{int(number):03d} already exists.",
                           "Leave the number empty to take the next free one, or pick another number.")
    image = get_captures(ctx).image(body.capture_id)
    from ...fleet.imaging import read_camera_imaging    # lane PIN: the camera's picture settings go into the program
    try:
        cam_serial = (get_captures(ctx).meta(body.capture_id).get("source") or {}).get("camera")
    except Exception:  # noqa: BLE001 - an imported picture: no camera
        cam_serial = None
    imaging = read_camera_imaging(getattr(ctx, "fleet", None), cam_serial) if cam_serial else {}
    from ...inspect.orientation_training import OrientationViewError

    try:
        prog, report = make_program(pm, np.asarray(image), features=body.feature_ids, name=body.name.strip(),
                                    number=number, part_numbers=body.part_numbers, author=user["name"],
                                    capture_id=body.capture_id, imaging=imaging, imaging_camera=cam_serial,
                                    verify_orientation=body.verify_orientation)
    except OrientationViewError as exc:
        raise ServiceError("orientation-view", str(exc),
                           "Take another picture and analyse it before teaching. No draft was saved.") from exc
    except AutoProgramError as exc:
        # TIDYA h2: a selection that builds nothing is bad input (422), not a state conflict
        raise ServiceError("bad-selection", str(exc), "Accept at least one feature, then try again.") from exc
    errors, warnings = program_problems(prog)
    if errors:
        raise ServiceError("program-invalid", "; ".join(errors), "Report this: the generated draft is not valid.")
    saved = ctx.programs.save_draft(prog, user["name"])
    num, rev = int(getattr(saved, "number", number)), int(getattr(saved, "revision", 1))
    _audit(ctx, "inspect.make_program", user["name"],
           {"capture_id": body.capture_id, "number": num, "revision": rev, "tools": [t.id for t in prog.tools],
            "source_run": report["source_run"]["total"], "dropped": [d["id"] for d in report["dropped"]]})
    get_captures(ctx).update(body.capture_id, extra={"program": {"number": num, "revision": rev}})
    # Studio works on library pictures: the source picture is copied now, in the open - labelled in the library and
    # audited as studio.source_copied - instead of silently when the program is first opened (QA3-B #9)
    from .studio import source_image_id
    image_id = source_image_id(ctx, saved, user["name"], copy=True, cid=body.capture_id)
    return {"number": num, "revision": rev, "url": f"/programs/{num}/studio?rev={rev}", "state": "draft",
            "report": report, "warnings": warnings, "source_image_id": image_id}
