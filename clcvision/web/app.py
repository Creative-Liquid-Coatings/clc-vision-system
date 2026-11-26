"""FastAPI application factory for the CLC Vision web UI and JSON API (lane N4a).

create_app(ctx) wires static files, every router in clcvision/web/routes (auto-discovered), error handlers that turn
ServiceError into {error, message, action} JSON (so the browser can show the corrective action; status 403 / 404 / 422 /
409 by kind of refusal, routes/_common.refusal_status), the shell endpoints (/, /api/health,
/api/me) and the live event stream /api/events (Server-Sent Events: station status + new results).

serve() runs the app under uvicorn with a shutdown hook that ends the event streams first: uvicorn waits for open
connections before the lifespan shutdown, and an SSE stream never finishes by itself, so a browser left on the Run
screen would otherwise hold a service stop forever.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import importlib
import json
import logging
import pkgutil
import re
import threading
import time
import uuid
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import quote

import uvicorn
from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from .. import __version__
from ..model.results import InspectionResult
from ..runtime.services import AppContext, ServiceError
from . import routes as routes_pkg
from .deps import ROLES, USER_COOKIE, WEB_DIR, current_user, get_ctx, render
from .routes._common import capabilities, capabilities_for, clean_text, refusal_status, station_id
from .routes._views import jsonable, result_summary, station_view

log = logging.getLogger("clcvision.web")

POLL_S = 1.0                # status poll period (and the longest time a stream takes to notice shutdown)
HEARTBEAT_S = 15.0          # SSE comment so proxies and the browser keep the connection open
LISTENER_REFRESH_S = 5.0    # safety status refresh when the station pushes events itself
_EVENT_NAME = re.compile(r"^[a-z][a-z0-9_.-]{0,31}$")
_HTTP_CODES = {400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found",
               405: "method_not_allowed", 413: "too_large", 422: "invalid_request"}


class MeBody(BaseModel):
    name: str
    role: str


# ---------------------------------------------------------------- application factory
def create_app(ctx: AppContext, *, version: str = "") -> FastAPI:
    """Build the web application around an AppContext (real services or clcvision.web.fakes)."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        stop_event_streams(app)

    app = FastAPI(title="CLC Vision", version=version or __version__, docs_url="/api/docs", redoc_url=None,
                  openapi_url="/api/openapi.json", lifespan=lifespan)
    app.state.ctx = ctx
    app.state.sse_stop = threading.Event()
    app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")

    @app.middleware("http")
    async def _revalidate_static(request, call_next):  # type: ignore[no-untyped-def]
        # Scripts and styles change with the station software: the browser asks again every time (a 304 when
        # unchanged) instead of running an old script after an update (2026-11-22).
        response = await call_next(request)
        if request.url.path.startswith("/static/"):
            response.headers.setdefault("Cache-Control", "no-cache")
        return response

    @app.get("/favicon.ico", include_in_schema=False)
    def _favicon() -> RedirectResponse:
        # QA3-B #23: browsers ask for /favicon.ico on pages that do not link the icon (JSON, /api/docs): no 404 line
        return RedirectResponse("/static/img/favicon.png", status_code=301)

    app.state.route_errors = _include_routers(app)
    _install_error_handlers(app)
    # GET /api/health belongs to routes/health.py (lane OPS); the shell only answers it when that module failed to
    # import, so the watchdog and route_errors keep working without a second handler for the same path (lane FIX2,
    # lane OPS request: "Duplicate Operation ID" warning).
    has_health = ("GET", "/api/health") in app.state.route_paths
    app.include_router(_shell_router(health_fallback=not has_health))
    return app


