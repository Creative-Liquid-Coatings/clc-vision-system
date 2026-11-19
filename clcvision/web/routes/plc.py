"""PLC interface: decoded assemblies, who the PLC master is, virtual PLC panel, fault table and the generated
downloads (Studio 5000 UDTs, tag list, Modbus maps incl. the per-tag Modbus register map)."""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response
from pydantic import BaseModel

from ...plc.export import register_map_files
from ...runtime.services import ServiceError
from ..deps import get_ctx
from ._common import not_found, require_at_least
from ._views import jsonable, plc_view

router = APIRouter(prefix="/api/plc", tags=["plc"])

# Acknowledging is the operator's job (lane 10 4.2.4 button security); everything else on the panel is technician+.
OPERATOR_ACTIONS = {"ack", "fault_reset"}
_NAME = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
MEDIA = {".csv": "text/csv; charset=utf-8", ".l5x": "application/xml", ".xml": "application/xml",
         ".json": "application/json", ".md": "text/markdown; charset=utf-8"}
# The panel and the runtime service name two actions differently; an unknown name is retried under its alias.
ACTION_ALIASES = {"load_program": "load", "load": "load_program", "request_challenge": "challenge",
                  "challenge": "request_challenge"}


class VirtualBody(BaseModel):
    action: str
    params: dict[str, int | float | bool | str | None] = {}


def _modbus_peers(plc: Any) -> list[str] | None:
    """host:port of every TCP client connected to the Modbus server; None when not known. Best effort: pymodbus
    keeps the connections in ModbusTcpServer.active_connections; nothing here may break the page."""
    conns = getattr(getattr(getattr(plc, "modbus", None), "_server", None), "active_connections", None)
    if not isinstance(conns, dict):
        return None
    peers = []
    for proto in list(dict(conns).values()):
        try:
            host, port = proto.transport.get_extra_info("peername")[:2]
            peers.append(f"{host}:{port}")
        except Exception:  # noqa: BLE001 - closing connection or other pymodbus internals: just not listed
            continue
    return sorted(peers)


def _master_info(plc: Any) -> dict[str, Any]:
    """Who drives the output assembly: client addresses, last accepted write age and write count."""
    info: dict[str, Any] = {"peers": _modbus_peers(plc)}
    diagnostics = getattr(getattr(plc, "interface", None), "diagnostics", None)
    if callable(diagnostics):
        try:
            d = diagnostics()
            info.update(last_write_age_ms=d.get("last_write_age_ms"), writes=d.get("writes"))
        except Exception:  # noqa: BLE001 - diagnostics are display only
            pass
    return info


def _files(request: Request) -> dict[str, str]:
    files = dict(get_ctx(request).plc.tag_export())
    files.update(register_map_files())
    return files


@router.get("")
def snapshot(request: Request) -> dict[str, Any]:
    plc = get_ctx(request).plc
    raw = plc.snapshot()
    raw = dict(raw) if isinstance(raw, Mapping) else {}
    raw["master_info"] = _master_info(plc)
    return plc_view(raw)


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
    plc = get_ctx(request).plc
    try:
        result = plc.virtual_plc(action, user=user["name"], **params)
    except ServiceError as exc:
        if exc.code not in ("unknown-action", "unknown_action") or action not in ACTION_ALIASES:
            raise
        result = plc.virtual_plc(ACTION_ALIASES[action], user=user["name"], **params)
    return jsonable(result)


@router.get("/faults")
def faults(request: Request) -> dict[str, Any]:
    return {"items": jsonable(get_ctx(request).plc.fault_table())}


@router.get("/export")
def export_list(request: Request) -> dict[str, Any]:
    files = _files(request)
    return {"files": [{"filename": name, "bytes": len(text.encode("utf-8"))} for name, text in sorted(files.items())]}


@router.get("/export/{filename}")
def export_file(filename: str, request: Request) -> Response:
    """Download one generated file; only names the service produced are served (no path is ever built)."""
    files = _files(request)
    if filename not in files:
        raise not_found(f"No export named '{filename}'.")
    suffix = filename[filename.rfind("."):].lower() if "." in filename else ""
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", filename)
    return Response(files[filename].encode("utf-8"), media_type=MEDIA.get(suffix, "text/plain; charset=utf-8"),
                    headers={"Content-Disposition": f'attachment; filename="{safe}"'})
