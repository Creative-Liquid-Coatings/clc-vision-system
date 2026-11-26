"""Watchdog (clcvision.ops.supervisor) against a fake server process: restart after an exit with backoff, restart of a
server that stops answering, a restart the station asks for (exit 3), one watchdog per data folder, never a second
server on a port someone else holds, and an orderly stop."""
from __future__ import annotations

import json
import os
import random
import socket
import sys
import threading
import time
from pathlib import Path

import pytest

from clcvision.ops.supervisor import Supervisor

FAKE = r'''
import http.server, pathlib, sys, threading, time
port, logs, mode = int(sys.argv[1]), pathlib.Path(sys.argv[2]), sys.argv[3]
cnt = logs / "starts.txt"
n = int(cnt.read_text()) + 1 if cnt.exists() else 1
cnt.write_text(str(n))
hang = threading.Event()
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if hang.is_set():
            time.sleep(3600)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"ok": true}')
    def log_message(self, *a):
        pass
srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), H)
srv.daemon_threads = True
threading.Thread(target=srv.serve_forever, daemon=True).start()
t0 = time.time()
while True:
    if (logs / "server.stop").exists():
        (logs / "graceful.txt").write_text(str(n))
        sys.exit(0)
    el = time.time() - t0
    if mode == "exit" and el > 0.4:
        sys.exit(1)
    if mode == "exit_once" and n == 1 and el > 0.4:
        sys.exit(1)
    if mode == "hang_once" and n == 1 and el > 0.6:
        hang.set()
    if mode == "restart3" and n == 1 and el > 0.4:
        sys.exit(3)
    time.sleep(0.05)
'''


def free_port() -> int:
    """A free port OUTSIDE the dynamic range (Windows: 49152-65535). A bind(0) port is handed out again by the
    system - to another suite's test server or as the local end of any outgoing connection - and the watchdog then
    finds 'its' port busy between two server starts (lane FLAKY). Random over 20000-32999, so parallel suites on
    this PC do not pick the same one."""
    rng = random.Random(f"{os.getpid()}-{time.perf_counter_ns()}")
    for _ in range(200):
        port = rng.randrange(20000, 33000)
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue                                    # in use, or reserved by the system
        with socket.socket() as c:
            c.settimeout(0.2)
            if c.connect_ex(("127.0.0.1", port)) != 0:      # and nobody listens there on another address
                return port
    raise RuntimeError("no free port in 20000-32999")


def make(tmp_path: Path, mode: str, **kw) -> Supervisor:
    script = tmp_path / "fake_server.py"
    script.write_text(FAKE, encoding="utf-8")
    logs = tmp_path / "logs"
    logs.mkdir(exist_ok=True)
    port = kw.pop("port", None) or free_port()
    # lane FLAKY: startup_timeout and probe_timeout are only upper bounds here (no test waits for them to run out),
    # but a fresh Python fake server on a PC at 100 % CPU can take more than 5 s to answer, and a probe more than
    # 0.3 s: the watchdog then killed and restarted a healthy server and "running" never came within 20 s.
    opts = {"health_timeout": 1.0, "startup_timeout": 30.0, "poll": 0.1, "backoff": (0.3, 0.6, 1.2),
            "stable_after": 30.0, "stop_grace": 3.0, "probe_timeout": 1.0, "requested_delay": 0.1}
    opts.update(kw)
    return Supervisor([sys.executable, str(script), str(port), str(logs), mode], port=port, logs_dir=logs, **opts)


def run_bg(sup: Supervisor) -> tuple[threading.Thread, dict]:
    box: dict = {}
    t = threading.Thread(target=lambda: box.setdefault("code", sup.run()), daemon=True)
    t.start()
    return t, box


