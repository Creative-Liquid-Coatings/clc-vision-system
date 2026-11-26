"""Build a full program - the one-click wizard's API (lane AUTO, 2026-11-25).

GET  /auto-program                         the wizard page (Programs > New program from a part; Inspect > Build a
                                           full program); operators see the lock screen
GET  /api/auto/cameras                     cameras, PTZ ones first                                       any user
GET  /api/auto/parts                       drawings of the CAD library [{part_number, hand}]             any user
POST /api/auto/overview  {serial}          technician+: an overview picture that records the camera pose
POST /api/auto/identify  {capture_id, part_number?, polygon?}  technician+ -> job: part number, hand, side,
                                           pose, outline (capture artifact auto-identify)
POST /api/auto/plan      {capture_id, serial?, detail?, off?, label?, moves?}  technician+: sites, shots, route
                                           and time estimate (artifact auto-plan); nothing moves. label = a found
                                           label or a click {x, y} (grown into the label: autoroute.label_at);
                                           moves = {site id: [x, y]} sites placed by hand (lane CADFIX)
POST /api/auto/build     {capture_id, serial?, name?}  technician+ -> job: moves through the shots (close-ups
                                           arrive as partial results), teaches the checks, builds the DRAFT program
                                           (artifacts auto-build + auto-program); start pose restored; Cancel works
POST /api/auto/save      {capture_id, name?, number?, revise?}  engineer+, audited -> {number, revision, url}:
                                           the draft is saved (never approved or activated). revise=true builds an
                                           existing number again: allowed only while all its revisions are drafts,
                                           the latest draft revision is replaced in place (lane CADFIX). "Try it now" then uses the
                                           existing POST /api/station/trial + POST /api/station/trigger (Test mode).
GET  /api/auto/captures/{cid}              everything stored so far (resume the wizard)
"""
from __future__ import annotations

import time
from typing import Any

import cv2
import numpy as np
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from ...inspect import CaptureError, CaptureNotFound, get_captures, get_jobs
from ...inspect.identify import cad_library
from ...runtime.services import ServiceError
from ..deps import get_ctx, render
from ._common import not_found, require_at_least

router = APIRouter()
IDENT, PLAN, BUILD, PROGRAM = "auto-identify", "auto-plan", "auto-build", "auto-program"


class OverviewBody(BaseModel):
    serial: str
    title: str = ""


class IdentifyBody(BaseModel):
    capture_id: str
    part_number: str | None = None
    polygon: list[list[float]] | None = None


class PlanBody(BaseModel):
    capture_id: str
    serial: str | None = None
    detail: str = "normal"
    off: list[str] = Field(default_factory=list)
    # the label: a found label (as Identify returns it) or a click {x, y} on the overview, grown into the label's
    # rectangle (lane CADFIX: "Click the label" in step 3)
    label: dict[str, Any] | None = None
    # sites moved by hand: site id -> [x, y] overview px (lane CADFIX: click to move any site)
    moves: dict[str, list[float]] = Field(default_factory=dict)
    merge: bool = True


class BuildBody(BaseModel):
    capture_id: str
    serial: str | None = None
    name: str = ""
    # lane TUNE: rounds of pictures of the good part (every close-up and the overview, back to the overview pose in
    # between); the limits are set from the spread of all rounds (inspect/auto_limits.py). The wizard offers 3-20.
    rounds: int = Field(default=5, ge=1, le=20)


class SaveBody(BaseModel):
    capture_id: str
    name: str = Field(default="", max_length=80)
    number: int | None = Field(default=None, ge=1, le=9999)
    # lane CADFIX: build an existing number again. Its latest revision must be a draft (nothing of it approved): the
    # new build replaces that draft revision in place (a new revision only follows an approved one - save_draft)
    revise: bool = False
    # lane TUNE: checks switched off in the Review step (None = the build's own suggestion: checks that were not OK on
    # a good round); checks that follow them (fixture) and close-ups with no check left go too
    off: list[str] | None = None


def _store(request: Request):
    return get_captures(get_ctx(request))


def _meta(request: Request, cid: str) -> dict[str, Any]:
    try:
        return _store(request).meta(cid)
    except CaptureNotFound as exc:
        raise not_found(f"Picture {cid} not found.") from exc
    except CaptureError as exc:
        raise HTTPException(400, detail=str(exc)) from exc


