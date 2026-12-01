"""Server entry used by the watchdog: python -m clcvision.ops.serve [--port N] [--host H] [--data DIR] [--no-seed]

Every way of starting the station server goes through run() here (the watchdog, scripts\\start.ps1 -NoSupervisor and
"python -m clcvision serve"), so each start does the same:
* rotating log files and faulthandler crash dumps in <data_dir>/logs (clcvision.ops.logs);
* a restore staged on the Health page is applied first, before anything opens the database or the camera files;
* the ops services (picture janitor - replaces the older housekeeping thread with the same rules plus the
  "removed by retention" ledger, pins and the size cap - and the daily backup timer);
* the camera keeper opens every bound camera at once, before the web server starts listening;
* exit code 3 = restart requested (restore): the watchdog starts the server again at once; without the watchdog
  the server starts a new server process itself (same port, data and options) once it has closed the port, the
  cameras and the database, so a restore never leaves the station down.
"""
from __future__ import annotations

import argparse
import contextlib
import logging
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

RESTART_EXIT = 3


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="clcvision.ops.serve")
    p.add_argument("--port", type=int)
    p.add_argument("--host")
    p.add_argument("--data")
    p.add_argument("--no-seed", action="store_true")
    args = p.parse_args(argv)
    if args.data:
        os.environ["CLCV_DATA"] = args.data
    if args.port:
        os.environ["CLCV_PORT"] = str(args.port)
    if args.host:
        os.environ["CLCV_HOST"] = args.host

    from ..config import Settings
    return run(Settings.load(), no_seed=args.no_seed)


def run(settings: Any, *, no_seed: bool = False, power: Callable[[], bool] | None = None) -> int:
    """Start the station server and block until it stops. Used by every entry point (see the module docstring).
    power: the Windows power-throttling opt-out (default runtime.power.disable_power_throttling)."""
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    from . import logs
    logging.basicConfig(level=logging.INFO, format=logs.FORMAT)
    logs.setup(settings.data_dir)
    lg = logging.getLogger("clcvision")

    from . import backup
    restored = backup.apply_pending(settings.data_dir)          # before any service opens its files
    if restored is not None:
        (lg.warning if restored.get("ok") else lg.error)("restore of %s: %s", restored.get("backup"),
                                                          "applied" if restored.get("ok") else restored.get("error"))

    import uvicorn

    from .. import __version__
    from ..app_context import build_runtime
    from ..fleet.keeper import start_camera_keeper
    from ..web.app import Server, create_app
    from . import get_ops

    if power is None:
        from ..runtime.power import disable_power_throttling as power
    if power():
        lg.info("Windows power throttling disabled for the station process")
    rt = build_runtime(settings)
    rt.housekeeper = None                  # the ops janitor below does this job (one janitor, see module docstring)
    keeper = None
    ops = None
    try:
        from ..acquisition.registry import dev_cameras_enabled
        if not no_seed and dev_cameras_enabled():
            from ..seed import seed_demo
            lg.info("demo seed: %s", seed_demo(rt.ctx).get("status"))
        app = create_app(rt.ctx, version=__version__)
        rt.start()
        ops = get_ops(rt.ctx)
        ops.start()
        config = uvicorn.Config(app, host=settings.host, port=settings.port, log_level="info", lifespan="on",
                                timeout_graceful_shutdown=5)
        logs.attach("uvicorn")             # uvicorn does not propagate to the root logger (uvicorn.error -> uvicorn)
        keeper = start_camera_keeper(rt.ctx)   # bound cameras open now, before anything else on the PC takes them
        server = Server(config, app)
        ops.server = server
        watch_stop_file(server, settings.data_dir / "logs" / "server.stop")
        lg.info("CLC Vision %s on http://%s:%s (data %s, watchdog %s)", __version__, settings.host, settings.port,
                settings.data_dir, "yes" if os.environ.get("CLCV_SUPERVISED") else "no")
        server.run()
    finally:
        if keeper is not None:
            keeper.set()
        if ops is not None:
            ops.stop()
        rt.stop()
    if ops is not None and ops.restart_requested:
        if os.environ.get("CLCV_SUPERVISED"):
            lg.warning("exiting for a restart: %s", ops.restart_requested)
            return RESTART_EXIT
        lg.warning("no watchdog: starting a new server process for the restart (%s)", ops.restart_requested)
        pid = relaunch(settings, no_seed=no_seed)
        if pid is None:
            lg.error("the station could not start itself again after %s. Start it by hand: scripts\\start.ps1 "
                     "(or python -m clcvision.ops.serve --port %s --data \"%s\"); a staged restore is applied then.",
                     ops.restart_requested, settings.port, settings.data_dir)
            return RESTART_EXIT
        lg.warning("new server process %s started; this one exits", pid)
        return 0
    return 0


