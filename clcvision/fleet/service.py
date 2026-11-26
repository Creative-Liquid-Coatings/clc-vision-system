"""Camera fleet service: discovery, role bindings, cached handles, fail-closed grabbing and imaging health.

Implements clcvision.runtime.services.FleetService (lane 14 sections 4.3-4.6, lane 06 section 4.1.8):

* Identity is the serial, never an index. Programs reference roles; bindings map station/role -> serial.
* Binding states: PENDING -> CALIBRATED -> CHALLENGED -> VERIFIED, any -> FAULT, any -> PENDING. Only VERIFIED may
  pass production (StationService checks it). A replacement camera always starts at PENDING, and a firmware
  change seen during discovery sends its binding back to PENDING.
* WEAK identities (USB and network cameras) may be bound for test mode but never VERIFIED unless settings has
  allow_weak_production = True. The development drivers (synthetic, replay; CLCV_DEV_CAMERAS=1 only) may reach
  VERIFIED so automated tests work, but cameras() reports production_allowed False for every weak or virtual camera
  and their frames are NON_PRODUCTION, so the station refuses them in production mode.
* A missing bound camera is never substituted: open() raises ServiceError("camera-missing") naming the camera that
  is connected instead, grab() returns a fail-closed frame, and accept_replacement() is the only way to move a
  role to another serial.
* Handles are cached per serial and serialised per serial; any driver exception drops the handle (it is reopened
  on the next use, which also re-checks identity) and close_all() releases everything.
* Permissive changes (bind, VERIFIED, replacement) are audited before they are committed: if the audit service
  refuses, the change is not made.
"""
from __future__ import annotations

import contextlib
import dataclasses
import logging
import re
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from ..acquisition.base import AppliedSettings, CameraHandle, Frame, FrameStatus
from ..acquisition.common import failed_frame
from ..acquisition.registry import DriverRegistry
from ..acquisition.replay import SIM_SERIAL, SyntheticDriver
from ..model.camera import (Binding, BindingState, CameraIdentity, CameraInfo, CameraProfile, DriverInfo,
                            HealthBaseline, HealthSample, IdentityStrength)
from ..runtime.services import ServiceError
from .health import evaluate, image_metrics
from .reconnect import liveness
from .sources import CameraSourcesMixin
from . import usbbusy
from .station_defaults import IMAGING_CLASS as DEFAULT_CLASS
from .station_defaults import StationDefaultsMixin, default_view
from .store import CameraRecord, FleetStore, baseline_to_dict, binding_to_dict, identity_to_dict, utc_now

log = logging.getLogger(__name__)

VIRTUAL_DRIVERS = frozenset({"synthetic", "replay"})
LIVE_FRAME_AGE_S = 2.5   # a streaming camera with a frame this fresh is connected, whatever a look says (lane CAMFIX)
GRAB_ALIVE_S = 30.0      # a camera without a stream whose last picture came this recently (and control is kept)
WEAK_NOTE = "development only - weak identity"
_LEGAL = {(BindingState.PENDING, BindingState.CALIBRATED), (BindingState.CALIBRATED, BindingState.CHALLENGED),
          (BindingState.CHALLENGED, BindingState.VERIFIED)}
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}$")
_SAFE = re.compile(r"[^A-Za-z0-9_.\-]+")


@dataclass
class _LastFrame:
    frame: Frame
    at: float


def _check_name(kind: str, value: str) -> str:
    value = str(value).strip()
    if not _NAME.match(value):
        raise ServiceError("invalid-name", f"Invalid {kind} name {value!r}.",
                           "Use 1-64 letters, digits, '_', '.' or '-' (no spaces or slashes).")
    return value


def _is_weak(identity: CameraIdentity) -> bool:
    return identity.strength == IdentityStrength.WEAK