def _ptz(request: Request):
    from ...ptz.service import get_ptz
    return get_ptz(get_ctx(request))


def _lib(request: Request):
    lib = cad_library(get_ctx(request))
    if lib is None:
        raise ServiceError("no-cad", "The CAD library is empty.", "Add the part's drawing first (Drawings > From CAD "
                                                                  "library, or copy it into the cad_models folder).")
    return lib


def _audit(ctx: Any, event: str, user: str, details: dict[str, Any]) -> None:
    audit = getattr(ctx, "audit", None)
    if audit is not None:
        audit.log(event, user, details)


def _home_pose(meta: dict[str, Any]) -> dict[str, float] | None:
    from ...ptz.panorama import frame_pose
    try:
        p = frame_pose(meta)
    except Exception:  # noqa: BLE001
        p = None
    if not p or p.get("pan") is None or p.get("tilt") is None:
        return None
    return {"pan": float(p["pan"]), "tilt": float(p["tilt"]), "zoom": float(p.get("zoom") or 0.0),
            "focus": p.get("focus")}


def _camera(request: Request, meta: dict[str, Any], serial: str | None):
    """(serial, FeaturePtz | None, PtzModel | None, home pose | None) of the overview's camera."""
    serial = serial or (meta.get("source") or {}).get("camera")
    home = _home_pose(meta)
    if not serial or home is None:
        return serial, None, None, None
    svc = _ptz(request)
    rec = svc._record(serial)
    if rec is None:
        return serial, None, None, None
    ptz, _ = svc.is_ptz(rec)
    if not ptz:
        return serial, None, None, None
    ctl = svc.control(serial)
    if not ctl.ranges().get("zoom"):
        return serial, None, None, None
    return serial, ctl, svc.model(serial, ctl), home


def _fresh_overview(ctx: Any, serial: str, ctl: Any) -> np.ndarray | None:
    """A new overview picture of the camera (lane TUNE rounds for a fixed camera): None when it gives none."""
    try:
        frame = ctl.grab() if ctl is not None else ctx.fleet.snapshot(serial)
    except Exception:  # noqa: BLE001 - no picture: fewer rounds, said in the report
        return None
    img = getattr(frame, "image", None)
    if img is None or getattr(img, "size", 0) == 0:
        return None
    img = np.ascontiguousarray(img)
    return cv2.cvtColor(img, cv2.COLOR_GRAY2BGR) if img.ndim == 2 else img


# ------------------------------------------------------------------------------------------------ page + reads
@router.get("/auto-program", response_class=HTMLResponse)
def auto_program_page(request: Request) -> HTMLResponse:
    return render(request, "auto_program.html", page="programs", title="Build a full program")


@router.get("/api/auto/cameras")
def auto_cameras(request: Request) -> list[dict[str, Any]]:
    try:
        cams = _ptz(request).cameras()
    except Exception:  # noqa: BLE001 - no PTZ service: no cameras to offer
        cams = []
    return sorted(cams, key=lambda c: (not c.get("ptz"), str(c.get("name") or c.get("serial"))))


@router.get("/api/auto/parts")
def auto_parts(request: Request) -> list[dict[str, Any]]:
    lib = cad_library(get_ctx(request))
    if lib is None:
        return []
    out = []
    for pn in lib.part_numbers():
        try:
            m = lib.get(pn)
            out.append({"part_number": pn, "hand": m.hand or "", "clips": len(m.sites), "holes": len(m.holes)})
        except Exception:  # noqa: BLE001 - a broken drawing is simply not offered
            continue
    return out


@router.get("/api/auto/captures/{cid}")
def auto_state(cid: str, request: Request) -> dict[str, Any]:
    meta = _meta(request, cid)
    st = _store(request)
    return {"capture": meta, "identify": st.load_json(cid, IDENT), "plan": st.load_json(cid, PLAN),
            "build": st.load_json(cid, BUILD), "has_program": isinstance(st.load_json(cid, PROGRAM), dict)}


