"""Camera fleet: drivers, discovery, station bindings (with replacement), snapshots, profiles and health."""
from __future__ import annotations

import time
from typing import Any

import cv2
from fastapi import APIRouter, Request
from fastapi.responses import Response
from pydantic import BaseModel

from ...model.camera import Binding, BindingState, CameraProfile
from ...runtime.services import AppContext, ServiceError
from ..deps import get_ctx
from ._common import active_program_key, clean_text, require_at_least, station_id
from ._imaging import encode_jpeg
from ._views import jsonable

router = APIRouter(prefix="/api/cameras", tags=["cameras"])

# Binding life cycle offered by the page (lane 14 section 4.4). The fleet service has the final say: a refused
# transition comes back as a ServiceError with its corrective action.
TRANSITIONS: dict[str, list[str]] = {
    BindingState.PENDING.value: [BindingState.CALIBRATED.value, BindingState.FAULT.value],
    BindingState.CALIBRATED.value: [BindingState.CHALLENGED.value, BindingState.PENDING.value, BindingState.FAULT.value],
    BindingState.CHALLENGED.value: [BindingState.VERIFIED.value, BindingState.PENDING.value, BindingState.FAULT.value],
    BindingState.VERIFIED.value: [BindingState.PENDING.value, BindingState.FAULT.value],
    BindingState.FAULT.value: [BindingState.PENDING.value],
}


class BindBody(BaseModel):
    role: str
    serial: str


class StateBody(BaseModel):
    role: str
    state: BindingState
    reason: str


class ProfileBody(BaseModel):
    role: str
    program_number: int | None = None


class ControlsBody(BaseModel):
    features: dict[str, Any]


class NetcamBody(BaseModel):
    url: str
    name: str = ""
    fps: float = 5.0


class SaveSettingsBody(BaseModel):
    program_number: int
    role: str = "main"


def binding_view(b: Binding) -> dict[str, Any]:
    d = jsonable(b)
    d["key"] = b.key
    d["transitions"] = TRANSITIONS.get(d["state"], [])
    return d


def _required_roles(ctx: AppContext) -> list[str]:
    active = active_program_key(ctx)
    if active is None:
        return []
    try:
        return [c.role for c in ctx.programs.get(active[0], active[1]).cameras]
    except Exception:  # noqa: BLE001 - only a display hint
        return []


def _camera_rows(ctx: AppContext) -> list[dict[str, Any]]:
    """Fleet entries in the page shape: 'binding' = this station's binding (the fleet lists all of them) and
    'reachable' = seen by the last discovery, or currently open when discovery has not run yet."""
    station = station_id(ctx)
    rows = []
    for cam in jsonable(ctx.fleet.cameras()) or []:
        if not isinstance(cam, dict):
            continue
        if "binding" not in cam:
            mine = [b for b in cam.get("bindings") or [] if b.get("station") in (None, station)]
            cam["binding"] = mine[0] if mine else None
        if "reachable" not in cam:
            present = cam.get("present")
            cam["reachable"] = bool(present) if present is not None else bool(cam.get("open"))
        rows.append(cam)
    return rows


@router.get("")
def overview(request: Request) -> dict[str, Any]:
    ctx = get_ctx(request)
    return {"station": station_id(ctx), "drivers": jsonable(ctx.fleet.drivers()), "cameras": _camera_rows(ctx),
            "bindings": [binding_view(b) for b in ctx.fleet.bindings()], "required_roles": _required_roles(ctx),
            "states": [s.value for s in BindingState]}


@router.get("/drivers")
def drivers(request: Request) -> dict[str, Any]:
    return {"items": jsonable(get_ctx(request).fleet.drivers())}


@router.post("/discover")
def discover(request: Request) -> dict[str, Any]:
    require_at_least(request, "technician")
    return {"items": jsonable(get_ctx(request).fleet.discover())}


@router.get("/bindings")
def bindings(request: Request) -> dict[str, Any]:
    ctx = get_ctx(request)
    return {"station": station_id(ctx), "items": [binding_view(b) for b in ctx.fleet.bindings()]}


@router.post("/bind")
def bind(body: BindBody, request: Request) -> dict[str, Any]:
    user = require_at_least(request, "technician")
    ctx = get_ctx(request)
    role = clean_text(body.role, "role", max_len=40, required=True)
    serial = clean_text(body.serial, "serial", max_len=80, required=True)
    return binding_view(ctx.fleet.bind(station_id(ctx), role, serial, user["name"]))