class FleetServiceImpl(CameraSourcesMixin, StationDefaultsMixin):
    """FleetService backed by a DriverRegistry and <data_dir>/fleet/fleet.json."""

    SNAPSHOT_TIMEOUT_MS = 2000
    HEALTH_PERSIST_S = 30.0

    def __init__(self, settings: Any, registry: DriverRegistry | None = None, audit: Any = None) -> None:
        self._settings = settings
        self._registry = registry if registry is not None else DriverRegistry(settings)
        self._audit_service = audit
        self._lock = threading.RLock()
        self._data_dir = Path(settings.data_dir)
        self._store = FleetStore(self._data_dir / "fleet" / "fleet.json")
        self._state = self._store.load()
        self._handles: dict[str, CameraHandle] = {}
        self._serial_locks: dict[str, threading.RLock] = {}
        self._last_frames: dict[str, _LastFrame] = {}
        self._present: set[str] = set()
        self._discovered = False
        self._health_saved_at = 0.0
        self._watch_lock = threading.Lock()
        self._watch_at = 0.0
        self._watch_sig: dict[str, Any] = {}
        self._watched: set[str] = set()              # drivers whose presence the plug-in watch keeps up to date
        self._arrived: dict[str, float] = {}         # serial -> time it was plugged in while this station ran
        self._held: dict[str, dict[str, Any]] = {}   # serial -> connected, but another program on this PC holds it
        if self._state.recovered_from:
            log.error("fleet state was corrupt; moved to %s and started empty", self._state.recovered_from)
            self._audit("fleet.state_recovered", "system", {"moved_to": self._state.recovered_from}, required=False)
            self._save()
        elif not self._state.bindings:
            self._seed()
        for serial, mode in list(self._state.modes.items()):      # video modes chosen by hand on the Cameras page
            self._push_mode(serial, mode)

    # ------------------------------------------------------------------ inventory

    def drivers(self) -> list[DriverInfo]:
        return self._registry.infos()

    def discover(self) -> list[CameraInfo]:
        """Look for every camera (all drivers in parallel). Presence changes only for the drivers whose look answered;
        a driver whose look failed or ran out of time keeps its cameras as they were, and a camera that is open and
        delivering frames is never called unplugged (lane CAMFIX: one slow USB look on the live station at 02:18
        marked the bound, streaming main camera absent -> NOT READY 2001 until the next Find cameras)."""
        each_fn = getattr(self._registry, "discover_each", None)
        if each_fn is None:                      # a stand-in registry without per-driver looks
            infos = self._registry.discover_all()
            with self._lock:
                self._discovered = True
            by_driver: dict[str, list[CameraInfo]] = {}
            for info in infos:
                by_driver.setdefault(info.identity.driver_id, []).append(info)
            for driver_id, found in by_driver.items():
                self._seen_driver(driver_id, found)
            return infos
        each = each_fn(None)
        with self._lock:
            self._discovered = True
        reports = {}
        with contextlib.suppress(Exception):
            reports = {r.driver_id: r for r in self._registry.reports()}
        for driver_id, found in each.items():
            if found is None:
                report = reports.get(driver_id)
                self._failed_look(driver_id, getattr(report, "error", "") or "the look did not answer in time")
            else:
                self._seen_driver(driver_id, found)
        answered = {d: f for d, f in each.items() if f is not None}
        merge = getattr(self._registry, "_merge", None)
        return merge(answered) if merge is not None else [i for f in answered.values() for i in f]

    def look_notes(self) -> list[dict[str, Any]]:
        """Plain notes about the latest looks that failed or missed a camera that is open and streaming (newest first;
        shown with Find cameras and on the Cameras page)."""
        with self._lock:
            notes = list(self.__dict__.get("_looks", {}).values())
        return sorted(notes, key=lambda n: n.get("at", 0.0), reverse=True)

    def _note_look(self, driver_id: str, text: str, **extra: Any) -> None:
        with self._lock:
            looks = self.__dict__.setdefault("_looks", {})
            looks[driver_id] = {"driver_id": driver_id, "at": time.time(), "text": text, **extra}

    def _clear_look(self, driver_id: str) -> None:
        with self._lock:
            self.__dict__.get("_looks", {}).pop(driver_id, None)

    def _failed_look(self, driver_id: str, error: str) -> None:
        """A look of one driver failed: nothing about its cameras changes; logged and said once per failure."""
        kind = "USB" if driver_id == "uvc" else driver_id
        text = (f"The {kind} camera look failed ({error.rstrip('.')}). The camera list is kept as it was: no camera "
                "was marked unplugged. Press Find cameras again.")
        log.warning("%s look failed: %s (cameras kept as they were)", driver_id, error)
        self._note_look(driver_id, text, failed=True)

    def _delivering(self, serial: str) -> bool:
        """The camera is open here and delivering frames now: a stream with a fresh frame (no error), or a camera
        without a stream whose last picture came within GRAB_ALIVE_S and whose control is not lost."""
        with self._lock:
            handle = self.__dict__.get("_handles", {}).get(serial)
            ok_at = self.__dict__.get("_frame_ok", {}).get(serial)
        if handle is None or getattr(handle, "closed", False):
            return False
        try:
            lv = liveness(handle)
        except Exception:  # noqa: BLE001
            lv = {}
        if lv.get("error") or lv.get("control_lost"):
            return False
        age = lv.get("last_frame_age_s")
        if isinstance(age, (int, float)):
            return float(age) <= LIVE_FRAME_AGE_S
        return ok_at is not None and time.monotonic() - ok_at <= GRAB_ALIVE_S

    def _mark_seen(self, serial: str) -> None:
        """A camera opened or gave a picture: it is connected and reachable whatever an older look said (QA4 #3:
        the switcher must never refuse a camera that streams)."""
        with self._lock:
            self.__dict__.setdefault("_frame_ok", {})[serial] = time.monotonic()
            present = self.__dict__.get("_present")
            if present is not None:
                present.add(serial)

    def cameras(self) -> list[dict[str, Any]]:
        """Inventory: every camera seen or bound, with identity, bindings, presence and last health (JSON-ready)."""
        with self._lock:
            by_serial: dict[str, list[dict[str, Any]]] = {}
            for b in self._state.bindings.values():
                by_serial.setdefault(b.serial, []).append(
                    {"key": b.key, "station": b.station, "role": b.role, "state": b.state.value,
                     "reason": b.reason, "updated_at": b.updated_at})
            out: list[dict[str, Any]] = []
            for serial in sorted(set(self._state.cameras) | set(by_serial)):
                record = self._state.cameras.get(serial)
                identity = record.identity if record else None
                out.append({
                    "serial": serial,
                    "identity": identity_to_dict(identity) if identity else None,
                    "driver_id": identity.driver_id if identity else None,
                    "vendor": identity.vendor if identity else None,
                    "model": identity.model if identity else None,
                    "strength": identity.strength.value if identity else None,
                    "production_allowed": self._production_allowed(identity),
                    "present": self._presence(serial, identity),
                    "open": serial in self._handles,
                    "first_seen": record.first_seen if record else None,
                    "last_seen": record.last_seen if record else None,
                    "status": record.status if record else "not-detected",
                    "details": dict(record.details) if record else {},
                    "bindings": by_serial.get(serial, []),
                    "last_health": record.last_health if record else None,
                    "last_profile": record.last_profile if record else None,
                    "station_default": default_view(record.station_default) if record else None,
                    "last_size": record.last_size if record else None,
                    "held": dict(self._held[serial]) if serial in self._held else None,
                    "name": camera_name(record, serial),
                })
            return out

    # ------------------------------------------------------------------ bindings

    def bindings(self) -> list[Binding]:
        with self._lock:
            return [dataclasses.replace(b) for _, b in sorted(self._state.bindings.items())]

    def binding(self, station: str, role: str) -> Binding | None:
        with self._lock:
            b = self._state.bindings.get(f"{station}/{role}")
            return dataclasses.replace(b) if b else None

    def binding_history(self, limit: int = 100) -> list[dict[str, Any]]:
        """Most recent binding changes first (also in the audit trail; kept here for the Fleet page)."""
        with self._lock:
            return [dict(h) for h in reversed(self._state.history[-max(0, int(limit)):])]

    def bind(self, station: str, role: str, serial: str, user: str) -> Binding:
        station, role = _check_name("station", station), _check_name("role", role)
        key = f"{station}/{role}"
        with self._lock:
            record = self._require_record(serial)
            existing = self._state.bindings.get(key)
            if existing is not None and existing.serial == serial:
                return dataclasses.replace(existing)
            if existing is not None:
                raise ServiceError("role-bound", f"{key} is already bound to camera {existing.serial}.",
                                   "Use Replace camera to swap the camera; the new one starts at PENDING.")
            self._refuse_if_bound_elsewhere(serial, key)
            reason = f"bound by {user}"
            if _is_weak(record.identity):
                reason += f"; {WEAK_NOTE}"
            new = Binding(station, role, serial, BindingState.PENDING, utc_now(), reason)
            self._audit("fleet.bind", user, {"key": key, "serial": serial, "state": new.state.value,
                                             "reason": reason}, required=True)
            self._commit(new, event="bind", user=user)
        self._default_on_bind(serial, user)
        return dataclasses.replace(new)

    def unbind(self, station: str, role: str, user: str, reason: str = "") -> None:
        """Remove a binding (camera moved away); its baseline goes with it because it described that install."""
        key = f"{station}/{role}"
        with self._lock:
            existing = self._require_binding(station, role)
            self._audit("fleet.unbind", user, {"key": key, "serial": existing.serial, "reason": reason}, required=True)
            del self._state.bindings[key]
            self._state.baselines.pop(key, None)
            self._last_frames.pop(key, None)
            self._history("unbind", user, key, existing.serial, existing.state, None, reason)
            self._save()
        self._release_if_unbound(existing.serial)

    def accept_replacement(self, station: str, role: str, serial: str, user: str) -> Binding:
        key = f"{station}/{role}"
        with self._lock:
            existing = self._require_binding(station, role)
            if existing.serial == serial:
                raise ServiceError("same-camera", f"Camera {serial} is already bound to {key}.",
                                   "Nothing to replace: re-qualify the camera through the binding states instead.")
            record = self._require_record(serial)
            self._refuse_if_bound_elsewhere(serial, key)
            old = existing.serial
            reason = f"replacement accepted by {user}: {old} -> {serial}; re-qualify before production"
            if _is_weak(record.identity):
                reason += f"; {WEAK_NOTE}"
            new = Binding(existing.station, existing.role, serial, BindingState.PENDING, utc_now(), reason)
            self._audit("fleet.accept_replacement", user, {"key": key, "old_serial": old, "serial": serial,
                                                           "old_state": existing.state.value}, required=True)
            self._last_frames.pop(key, None)
            self._commit(new, event="replace", user=user, old_serial=old, old_state=existing.state)
            old_rec = self._state.cameras.get(old)
            streaming = old_rec is not None and old_rec.identity.driver_id in self.WARM_DRIVERS
        self._release_if_unbound(old, grace=self.KEEP_WARM_S if streaming else 0.0)
        self._default_on_bind(serial, user)
        return dataclasses.replace(new)

    def set_binding_state(self, station: str, role: str, state: BindingState, reason: str, user: str) -> Binding:
        try:
            target = BindingState(state)
        except ValueError:
            raise ServiceError("invalid-state", f"Unknown binding state {state!r}.",
                               f"Use one of {', '.join(s.value for s in BindingState)}.") from None
        key = f"{station}/{role}"
        with self._lock:
            existing = self._require_binding(station, role)
            current = existing.state
            if target not in (BindingState.FAULT, BindingState.PENDING) and (current, target) not in _LEGAL:
                raise ServiceError("illegal-transition", f"{key}: {current.value} -> {target.value} is not allowed.",
                                   "Follow PENDING -> CALIBRATED -> CHALLENGED -> VERIFIED; FAULT and PENDING "
                                   "are always allowed.")
            if target == BindingState.VERIFIED:
                self._check_verifiable(existing)
            text = reason.strip() or f"{target.value} by {user}"
            new = dataclasses.replace(existing, state=target, updated_at=utc_now(), reason=text)
            permissive = target != BindingState.FAULT and target != BindingState.PENDING
            self._audit("fleet.binding_state", user, {"key": key, "serial": existing.serial, "from": current.value,
                                                      "to": target.value, "reason": text}, required=permissive)
            self._commit(new, event="state", user=user, old_state=current)
            return dataclasses.replace(new)

    # ------------------------------------------------------------------ acquisition

    def open(self, station: str, role: str) -> CameraHandle:
        binding = self._require_binding(station, role)
        return self._open_serial(binding.serial, binding.key)

    def grab(self, station: str, role: str, timeout_ms: int = 1000) -> Frame:
        """Grab from a bound role. Raises only ServiceError("not-bound"); every other problem is a failed frame."""
        binding = self._require_binding(station, role)
        serial = binding.serial
        try:
            handle = self._open_serial(serial, binding.key)
        except ServiceError as exc:
            frame = failed_frame(serial, FrameStatus.TIMEOUT, exc.message, code=exc.code, action=exc.action,
                                 binding=binding.key)
            self._remember(binding.key, frame)
            return frame
        with self._serial_lock(serial):
            try:
                # a camera that needs longer than the program's time (an In-Sight triggers and sends its picture, a
                # watch folder waits for the device to write the file) gets its own budget (2026-11-25)
                frame = handle.grab(max(int(timeout_ms), _min_grab_ms(handle)))
            except Exception as exc:  # noqa: BLE001 - fail closed, never let a driver crash the trigger path
                self._drop_handle(serial, handle)
                status = FrameStatus.TIMEOUT if isinstance(exc, TimeoutError) else FrameStatus.INCOMPLETE
                frame = failed_frame(serial, status, f"{type(exc).__name__}: {exc}", code="grab-failed",
                                     action="The camera will be reopened on the next trigger; check cable and power "
                                            "if this repeats.", binding=binding.key)
        self._note_size(serial, frame)
        if frame.camera_serial != serial:
            frame = failed_frame(serial, FrameStatus.CONFIG_MISMATCH,
                                 f"frame came from {frame.camera_serial}, binding expects {serial}",
                                 code="identity-mismatch", binding=binding.key)
        self._remember(binding.key, frame)
        return frame

    def grab_budget_ms(self, station: str, role: str, timeout_ms: int) -> int:
        """The grab time a role really gets: the caller's timeout, or more when its open camera declares
        min_grab_timeout_ms. The station sizes its hang guard with it."""
        try:
            binding = self._require_binding(station, role)
        except ServiceError:
            return int(timeout_ms)
        with self._lock:
            handle = self._handles.get(binding.serial)
        return max(int(timeout_ms), _min_grab_ms(handle)) if handle is not None else int(timeout_ms)

    def last_frame(self, station: str, role: str) -> Frame | None:
        with self._lock:
            rec = self._last_frames.get(f"{station}/{role}")
            return rec.frame if rec else None

    @contextlib.contextmanager
    def borrow(self, serial: str, *, timeout_s: float | None = 5.0) -> Iterator[CameraHandle]:
        """The open handle of any known camera (opened now if needed) with its per-camera lock held, for a short
        exclusive call sequence by a tool (the PTZ service: write pan/tilt, read controls, grab). Keep the block short:
        station grabs on this camera wait for it. A driver exception inside the block drops the handle (it is
        reopened next time), like grab(). ServiceError("camera-busy") when the lock is not free within timeout_s.
        Additive helper (lane PTZ, 2026-11-25)."""
        lock = self._serial_lock(serial)
        if not lock.acquire(timeout=-1 if timeout_s is None else max(0.0, float(timeout_s))):
            raise ServiceError("camera-busy", f"Camera {serial} is busy (the station or another tool is using it).",
                               "Wait a moment and try again.")
        try:
            handle = self._open_serial(serial, serial)
            try:
                yield handle
            except ServiceError:
                raise
            except Exception:
                self._drop_handle(serial, handle)
                raise
        finally:
            lock.release()

    def snapshot(self, serial: str) -> Frame:
        """Preview of any known camera (bound or not); raises ServiceError when no image can be produced."""
        with self._lock:
            identity = self._require_record(serial).identity
            cached = self._handles.get(serial)
            bound = any(b.serial == serial for b in self._state.bindings.values())
        lock = self._serial_lock(serial)
        if bound and (cached is None or getattr(cached, "closed", False)):
            # a bound camera stays open after its test picture: the stream is warm for the first trigger (real
            # webcam 2026-11-25: the first trigger after "Use for this station" waited 2.75 s for a starting stream)
            cached = self._open_serial(serial, serial)
        if cached is not None and not getattr(cached, "closed", False):
            with lock:
                try:
                    frame = cached.grab(self.SNAPSHOT_TIMEOUT_MS)
                except Exception as exc:  # noqa: BLE001
                    self._drop_handle(serial, cached)
                    raise ServiceError("snapshot-failed", f"Camera {serial}: {type(exc).__name__}: {exc}",
                                       "Retry; the camera is reopened automatically.") from exc
        elif (key := self._bound_key(serial)) is not None:
            # A bound camera stays open after a picture: the station needs it for its triggers, and a camera left
            # free is taken by other programs on this PC (2026-11-25: the original app took the PTZ camera back
            # two minutes after the station had opened it for one picture).
            handle = self._open_serial(serial, key)
            with lock:
                try:
                    frame = handle.grab(self.SNAPSHOT_TIMEOUT_MS)
                except Exception as exc:  # noqa: BLE001
                    self._drop_handle(serial, handle)
                    raise ServiceError("snapshot-failed", f"Camera {serial}: {type(exc).__name__}: {exc}",
                                       "Retry; the camera is reopened automatically.") from exc
        else:
            with lock:
                try:
                    handle = self._registry.open(identity)
                except Exception as exc:  # noqa: BLE001
                    raise self._open_error(identity, None, exc) from exc
                try:
                    frame = handle.grab(self.SNAPSHOT_TIMEOUT_MS)
                except Exception as exc:  # noqa: BLE001
                    raise ServiceError("snapshot-failed", f"Camera {serial}: {type(exc).__name__}: {exc}",
                                       "Check that the camera is free-running or software-triggered.") from exc
                finally:
                    _close_quietly(handle)
        self._note_size(serial, frame)
        if frame.image.size == 0:
            # the driver knows why (waiting for a hardware trigger, packet loss, firewall...): say that
            action = str(frame.meta.get("action") or "Check trigger mode (free-run or software trigger), cable and "
                         "lighting.")
            raise ServiceError("snapshot-failed", f"No image from {serial}: {frame.meta.get('error', frame.status.name)}",
                               action)
        return frame

    # ------------------------------------------------------------------ remove a camera from the list
    def forget(self, serial: str, user: str) -> bool:
        """Remove an unbound camera from the list (an old, replaced or test camera). A camera that is still connected
        reappears at the next discovery. Bound cameras are refused: replace or unbind them first."""
        with self._lock:
            if serial not in self._state.cameras:
                return False
            bound = sorted(b.key for b in self._state.bindings.values() if b.serial == serial)
            if bound:
                raise ServiceError("camera-bound", f"Camera {serial} is bound to {', '.join(bound)}.",
                                   "Bind another camera to that role (Replace camera) or unbind it first.")
        self._release_if_unbound(serial)
        with self._lock:
            self._state.cameras.pop(serial, None)
            present = getattr(self, "_present", None)
            if isinstance(present, set):
                present.discard(serial)
            self._save()
        self._audit("fleet.forget", user, {"serial": serial}, required=False)
        return True

    # ------------------------------------------------------------------ live view and manual settings
    PREVIEW_WAIT_MS = 3000

    def preview(self, serial: str) -> Frame:
        """Newest frame for the live view. Streaming cameras (USB, network) stay open, shared with triggers, and
        answer without waiting for a new frame; other drivers fall back to a snapshot."""
        with self._lock:
            self._require_record(serial)
        handle = self._open_serial(serial, serial)
        latest = getattr(handle, "latest", None)
        if not callable(latest):
            return self.snapshot(serial)
        frame = latest(self.PREVIEW_WAIT_MS)
        meta = (getattr(frame, "meta", None) or {}) if frame is not None else {}
        if frame is not None and frame.image.size == 0 and meta.get("error"):
            # the driver's own reason (e.g. GigE packets lost, with its advice), not a generic one (lane CAM2)
            raise ServiceError("preview-failed", f"Camera {serial}: {meta['error']}",
                               str(meta.get("action") or "Wait a few seconds; if it stays black, check the cable."))
        if frame is None or frame.image.size == 0:
            raise ServiceError("preview-failed", f"Camera {serial} has not delivered an image yet.",
                               "Wait a few seconds; if it stays black, check the cable or the other program.")
        return frame

    def controls(self, serial: str) -> dict[str, Any]:
        """Current format, modes and adjustable controls (with ranges and auto flags) of an opened camera."""
        with self._lock:
            record = self._require_record(serial)
        handle = self._open_serial(serial, serial)
        fn = getattr(handle, "controls", None)
        info = dict(fn()) if callable(fn) else {"controls": {}, "note": "This driver has no adjustable controls."}
        with self._lock:
            preferred = self._state.modes.get(serial)
        info.update(serial=serial, model=record.identity.model if record.identity else None,
                    driver_id=record.identity.driver_id if record.identity else None,
                    preferred_mode=dict(preferred) if preferred else None,
                    mode_choice="manual" if preferred else "auto",
                    mode_selectable=callable(getattr(self._registry.driver(record.identity.driver_id), "set_preferred_mode",
                                                     None)) if record.identity else False)
        return info

    def set_controls(self, serial: str, features: dict[str, Any], user: str) -> AppliedSettings:
        """Write settings now (live tuning). Programs keep their own copy; see apply_profile for the run path."""
        handle = self._open_serial(serial, serial)
        with self._serial_lock(serial):
            try:
                applied = handle.apply_profile(CameraProfile(role="live", imaging_class="manual",
                                                             features=dict(features)))
            except Exception as exc:  # noqa: BLE001
                self._drop_handle(serial, handle)
                raise ServiceError("apply-failed", f"Camera {serial}: settings could not be written: {exc}",
                                   "Retry; the camera is reopened automatically.") from exc
        self._audit("fleet.set_controls", user, {
            "serial": serial, "requested": _jsonable(applied.requested), "read_back": _jsonable(applied.read_back),
            "mismatches": {k: [_jsonable(a), _jsonable(b)] for k, (a, b) in applied.mismatches.items()}},
            required=False)
        return applied

    def release(self, serial: str) -> bool:
        """Close a camera opened only for the live view; bound cameras stay open for triggers."""
        with self._lock:
            if any(b.serial == serial for b in self._state.bindings.values()):
                return False
        self._release_if_unbound(serial)
        return True

    def add_network_camera(self, url: str, name: str, fps: float, user: str) -> dict[str, Any]:
        driver = self._registry.driver("netcam")
        if driver is None or not hasattr(driver, "add"):
            raise ServiceError("netcam-unavailable", "The network camera driver is not available.", "Check the log.")
        try:
            entry = driver.add(url, name, fps)
        except ValueError as exc:
            raise ServiceError("bad-url", str(exc), "Example: http://192.168.1.50/snapshot.jpg") from exc
        found = self._registry.discover_driver("netcam")
        self._seen(found, full=False)
        self._audit("fleet.netcam_added", user, {"serial": entry["serial"], "url": entry["url"],
                                                 "name": entry["name"]}, required=False)
        hit = next((c for c in found if c.identity.serial == entry["serial"]), None)
        entry["reachable"] = bool(hit and hit.reachable)
        entry["details"] = _jsonable(hit.details) if hit else {}
        return entry

    def remove_network_camera(self, serial: str, user: str) -> bool:
        driver = self._registry.driver("netcam")
        with self._lock:
            if any(b.serial == serial for b in self._state.bindings.values()):
                raise ServiceError("camera-bound", f"Camera {serial} is bound to a station role.",
                                   "Unbind it (or replace it) before removing it.")
        self._release_if_unbound(serial)
        ok = bool(driver is not None and hasattr(driver, "remove") and driver.remove(serial))
        if ok:
            self._audit("fleet.netcam_removed", user, {"serial": serial}, required=False)
            self.forget(serial, user)
        return ok

    def apply_profile(self, station: str, role: str, profile: CameraProfile) -> AppliedSettings:
        binding = self._require_binding(station, role)
        handle = self._open_serial(binding.serial, binding.key)
        with self._serial_lock(binding.serial):
            try:
                applied = handle.apply_profile(profile)
            except Exception as exc:  # noqa: BLE001 - a half-applied camera must be reopened and re-applied
                self._drop_handle(binding.serial, handle)
                raise ServiceError("apply-failed", f"{binding.key}: profile could not be applied: {exc}",
                                   "Check feature names and values against the camera; the role is not ready "
                                   "until a profile applies cleanly.") from exc
        summary = {"at": utc_now(), "key": binding.key, "role": profile.role, "imaging_class": profile.imaging_class,
                   "profile_sha256": profile.settings_sha256(), "settings_sha256": applied.settings_sha256,
                   "ok": applied.ok,
                   "mismatches": {k: [_jsonable(a), _jsonable(b)] for k, (a, b) in applied.mismatches.items()},
                   "unsupported": list((applied.read_back or {}).get("_unsupported") or [])}
        with self._lock:
            record = self._state.cameras.get(binding.serial)
            if record is not None:
                record.last_profile = summary
            # QA4-B M2: one audit row per change of state, not per write (a camera that cannot take a program's
            # settings was written every 5 s: ~1400 identical rows an hour drowned the real audit events)
            sig = (summary["profile_sha256"], summary["settings_sha256"], summary["ok"],
                   repr(sorted(summary["mismatches"].items())), self.camera_epoch(binding.serial))
            audited = self.__dict__.setdefault("_profile_audited", {})
            if audited.get((binding.serial, profile.imaging_class)) != sig:
                audited[(binding.serial, profile.imaging_class)] = sig
                self._audit("fleet.apply_profile", "system", summary, required=False)
            self._save()
        return applied

    # ------------------------------------------------------------------ the station owns the image (lane PIN)
    def camera_epoch(self, serial: str) -> tuple[int, int] | None:
        """(opens of this camera by the fleet, reopens inside its driver) - changes whenever the camera was reopened
        (keeper, reconnect, replacement): the station then writes its profile in full before the next inspection.
        None when the camera is not open."""
        with self._lock:
            handle = self._handles.get(serial)
            gen = int(self.__dict__.get("_open_gen", {}).get(serial, 0))
        if handle is None or getattr(handle, "closed", False):
            return None
        rc = getattr(handle, "reconnects", None)
        if not isinstance(rc, int):
            rc = getattr(handle, "_reconnects", 0)
        return gen, int(rc) if isinstance(rc, int) else 0

    def imaging_readback(self, serial: str, *, open: bool = False) -> dict[str, Any] | None:
        """The open camera's controls, cheaply (USB: one read on the reused DirectShow device), for the station's check
        before every inspection: {"features", "controls"}. None when the camera is not open or its driver has no cheap
        read-back (GenICam cameras: the station holds control of them, nobody else can write; they are written in
        full after every reopen)."""
        with self._lock:
            handle = self._handles.get(serial)
            known = serial in self._state.cameras
        if open and known and (handle is None or getattr(handle, "closed", False)):
            try:                    # before a full write the station looks at the camera as it found it
                handle = self._open_serial(serial, serial)
            except Exception:  # noqa: BLE001 - not open: nothing to compare; the write reports the camera
                return None
        fn = getattr(handle, "imaging_readback", None) if handle is not None else None
        if not callable(fn) or getattr(handle, "closed", False):
            return None
        try:
            got = fn()
        except Exception:  # noqa: BLE001 - cannot tell: nothing is judged changed
            log.debug("camera %s: imaging read-back failed", serial, exc_info=True)
            return None
        return dict(got) if isinstance(got, dict) else None

    def restore_imaging(self, station: str, role: str, features: dict[str, Any]) -> AppliedSettings | None:
        """Write back imaging settings someone else changed, keeping the profile the camera last got from the station
        (and so the settings hash on its frames). None when the driver cannot do that: the station then writes the
        role's whole profile again. ServiceError when the write fails (the handle is reopened next time)."""
        binding = self._require_binding(station, role)
        with self._lock:
            handle = self._handles.get(binding.serial)
        fn = getattr(handle, "restore_controls", None) if handle is not None else None
        if not callable(fn) or getattr(handle, "closed", False):
            return None
        with self._serial_lock(binding.serial):
            try:
                applied = fn(dict(features))
            except Exception as exc:  # noqa: BLE001
                self._drop_handle(binding.serial, handle)
                raise ServiceError("apply-failed", f"{binding.key}: camera settings could not be written back: {exc}",
                                   "The camera is reopened and its settings are written again on the next trigger.")                     from exc
        return applied

    def settle_imaging(self, station: str, role: str, budget_s: float | None = None) -> dict[str, Any] | None:
        """Lane PIN2: after a write that changed a picture setting of the role's camera, wait until its frames are made
        with it (the handle's settle_imaging: frames newer than the write + exposure + 2 frame periods, level steady
        and moved as the new exposure moves it, bounded). None when nothing changed since the last settled picture or
        the driver needs no wait: GigE Vision / GenTL / pylon handles write with acquisition stopped and grab with a
        software trigger, so every picture is exposed after the write. Never holds the camera's lock (it only waits
        for frames)."""
        binding = self._require_binding(station, role)
        with self._lock:
            handle = self._handles.get(binding.serial)
        fn = getattr(handle, "settle_imaging", None) if handle is not None else None
        if not callable(fn) or getattr(handle, "closed", False):
            return None
        got = fn() if budget_s is None else fn(float(budget_s))
        return dict(got) if isinstance(got, dict) else None

    def resettle_imaging(self, station: str, role: str, budget_s: float | None = None) -> dict[str, Any] | None:
        """Lane PIN3: settle_imaging gave up - write the station's values again (and, when the camera already had them,
        make it show its previous values and these once more) and wait again, once, before the station gives up on the
        picture (the handle's resettle_imaging). The writes hold the camera's lock; the waits do not. None for handles
        without it (no wait was needed in the first place) or when nothing is waiting."""
        binding = self._require_binding(station, role)
        with self._lock:
            handle = self._handles.get(binding.serial)
        fn = getattr(handle, "resettle_imaging", None) if handle is not None else None
        if not callable(fn) or getattr(handle, "closed", False):
            return None

        def guard() -> Any:
            return self._serial_lock(binding.serial)
        try:
            got = fn(guard=guard) if budget_s is None else fn(float(budget_s), guard=guard)
        except Exception:  # noqa: BLE001 - the first settle's reason stands
            log.warning("camera %s: settings written again but not settled", binding.serial, exc_info=True)
            return None
        return dict(got) if isinstance(got, dict) else None

    def close_all(self) -> None:
        with self._lock:
            handles = list(self._handles.items())
            self._handles.clear()
        for serial, handle in handles:
            with self._serial_lock(serial):
                _close_quietly(handle)

    # ------------------------------------------------------------------ camera keeper
    # The station keeps every bound camera open (clcvision.fleet.keeper calls hold_bound() every 2 s, and once at
    # start): a camera left closed between triggers is taken by other programs on this PC, and a camera that drops
    # out comes back by itself. Never interrupts an inspection: opening waits for the camera's own lock.
    KEEP_RETRY_S = 2.0
    KEEP_RETRY_MAX_S = 15.0

    def _bound_key(self, serial: str) -> str | None:
        with self._lock:
            return next((b.key for _, b in sorted(self._state.bindings.items()) if b.serial == serial), None)

    def _hold_state(self) -> dict[str, dict[str, Any]]:
        hold = self.__dict__.get("_hold")
        if hold is None:
            hold = self.__dict__["_hold"] = {}
        return hold

    def hold_bound(self) -> dict[str, dict[str, Any]]:
        """Open every bound camera that is not open; a camera that cannot be opened (unplugged, held by another
        program) is tried again after 2 s, then up to every 15 s. Returns camera_hold_status()."""
        with self._lock:
            wanted: dict[str, str] = {}
            for _, b in sorted(self._state.bindings.items()):
                wanted.setdefault(b.serial, b.key)
            cached = {s: self._handles.get(s) for s in wanted}
        hold = self._hold_state()
        for serial, key in wanted.items():
            st = hold.get(serial)
            if st is None:
                st = hold[serial] = {"state": "new", "key": key, "since": time.time(), "error": None, "message": None,
                                     "action": None, "attempts": 0, "next_at": 0.0, "delay": self.KEEP_RETRY_S}
            st["key"] = key
            handle = cached.get(serial)
            if handle is not None and not getattr(handle, "closed", False):
                if st["state"] != "open":
                    st.update(state="open", since=time.time(), error=None, message=None, action=None, attempts=0,
                              next_at=0.0, delay=self.KEEP_RETRY_S)
                continue
            job = self.ptz_job(serial)
            if job:
                # a PTZ job holds the camera (it opens it through borrow() when it needs it): reopening it here
                # in the middle of the job is how lane PTZ2 saw the program's view written back mid-calibration
                if st["state"] != "lent":
                    st.update(state="lent", since=time.time(), error=None, action=None,
                              message=f"in use by a PTZ job ({job})")
                continue
            if time.monotonic() < st["next_at"]:
                continue
            was_failing = st["state"] == "failing"
            try:
                self._open_serial(serial, key)
            except Exception as exc:  # noqa: BLE001 - the keeper never stops; the reason is kept for the pages
                if not was_failing:
                    st["since"] = time.time()
                    log.warning("camera keeper: %s (%s) is not open: %s", serial, key, exc)
                st.update(state="failing", error=getattr(exc, "code", None) or type(exc).__name__,
                          message=getattr(exc, "message", None) or str(exc), action=getattr(exc, "action", None),
                          attempts=st["attempts"] + 1, next_at=time.monotonic() + st["delay"],
                          delay=min(self.KEEP_RETRY_MAX_S, st["delay"] * 2))
            else:
                if was_failing:
                    down_s = round(time.time() - st["since"], 1)
                    log.warning("camera keeper: %s (%s) is open again after %d tries (%.1f s)", serial, key,
                                st["attempts"], down_s)
                    self._audit("fleet.camera_reopened", "system", {"serial": serial, "key": key,
                                                                    "attempts": st["attempts"], "down_s": down_s},
                                required=False)
                st.update(state="open", since=time.time(), error=None, message=None, action=None, attempts=0,
                          next_at=0.0, delay=self.KEEP_RETRY_S)
        for serial in [s for s in hold if s not in wanted]:
            hold.pop(serial, None)
        from .reconnect import observe       # "camera lost" / "camera back" + downtime (lane OPS)
        observe(self, hold)
        return self.camera_hold_status()

    def set_ptz_job_probe(self, probe: Any) -> None:
        """serial -> description of the PTZ job holding that camera, or None (replaces the built-in lookup)."""
        self.__dict__["_ptz_job_probe"] = probe

    def ptz_job(self, serial: str) -> str | None:
        """'<kind> <job id>' of the PTZ job (calibration, panorama, focus map ...) that holds this camera now - it
        moves it, or it is the picture camera or the moving camera of a split link - else None. Looked up in the
        PTZ service of the app that owns this fleet (lane RUNTIME2, 2026-11-25): while a job holds a camera the
        keeper does not reopen it and the station neither writes camera settings to it nor triggers on it."""
        probe = self.__dict__.get("_ptz_job_probe")
        try:
            if probe is not None:
                got = probe(serial)
                return str(got) if got else None
            from ..ptz import service as ptz_service
            from ..ptz import split
            for svc in list(getattr(ptz_service, "_SERVICES", {}).values()):
                if getattr(getattr(svc, "ctx", None), "fleet", None) is not self:
                    continue
                for held in list(getattr(svc, "_jobs", {})):
                    j = svc.active_job(held)
                    if j is None:
                        continue
                    if held == serial or split.control_serial(svc.folder, held) == serial:
                        return f"{j[1]} {j[0]}"
        except Exception:  # noqa: BLE001 - a hint only: never stops the keeper or a trigger
            log.debug("PTZ job lookup failed for %s", serial, exc_info=True)
        return None

    def camera_hold_status(self) -> dict[str, dict[str, Any]]:
        """Per bound camera: state (new / open / failing / lent), key, since (epoch s), error, message, action,
        attempts. lent: a PTZ job holds the camera; the keeper leaves it alone until the job ends."""
        return {s: {k: v for k, v in st.items() if k not in ("next_at", "delay")}
                for s, st in list(self._hold_state().items())}

    # ------------------------------------------------------------------ plug and play
    WATCH_DRIVERS: tuple[str, ...] = ("uvc",)
    WATCH_INTERVAL_S = 2.0

    def watch(self, station: str, *, force: bool = False) -> dict[str, Any]:
        """Plug-in check for the Cameras page (polled every few seconds): a cheap device list (names and USB paths
        only, no stream); a full discovery of that driver runs only when the list changed. Returns plug_status()."""
        self._watch_once(force=force)
        return self.plug_status(station)

    def _watch_once(self, *, force: bool = False) -> bool:
        if not self._watch_lock.acquire(blocking=False):
            return False                         # another page is checking right now: its answer is good enough
        try:
            now = time.monotonic()
            if not force and now - self._watch_at < self.WATCH_INTERVAL_S:
                return False
            self._watch_at = now
            for driver_id in self.WATCH_DRIVERS:
                driver = self._registry.driver(driver_id)
                if driver is None:
                    continue
                sig_fn = getattr(driver, "signature", None)
                try:
                    sig = sig_fn() if callable(sig_fn) else None
                except Exception:  # noqa: BLE001 - unknown: run the discovery
                    sig = None
                if sig is not None and driver_id in self._watched and self._watch_sig.get(driver_id) == sig:
                    continue
                found = self._registry.discover_driver(driver_id)
                report = next((r for r in self._registry.reports() if r.driver_id == driver_id), None)
                if report is not None and not report.ok:
                    continue                     # a failed look must not mark every camera missing
                if not found and sig:
                    continue                     # devices listed but not described (probe busy): look again later
                self._seen_driver(driver_id, found)
                if sig is not None:
                    self._watch_sig[driver_id] = sig
            return True
        finally:
            self._watch_lock.release()

    def _seen_driver(self, driver_id: str, infos: list[CameraInfo]) -> bool:
        """Presence of one driver's cameras from its latest discovery (unplugged ones become missing).

        A camera that is open here and delivering frames is never marked missing by a look (it is plainly there; a
        real unplug stops its frames first, and the reconnect watch and the next look then see it). A look that lists
        none of the driver's cameras while one of them is open and streaming is a failed look: nothing changes, it is
        logged and noted. Returns False for a failed look."""
        found = {i.identity.serial for i in infos}
        with self._lock:
            before = {s for s in self._present
                      if (r := self._state.cameras.get(s)) is not None and r.identity.driver_id == driver_id}
            open_here = [s for s, r in self._state.cameras.items()
                         if r.identity.driver_id == driver_id and s in self.__dict__.get("_handles", {})]
        streaming = [s for s in open_here if self._delivering(s)]
        if not found and streaming:
            self._failed_look(driver_id, "it listed no camera while " + ", ".join(streaming)
                              + " is open and delivering frames")
            return False
        kept = {s for s in before - found if s in streaming}
        with self._lock:
            first = driver_id not in self._watched
            self._watched.add(driver_id)
            self._present -= (before - found) - kept
        for serial in sorted(kept):
            log.warning("camera %s was not in the %s look but is open and delivering frames: kept as connected",
                        serial, driver_id)
        if kept:
            self._note_look(driver_id, "The last look did not list " + ", ".join(sorted(kept)) + ", which is open and "
                            "delivering pictures: kept as connected.", failed=False, kept=sorted(kept))
        else:
            self._clear_look(driver_id)
        self._seen(infos, full=False)
        with self._lock:
            if not first:                        # appeared after the first look: plugged in while the station ran
                for serial in found - before:
                    self._arrived[serial] = time.time()
            for serial in before - found:
                self._arrived.pop(serial, None)
        for serial in (before - found) - kept:
            log.warning("camera %s is no longer connected", serial)
        for serial in (found - before) if not first else ():
            log.warning("camera %s was plugged in", serial)
        return True

    def _presence(self, serial: str, identity: CameraIdentity | None) -> bool | None:
        """True / False when a discovery or the plug-in watch has looked for this camera's driver, else None. A camera
        open here and delivering frames is present whatever an older look said."""
        if self._delivering(serial):
            return True
        if self._discovered or (identity is not None and identity.driver_id in self._watched):
            return serial in self._present
        return None

    def plug_status(self, station: str) -> dict[str, Any]:
        """New cameras to offer for this station and the presence of every camera bound to it."""
        with self._lock:
            bound = {b.serial for b in self._state.bindings.values()}
            ignored = set(self._state.ignored)
            new: list[dict[str, Any]] = []
            for serial in sorted(self._present):
                record = self._state.cameras.get(serial)
                if record is None or serial in bound or serial in ignored:
                    continue
                ident = record.identity
                if ident.driver_id in VIRTUAL_DRIVERS:
                    continue
                arrived = self._arrived.get(serial)
                if record.details.get("builtin") and not arrived:
                    continue                     # the laptop's own webcam is not "a new camera"
                if usbbusy.is_local_relay(ident.driver_id, record.details):
                    continue                     # a relay of a camera on this PC is not a new camera (lane FIX)
                if serial in self._held:
                    continue                     # another program holds it: Use for this station would fail
                new.append(_new_camera_view(record, arrived))
            new.sort(key=lambda c: (c["arrived_at"] is None, -(c["arrived_at"] or 0.0), c["serial"]))
            roles = []
            for _, b in sorted(self._state.bindings.items()):
                if b.station != station:
                    continue
                record = self._state.cameras.get(b.serial)
                ident = record.identity if record else None
                present = self._presence(b.serial, ident)
                roles.append({"role": b.role, "serial": b.serial, "state": b.state.value,
                              "model": ident.model if ident else None, "vendor": ident.vendor if ident else None,
                              "driver_id": ident.driver_id if ident else None, "present": present,
                              "missing": present is False, "open": b.serial in self._handles,
                              **(_missing_help(ident, b.role, bool(new)) if present is False else {})})
                held = self._held.get(b.serial)
                if held is not None and present is not False and b.serial not in self._handles:
                    roles[-1].update(busy=True, message=held["message"], action=held["action"])
        return {"station": station, "new_cameras": new, "roles": roles, "watching": sorted(self._watched),
                "checked_at": utc_now()}

    def use_for_station(self, station: str, role: str, serial: str, user: str) -> Binding:
        """"Use for this station": bind the role to this camera, or move the role to it through the audited
        replacement path when the role is bound already. Either way the binding starts PENDING (production refused
        until it is qualified again)."""
        current = self.binding(station, role)
        if current is not None and current.serial == serial:
            return current
        new = (self.accept_replacement(station, role, serial, user) if current is not None
               else self.bind(station, role, serial, user))
        with self._lock:
            self._arrived.pop(serial, None)
        return new

    def move_camera(self, station: str, role: str, serial: str, user: str) -> Binding:
        """Move a camera from the role it has on this station to another role ("Move it from aux to main" on the
        Cameras page): the old role is unbound (audited), then the camera takes the new role through the same path as
        Use for this station (bind, or the audited replacement of the camera the role had). Starts PENDING."""
        station, role = _check_name("station", station), _check_name("role", role)
        with self._lock:
            here = [b for b in self._state.bindings.values() if b.serial == serial and b.station == station]
            elsewhere = [b.key for b in self._state.bindings.values() if b.serial == serial and b.station != station]
        if elsewhere:
            raise ServiceError("camera-in-use", f"Camera {serial} is bound to {', '.join(sorted(elsewhere))}.",
                               "Unbind it on that station first.")
        old = next((b for b in here if b.role != role), None)
        if old is None:
            return self.use_for_station(station, role, serial, user)
        self._audit("fleet.move_camera", user, {"serial": serial, "from": old.key, "to": f"{station}/{role}"},
                    required=True)
        moving = self.__dict__.setdefault("_moving", set())
        with self._lock:
            moving.add(serial)
        try:
            self.unbind(station, old.role, user, reason=f"moved to role {role} by {user}")
            return self.use_for_station(station, role, serial, user)
        finally:
            with self._lock:
                moving.discard(serial)
            self._release_if_unbound(serial)       # the new role refused it: nothing holds it open any more

    # ------------------------------------------------------------------ warm stream, held cameras, picture size
    WARM_GRAB_MS = 4000
    WARM_DRIVERS: tuple[str, ...] = ("uvc", "netcam")      # streaming cameras whose stream needs time to start

    def warm_up(self, serial: str, *, busy: Any = None) -> threading.Thread | None:
        """Open a bound camera and take one picture in the background, so the first trigger does not wait for a
        starting stream (real webcam 2026-11-25: 2.75 s, TIMEOUT). Never during an inspection: skipped when busy()
        says the station is inspecting, and when the camera's lock is taken (a grab is running = already warm)."""
        with self._lock:
            record = self._state.cameras.get(serial)
            driver_id = record.identity.driver_id if record is not None else None
        if driver_id not in self.WARM_DRIVERS:
            return None          # triggered sources (In-Sight runs its job, a watch folder waits for a file): never

        def run() -> None:
            if callable(busy) and busy():
                return
            lock = self._serial_lock(serial)
            if not lock.acquire(blocking=False):
                return
            try:
                if callable(busy) and busy():
                    return
                handle = self._open_serial(serial, serial)
                try:
                    frame = handle.grab(self.WARM_GRAB_MS)
                except Exception:  # noqa: BLE001 - reopened on the next use, like grab()
                    self._drop_handle(serial, handle)
                    raise
                self._note_size(serial, frame)
            except ServiceError as exc:
                log.info("camera %s not warmed up: %s", serial, exc.message)
            except Exception as exc:  # noqa: BLE001 - only a convenience
                log.info("camera %s not warmed up: %s", serial, exc)
            finally:
                lock.release()
        t = threading.Thread(target=run, name=f"clcv-warm-{serial}", daemon=True)
        t.start()
        return t

    HELD_RECHECK_S = 5.0

    def recheck_held(self, station: str, roles: list[str] | None = None, *, busy: Any = None) -> None:
        """Readiness check (runtime/station.py), never during an inspection: a bound USB camera that this station has
        not open is opened in the background - at most every HELD_RECHECK_S per camera - so a camera another program
        holds is reported before the first trigger (live station 2026-11-25: READY, then every grab failed), and the
        report clears by itself once the open succeeds (the camera then stays open: a warm stream)."""
        if callable(busy) and busy():
            return
        now = time.monotonic()
        todo: list[str] = []
        with self._lock:
            checks = self.__dict__.setdefault("_held_checks", {})
            for b in self._state.bindings.values():
                if b.station != station or (roles is not None and b.role not in roles):
                    continue
                rec = self._state.cameras.get(b.serial)
                if rec is None or rec.identity.driver_id != "uvc" or b.serial in self._handles:
                    continue
                if self._presence(b.serial, rec.identity) is False:
                    continue
                last = checks.get(b.serial)
                if last is not None and (last == "running" or now - last < self.HELD_RECHECK_S):
                    continue
                checks[b.serial] = "running"
                todo.append(b.serial)

        def run(serial: str) -> None:
            lock = self._serial_lock(serial)
            try:
                if (callable(busy) and busy()) or not lock.acquire(blocking=False):
                    return
                try:
                    self._open_serial(serial, serial)
                except ServiceError as exc:
                    log.info("camera %s: %s", serial, exc.message)
                except Exception as exc:  # noqa: BLE001 - only a readiness hint
                    log.info("camera %s: open check failed: %s", serial, exc)
                finally:
                    lock.release()
            finally:
                with self._lock:
                    self.__dict__.setdefault("_held_checks", {})[serial] = time.monotonic()

        for serial in todo:
            threading.Thread(target=run, args=(serial,), name=f"clcv-held-{serial}", daemon=True).start()

    def held(self, serial: str) -> dict[str, Any] | None:
        with self._lock:
            h = self._held.get(serial)
            return dict(h) if h else None

    def _mark_held(self, serial: str, message: str, action: str, *, source: str) -> None:
        with self._lock:
            self._held[serial] = {"message": message, "action": action, "source": source, "at": utc_now()}

    def _note_size(self, serial: str, frame: Frame) -> None:
        img = getattr(frame, "image", None)
        if not isinstance(img, np.ndarray) or img.size == 0 or img.ndim < 2:
            return
        size = f"{img.shape[1]}x{img.shape[0]}"
        state = getattr(self, "_state", None)
        if state is None:
            return                                   # a bare fleet (tests) keeps no records
        self._mark_seen(serial)                      # a picture came: connected and reachable (lane CAMFIX)
        with self._lock:
            record = state.cameras.get(serial)
            if record is not None and record.last_size != size:
                record.last_size = size
                self._save()

    def ignore_camera(self, serial: str, user: str) -> bool:
        """"Not this camera": never offer it as a new camera again (it stays in the camera list)."""
        with self._lock:
            self._require_record(serial)
            if serial in self._state.ignored:
                return False
            self._state.ignored.append(serial)
            self._arrived.pop(serial, None)
            self._save()
        self._audit("fleet.ignore_camera", user, {"serial": serial}, required=False)
        return True

    def set_mode(self, serial: str, mode: dict[str, Any] | None, user: str) -> dict[str, Any]:
        """Choose the video mode a camera is opened with (None: back to the best useful mode); remembered in
        fleet.json and switched on the open stream right away. A program's own Width/Height/PixelFormat still win
        while that program runs (its tool positions are in pixels of that size)."""
        from ..acquisition.uvc import choose_mode, mode_features, mode_text
        with self._lock:
            record = self._require_record(serial)
            modes = list(record.details.get("mode_list") or [])
        driver = self._registry.driver(record.identity.driver_id)
        if not callable(getattr(driver, "set_preferred_mode", None)):
            raise ServiceError("mode-not-selectable", f"Camera {serial}: the video mode cannot be chosen here.",
                               "Only USB cameras offer a mode list.")
        chosen: dict[str, Any] | None = None
        if mode:
            want = {"width": int(mode.get("width") or 0), "height": int(mode.get("height") or 0),
                    "pixel_format": str(mode.get("pixel_format") or "")}
            chosen = next((dict(m) for m in modes if int(m.get("width") or 0) == want["width"]
                           and int(m.get("height") or 0) == want["height"]
                           and (not want["pixel_format"] or m.get("pixel_format") == want["pixel_format"])), None)
            if chosen is None:
                raise ServiceError("mode-unknown", f"Camera {serial} does not offer {want['width']}x{want['height']} "
                                   f"{want['pixel_format']}.", "Pick a mode from the list (press Discover first).")
        with self._lock:
            if chosen:
                self._state.modes[serial] = chosen
            else:
                self._state.modes.pop(serial, None)
            self._save()
        self._push_mode(serial, chosen)
        target = chosen or choose_mode(modes)
        self._default_follow_mode(serial, target)
        self._audit("fleet.set_mode", user, {"serial": serial, "mode": chosen, "auto": chosen is None},
                    required=False)
        applied = None
        with self._lock:
            handle = self._handles.get(serial)
        if handle is not None and target:
            with self._serial_lock(serial):
                try:
                    applied = handle.apply_profile(CameraProfile(role="mode", imaging_class="manual",
                                                                 features=mode_features(target)))
                except Exception as exc:  # noqa: BLE001 - reopened in the remembered mode on the next use
                    self._drop_handle(serial, handle)
                    log.warning("camera %s: mode switch failed, camera reopened on next use: %s", serial, exc)
        return {"serial": serial, "mode": chosen, "auto": chosen is None, "target": target,
                "target_text": mode_text(target), "switched": bool(applied is not None and applied.ok)}

    def _push_mode(self, serial: str, mode: dict[str, Any] | None) -> None:
        record = self._state.cameras.get(serial)
        driver_id = record.identity.driver_id if record else ("uvc" if serial.startswith("UVC-") else None)
        driver = self._registry.driver(driver_id) if driver_id else None
        fn = getattr(driver, "set_preferred_mode", None)
        if callable(fn):
            try:
                fn(serial, mode)
            except Exception as exc:  # noqa: BLE001 - the camera opens in its best mode instead
                log.warning("camera %s: preferred mode not passed to the driver: %s", serial, exc)

    # ------------------------------------------------------------------ health

    def health(self, station: str) -> list[HealthSample]:
        now = time.time()
        samples: list[HealthSample] = []
        with self._lock:
            bound = [b for _, b in sorted(self._state.bindings.items()) if b.station == station]
            for b in bound:
                samples.append(self._sample(b, now))
            changed = False
            for b, sample in zip(bound, samples):
                record = self._state.cameras.get(b.serial)
                if record is None:
                    continue
                new = dataclasses.asdict(sample)
                old = record.last_health or {}
                if old.get("warnings") != new["warnings"] or old.get("faults") != new["faults"]:
                    changed = True
                record.last_health = new
            if samples and (changed or now - self._health_saved_at > self.HEALTH_PERSIST_S):
                self._health_saved_at = now
                self._save()
        return samples

    def set_baseline(self, station: str, role: str, user: str) -> HealthBaseline:
        """Freeze the current image of a role as its installation reference (focus and brightness baseline)."""
        binding = self._require_binding(station, role)
        rec = self._last_frames.get(binding.key)
        frame = rec.frame if rec else None
        if frame is None or frame.image.size == 0 or frame.camera_serial != binding.serial:
            frame = self.grab(station, role)
        if frame.image.size == 0:
            raise ServiceError("no-image", f"{binding.key}: no image for the baseline ({frame.meta.get('error')}).",
                               "Fix acquisition first; a baseline must come from a good live image.")
        metrics = image_metrics(frame.image)
        folder = self._data_dir / "fleet" / "baselines"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (_SAFE.sub("_", f"{binding.station}__{binding.role}__{binding.serial}") + ".png")
        ok, png = cv2.imencode(".png", frame.image)
        if not ok:
            raise ServiceError("baseline-failed", f"{binding.key}: could not encode the reference image.")
        path.write_bytes(png.tobytes())
        baseline = HealthBaseline(binding_key=binding.key, reference_image=str(path),
                                  focus_tenengrad=metrics["focus_tenengrad"], tile_mean=metrics["mean"])
        with self._lock:
            self._audit("fleet.baseline", user, {"key": binding.key, "serial": binding.serial,
                                                 **baseline_to_dict(baseline)}, required=True)
            self._state.baselines[binding.key] = baseline
            self._history("baseline", user, binding.key, binding.serial, binding.state, binding.state,
                          f"focus {metrics['focus_tenengrad']:.1f}, mean {metrics['mean']:.1f}")
            self._save()
        return baseline

    def baseline(self, station: str, role: str) -> HealthBaseline | None:
        with self._lock:
            b = self._state.baselines.get(f"{station}/{role}")
            return dataclasses.replace(b) if b else None

    # ------------------------------------------------------------------ internals

    def _seed(self) -> None:
        """First start of a development instance (CLCV_DEV_CAMERAS=1): bind the synthetic test camera.

        A real station starts with no binding: a technician binds a real camera on the Cameras page."""
        driver = self._registry.driver("synthetic")
        if not isinstance(driver, SyntheticDriver):
            return
        identity = driver.identity
        now = utc_now()
        with self._lock:
            self._state.cameras.setdefault(identity.serial, CameraRecord(identity, first_seen=now, last_seen=now,
                                                                         status="weak-identity"))
            station = _check_name("station", getattr(self._settings, "station_id", "station-1"))
            seeded = Binding(station, "main", SIM_SERIAL, BindingState.VERIFIED, now, "synthetic test camera (development)")
            self._audit("fleet.seed", "system", {"key": seeded.key, "serial": SIM_SERIAL}, required=False)
            self._commit(seeded, event="seed", user="system")

    def _seen(self, infos: list[CameraInfo], *, full: bool) -> None:
        now = utc_now()
        with self._lock:
            if full:
                self._present = set()
                self._discovered = True
            for info in infos:
                serial = info.identity.serial
                self._present.add(serial)
                record = self._state.cameras.get(serial)
                if record is None:
                    self._state.cameras[serial] = CameraRecord(info.identity, first_seen=now, last_seen=now,
                                                               status=info.status, details=dict(info.details))
                    continue
                old_fw, new_fw = record.identity.firmware, info.identity.firmware
                record.identity, record.last_seen = info.identity, now
                record.status, record.details = info.status, dict(info.details)
                if old_fw and new_fw and old_fw != new_fw:
                    self._firmware_changed(serial, old_fw, new_fw)
            self._save()

    def _firmware_changed(self, serial: str, old: str, new: str) -> None:
        for key, b in list(self._state.bindings.items()):
            if b.serial == serial and b.state != BindingState.PENDING:
                text = f"firmware changed {old} -> {new}; re-qualify"
                self._audit("fleet.binding_state", "system", {"key": key, "serial": serial, "from": b.state.value,
                                                              "to": BindingState.PENDING.value, "reason": text},
                            required=False)
                self._commit(dataclasses.replace(b, state=BindingState.PENDING, updated_at=utc_now(), reason=text),
                             event="state", user="system", old_state=b.state, save=False)

    def _open_serial(self, serial: str, key: str) -> CameraHandle:
        with self._serial_lock(serial):
            with self._lock:
                cached = self._handles.get(serial)
                identity = self._require_record(serial).identity
            if cached is not None and not getattr(cached, "closed", False):
                return cached
            try:
                handle = self._registry.open(identity)
            except Exception as exc:  # noqa: BLE001 - classified into a ServiceError below
                raise self._open_error(identity, key, exc) from exc
            if handle.identity.serial != serial:
                _close_quietly(handle)
                raise ServiceError("identity-mismatch", f"{key}: driver opened {handle.identity.serial}, expected {serial}.",
                                   "Use Replace camera if the camera was swapped.")
            with self._lock:
                self._handles[serial] = handle
                self._held.pop(serial, None)
                if self.__dict__.get("_present") is not None:
                    self._present.add(serial)     # it opened: connected (lane CAMFIX, QA4 #3)
                gens = self.__dict__.setdefault("_open_gen", {})
                gens[serial] = int(gens.get(serial, 0)) + 1   # lane PIN: a reopened camera's settings are unknown
            try:
                self._default_on_open(serial, handle)   # before any program setting is written (station_defaults.py)
            except Exception:  # noqa: BLE001 - a missing default never blocks the camera
                log.warning("camera %s: station default not taken", serial, exc_info=True)
            return handle

    def _open_error(self, identity: CameraIdentity, key: str | None, exc: Exception) -> ServiceError:
        """Classify an open failure: present-but-busy, missing, or missing with a probable swap."""
        serial = identity.serial
        found = self._registry.discover_driver(identity.driver_id)
        self._seen(found, full=False)
        target = key or serial
        if any(c.identity.serial == serial for c in found):
            with self._lock:
                name = camera_name(self._state.cameras.get(serial), serial)
            if held_by_other_program(identity, exc):
                # one wording on the Run screen, the Cameras page and the status bar (lane FIX item 10)
                err = ServiceError("camera-held", f"{name} is in use by another program on this PC - close that "
                                   "program.", HELD_ACTION)
                self._mark_held(serial, err.message, err.action, source="open")
                return err
            return ServiceError("camera-unavailable", f"{target}: {name} ({serial}) is connected but could not be "
                                f"opened ({type(exc).__name__}: {exc}).",
                                "Close other programs using the camera (pylon Viewer, the old app) and retry.")
        with self._lock:
            bound = {b.serial for b in self._state.bindings.values()}
        # the laptop's own webcam is never offered as the replacement (night 2: the Run and setup pages told the team to
        # "accept" the Integrated Webcam while the station camera was unplugged)
        others = [c for c in found if c.identity.serial not in bound and not _is_builtin_camera(c)]
        if others:
            other = others[0].identity
            return ServiceError("camera-missing", f"{target}: bound camera {serial} was not found; {other.serial} "
                                f"({other.vendor} {other.model}) is connected instead - possible camera swap.",
                                f"Use Replace camera to accept {other.serial}; it starts at PENDING and must be "
                                "re-qualified before production.")
        return ServiceError("camera-missing", f"{target}: bound camera {serial} was not found "
                            f"({type(exc).__name__}: {exc}).", "Plug the camera in (same USB port) and retry. A new "
                            "camera shows on the Cameras page within a few seconds: Use for this station.")

    def _sample(self, b: Binding, now: float) -> HealthSample:
        warnings: list[str] = []
        faults: list[str] = []
        metrics: dict[str, float] = {}
        record = self._state.cameras.get(b.serial)
        if b.state == BindingState.FAULT:
            faults.append(f"binding FAULT: {b.reason}")
        elif b.state != BindingState.VERIFIED:
            warnings.append(f"binding {b.state.value}: not released for production")
        if record is None:
            faults.append(f"camera {b.serial} has never been discovered")
        elif not self._production_allowed(record.identity):
            warnings.append("development camera (USB, network or test images): never passes production")
        if record is not None and record.last_profile and not record.last_profile.get("ok", True):
            names = ", ".join(sorted(record.last_profile.get("mismatches", {})))
            if record.last_profile.get("imaging_class") == DEFAULT_CLASS:
                # the station default is a convenience, not a program requirement: never a fault
                warnings.append("camera settings differ from its station default: " + names)
            else:
                faults.append("camera settings differ from the program profile: " + names)
        last = self._last_frames.get(b.key)
        if last is None:
            warnings.append("no frame grabbed yet")
        else:
            frame = last.frame
            metrics["frame_age_s"] = round(now - last.at, 3)
            metrics["frame_id"] = float(frame.frame_id)
            if frame.image.size == 0 or frame.status not in (FrameStatus.OK, FrameStatus.NON_PRODUCTION):
                faults.append(f"last frame {frame.status.name}: {frame.meta.get('error', 'no image')}")
            else:
                metrics.update(image_metrics(frame.image))
                w, f, derived = evaluate(metrics, self._state.baselines.get(b.key))
                warnings.extend(w)
                faults.extend(f)
                metrics.update(derived)
        return HealthSample(binding_key=b.key, timestamp=utc_now(), metrics=metrics, warnings=warnings, faults=faults)

    def _check_verifiable(self, b: Binding) -> None:
        record = self._require_record(b.serial)
        identity = record.identity
        if identity.driver_id in VIRTUAL_DRIVERS:
            return
        if _is_weak(identity) and not getattr(self._settings, "allow_weak_production", False):
            raise ServiceError("weak-identity", f"Camera {b.serial} has a weak identity (no GenICam serial); "
                               f"{b.key} cannot be VERIFIED for production.",
                               "Use an industrial camera with a GenICam serial number (development benches may set "
                               "allow_weak_production).")

    def _production_allowed(self, identity: CameraIdentity | None) -> bool:
        if identity is None or identity.driver_id in VIRTUAL_DRIVERS or not identity.production_allowed:
            return False
        return not _is_weak(identity) or bool(getattr(self._settings, "allow_weak_production", False))

    def _require_binding(self, station: str, role: str) -> Binding:
        with self._lock:
            b = self._state.bindings.get(f"{station}/{role}")
            if b is None:
                raise ServiceError("not-bound", f"No camera is bound to {station}/{role}.",
                                   "Bind a camera to this role on the Cameras page.")
            return dataclasses.replace(b)

    def _require_record(self, serial: str) -> CameraRecord:
        record = self._state.cameras.get(serial)
        if record is None:
            raise ServiceError("unknown-camera", f"Camera {serial} has not been discovered on this station.",
                               "Run camera discovery first.")
        return record

    def _refuse_if_bound_elsewhere(self, serial: str, key: str) -> None:
        for other_key, b in self._state.bindings.items():
            if b.serial == serial and other_key != key:
                raise ServiceError("camera-in-use", f"Camera {serial} is already bound to {other_key}.",
                                   f"Unbind it from {other_key} first.")

    def _commit(self, new: Binding, *, event: str, user: str, old_serial: str | None = None,
                old_state: BindingState | None = None, save: bool = True) -> None:
        self._state.bindings[new.key] = new
        self._history(event, user, new.key, new.serial, old_state, new.state, new.reason, old_serial=old_serial)
        if save:
            self._save()

    def _history(self, event: str, user: str, key: str, serial: str, old_state: BindingState | None,
                 new_state: BindingState | None, reason: str, old_serial: str | None = None) -> None:
        self._state.history.append({"at": utc_now(), "event": event, "user": user, "key": key, "serial": serial,
                                    "old_serial": old_serial, "from": old_state.value if old_state else None,
                                    "to": new_state.value if new_state else None, "reason": reason})
        del self._state.history[:-FleetStore.HISTORY_LIMIT]

    def _audit(self, event: str, user: str, details: dict[str, Any], *, required: bool) -> None:
        if self._audit_service is None:
            return
        try:
            self._audit_service.log(event, user, details)
        except Exception as exc:  # noqa: BLE001
            if required:
                raise ServiceError("audit-failed", f"The audit trail refused {event}: {exc}",
                                   "Nothing was changed. Fix the audit store and retry.") from exc
            log.error("audit of %s failed (change applied because it is the safer state): %s", event, exc)

    def _save(self) -> None:
        with self._lock:
            self._store.save(self._state)

    def _remember(self, key: str, frame: Frame) -> None:
        with self._lock:
            self._last_frames[key] = _LastFrame(frame, time.time())

    def _serial_lock(self, serial: str) -> threading.RLock:
        with self._lock:
            lock = self._serial_locks.get(serial)
            if lock is None:
                lock = self._serial_locks[serial] = threading.RLock()
            return lock

    def _drop_handle(self, serial: str, handle: CameraHandle) -> None:
        with self._lock:
            if self._handles.get(serial) is handle:
                del self._handles[serial]
        _close_quietly(handle)

    KEEP_WARM_S = 60.0

    def _release_if_unbound(self, serial: str, *, grace: float = 0.0) -> None:
        if grace > 0:
            # switched away from a streaming camera (one-click switcher): its stream stays open for a minute, so
            # flipping back is instant; closed then if it is still unbound (lane FIX item 11)
            t = threading.Timer(grace, self._release_if_unbound, args=(serial,))
            t.daemon = True
            t.start()
            return
        with self._lock:
            if any(b.serial == serial for b in self._state.bindings.values()):
                return
            if serial in self.__dict__.get("_moving", ()):
                return                   # move_camera: bound again at once, the stream stays warm
            handle = self._handles.pop(serial, None)
        if handle is not None:
            with self._serial_lock(serial):
                _close_quietly(handle)


