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

import dataclasses
import logging
import re
import threading
import time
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
from .store import CameraRecord, FleetStore, baseline_to_dict, binding_to_dict, identity_to_dict, utc_now

log = logging.getLogger(__name__)

VIRTUAL_DRIVERS = frozenset({"synthetic", "replay"})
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


class FleetServiceImpl:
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
        if self._state.recovered_from:
            log.error("fleet state was corrupt; moved to %s and started empty", self._state.recovered_from)
            self._audit("fleet.state_recovered", "system", {"moved_to": self._state.recovered_from}, required=False)
            self._save()
        elif not self._state.bindings:
            self._seed()

    # ------------------------------------------------------------------ inventory

    def drivers(self) -> list[DriverInfo]:
        return self._registry.infos()

    def discover(self) -> list[CameraInfo]:
        infos = self._registry.discover_all()
        self._seen(infos, full=True)
        return infos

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
                    "present": (serial in self._present) if self._discovered else None,
                    "open": serial in self._handles,
                    "first_seen": record.first_seen if record else None,
                    "last_seen": record.last_seen if record else None,
                    "status": record.status if record else "not-detected",
                    "details": dict(record.details) if record else {},
                    "bindings": by_serial.get(serial, []),
                    "last_health": record.last_health if record else None,
                    "last_profile": record.last_profile if record else None,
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
        self._release_if_unbound(old)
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
                frame = handle.grab(timeout_ms)
            except Exception as exc:  # noqa: BLE001 - fail closed, never let a driver crash the trigger path
                self._drop_handle(serial, handle)
                status = FrameStatus.TIMEOUT if isinstance(exc, TimeoutError) else FrameStatus.INCOMPLETE
                frame = failed_frame(serial, status, f"{type(exc).__name__}: {exc}", code="grab-failed",
                                     action="The camera will be reopened on the next trigger; check cable and power "
                                            "if this repeats.", binding=binding.key)
        if frame.camera_serial != serial:
            frame = failed_frame(serial, FrameStatus.CONFIG_MISMATCH,
                                 f"frame came from {frame.camera_serial}, binding expects {serial}",
                                 code="identity-mismatch", binding=binding.key)
        self._remember(binding.key, frame)
        return frame

    def last_frame(self, station: str, role: str) -> Frame | None:
        with self._lock:
            rec = self._last_frames.get(f"{station}/{role}")
            return rec.frame if rec else None

    def snapshot(self, serial: str) -> Frame:
        """Preview of any known camera (bound or not); raises ServiceError when no image can be produced."""
        with self._lock:
            identity = self._require_record(serial).identity
            cached = self._handles.get(serial)
        lock = self._serial_lock(serial)
        if cached is not None and not getattr(cached, "closed", False):
            with lock:
                try:
                    frame = cached.grab(self.SNAPSHOT_TIMEOUT_MS)
                except Exception as exc:  # noqa: BLE001
                    self._drop_handle(serial, cached)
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
        if frame.image.size == 0:
            raise ServiceError("snapshot-failed", f"No image from {serial}: {frame.meta.get('error', frame.status.name)}",
                               "Check trigger mode (free-run or software trigger), cable and lighting.")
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
        info.update(serial=serial, model=record.identity.model if record.identity else None,
                    driver_id=record.identity.driver_id if record.identity else None)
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
                   "mismatches": {k: [_jsonable(a), _jsonable(b)] for k, (a, b) in applied.mismatches.items()}}
        with self._lock:
            record = self._state.cameras.get(binding.serial)
            if record is not None:
                record.last_profile = summary
            self._audit("fleet.apply_profile", "system", summary, required=False)
            self._save()
        return applied

    def close_all(self) -> None:
        with self._lock:
            handles = list(self._handles.items())
            self._handles.clear()
        for serial, handle in handles:
            with self._serial_lock(serial):
                _close_quietly(handle)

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
            return handle

    def _open_error(self, identity: CameraIdentity, key: str | None, exc: Exception) -> ServiceError:
        """Classify an open failure: present-but-busy, missing, or missing with a probable swap."""
        serial = identity.serial
        found = self._registry.discover_driver(identity.driver_id)
        self._seen(found, full=False)
        target = key or serial
        if any(c.identity.serial == serial for c in found):
            return ServiceError("camera-unavailable", f"{target}: camera {serial} is connected but could not be "
                                f"opened ({type(exc).__name__}: {exc}).",
                                "Close other programs using the camera (pylon Viewer, the old app) and retry.")
        with self._lock:
            bound = {b.serial for b in self._state.bindings.values()}
        others = [c for c in found if c.identity.serial not in bound]
        if others:
            other = others[0].identity
            return ServiceError("camera-missing", f"{target}: bound camera {serial} was not found; {other.serial} "
                                f"({other.vendor} {other.model}) is connected instead - possible camera swap.",
                                f"Use Replace camera to accept {other.serial}; it starts at PENDING and must be "
                                "re-qualified before production.")
        return ServiceError("camera-missing", f"{target}: bound camera {serial} was not found "
                            f"({type(exc).__name__}: {exc}).", "Check cable, power and network, then retry.")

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
            faults.append("camera settings differ from the program profile: "
                          + ", ".join(sorted(record.last_profile.get("mismatches", {}))))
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

    def _release_if_unbound(self, serial: str) -> None:
        with self._lock:
            if any(b.serial == serial for b in self._state.bindings.values()):
                return
            handle = self._handles.pop(serial, None)
        if handle is not None:
            with self._serial_lock(serial):
                _close_quietly(handle)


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
