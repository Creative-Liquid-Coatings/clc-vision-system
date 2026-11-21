"""Command line: python -m clcvision <command>

  serve         run the web app + runtime (default)          --port 8780 --host 127.0.0.1
  import-legacy import an export of the legacy app             <export dir>
  seed-demo     create the demo program + synthetic image sets (idempotent)
  check         self-check: drivers, cameras, programs, audit chain
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

from . import __version__
from .config import Settings
from .runtime.power import disable_power_throttling


def _settings(args: argparse.Namespace) -> Settings:
    if getattr(args, "data", None):
        os.environ["CLCV_DATA"] = args.data
    if getattr(args, "port", None):
        os.environ["CLCV_PORT"] = str(args.port)
    if getattr(args, "host", None):
        os.environ["CLCV_HOST"] = args.host
    return Settings.load()


def cmd_serve(args: argparse.Namespace) -> int:
    from .app_context import build_runtime
    from .web.app import create_app, serve

    settings = _settings(args)
    if disable_power_throttling():          # Windows EcoQoS made the station 3-5x slower (runtime/power.py)
        logging.getLogger("clcvision").info("Windows power throttling disabled for the station process")
    rt = build_runtime(settings)
    try:
        from .acquisition.registry import dev_cameras_enabled
        if not args.no_seed and dev_cameras_enabled():      # demo content on development instances only
            from .seed import seed_demo
            summary = seed_demo(rt.ctx)
            logging.getLogger("clcvision").info("demo seed: %s", summary.get("status"))
        app = create_app(rt.ctx, version=__version__)
        rt.start()
        logging.getLogger("clcvision").info("CLC Vision %s on http://%s:%s (data %s)", __version__, settings.host,
                                            settings.port, settings.data_dir)
        serve(app, host=settings.host, port=settings.port)
    finally:
        rt.stop()
    return 0


def cmd_import_legacy(args: argparse.Namespace) -> int:
    from .app_context import build_runtime
    from .importer import import_legacy

    rt = build_runtime(_settings(args))
    try:
        rep = import_legacy(Path(args.export_dir), rt.ctx.library, rt.ctx.programs, rt.ctx.audit)
    finally:
        rt.stop()
    print(json.dumps({"images": rep["images"], "programs": rep["programs"]}, indent=1))
    return 0


def cmd_seed(args: argparse.Namespace) -> int:
    from .app_context import build_runtime
    from .seed import seed_demo

    rt = build_runtime(_settings(args))
    try:
        print(json.dumps(seed_demo(rt.ctx), indent=1, default=str))
    finally:
        rt.stop()
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    from .app_context import build_runtime

    rt = build_runtime(_settings(args))
    try:
        ctx = rt.ctx
        out = {
            "drivers": [d.__dict__ for d in ctx.fleet.drivers()],
            "bindings": [b.__dict__ for b in ctx.fleet.bindings()],
            "programs": [(p.number, p.revision, p.state, p.name) for p in ctx.programs.list()],
            "station": ctx.station.status(),
            "audit": ctx.audit.verify_chain(),
        }
    finally:
        rt.stop()
    print(json.dumps(out, indent=1, default=str))
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="clcvision", description="CLC Vision System (next)")
    p.add_argument("--data", help="data directory (default CLCV_DATA or config default)")
    sub = p.add_subparsers(dest="cmd")
    s = sub.add_parser("serve")
    s.add_argument("--port", type=int)
    s.add_argument("--host")
    s.add_argument("--no-seed", action="store_true", help="do not create the demo program")
    i = sub.add_parser("import-legacy")
    i.add_argument("export_dir")
    sub.add_parser("seed-demo")
    sub.add_parser("check")
    args = p.parse_args(argv)
    handlers = {"serve": cmd_serve, None: cmd_serve, "import-legacy": cmd_import_legacy, "seed-demo": cmd_seed,
                "check": cmd_check}
    if args.cmd is None:
        args.port = args.host = None
        args.no_seed = False
    return handlers[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
