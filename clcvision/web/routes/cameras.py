"""Camera fleet: drivers, discovery, station bindings (with replacement), snapshots, profiles and health."""
from __future__ import annotations

import time
from typing import Any

import cv2
from fastapi import APIRouter, Request
from fastapi.responses import Response
from pydantic import BaseModel

from ...fleet import usbbusy
from ...model.camera import Binding, BindingState, CameraProfile
from ...runtime.services import AppContext, ServiceError
from ..deps import get_ctx
from ._common import active_program_key, clean_text, log, refuse, require_at_least, station_id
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


class UseBody(BaseModel):
    serial: str
    role: str = "main"
    move: bool = False             # the camera has another role here: move it (audited) instead of refusing


class ModeBody(BaseModel):
    width: int = 0
    height: int = 0
    pixel_format: str = ""
    auto: bool = False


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


def _plug(ctx: AppContext) -> dict[str, Any]:
    """New cameras and missing bound cameras (plug-in watch); a fleet without the watch reports nothing new."""
    watch = getattr(ctx.fleet, "watch", None)
    if not callable(watch):
        return {"station": station_id(ctx), "new_cameras": [], "roles": [], "watching": []}
    return jsonable(watch(station_id(ctx)))


@router.get("")
def overview(request: Request) -> dict[str, Any]:
    ctx = get_ctx(request)
    plug = _plug(ctx)
    return {"station": station_id(ctx), "drivers": jsonable(ctx.fleet.drivers()), "cameras": _camera_rows(ctx),
            "bindings": [binding_view(b) for b in ctx.fleet.bindings()], "required_roles": _required_roles(ctx),
            "states": [s.value for s in BindingState], "plug": plug}



# ---------------------------------------------------------------------- one-click camera switcher (lane FIX item 11)
_KIND = {"uvc": "usb", "gige": "gige", "pylon": "gige", "gentl": "gige", "netcam": "ip", "onvif": "ip",
         "insight": "insight", "folder": "folder", "ptzsim": "test", "synthetic": "test", "replay": "test"}


def _lost_text(ctx: Any, serial: str) -> str | None:
    """'lost - reconnecting' while the reconnect watch has this camera as lost (QA3-B #12: the chip stayed green)."""
    try:
        from ...fleet import reconnect
        return "lost - reconnecting" if reconnect.lost_reason(ctx.fleet, serial) else None
    except Exception:  # noqa: BLE001 - the chip still shows the binding
        return None


def _device_rows(ctx: Any) -> list[dict[str, Any]]:
    station = station_id(ctx)
    rows = []
    for c in _camera_rows(ctx):
        idn = c.get("identity") or {}
        serial = idn.get("serial")
        if not serial:
            continue
        b = c.get("binding") if isinstance(c.get("binding"), dict) and c["binding"].get("station") in (None, station) \
            else None
        # QA4: a camera that is open now is connected, whatever an older look said; a camera nobody has looked for
        # since the station started (present None) but that an old look missed is "not checked": it may be picked
        # (the switch opens it and says why when it cannot) instead of refusing a working camera as "not connected".
        unchecked = c.get("present") is None and c.get("reachable") is False and not c.get("open")
        present = bool(c.get("open")) or (c.get("reachable") is not False and c.get("present") is not False)
        held = c.get("held") if isinstance(c.get("held"), dict) else None
        details = c.get("details") or {}
        local = isinstance(details.get("url"), str) and bool(usbbusy.relay_host(details["url"]))
        lost = _lost_text(ctx, serial) if b else None
        # TIDYA h1 (QA3-B #12): an added network camera stays "present" (its address is configured) even when nothing
        # answers there; the driver's last error says so - the chip / menu show it as not answering, not green "ready"
        dead = bool(details.get("error")) and not c.get("open") and details.get("reachable") is not True
        if unchecked and not b:
            status, text = "unchecked", "not checked since the station started: pick it to try, or Look again"
        elif not present:
            status, text = "absent", "not connected"
        elif dead and not lost and not held:      # a camera held by another program stays "held" (TIDYA review)
            status, text = "offline", "not answering" + (f" (used for {b.get('role')})" if b else "")
        elif lost:
            status, text = "lost", f"used for {b.get('role')}; {lost}"
        elif held and not c.get("open"):
            status, text = "held", "in use by another program on this PC"
        elif b:
            status, text = "bound", f"used for {b.get('role')}"
        else:
            status, text = "ready", "ready"
        # lane CAMFIX (QA4-C m7): an IP camera on this PC is a relay of a camera of this PC only when it answers with
        # a picture; a local address that does not answer is an ordinary camera that does not answer
        relay = local and status in ("ready", "bound") and not details.get("error")
        rows.append({"serial": serial, "name": c.get("name") or details.get("name") or idn.get("model") or serial,
                     "model": idn.get("model"), "vendor": idn.get("vendor"), "driver": idn.get("driver_id"),
                     "kind": "ip" if local else _KIND.get(str(idn.get("driver_id")), "camera"),
                     "relay": relay, "present": present, "open": bool(c.get("open")), "status": status,
                     "status_text": ("relay of a camera on this PC; " + text) if relay else text,
                     "role": b.get("role") if b else None, "size": c.get("last_size") or details.get("max_resolution"),
                     "strength": idn.get("strength")})
    order = {"bound": 0, "lost": 0, "ready": 0, "held": 1, "unchecked": 1, "offline": 2, "absent": 2}
    rows.sort(key=lambda r: (order.get(r["status"], 3), r["relay"], str(r["name"]).lower()))
    return rows


