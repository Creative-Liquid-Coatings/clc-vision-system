"""PLC interface: decoded assemblies, virtual PLC panel, fault table and tag/UDT exports."""
from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response
from pydantic import BaseModel

from ...runtime.services import ServiceError
from ..deps import get_ctx
from ._common import not_found, require_at_least
from ._views import jsonable, plc_view

router = APIRouter(prefix="/api/plc", tags=["plc"])

# Acknowledging is the operator's job (lane 10 4.2.4 button security); everything else on the panel is technician+.
OPERATOR_ACTIONS = {"ack", "fault_reset"}
_NAME = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
MEDIA = {".csv": "text/csv; charset=utf-8", ".l5x": "application/xml", ".xml": "application/xml",
         ".json": "application/json"}


class VirtualBody(BaseModel):
    action: str
    params: dict[str, int | float | bool | str | None] = {}


@router.get("")
def snapshot(request: Request) -> dict[str, Any]:
    return plc_view(get_ctx(request).plc.snapshot())


@router.post("/virtual")
def virtual(body: VirtualBody, request: Request) -> dict[str, Any]:
    action = body.action.strip().lower()
    user = require_at_least(request, "operator" if action in OPERATOR_ACTIONS else "technician")
    if not _NAME.match(action):
        raise ServiceError("bad_action", f"'{body.action}' is not a virtual PLC action.", "Use the panel buttons.")
    params: dict[str, Any] = {}
    for key, value in body.params.items():
        if key == "user" or not _NAME.match(key) or (isinstance(value, str) and len(value) > 64):
            raise ServiceError("bad_param", f"Parameter '{key}' is not accepted.", "Use the panel inputs.")
        params[key] = value
    result = get_ctx(request).plc.virtual_plc(action, user=user["name"], **params)
    return jsonable(result)


@router.get("/faults")
def faults(request: Request) -> dict[str, Any]:
    return {"items": jsonable(get_ctx(request).plc.fault_table())}


@router.get("/export")
def export_list(request: Request) -> dict[str, Any]:
    files = get_ctx(request).plc.tag_export()
    return {"files": [{"filename": name, "bytes": len(text.encode("utf-8"))} for name, text in sorted(files.items())]}


@router.get("/export/{filename}")
def export_file(filename: str, request: Request) -> Response:
    """Download one generated file; only names the service produced are served (no path is ever built)."""
    files = get_ctx(request).plc.tag_export()
    if filename not in files:
        raise not_found(f"No export named '{filename}'.")
    suffix = filename[filename.rfind("."):].lower() if "." in filename else ""
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", filename)
    return Response(files[filename].encode("utf-8"), media_type=MEDIA.get(suffix, "text/plain; charset=utf-8"),
                    headers={"Content-Disposition": f'attachment; filename="{safe}"'})
