"""HTML pages (everything except Program Studio, which lane N4b serves at /programs/{n}/studio).

Pages are thin: the template renders the shell and a skeleton, and a small ES module fills it from the JSON API,
so every screen shows exactly what the API (and therefore the PLC/test tooling) sees.
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from ..deps import render

router = APIRouter(include_in_schema=False)


def _page(template: str, page: str, title: str):
    def handler(request: Request) -> HTMLResponse:
        return render(request, template, page=page, title=title)
    handler.__name__ = f"page_{page}"
    return handler


for _path, _template, _page_key, _title in (
    ("/run", "run.html", "run", "Run"),
    ("/programs", "programs.html", "programs", "Programs"),
    ("/setup", "setup.html", "setup", "Set up a new part"),
    ("/cameras", "cameras.html", "cameras", "Cameras"),
    ("/results", "results.html", "results", "Results"),
    ("/challenge", "challenge.html", "challenge", "Challenge parts"),
    ("/plc", "plc.html", "plc", "PLC / IO"),
    ("/diagnostics", "diagnostics.html", "diagnostics", "Diagnostics"),
    ("/library", "library.html", "library", "Image library"),
    ("/audit", "audit.html", "audit", "Audit trail"),
):
    router.add_api_route(_path, _page(_template, _page_key, _title), methods=["GET"], response_class=HTMLResponse)


@router.get("/results/{inspection_id}", response_class=HTMLResponse)
def result_page(inspection_id: int, request: Request) -> HTMLResponse:
    return render(request, "result.html", page="results", title=f"Inspection {inspection_id}",
                  inspection_id=inspection_id)
