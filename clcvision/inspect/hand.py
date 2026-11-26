"""RH / LH and the visible side of a mirror-twin part, decided once for Identify, the wizard and Drawing compare
(lane HAND, 2026-11-26).

Why one module: Inspect > Identify, the one-click program wizard and Drawing compare each lined the drawings up and
decided the hand their own way, and on the real black RH arch panel on the live station they disagreed (Identify
"unknown", the wizard "PT01356768 LH", the compare "LH, NG"). They now use the same three steps:

1. part_mask(image, region): the part inside the drawn area. GrabCut seeded by the area's polygon, with a wide ring
   (30 % of the area's size) of background round it as context - with the old 8 % ring the dark cabinet behind the
   part's concave edge was taken for part (overlap with the true outline 0.71 -> 0.86 on the live pictures). A mask
   that fills its area or runs along its border is reported as loose (the area was drawn far too wide to tell part
   from background), never silently used as the part's outline.
2. hypotheses(...): each twin lined up on its own (cad.register), AND each twin turned over from the other's pose
   (auto_cad.twin_pose). A flat part seen from its B side has its twin's A-side outline, so both sides of both hands
   are tried - the picked RH part once lined up at its A side and the decision never saw RH-B (QA4, live).
3. decide(...): text on the part first (the label's part number, or its RH / LH word), then - among the hypotheses
   whose outline fits (within OUTLINE_BAND of the best) - the inside of the part (ribs, clip towers: rendered creases
   against the picture's creases, auto_cad.structure_score) when it separates the hands by STRUCTURE_MARGIN. The
   outline alone never names a hand (mirror twins have mirror outlines). A user's pick is ALWAYS used: the decision
   then only picks the side of the picked drawing and says plainly when the station would have answered otherwise.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import cv2
import numpy as np

from ..cad.model import CadModel, mirror_axis
from ..cad.register import RegistrationError
from ..cad.register import register as _register
from . import auto_cad

MASK_MARGIN = 0.30          # background ring round the drawn area that GrabCut learns the background from
MASK_SIDE = 420             # GrabCut work size (px on the long side of the crop)
LOOSE_FILL = 0.90           # a mask covering this share of its drawn area: the area is mostly part or mostly furniture
LOOSE_BORDER = 0.45         # ... or this share of the mask's outline runs along the drawn area's border
OUTLINE_BAND = 0.06         # hypotheses whose outline overlap is within this of the best one compete on the inside
STRUCTURE_MARGIN = 0.04     # the inside (ribs, towers) must separate the hands by this much (auto_cad's margin)
STRUCTURE_MIN = 0.05
PICK_MIN_IOU = 0.6          # a picked drawing that lines up worse than this "does not line up"
DRAW_CLOSER = "Draw the area closer round the part"


class HandError(ValueError):
    """The part could not be lined up (a picked drawing, or nothing at all)."""

    def __init__(self, message: str, station: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.station = station


def _fill_largest(m: np.ndarray, fill: bool = True) -> np.ndarray:
    n, lab, st, _ = cv2.connectedComponentsWithStats((m > 0).astype(np.uint8))
    if n <= 1:
        return np.zeros_like(m)
    i = 1 + int(np.argmax(st[1:, cv2.CC_STAT_AREA]))
    one = (lab == i).astype(np.uint8) * 255
    if not fill:
        return one
    cs, _ = cv2.findContours(one, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    out = np.zeros_like(one)
    cv2.drawContours(out, cs, -1, 255, -1)
    return out


def border_share(mask: np.ndarray, region: Any) -> float:
    """Share of the mask's outline that runs along the border of the polygon 'region' (within 1.2 % of its size)."""
    if region is None or len(region) < 3 or not mask.any():
        return 0.0
    rp = np.asarray(region, np.float64).reshape(-1, 2).astype(np.float32)
    side = float(max(np.ptp(rp, axis=0)))
    cs, _ = cv2.findContours((mask > 0).astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not cs:
        return 0.0
    pts = max(cs, key=cv2.contourArea).reshape(-1, 2).astype(np.float64)
    pts = pts[:: max(1, len(pts) // 400)]
    d = np.array([abs(cv2.pointPolygonTest(rp, (float(x), float(y)), True)) for x, y in pts])
    return float((d < 0.012 * side + 2.0).mean()) if len(d) else 0.0


def part_mask(image: np.ndarray, region: Any, *, margin: float = MASK_MARGIN,
              side: int = MASK_SIDE, iterations: int = 5,
              fill_holes: bool = True) -> tuple[np.ndarray, dict[str, Any]]:
    """Full-frame uint8 mask (0 / 255) of the part inside the drawn polygon 'region' and facts about it:
    {method, share (of the area), border (share of the outline along the area's border), loose, why, ms}.
    fill_holes=False keeps openings inside the part (Drawing compare looks for the mounting holes)."""
    t0 = time.perf_counter()
    bgr = image if image.ndim == 3 else cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    h, w = bgr.shape[:2]
    p = np.asarray(region, np.float64).reshape(-1, 2)
    x0, y0 = p.min(axis=0)
    x1, y1 = p.max(axis=0)
    mx, my = int(margin * (x1 - x0)) + 4, int(margin * (y1 - y0)) + 4
    cx0, cy0 = int(max(0, x0 - mx)), int(max(0, y0 - my))
    cx1, cy1 = int(min(w, x1 + mx)), int(min(h, y1 + my))
    crop = bgr[cy0:cy1, cx0:cx1]
    k = min(1.0, side / float(max(1, crop.shape[1], crop.shape[0])))
    small = cv2.resize(crop, (max(8, int(crop.shape[1] * k)), max(8, int(crop.shape[0] * k))),
                       interpolation=cv2.INTER_AREA)
    gc = np.full(small.shape[:2], cv2.GC_BGD, np.uint8)
    cv2.fillPoly(gc, [np.rint((p - [cx0, cy0]) * k).astype(np.int32)], cv2.GC_PR_FGD)
    out = np.zeros((h, w), np.uint8)
    info: dict[str, Any] = {"method": "grabcut", "margin": margin}
    if (gc == cv2.GC_PR_FGD).sum() < 64 or (gc == cv2.GC_BGD).sum() < 64:
        info.update(share=0.0, border=0.0, loose=True, why="the drawn area is too small or covers the whole picture",
                    ms=round((time.perf_counter() - t0) * 1000.0, 1))
        return out, info
    cv2.setRNGSeed(12345)
    try:
        cv2.grabCut(small, gc, None, np.zeros((1, 65)), np.zeros((1, 65)), iterations, cv2.GC_INIT_WITH_MASK)
    except cv2.error as exc:          # pragma: no cover - degenerate colour models
        info.update(share=0.0, border=0.0, loose=True, why=f"the part could not be separated ({exc})",
                    ms=round((time.perf_counter() - t0) * 1000.0, 1))
        return out, info
    fg = ((gc == cv2.GC_FGD) | (gc == cv2.GC_PR_FGD)).astype(np.uint8) * 255
    fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    fg = _fill_largest(fg, fill_holes)
    out[cy0:cy1, cx0:cx1] = cv2.resize(fg, (crop.shape[1], crop.shape[0]), interpolation=cv2.INTER_NEAREST)
    keep = np.zeros_like(out)
    cv2.fillPoly(keep, [np.rint(p).astype(np.int32)], 255)
    out = cv2.bitwise_and(out, keep)
    area = float((keep > 0).sum()) or 1.0
    share = float((out > 0).sum()) / area
    border = border_share(out, p)
    why = ""
    if share < 0.01:
        why = "nothing in the drawn area stands out from the background"
    elif share > LOOSE_FILL:
        why = "the part fills the whole drawn area, or the area holds mostly furniture"
    elif border > LOOSE_BORDER:
        why = (f"what stands out runs along the drawn line for {100 * border:.0f} % of its outline - the area holds "
               "more than the part")
    info.update(share=round(share, 4), border=round(border, 3), loose=bool(why), why=why,
                ms=round((time.perf_counter() - t0) * 1000.0, 1))
    return out, info


def mask_box(mask: np.ndarray, pad: int = 10) -> tuple[int, int, int, int]:
    ys, xs = np.nonzero(mask)
    h, w = mask.shape[:2]
    if not len(xs):
        return (0, 0, w, h)
    return (max(0, int(xs.min()) - pad), max(0, int(ys.min()) - pad), min(w, int(xs.max()) + pad),
            min(h, int(ys.max()) + pad))


# ------------------------------------------------------------------------------------------------ hypotheses
def _cand(model: CadModel, reg: Any, source: str) -> dict[str, Any]:
    return {"part_number": model.part_number, "hand": model.hand or "", "model": model, "pose": reg.pose,
            "iou": float(reg.iou), "edge_fit_px": float(reg.edge_fit_px) if np.isfinite(reg.edge_fit_px) else None,
            "side": auto_cad.side_of(model, reg.pose), "source": source}


def hypotheses(image: np.ndarray, mask: np.ndarray, box: tuple[int, int, int, int], models: list[CadModel], *,
               focal: float, start_poses: dict[str, Any] | None = None, fast: bool = False,
               check: Callable[[], None] | None = None,
               progress: Callable[[float, str], None] | None = None,
               min_start_iou: float = 0.0,
               register_fn: Callable[..., Any] | None = None) -> list[dict[str, Any]]:
    """Both sides of every drawing in 'models' (a mirror pair, or one drawing) lined up with the part: each on its
    own (from its start pose when one is given, else a view search) and each turned over from its twin's pose.
    One hypothesis per (part number, side), the best outline overlap kept. Raises HandError when nothing lines up.
    A start pose whose refined fit overlaps less than 'min_start_iou' is dropped for the full view search (lane
    SPEED3's rule in Drawing compare)."""
    say = progress or (lambda f, t: None)
    register = register_fn or _register
    own: dict[str, Any] = {}
    errors: dict[str, str] = {}
    started: set[str] = set()
    starts = start_poses or {}
    # a twin without a start pose whose partner has one is only turned over from the partner (lane SPEED3's quick
    # compare: no second view search)
    turn_only = {m.part_number for m in models if starts and m.part_number not in starts
                 and any(o.part_number in starts for o in models if o is not m)}
    for i, m in enumerate(models):
        if m.part_number in turn_only:
            continue
        say(0.1 + 0.4 * i / max(1, len(models)), f"Lining up drawing {m.part_number} {m.hand or ''}".strip())
        hint = starts.get(m.part_number)
        reg = None
        if hint is not None:
            try:
                reg = register(image, m, box, focal=focal, hint=hint, mask=mask, fast=fast, check=check)
            except RegistrationError:
                reg = None
            if reg is not None and reg.iou < min_start_iou:
                reg = None
            elif reg is not None:
                started.add(m.part_number)
        if reg is None:
            try:
                reg = register(image, m, box, focal=focal, mask=mask, fast=fast, check=check)
            except RegistrationError as exc:
                errors[m.part_number] = str(exc)
                continue
        own[m.part_number] = reg
    cands = [_cand(m, own[m.part_number], "from the start pose" if m.part_number in started else "lined up on its own")
             for m in models if m.part_number in own]
    if len(models) > 1:
        for a in models:
            if a.part_number not in own:
                continue
            for b in models:
                if b is a:
                    continue
                axis = mirror_axis(a, b)
                say(0.6, f"Turning {b.part_number} {b.hand or ''} over onto {a.part_number}'s outline".strip())
                hint = auto_cad.twin_pose(own[a.part_number].pose, a, axis if axis is not None else 1)
                try:
                    reg = register(image, b, box, focal=focal, hint=hint, mask=mask, fast=fast, check=check)
                except RegistrationError:
                    continue
                cands.append(_cand(b, reg, f"turned over from {a.part_number}"))
    best: dict[tuple[str, str], dict[str, Any]] = {}
    for c in cands:
        key = (c["part_number"], c["side"])
        if key not in best or c["iou"] > best[key]["iou"]:
            best[key] = c
    out = sorted(best.values(), key=lambda c: -c["iou"])
    for c in out:
        c["started"] = c["part_number"] in started       # its own fit came from the given start pose
    if not out:
        why = "; ".join(f"{k}: {v}" for k, v in errors.items()) or "no drawing lines up"
        raise HandError(f"No drawing lines up with the part ({why}).")
    return out


# ------------------------------------------------------------------------------------------------ decision
def _summary(c: dict[str, Any]) -> dict[str, Any]:
    return {"part_number": c["part_number"], "hand": c["hand"], "side": c["side"], "iou": round(c["iou"], 4),
            "structure": round(float(c.get("structure", 0.0)), 4), "source": c.get("source"),
            "pose": c["pose"].to_dict()}


def _name(c: dict[str, Any]) -> str:
    return f"{c['part_number']} {c['hand']}".strip()


def score(image: np.ndarray, cands: list[dict[str, Any]], *, work_width: int = 640, fast: bool = False) -> None:
    """Adds 'structure' to every hypothesis: its rendered creases (ribs, towers) against the picture's."""
    h, w = image.shape[:2]
    scale = min(1.0, work_width / float(w))
    auto_cad.shade_many([(c["model"], c["pose"], (w, h), scale, fast) for c in cands])
    for c in cands:
        if "structure" not in c:
            c["structure"] = float(auto_cad.structure_score(image, auto_cad.shade(c["model"], c["pose"], (w, h),
                                                                                   scale, fast=fast)))


def station_decision(cands: list[dict[str, Any]], texts: list[str] | None = None) -> dict[str, Any]:
    """The station's own answer from scored hypotheses (no pick): see the module text."""
    ev: list[str] = []
    best_iou = max(c["iou"] for c in cands)
    fit = [c for c in cands if c["iou"] >= best_iou - OUTLINE_BAND]
    told = auto_cad.text_evidence(texts or [], cands)
    hands = {c["part_number"] for c in cands}
    if told:
        pn = next(iter(told))
        mine = [c for c in cands if c["part_number"] == pn]
        mine.sort(key=lambda c: (c in fit, c["structure"], c["iou"]), reverse=True)
        chosen = mine[0]
        ev.append(told[pn][0].upper() + told[pn][1:] + ".")
        return {"chosen": chosen, "confident": True, "decided_by": "label", "evidence": ev}
    fit.sort(key=lambda c: -c["structure"])
    top = fit[0]
    rivals = [c for c in fit if c["part_number"] != top["part_number"]]
    if len(hands) == 1:
        ev.append(f"Only drawing {top['part_number']} is on file for this part.")
        return {"chosen": top, "confident": True, "decided_by": "single", "evidence": ev}
    if rivals:
        r = rivals[0]
        gap = top["structure"] - r["structure"]
        if gap >= STRUCTURE_MARGIN and top["structure"] > STRUCTURE_MIN:
            ev.append(f"The inside of the part (ribs, clip towers) matches {_name(top)} seen from side {top['side']} "
                      f"(match {top['structure']:.2f} against {r['structure']:.2f} for {_name(r)} from side "
                      f"{r['side']}; both outlines fit: {top['iou']:.2f} and {r['iou']:.2f}).")
            return {"chosen": top, "confident": True, "decided_by": "structure", "evidence": ev}
        ev.append(f"{top['hand'] or top['part_number']} or {r['hand'] or r['part_number']} cannot be told from this "
                  f"view: the inside of the part matches both about equally ({top['structure']:.2f} against "
                  f"{r['structure']:.2f}) and {auto_cad.OUTLINE_ONLY} (the outlines are mirror images). Zoom in on "
                  "the label or check the hand by eye.")
        return {"chosen": top, "confident": False, "decided_by": "none", "evidence": ev}
    # only one hand's outline fits: the other hand, turned over, did not line up as well - an outline lean only
    other = max((c for c in cands if c["part_number"] != top["part_number"]), key=lambda c: c["iou"])
    ev.append(f"The outline leans to {_name(top)} (overlap {top['iou']:.2f} against {other['iou']:.2f} for "
              f"{_name(other)}), but {auto_cad.OUTLINE_ONLY}: mirror twins have mirror outlines. Zoom in on the "
              "label or check the hand by eye.")
    return {"chosen": top, "confident": False, "decided_by": "outline", "evidence": ev}


def decide(image: np.ndarray, cands: list[dict[str, Any]], *, texts: list[str] | None = None,
           pick: str | None = None, picked_by: str | None = None, fast: bool = False) -> dict[str, Any]:
    """Part number, hand and side from the hypotheses (see the module text). With 'pick' the picked drawing is the
    answer whatever the station thinks; it must line up (else HandError carrying the station's answer)."""
    score(image, cands, fast=fast)
    st = station_decision(cands, texts)
    sc = st["chosen"]
    station = {"part_number": sc["part_number"], "hand": sc["hand"], "side": sc["side"],
               "confident": st["confident"], "decided_by": st["decided_by"], "evidence": list(st["evidence"])}
    scores = [_summary(c) for c in cands]
    if not pick:
        return {"part_number": sc["part_number"], "hand": sc["hand"], "side": sc["side"],
                "confident": st["confident"], "decided_by": st["decided_by"], "evidence": st["evidence"],
                "chosen": sc, "station": station, "picked": False, "scores": scores}
    who = picked_by or "the user"
    mine = [c for c in cands if c["part_number"] == pick]
    if not mine or max(c["iou"] for c in mine) < PICK_MIN_IOU:
        got = f" (best outline overlap {max(c['iou'] for c in mine):.2f})" if mine else ""
        say = (f"the station would say {station['part_number']} {station['hand']}".strip()
               + ("" if station["confident"] else ", not sure"))
        raise HandError(f"The picked part {pick} does not line up with the part in the picture{got}: {say}. Pick "
                        f"{station['part_number']}, or draw the area round the part again.", station)
    best_iou = max(c["iou"] for c in cands)
    mine.sort(key=lambda c: (c["iou"] >= best_iou - OUTLINE_BAND, c["structure"], c["iou"]), reverse=True)
    chosen = mine[0]
    ev = [f"Picked by {who}: {_name(chosen)}, seen from side {chosen['side']} (outline {chosen['iou']:.2f}, "
          f"inside {chosen['structure']:.2f})."]
    if station["part_number"] != pick:
        ev.append(f"The station on its own would have said {station['part_number']} {station['hand']}".strip()
                  + (" (sure: " if station["confident"] else " (not sure: ") + " ".join(station["evidence"])[:300]
                  + ")")
    return {"part_number": chosen["part_number"], "hand": chosen["hand"], "side": chosen["side"], "confident": True,
            "decided_by": "pick", "evidence": ev, "chosen": chosen, "station": station, "picked": True,
            "picked_by": who, "scores": scores}


def models_of(lib: Any, part_number: str) -> list[CadModel]:
    """The drawing and its mirror twin from the CAD library (twin = same size, a mirror axis between them)."""
    first = lib.get(part_number)
    out = [first]
    for pn in lib.part_numbers():
        if pn == part_number:
            continue
        try:
            m = lib.get(pn)
        except Exception:  # noqa: BLE001 - a broken drawing is skipped
            continue
        if abs(m.extent_mm - first.extent_mm) <= 0.02 * first.extent_mm and mirror_axis(first, m) is not None:
            out.append(m)
            break
    return out