@router.get("/devices")
def devices(request: Request) -> dict[str, Any]:
    """The station's camera per role and every camera it can switch to, present ones first (device chip + picker)."""
    require_at_least(request, "operator")
    ctx = get_ctx(request)
    rows = _device_rows(ctx)
    by_serial = {r["serial"]: r for r in rows}
    roles = [{"role": b.role, "serial": b.serial, "state": b.state.value if hasattr(b.state, "value") else str(b.state),
              **{k: by_serial.get(b.serial, {}).get(k) for k in ("name", "kind", "status", "status_text", "size")}}
             for b in ctx.fleet.bindings() if b.station == station_id(ctx)]
    roles.sort(key=lambda r: (r["role"] != "main", r["role"]))
    mode = None
    try:
        mode = (ctx.station.status() or {}).get("mode")
    except Exception:  # noqa: BLE001 - informative only
        log.debug("station mode unknown", exc_info=True)
    return {"station": station_id(ctx), "mode": mode, "roles": roles, "devices": rows}


class SwitchBody(BaseModel):
    serial: str
    role: str = "main"


@router.post("/switch")
def switch_camera(body: SwitchBody, request: Request) -> dict[str, Any]:
    """One-click camera switch for a role (Casey 2026-11-25: "make it easy to flip between devices"): the same audited
    path as Use for this station (replacement, or a move from another role), the station forgets the written camera
    settings (the next inspection writes the program's settings or the camera's station default) and warms the new
    stream. Test mode only: in Production a camera switch is refused with the reason."""
    user = require_at_least(request, "engineer")
    ctx = get_ctx(request)
    role = clean_text(body.role or "main", "role", max_len=40, required=True)
    serial = clean_text(body.serial, "serial", max_len=80, required=True)
    try:
        mode = (ctx.station.status() or {}).get("mode")
    except Exception:  # noqa: BLE001 - unknown mode: refuse like production
        mode = "unknown"
    if mode != "test":
        raise ServiceError("switch-refused", "Switching cameras is refused: the station is in "
                           f"{'Production' if mode == 'production' else 'an unknown mode'}.",
                           "Put the station in Test mode on the Run screen first. A new camera must be qualified "
                           "again before production.")
    current = ctx.fleet.binding(station_id(ctx), role)
    if current is not None and current.serial == serial:
        return {**binding_view(current), "unchanged": True, "station_mode": mode}
    other = next((x for x in ctx.fleet.bindings() if x.serial == serial and x.station == station_id(ctx)
                  and x.role != role), None)
    move = getattr(ctx.fleet, "move_camera", None)
    if other is not None and callable(move):
        b = move(station_id(ctx), role, serial, user["name"])
    elif callable(getattr(ctx.fleet, "use_for_station", None)):
        b = ctx.fleet.use_for_station(station_id(ctx), role, serial, user["name"])
    else:
        b = (ctx.fleet.accept_replacement(station_id(ctx), role, serial, user["name"]) if current is not None
             else ctx.fleet.bind(station_id(ctx), role, serial, user["name"]))
    _forget_station_settings(ctx)
    _warm(ctx, serial)
    return {**binding_view(b), "unchanged": False, "station_mode": mode,
            "previous": current.serial if current is not None else None}


