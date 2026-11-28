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

# lane LABEL (2026-11-28, live HD Camera at zoom 15068 on the label): after a long zoom the autofocus needs 0.6-1.2 s.
# The first frame after the move had sharpness 513 (focus read-back 2554), the settled ones 16 500-18 200 (focus
# 2243-2268). The old "two frames agree in sharpness" test passes on two equally blurred frames (58.8 / 58.8 in the
# failed build at 14:43), so the close-up and the focus learned for run time (4078: sharpness 53, nothing readable)
# were taken while the autofocus was still hunting. settle_autofocus waits until the focus read-back has stopped and
# no sharper frame came for AF_STILL_S, at most AF_PATIENCE_S, and keeps the sharpest frame and its focus.
AF_PATIENCE_S = 3.0        # longest extra wait for the autofocus after the move
AF_STILL_S = 0.5           # focus read-back unchanged and no sharper frame for this long: the autofocus has settled
AF_MIN_GRABS = 3
AF_KEEP_LAST = 0.9         # the newest frame is kept when it is at least this sharp vs the sharpest seen
# A label close-up must show printed letters (labelread.letter_height): when it does not after the autofocus, a manual
# focus sweep (coarse +-LABEL_SWEEP_SPAN in LABEL_SWEEP_STEPS, then +-200 in 5) looks for the sharp focus.
LABEL_MIN_LETTER_PX = 8.0
# lane LABEL (2026-11-28): the label close-up is planned for LABEL_LETTER_PX letters, but the PTZ model's focal length is
# extrapolated past its last calibrated zoom and is too low there (live HD Camera: planned 18 px, the close-up at zoom
# 15068 showed 24 px; 13700 -> 15 px, 14600 -> 20 px). When the first close-up's letters are above LABEL_LETTER_MAX the
# zoom is lowered and the shot retaken (secant on the measured letter heights, at most LABEL_ZOOM_TRIES), kept only when
# the label still reads with letters >= LABEL_LETTER_MIN; the plan's shot takes the new zoom (later rounds + program).
LABEL_LETTER_PX = 18.0
LABEL_LETTER_MIN = 15.0
LABEL_LETTER_MAX = 21.0
LABEL_ZOOM_SLOPE = 0.0003      # d ln(letter px) / d zoom unit, the first guess (live 13700-15500: 0.00033)
LABEL_ZOOM_TRIES = 3
LABEL_SWEEP_SPAN = 2400.0
LABEL_SWEEP_STEPS = 9


def _sharp(img: np.ndarray) -> float:
    from ..ptz.control import sharpness
    return float(sharpness(img))


def settle_autofocus(ptz: Any, frame: Any, sharp: float, *, patience_s: float = AF_PATIENCE_S,
                     still_s: float = AF_STILL_S) -> tuple[Any, float, Any, dict[str, Any]]:
    """(frame, sharpness, focus, info) once the camera's autofocus has settled (see AF_* above)."""
    clock = getattr(ptz, "_clock", None)
    clock = clock if callable(clock) else time.perf_counter
    t0 = clock()
    focus = ptz.pose().get("focus")
    best = (frame, float(sharp), focus)
    last = (frame, float(sharp), focus)
    t_focus = t_best = t0
    grabs = 0
    while clock() - t0 < patience_s:
        nxt = ptz.grab()
        s = _sharp(nxt.image)
        f = ptz.pose().get("focus")
        now = clock()
        grabs += 1
        if f != last[2]:
            t_focus = now
        last = (nxt, s, f)
        if s > best[1] * 1.02:
            best, t_best = (nxt, s, f), now
        if grabs >= AF_MIN_GRABS and now - t_focus >= still_s and now - t_best >= still_s:
            break
    keep = last if last[1] >= AF_KEEP_LAST * best[1] else best
    return keep[0], keep[1], keep[2], {"af_wait_ms": round((clock() - t0) * 1000.0, 1), "af_grabs": grabs,
                                       "af_best": round(best[1], 2), "af_first": round(float(sharp), 2)}


def label_letters(img: np.ndarray) -> float | None:
    """Height (px) of the printed letters of the largest label in a close-up, None when no label / no letters."""
    import cv2

    from ..tools.labelread import letter_height
    from ..tools.text import find_labels, upright
    g = img if img.ndim == 2 else cv2.cvtColor(img[..., :3], cv2.COLOR_BGR2GRAY)
    if g.dtype != np.uint8:
        g = cv2.convertScaleAbs(g, alpha=255.0 / max(1.0, float(g.max())))
    regs = [r for r in find_labels(g, 40.0, 4) if r.length <= 4.5 * max(r.width, 1.0)]
    if not regs:
        return None
    reg = max(regs, key=lambda r: r.length * r.width)
    lp, _n = letter_height(upright(g, reg, 0, 2.0))
    return lp