def _include_routers(app: FastAPI) -> list[dict[str, str]]:
    """Mount every routes module that defines a module-level 'router'.

    A module that fails to import is logged and reported by /api/health and Diagnostics instead of taking the whole
    UI down: the Run screen must stay available when, say, a studio module has a bug.
    """
    errors: list[dict[str, str]] = []
    paths: set[tuple[str, str]] = set()          # (method, path) of every mounted route (app.router wraps them lazily)
    app.state.route_paths = paths
    for info in sorted(pkgutil.iter_modules(routes_pkg.__path__), key=lambda m: m.name):
        if info.name.startswith("_"):
            continue
        name = f"{routes_pkg.__name__}.{info.name}"
        try:
            module = importlib.import_module(name)
        except Exception as exc:  # noqa: BLE001 - reported, see docstring
            log.exception("route module %s failed to import", name)
            errors.append({"module": info.name, "error": f"{type(exc).__name__}: {exc}"})
            continue
        router = getattr(module, "router", None)
        if isinstance(router, APIRouter):
            app.include_router(router)
            for r in router.routes:
                for method in getattr(r, "methods", None) or ():
                    paths.add((method, str(router.prefix or "") + str(getattr(r, "path", ""))))
    return errors


# ---------------------------------------------------------------- errors
def _install_error_handlers(app: FastAPI) -> None:
    async def service_error(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, ServiceError)
        return JSONResponse(exc.to_dict(), status_code=refusal_status(exc))

    async def http_error(request: Request, exc: Exception) -> Any:
        assert isinstance(exc, StarletteHTTPException)
        wants_html = "text/html" in request.headers.get("accept", "")
        if wants_html and not request.url.path.startswith("/api/") and exc.status_code == 404:
            response = render(request, "error.html", page="", status=404, message=str(exc.detail))
            response.status_code = 404
            return response
        body = {"error": _HTTP_CODES.get(exc.status_code, "http_error"), "message": str(exc.detail), "action": ""}
        return JSONResponse(body, status_code=exc.status_code, headers=getattr(exc, "headers", None))

    async def validation_error(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, RequestValidationError)
        errors = list(exc.errors())
        first = errors[0] if errors else {}
        where = ".".join(str(x) for x in first.get("loc", ()) if x != "body")
        return JSONResponse({"error": "invalid_request",
                             "message": f"Invalid request: {where} {first.get('msg', '')}".strip(),
                             "action": "Check the entered values and try again.",
                             "details": jsonable(errors)}, status_code=422)

    async def internal_error(request: Request, exc: Exception) -> JSONResponse:
        ref = uuid.uuid4().hex[:8]
        log.error("internal error %s on %s %s", ref, request.method, request.url.path, exc_info=exc)
        return JSONResponse({"error": "internal", "id": ref, "message": f"Internal error (reference {ref}).",
                             "action": "Retry. If it repeats, give the reference to engineering (it is in the service log)."},
                            status_code=500)

    app.add_exception_handler(ServiceError, service_error)
    app.add_exception_handler(StarletteHTTPException, http_error)
    app.add_exception_handler(RequestValidationError, validation_error)
    app.add_exception_handler(Exception, internal_error)