@router.get("/watch")
def watch(request: Request) -> dict[str, Any]:
    """Plug and play: polled by the Cameras page every few seconds (a cheap USB device list; a full look at the
    USB cameras only when it changed). Lists new cameras and the presence of each bound camera."""
    return _plug(get_ctx(request))


@router.post("/use-for-station")
def use_for_station(body: UseBody, request: Request) -> dict[str, Any]:
    """"Use for this station": bind the role (default main) to this camera, through the audited replacement path
    when the role already has a camera. The binding starts PENDING, so production stays refused until the camera
    is qualified; the station is put in Test mode so parts can be tried at once."""
    user = require_at_least(request, "engineer")
    ctx = get_ctx(request)
    role = clean_text(body.role or "main", "role", max_len=40, required=True)
    serial = clean_text(body.serial, "serial", max_len=80, required=True)
    other = next((x for x in ctx.fleet.bindings() if x.serial == serial and x.station == station_id(ctx)
                  and x.role != role), None)
    move = getattr(ctx.fleet, "move_camera", None)
    use = getattr(ctx.fleet, "use_for_station", None)
    if other is not None and callable(move):
        if not body.move:
            # real cameras 2026-11-25: a bare 409 "Unbind it from station-1/aux first"; the page now offers the move
            raise ServiceError("camera-in-other-role", f"This camera is already used for role '{other.role}'.",
                               f"Move it from {other.role} to {role}: role {other.role} then has no camera, and "
                               f"{role} starts PENDING (Test mode until it is qualified).")
        b = move(station_id(ctx), role, serial, user["name"])
    elif callable(use):
        b = use(station_id(ctx), role, serial, user["name"])
    else:
        current = ctx.fleet.binding(station_id(ctx), role)
        b = (ctx.fleet.accept_replacement(station_id(ctx), role, serial, user["name"]) if current is not None
             else ctx.fleet.bind(station_id(ctx), role, serial, user["name"]))
    _forget_station_settings(ctx)
    mode = None
    station = getattr(ctx, "station", None)
    try:
        mode = (station.status() or {}).get("mode") if station is not None else None
        if mode == "production":
            mode = (station.set_mode("test", user["name"]) or {}).get("mode", "test")
    except Exception:  # noqa: BLE001 - the binding is made; the mode is shown on the Run page
        pass
    _warm(ctx, serial)
    return {**binding_view(b), "station_mode": mode}


def _warm(ctx: Any, serial: str) -> None:
    """Open the newly bound camera and take one picture in the background, never while the station inspects, so
    the first trigger does not wait for a starting stream (fleet.warm_up)."""
    warm = getattr(ctx.fleet, "warm_up", None)
    if not callable(warm):
        return
    station = getattr(ctx, "station", None)

    def busy() -> bool:
        try:
            return bool(getattr(station, "busy", False)) if station is not None else False
        except Exception:  # noqa: BLE001 - unknown: do not touch the camera
            return True
    try:
        warm(serial, busy=busy)
    except Exception:  # noqa: BLE001 - only a convenience
        log.debug("camera %s: warm-up not started", serial, exc_info=True)


@router.get("/{serial}/station-default")
def get_station_default(serial: str, request: Request) -> dict[str, Any]:
    """The camera's station default: the settings the station writes when a program has none for its role."""
    require_at_least(request, "technician")
    fn = getattr(get_ctx(request).fleet, "station_default", None)
    return {"serial": serial, "station_default": jsonable(fn(serial)) if callable(fn) else None}


@router.post("/{serial}/station-default")
def save_station_default(serial: str, request: Request) -> dict[str, Any]:
    """"Save as station default" (Cameras live view): the camera's current settings become the ones the station
    uses for programs without camera settings (engineer+, audited)."""
    user = require_at_least(request, "engineer")
    ctx = get_ctx(request)
    out = _fleet_fn(ctx, "save_station_default")(serial, user["name"], source="live-view")
    _forget_station_settings(ctx)
    return {"serial": serial, "station_default": jsonable(out)}


@router.delete("/{serial}/station-default")
def clear_station_default(serial: str, request: Request) -> dict[str, Any]:
    user = require_at_least(request, "engineer")
    ctx = get_ctx(request)
    return {"serial": serial, "cleared": bool(_fleet_fn(ctx, "clear_station_default")(serial, user["name"]))}


