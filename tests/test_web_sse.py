"""Live event stream against a real uvicorn server on a random port (TestClient cannot read endless streams)."""
from __future__ import annotations

import dataclasses
import json
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import httpx
import uvicorn

from clcvision.web.app import Server, create_app
from clcvision.web.fakes import build_fake_context


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextmanager
def running(app: Any) -> Iterator[tuple[str, Server, threading.Thread]]:
    server = Server(uvicorn.Config(app, host="127.0.0.1", port=_free_port(), log_level="warning", lifespan="on"), app)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert thread.is_alive() and time.monotonic() < deadline, "server did not start"
        time.sleep(0.02)
    try:
        yield f"http://127.0.0.1:{server.config.port}", server, thread
    finally:
        server.should_exit = True
        thread.join(10)


def next_event(lines: Iterator[str], name: str, within_s: float) -> dict[str, Any]:
    deadline = time.monotonic() + within_s
    event = None
    for line in lines:
        assert time.monotonic() <= deadline, f"no '{name}' event within {within_s} s"
        if line.startswith("event: "):
            event = line[7:]
        elif line.startswith("data: ") and event == name:
            return json.loads(line[6:])
        elif not line:
            event = None
    raise AssertionError("stream ended")


class PollOnlyStation:
    """The station without add_listener: the stream must fall back to polling."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        if name in ("add_listener", "remove_listener"):
            raise AttributeError(name)
        return getattr(self._inner, name)


def _status_then_result(ctx: Any, app: Any) -> None:
    ctx.station.set_mode("setup", "test")
    with running(app) as (url, _, _):
        with httpx.Client(timeout=httpx.Timeout(5.0, read=4.0)) as client, client.stream("GET", url + "/api/events") as resp:
            assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/event-stream")
            lines = resp.iter_lines()
            st = next_event(lines, "status", 2.0)
            assert st["mode"] == "setup" and "not_ready" in st
            r = ctx.station.trigger(source="software")
            got = next_event(lines, "result", 2.5)
            assert got["id"] == r.inspection_id and got["total_name"] == r.total.name


def test_stream_pushes_status_and_results_via_listener() -> None:
    ctx = build_fake_context()
    _status_then_result(ctx, create_app(ctx))
    assert ctx.station._listeners == []                       # listener removed when the client went away


def test_stream_polls_when_station_has_no_listener() -> None:
    ctx = build_fake_context()
    app = create_app(dataclasses.replace(ctx, station=PollOnlyStation(ctx.station)))
    _status_then_result(ctx, app)


def test_open_stream_does_not_block_shutdown() -> None:
    app = create_app(build_fake_context())
    with running(app) as (url, server, thread):
        with httpx.Client(timeout=httpx.Timeout(5.0, read=5.0)) as client, client.stream("GET", url + "/api/events") as resp:
            next_event(resp.iter_lines(), "status", 2.0)
            started = time.monotonic()
            server.should_exit = True                         # client still connected
            thread.join(8)
            assert not thread.is_alive(), "server shutdown blocked by an open event stream"
            assert time.monotonic() - started < 6