# ---------------------------------------------------------------- shell endpoints
def _shell_router(health_fallback: bool = False) -> APIRouter:
    router = APIRouter()

    @router.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse("/run", status_code=307)

    if health_fallback:
        @router.get("/api/health")
        def health(request: Request) -> dict[str, Any]:
            errors = list(request.app.state.route_errors)
            return {"ok": not errors, "status": "degraded" if errors else "ok", "version": request.app.version,
                    "station_id": station_id(get_ctx(request)), "route_errors": errors,
                    "time": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}

    @router.get("/api/me")
    def me(request: Request) -> dict[str, Any]:
        return capabilities(request)

    @router.post("/api/me")
    def set_me(body: MeBody, request: Request) -> JSONResponse:
        name = clean_text(body.name, "name", max_len=40, required=True)
        if "|" in name:
            raise ServiceError("bad_name", "Names cannot contain '|'.", "Use letters, digits, dots or spaces.")
        role = body.role.strip().lower()
        if role not in ROLES:
            raise ServiceError("bad_role", f"Unknown role '{body.role}'.", f"Choose one of: {', '.join(ROLES)}.")
        previous = current_user(request)
        user = {"name": name, "role": role}
        response = JSONResponse(capabilities_for(user))
        response.set_cookie(USER_COOKIE, quote(f"{name}|{role}", safe=""), max_age=31536000, path="/",
                            samesite="lax")
        try:  # users are not authenticated in this build: the audit trail at least records who claimed what
            get_ctx(request).audit.log("user.switch", name, {"role": role, "previous": previous})
        except Exception:  # noqa: BLE001 - switching user must work even if the audit store is down
            log.exception("audit log of user switch failed")
        return response

    @router.get("/api/events")
    async def events(request: Request) -> StreamingResponse:
        return StreamingResponse(event_stream(get_ctx(request), request.app.state.sse_stop),
                                 media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    return router


# ---------------------------------------------------------------- live events (SSE)
def sse_message(event: str, data: Any, event_id: str | None = None) -> str:
    """One SSE message. json.dumps never emits raw newlines, so a single data line is always valid."""
    lines = [f"event: {event}"]
    if event_id is not None:
        lines.append(f"id: {event_id}")
    lines.append("data: " + json.dumps(jsonable(data), separators=(",", ":")))
    return "\n".join(lines) + "\n\n"


def _status(ctx: AppContext) -> dict[str, Any]:
    """Station status for the stream; a failing service shows as FAULT (fail closed), it never ends the stream."""
    try:
        return station_view(ctx.station.status())
    except Exception as exc:  # noqa: BLE001
        log.exception("station.status() failed")
        return station_view({"state": "FAULT", "ready": False, "faults": [{
            "code": "status_error", "text": f"Station status failed: {exc}",
            "action": "Open Diagnostics; restart the inspection service if it persists."}]})


def _latest_result_id(ctx: AppContext, status: Mapping[str, Any]) -> int | None:
    rid = status.get("last_result_id")
    if isinstance(rid, int) and not isinstance(rid, bool):
        return rid
    try:
        latest = ctx.station.results(limit=1)
    except Exception:  # noqa: BLE001 - results store hiccup: try again on the next poll
        return None
    return latest[0].inspection_id if latest else None


def _result_summary(ctx: AppContext, rid: int) -> dict[str, Any]:
    try:
        return result_summary(ctx.station.result(rid))
    except Exception:  # noqa: BLE001 - the page fetches /api/results/{id} itself and shows the error there
        return {"id": rid}


def _listener_item(args: tuple[Any, ...], kwargs: Mapping[str, Any]) -> tuple[str, Any]:
    """Station listeners may call fn(result), fn({'type': ..., ...}) or fn(name, payload)."""
    first = args[0] if args else (kwargs.get("event") or kwargs.get("result"))
    if isinstance(first, InspectionResult):
        return "result", first
    if isinstance(first, str):
        payload = args[1] if len(args) > 1 else kwargs.get("data")
        return ("result", payload) if isinstance(payload, InspectionResult) else (first, payload)
    if isinstance(first, Mapping):
        return str(first.get("type") or first.get("event") or "status"), first
    return "status", None


def _result_id(payload: Any) -> int | None:
    if isinstance(payload, InspectionResult):
        return payload.inspection_id
    if isinstance(payload, Mapping):
        rid = payload.get("inspection_id", payload.get("id"))
        return rid if isinstance(rid, int) and not isinstance(rid, bool) else None
    return None


async def event_stream(ctx: AppContext, stop: threading.Event) -> AsyncIterator[str]:
    """Push 'status' (when it changes) and 'result' (when a new inspection is stored) events.

    With a station that offers add_listener(fn), pushes arrive through an asyncio queue (fn may be called from any
    thread); otherwise the status is polled every POLL_S seconds. Either way the loop wakes at least every POLL_S
    to notice shutdown, and a client disconnect cancels it (the listener is removed in 'finally').
    """
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue(maxsize=256)
    station = ctx.station
    add = getattr(station, "add_listener", None)
    remove = getattr(station, "remove_listener", None)

    def offer(item: tuple[str, Any]) -> None:
        try:
            queue.put_nowait(item)
        except asyncio.QueueFull:   # a slow browser: dropping is safe, the next status refresh resynchronises it
            pass

    def listener(*args: Any, **kwargs: Any) -> None:
        item = _listener_item(args, kwargs)
        try:
            loop.call_soon_threadsafe(offer, item)
        except RuntimeError:        # event loop already closed (shutdown)
            pass

    pushed = callable(add)
    if pushed:
        add(listener)
    try:
        yield "retry: 2000\n\n"
        status = await run_in_threadpool(_status, ctx)
        last_blob = json.dumps(status, sort_keys=True, default=str)
        yield sse_message("status", status)
        last_rid = await run_in_threadpool(_latest_result_id, ctx, status)
        last_beat = last_refresh = time.monotonic()
        refresh_every = LISTENER_REFRESH_S if pushed else POLL_S
        while not stop.is_set():
            try:
                kind, payload = await asyncio.wait_for(queue.get(), timeout=POLL_S)
            except asyncio.TimeoutError:
                kind, payload = "", None
            now = time.monotonic()
            if kind == "result":
                rid = _result_id(payload)
                if rid is not None and rid != last_rid:
                    last_rid = rid
                    summary = (result_summary(payload) if isinstance(payload, InspectionResult)
                               else await run_in_threadpool(_result_summary, ctx, rid))
                    yield sse_message("result", summary, str(rid))
            elif kind and kind != "status" and _EVENT_NAME.match(kind):
                yield sse_message(kind, payload)          # pass-through station events (e.g. "fault")
            if kind or now - last_refresh >= refresh_every:
                last_refresh = now
                status = await run_in_threadpool(_status, ctx)
                blob = json.dumps(status, sort_keys=True, default=str)
                if blob != last_blob:
                    last_blob = blob
                    yield sse_message("status", status)
                rid = await run_in_threadpool(_latest_result_id, ctx, status)
                if rid is not None and rid != last_rid:
                    last_rid = rid
                    yield sse_message("result", await run_in_threadpool(_result_summary, ctx, rid), str(rid))
            if now - last_beat >= HEARTBEAT_S:
                last_beat = now
                yield ": keep-alive\n\n"
    finally:
        if pushed and callable(remove):
            try:
                remove(listener)
            except Exception:  # noqa: BLE001
                log.exception("station.remove_listener failed")


# ---------------------------------------------------------------- serving
def stop_event_streams(app: FastAPI) -> None:
    """Ask every open /api/events stream to finish (each notices within POLL_S)."""
    stop = getattr(app.state, "sse_stop", None)
    if stop is not None:
        stop.set()


class Server(uvicorn.Server):
    """uvicorn server whose shutdown ends the event streams before waiting for connections to close."""

    def __init__(self, config: uvicorn.Config, app: FastAPI) -> None:
        super().__init__(config)
        self._clcv_app = app

    async def shutdown(self, sockets: Any = None) -> None:
        stop_event_streams(self._clcv_app)
        await super().shutdown(sockets=sockets)


def serve(app: FastAPI, host: str = "127.0.0.1", port: int = 8780, *, log_level: str = "info") -> None:
    """Run the app in the foreground until Ctrl+C / service stop."""
    config = uvicorn.Config(app, host=host, port=port, log_level=log_level, lifespan="on",
                            timeout_graceful_shutdown=5)
    from ..fleet.keeper import start_camera_keeper   # the real server keeps its bound cameras open (2026-11-25)
    keeper = start_camera_keeper(getattr(app.state, "ctx", None))
    try:
        Server(config, app).run()
    finally:
        if keeper is not None:
            keeper.set()