def label_readable(img: np.ndarray) -> tuple[bool, float | None, str]:
    """(readable, letter px, what was read): the label's code decodes or a field of its print reads (label.read's
    reader). Live 2026-11-28: a frame still blurred by the autofocus measured '8 px letters' but read nothing; the
    sharp ones read the code and part number, hand and colour name."""
    import cv2

    from ..tools import labelfields as lf
    from ..tools.labelread import read_label
    g = img if img.ndim == 2 else cv2.cvtColor(img[..., :3], cv2.COLOR_BGR2GRAY)
    if g.dtype != np.uint8:
        return False, None, ""
    seen = read_label(g, {"min_label_px": 40.0, "read_code": True, "formats": ["DataMatrix", "QRCode", "Code128"],
                          "min_letter_px": LABEL_MIN_LETTER_PX, "char_height_px": 30.0, "timeout_s": 8.0, "psm": 6,
                          "expected": [], "not_judged": list(lf.VARYING)})
    vals = {k: v[0] for k, v in (seen.get("values") or {}).items() if v}
    what = ", ".join(f"{k} {v}" for k, v in vals.items() if not k.startswith("code_"))[:160]
    return bool(vals), seen.get("letter_px"), what


def label_refocus(ptz: Any, fval: Any, fr: dict[str, Any]) -> tuple[Any, float, Any, list[Any], float | None]:
    """Manual focus sweep for a label close-up without readable letters: coarse around fval, then fine round the
    sharpest step (focus_bracket: always approached from above). Returns (frame, sharpness, focus, curve, letters)."""
    lo, hi = float(fr.get("min", 0.0)), float(fr.get("max", 16383.0))
    centre = float(fval) if fval is not None else float(fr.get("default") or (lo + hi) / 2.0)
    span = min(LABEL_SWEEP_SPAN, (hi - lo) / 2.0)
    centre = min(max(centre, lo + span), hi - span)
    frame, sharp, focus, curve = ptz.focus_bracket(centre, span, LABEL_SWEEP_STEPS, overshoot=300.0)
    frame2, sharp2, focus2, curve2 = ptz.focus_bracket(float(focus), 200.0, 5, overshoot=300.0)
    if sharp2 >= sharp:
        frame, sharp, focus = frame2, sharp2, focus2
    return frame, sharp, focus, list(curve) + list(curve2), label_readable(np.ascontiguousarray(frame.image))


