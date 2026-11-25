"""Built-in help (lane HELP, 2026-11-25): the /help page and the help content API. Read-only, every role.

GET /help                     help page (search, every topic, guided tours); ?topic=<id>#<anchor>, ?q=<words>
GET /api/help/index           every topic (title, tip, entries, HTML, plain text for the client-side search), the
                              page -> topic map, tours and anchors; ETag + If-None-Match (304) so pages re-use it
GET /api/help/topics/{id}     one topic
GET /api/help/tours           the guided tours
"""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from ...help import load_help
from ..deps import render
from ._common import not_found

router = APIRouter()
STATIC = Path(__file__).resolve().parents[1] / "static"


def _tours(request: Request, tours: list[dict]) -> list[dict]:
    """Tours with 'available': a tour of a page another lane has not merged yet (requires route / static) is listed
    as not available instead of the browser probing for the page."""
    paths = {getattr(r, "path", None) for r in request.app.routes}
    out = []
    for tour in tours:
        req = tour.get("requires") or {}
        ok = True
        if "route" in req:
            ok = req["route"] in paths
        if "static" in req:
            ok = ok and (STATIC / req["static"]).is_file()
        out.append({**tour, "available": ok})
    return out


@router.get("/help", response_class=HTMLResponse, include_in_schema=False)
def help_page(request: Request) -> HTMLResponse:
    return render(request, "help.html", page="help", title="Help")


@router.get("/api/help/index")
def help_index(request: Request) -> Response:
    bundle = load_help()
    tours = _tours(request, bundle.tours)
    flags = "".join("1" if t["available"] else "0" for t in tours)
    etag = f'"help-{bundle.etag}-{flags}"'
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return JSONResponse({**bundle.to_index(), "tours": tours}, headers=headers)


@router.get("/api/help/topics/{topic_id}")
def help_topic(topic_id: str) -> dict:
    topic = load_help().topic(topic_id)
    if topic is None:
        raise not_found(f"No help topic {topic_id!r}.")
    return topic.to_dict()


@router.get("/api/help/tours")
def help_tours(request: Request) -> dict:
    return {"tours": _tours(request, load_help().tours)}
