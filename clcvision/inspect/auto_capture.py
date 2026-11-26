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
from collections.abc import Callable, Iterator, Mapping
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


class Round(Mapping):
    """One round of capture_rounds: a read-only mapping (round, overview, overview_info, shots) that is NOT a dict,
    so a JSON writer with a str() fallback (inspect/captures.py _write_json) stores its one-line summary instead of
    every picture as nested lists.

    Lane STABLE (2026-11-25): the builder's report kept capture_rounds' result, pictures included; with 5 rounds on a
    1080p camera that was 19 pictures = a 2.4 GB auto-build.json written with indent (5 min 33 s of the 5 min 39 s
    'Teaching the checks on the close-ups' on the live station) and read again by Save (24 s). The pictures already
    reach the builder through on_shot / on_overview and are saved as captures."""

    def __init__(self, data: dict[str, Any]) -> None:
        self._d = dict(data)

    def __getitem__(self, key: str) -> Any:
        return self._d[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._d)

    def __len__(self) -> int:
        return len(self._d)

    def __str__(self) -> str:
        ov = self._d.get("overview")
        shots = self._d.get("shots") or []
        size = f"{ov.shape[1]}x{ov.shape[0]} overview + " if isinstance(ov, np.ndarray) else ""
        return (f"round {self._d.get('round')}: {size}{len(shots)} close-ups "
                f"({', '.join(str(s.get('id')) for s in shots)}) - pictures saved as captures")

    __repr__ = __str__


def capture_rounds(ptz: Any, plan: dict[str, Any], *, home: dict[str, Any] | None, rounds: int = 5,
                   check: Callable[[], None] | None = None,
                   on_shot: Callable[[int, dict[str, Any], np.ndarray, dict[str, Any]], None] | None = None,
                   on_overview: Callable[[int, np.ndarray, dict[str, Any]], None] | None = None,
                   progress: Callable[[float, str], None] | None = None, focus: str = "auto",
                   timeout_s: float = 15.0) -> dict[str, Any]:
    """Several rounds of the same close-ups of the good part (lane TUNE): round 1 = the plan's close-ups (the stored
    overview is its overview); rounds 2..N first go back to the overview pose (home: pan, tilt, zoom; autofocus when
    the camera has it, as the program's main role runs), take a fresh overview, then every close-up again - so the
    aim and focus repeatability of the camera is in the values the limits are set from. The start pose is restored
    at the end, also after a cancel or an error.

    Returns {"rounds": [Round(round, overview (image or None for round 1), overview_info, shots [...])],
    "shots": round 1's shots, "elapsed_s", "start"}. A Round reads like a dict but is written to JSON as a one-line
    summary (no pictures)."""
    rounds = max(1, int(rounds))
    start = ptz.pose()
    fr = (ptz.ranges().get("focus") or {})
    has_af = bool(fr.get("auto_capable"))
    out: list[dict[str, Any]] = []
    t_all = time.perf_counter()
    try:
        for r in range(rounds):
            ov, ov_info = None, None
            if r > 0:
                if check is not None:
                    check()
                if progress is not None:
                    progress(r / rounds, f"Round {r + 1} of {rounds}: back to the overview")
                if not home or home.get("pan") is None or home.get("tilt") is None:
                    raise ValueError("The overview pose is not known: more rounds need a PTZ overview picture.")
                t0 = time.perf_counter()
                mv = ptz.move(pan=home["pan"], tilt=home["tilt"], zoom=home.get("zoom") or 0.0,
                              autofocus=True if has_af else None, wait=True, timeout_s=timeout_s)
                if has_af and focus != "none":
                    frame, sharp = ptz.autofocus_frame()
                else:
                    frame = mv.frame if mv.frame is not None else ptz.grab()
                    sharp = float("nan")
                ov = np.ascontiguousarray(frame.image)
                ov_info = {"round": r + 1, "pose": ptz.pose(), "settled": bool(mv.settled),
                           "settle_ms": round(float(mv.settle_ms), 1),
                           "sharpness": None if math.isnan(sharp) else round(float(sharp), 2),
                           "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                           "frame_meta": dict(getattr(frame, "meta", {}) or {})}
                if on_overview is not None:
                    on_overview(r + 1, ov, ov_info)

            def prog(f: float, text: str, _r: int = r) -> None:
                if progress is not None:
                    progress((_r + f) / rounds, f"Round {_r + 1} of {rounds}: {text}" if rounds > 1 else text)

            def shot_cb(shot: dict[str, Any], img: np.ndarray, info: dict[str, Any], _r: int = r) -> None:
                if on_shot is not None:
                    on_shot(_r + 1, shot, img, {**info, "round": _r + 1})

            cap = capture_shots(ptz, plan, check=check, on_shot=shot_cb, progress=prog, focus=focus, restore=False,
                                timeout_s=timeout_s)
            out.append(Round({"round": r + 1, "overview": ov, "overview_info": ov_info, "shots": cap["shots"]}))
    finally:
        try:
            ptz.move(pan=start.get("pan"), tilt=start.get("tilt"), zoom=start.get("zoom"),
                     autofocus=start.get("autofocus") if start.get("autofocus") is not None else None,
                     wait=True, timeout_s=timeout_s)
        except Exception as exc:  # noqa: BLE001 - restoring must not hide the real error
            log.warning("auto capture: could not restore the start pose: %s", exc)
    return {"rounds": out, "shots": out[0]["shots"] if out else [], "elapsed_s": round(time.perf_counter() - t_all, 2),
            "start": start}
