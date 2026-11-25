"""Persistent fleet state: <data_dir>/fleet/fleet.json, written atomically.

Why JSON and atomic replace: the fleet file is small, must be human-auditable, and must never be left half
written by a crash or power cut (a corrupt file could silently drop camera bindings). Writes go to a temporary
file in the same folder and are moved over the old file with os.replace, which is atomic on NTFS.
"""
from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..model.camera import Binding, BindingState, CameraIdentity, HealthBaseline, HealthSample, IdentityStrength

SCHEMA_VERSION = 1
_IDENTITY_FIELDS = {f.name for f in fields(CameraIdentity)}
_BASELINE_FIELDS = {f.name for f in fields(HealthBaseline)}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def identity_to_dict(identity: CameraIdentity) -> dict[str, Any]:
    data = asdict(identity)
    data["strength"] = identity.strength.value
    return data


def identity_from_dict(data: dict[str, Any]) -> CameraIdentity:
    values = {k: v for k, v in data.items() if k in _IDENTITY_FIELDS}
    values["strength"] = IdentityStrength(values.get("strength", IdentityStrength.STRONG.value))
    return CameraIdentity(**values)


def binding_to_dict(binding: Binding) -> dict[str, Any]:
    data = asdict(binding)
    data["state"] = binding.state.value
    return data


def binding_from_dict(data: dict[str, Any]) -> Binding:
    return Binding(station=str(data["station"]), role=str(data["role"]), serial=str(data["serial"]),
                   state=BindingState(data.get("state", BindingState.PENDING.value)),
                   updated_at=str(data.get("updated_at", "")), reason=str(data.get("reason", "")))


def baseline_to_dict(baseline: HealthBaseline) -> dict[str, Any]:
    data = asdict(baseline)
    if baseline.tile_lab is not None:
        data["tile_lab"] = list(baseline.tile_lab)
    return data


def baseline_from_dict(data: dict[str, Any]) -> HealthBaseline:
    values = {k: v for k, v in data.items() if k in _BASELINE_FIELDS}
    if values.get("tile_lab") is not None:
        values["tile_lab"] = tuple(values["tile_lab"])
    return HealthBaseline(**values)


def sample_to_dict(sample: HealthSample) -> dict[str, Any]:
    return asdict(sample)


@dataclass
class CameraRecord:
    """Inventory entry of one physical camera (keyed by serial), as remembered between runs."""
    identity: CameraIdentity
    first_seen: str
    last_seen: str
    status: str = "ok"
    details: dict[str, Any] = field(default_factory=dict)
    last_health: dict[str, Any] | None = None
    last_profile: dict[str, Any] | None = None
    # the camera's own settings on this station (fleet/station_defaults.py): written when a program has none for its
    # role, so one program's exposure / size / gain never stays on the camera for the next (2026-11-25, lane FIX)
    station_default: dict[str, Any] | None = None
    last_size: str | None = None            # "WxH" of the last picture (cameras whose discovery reports no size)

    def to_dict(self) -> dict[str, Any]:
        out = {"identity": identity_to_dict(self.identity), "first_seen": self.first_seen,
               "last_seen": self.last_seen, "status": self.status, "details": self.details,
               "last_health": self.last_health, "last_profile": self.last_profile}
        if self.station_default is not None:
            out["station_default"] = self.station_default
        if self.last_size:
            out["last_size"] = self.last_size
        return out

    @staticmethod
    def from_dict(data: dict[str, Any]) -> "CameraRecord":
        return CameraRecord(identity=identity_from_dict(data["identity"]), first_seen=str(data.get("first_seen", "")),
                            last_seen=str(data.get("last_seen", "")), status=str(data.get("status", "ok")),
                            details=dict(data.get("details") or {}), last_health=data.get("last_health"),
                            last_profile=data.get("last_profile"),
                            station_default=(dict(data["station_default"])
                                             if isinstance(data.get("station_default"), dict) else None),
                            last_size=str(data["last_size"]) if data.get("last_size") else None)


@dataclass
class FleetState:
    cameras: dict[str, CameraRecord] = field(default_factory=dict)
    bindings: dict[str, Binding] = field(default_factory=dict)
    baselines: dict[str, HealthBaseline] = field(default_factory=dict)
    history: list[dict[str, Any]] = field(default_factory=list)
    recovered_from: str | None = None     # path of a corrupt file that was moved aside on load
    modes: dict[str, dict[str, Any]] = field(default_factory=dict)    # serial -> video mode chosen by hand
    ignored: list[str] = field(default_factory=list)                  # cameras never offered as "new camera found"


class FleetStore:
    """Load/save FleetState; the caller serialises access (FleetServiceImpl holds its RLock)."""

    HISTORY_LIMIT = 500

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._write_lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> FleetState:
        """Read the state; a corrupt file is moved aside (never silently overwritten) and reported."""
        if not self._path.exists():
            return FleetState()
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("top level is not an object")
            return FleetState(
                cameras={s: CameraRecord.from_dict(d) for s, d in (raw.get("cameras") or {}).items()},
                bindings={b.key: b for b in (binding_from_dict(d) for d in raw.get("bindings") or [])},
                baselines={k: baseline_from_dict(d) for k, d in (raw.get("baselines") or {}).items()},
                history=list(raw.get("history") or [])[-self.HISTORY_LIMIT:],
                modes={str(s): dict(m) for s, m in (raw.get("modes") or {}).items() if isinstance(m, dict)},
                ignored=[str(s) for s in raw.get("ignored") or []])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            stamp = time.strftime("%Y%m%d-%H%M%S")
            aside = self._path.with_name(f"{self._path.name}.corrupt-{stamp}")
            os.replace(self._path, aside)
            state = FleetState(recovered_from=str(aside))
            state.history.append({"at": utc_now(), "event": "state-recovered", "file": str(aside),
                                  "error": f"{type(exc).__name__}: {exc}"})
            return state

    def save(self, state: FleetState) -> None:
        data = {
            "schema": SCHEMA_VERSION,
            "saved_at": utc_now(),
            "cameras": {s: r.to_dict() for s, r in sorted(state.cameras.items())},
            "bindings": [binding_to_dict(b) for _, b in sorted(state.bindings.items())],
            "baselines": {k: baseline_to_dict(b) for k, b in sorted(state.baselines.items())},
            "history": state.history[-self.HISTORY_LIMIT:],
            "modes": {s: dict(m) for s, m in sorted(state.modes.items())},
            "ignored": sorted(set(state.ignored)),
        }
        text = json.dumps(data, indent=2, sort_keys=False, default=str)
        with self._write_lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_name(f"{self._path.name}.tmp-{os.getpid()}-{threading.get_ident()}")
            try:
                with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write(text)
                    fh.flush()
                    os.fsync(fh.fileno())
                _replace_with_retry(tmp, self._path)
            finally:
                if tmp.exists():
                    tmp.unlink()


def _replace_with_retry(src: Path, dst: Path, attempts: int = 5) -> None:
    """os.replace, retried briefly: on Windows a reader or virus scanner can hold the target for a moment."""
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.02 * (attempt + 1))