@router.post("/{serial}/ignore")
def ignore_camera(serial: str, request: Request) -> dict[str, Any]:
    """"Not this camera": stop offering it as a new camera (it stays in the camera list)."""
    user = require_at_least(request, "technician")
    fn = getattr(get_ctx(request).fleet, "ignore_camera", None)
    return {"ignored": bool(fn(serial, user["name"])) if callable(fn) else False}


@router.post("/{serial}/mode")
def set_mode(serial: str, body: ModeBody, request: Request) -> dict[str, Any]:
    """Choose the video mode this camera opens with (auto: the best useful mode); remembered per camera."""
    user = require_at_least(request, "technician")
    ctx = get_ctx(request)
    fn = getattr(ctx.fleet, "set_mode", None)
    if not callable(fn):
        raise ServiceError("mode-not-selectable", "The video mode cannot be chosen on this station.")
    mode = None if body.auto else {"width": body.width, "height": body.height, "pixel_format": body.pixel_format}
    out = fn(serial, mode, user["name"])
    _forget_station_settings(ctx)
    _LIVE_CACHE.pop(serial, None)
    return jsonable(out)


@router.get("/{serial}/assist")
def assist(serial: str, request: Request, x: float = 0.35, y: float = 0.35, w: float = 0.30,
           h: float = 0.30) -> dict[str, Any]:
    """Setup helpers for the live view: focus score of the focus box (full-resolution pixels), histogram and
    clipped highlights / shadows of the newest frame. Nothing is stored."""
    require_at_least(request, "technician")
    from ...acquisition.assist import assist as measure
    frame = get_ctx(request).fleet.preview(serial)
    out = measure(frame.image, (x, y, w, h))
    out.update(frame_id=frame.frame_id, size=f"{frame.image.shape[1]}x{frame.image.shape[0]}",
               age_ms=round(max(0.0, (time.time_ns() - int(frame.timestamp_ns)) / 1e6), 1))
    return out


@router.get("/drivers")
def drivers(request: Request) -> dict[str, Any]:
    return {"items": jsonable(get_ctx(request).fleet.drivers())}


@router.post("/discover")
def discover(request: Request) -> dict[str, Any]:
    require_at_least(request, "technician")
    fleet = get_ctx(request).fleet
    items = jsonable(fleet.discover())
    # lane CAMFIX: a look that failed (or missed a camera that is open and streaming) changes nothing and says so
    looks = fleet.look_notes() if callable(getattr(fleet, "look_notes", None)) else []
    return {"items": items, "looks": jsonable(looks)}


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


class UnbindBody(BaseModel):
    role: str
    reason: str


@router.post("/unbind")
def unbind(body: UnbindBody, request: Request) -> dict[str, Any]:
    """Free a role of this station (QA3-B #15: the bindings table had no unbind). Audited as fleet.unbind with the
    reason; the camera stays in the camera list."""
    user = require_at_least(request, "technician")
    ctx = get_ctx(request)
    role = clean_text(body.role, "role", max_len=40, required=True)
    reason = clean_text(body.reason, "reason", max_len=200, required=True)
    if ctx.fleet.binding(station_id(ctx), role) is None:
        raise ServiceError("not-bound", f"No camera is bound to role {role}.", "Reload the Cameras page.")
    ctx.fleet.unbind(station_id(ctx), role, user["name"], reason=reason)
    return {"role": role, "unbound": True}