def relaunch_command(settings: Any, *, no_seed: bool = False) -> list[str]:
    """The command of a fresh server with the same port, host, data folder and options (no watchdog)."""
    cmd = [sys.executable, "-u", "-X", "utf8", "-m", "clcvision.ops.serve", "--port", str(settings.port),
           "--host", str(settings.host), "--data", str(settings.data_dir)]
    if no_seed:
        cmd.append("--no-seed")
    return cmd


def relaunch(settings: Any, *, no_seed: bool = False, popen: Callable[..., Any] = subprocess.Popen) -> int | None:
    """Start a new server process for a restart without the watchdog; its output goes to logs\\server-restart.*.txt
    and its pid to logs\\server.pid (what scripts\\start.ps1 -NoSupervisor writes, so stop.ps1 and a later watchdog
    find it). The new process is detached from this one (its own process group, out of this process's job when
    Windows allows it) so it keeps running after this process exits. Returns the pid, or None when it failed."""
    logs_dir = Path(settings.data_dir) / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    root = str(Path(__file__).resolve().parents[2])          # the folder that holds the clcvision package
    env = {k: v for k, v in os.environ.items() if k != "CLCV_SUPERVISED"}
    env["PYTHONUNBUFFERED"] = "1"
    base = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
    cmd = relaunch_command(settings, no_seed=no_seed)
    log = logging.getLogger("clcvision")
    for flags in ((base | breakaway, base) if breakaway else (base,)):
        try:
            with open(logs_dir / "server-restart.out.txt", "ab") as out, \
                    open(logs_dir / "server-restart.err.txt", "ab") as err:
                proc = popen(cmd, cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                             creationflags=flags, close_fds=True)
        except OSError as exc:               # breakaway refused by the job this process runs in: try without it
            log.warning("restart: could not start %s with flags %#x: %s", cmd[4], flags, exc)
            continue
        with contextlib.suppress(OSError):
            (logs_dir / "server.pid").write_text(str(proc.pid), encoding="ascii")
        return int(proc.pid)
    return None


def watch_stop_file(server: object, path: object) -> None:
    """Close cameras and the database when asked to stop or when the Unix watchdog itself exits."""
    import threading
    import time
    from pathlib import Path

    flag = Path(str(path))
    supervisor_pid = os.environ.get("CLCV_SUPERVISOR_PID") if os.name == "posix" else None
    with contextlib.suppress(OSError):
        flag.unlink()

    def run() -> None:
        while not getattr(server, "should_exit", False):
            if supervisor_pid is not None and str(os.getppid()) != supervisor_pid:
                logging.getLogger("clcvision").warning("watchdog exited; releasing the station for recovery")
                server.should_exit = True  # type: ignore[attr-defined]
                return
            if flag.exists():
                with contextlib.suppress(OSError):
                    flag.unlink()
                logging.getLogger("clcvision").warning("stop requested by the watchdog")
                server.should_exit = True  # type: ignore[attr-defined]
                return
            time.sleep(0.5)

    threading.Thread(target=run, name="clcv-stop-watch", daemon=True).start()


if __name__ == "__main__":
    sys.exit(main())
