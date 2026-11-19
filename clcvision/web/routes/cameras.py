"""Camera fleet: drivers, discovery, station bindings (with replacement), snapshots, profiles and health."""
from __future__ import annotations

from typing import Any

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
    return {
        "role": role, "program": {"number": program.number, "revision": program.revision},
        "requested": jsonable(applied.requested), "read_back": jsonable(applied.read_back),
        "mismatches": [{"feature": k, "requested": jsonable(v[0]), "read_back": jsonable(v[1])}
                       for k, v in sorted(applied.mismatches.items())],
        "settings_sha256": applied.settings_sha256, "profile_sha256": profile.settings_sha256(), "ok": applied.ok,
    }


@router.get("/health")
def health(request: Request) -> dict[str, Any]:
    ctx = get_ctx(request)
    return {"station": station_id(ctx), "items": jsonable(ctx.fleet.health(station_id(ctx)))}