@router.get("/snapshot/{serial}.jpg")
def snapshot(serial: str, request: Request) -> Response:
    """Preview frame of any discovered camera. Technician+ because it touches the hardware."""
    require_at_least(request, "technician")
    frame = get_ctx(request).fleet.snapshot(serial)
    headers = {"Cache-Control": "no-store", "X-Frame-Status": frame.status.name,
               "X-Frame-Id": str(frame.frame_id), "X-Settings-Hash": frame.settings_hash or ""}
    if getattr(frame.image, "shape", None) is not None and len(frame.image.shape) >= 2:   # QA3: the switch's test picture showed "- -"
        headers["X-Frame-Size"] = f"{frame.image.shape[1]}x{frame.image.shape[0]}"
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
        raise ServiceError("role_not_in_program", f"No.{int(program.number):03d} rev {program.revision} has no camera role '{role}'.",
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
_LIVE_CACHE: dict[str, tuple[tuple[int, int, int], bytes, str]] = {}
"""serial -> ((frame time, width, quality), JPEG, frame size): a second viewer, or a poll faster than the camera,
gets the same encoded preview instead of another resize + encode of a 4K frame."""


@router.get("/live/{serial}.jpg")
def live_jpeg(serial: str, request: Request, w: int = 1280, q: int = 75) -> Response:
    """Newest frame for the live view (the page polls this a few times per second; nothing is stored). The preview
    is downscaled on the server to the width the page shows (default 1280 px), so a 4K camera stays smooth."""
    require_at_least(request, "technician")
    frame = get_ctx(request).fleet.preview(serial)
    width = max(160, min(int(w), 3840))
    quality = max(30, min(int(q), 95))
    key = (int(frame.timestamp_ns), width, quality)
    cached = _LIVE_CACHE.get(serial)
    if cached is not None and cached[0] == key:
        data, size = cached[1], cached[2]
    else:
        img = frame.image
        size = f"{img.shape[1]}x{img.shape[0]}"
        if img.shape[1] > width:
            img = cv2.resize(img, (width, int(round(img.shape[0] * width / img.shape[1]))), interpolation=cv2.INTER_AREA)
        data = encode_jpeg(img, quality=quality)
        _LIVE_CACHE[serial] = (key, data, size)
    age_ms = max(0.0, (time.time_ns() - int(frame.timestamp_ns)) / 1e6)
    headers = {"Cache-Control": "no-store", "X-Frame-Id": str(frame.frame_id), "X-Frame-Age-Ms": f"{age_ms:.0f}",
               "X-Frame-Size": size, "X-Frame-Status": frame.status.name}
    return Response(data, media_type="image/jpeg", headers=headers)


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
    if info.get("genicam"):
        features = _genicam_features(info.get("controls") or {})
    else:
        from ...acquisition.dshow import features_from_controls
        features = features_from_controls(info.get("controls") or {})
    fmt = info.get("format") or {}
    for key, name in (("width", "Width"), ("height", "Height"), ("pixel_format", "PixelFormat")):
        if fmt.get(key):
            features[name] = fmt[key]
    from ...fleet.imaging import AUTO_OF, imaging_from_info, is_auto, pin_program
    for value, auto in AUTO_OF.items():   # lane PIN: a value under an automatic mode is the camera's own, and
        if value in features and auto in features and is_auto(features[auto]):   # writing it would turn auto off
            features.pop(value)
    program = ctx.programs.get(int(body.program_number))
    if not any(c.role == role for c in program.cameras):
        # TIDYA h1: the program number / role typed in Live view is wrong input (422), not a state conflict (409)
        raise refuse("role_not_in_program", f"No.{int(program.number):03d} has no camera role '{role}'.",
                     "Add the role in Program Studio or pick another program.", status=422)
    cams = [c.model_copy(update={"features": dict(features)}) if c.role == role else c for c in program.cameras]
    # lane PIN: the imaging part also goes to the role's aimed close-up roles (same camera), and the role is pinned
    draft = pin_program(program.model_copy(update={"cameras": cams}), role, imaging_from_info(info),
                        source="Save settings to program", serial=serial)
    saved = ctx.programs.save_draft(draft, user["name"])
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



def _genicam_features(controls: dict[str, Any]) -> dict[str, Any]:
    """Program features from a GenICam camera's settings panel: writable values plus the auto modes."""
    features: dict[str, Any] = {}
    for name, c in controls.items():
        if not isinstance(c, dict) or not c.get("writable"):
            continue
        if c.get("auto_capable"):
            features[{"ExposureTime": "ExposureAuto", "Gain": "GainAuto"}.get(name, name + "Auto")] = \
                "Continuous" if c.get("auto") else "Off"
            if c.get("auto"):
                continue
        if c.get("value") is not None:
            features[name] = c["value"]
    return features


# ---------------------------------------------------------------------- Add camera: find, manual add, fix IP
class IpCamBody(BaseModel):
    url: str
    name: str = ""
    fps: float = 5.0
    user: str = ""
    password: str | None = None
    transport: str = "tcp"
    settle_ms: float = 0.0
    replace: bool = False          # overwrite a camera already added with this address


class OnvifBody(BaseModel):
    address: str
    user: str = ""
    password: str = ""
    name: str = ""
    profile: str | None = None


class InsightBody(BaseModel):
    host: str
    user: str = "admin"
    password: str | None = None
    name: str = ""
    port: int = 23
    trigger: str = "sw8"
    replace: bool = False


class GigeIpBody(BaseModel):
    ip: str


class FolderBody(BaseModel):
    path: str
    pattern: str = ""
    name: str = ""
    wait_ms: int = 5000


class ForceIpBody(BaseModel):
    mac: str
    ip: str
    subnet: str
    gateway: str = "0.0.0.0"
    confirm: bool = False


def _fleet_fn(ctx: AppContext, name: str) -> Any:
    fn = getattr(ctx.fleet, name, None)
    if not callable(fn):
        raise ServiceError("not-supported", "This station's camera service cannot do that yet.",
                           "Update the station software.")
    return fn


def _secret(value: str | None) -> str | None:
    if value is None:
        return None
    if len(value) > 128 or any(ord(ch) < 32 for ch in value):
        raise ServiceError("bad-password", "The password is too long or contains control characters.",
                           "Use at most 128 printable characters.")
    return value


@router.post("/find")
def find_cameras(request: Request) -> dict[str, Any]:
    """Find cameras: every driver, the raw GigE Vision discovery (wrong subnets too), ONVIF WS-Discovery and the
    USB devices without a driver, in parallel (about 3 s). Read-only. Answers with one card per camera."""
    require_at_least(request, "technician")
    ctx = get_ctx(request)
    fn = getattr(ctx.fleet, "find_cameras", None)
    if callable(fn):
        return jsonable(fn(station_id(ctx)))
    cards = []
    for info in ctx.fleet.discover():                       # older fleet service: plain discovery as cards
        ident = info.identity
        cards.append({"id": ident.serial, "serial": ident.serial, "kind": "genicam", "kind_label": ident.driver_id,
                      "driver": ident.driver_id, "driver_label": ident.driver_id, "vendor": ident.vendor,
                      "model": ident.model, "address": ident.ip or ident.interface or "", "status":
                      "ready" if info.reachable else "offline", "status_text": info.status, "capabilities": [],
                      "notes": [], "actions": ["use", "test", "live"] if info.reachable else [], "known": True,
                      "present": info.reachable, "bindings": [], "identity": ident.strength.value})
    return {"station": station_id(ctx), "cards": cards, "drivers": [], "producers": [], "took_ms": None,
            "summary": {"cameras": len(cards)}, "basic": True}


@router.get("/producers")
def producers(request: Request) -> dict[str, Any]:
    """GenTL producers (.cti) found in GENICAM_GENTL64_PATH and the makers' usual install folders."""
    ctx = get_ctx(request)
    fn = getattr(ctx.fleet, "producers", None)
    return {"items": jsonable(fn()) if callable(fn) else []}


@router.post("/add/ip")
def add_ip_camera(body: IpCamBody, request: Request) -> dict[str, Any]:
    """Add an IP camera: HTTP snapshot, MJPEG or RTSP address with an optional login (never echoed back)."""
    user = require_at_least(request, "technician")
    ctx = get_ctx(request)
    url = clean_text(body.url, "url", max_len=400, required=True)
    name = clean_text(body.name or "", "name", max_len=80)
    cam_user = clean_text(body.user or "", "user", max_len=64)
    fn = getattr(ctx.fleet, "add_ip_camera", None)
    if not callable(fn):
        return jsonable(ctx.fleet.add_network_camera(url, name, float(body.fps or 5.0), user["name"]))
    return jsonable(fn(url, name, float(body.fps or 5.0), user["name"], station=station_id(ctx), cam_user=cam_user,
                       password=_secret(body.password), transport="udp" if body.transport == "udp" else "tcp",
                       settle_ms=float(body.settle_ms or 0.0), replace=bool(body.replace)))


@router.post("/add/onvif")
def add_onvif_camera(body: OnvifBody, request: Request) -> dict[str, Any]:
    """Add an ONVIF camera: the camera reports its own stream / snapshot address (login required)."""
    user = require_at_least(request, "technician")
    ctx = get_ctx(request)
    address = clean_text(body.address, "address", max_len=300, required=True)
    return jsonable(_fleet_fn(ctx, "add_onvif_camera")(
        address, clean_text(body.user or "", "user", max_len=64), _secret(body.password) or "",
        clean_text(body.name or "", "name", max_len=80), user["name"], station=station_id(ctx),
        profile=clean_text(body.profile, "profile", max_len=64) if body.profile else None))


@router.post("/add/insight")
def add_insight_camera(body: InsightBody, request: Request) -> dict[str, Any]:
    """Add a Cognex In-Sight by IP: one Native Mode login proves the address and reads the serial number."""
    user = require_at_least(request, "technician")
    ctx = get_ctx(request)
    host = clean_text(body.host, "host", max_len=253, required=True)
    if not 1 <= int(body.port) <= 65535:
        raise ServiceError("bad-port", "The port must be 1-65535 (Native Mode uses 23).")
    return jsonable(_fleet_fn(ctx, "add_insight_camera")(
        host, clean_text(body.user or "admin", "user", max_len=64), _secret(body.password),
        clean_text(body.name or "", "name", max_len=80), user["name"], station=station_id(ctx), port=int(body.port),
        trigger="none" if body.trigger == "none" else "sw8", replace=bool(body.replace)))


@router.post("/gige/probe")
def probe_gige_ip(body: GigeIpBody, request: Request) -> dict[str, Any]:
    """Verify one GigE Vision address without saving it or claiming the camera."""
    require_at_least(request, "technician")
    ip = clean_text(body.ip, "ip", max_len=45, required=True)
    return jsonable(_fleet_fn(get_ctx(request), "probe_gige_ip")(ip))


@router.post("/add/gige")
def add_gige_by_ip(body: GigeIpBody, request: Request) -> dict[str, Any]:
    """GigE Vision camera by IP address (unicast discovery; remembered for the next Find)."""
    user = require_at_least(request, "technician")
    ctx = get_ctx(request)
    ip = clean_text(body.ip, "ip", max_len=45, required=True)
    return jsonable(_fleet_fn(ctx, "add_gige_by_ip")(ip, user["name"], station=station_id(ctx)))


@router.post("/add/folder")
def add_watch_folder(body: FolderBody, request: Request) -> dict[str, Any]:
    """Watch folder (engineer+: it reads a folder of this PC or a network share)."""
    user = require_at_least(request, "engineer")
    ctx = get_ctx(request)
    path = clean_text(body.path, "path", max_len=400, required=True)
    pattern = clean_text(body.pattern or "", "pattern", max_len=120)
    return jsonable(_fleet_fn(ctx, "add_watch_folder")(
        path, pattern, clean_text(body.name or "", "name", max_len=80), user["name"], station=station_id(ctx),
        wait_ms=int(body.wait_ms or 5000)))


@router.delete("/source/{serial}")
def remove_source(serial: str, request: Request) -> dict[str, Any]:
    """Remove an added IP camera, In-Sight or watch folder (never a bound one)."""
    user = require_at_least(request, "technician")
    ctx = get_ctx(request)
    fn = getattr(ctx.fleet, "remove_source", None)
    if not callable(fn):
        return {"removed": bool(ctx.fleet.remove_network_camera(serial, user["name"]))}
    return {"removed": bool(fn(serial, user["name"]))}


@router.post("/gige/force-ip")
def gige_force_ip(body: ForceIpBody, request: Request) -> dict[str, Any]:
    """Fix IP: give a GigE Vision camera on the wrong subnet a temporary address in the PC's camera network
    (engineer+, explicit confirmation, audited before anything is sent)."""
    user = require_at_least(request, "engineer")
    ctx = get_ctx(request)
    if not body.confirm:
        raise ServiceError("confirm-required", "Changing a camera's IP address needs an explicit confirmation.",
                           "Tick the confirmation in the Fix IP dialog.")
    mac = clean_text(body.mac, "mac", max_len=17, required=True)
    ip = clean_text(body.ip, "ip", max_len=15, required=True)
    subnet = clean_text(body.subnet, "subnet", max_len=15, required=True)
    gateway = clean_text(body.gateway or "0.0.0.0", "gateway", max_len=15)
    return jsonable(_fleet_fn(ctx, "force_gige_ip")(mac, ip, subnet, user["name"], gateway=gateway or "0.0.0.0"))


@router.get("/{serial}/diagnostics")
def diagnostics(serial: str, request: Request) -> dict[str, Any]:
    """Per-kind diagnostics: plain checks (ok / warn / bad / unknown) plus the raw counters."""
    require_at_least(request, "technician")
    return jsonable(_fleet_fn(get_ctx(request), "diagnostics")(serial))