# ------------------------------------------------------------------------------------------------ overview
@router.post("/api/auto/overview")
def auto_overview(body: OverviewBody, request: Request) -> dict[str, Any]:
    user = require_at_least(request, "technician")
    ctx = get_ctx(request)
    svc = _ptz(request)
    rec = svc._record(body.serial)
    if rec is None:
        raise not_found(f"Camera {body.serial} is not known to this station.")
    ptz, _ = svc.is_ptz(rec)
    title = body.title or f"Overview for a full program ({body.serial})"
    if ptz:
        ctl = svc.control(body.serial)
        frame = ctl.grab()
        pose = ctl.pose()
        small = {k: pose.get(k) for k in ("pan", "tilt", "zoom", "focus")}
        fm = {k: v for k, v in (frame.meta or {}).items() if isinstance(v, (str, int, float, bool)) or v is None}
        fm["ptz"] = small
        return svc.save_capture(frame.image, kind="frame", user=user["name"], serial=body.serial, title=title,
                                extra={"ptz_pose": small, "auto": True},
                                source={"kind": "frame", "frame_id": int(frame.frame_id), "frame_meta": fm})
    frame = ctx.fleet.snapshot(body.serial)
    img = getattr(frame, "image", None)
    if img is None or getattr(img, "size", 0) == 0:
        raise ServiceError("capture-failed", f"Camera {body.serial} gave no picture.", "Check the camera.")
    return svc.save_capture(img, kind="frame", user=user["name"], serial=body.serial, title=title,
                            extra={"auto": True}, source={"kind": "frame"})


# ------------------------------------------------------------------------------------------------ identify
def _label_seed(image: np.ndarray, box: list[int] | None, cid: str,
                st: Any) -> tuple[dict[str, Any] | None, list[str], dict[str, Any] | None]:
    """Label position, the texts read on the part and the part map (stored, else a quick one on the part box)."""
    from ...inspect.autoroute import label_from_partmap
    pm = st.load_json(cid, "partmap")
    if not isinstance(pm, dict):
        try:
            from ...inspect.partmap import analyze
            region = None
            if box:
                x0, y0, x1, y1 = box
                region = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
            pm = analyze(image, region=region, options={"kinds": ["codes", "labels", "text"]}, capture_id=cid)
        except Exception:  # noqa: BLE001 - no label seed: the plan works without it
            pm = None
    texts = []
    for f in (pm or {}).get("features") or []:
        if isinstance(f.get("content"), str) and f.get("type") in ("code", "text", "label"):
            texts.append(f["content"])
    return label_from_partmap(pm), texts, pm if isinstance(pm, dict) else None


@router.post("/api/auto/identify")
def auto_identify(body: IdentifyBody, request: Request) -> dict[str, Any]:
    user = require_at_least(request, "technician")
    ctx = get_ctx(request)
    meta = _meta(request, body.capture_id)
    lib = _lib(request)
    st = _store(request)
    cid = body.capture_id
    if body.polygon is not None and len(body.polygon) < 3:
        raise HTTPException(400, detail="The area needs at least 3 corner points.")
    focal = None
    serial, ctl, model, home = _camera(request, meta, None)
    if model is not None:
        m = model.scaled_to(int(meta["width"]), int(meta["height"])) \
            if (model.width, model.height) != (int(meta["width"]), int(meta["height"])) else model
        focal = m.f(home["zoom"])

    def run(jc: Any) -> dict[str, Any]:
        from ...inspect.autoroute import AutoRouteError, identify, part_box
        jc.progress(0.02, "Loading the picture")
        image = st.image(cid)
        if image.ndim == 2:
            image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
        jc.progress(0.05, "Reading the label")
        box = list(part_box(image, body.polygon))
        label, texts, pm = _label_seed(image, box, cid, st)
        jc.check()

        def progress(f: float, text: str) -> None:
            jc.check()
            jc.progress(0.15 + 0.8 * f, text)

        try:
            res = identify(image, lib, part_number=body.part_number, focal=focal, region=body.polygon, texts=texts,
                           progress=progress, picked_by=user["name"] if body.part_number else None)   # HAND: name who picked
        except AutoRouteError as exc:
            raise ServiceError("not-identified", str(exc), "Draw the area round the part, or pick the part.") from exc
        if label is not None and res.get("outline"):    # only a label ON the identified part (not beside it)
            from ...inspect.autoroute import label_from_partmap
            label = label_from_partmap(pm, res["outline"])
        if label is None:
            from ...inspect.autoroute import find_label
            try:
                label = find_label(image, res, lib.get(res["part_number"]))
            except Exception:  # noqa: BLE001 - no label seed: the plan works without it
                label = None
        res.update({"capture_id": cid, "label": label, "texts": texts[:12], "camera": serial,
                    "focal_known": focal is not None, "picked": bool(body.part_number), "user": user["name"],
                    "polygon": body.polygon})
        st.save_json(cid, IDENT, res)
        from ...inspect import cadpose          # SPEED3: a 3D compare of this capture starts from these poses
        cadpose.save(st, cid, cadpose.from_auto_identify(res), res["image_size"])
        jc.log(f"{res['part_number']} {res['hand']} side {res['side']} in {res['timings_ms']['total']:.0f} ms")
        return res

    job = get_jobs(ctx).submit("auto-identify", run, user=user["name"],
                               params={"capture_id": cid, "part_number": body.part_number})
    return {"job_id": job.id}


