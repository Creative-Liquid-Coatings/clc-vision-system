"""Station default camera settings: the settings a camera has on this station when a program does not set its own.

Why (real cameras, 2026-11-25): programs made for the USB PTZ camera wrote 1920x1080, 15.6 ms and gain 2 to the Cognex
bound to the same role, and those settings stayed on the camera after switching to a program without camera settings.
A camera keeps the last settings written to it, so "no settings" meant "whatever the previous program left".

Design (kept small; the program path in runtime/station.py is unchanged):
* Every camera record may hold a station default: {"features": {...}, "saved_at", "by", "source", "pending"}.
* It is taken from the camera itself when the camera is bound to a role (bind / Use for this station / replacement):
  at once when the camera is open, else on its next open, before any program setting is written. Lane PIN: every bound
  camera without one gets one on its first open after this version, also when a program profile was written to it
  before (the live HD Camera had none, so a program without imaging settings judged whatever another program on the
  PC had left on it). The values are the camera's own at that open; "Save as station default" replaces them.
* "Save as station default" on the Cameras live view stores the camera's current settings (engineer+, audited).
* The station applies it (runtime/station.py _ensure_profiles) for a camera role the program has no settings for.
  It never moves a camera: Pan / Tilt / Zoom are never part of it (nor Focus on a camera that can pan, tilt or zoom),
  and network settings (packet size, packet delay, link limit) stay as the driver set them.
"""
from __future__ import annotations

import logging
from typing import Any

from ..model.camera import CameraProfile
from .store import utc_now

log = logging.getLogger(__name__)

MOTION_KEYS = frozenset({"Pan", "Tilt", "Zoom", "Roll", "Iris"})
FOCUS_KEYS = frozenset({"Focus", "FocusAuto"})
NETWORK_KEYS = frozenset({"GevSCPSPacketSize", "GevSCPD", "DeviceLinkThroughputLimit"})
IMAGING_CLASS = "station-default"


def genicam_features(controls: dict[str, Any]) -> dict[str, Any]:
    """Program-style features from a GenICam camera's settings panel: writable values plus the auto modes."""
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


def features_of(info: dict[str, Any]) -> dict[str, Any]:
    """The camera's current settings as program features (the same shape "Save settings to program" stores)."""
    controls = info.get("controls") or {}
    if info.get("genicam"):
        features = genicam_features(controls)
    else:
        from ..acquisition.dshow import features_from_controls
        try:
            features = features_from_controls(controls)
        except (KeyError, TypeError, AttributeError):
            features = {}
    fmt = info.get("format") or {}
    for key, name in (("width", "Width"), ("height", "Height"), ("pixel_format", "PixelFormat")):
        if fmt.get(key):
            features[name] = fmt[key]
    return features


def default_features(info: dict[str, Any]) -> dict[str, Any]:
    """features_of() without anything that moves the camera or belongs to the network link."""
    features = features_of(info)
    controls = info.get("controls") or {}
    moving = any(k in controls for k in ("Pan", "Tilt", "Zoom"))
    drop = MOTION_KEYS | NETWORK_KEYS | (FOCUS_KEYS if moving else frozenset())
    return {k: v for k, v in features.items() if k not in drop}


AUTOMATIC_SOURCES = {"bound": "taken from the camera when it was bound to this station",
                     "first open": "taken from the camera when this station first opened it"}


def default_view(entry: dict[str, Any] | None) -> dict[str, Any] | None:
    """What the Cameras page shows about a station default (JSON-ready). "made" tells how it came about: "automatic"
    (taken from the camera when it was bound / first opened - nobody pressed Save) or "saved" (Save as station
    default by a user); "how" is that in words (QA3-B #26: an automatic default was shown as "saved by CaseyB")."""
    if not isinstance(entry, dict):
        return None
    feats = dict(entry.get("features") or {})
    source = entry.get("source")
    automatic = source in AUTOMATIC_SOURCES
    by = entry.get("by")
    how = AUTOMATIC_SOURCES[source] if automatic else (f"saved by {by}" if by else "saved")
    return {"features": feats, "count": len(feats), "saved_at": entry.get("saved_at"), "by": by,
            "source": source, "made": "automatic" if automatic else "saved", "how": how,
            "pending": bool(entry.get("pending")) and not feats}


