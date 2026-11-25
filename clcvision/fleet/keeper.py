"""Camera keeper (2026-11-25): keeps the station's bound cameras open.

A vision station owns its cameras. The fleet used to open a bound camera at its first trigger and to close a camera
again after a single picture; in between, other programs on the PC could take it (the original app took the PTZ
camera back two minutes after the station had opened it). The keeper calls fleet.hold_bound() once at start - so
the station opens its cameras before anything else can - and then every INTERVAL_S seconds, which also reopens a
camera that dropped out (unplugged, power cycle, network) as soon as it answers again.

Started by clcvision.web.app.serve() only (the real server), not by test clients.
"""
from __future__ import annotations

import logging
import threading
from typing import Any

log = logging.getLogger(__name__)

INTERVAL_S = 2.0


def start_camera_keeper(ctx: Any, interval_s: float = INTERVAL_S) -> threading.Event | None:
    """Start the keeper thread for ctx.fleet; returns the event that stops it, or None when the fleet cannot hold
    cameras (stand-in fleets of the demo app)."""
    hold = getattr(getattr(ctx, "fleet", None), "hold_bound", None)
    if not callable(hold):
        return None
    stop = threading.Event()

    def run() -> None:
        while True:
            try:
                hold()
            except Exception:  # noqa: BLE001 - one bad pass never ends the keeper
                log.warning("camera keeper pass failed", exc_info=True)
            if stop.wait(interval_s):
                return

    threading.Thread(target=run, name="clcv-camera-keeper", daemon=True).start()
    return stop