HELD_ACTION = ("Close the program that is showing this camera (a camera app, a video call or the old inspection app's "
               "live view). The station tries again every few seconds and is ready by itself once the camera is free.")


def camera_name(record: CameraRecord | None, serial: str) -> str:
    """The name people know a camera by: its device name (USB), else its model, else the serial."""
    if record is None:
        return serial
    d = record.details or {}
    return str(d.get("name") or record.identity.model or serial)


def held_by_other_program(identity: CameraIdentity, exc: BaseException) -> bool:
    """A USB camera that is connected but cannot be opened is held by another program on this PC (Windows lets one
    program stream from it). Other kinds say so themselves (a GigE camera controlled from another PC is not "on this
    PC")."""
    if identity.driver_id != "uvc":
        return False
    text = str(exc).lower()
    return "another program" in text or type(exc).__name__ == "CameraUnavailableError"


def _new_camera_view(record: CameraRecord, arrived: float | None) -> dict[str, Any]:
    ident, d = record.identity, record.details or {}
    best = d.get("best_mode") or {}
    name = d.get("name") or ident.model or ident.serial
    vendor = ident.vendor or ""
    label = name if not vendor or vendor.lower() in name.lower() or vendor == "USB camera" else f"{vendor} {name}"
    up_to = (f"up to {best.get('width')}x{best.get('height')} @ {float(best.get('fps') or 0):g} fps" if best
             else (f"up to {d['max_resolution']}" if d.get("max_resolution") else ""))
    return {"serial": ident.serial, "driver_id": ident.driver_id, "vendor": vendor, "model": ident.model,
            "label": label, "up_to": up_to, "best_mode": best or None, "vid": d.get("vid"), "pid": d.get("pid"),
            "arrived_at": arrived, "just_plugged": arrived is not None,
            "title": f"New camera found: {label}" + (f", {up_to}" if up_to else "")}


