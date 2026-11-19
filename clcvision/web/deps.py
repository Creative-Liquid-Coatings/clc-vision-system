"""Shared web plumbing. Owned by Jarvis; do not change signatures (both web lanes depend on it).

* get_ctx(request)       -> AppContext stored on app.state.ctx by create_app()
* current_user(request)  -> {"name": str, "role": str} from the "clcv_user" cookie ("name|role"), default operator
* require_role(request, *roles) -> user dict or ServiceError("forbidden", ...)
* render(request, template, page, **vars) -> TemplateResponse with the shell variables every page needs
"""
from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import unquote

from fastapi import Request
from fastapi.templating import Jinja2Templates

from ..runtime.services import AppContext, ServiceError

WEB_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(WEB_DIR / "templates"))

ROLES = ("operator", "technician", "engineer", "quality", "admin")
ROLE_RANK = {r: i for i, r in enumerate(ROLES)}
USER_COOKIE = "clcv_user"


def get_ctx(request: Request) -> AppContext:
    return request.app.state.ctx


def current_user(request: Request) -> dict[str, str]:
    raw = unquote(request.cookies.get(USER_COOKIE, "") or "")
    name, _, role = raw.partition("|")
    name = name.strip()[:40] or "operator"
    role = role.strip().lower()
    if role not in ROLE_RANK:
        role = "operator"
    return {"name": name, "role": role}


def require_role(request: Request, *roles: str) -> dict[str, str]:
    """Allow the listed roles (admin is always allowed)."""
    user = current_user(request)
    if user["role"] == "admin" or user["role"] in roles:
        return user
    raise ServiceError("forbidden", f"Role '{user['role']}' cannot do this.",
                       f"Switch user to one of: {', '.join(roles)} (top-right user menu).")


def render(request: Request, template: str, page: str, **vars: Any):
    ctx = get_ctx(request)
    settings = getattr(ctx, "settings", None)
    base = {
        "request": request,
        "page": page,
        "user": current_user(request),
        "station_id": getattr(settings, "station_id", "station-1"),
        "version": getattr(request.app, "version", ""),
    }
    base.update(vars)
    return templates.TemplateResponse(request, template, base)
