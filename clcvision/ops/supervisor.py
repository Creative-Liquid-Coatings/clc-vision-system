r"""Watchdog for the station server: python -m clcvision.ops.supervisor --port 8780 --data <dir> [--python <exe>]

Started (hidden) by scripts\start.ps1; replaces the logic of the older scripts\supervise.ps1 (same files, so
scripts\stop.ps1 keeps working). It

* starts the server (python -m clcvision.ops.serve) and starts it again when it exits, or when GET /api/health has
  not answered for --health-timeout seconds (60; the hung server is stopped first), or when a new server has not
  answered within --startup-timeout seconds (180);
* backs off 5 s, 15 s, 60 s while the server keeps failing within 10 minutes of its start (back to 5 s after a
  stable run); exit code 3 = restart requested by the station itself (restore): started again after 1 s;
* never runs two servers on the port: one watchdog per data folder (lock file), the old server is always gone
  before a new one starts, and a port held by an unknown program is waited for, never fought over;
* stops cleanly on logs\supervisor.stop (scripts\stop.ps1): asks the server to stop (logs\server.stop: it closes
  cameras and the database), waits up to 15 s, then ends the process tree;
* logs every start, exit and restart to logs\supervisor.log (rotating) and keeps its state - restart count, last
  exits, recent restarts - in logs\supervisor.json for the Health page.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import hashlib
import json
import logging
import logging.handlers
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

RESTART_EXIT = 3
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


class Supervisor:
    def __init__(self, cmd: list[str], *, port: int, logs_dir: str | Path, env: dict[str, str] | None = None,
                 cwd: str | Path | None = None, host: str = "127.0.0.1", health_timeout: float = 60.0,
                 startup_timeout: float = 180.0, poll: float = 2.0, backoff: tuple[float, ...] = (5.0, 15.0, 60.0),
                 stable_after: float = 600.0, stop_grace: float = 15.0, probe_timeout: float = 5.0,
                 requested_delay: float = 1.0) -> None:
        self.cmd = list(cmd)
        self.port = int(port)
        self.host = host
        self.logs = Path(logs_dir)
        self.logs.mkdir(parents=True, exist_ok=True)
        self.env = dict(env or {})
        self.cwd = str(cwd) if cwd else None
        self.health_timeout = float(health_timeout)
        self.startup_timeout = float(startup_timeout)
        self.poll = float(poll)
        self.backoff = tuple(float(b) for b in backoff) or (5.0,)
        self.stable_after = float(stable_after)
        self.stop_grace = float(stop_grace)
        self.probe_timeout = float(probe_timeout)
        self.requested_delay = float(requested_delay)
        self.stop_flag = self.logs / "supervisor.stop"
        self.server_stop = self.logs / "server.stop"
        self.state_path = self.logs / "supervisor.json"
        self.proc: subprocess.Popen[bytes] | None = None
        # one logger per data folder, not per object: a name from id(self) was reused by a later Supervisor once the
        # earlier one was collected, and the later one then logged into the earlier folder's file (lane FLAKY)
        log_file = (self.logs / "supervisor.log").resolve()
        key = hashlib.sha1(str(log_file).lower().encode("utf-8"), usedforsecurity=False).hexdigest()[:12]
        self.log = logging.getLogger(f"clcvision.supervisor.{key}")
        self.log.propagate = False
        self.log.setLevel(logging.INFO)
        if not any(Path(getattr(h, "baseFilename", "")) == log_file for h in self.log.handlers):
            h = logging.handlers.RotatingFileHandler(log_file, maxBytes=2 * 1024 * 1024,
                                                     backupCount=3, encoding="utf-8")
            h.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%Y-%m-%d %H:%M:%S"))
            self.log.addHandler(h)
        self.state: dict[str, Any] = {}
        self._lock_file: Any = None

    # ------------------------------------------------------------------ state
    def _save(self, **changes: Any) -> None:
        self.state.update(changes)
        tmp = self.state_path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(self.state, indent=1), encoding="utf-8")
            os.replace(tmp, self.state_path)
        except OSError:
            pass

    def _stop_requested(self) -> bool:
        return self.stop_flag.exists()

    def request_stop(self) -> None:
        self.stop_flag.touch()

    # ------------------------------------------------------------------ single instance
    def _acquire(self) -> bool:
        path = self.logs / "supervisor.lock"
        try:
            f = open(path, "a+b")  # noqa: SIM115 - held for the watchdog's life
        except OSError:
            return False
        try:
            if sys.platform == "win32":
                import msvcrt
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            return False
        self._lock_file = f
        return True

    def _release(self) -> None:
        f, self._lock_file = self._lock_file, None
        if f is not None:
            with contextlib.suppress(OSError):
                if sys.platform == "win32":
                    import msvcrt
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            f.close()

    # ------------------------------------------------------------------ server process
    def _port_busy(self) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(1.0)
            return s.connect_ex((self.host, self.port)) == 0

    def probe(self) -> bool:
        try:
            with urllib.request.urlopen(f"http://{self.host}:{self.port}/api/health?from=watchdog",
                                        timeout=self.probe_timeout) as r:
                return r.status == 200
        except Exception:  # noqa: BLE001 - any failure is "not answering"
            return False

    def _rotate(self) -> None:
        for name in ("server.out.txt", "server.err.txt"):
            p = self.logs / name
            with contextlib.suppress(OSError):
                if p.is_file() and p.stat().st_size > 20 * 1024 * 1024:
                    os.replace(p, p.with_name(name + ".1"))

    def _start(self) -> subprocess.Popen[bytes]:
        self._rotate()
        with contextlib.suppress(OSError):
            self.server_stop.unlink()
        env = {**os.environ, **self.env, "CLCV_SUPERVISED": "1", "PYTHONUNBUFFERED": "1"}
        if os.name == "posix":
            env["CLCV_SUPERVISOR_PID"] = str(os.getpid())
        out = open(self.logs / "server.out.txt", "ab")  # noqa: SIM115 - handed to the child
        err = open(self.logs / "server.err.txt", "ab")  # noqa: SIM115
        try:
            proc = subprocess.Popen(self.cmd, cwd=self.cwd, env=env, stdout=out, stderr=err, stdin=subprocess.DEVNULL,
                                    creationflags=NO_WINDOW)
        finally:
            out.close()
            err.close()
        (self.logs / "server.pid").write_text(str(proc.pid), encoding="ascii")
        return proc

    def kill_tree(self, proc: subprocess.Popen[bytes]) -> None:
        if proc.poll() is not None:
            return
        if sys.platform == "win32":
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=20,
                               check=False, creationflags=NO_WINDOW)
        with contextlib.suppress(OSError):
            proc.kill()
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=20)

    def stop_server(self, proc: subprocess.Popen[bytes], *, graceful: bool) -> int | None:
        if graceful and proc.poll() is None:
            self.server_stop.touch()            # the server notices within a second and shuts down in order
            deadline = time.monotonic() + self.stop_grace
            while proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.1)
            if proc.poll() is None:
                self.log.info("server pid %s did not stop within %.0f s - ending it", proc.pid, self.stop_grace)
        self.kill_tree(proc)
        with contextlib.suppress(OSError):
            self.server_stop.unlink()
        return proc.poll()

    def _keep_crash_log(self) -> None:
        err = self.logs / "server.err.txt"
        if not err.is_file():
            return
        with contextlib.suppress(OSError):
            data = err.read_bytes()[-128 * 1024:]
            (self.logs / f"crash-{dt.datetime.now():%Y%m%d-%H%M%S}.err.txt").write_bytes(data)
            for old in sorted(self.logs.glob("crash-*.err.txt"), reverse=True)[20:]:
                old.unlink()

    def _orphan(self) -> int | None:
        r"""pid of a server this watchdog family started before (logs\server.pid) that is still running."""
        try:
            pid = int((self.logs / "server.pid").read_text(encoding="ascii").strip() or 0)
        except (OSError, ValueError):
            return None
        from .health import pid_alive
        return pid if pid and pid != os.getpid() and pid_alive(pid) else None

    def _sleep(self, seconds: float) -> bool:
        """Sleep unless a stop is requested; True when it was."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if self._stop_requested():
                return True
            time.sleep(min(0.2, max(0.0, end - time.monotonic())))
        return self._stop_requested()

    # ------------------------------------------------------------------ main loop
    def run(self) -> int:
        if not self._acquire():
            self.log.info("another watchdog already runs for %s - this one exits", self.logs)
            return 4
        with contextlib.suppress(OSError):
            self.stop_flag.unlink()
        previous: dict[str, Any] = {}
        with contextlib.suppress(OSError, ValueError):
            previous = json.loads(self.state_path.read_text(encoding="utf-8"))
        day_ago = time.time() - 86400
        recent = [r for r in previous.get("recent_restarts") or [] if float(r.get("at_epoch") or 0) > day_ago]
        (self.logs / "supervisor.pid").write_text(str(os.getpid()), encoding="ascii")
        self.state = {"pid": os.getpid(), "started_at": _now(), "port": self.port, "cmd": self.cmd, "restarts": 0,
                      "requested_restarts": 0, "starts": 0, "server_pid": None, "last_exit": None,
                      "last_restart": None, "recent_restarts": recent[-20:], "health_timeout_s": self.health_timeout,
                      "state": "starting"}
        self._save()
        self.log.info("watchdog started (pid %s, port %s, health timeout %.0f s)", os.getpid(), self.port,
                      self.health_timeout)
        idx = 0
        try:
            while not self._stop_requested():
                if self._port_busy():
                    orphan = self._orphan()
                    if orphan is not None:
                        self.log.info("an earlier server (pid %s) still holds port %s - ending it", orphan, self.port)
                        if sys.platform == "win32":
                            subprocess.run(["taskkill", "/PID", str(orphan), "/T", "/F"], capture_output=True,
                                           timeout=20, check=False, creationflags=NO_WINDOW)
                        self._sleep(1.0)
                        continue
                    self.log.info("port %s is used by another program - not starting a second server; waiting",
                                  self.port)
                    self._save(state="waiting for the port")
                    if self._sleep(max(self.backoff[0], 5.0)):
                        break
                    continue
                try:
                    proc = self.proc = self._start()
                except OSError as exc:
                    self.log.info("server could not be started: %s", exc)
                    if self._sleep(self.backoff[min(idx, len(self.backoff) - 1)]):
                        break
                    idx += 1
                    continue
                t0 = time.monotonic()
                self._save(starts=self.state["starts"] + 1, server_pid=proc.pid, state="starting",
                           server_started_at=_now())
                self.log.info("server started (pid %s)", proc.pid)
                up = False
                fail_since: float | None = None
                reason = ""
                while True:
                    if self._stop_requested():
                        break
                    code = proc.poll()
                    if code is not None:
                        if code > 0x7FFFFFFF:          # Windows reports a forced end as 4294967295: show -1
                            code -= 1 << 32
                        reason = "restart requested" if code == RESTART_EXIT else f"server exited (code {code})"
                        break
                    if self.probe():
                        if not up:
                            self.log.info("server answers on port %s after %.1f s", self.port, time.monotonic() - t0)
                            self._save(state="running")
                        up, fail_since = True, None
                    else:
                        now = time.monotonic()
                        if up:
                            fail_since = fail_since or now
                            if now - fail_since >= self.health_timeout:
                                reason = f"not answering for {self.health_timeout:.0f} s"
                                self.log.info("server pid %s %s - stopping it", proc.pid, reason)
                                self.stop_server(proc, graceful=False)
                                break
                        elif now - t0 >= self.startup_timeout:
                            reason = f"no answer within {self.startup_timeout:.0f} s of its start"
                            self.log.info("server pid %s: %s - stopping it", proc.pid, reason)
                            self.stop_server(proc, graceful=False)
                            break
                    if self._sleep(self.poll):
                        break
                if self._stop_requested():
                    code = self.stop_server(proc, graceful=True)
                    self.log.info("stop requested: server stopped (exit %s)", code)
                    break
                code = proc.poll()
                if code is not None and code > 0x7FFFFFFF:
                    code -= 1 << 32
                uptime = time.monotonic() - t0
                requested = code == RESTART_EXIT
                if requested:
                    delay = self.requested_delay
                else:
                    if uptime >= self.stable_after:
                        idx = 0
                    delay = self.backoff[min(idx, len(self.backoff) - 1)]
                    idx += 1
                    self._keep_crash_log()
                entry = {"at": _now(), "at_epoch": time.time(), "reason": reason, "exit_code": code,
                         "uptime_s": round(uptime, 1), "requested": requested, "delay_s": delay}
                recent = (self.state.get("recent_restarts") or [])[-19:] + [entry]
                self._save(last_exit={"code": code, "at": entry["at"], "uptime_s": entry["uptime_s"], "reason": reason},
                           last_restart=entry, recent_restarts=recent, state="restarting",
                           restarts=self.state["restarts"] + (0 if requested else 1),
                           requested_restarts=self.state["requested_restarts"] + (1 if requested else 0))
                self.log.info("%s after %.0f s - restarting in %g s (restart %s)", reason, uptime, delay,
                              self.state["restarts"] + self.state["requested_restarts"])
                if self._sleep(delay):
                    break
        finally:
            p = self.proc
            if p is not None and p.poll() is None:
                self.stop_server(p, graceful=True)
            self._save(state="stopped", server_pid=None, stopped_at=_now())
            with contextlib.suppress(OSError):
                (self.logs / "supervisor.pid").unlink()
            with contextlib.suppress(OSError):
                self.stop_flag.unlink()
            self.log.info("watchdog exited")
            self._release()
        return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="clcvision.ops.supervisor", description="CLC Vision watchdog")
    p.add_argument("--port", type=int, default=8780)
    p.add_argument("--data", default=os.environ.get("CLCV_DATA") or str(Path.home() / "code" / "clc-vision-data"))
    p.add_argument("--python", default=sys.executable)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--no-uvc", action="store_true")
    p.add_argument("--health-timeout", type=float, default=60.0)
    p.add_argument("--startup-timeout", type=float, default=180.0)
    p.add_argument("--poll", type=float, default=2.0)
    p.add_argument("--backoff", default="5,15,60")
    p.add_argument("--stable-after", type=float, default=600.0)
    p.add_argument("--cmd", help="server command as a JSON list (tests); default: <python> -m clcvision.ops.serve")
    a = p.parse_args(argv)
    data = Path(a.data)
    repo = Path(__file__).resolve().parents[2]
    cmd = json.loads(a.cmd) if a.cmd else [a.python, "-u", "-X", "utf8", "-m", "clcvision.ops.serve",
                                           "--port", str(a.port), "--data", str(data)]
    env = {"CLCV_DATA": str(data), "CLCV_PORT": str(a.port), "CLCV_HOST": a.host, "CLCV_UVC": "0" if a.no_uvc else "1"}
    sup = Supervisor(cmd, port=a.port, host=a.host, logs_dir=data / "logs", env=env, cwd=repo,
                     health_timeout=a.health_timeout, startup_timeout=a.startup_timeout, poll=a.poll,
                     backoff=tuple(float(x) for x in a.backoff.split(",") if x.strip()), stable_after=a.stable_after)
    return sup.run()


if __name__ == "__main__":
    sys.exit(main())