class StationDefaultsMixin:
    """Station default camera settings on FleetServiceImpl (uses its _lock, _state, _handles, _audit, _save)."""

    def station_default(self, serial: str) -> dict[str, Any] | None:
        with self._lock:
            record = self._state.cameras.get(serial)
            return default_view(record.station_default) if record is not None else None

    def station_default_profile(self, station: str, role: str) -> CameraProfile | None:
        """The profile the station writes for a role its program has no camera settings for (None: nothing to
        write - no default yet, or a camera whose default has no settable feature)."""
        with self._lock:
            b = self._state.bindings.get(f"{station}/{role}")
            record = self._state.cameras.get(b.serial) if b is not None else None
            entry = record.station_default if record is not None else None
            feats = dict((entry or {}).get("features") or {})
        if not feats:
            return None
        return CameraProfile(role=role, imaging_class=IMAGING_CLASS, features=feats)

    def save_station_default(self, serial: str, user: str, *, source: str = "live-view") -> dict[str, Any]:
        """Store the camera's current settings as its station default (Cameras page, live view)."""
        info = self.controls(serial)
        feats = default_features(info)
        return self._store_default(serial, feats, user, source)

    def clear_station_default(self, serial: str, user: str) -> bool:
        with self._lock:
            record = self._require_record(serial)
            if record.station_default is None:
                return False
            record.station_default = None
            self._save()
        self._audit("fleet.station_default_cleared", user, {"serial": serial}, required=False)
        return True

    # ------------------------------------------------------------------ automatic capture
    def _default_on_bind(self, serial: str, user: str) -> None:
        """A camera was bound to a role: take its station default now (open camera) or on its next open."""
        try:
            with self._lock:
                record = self._state.cameras.get(serial)
                if record is None or (record.station_default or {}).get("features"):
                    return                            # it already has one: it belongs to the camera, not the role
                record.station_default = {"pending": True, "requested_at": utc_now(), "by": user}
                handle = self._handles.get(serial)
                self._save()
            if handle is not None and not getattr(handle, "closed", False):
                self._capture_default(serial, handle, user, "bound")
        except Exception:  # noqa: BLE001 - a missing default only means programs keep the camera as it is
            log.warning("camera %s: station default not prepared", serial, exc_info=True)

    def _default_on_open(self, serial: str, handle: Any) -> None:
        """Called right after a camera was opened, before anything is written to it."""
        with self._lock:
            record = self._state.cameras.get(serial)
            if record is None:
                return
            entry = record.station_default
            bound = any(b.serial == serial for b in self._state.bindings.values())
            pending = bool(entry and entry.get("pending") and not entry.get("features"))
            legacy = entry is None and bound          # lane PIN: every bound camera gets one (was: only if never written)
        if pending or legacy:
            self._capture_default(serial, handle, (entry or {}).get("by") or "system",
                                  "bound" if pending else "first open")

    def _capture_default(self, serial: str, handle: Any, user: str, source: str) -> None:
        fn = getattr(handle, "controls", None)
        if not callable(fn):
            return
        try:
            feats = default_features(dict(fn()))
        except Exception:  # noqa: BLE001 - a camera without a readable settings list keeps no default
            log.info("camera %s: settings not readable for its station default", serial, exc_info=True)
            return
        self._store_default(serial, feats, user, source)

    def _store_default(self, serial: str, feats: dict[str, Any], user: str, source: str) -> dict[str, Any]:
        from .service import _jsonable
        clean = _jsonable(dict(feats))
        with self._lock:
            record = self._require_record(serial)
            record.station_default = {"features": clean, "saved_at": utc_now(), "by": user, "source": source}
            self._save()
            view = default_view(record.station_default)
        self._audit("fleet.station_default", user, {"serial": serial, "source": source, "features": clean},
                    required=False)
        return view or {}

    def _default_follow_mode(self, serial: str, target: dict[str, Any] | None) -> None:
        """The video mode was chosen by hand: the station default opens the camera in that mode too."""
        if not target:
            return
        with self._lock:
            record = self._state.cameras.get(serial)
            entry = record.station_default if record is not None else None
            feats = (entry or {}).get("features")
            if not feats:
                return
            for key, name in (("width", "Width"), ("height", "Height"), ("pixel_format", "PixelFormat")):
                if target.get(key):
                    feats[name] = target[key]
            self._save()
