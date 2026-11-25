"""Server entry used by the watchdog: python -m clcvision.ops.serve [--port N] [--host H] [--data DIR] [--no-seed]

Same start as "python -m clcvision serve", plus:
* rotating log files and faulthandler crash dumps in <data_dir>/logs (clcvision.ops.logs);
* a restore staged on the Health page is applied first, before anything opens the database or the camera files;
* the ops services (picture janitor - replaces the older housekeeping thread with the same rules plus the
  "removed by retention" ledger, pins and the size cap - and the daily backup timer);
* the camera keeper opens every bound camera at once, before the web server starts listening;
* exit code 3 = restart requested (restore): the watchdog starts the server again at once.
"""
from __future__ import annotations

import argparse
import contextlib
import logging
import os
import sys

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
    settings = Settings.load()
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
    from ..runtime.power import disable_power_throttling
    from ..web.app import Server, create_app
    from . import get_ops

    if disable_power_throttling():
        lg.info("Windows power throttling disabled for the station process")
    rt = build_runtime(settings)
    rt.housekeeper = None                  # the ops janitor below does this job (one janitor, see module docstring)
    keeper = None
    ops = None
    try:
        from ..acquisition.registry import dev_cameras_enabled
        if not args.no_seed and dev_cameras_enabled():
            from ..seed import seed_demo
            lg.info("demo seed: %s", seed_demo(rt.ctx).get("status"))
        app = create_app(rt.ctx, version=__version__)
        rt.start()
        ops = get_ops(rt.ctx)
        ops.start()
        config = uvicorn.Config(app, host=settings.host, port=settings.port, log_level="info", lifespan="on",
                                timeout_graceful_shutdown=5)
        logs.attach("uvicorn")             # uvicorn's own loggers do not propagate: send them to the log file too
        logs.attach("uvicorn.error")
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
        lg.warning("exiting for a restart: %s", ops.restart_requested)
        return RESTART_EXIT
    return 0


def watch_stop_file(server: object, path: object) -> None:
    """The watchdog asks for an orderly stop by creating logs/server.stop (cameras and database are closed)."""
    import threading
    import time
    from pathlib import Path

    flag = Path(str(path))
    with contextlib.suppress(OSError):
        flag.unlink()

    def run() -> None:
        while not getattr(server, "should_exit", False):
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
