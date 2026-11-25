"""Operations settings: disk guard, picture retention and backups (<data_dir>/ops/settings.json).

Defaults (Casey's item 9, 2026-11-25): warning below 15 % or 20 GB free, critical below 5 % or 5 GB free; OK pictures
30 days, NG pictures 180 days, challenge and pinned pictures kept; no size cap; daily backup at 02:30, keep 14.
"""
from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any

from ..runtime.services import ServiceError

_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_lock = threading.Lock()


@dataclass
class OpsSettings:
    disk_warn_pct: float = 15.0
    disk_warn_gb: float = 20.0
    disk_crit_pct: float = 5.0
    disk_crit_gb: float = 5.0
    keep_ok_days: int = 30
    keep_ng_days: int = 180
    picture_cap_gb: float = 0.0          # 0 = no cap on the picture folder
    protect_days: int = 7                # pictures younger than this are never removed to make space
    janitor_minutes: int = 60
    backup_daily: bool = True
    backup_time: str = "02:30"
    backup_keep: int = 14
    backup_extra_dir: str = ""           # optional second copy (USB disk, network share)
    backup_results: bool = False         # result metadata (no pictures) in the backup
    backup_library: bool = False         # reference picture library (can be large)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


LIMITS: dict[str, tuple[float, float]] = {
    "disk_warn_pct": (0, 90), "disk_warn_gb": (0, 100000), "disk_crit_pct": (0, 50), "disk_crit_gb": (0, 10000),
    "keep_ok_days": (1, 3650), "keep_ng_days": (1, 3650), "picture_cap_gb": (0, 100000), "protect_days": (0, 365),
    "janitor_minutes": (5, 1440), "backup_keep": (1, 365),
}
LABELS = {
    "disk_warn_pct": "Warning below (% free)", "disk_warn_gb": "Warning below (GB free)",
    "disk_crit_pct": "Critical below (% free)", "disk_crit_gb": "Critical below (GB free)",
    "keep_ok_days": "Keep OK pictures (days)", "keep_ng_days": "Keep NG pictures (days)",
    "picture_cap_gb": "Picture folder limit (GB, 0 = none)", "protect_days": "Never remove pictures younger than (days)",
    "janitor_minutes": "Clean-up every (minutes)", "backup_daily": "Daily backup", "backup_time": "Daily backup time",
    "backup_keep": "Backups to keep", "backup_extra_dir": "Extra backup folder (optional)",
    "backup_results": "Include result data (no pictures)", "backup_library": "Include the reference picture library",
}


def path_of(data_dir: str | Path) -> Path:
    return Path(data_dir) / "ops" / "settings.json"


def load(data_dir: str | Path) -> OpsSettings:
    """Stored settings over the defaults; unknown or broken values fall back to the default."""
    s = OpsSettings()
    p = path_of(data_dir)
    try:
        raw = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    except (OSError, ValueError):
        raw = {}
    if isinstance(raw, dict):
        try:
            s = validate(raw, base=s)
        except ServiceError:
            pass
    env_ok = os.environ.get("CLCV_KEEP_OK_DAYS")           # the older housekeeping variables still work
    if env_ok and "keep_ok_days" not in (raw or {}):
        try:
            s.keep_ok_days = int(float(env_ok))
        except ValueError:
            pass
    return s


def validate(changes: dict[str, Any], base: OpsSettings | None = None) -> OpsSettings:
    """A new OpsSettings with changes applied; ServiceError('bad_setting') names the first bad value."""
    out = OpsSettings(**(base or OpsSettings()).to_dict())
    types = {f.name: f.type for f in fields(OpsSettings)}
    for key, value in (changes or {}).items():
        if key not in types:
            continue
        label = LABELS.get(key, key)
        default = getattr(OpsSettings(), key)
        try:
            if isinstance(default, bool):
                v: Any = value if isinstance(value, bool) else str(value).strip().lower() in ("1", "true", "yes", "on")
            elif isinstance(default, int):
                v = int(float(value))
            elif isinstance(default, float):
                v = float(value)
            else:
                v = str(value or "").strip()
        except (TypeError, ValueError):
            raise ServiceError("bad_setting", f"{label}: '{value}' is not a number.", "Enter a number.") from None
        if key in LIMITS:
            lo, hi = LIMITS[key]
            if not lo <= float(v) <= hi:
                raise ServiceError("bad_setting", f"{label} must be between {lo:g} and {hi:g}.", "Correct the value.")
        if key == "backup_time" and not _TIME.match(v):
            raise ServiceError("bad_setting", f"{label}: use HH:MM (24 h), for example 02:30.", "Correct the time.")
        if key == "backup_extra_dir" and v and not Path(v).is_absolute():
            raise ServiceError("bad_setting", f"{label}: give a full folder path (for example D:\\Backups).",
                               "Correct the folder.")
        setattr(out, key, v)
    if out.disk_crit_pct > out.disk_warn_pct or out.disk_crit_gb > out.disk_warn_gb:
        raise ServiceError("bad_setting", "The critical disk limits must be below the warning limits.",
                           "Lower the critical values or raise the warning values.")
    if out.keep_ng_days < out.keep_ok_days:
        raise ServiceError("bad_setting", "NG pictures must be kept at least as long as OK pictures.",
                           "Raise 'Keep NG pictures' or lower 'Keep OK pictures'.")
    return out


def save(data_dir: str | Path, s: OpsSettings) -> None:
    p = path_of(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    with _lock:
        tmp.write_text(json.dumps(s.to_dict(), indent=1), encoding="utf-8")
        os.replace(tmp, p)