def _missing_help(identity: CameraIdentity | None, role: str, new_available: bool) -> dict[str, Any]:
    name = (identity.model if identity else None) or "the camera"
    if identity is not None and identity.driver_id == "uvc":
        action = ("Plug it back into the same USB port (a USB camera is known by its port). "
                  + ("Replacing it? Use the new camera shown above." if new_available else
                     "Replacing it? Plug in the new camera: it shows up here within a few seconds."))
    else:
        action = "Check its cable, power and network, then press Discover. Replacing it? Use Replace."
    return {"message": f"Camera missing: {name} (role {role}) is not connected.", "action": action}


def _close_quietly(handle: CameraHandle) -> None:
    try:
        handle.close()
    except Exception as exc:  # noqa: BLE001 - closing must never mask the original problem
        log.warning("closing camera %s failed: %s", getattr(handle.identity, "serial", "?"), exc)


def _jsonable(value: Any) -> Any:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return str(value)


def _is_builtin_camera(cam: Any) -> bool:
    """A laptop's own camera (Integrated Webcam, IR camera): never the station camera."""
    details = getattr(cam, "details", None) or {}
    if details.get("builtin"):
        return True
    ident = getattr(cam, "identity", None)
    name = " ".join(str(x) for x in (getattr(ident, "vendor", ""), getattr(ident, "model", ""), details.get("name", ""))
                    if x)
    from ..acquisition.uvc import looks_builtin
    return looks_builtin(name)


def _min_grab_ms(handle: Any) -> int:
    """A camera handle's own minimum grab time (0 when it declares none)."""
    try:
        return max(0, int(getattr(handle, "min_grab_timeout_ms", 0) or 0))
    except (TypeError, ValueError):
        return 0