def state(sup: Supervisor) -> dict:
    try:
        return json.loads(sup.state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def diag(sup: Supervisor) -> str:
    """What the watchdog saw, for a failure message: its state, the end of its log and of the server's error log."""
    def tail(name: str, n: int = 2000) -> str:
        try:
            return (sup.logs / name).read_text(encoding="utf-8", errors="replace")[-n:]
        except OSError as exc:
            return f"<{exc}>"
    return f"state={state(sup)}\nsupervisor.log:\n{tail('supervisor.log')}\nserver.err.txt:\n{tail('server.err.txt')}"


def wait_for(pred, timeout: float = 20.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.05)
    return pred()


def stop(sup: Supervisor, t: threading.Thread) -> None:
    sup.request_stop()
    t.join(timeout=30)
    assert not t.is_alive()


def test_a_server_that_keeps_exiting_is_restarted_with_growing_backoff(tmp_path):
    sup = make(tmp_path, "exit")
    t, box = run_bg(sup)
    try:
        assert wait_for(lambda: (state(sup).get("restarts") or 0) >= 3, 30)
        st = state(sup)
        delays = [r["delay_s"] for r in st["recent_restarts"]][:3]
        assert delays == [0.3, 0.6, 1.2]
        assert all(r["reason"] == "server exited (code 1)" and not r["requested"] for r in st["recent_restarts"])
        assert st["last_exit"]["code"] == 1 and st["starts"] >= 3
        assert list(sup.logs.glob("crash-*.err.txt"))                 # the crashed server's error log is kept
    finally:
        stop(sup, t)
    assert box["code"] == 0 and state(sup)["state"] == "stopped"
    log = (sup.logs / "supervisor.log").read_text(encoding="utf-8")
    assert "server exited (code 1)" in log and "restarting in 0.3 s (restart 1)" in log and "watchdog exited" in log
    assert not (sup.logs / "supervisor.pid").exists()


def test_a_server_that_stops_answering_is_stopped_and_started_again(tmp_path):
    sup = make(tmp_path, "hang_once", health_timeout=1.5, probe_timeout=1.0)   # generous: other suites load the PC
    t, _ = run_bg(sup)
    try:
        assert wait_for(lambda: (state(sup).get("restarts") or 0) >= 1 and state(sup).get("state") == "running"
                        and int((sup.logs / "starts.txt").read_text() or 0) >= 2, 90)
        st = state(sup)
        assert any(r["reason"] == "not answering for 2 s" for r in st["recent_restarts"]), st["recent_restarts"]
        assert st["recent_restarts"][0]["delay_s"] == 0.3 and st["starts"] >= 2
        assert wait_for(sup.probe, 20)                                 # the new server answers
    finally:
        stop(sup, t)


def test_a_restart_the_station_asks_for_is_immediate_and_counted_apart(tmp_path):
    sup = make(tmp_path, "restart3")
    t, _ = run_bg(sup)
    try:
        assert wait_for(lambda: state(sup).get("requested_restarts") == 1 and state(sup).get("state") == "running",
                        60), diag(sup)
        st = state(sup)
        assert st["restarts"] == 0 and st["last_restart"]["requested"] and st["last_restart"]["delay_s"] == 0.1
        assert not list(sup.logs.glob("crash-*.err.txt"))
    finally:
        stop(sup, t)


def test_backoff_returns_to_the_first_step_after_a_stable_run(tmp_path):
    sup = make(tmp_path, "exit", stable_after=0.2)                   # every run counts as stable
    t, _ = run_bg(sup)
    try:
        assert wait_for(lambda: (state(sup).get("restarts") or 0) >= 3, 30)
        assert {r["delay_s"] for r in state(sup)["recent_restarts"]} == {0.3}
    finally:
        stop(sup, t)


def test_stop_asks_the_server_for_an_orderly_stop(tmp_path):
    sup = make(tmp_path, "ok")
    t, _ = run_bg(sup)
    assert wait_for(lambda: state(sup).get("state") == "running", 60), diag(sup)
    pid = state(sup)["server_pid"]
    stop(sup, t)
    assert (sup.logs / "graceful.txt").exists()                      # it saw logs/server.stop and exited by itself
    assert "stop requested: server stopped (exit 0)" in (sup.logs / "supervisor.log").read_text(encoding="utf-8")
    assert not sup.probe() and pid and state(sup)["server_pid"] is None


def test_only_one_watchdog_per_data_folder(tmp_path):
    sup = make(tmp_path, "ok")
    t, _ = run_bg(sup)
    try:
        assert wait_for(lambda: state(sup).get("state") == "running", 60), diag(sup)
        second = make(tmp_path, "ok", port=sup.port)
        assert second.run() == 4
        assert (tmp_path / "logs" / "starts.txt").read_text() == "1"   # no second server was started
    finally:
        stop(sup, t)


def test_a_port_held_by_another_program_is_never_fought_over(tmp_path):
    holder = socket.socket()
    holder.bind(("127.0.0.1", 0))
    holder.listen(5)
    port = holder.getsockname()[1]
    sup = make(tmp_path, "ok", port=port, backoff=(0.2,))
    t, _ = run_bg(sup)
    try:
        assert wait_for(lambda: state(sup).get("state") == "waiting for the port", 10)
        time.sleep(0.5)
        assert state(sup)["starts"] == 0 and not (tmp_path / "logs" / "starts.txt").exists()
    finally:
        stop(sup, t)
        holder.close()
    assert "used by another program" in (sup.logs / "supervisor.log").read_text(encoding="utf-8")


@pytest.mark.parametrize("args", [["--help"]])
def test_command_line_help(args, capsys):
    from clcvision.ops import supervisor
    with pytest.raises(SystemExit):
        supervisor.main(args)
    assert "--health-timeout" in capsys.readouterr().out