# ------------------------------------------------------------------------------------------------ plan
def _plan(request: Request, body: PlanBody) -> dict[str, Any]:
    from ...inspect.auto_build import surface_types
    from ...inspect.autoroute import (
        AutoRouteError,
        overview_checks,
        plan_route,
        plan_sites,
    )
    meta = _meta(request, body.capture_id)
    st = _store(request)
    ident = st.load_json(body.capture_id, IDENT)
    if not isinstance(ident, dict):
        raise ServiceError("not-identified", "This picture has not been identified yet.", "Run step 2 (Identify).")
    lib = _lib(request)
    model = lib.get(ident["part_number"])
    if body.detail not in ("quick", "normal", "fine"):
        raise ServiceError("bad-detail", "Detail must be quick, normal or fine.", "Pick a detail level.")
    label = body.label or ident.get("label")
    w_img, h_img = int(meta["width"]), int(meta["height"])
    if body.label is not None and "source" not in body.label:          # a click: grow it into the label
        try:
            x, y = float(body.label["x"]), float(body.label["y"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ServiceError("bad-click", "The label click needs x and y on the picture.",
                               "Click on the label in the picture.") from exc
        if not (0 <= x < w_img and 0 <= y < h_img):
            raise ServiceError("bad-click", "The click is outside the picture.", "Click on the label in the picture.")
        from ...inspect.autoroute import label_at
        image = st.image(body.capture_id)
        label = label_at(image if image.ndim == 3 else cv2.cvtColor(image, cv2.COLOR_GRAY2BGR), x, y, ident, model)
    sites = plan_sites(ident, model, label=label, detail=body.detail)
    from ...inspect.autoroute import apply_moves
    try:
        apply_moves(sites, body.moves, (w_img, h_img))
    except AutoRouteError as exc:
        raise ServiceError("bad-click", str(exc), "Click on the site in the picture.") from exc
    for s in sites:
        if s["id"] in body.off:
            s["enabled"] = False
            s["why_off"] = "switched off"
    serial, ctl, ptz_model, home = _camera(request, meta, body.serial)
    try:
        plan = plan_route(sites, model=ptz_model, home=home, image_size=(int(meta["width"]), int(meta["height"])),
                          merge=body.merge)
    except AutoRouteError as exc:
        # TIDYA h2: every site switched off is bad input (422), not a state conflict
        raise ServiceError("bad-selection", str(exc), "Switch at least one site on.") from exc
    if ptz_model is not None and ctl is not None:
        for shot in plan["shots"]:          # where each close-up lands on the overview (for drawing it)
            v = ptz_model.view(shot["pan"], shot["tilt"], shot["zoom"])
            az, el = v.outline(2)
            from ...ptz.panorama import capture_pixels
            try:
                x, y = capture_pixels(meta, ptz_model, az, el)
                shot["outline"] = [[round(float(a), 1), round(float(b), 1)] for a, b in zip(np.ravel(x), np.ravel(y))]
            except Exception:  # noqa: BLE001
                shot["outline"] = None
    out = {"capture_id": body.capture_id, "serial": serial, "detail": body.detail, "off": body.off,
           "moves": {k: [round(float(v[0]), 2), round(float(v[1]), 2)] for k, v in body.moves.items() if len(v) == 2},
           "label": label, "all_sites": sites, "overview_checks": overview_checks(ident, model, surface_types()),
           **plan}
    st.save_json(body.capture_id, PLAN, out)
    return out


@router.post("/api/auto/plan")
def auto_plan(body: PlanBody, request: Request) -> dict[str, Any]:
    require_at_least(request, "technician")
    return _plan(request, body)


# ------------------------------------------------------------------------------------------------ build
@router.post("/api/auto/build")
def auto_build(body: BuildBody, request: Request) -> dict[str, Any]:
    user = require_at_least(request, "technician")
    ctx = get_ctx(request)
    st = _store(request)
    cid = body.capture_id
    meta = _meta(request, cid)
    ident = st.load_json(cid, IDENT)
    plan = st.load_json(cid, PLAN)
    if not isinstance(ident, dict) or not isinstance(plan, dict):
        raise ServiceError("not-planned", "Identify the part and plan the sites first.", "Run steps 2 and 3.")
    lib = _lib(request)
    serial, ctl, ptz_model, home = _camera(request, meta, body.serial or plan.get("serial"))
    name = (body.name or f"{ident['part_number']} {ident.get('hand') or ''} full inspection").strip()[:80]
    folder = str(getattr(lib, "folder", "") or "")

    def run(jc: Any) -> dict[str, Any]:
        from ...fleet.imaging import differences, read_camera_imaging
        from ...inspect.auto_build import build_program
        from ...inspect.auto_capture import capture_rounds
        t0 = time.perf_counter()
        rounds = int(body.rounds)
        imaging = read_camera_imaging(ctx.fleet, serial)     # lane PIN: the picture settings the program is taught with
        overview = st.image(cid)
        if overview.ndim == 2:
            overview = cv2.cvtColor(overview, cv2.COLOR_GRAY2BGR)
        shots: dict[str, np.ndarray] = {}
        shot_caps: dict[str, str] = {}
        cap: dict[str, Any] = {"shots": [], "elapsed_s": 0.0}
        # lane TUNE: rounds 2..N of the good part (role -> picture) and their capture ids (round -> role -> id)
        extra: list[dict[str, np.ndarray]] = []
        round_caps: dict[int, dict[str, str]] = {1: {"main": cid}}
        if ctl is not None and plan.get("shots"):
            svc = _ptz(request)
            guard = svc.job_guard(serial, jc)

            def check() -> None:
                jc.check()
                guard()

            def on_shot(rnd: int, shot: dict[str, Any], img: np.ndarray, info: dict[str, Any]) -> None:
                c = svc.save_capture(img, kind="frame", user=user["name"], serial=serial,
                                     title=f"{shot['id']}: {', '.join(shot.get('names') or [])}"
                                           + (f" (round {rnd})" if rnd > 1 else ""), parent=cid,
                                     extra={"ptz_pose": {k: info["pose"].get(k) for k in ("pan", "tilt", "zoom", "focus")},
                                            "auto_shot": shot["id"], "auto_sites": shot["sites"], "auto_round": rnd},
                                     source={"job": jc.job_id})
                if rnd == 1:
                    shots[shot["id"]] = img
                    shot_caps[shot["id"]] = c["id"]
                elif len(extra) >= rnd - 1:
                    extra[rnd - 2][shot["id"]] = img
                round_caps.setdefault(rnd, {})[shot["id"]] = c["id"]
                jc.partial({"shot": shot["id"], "capture_id": c["id"], "names": shot.get("names"),
                            "sites": shot["sites"], "order": info["order"], "sharpness": info["sharpness"],
                            "settle_ms": info["settle_ms"], "elapsed_ms": info["elapsed_ms"], "round": rnd,
                            "rounds": rounds})

            def on_overview(rnd: int, img: np.ndarray, info: dict[str, Any]) -> None:
                c = svc.save_capture(img, kind="frame", user=user["name"], serial=serial,
                                     title=f"Overview (round {rnd})", parent=cid,
                                     extra={"ptz_pose": {k: info["pose"].get(k) for k in ("pan", "tilt", "zoom", "focus")},
                                            "auto_round": rnd},
                                     source={"job": jc.job_id})
                extra.append({"main": img})
                round_caps.setdefault(rnd, {})["main"] = c["id"]
                jc.partial({"overview": True, "capture_id": c["id"], "round": rnd, "rounds": rounds,
                            "sharpness": info.get("sharpness"), "settle_ms": info.get("settle_ms")})

            def progress(f: float, text: str) -> None:
                jc.progress(0.02 + 0.6 * f, text)

            cap = capture_rounds(ctl, plan, home=home, rounds=rounds, check=check, on_shot=on_shot,
                                 on_overview=on_overview, progress=progress, focus=plan.get("focus", "auto"))
        elif rounds > 1 and serial:
            # fixed camera (or a plan without close-ups): rounds of fresh overview pictures of the same good part
            for rnd in range(2, rounds + 1):
                jc.check()
                jc.progress(0.02 + 0.6 * (rnd - 1) / rounds, f"Round {rnd} of {rounds}: overview picture")
                img = _fresh_overview(ctx, serial, ctl)
                if img is None:
                    break
                c = st.create(img, kind="frame", user=user["name"], source={"camera": serial, "kind": "frame"},
                              parent=cid, title=f"Overview (round {rnd})", extra={"auto_round": rnd})
                extra.append({"main": img})
                round_caps[rnd] = {"main": c["id"]}
                jc.partial({"overview": True, "capture_id": c["id"], "round": rnd, "rounds": rounds})
        jc.check()
        jc.progress(0.65, "Teaching the checks on the close-ups")
        twin = next((a["part_number"] for a in ident.get("alternatives") or [] if a["part_number"] !=
                     ident["part_number"]), None)
        hf: dict[str, Any] = {}
        if home is not None:
            hf = {"Pan": int(round(home["pan"])), "Tilt": int(round(home["tilt"])), "Zoom": int(round(home["zoom"]))}
            if ((ctl.ranges().get("focus") or {}) if ctl is not None else {}).get("auto_capable"):
                hf["FocusAuto"] = "Continuous"
        label_content = next((t for t in ident.get("texts") or [] if isinstance(t, str) and len(t) >= 6), None)
        sites = [s for s in plan.get("sites") or [] if s.get("enabled")]
        changed = differences(imaging, read_camera_imaging(ctx.fleet, serial)) if imaging else {}
        try:
            prog, report = build_program(overview=overview, ident=ident, plan=plan, sites=sites, shots=shots,
                                         ptz_model=ptz_model, cad_folder=folder, name=name, number=9999,
                                         author=user["name"], home_features=hf, twin=twin, label_content=label_content,
                                         source=f"picture {cid}",
                                         shot_focus={s["id"]: s.get("focus") for s in cap["shots"]},
                                         focus_overshoot=int(getattr(ptz_model, "backlash_focus", 0) or 0)
                                         if ptz_model is not None else 0,
                                         rounds=[e for e in extra if e] or None,
                                         imaging=imaging, imaging_camera=serial)
        except ValueError as exc:
            raise ServiceError("build-failed", str(exc), "Check the part is in view and identified, then retry.") \
                from exc
        for row in report["rows"]:
            if row.get("shot") in shot_caps:
                row["capture_id"] = shot_caps[row["shot"]]
        if changed:
            report["notes"].append("The camera's picture settings changed while the close-ups were taken ("
                                   + ", ".join(sorted(changed)) + "): another program may be using the camera. "
                                   "Close it and build again.")
        report.update({"capture": {k: v for k, v in cap.items() if k not in ("shots", "rounds")},
                       "capture_rounds": [_round_summary(r) for r in cap.get("rounds") or []],
                       "shots": [{k: v for k, v in s.items() if k != "image"} | {"capture_id": shot_caps.get(s["id"])}
                                 for s in cap["shots"]],
                       "estimate_s": plan.get("estimate_s"), "seconds": round(time.perf_counter() - t0, 2),
                       "name": name, "camera": serial, "rounds_requested": rounds,
                       "round_captures": {str(k): v for k, v in sorted(round_caps.items())}})
        if rounds > 1 and report.get("rounds", 1) < rounds:
            report["notes"].append(f"Only {report.get('rounds', 1)} of {rounds} rounds could be taken "
                                   + ("(no camera for this picture)." if not serial else "(the camera gave no picture)."))
        st.save_json(cid, PROGRAM, prog.model_dump(mode="json"))
        st.save_json(cid, BUILD, strip_pictures(report))
        jc.progress(1.0, "Draft ready")
        tune = report.get("tune") or {}
        return {"capture_id": cid, "verification": report["verification"]["total"], "tools": len(prog.tools),
                "roles": len(prog.cameras), "dropped": len(report["dropped"]), "seconds": report["seconds"],
                "capture_s": cap.get("elapsed_s"), "rounds": report.get("rounds", 1),
                "unstable": len(tune.get("unstable") or []), "ok_rounds": tune.get("ok_rounds")}

    params = {"capture_id": cid, "camera": serial, "shots": len(plan.get("shots") or []), "rounds": int(body.rounds)}
    if ctl is not None and plan.get("shots"):
        job = _ptz(request).submit("auto-build", serial, run, user=user["name"], params=params)
    else:
        job = get_jobs(ctx).submit("auto-build", run, user=user["name"], params=params)
    _audit(ctx, "auto.build_start", user["name"], params)
    est = plan.get("estimate_s")
    return {"job_id": job.id, "estimate_s": est, "rounds": int(body.rounds),
            "estimate_all_s": round(float(est) * int(body.rounds) + 3.0 * (int(body.rounds) - 1), 1)
            if isinstance(est, (int, float)) else None}


def strip_pictures(obj: Any) -> Any:
    """The build report without pictures: every image array becomes its size only (2026-11-25: the report carried the
    19 pictures of 5 teaching rounds as JSON pixel lists - a 2.4 GB file that took 333 s to write)."""
    if hasattr(obj, "shape") and hasattr(obj, "dtype"):
        return {"picture": [int(x) for x in getattr(obj, "shape", ())]}
    if isinstance(obj, dict):
        return {k: strip_pictures(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [strip_pictures(v) for v in obj]
    return obj


def _round_summary(r: Any) -> dict[str, Any]:
    """One line per teaching round for the report (no pictures)."""
    get = r.get if isinstance(r, dict) else (lambda k, d=None: getattr(r, k, d))
    shots = get("shots") or []
    return {"round": get("round"), "shots": len(shots), "overview": get("overview") is not None,
            "overview_info": strip_pictures(get("overview_info"))}


# ------------------------------------------------------------------------------------------------ save
@router.post("/api/auto/save")
def auto_save(body: SaveBody, request: Request) -> dict[str, Any]:
    user = require_at_least(request, "engineer")
    ctx = get_ctx(request)
    st = _store(request)
    _meta(request, body.capture_id)
    raw = st.load_json(body.capture_id, PROGRAM)
    if not isinstance(raw, dict):
        raise ServiceError("not-built", "There is no built draft for this picture yet.", "Run step 4 first.")
    from ...model.program import Program
    from .studio import _next_number, _revisions, program_problems
    build = st.load_json(body.capture_id, BUILD) or {}
    # lane TUNE: the checks switched off in the Review step (default: the build's own suggestion)
    off = body.off if body.off is not None else list((build.get("tune") or {}).get("off_default") or [])
    left_out: list[str] = []
    if off:
        from ...inspect.auto_build import leave_out
        cut, left_out = leave_out(Program.model_validate(raw), off)
        raw = cut.model_dump(mode="json")
    number = body.number or _next_number(ctx)
    revs = _revisions(ctx, number) if body.number else []
    if revs and not body.revise:
        raise ServiceError("program-exists", f"Program No.{int(number):03d} already exists.",
                           "Leave the number empty to take the next free one, or pick another number.")
    if revs and any(getattr(p, "state", "draft") != "draft" for p in revs):
        raise ServiceError("program-approved", f"Program No.{int(number):03d} has an approved revision: a new build "
                           "cannot replace it.", "Save under a new number, or edit the program in Program Studio.")
    raw = {**raw, "number": int(number)}
    if body.name.strip():
        raw["name"] = body.name.strip()
    for k in ("state", "approved_by", "approved_at", "revision"):
        raw.pop(k, None)
    if revs:
        raw["revision"] = int(revs[-1].revision)          # the draft revision this build replaces
    prog = Program.model_validate(raw)
    errors, _warnings = program_problems(prog)
    if errors:
        raise ServiceError("program-invalid", "; ".join(errors), "Report this: the generated draft is not valid.")
    saved = ctx.programs.save_draft(prog, user["name"])
    num, rev = int(getattr(saved, "number", number)), int(getattr(saved, "revision", 1))
    _audit(ctx, "auto.save_program", user["name"],
           {"capture_id": body.capture_id, "number": num, "revision": rev, "replaced_draft": bool(revs),
            "rounds": build.get("rounds", 1), "left_out": left_out,
            "tools": [t.id for t in prog.tools],
            "aimed_shots": [c.role for c in prog.cameras if c.aim is not None],
            "verification": (build.get("verification") or {}).get("total")})
    st.update(body.capture_id, extra={"program": {"number": num, "revision": rev}})
    return {"number": num, "revision": rev, "name": prog.name, "url": f"/programs/{num}/studio?rev={rev}",
            "state": "draft", "left_out": left_out}