def label_zoom(ptz: Any, shot: dict[str, Any], letters: float, *, timeout_s: float = 15.0,
               check: Callable[[], None] | None = None) -> dict[str, Any]:
    """Lower a label close-up's zoom until its letters are about LABEL_LETTER_PX tall (see LABEL_LETTER_MAX). Returns
    {frame, sharpness, focus, zoom, letters_px, read, zoom_before, letters_before, trace}; frame None = keep the first
    close-up (the camera is then back at its zoom, focused)."""
    z0 = float(shot["zoom"])
    pts = [(z0, float(letters))]
    trace: list[dict[str, Any]] = [{"zoom": int(z0), "letters_px": round(float(letters), 1), "readable": True}]
    best: dict[str, Any] | None = None
    zr = (ptz.ranges().get("zoom") or {})
    zlo = float(zr.get("min", 0.0))
    for _ in range(LABEL_ZOOM_TRIES):
        if check is not None:
            check()
        if len(pts) >= 2 and pts[-1][1] > 0 and pts[-2][1] > 0 and pts[-1][0] != pts[-2][0]:
            k = (math.log(pts[-1][1]) - math.log(pts[-2][1])) / (pts[-1][0] - pts[-2][0])
            k = k if k > 1e-5 else LABEL_ZOOM_SLOPE
        else:
            k = LABEL_ZOOM_SLOPE
        z_ref, l_ref = max(pts, key=lambda p: p[0]) if len(pts) == 1 else pts[-1]
        z = max(zlo, z_ref + math.log(LABEL_LETTER_PX / l_ref) / k)
        if any(abs(z - pz) < 50 for pz, _ in pts):
            break
        ptz.move(pan=shot["pan"], tilt=shot["tilt"], zoom=int(round(z)), wait=True, timeout_s=timeout_s)
        frame, sharp = ptz.autofocus_frame()
        frame, sharp, fval, _af = settle_autofocus(ptz, frame, sharp)
        ok, lp, what = label_readable(np.ascontiguousarray(frame.image))
        trace.append({"zoom": int(round(z)), "letters_px": None if lp is None else round(float(lp), 1), "readable": ok,
                      "focus": fval})
        if lp is None:
            break
        pts.append((z, float(lp)))
        if ok and LABEL_LETTER_MIN <= lp <= LABEL_LETTER_MAX:
            best = {"frame": frame, "sharpness": sharp, "focus": fval, "zoom": int(round(z)), "letters_px": float(lp),
                    "read": what}
            break
    if best is None:                                  # back to the planned zoom, focused, for the first close-up's pose
        ptz.move(pan=shot["pan"], tilt=shot["tilt"], zoom=int(round(z0)), wait=True, timeout_s=timeout_s)
        frame, sharp = ptz.autofocus_frame()
        settle_autofocus(ptz, frame, sharp)
        return {"frame": None, "trace": trace}
    return {**best, "zoom_before": int(z0), "letters_before": float(letters), "trace": trace}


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
            af_info: dict[str, Any] = {}
            if focus == "bracket" and fr:
                centre = float(ptz.pose().get("focus") or fr.get("default") or 0.0)
                frame, sharp, fval, curve = ptz.focus_bracket(centre, 400.0, 5, overshoot=300.0)
            elif focus != "none" and has_af:
                frame, sharp = ptz.autofocus_frame()
                frame, sharp, fval, af_info = settle_autofocus(ptz, frame, sharp)
            else:
                frame = mv.frame if mv.frame is not None else ptz.grab()
                sharp, fval = float("nan"), ptz.pose().get("focus")
            img = np.ascontiguousarray(frame.image)
            label_info: dict[str, Any] = {}
            if (shot.get("kind") == "label" or "label" in (shot.get("sites") or [])) and focus != "none":
                # lane LABEL: the label close-up must show readable letters; else sweep the focus by hand
                ok, lp, what = label_readable(img)
                label_info = {"readable": ok, "letters_px": lp, "read": what, "refocused": False}
                if not ok and fr:
                    f2, s2, v2, c2, (ok2, lp2, what2) = label_refocus(ptz, fval, fr)
                    label_info.update({"refocused": True, "focus_before": fval, "letters_px_before": lp,
                                       "sharpness_before": None if math.isnan(sharp) else round(float(sharp), 2)})
                    if ok2 or s2 > (0.0 if math.isnan(sharp) else sharp):
                        frame, sharp, fval, curve = f2, s2, v2, curve + c2
                        img = np.ascontiguousarray(frame.image)
                        label_info.update({"readable": ok2, "letters_px": lp2, "read": what2})
            if label_info and label_info.get("readable") and (label_info.get("letters_px") or 0) > LABEL_LETTER_MAX \
                    and has_af and focus == "auto":
                got = label_zoom(ptz, shot, float(label_info["letters_px"]), timeout_s=timeout_s, check=check)
                label_info["zoom_check"] = got["trace"]
                if got.get("frame") is not None:
                    frame, sharp, fval = got["frame"], got["sharpness"], got["focus"]
                    img = np.ascontiguousarray(frame.image)
                    label_info.update({"readable": True, "letters_px": got["letters_px"], "read": got["read"],
                                       "zoom_before": got["zoom_before"]})
                    shot["zoom"] = int(got["zoom"])
                    shot["label_zoom_note"] = (f"label zoom lowered from {got['zoom_before']} to {shot['zoom']}: "
                                               f"letters {got['letters_before']:.0f} -> {got['letters_px']:.0f} px "
                                               f"(planned {LABEL_LETTER_PX:.0f})")
            pose = ptz.pose()
            info = {"id": shot["id"], "order": shot.get("order", i + 1), "pose": pose, "settled": bool(mv.settled),
                    "settle_ms": round(float(mv.settle_ms), 1), "move_ms": round(t_move, 1),
                    "focus": fval, "sharpness": None if math.isnan(sharp) else round(float(sharp), 2),
                    "focus_curve": curve, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                    "frame_meta": dict(getattr(frame, "meta", {}) or {})}
            if af_info:
                info["autofocus"] = af_info
            if label_info:
                info["label"] = label_info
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
