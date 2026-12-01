"""JSON codec for stored records.

Why this module exists:
* Results are stored as exactly the dict the web layer serves (InspectionResult.to_dict()), so the database row,
  the API payload and the PLC mapping can never disagree. inspection_result_from_dict rebuilds the typed objects
  so the runtime (PLC mapping, challenge evaluation, statistics) works on dataclasses again.
* Engines produce numpy scalars, enums and NaN ("no value"). Strict JSON has none of these, and a browser rejects
  NaN. to_jsonable normalises them once, at the storage boundary: NaN/inf become None (the codebase's Nil),
  numpy values become Python values.
* Decoding fails closed: an unknown total status decodes as NOT_EVALUATED and an unknown tool status as ERROR,
  so a corrupted row can never read back as a pass.
"""
from __future__ import annotations

import json
import math
from dataclasses import fields, is_dataclass
from enum import Enum
from pathlib import PurePath
from typing import Any, TypeVar

import numpy as np

from ..model.geometry import Pose2D
from ..model.results import InspectionResult, Overlay, ToolResult
from ..model.status import ToolStatus, TotalStatus

E = TypeVar("E", bound=Enum)


def to_jsonable(value: Any) -> Any:
    """Recursively convert value to strict-JSON types (dict/list/str/int/float/bool/None)."""
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, Enum):
        return to_jsonable(value.value)
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, np.generic):
        return to_jsonable(value.item())
    if isinstance(value, np.ndarray):
        return to_jsonable(value.tolist())
    if isinstance(value, dict):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (set, frozenset)):
        return [to_jsonable(v) for v in sorted(value, key=repr)]
    if isinstance(value, (list, tuple)):
        return [to_jsonable(v) for v in value]
    if isinstance(value, PurePath):
        return str(value)
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).hex()
    if is_dataclass(value) and not isinstance(value, type):
        return to_jsonable({f.name: getattr(value, f.name) for f in fields(value)})
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        return to_jsonable(model_dump(mode="json"))
    return str(value)


def dumps(value: Any) -> str:
    """Compact strict JSON (no NaN) of value after to_jsonable."""
    return json.dumps(to_jsonable(value), ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def canonical_json(value: Any) -> str:
    """Canonical JSON (sorted keys, compact): the exact text that audit hashes are computed over."""
    return json.dumps(to_jsonable(value), ensure_ascii=False, separators=(",", ":"), sort_keys=True,
                      allow_nan=False)


def _enum(enum_cls: type[E], raw: Any, default: E) -> E:
    """Decode an int (or member name) into enum_cls; anything unknown becomes default (fail closed)."""
    if isinstance(raw, str) and raw in enum_cls.__members__:
        return enum_cls[raw]
    try:
        return enum_cls(int(raw))
    except (TypeError, ValueError):
        return default


def _float(raw: Any, default: float = 0.0) -> float:
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


def _opt_int(raw: Any) -> int | None:
    return int(raw) if raw is not None else None


def pose_from_dict(data: dict[str, Any] | None) -> Pose2D | None:
    """Inverse of Pose2D.to_dict() ({x, y, theta_deg, px_per_mm}); also accepts the dataclass field names."""
    if not data:
        return None
    if "theta_deg" in data:
        theta = math.radians(_float(data.get("theta_deg")))
    else:
        theta = _float(data.get("theta"))
    scale = _float(data.get("px_per_mm", data.get("scale", 1.0)), 1.0)
    return Pose2D(_float(data.get("x")), _float(data.get("y")), theta, scale)


def overlay_from_dict(data: dict[str, Any]) -> Overlay:
    return Overlay(kind=str(data.get("kind", "")),
                   points=[list(p) for p in (data.get("points") or [])],
                   label=str(data.get("label", "")),
                   style=str(data.get("style", "info")))


def tool_result_from_dict(data: dict[str, Any]) -> ToolResult:
    """Inverse of ToolResult.to_dict()."""
    return ToolResult(
        tool_id=str(data.get("tool_id", "")),
        status=_enum(ToolStatus, data.get("status"), ToolStatus.ERROR),
        values=dict(data.get("values") or {}),
        reason=_opt_int(data.get("reason")),
        message=str(data.get("message") or ""),
        action=str(data.get("action") or ""),
        gating=bool(data.get("gating", True)),
        time_ms=_float(data.get("time_ms")),
        pose=pose_from_dict(data.get("pose")),
        overlays=[overlay_from_dict(o) for o in (data.get("overlays") or [])],
    )


def inspection_result_from_dict(data: dict[str, Any]) -> InspectionResult:
    """Inverse of InspectionResult.to_dict() (also what Store keeps in results.json)."""
    return InspectionResult(
        inspection_id=int(data.get("inspection_id", 0)),
        part_seq=int(data.get("part_seq") or 0),
        program_number=int(data.get("program_number") or 0),
        program_revision=int(data.get("program_revision") or 0),
        program_signature=int(data.get("program_signature") or 0),
        variant=int(data.get("variant") or 0),
        total=_enum(TotalStatus, data.get("total"), TotalStatus.NOT_EVALUATED),
        tools=[tool_result_from_dict(t) for t in (data.get("tools") or [])],
        first_fail=data.get("first_fail"),
        reason_code=_opt_int(data.get("reason_code")),
        camera_serials={str(k): str(v) for k, v in (data.get("camera_serials") or {}).items()},
        settings_hashes={str(k): str(v) for k, v in (data.get("settings_hashes") or {}).items()},
        camera_profiles={str(k): dict(v) for k, v in (data.get("camera_profiles") or {}).items() if isinstance(v, dict)},
        timings_ms={str(k): _float(v) for k, v in (data.get("timings_ms") or {}).items()},
        started_at=str(data.get("started_at") or ""),
        finished_at=str(data.get("finished_at") or ""),
        is_test=bool(data.get("is_test", False)),
        challenge_part=data.get("challenge_part"),
        evidence={str(k): str(v) for k, v in (data.get("evidence") or {}).items()},
        source=str(data.get("source") or ""),
        context={str(k): str(v) for k, v in (data.get("context") or {}).items()},
    )
