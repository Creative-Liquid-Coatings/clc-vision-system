"""One-click full program - drive the PTZ camera through the planned shots (lane AUTO, 2026-11-25).

For each shot of the plan (autoroute.plan_route), in route order: move (pan / tilt / zoom, wait until the picture is
still and the read-back is on target), focus (autofocus until two frames agree, or a downward focus bracket when the
camera has no autofocus), grab, hand the close-up over (on_shot), and check for Cancel between shots. The start pose
(including autofocus on/off) is restored at the end, also after a cancel or an error.
"""
from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable
from typing import Any

import numpy as np

log = logging.getLogger(__name__)


def capture_shots(ptz: Any, plan: dict[str, Any], *, check: Callable[[], None] | None = None,
                  on_shot: Callable[[dict[str, Any], np.ndarray, dict[str, Any]], None] | None = None,
                  progress: Callable[[float, str], None] | None = None, focus: str = "auto",
                  restore: bool = True, timeout_s: float = 15.0) -> dict[str, Any]:
    """Capture every shot; returns {"shots": [{id, image, pose, settle_ms, focus, sharpness, elapsed_ms}], ...}."""
    start = ptz.pose()
    ranges = ptz.ranges()
    fr = ranges.get("focus") or {}
    has_af = bool(fr.get("auto_capable"))
    shots = plan.get("shots") or []
    out: list[dict[str, Any]] = []
    t_all = time.perf_counter()
    try:
        for i, shot in enumerate(shots):
            if check is not None:
                check()
            if progress is not None:
                progress(i / max(1, len(shots)), f"Shot {i + 1} of {len(shots)}: {', '.join(shot.get('names') or [])}")
            t0 = time.perf_counter()
            mv = ptz.move(pan=shot["pan"], tilt=shot["tilt"], zoom=shot["zoom"], wait=True, timeout_s=timeout_s)
            t_move = (time.perf_counter() - t0) * 1000.0
            curve: list[Any] = []
            if focus == "bracket" and fr:
                centre = float(ptz.pose().get("focus") or fr.get("default") or 0.0)
                frame, sharp, fval, curve = ptz.focus_bracket(centre, 400.0, 5, overshoot=300.0)
            elif focus != "none" and has_af:
                frame, sharp = ptz.autofocus_frame()
                fval = ptz.pose().get("focus")
            else:
                frame = mv.frame if mv.frame is not None else ptz.grab()
                sharp, fval = float("nan"), ptz.pose().get("focus")
            img = np.ascontiguousarray(frame.image)
            pose = ptz.pose()
            info = {"id": shot["id"], "order": shot.get("order", i + 1), "pose": pose, "settled": bool(mv.settled),
                    "settle_ms": round(float(mv.settle_ms), 1), "move_ms": round(t_move, 1),
                    "focus": fval, "sharpness": None if math.isnan(sharp) else round(float(sharp), 2),
                    "focus_curve": curve, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    "frame_meta": dict(getattr(frame, "meta", {}) or {})}
            if on_shot is not None:
                on_shot(shot, img, info)
            out.append({**info, "image": img})
    finally:
        if restore:
            try:
                ptz.move(pan=start.get("pan"), tilt=start.get("tilt"), zoom=start.get("zoom"),
                         autofocus=start.get("autofocus") if start.get("autofocus") is not None else None,
                         wait=True, timeout_s=timeout_s)
            except Exception as exc:  # noqa: BLE001 - restoring must not hide the real error
                log.warning("auto capture: could not restore the start pose: %s", exc)
    return {"shots": out, "elapsed_s": round(time.perf_counter() - t_all, 2), "start": start}
