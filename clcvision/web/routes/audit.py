"""Audit trail: hash-chain status and recent events (quality and admin), with filters and a CSV download."""
from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response

from ...runtime.services import ServiceError
from ..deps import get_ctx
from ._common import require_at_least
from ._views import jsonable

router = APIRouter(prefix="/api/audit", tags=["audit"])

# QA4 (QA4-B m3): the page showed only the last 300 events with no filter and no export. Filters work on the newest
# SCAN events (user, event kind prefix such as "fleet." or "program.", From / To as ISO date or date-time).
SCAN = 20000


def _when(e: dict[str, Any]) -> str:
    return str(e.get("at") or e.get("ts") or "")


def _dt(s: str) -> datetime | None:
    """ISO date or date-time (a 'Z' or offset is honoured; a naive value is taken as UTC). None when empty or bad."""
    s = (s or "").strip()
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        raise ServiceError("audit-bad-time", "From / To must be a date such as 2026-11-26 or 2026-11-26T08:00.",
                           "Pick the dates again.") from None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _filtered(ctx: Any, limit: int, user: str, event: str, since: str, until: str) -> tuple[list[dict[str, Any]], bool]:
    filtering = bool(user or event or since or until)
    t0, t1 = _dt(since), _dt(until)
    rows = jsonable(ctx.audit.recent(SCAN if filtering else limit)) or []
    if filtering:
        u, ev = user.strip().lower(), event.strip().lower()
        out = []
        for e in rows:
            if u and str(e.get("user") or "").lower() != u:
                continue
            if ev and not str(e.get("event") or "").lower().startswith(ev):
                continue
            if t0 or t1:
                w = _dt(_when(e))
                if w is None or (t0 and w < t0) or (t1 and w > t1):
                    continue
            out.append(e)
        rows = out
    more = len(rows) > limit
    return rows[:limit], more


@router.get("")
def overview(request: Request, limit: int = Query(200, ge=1, le=2000), user: str = "", event: str = "",
             since: str = "", until: str = "") -> dict[str, Any]:
    require_at_least(request, "quality")
    ctx = get_ctx(request)
    events, more = _filtered(ctx, limit, user, event, since, until)
    return {"chain": jsonable(ctx.audit.verify_chain()), "events": events, "more": more,
            "filters": {"user": user, "event": event, "since": since, "until": until}}


@router.get("/export.csv")
def export_csv(request: Request, user: str = "", event: str = "", since: str = "", until: str = "",
               limit: int = Query(SCAN, ge=1, le=SCAN)) -> Response:
    require_at_least(request, "quality")
    ctx = get_ctx(request)
    events, _ = _filtered(ctx, limit, user, event, since, until)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id", "time", "event", "user", "details", "hash"])
    for e in events:
        w.writerow([e.get("id"), _when(e), e.get("event"), e.get("user"),
                    json.dumps(e.get("details") or {}, sort_keys=True, ensure_ascii=False), e.get("hash")])
    name = "audit" + ("-" + user if user else "") + ("-" + event.rstrip(".") if event else "") + ".csv"
    return Response(buf.getvalue().encode("utf-8-sig"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="' + "".join(ch for ch in name if ch.isalnum() or ch in "-_.") + '"'})


@router.get("/verify")
def verify(request: Request) -> dict[str, Any]:
    require_at_least(request, "quality")
    return jsonable(get_ctx(request).audit.verify_chain())