@router.post("/accept-replacement")
def accept_replacement(body: BindBody, request: Request) -> dict[str, Any]:
    """Replacement camera: the binding goes back to PENDING and production is held until it is verified again."""
    user = require_at_least(request, "technician")
    ctx = get_ctx(request)
    role = clean_text(body.role, "role", max_len=40, required=True)
    serial = clean_text(body.serial, "serial", max_len=80, required=True)
    return binding_view(ctx.fleet.accept_replacement(station_id(ctx), role, serial, user["name"]))


@router.post("/binding-state")
def set_binding_state(body: StateBody, request: Request) -> dict[str, Any]:
    user = require_at_least(request, "technician")
    ctx = get_ctx(request)
    role = clean_text(body.role, "role", max_len=40, required=True)
    reason = clean_text(body.reason, "reason", max_len=200, required=True)
    return binding_view(ctx.fleet.set_binding_state(station_id(ctx), role, body.state, reason, user["name"]))


@router.get("/snapshot/{serial}.jpg")
def snapshot(serial: str, request: Request) -> Response:
    """Preview frame of any discovered camera. Technician+ because it touches the hardware."""
    require_at_least(request, "technician")
    frame = get_ctx(request).fleet.snapshot(serial)
    headers = {"Cache-Control": "no-store", "X-Frame-Status": frame.status.name,
               "X-Frame-Id": str(frame.frame_id), "X-Settings-Hash": frame.settings_hash or ""}
    return Response(encode_jpeg(frame.image), media_type="image/jpeg", headers=headers)


@router.post("/apply-profile")
def apply_profile(body: ProfileBody, request: Request) -> dict[str, Any]:
    """Write the program's camera-role settings to the bound camera and report the read-back."""
    require_at_least(request, "technician")
    ctx = get_ctx(request)
    role = clean_text(body.role, "role", max_len=40, required=True)
    number = body.program_number
    if number is None:
        active = active_program_key(ctx)
        if active is None:
            raise ServiceError("no_program", "No program is active, so there is no camera profile to apply.",
                               "Activate a program (Programs page) or choose a program number.")
        program = ctx.programs.get(active[0], active[1])
    else:
        program = ctx.programs.get(number)
    cam = next((c for c in program.cameras if c.role == role), None)
    if cam is None:
        raise ServiceError("role_not_in_program", f"Program {program.number} r{program.revision} has no camera role '{role}'.",
                           "Pick a role used by the program, or add it in Program Studio.")
    profile = CameraProfile(role=cam.role, imaging_class=cam.imaging_class, features=dict(cam.features),
                            strobe=dict(cam.strobe))
    applied = ctx.fleet.apply_profile(station_id(ctx), role, profile)
    _forget_station_settings(ctx)
    return {
        "role": role, "program": {"number": program.number, "revision": program.revision},
        "requested": jsonable(applied.requested), "read_back": jsonable(applied.read_back),
        "mismatches": [{"feature": k, "requested": jsonable(v[0]), "read_back": jsonable(v[1])}
                       for k, v in sorted(applied.mismatches.items())],
        "settings_sha256": applied.settings_sha256, "profile_sha256": profile.settings_sha256(), "ok": applied.ok,
    }


def _forget_station_settings(ctx: Any) -> None:
    """Settings written by hand: the station writes its program's own settings again before the next inspection."""
    forget = getattr(getattr(ctx, "station", None), "forget_camera_settings", None)
    if callable(forget):
        forget()


# ---------------------------------------------------------------------- live view and manual settings
@router.get("/live/{serial}.jpg")
def live_jpeg(serial: str, request: Request, w: int = 1280, q: int = 75) -> Response:
    """Newest frame for the live view (the page polls this a few times per second; nothing is stored)."""
    require_at_least(request, "technician")
    frame = get_ctx(request).fleet.preview(serial)
    img = frame.image
    width = max(160, min(int(w), 3840))
    if img.shape[1] > width:
        img = cv2.resize(img, (width, int(round(img.shape[0] * width / img.shape[1]))), interpolation=cv2.INTER_AREA)
    age_ms = max(0.0, (time.time_ns() - int(frame.timestamp_ns)) / 1e6)
    headers = {"Cache-Control": "no-store", "X-Frame-Id": str(frame.frame_id), "X-Frame-Age-Ms": f"{age_ms:.0f}",
               "X-Frame-Size": f"{frame.image.shape[1]}x{frame.image.shape[0]}", "X-Frame-Status": frame.status.name}
    return Response(encode_jpeg(img, quality=max(30, min(int(q), 95))), media_type="image/jpeg", headers=headers)


