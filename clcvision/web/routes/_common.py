"""Plumbing shared by the lane N4a route modules (no 'router' here, so create_app() does not mount it)."""
from __future__ import annotations

import logging
import math
from typing import Any

from fastapi import HTTPException, Request

from ...model.program import Program
from ...runtime.services import AppContext, ServiceError
from ..deps import ROLE_RANK, ROLES, current_user, require_role

log = logging.getLogger("clcvision.web")


def require_at_least(request: Request, role: str) -> dict[str, str]:
    """Roles are cumulative (operator < technician < engineer < quality < admin).

    deps.require_role() takes an explicit list; expanding the rank here keeps every route's policy a single word
    and makes the hierarchy impossible to get subtly wrong in one place.
    """
    return require_role(request, *ROLES[ROLE_RANK[role]:])


def role_at_least(user: dict[str, str], role: str) -> bool:
    """Non-raising variant used to tell the browser which controls to enable."""
    return ROLE_RANK.get(user.get("role", ""), -1) >= ROLE_RANK[role]


def capabilities(request: Request) -> dict[str, Any]:
    """What the current user may do, so pages can disable buttons instead of letting the server refuse them.

    The server still enforces every rule; this is only a usability hint.
    """
    return capabilities_for(current_user(request))


def capabilities_for(user: dict[str, str]) -> dict[str, Any]:
    return {
        **user,
        "rank": ROLE_RANK[user["role"]],
        "can": {
            "acknowledge": True,
            "trigger": role_at_least(user, "technician"),
            "mode": role_at_least(user, "technician"),
            "cameras": role_at_least(user, "technician"),
            "plc": role_at_least(user, "technician"),
            "challenge": role_at_least(user, "technician"),
            "library": role_at_least(user, "technician"),
            "studio": role_at_least(user, "engineer"),
            "activate": role_at_least(user, "engineer"),
            "approve": role_at_least(user, "quality"),
            "audit": role_at_least(user, "quality"),
        },
    }


def station_id(ctx: AppContext) -> str:
    return str(getattr(ctx.settings, "station_id", "") or "station-1")


def not_found(message: str) -> HTTPException:
    """404 for an id that does not exist (a refusal of a valid request is a ServiceError instead, see refusal_status)."""
    return HTTPException(status_code=404, detail=message)


# Lane TIDYA (QA3-B #21): every expected refusal used to come back as HTTP 409, so a role refusal, a typo in a form
# and a missing picture all logged the same red "409 (Conflict)" console line. The body stays {error, message, action};
# only the status now says what kind of refusal it is: 403 the role (or the approval rule) does not allow it, 422 the
# input is wrong, 404 the thing does not exist, 413 too large, 409 only a real state conflict (busy, wrong mode, already
# exists, changed meanwhile). A route may also set exc.http_status itself (see refuse()).
_REFUSAL_403 = frozenset({"forbidden", "self-approval", "same-user", "own_program", "auto-select-production",
                          "read-only"})
_REFUSAL_404 = frozenset({"not-found", "not_found", "unknown-image", "unknown-collection", "unknown-camera",
                          "unknown_camera", "image-not-found", "image-missing", "program-not-found", "program_not_found",
                          "unknown-tool", "picture-not-found"})
_REFUSAL_413 = frozenset({"too_large"})
_REFUSAL_422 = frozenset({"confirm", "confirm-required", "identify-input", "auto-select-invalid", "test-set-invalid",
                          "reports_bad_input", "drawing-refused", "not-an-image", "image-unreadable", "user-required",
                          "duplicate-tool-id", "unknown-action", "unknown_action", "unknown-part", "unknown_part",
                          "not-readable", "mode-unknown", "nothing-to-change", "too-many-images", "too_many_files",
                          "too_long", "bad_text", "missing-image"})
_REFUSAL_422_PREFIX = ("bad-", "bad_", "invalid-", "invalid_", "missing-", "missing_")


def refusal_status(exc: ServiceError) -> int:
    """HTTP status for an expected refusal (ServiceError); see the note above."""
    explicit = getattr(exc, "http_status", None)
    if isinstance(explicit, int) and 400 <= explicit < 500:
        return explicit
    code = str(getattr(exc, "code", "") or "")
    if code in _REFUSAL_403:
        return 403
    if code in _REFUSAL_404:
        return 404
    if code in _REFUSAL_413:
        return 413
    if code in _REFUSAL_422 or code.startswith(_REFUSAL_422_PREFIX):
        return 422
    return 409


def refuse(code: str, message: str, action: str = "", status: int = 422) -> ServiceError:
    """A ServiceError with an explicit HTTP status (raise refuse(...)); same JSON body as every refusal."""
    err = ServiceError(code, message, action)
    err.http_status = status   # type: ignore[attr-defined]  # read by refusal_status()
    return err


def clean_text(value: str | None, field: str, *, max_len: int = 200, required: bool = False) -> str:
    """Strip and bound free text from the browser; refuse control characters rather than storing them in records."""
    text = (value or "").strip()
    label = field.replace("_", " ")
    if required and not text:
        raise ServiceError("missing_" + field, f"{label.capitalize()} is required.", f"Enter a {label} and try again.")
    if len(text) > max_len:
        raise ServiceError("too_long", f"{label.capitalize()} is longer than {max_len} characters.", "Shorten the text.")
    if any(ord(ch) < 32 for ch in text):
        raise ServiceError("bad_text", f"{label.capitalize()} contains control characters.", "Remove line breaks and tabs.")
    return text


def program_or_none(ctx: AppContext, number: int, revision: int | None) -> Program | None:
    """Program revision for display. A missing or unreadable program must not hide the result itself, so the
    caller shows the result without limits and flags 'program not found' instead of failing the page."""
    try:
        return ctx.programs.get(number, revision)
    except Exception:  # noqa: BLE001 - see docstring; logged for engineering
        log.warning("program %s r%s not available for display", number, revision, exc_info=True)
        return None


def active_program_key(ctx: AppContext) -> tuple[int, int] | None:
    """(number, revision) of the station's active program, or None when there is none or status fails."""
    from ._views import station_view   # local import: _views imports this module
    try:
        prog = station_view(ctx.station.status())["active_program"]
    except Exception:  # noqa: BLE001 - callers fall back to the stored program state
        log.warning("station status not available", exc_info=True)
        return None
    if prog and isinstance(prog.get("number"), int) and isinstance(prog.get("revision"), int):
        return prog["number"], prog["revision"]
    return None


def finite_number(value: Any) -> float | None:
    """A judged value is only a number if it is a real, finite int/float (bools and NaN are not measurements)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    return f if math.isfinite(f) else None