@router.get("/{serial}/controls")
def get_controls(serial: str, request: Request) -> dict[str, Any]:
    require_at_least(request, "technician")
    return jsonable(get_ctx(request).fleet.controls(serial))


@router.post("/{serial}/controls")
def set_controls(serial: str, body: ControlsBody, request: Request) -> dict[str, Any]:
    """Write settings to the camera now and report what it read back (recorded in the audit trail)."""
    user = require_at_least(request, "technician")
    ctx = get_ctx(request)
    applied = ctx.fleet.set_controls(serial, dict(body.features), user["name"])
    _forget_station_settings(ctx)
    return {"ok": applied.ok, "requested": jsonable(applied.requested), "read_back": jsonable(applied.read_back),
            "mismatches": [{"feature": k, "requested": jsonable(v[0]), "read_back": jsonable(v[1])}
                           for k, v in sorted(applied.mismatches.items())],
            "controls": jsonable(ctx.fleet.controls(serial))}


@router.post("/{serial}/release")
def release(serial: str, request: Request) -> dict[str, Any]:
    require_at_least(request, "technician")
    return {"released": bool(get_ctx(request).fleet.release(serial))}


@router.post("/{serial}/save-to-program")
def save_to_program(serial: str, body: SaveSettingsBody, request: Request) -> dict[str, Any]:
    """Copy the camera's current settings into a program's camera role (a draft revision: approval rules apply)."""
    user = require_at_least(request, "engineer")
    ctx = get_ctx(request)
    role = clean_text(body.role, "role", max_len=40, required=True)
    info = ctx.fleet.controls(serial)
    from ...acquisition.dshow import features_from_controls
    features = features_from_controls(info.get("controls") or {})
    fmt = info.get("format") or {}
    for key, name in (("width", "Width"), ("height", "Height"), ("pixel_format", "PixelFormat")):
        if fmt.get(key):
            features[name] = fmt[key]
    program = ctx.programs.get(int(body.program_number))
    if not any(c.role == role for c in program.cameras):
        raise ServiceError("role_not_in_program", f"Program {program.number} has no camera role '{role}'.",
                           "Add the role in Program Studio or pick another program.")
    cams = [c.model_copy(update={"features": dict(features)}) if c.role == role else c for c in program.cameras]
    saved = ctx.programs.save_draft(program.model_copy(update={"cameras": cams}), user["name"])
    return {"program": {"number": saved.number, "revision": saved.revision, "state": saved.state},
            "role": role, "features": jsonable(features)}


@router.post("/network")
def add_network_camera(body: NetcamBody, request: Request) -> dict[str, Any]:
    """Add an HTTP snapshot / MJPEG camera (development and trials; identity = URL)."""
    user = require_at_least(request, "technician")
    url = clean_text(body.url, "url", max_len=400, required=True)
    name = clean_text(body.name or "", "name", max_len=80)
    return jsonable(get_ctx(request).fleet.add_network_camera(url, name, float(body.fps or 5.0), user["name"]))


@router.delete("/network/{serial}")
def remove_network_camera(serial: str, request: Request) -> dict[str, Any]:
    user = require_at_least(request, "technician")
    return {"removed": bool(get_ctx(request).fleet.remove_network_camera(serial, user["name"]))}


@router.delete("/{serial}")
def forget_camera(serial: str, request: Request) -> dict[str, Any]:
    """Remove an unbound camera from the list (old, replaced or test cameras); it reappears if still connected."""
    user = require_at_least(request, "technician")
    return {"removed": bool(get_ctx(request).fleet.forget(serial, user["name"]))}


@router.get("/health")
def health(request: Request) -> dict[str, Any]:
    ctx = get_ctx(request)
    return {"station": station_id(ctx), "items": jsonable(ctx.fleet.health(station_id(ctx)))}
