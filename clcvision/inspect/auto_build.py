"""One-click full program - teach the checks from the close-ups and build the DRAFT program (lane AUTO, 2026-11-25).

The program (never approved or activated here):

  camera role "main"      the overview: Pan / Tilt / Zoom of the overview pose (+ continuous autofocus), mm units
    locator               locate.cad - the part found by its drawing (both hands), the fixture of everything below
    silhouette            inspect.silhouette - short shot / flash against the drawing's outline
    paint                 color.id on a calm patch of the part
    scratches / spots     surface.scratch / surface.spots on the visible face (only when they pass on the source)
  camera role "shot_NN"   one per planned shot, aimed by the runtime (AimSpec: camera "main", target = the locator
                          + the shot centre in part mm, zoom, autofocus) - the station's aimed-shot support
    shot_NN_at            locate.pattern on the middle of the close-up: takes up the run-time aim scatter
    clip_N                compare.template round the clip (missing / unseated clip = large difference)
    mount_hole_N          presence.area inside the hole (blocked hole = the opening's grey is gone)
    label                 code.read with the expected content (code.find when no code reads on the good part)
    label_text            text.read of the label's printed words (only when a text reader is installed), expected
                          text taught from what was read on the good part (part number, else RH / LH, else a word)

Fixed camera (no PTZ model, no shots): every enabled site whose overview picture scale is enough (detail_ok) gets the
same check on the overview itself (role main, placed with the locator in part mm): clip_N compare.template,
mount_hole_N presence.area, label code.read (+ label_text). Sites without enough detail are left out of the program
and listed with the lens / distance advice of the plan (report "left_out_sites").

Every tool is taught on the GOOD part's pictures, its limits set from the measured values with margins, then the
program is run on the same pictures (verification); a tool that still fails there is left out and listed.
"""
from __future__ import annotations

import math
import re
from typing import Any

import cv2
import numpy as np

from ..engine import TeachError, execute, teach_tool, tool_types
from ..model.program import (
    AimSpec,
    CameraRole,
    Limits,
    Program,
    Reason,
    ROISpec,
    ToolSpec,
)
from ..model.status import ToolStatus, TotalStatus
from ..scan.build import merge_resources
from ..tools.options import with_new_program_options
from .auto_holes import hole_window_ok, refine_holes
from .auto_label import clip_summary, label_fallback, label_in_closeup, label_tool_spec, teach_label
from .autoprogram import code_pattern


class TwinFoundError(ValueError):
    """The drawing taught on the overview finds the part's mirror twin, not the part named (lane HAND): 'found' /
    'found_hand' is what it found, 'expected' what was asked for. A ValueError, so callers that only show the
    message keep working; the wizard offers 'It is <found>: use it and plan again'."""

    def __init__(self, found: str, found_hand: str, expected: str, message: str) -> None:
        super().__init__(message)
        self.found, self.found_hand, self.expected = found, found_hand, expected


def twin_found_error(said: str, parts: list[str], expected: str) -> TwinFoundError | None:
    """The locator's 'Wrong part or wrong hand: found X RH, expected Y' about one of 'parts' -> a plain
    TwinFoundError that keeps the engine text in brackets (the wizard's offer parses it); else None."""
    other = re.search(r"found (\S+?)(?: (LH|RH))?, expected (\S+?)(?=[\s).,;]|$)", said or "")
    if not other or other.group(1) not in parts or other.group(1) == expected:
        return None
    found, hand = other.group(1), other.group(2) or ""
    return TwinFoundError(found, hand, expected,
                          f"This is the other hand: the drawing taught on the overview finds {found}"
                          f"{' ' + hand if hand else ''}, not {expected}. Use {found} and plan again ({said}).")

MAIN = "main"
NO_TEXT_READER = "label text not checked: no text reader installed"
HAND_RE = re.compile(r"(?<![A-Z0-9])(RH|LH)(?![A-Z0-9])")


def text_reader_available() -> bool:
    """Is the label text reader (text.read's OCR program) installed on this PC?"""
    try:
        from ..tools.text import find_tesseract
    except ImportError:
        return False
    return find_tesseract() is not None


def text_expectation(text: str, part_numbers: list[str]) -> tuple[str, str] | None:
    """(regex, plain words) the label's printed text is checked against, from the text read on the good part: the
    part number when it was read, else the hand word (RH / LH), else the longest word of 4+ letters / digits."""
    up = (text or "").upper()
    flat = re.sub(r"\s+", "", up)
    for pn in part_numbers:
        if pn and pn.upper() in flat:
            return re.escape(pn.upper()), f"the part number {pn}"
    hands = set(HAND_RE.findall(up))
    if len(hands) == 1:
        hand = hands.pop()
        return f"(?<![A-Z0-9]){hand}(?![A-Z0-9])", f"the hand {hand}"
    words = sorted({w for w in re.findall(r"[A-Z0-9]{4,}", up)}, key=lambda w: (-len(w), w))
    if words:
        return re.escape(words[0]), f"the word {words[0]}"
    return None


def surface_types() -> list[str]:
    have = {t["type"] for t in tool_types()}
    return [t for t in ("surface.scratch", "surface.spots") if t in have]


def _pyramid(w: float, h: float) -> int:
    return int(max(1, min(4, math.floor(math.log2(max(8.0, min(w, h)) / 12.0)) + 1)))


def _gray(img: np.ndarray) -> np.ndarray:
    return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img


def refine_site(img: np.ndarray, x: float, y: float, r_px: float, kind: str) -> tuple[float, float, bool]:
    """Centre of the feature nearest the predicted point: the blob (bright or dark, Otsu in a window of 3 radii)
    whose size is closest to the expected one. Returns the prediction when nothing fits."""
    g = _gray(img)
    h, w = g.shape
    half = int(max(12, 3.0 * r_px))
    x0, y0 = int(max(0, x - half)), int(max(0, y - half))
    x1, y1 = int(min(w, x + half)), int(min(h, y + half))
    if x1 - x0 < 8 or y1 - y0 < 8:
        return x, y, False
    win = cv2.GaussianBlur(g[y0:y1, x0:x1], (0, 0), 1.2)
    t, _ = cv2.threshold(win, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    want = math.pi * r_px * r_px * (0.5 if kind == "clip" else 1.0)
    best: tuple[float, float, float] | None = None
    for polarity in (1, 0):
        b = ((win > t) if polarity else (win <= t)).astype(np.uint8)
        n, _, stats, cents = cv2.connectedComponentsWithStats(b)
        for i in range(1, n):
            a = float(stats[i, cv2.CC_STAT_AREA])
            if a < 0.25 * want or a > 3.0 * want:
                continue
            bx, by, bw, bh = (int(v) for v in stats[i, :4])
            if bx == 0 or by == 0 or bx + bw >= win.shape[1] or by + bh >= win.shape[0]:
                continue                                  # touches the window: background, not the feature
            cx, cy = float(cents[i][0]) + x0, float(cents[i][1]) + y0
            d = math.hypot(cx - x, cy - y) / max(r_px, 1.0)
            score = d + abs(math.log(a / want))
            if d < 1.6 and (best is None or score < best[2]):
                best = (cx, cy, score)
    if best is None:
        return x, y, False
    return best[0], best[1], True


def calm_patch(img: np.ndarray, mask: np.ndarray, avoid: list[tuple[float, float]], side: int) -> tuple[int, int] | None:
    """Centre of a square of 'side' px inside the part mask with the least texture, away from the sites."""
    g = _gray(img).astype(np.float32)
    k = max(3, side | 1)
    m1 = cv2.blur(g, (k, k))
    m2 = cv2.blur(g * g, (k, k))
    var = m2 - m1 * m1
    inner = cv2.erode((mask > 0).astype(np.uint8), np.ones((k, k), np.uint8)) > 0
    for x, y in avoid:
        cv2.circle(inner.view(np.uint8), (int(x), int(y)), int(1.5 * side), 0, -1)
    if not inner.any():
        return None
    var[~inner] = np.inf
    _, _, _, (mx, my) = cv2.minMaxLoc(-var)          # the largest -var = the calmest square
    return int(mx), int(my)


def place_in_closeup(overview: np.ndarray, closeup: np.ndarray, over_view: Any, close_view: Any,
                     scale: int = 4) -> dict[str, Any]:
    """Where the close-up really points, relative to where the camera model says it points.

    The overview is warped into the close-up's predicted view (pan / tilt / zoom through the camera model) and phase
    correlated with the real close-up: the shift (close-up px) is the camera's aim error at this pose - boresight,
    backlash and an uncalibrated zoom table. Predicted close-up px + shift = real close-up px."""
    ch, cw = closeup.shape[:2]
    sw, sh = max(16, cw // scale), max(16, ch // scale)
    xs, ys = np.meshgrid((np.arange(sw) + 0.5) * cw / sw - 0.5, (np.arange(sh) + 0.5) * ch / sh - 0.5)
    az, el = close_view.to_angles(xs, ys)
    ox, oy, _front = over_view.to_pixels(az, el)
    pred = cv2.remap(_gray(overview).astype(np.float32), ox.astype(np.float32), oy.astype(np.float32),
                     cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
    act = cv2.resize(_gray(closeup).astype(np.float32), (sw, sh), interpolation=cv2.INTER_AREA)
    ratio = float(close_view.f) / max(float(over_view.f), 1e-6)            # close-up px per overview px
    sigma = 0.5 * ratio * sw / cw
    if sigma > 0.5:
        act = cv2.GaussianBlur(act, (0, 0), sigma)
    pred = cv2.GaussianBlur(pred, (0, 0), 0.7)
    act = cv2.GaussianBlur(act, (0, 0), 0.7)
    pred = (pred - pred.mean()) / max(float(pred.std()), 1e-6)
    act = (act - act.mean()) / max(float(act.std()), 1e-6)
    win = cv2.createHanningWindow((sw, sh), cv2.CV_32F)
    (dx, dy), resp = cv2.phaseCorrelate(pred.astype(np.float32), act.astype(np.float32), win)
    return {"dx": round(float(dx) * cw / sw, 1), "dy": round(float(dy) * ch / sh, 1), "response": round(float(resp), 3),
            "zoom_ratio": round(ratio, 3)}


def _teach(prog: Program, tid: str, imgs: dict[str, np.ndarray], notes: list[str]) -> bool:
    temp = prog.model_copy(deep=True)
    temp.tool(tid).enabled = True
    for cam in temp.cameras:                  # teach on the stored close-ups: no aiming (the teach session's
        cam.aim = None                        # program is cut down to the tool and its fixtures)
    try:
        out = teach_tool(temp, tid, [imgs])
    except TeachError as exc:
        notes.append(f"{tid}: could not be taught ({exc}).")
        return False
    spec = out.spec.model_copy(deep=True)
    spec.enabled = prog.tool(tid).enabled
    spec.gating = prog.tool(tid).gating
    prog.tools = [spec if t.id == tid else t for t in prog.tools]
    prog.resources = merge_resources(prog.resources or {}, out.resources or {})
    return True


def _teach_why(notes: list[str], tid: str, what: str) -> str:
    """'Left out' reason in plain words for a check that could not be taught: what, and the teacher's own reason."""
    head = f"{tid}: could not be taught ("
    for n in reversed(notes):
        if n.startswith(head):
            why = n[len(head):].strip()
            why = (why[:-2] if why.endswith(").") else why.rstrip(")")).rstrip(". ").strip()
            return f"{what}: {why[0].lower() + why[1:]}" if why else what
    return what


_WORDS = {"missing_pct": "outline missing", "extra_pct": "outline extra", "largest_missing_pct": "largest gap",
          "largest_extra_pct": "largest flash",
          "out_of_view_pct": "part out of view", "defect_area_px": "difference from the good part",
          "score": "match score", "count": "count", "area_pct": "area", "de": "colour difference"}


def _fail_words(r: Any, spec: ToolSpec | None) -> str:
    """'Left out' reason in plain words for a check that failed on the good part (lane CADFIX: it read
    'did not pass on the good part: NG <engine message>')."""
    vals = r.values or {}
    for k, lim in ((spec.limits or {}).items() if spec is not None else ()):
        v = vals.get(k)
        if not isinstance(v, (int, float)):
            continue
        name = _WORDS.get(k, k.replace("_", " "))
        if lim.hi is not None and v > lim.hi:
            return f"it failed on the good part itself ({name} {v:.2f}, allowed up to {lim.hi:g})"
        if lim.lo is not None and v < lim.lo:
            return f"it failed on the good part itself ({name} {v:.2f}, needs at least {lim.lo:g})"
    status = getattr(r.status, "name", str(r.status))
    msg = (r.message or "").strip().rstrip(".")
    if status in ("ERROR", "SKIPPED", "NOT_RUN"):
        return f"it could not run on the good part ({msg or 'no reason given'})"
    return f"it failed on the good part itself ({msg})" if msg else "it failed on the good part itself"


def _drop(prog: Program, ids: list[str], dropped: list[dict[str, str]], why: str) -> None:
    for tid in ids:
        t = prog.tool(tid)
        if t is not None:
            dropped.append({"id": tid, "type": t.type, "name": t.name, "why": why})
    prog.tools = [t for t in prog.tools if t.id not in ids]


def _poly_mm(pose: Any, pts_px: np.ndarray) -> list[tuple[float, float]]:
    mm = pose.inverse_apply(np.asarray(pts_px, np.float64).reshape(-1, 2))
    return [(round(float(a), 3), round(float(b), 3)) for a, b in mm]


def build_program(*, overview: np.ndarray, ident: dict[str, Any], plan: dict[str, Any], sites: list[dict[str, Any]],
                  shots: dict[str, np.ndarray], ptz_model: Any | None, cad_folder: str, name: str, number: int,
                  author: str = "", home_features: dict[str, Any] | None = None, twin: str | None = None,
                  label_content: str | None = None, part_mask: np.ndarray | None = None,
                  source: str = "", shot_focus: dict[str, float | None] | None = None,
                  focus_overshoot: int = 0,
                  rounds: list[dict[str, np.ndarray]] | None = None,
                  imaging: dict[str, Any] | None = None,
                  imaging_camera: str | None = None) -> tuple[Program, dict[str, Any]]:
    """The draft program and a report (per-site rows for the Review step, dropped tools, verification run).

    rounds (lane TUNE): the pictures of rounds 2..N of the same good part (role -> image; "main" = that round's
    overview, "shot_NN" = its close-ups). The checks are taught on round 1; every limit is then set from the values of
    ALL rounds with the documented rules of auto_limits (report["tune"]: per check min / mean / max, the limit, the
    margin to the nearest good value, unstable checks with reason and suggestion, checks off by default)."""
    h, w = overview.shape[:2]
    notes: list[str] = []
    dropped: list[dict[str, str]] = []
    rows: dict[str, dict[str, Any]] = {}
    pn = ident["part_number"]
    ppm = float(np.median([s["px_per_mm"] for s in sites])) if sites else 1.0
    s = ppm
    imgs: dict[str, np.ndarray] = {MAIN: overview}
    box = ident.get("box") or [0, 0, w, h]
    bx0, by0, bx1, by1 = (float(v) for v in box)
    pad = 0.06 * max(bx1 - bx0, by1 - by0)
    bx0, by0, bx1, by1 = max(0.0, bx0 - pad), max(0.0, by0 - pad), min(w - 1.0, bx1 + pad), min(h - 1.0, by1 + pad)
    area = (bx1 - bx0) * (by1 - by0)
    if area > 0.85 * w * h:
        # a part that fills the picture (a fixed camera close to the part): the locator's search area must stay
        # below 90 % of the picture, so shrink the box about its centre to 85 %
        k = math.sqrt(0.85 * w * h / area)
        mx, my = (bx0 + bx1) / 2.0, (by0 + by1) / 2.0
        bx0, bx1 = mx - (mx - bx0) * k, mx + (bx1 - mx) * k
        by0, by1 = my - (my - by0) * k, my + (by1 - my) * k
    parts = [pn] + ([twin] if twin else [])
    cad_res = {"library": str(cad_folder), "part_numbers": parts, "pose_hints": {pn: ident["pose"]}}
    for alt in ident.get("alternatives") or []:
        if alt["part_number"] != pn and alt.get("pose"):
            cad_res["pose_hints"][alt["part_number"]] = alt["pose"]
    main = CameraRole(role=MAIN, features=dict(home_features or {}), nominal_mm_per_px=round(1.0 / s, 6))
    prove_orientation = bool(twin or ident.get("hand") in ("LH", "RH"))
    if prove_orientation and (not ident.get("confident") or ident.get("decided_by") == "single"):
        raise ValueError("Left and right could not be told apart on this picture. Confirm the actual part number "
                         "and face, pick its drawing and plan again before teaching.")
    tools: list[ToolSpec] = [ToolSpec(
        id="locator", type="locate.cad", name=f"Part {pn} (from its drawing)", fixture=None,
        roi=ROISpec(shape="rect", cx=round((bx0 + bx1) / 2 / s, 3), cy=round((by0 + by1) / 2 / s, 3),
                    w=round((bx1 - bx0) / s, 3), h=round((by1 - by0) / s, 3)),
        params={"part_numbers": parts[:1] if prove_orientation else parts, "expected_part": pn, "focal_px": round(float(ident["focal_px"]), 2),
                "search": "auto", "search_area": "roi"},
        reasons=[Reason(code=1, text="Part not found or wrong part", action="Check the part, its hand and that it "
                                                                         "lies in view.")])]
    prog = Program(number=int(number), name=name, part_numbers=parts[:1], cameras=[main], tools=tools,
                   max_cycle_ms=60000, resources=with_new_program_options({"cad": cad_res, "options": {
                       # SPEED3 (helper AIM): close-ups overlapped = identical judgements, shorter phase 2 (34 stored
                       # sets). lane LABEL (2026-11-28): focus_with_move stays OFF - live on the HD Camera a focus sent
                       # with a big zoom move made the move 3.1-3.4 s instead of 1.9 s and the zoom dragged the focus
                       # off (landed 3334 / 2293 for 2236: blurred); written after the move it is exact in 0.3-0.75 s.
                       # home_ahead stays off (it cost the next trigger 3.5 s on the simulator, lane AIMLIVE).
                       "quick_focus": True, "closeup_overlap": True}}), author=author)
    if not _teach(prog, "locator", imgs, notes):
        raise ValueError("The drawing could not be taught as the locator on the overview: " + "; ".join(notes))
    ex = execute(prog, imgs)
    loc = next((r for r in ex.tools if r.tool_id == "locator"), None)
    if loc is None or loc.pose is None or loc.status != ToolStatus.OK:
        said = str(getattr(loc, "message", "") or "")
        twin_err = twin_found_error(said, parts, pn)
        if twin_err is not None:
            raise twin_err
        raise ValueError(f"The taught locator does not find the part on its own overview ({said}).")
    pose = loc.pose
    rows["locator"] = {"id": "locator", "name": "Part located by its drawing", "shot": "overview",
                       "check": f"{pn} found", "tool": "locator"}
    # overview checks
    prog.tools.append(ToolSpec(id="silhouette", type="inspect.silhouette", name="Outline vs drawing (short shot / flash)",
                               fixture="locator", roi=ROISpec(shape="rect", cx=0, cy=0, w=10, h=10),
                               params={"cad_tool": "locator"}))
    rows["silhouette"] = {"id": "silhouette", "name": "Outline vs drawing", "shot": "overview",
                          "check": "Short shot / flash", "tool": "silhouette"}
    if prove_orientation:
        from ..cad import orientation

        locator = prog.tools[0]
        reference = orientation.teach(_gray(overview), pose, sites, max(bx1 - bx0, by1 - by0))
        locator.params.update(orientation_required=True, angle_range_deg=12.0)
        prog.resources["cad_orientation"] = {"locator": reference}
        prog.resources["required_checks"] = {"locator": {
            "type": locator.type, "camera_role": locator.camera_role, "fixture": None, "minimums": {},
            "fixed_params": {k: locator.params[k] for k in ("expected_part", "orientation_required", "angle_range_deg")},
        }}
        checked = execute(prog, imgs).tools[0]
        if checked.status != ToolStatus.OK:
            raise ValueError(f"Cannot teach a reliable left/right orientation: {checked.message}. "
                             "Expose at least three spaced, asymmetric mounting holes in the overview, "
                             "then capture and teach again.")
        pose = checked.pose or pose
        rows["locator"]["check"] = f"{pn}: {len(reference['landmarks'])} mounting holes verify hand and orientation"
        notes.append("Orientation is mandatory. Before approval, verify separate captures of the opposite hand, "
                     "wrong orientation, and good parts repositioned within the intended placement tolerance.")
    site_px = [(st["x"], st["y"]) for st in sites]
    mask = part_mask
    if mask is None:
        from ..cad.render import CameraPose
        from .auto_cad import shade
        model = None
        try:
            from ..cad.model import CadLibrary
            model = CadLibrary(cad_folder).get(pn)
        except Exception:  # noqa: BLE001
            model = None
        if model is not None:
            r = shade(model, CameraPose.from_dict(ident["pose"]), (w, h), 1.0)
            mask = r.mask
    if mask is not None:
        side = int(max(8, 0.05 * max(bx1 - bx0, by1 - by0)))
        c = calm_patch(overview, mask, site_px, side)
        if c is not None:
            (cx_mm, cy_mm), = pose.inverse_apply(np.array([[c[0], c[1]]], np.float64))
            prog.tools.append(ToolSpec(id="paint", type="color.id", name="Paint colour", fixture="locator",
                                       roi=ROISpec(shape="rect", cx=round(float(cx_mm), 3), cy=round(float(cy_mm), 3),
                                                   w=round(side / s, 3), h=round(side / s, 3)),
                                       params={"expected": "Part colour", "max_de": 8.0}))
            prog.resources["colors"] = [{"name": "Part colour", "L": 30.0, "a": 0.0, "b": 0.0}]
            rows["paint"] = {"id": "paint", "name": "Paint colour", "shot": "overview",
                             "check": "Colour as taught (dE00 8)", "tool": "paint"}
        cnts, _ = cv2.findContours((mask > 0).astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if cnts:
            cnt = max(cnts, key=cv2.contourArea).reshape(-1, 2).astype(np.float64)
            cen = cnt.mean(axis=0)
            cnt = cen + (cnt - cen) * 0.9
            step = max(1, len(cnt) // 48)
            for t in surface_types():
                tid = t.split(".")[1] if t.split(".")[1] != "spots" else "spots"
                tid = {"scratch": "scratches"}.get(tid, tid)
                prog.tools.append(ToolSpec(id=tid, type=t, name={"scratches": "Scratches", "spots": "Spots"}[tid],
                                           fixture="locator",
                                           roi=ROISpec(shape="polygon", points=_poly_mm(pose, cnt[::step]))))
                rows[tid] = {"id": tid, "name": prog.tool(tid).name, "shot": "overview",
                             "check": "On the visible face", "tool": tid}
    # aimed shots
    by_id = {st["id"]: st for st in sites}
    ppd_pan, ppd_tilt = plan.get("overview_px_per_deg") or (1.0, 1.0)      # a fixed camera's plan has none
    read_text = text_reader_available()
    if not read_text:
        notes.append(NO_TEXT_READER[0].upper() + NO_TEXT_READER[1:] + ".")
    home = plan.get("home") or {}
    over_m = ptz_model.scaled_to(w, h) if ptz_model is not None and (ptz_model.width, ptz_model.height) != (w, h)         else ptz_model
    placements: dict[str, Any] = {}
    for shot in plan["shots"]:
        sid = shot["id"]
        img = shots.get(sid)
        if img is None:
            notes.append(f"{sid}: no close-up was taken; its sites are left out.")
            continue
        imgs[sid] = img
        sh, sw = img.shape[:2]
        (ox, oy), = pose.inverse_apply(np.array([[shot["x"], shot["y"]]], np.float64))
        # focus: the value the close-up was sharp at (autofocus or bracket during capture), bracketed +-80 at run
        # time. Leaving it to the camera's autofocus (focus=None) gave a blurred last shot in a trial on the
        # simulator: the runtime's "picture is still" test passes while the autofocus is still hunting.
        fval = (shot_focus or {}).get(sid)
        aim = AimSpec(camera_role=MAIN, target_tool="locator", target_offset_mm=(round(float(ox), 3), round(float(oy), 3)),
                      zoom=float(shot["zoom"]), focus=None if fval is None else int(round(float(fval))),
                      focus_span=80, focus_step=80, focus_overshoot=int(focus_overshoot),
                      pan_px_per_deg=float(ppd_pan), tilt_px_per_deg=float(ppd_tilt), settle_ms=300,
                      max_settle_ms=10000)
        prog.cameras.append(CameraRole(role=sid, aim=aim))
        ppd = ptz_model.ppd(shot["zoom"]) if ptz_model is not None else sw / 60.0
        unc = float(min(0.3 * sw, max(24.0, 0.8 * ppd)))
        cxp, cyp = sw / 2.0, sh / 2.0
        pw, ph = 0.5 * sw, 0.5 * sh
        at = f"{sid}_at"
        prog.tools.append(ToolSpec(
            id=at, type="locate.pattern", camera_role=sid, name=f"{sid.replace('_', ' ').capitalize()}: picture in place",
            fixture=None, roi=ROISpec(shape="rect", cx=round(cxp, 2), cy=round(cyp, 2), w=round(pw, 2), h=round(ph, 2)),
            params={"angle_range_deg": 4.0, "search_area": "roi", "search_margin_mm": round(unc, 1),
                    "pyramid_levels": _pyramid(pw, ph)},
            limits={"score": Limits(lo=0.5)},
            reasons=[Reason(code=1, text="Close-up does not show the taught area",
                            action="Check the part position and the camera's aim.")]))
        if not _teach(prog, at, imgs, notes):
            _drop(prog, [at], dropped, _teach_why(notes, at, "the close-up could not be taught"))
            prog.cameras = [c for c in prog.cameras if c.role != sid]
            continue
        f_zoom = ptz_model.f(shot["zoom"]) if ptz_model is not None else float(sw)
        shift = (0.0, 0.0)
        if ptz_model is not None and home:
            pl = place_in_closeup(overview, img, over_m.view(home["pan"], home["tilt"], home["zoom"]),
                                  ptz_model.view(shot["pan"], shot["tilt"], shot["zoom"]))
            placements[sid] = pl
            if pl["response"] >= 0.12 and abs(pl["dx"]) < 0.4 * sw and abs(pl["dy"]) < 0.4 * sh:
                shift = (pl["dx"], pl["dy"])
            elif set(shot["sites"]) == {"label"} and (lab := label_in_closeup(img)) is not None:
                # lane LABEL: at reading zoom (10x the overview) the overview has nothing left to match; the label
                # close-up is placed on the label found in it (the label tool searches its ROI anyway)
                spx0 = shot["site_px"].get("label") or [cxp, cyp]
                shift = (lab[0] - float(spx0[0]), lab[1] - float(spx0[1]))
                pl["label_found"] = [round(lab[0], 1), round(lab[1], 1)]
                notes.append(f"{sid}: placed on the label found in the close-up at ({lab[0]:.0f}, {lab[1]:.0f}) px "
                             f"(the overview match does not work at {pl.get('zoom_ratio', 0):.0f}x zoom).")
            else:
                notes.append(f"{sid}: the close-up could not be matched with the overview (match {pl['response']:.2f}); "
                             "sites are placed where the camera model says.")
        # lane LABEL: the hole sites of this close-up together onto the holes (auto_holes.refine_holes)
        hole_pred: dict[str, tuple[float, float, float]] = {}
        for site_id in shot["sites"]:
            st = by_id.get(site_id)
            if st is not None and st["kind"] == "hole":
                p0 = shot["site_px"].get(site_id) or [cxp, cyp]
                hole_pred[site_id] = (float(p0[0]) + shift[0], float(p0[1]) + shift[1],
                                      st["radius_mm"] * f_zoom / max(st["depth_mm"], 1e-6))
        hole_fix, hole_move = refine_holes(img, hole_pred)
        if hole_fix and hole_move != (0, 0):
            notes.append(f"{sid}: the hole windows were moved together by ({hole_move[0]}, {hole_move[1]}) px onto the "
                         "holes seen in the close-up (the drawing's position was off there).")
        for site_id in shot["sites"]:
            st = by_id.get(site_id)
            if st is None:
                continue
            spx0 = shot["site_px"].get(site_id) or [cxp, cyp]
            spx = [float(spx0[0]) + shift[0], float(spx0[1]) + shift[1]]
            sppm = f_zoom / max(st["depth_mm"], 1e-6)
            r_px = st["radius_mm"] * sppm
            x, y, found = refine_site(img, spx[0], spx[1], r_px if st["kind"] != "label" else 20 * sppm,
                                      st["kind"] if st["kind"] != "label" else "clip")
            if st["kind"] == "label":
                x, y, found = spx[0], spx[1], False
            if site_id in hole_fix:
                hf = hole_fix[site_id]
                x, y, found = hf["x"], hf["y"], bool(hf["found"])
            rel = (round(x - cxp, 2), round(y - cyp, 2))
            row = {"id": site_id, "name": st["name"], "shot": sid, "check": st["check"], "kind": st["kind"],
                   "close_up_px": [round(x, 1), round(y, 1)], "predicted_px": [round(v, 1) for v in spx0],
                   "aim_offset_px": [round(shift[0], 1), round(shift[1], 1)], "found": bool(found),
                   "offset_px": round(math.hypot(x - spx[0], y - spx[1]), 1), "px_per_mm": round(sppm, 3)}
            if st["kind"] == "clip":
                side = 30.0 * sppm
                prog.tools.append(ToolSpec(
                    id=site_id, type="compare.template", camera_role=sid, name=f"{st['name']} present and seated",
                    fixture=at, roi=ROISpec(shape="rect", cx=rel[0], cy=rel[1], w=round(side, 1), h=round(side, 1)),
                    params={"abs_threshold": 45.0, "var_threshold": 3.0, "segment_px": 16, "normalize_mean": True,
                            "min_defect_px": int(max(20, 0.02 * side * side))},
                    limits={"defect_area_px": Limits(hi=round(0.06 * side * side, 1))},
                    reasons=[Reason(code=1, text=f"{st['name']} missing or not seated", action="Fit the clip.")]))
                if not _teach(prog, site_id, imgs, notes):
                    _drop(prog, [site_id], dropped, _teach_why(notes, site_id, "the clip template could not be taught"))
                    continue
                row["tool"] = site_id
            elif st["kind"] == "hole":
                g = cv2.GaussianBlur(_gray(img), (0, 0), 1.0)
                yy, xx = np.ogrid[:sh, :sw]
                d2 = (xx - x) ** 2 + (yy - y) ** 2
                inside = g[d2 <= (0.5 * r_px) ** 2]
                ring = g[(d2 >= (1.4 * r_px) ** 2) & (d2 <= (2.0 * r_px) ** 2)]
                gi = float(np.median(inside)) if inside.size else 128.0
                gr = float(np.median(ring)) if ring.size else 128.0
                hf = hole_fix.get(site_id) or {}
                row.update({"hole_score": hf.get("score"), "hole_score_before": hf.get("score_before")})
                if (hf and not hf.get("found")) or not hole_window_ok(gi, gr):
                    why = (f"{st['name']}: no opening seen in the close-up (inside grey {gi:.0f}, ring {gr:.0f}, hole "
                           f"score {hf.get('score', 0):.2f}): the check is left out - it would measure flat plastic")
                    row.update({"status": "left out", "inside_grey": round(gi, 1), "ring_grey": round(gr, 1),
                                "why": why})
                    dropped.append({"id": site_id, "type": "presence.area", "name": f"{st['name']} open", "why": why})
                    notes.append(why + ".")
                    rows[site_id] = row
                    continue
                mode = "bright" if gi > gr else "dark"
                prog.tools.append(ToolSpec(
                    id=site_id, type="presence.area", camera_role=sid, name=f"{st['name']} open", fixture=at,
                    roi=ROISpec(shape="circle", cx=rel[0], cy=rel[1], r=round(max(3.0, 0.55 * r_px), 2)),
                    params={"mode": mode, "threshold": round((gi + gr) / 2.0, 1)},
                    limits={"area_pct": Limits(lo=50.0, unit="%")},
                    reasons=[Reason(code=1, text=f"{st['name']} blocked", action="Clear the hole (flash, plug).")]))
                row.update({"tool": site_id, "inside_grey": round(gi, 1), "ring_grey": round(gr, 1), "mode": mode})
            else:
                side_w, side_h = 110.0 * sppm, 70.0 * sppm
                # lane LABEL: at reading zoom the label fills much of the picture; keep the ROI inside it (the
                # common ROI rule wants 90 % inside, and the aim scatters by a few % of the picture)
                roi = ROISpec(shape="rect", cx=rel[0], cy=rel[1], w=round(min(side_w, 0.8 * sw), 1),
                              h=round(min(side_h, 0.8 * sh), 1))
                _label_tools(prog, sid, at, roi, label_content, row, rows, read_text)
            rows[site_id] = row
    # fixed camera: the per-site checks on the overview itself (no shots)
    left_out: list[dict[str, Any]] = []
    if not plan.get("shots") and ptz_model is None:
        left_out = _fixed_sites(prog, overview, pose, sites, s, imgs, rows, notes, dropped, label_content, read_text)
    # first run: measured values -> limits; then drop what still fails on the good part
    hands = {pn: ident.get("hand") or ""}
    for alt in ident.get("alternatives") or []:
        hands.setdefault(alt["part_number"], alt.get("hand") or "")
    report = _settle(prog, imgs, notes, dropped, rows, part_numbers=parts)
    # lane LABEL: the label's expected fields (part number, hand, colour name) from every good round, the colour named
    report["label"] = teach_label(prog, [imgs] + list(rounds or []), rows, notes, pn, ident.get("hand") or "")
    if prove_orientation:
        _require_label_decode(prog, imgs, rows, notes)
        final = verify(prog, imgs)
        report["verification"] = {**final, "tools": [
            {"id": key, **result} for key, result in final["tools"].items()]}
    report["clips"] = clip_summary(sites, prog)
    notes.append(report["clips"]["text"])
    report["rounds"] = 1 + len(rounds or [])
    report["tune"] = _tune(prog, imgs, rounds, rows, notes, report, dropped) if rounds else None
    if not rounds:
        notes.append("Limits taught on one picture of the good part: use 3 or more rounds (Capture and teach) or "
                     "'Set limits from good results' after test runs before approval.")
    prog.max_cycle_ms = int(min(120000, max(5000, plan.get("estimate_s", 10) * 1600 + 4000)))
    if plan.get("shots") or ptz_model is not None:
        how = f"{len(plan.get('shots') or [])} aimed shots"
    else:
        on = sum(1 for st in sites if st.get("enabled", True)) - len(left_out)
        how = f"fixed camera, {on} site checks on the overview" + (f", {len(left_out)} sites need more detail"
                                                                    if left_out else "")
    taught = (f"limits from {report['rounds']} rounds of pictures of the good part (rules "
              f"{report['tune']['rules']})" if report.get("tune") else "limits from one picture")
    prog.notes = (f"Built by 'Build a full program' from {source or 'an overview'}: {pn} {ident.get('hand') or ''} "
                  f"seen from side {ident.get('side')}, {how}, {taught}. Draft: teach on more good "
                  "parts and check every limit before approval.")
    label_texts = report.pop("label_texts", [])
    report.update({"notes": notes, "dropped": dropped, "rows": list(rows.values()), "placements": placements,
                   "roles": [c.role for c in prog.cameras], "tools": [t.id for t in prog.tools],
                   "left_out_sites": left_out, "label_texts": label_texts, "text_reader": read_text,
                   "hand_check": hand_check(ident, label_texts, hands)})
    if report["hand_check"].get("agrees") is False:
        if prove_orientation:
            raise ValueError(report["hand_check"]["text"])
        notes.append(report["hand_check"]["text"])
    # lane PIN: the camera's full imaging state the pictures were taken with (exposure, gain, white balance, ...),
    # for the main role and every close-up role of the same camera - the station writes and keeps exactly these
    prog, report["imaging"] = pin_imaging(prog, MAIN, imaging, source="one-click builder", serial=imaging_camera)
    if not report["imaging"]["keys"]:
        notes.append("The camera's picture settings (exposure, gain, white balance) could not be read: the program "
                     "uses the camera's station default. Rebuild with the camera connected to pin them.")
    return prog, report


def pin_imaging(prog: Program, role: str, imaging: dict[str, Any] | None, *, source: str,
                serial: str | None) -> tuple[Program, dict[str, Any]]:
    """prog with imaging recorded for role and its aimed roles (fleet/imaging.py), and what was recorded."""
    from ..fleet.imaging import pin_program, pinned_roles
    imaging = dict(imaging or {})
    out = pin_program(prog, role, imaging, source=source, serial=serial) if imaging else prog
    return out, {"keys": sorted(imaging), "values": imaging, "roles": sorted(pinned_roles(out)), "camera": serial}


def hand_check(ident: dict[str, Any], texts: list[str], hands: dict[str, str]) -> dict[str, Any]:
    """What the label read on the good part says about the identified part (identify's label evidence, after the
    close-ups): {"texts", "says" (part number or None), "agrees" (None = the label names no part), "text"}."""
    from .auto_cad import text_evidence
    cands = [{"part_number": k, "hand": v} for k, v in hands.items()]
    told = text_evidence(texts, cands) if texts and cands else {}
    pn = ident.get("part_number")
    if len(told) != 1:
        return {"texts": texts, "says": None, "agrees": None,
                "text": "The label read on the part names no part number or hand." if texts else
                        "No label text was read."}
    says, why = next(iter(told.items()))
    if says == pn:
        sure = "" if ident.get("confident") else " (the picture alone could not tell the hand)"
        return {"texts": texts, "says": says, "agrees": True,
                "text": f"{why[0].upper() + why[1:]}: it confirms {pn} {hands.get(pn, '')}{sure}.".replace(" :", ":")}
    return {"texts": texts, "says": says, "agrees": False,
            "text": f"{why[0].upper() + why[1:]}, but the part was identified as {pn} {hands.get(pn, '')}: check the "
                    "part and its hand before saving."}



def _require_label_decode(prog: Program, images: dict[str, np.ndarray], rows: dict[str, dict[str, Any]],
                          notes: list[str]) -> None:
    label = prog.tool("label")
    if label is None:
        raise ValueError("No label shot was taught. Include a readable label before saving the orientation recipe.")
    code = label
    if label.type != "code.read":
        code = label.model_copy(update={"id": "label_code", "name": "Required label decode",
                                        "type": "code.read", "limits": {}, "reasons": []}, deep=True)
        prog.tools.append(code)
        rows[code.id] = {**rows.get("label", {}), "id": code.id, "tool": code.id, "name": code.name}
    code.params = {"formats": ["DataMatrix"], "search": "anywhere", "presence": "required"}
    read = next(r for r in execute(prog, images).tools if r.tool_id == code.id)
    text = read.values.get("text")
    if read.status != ToolStatus.OK or not isinstance(text, str) or not text:
        raise ValueError("The reference Data Matrix could not be read. Reframe or zoom the label shot and teach again.")
    regex, why = code_pattern(text)
    code.params["expected_regex"] = regex
    prog.resources["required_checks"][code.id] = {
        "type": code.type, "camera_role": code.camera_role, "fixture": code.fixture, "minimums": {},
        "fixed_params": dict(code.params),
    }
    rows[code.id].update({"check": "Matching Data Matrix required on every trigger", "expected": why,
                          "status": "OK", "type": code.type, "values": read.values})
    notes.append("A fresh matching Data Matrix is required separately from the mounting-hole orientation check.")

def _label_tools(prog: Program, role: str, fixture: str, roi: ROISpec, label_content: str | None,
                 row: dict[str, Any], rows: dict[str, dict[str, Any]], read_text: bool) -> None:
    """The label's checks: code.read (expected content) and, with a text reader, text.read of the printed words
    (expected text taught in _settle from what is read on the good part)."""
    if read_text:                       # lane LABEL: one tool reads the print and the code and checks the fields
        prog.tools.append(label_tool_spec(prog, role, fixture, roi))
        row.update({"tool": "label", "expected": "fields taught from the good rounds"})
        return
    regex, why = code_pattern(label_content) if label_content else ("", "")
    prog.tools.append(ToolSpec(
        id="label", type="code.read", camera_role=role, name="Label code", fixture=fixture, roi=roi,
        params={"expected_regex": regex or None, "search": "anywhere"},
        reasons=[Reason(code=1, text="Label missing or unreadable", action="Check the label.")]))
    row.update({"tool": "label", "expected": why})
    if not read_text:
        return
    prog.tools.append(ToolSpec(
        id="label_text", type="text.read", camera_role=role, name="Label text", fixture=fixture,
        roi=roi.model_copy(deep=True),
        params={"search": "labels", "orientation": "auto", "pattern": "any", "presence": "required",
                "max_labels": 2},
        reasons=[Reason(code=1, text="Label text missing or wrong", action="Check the label (right part, hand).")]))
    rows["label_text"] = {"id": "label_text", "name": "Label text", "shot": row.get("shot"),
                          "check": "Printed text as on the good part", "kind": "label", "tool": "label_text"}


def _fixed_sites(prog: Program, overview: np.ndarray, pose: Any, sites: list[dict[str, Any]], s: float,
                 imgs: dict[str, np.ndarray], rows: dict[str, dict[str, Any]], notes: list[str],
                 dropped: list[dict[str, str]], label_content: str | None, read_text: bool) -> list[dict[str, Any]]:
    """Fixed camera: per-site tools on the overview (role main, fixture locator, part mm) for every enabled site
    with enough detail; returns the sites left out for lack of detail, with the plan's lens / distance advice."""
    left_out: list[dict[str, Any]] = []
    for st in sites:
        if not st.get("enabled", True):
            continue
        gets, need = float(st.get("px_per_mm") or 0.0), float(st.get("need_px_per_mm") or 0.0)
        ok = st.get("detail_ok")
        if ok is None:
            ok = gets >= need
        if not ok:
            k = need / max(gets, 1e-9)
            advice = st.get("advice") or (f"needs {k:.1f}x more detail: a lens with {k:.1f}x the focal length or the "
                                          f"camera {1 / k * 100:.0f} % of today's distance from the part")
            left_out.append({"id": st["id"], "name": st["name"], "kind": st["kind"], "px_per_mm": round(gets, 3),
                             "need_px_per_mm": round(need, 3), "advice": advice})
            rows[st["id"]] = {"id": st["id"], "name": st["name"], "shot": "overview", "check": st.get("check", ""),
                              "kind": st["kind"], "tool": None, "status": "left out", "advice": advice}
            notes.append(f"{st['name']}: not checked, the overview has too little detail ({advice}).")
            continue
        r_px = float(st.get("radius_mm") or 10.0) * gets
        x, y, found = float(st["x"]), float(st["y"]), False
        if st["kind"] in ("clip", "hole"):
            x, y, found = refine_site(overview, x, y, r_px, st["kind"])
        (cx_mm, cy_mm), = pose.inverse_apply(np.array([[x, y]], np.float64))
        cx_mm, cy_mm = round(float(cx_mm), 3), round(float(cy_mm), 3)
        row = {"id": st["id"], "name": st["name"], "shot": "overview", "check": st.get("check", ""),
               "kind": st["kind"], "overview_px": [round(x, 1), round(y, 1)], "found": bool(found),
               "offset_px": round(math.hypot(x - float(st["x"]), y - float(st["y"])), 1), "px_per_mm": round(gets, 3)}
        if st["kind"] == "clip":
            side = 30.0 * gets
            prog.tools.append(ToolSpec(
                id=st["id"], type="compare.template", camera_role=MAIN, name=f"{st['name']} present and seated",
                fixture="locator", roi=ROISpec(shape="rect", cx=cx_mm, cy=cy_mm, w=round(side / s, 3),
                                               h=round(side / s, 3)),
                params={"abs_threshold": 45.0, "var_threshold": 3.0, "segment_px": int(max(6, min(16, side / 5))),
                        "normalize_mean": True, "min_defect_px": int(max(12, 0.02 * side * side))},
                limits={"defect_area_px": Limits(hi=round(0.06 * side * side, 1))},
                reasons=[Reason(code=1, text=f"{st['name']} missing or not seated", action="Fit the clip.")]))
            if not _teach(prog, st["id"], imgs, notes):
                _drop(prog, [st["id"]], dropped, _teach_why(notes, st["id"], "the clip template could not be taught"))
                continue
            row["tool"] = st["id"]
        elif st["kind"] == "hole":
            g = cv2.GaussianBlur(_gray(overview), (0, 0), 1.0)
            hh, ww = g.shape
            yy, xx = np.ogrid[:hh, :ww]
            d2 = (xx - x) ** 2 + (yy - y) ** 2
            inside = g[d2 <= (0.5 * r_px) ** 2]
            ring = g[(d2 >= (1.4 * r_px) ** 2) & (d2 <= (2.0 * r_px) ** 2)]
            gi = float(np.median(inside)) if inside.size else 128.0
            gr = float(np.median(ring)) if ring.size else 128.0
            mode = "bright" if gi > gr else "dark"
            prog.tools.append(ToolSpec(
                id=st["id"], type="presence.area", camera_role=MAIN, name=f"{st['name']} open", fixture="locator",
                roi=ROISpec(shape="circle", cx=cx_mm, cy=cy_mm, r=round(max(2.0, 0.55 * r_px) / s, 3)),
                params={"mode": mode, "threshold": round((gi + gr) / 2.0, 1)},
                limits={"area_pct": Limits(lo=50.0, unit="%")},
                reasons=[Reason(code=1, text=f"{st['name']} blocked", action="Clear the hole (flash, plug).")]))
            row.update({"tool": st["id"], "inside_grey": round(gi, 1), "ring_grey": round(gr, 1), "mode": mode})
        else:
            roi = ROISpec(shape="rect", cx=cx_mm, cy=cy_mm, w=round(110.0 * gets / s, 3), h=round(70.0 * gets / s, 3))
            _label_tools(prog, MAIN, "locator", roi, label_content, row, rows, read_text)
        rows[st["id"]] = row
    return left_out


def _settle(prog: Program, imgs: dict[str, np.ndarray], notes: list[str], dropped: list[dict[str, str]],
            rows: dict[str, dict[str, Any]], part_numbers: list[str] | None = None) -> dict[str, Any]:
    # ROI units per role: px on the aimed close-ups, mm on the overview (main has nominal_mm_per_px)
    unit = {c.role: (1.0 / c.nominal_mm_per_px if c.nominal_mm_per_px else 1.0) for c in prog.cameras}
    label_texts: list[str] = []
    ex = execute(prog, imgs)
    for r in ex.tools:
        t = prog.tool(r.tool_id)
        if t is None:
            continue
        v = r.values or {}
        if t.type == "presence.area" and isinstance(v.get("area_pct"), (int, float)):
            t.limits = {"area_pct": Limits(lo=round(max(5.0, 0.55 * float(v["area_pct"])), 2), unit="%")}
        elif t.type == "compare.template" and isinstance(v.get("defect_area_px"), (int, float)):
            px = unit.get(t.camera_role or MAIN, 1.0)
            roi_area = float(t.roi.w * t.roi.h) * px * px if t.roi.shape == "rect" else 1000.0
            t.limits = {"defect_area_px": Limits(hi=round(max(float(v["defect_area_px"]) * 2.0 + 0.01 * roi_area,
                                                              0.04 * roi_area), 1))}
        elif t.type == "locate.pattern" and isinstance(v.get("score"), (int, float)):
            t.limits = {"score": Limits(lo=round(max(0.45, min(0.6, float(v["score"]) - 0.25)), 3))}
        elif t.type == "color.id" and all(isinstance(v.get(k), (int, float)) for k in ("L", "a", "b")):
            prog.resources["colors"] = [{"name": t.params["expected"], "L": round(float(v["L"]), 3),
                                         "a": round(float(v["a"]), 3), "b": round(float(v["b"]), 3)}]
        elif t.type == "text.read" and t.params.get("pattern") == "any":
            text = v.get("texts") or v.get("text")
            want = text_expectation(text, part_numbers or []) if isinstance(text, str) and text.strip() else None
            if isinstance(text, str) and text.strip():
                label_texts.append(text.strip())
            if want is not None:
                t.params["pattern"], t.params["expected_regex"] = "regex", want[0]
                if t.id in rows:
                    rows[t.id]["expected"] = f"{want[1]} (read on the good part: {text.strip()[:60]})"
            else:                                   # nothing worth checking was read (no text, or only marks)
                _drop(prog, [t.id], dropped, "label text not checked: nothing readable on the good part at this "
                                             "detail")
                notes.append("Label text not checked: nothing readable on the good part at this detail.")
        elif t.type == "code.read" and r.status == ToolStatus.OK and not t.params.get("expected_regex"):
            text = v.get("text")
            if isinstance(text, str) and text:
                regex, why = code_pattern(text)
                t.params["expected_regex"] = regex
                if t.id in rows:
                    rows[t.id]["expected"] = why
        elif t.type == "inspect.silhouette":
            lim = {}
            for k, base in (("missing_pct", 2.0), ("extra_pct", 3.0), ("largest_missing_pct", 1.0),
                            ("largest_extra_pct", 1.0), ("out_of_view_pct", 1.0)):
                if isinstance(v.get(k), (int, float)):
                    lim[k] = Limits(hi=round(max(base, float(v[k]) * 1.5 + 1.0), 2))
            if lim:
                t.limits = lim
    for _ in range(3):
        ex = execute(prog, imgs)
        bad = [r for r in ex.tools if r.status != ToolStatus.OK and prog.tool(r.tool_id) is not None
               and prog.tool(r.tool_id).enabled and prog.tool(r.tool_id).gating]
        if not bad:
            break
        for r in bad:
            t = prog.tool(r.tool_id)
            if r.tool_id == "locator":
                notes.append(f"The locator did not find the part on its own picture ({r.message}).")
                continue
            if t.type == "text.read":
                _drop(prog, [t.id], dropped, "label text not checked: nothing readable on the good part at this "
                                             "detail")
                notes.append("Label text not checked: nothing readable on the good part at this detail.")
                continue
            if t.type == "label.read":
                label_fallback(t, r, rows, notes)
                continue
            if t.type == "code.read":
                # no readable code on the good part: keep a presence check of the label code instead
                t.type, t.name = "code.find", "Label code present"
                t.params = {"kinds": "any"}
                t.limits = {"count": Limits(lo=1)}
                if t.id in rows:
                    rows[t.id]["check"] = "Label code present (not readable at this detail)"
                continue
            ids = [r.tool_id]
            if r.tool_id.endswith("_at"):
                ids += [x.id for x in prog.tools if x.fixture == r.tool_id]
            _drop(prog, ids, dropped, _fail_words(r, t))
    final = execute(prog, imgs)
    by = {r.tool_id: r for r in final.tools}
    code = by.get("label")
    if code is not None and isinstance((code.values or {}).get("text"), str) and code.values["text"]:
        label_texts.append(str(code.values["text"]))         # the label's code content names the part too
    for tid, row in rows.items():
        r = by.get(row.get("tool") or tid)
        t = prog.tool(row.get("tool") or tid)
        if r is None or t is None:
            row["status"] = "left out"
            continue
        row["status"] = r.status.name
        row["values"] = {k: (round(x, 3) if isinstance(x, float) else x) for k, x in (r.values or {}).items()
                         if isinstance(x, (int, float, str))}
        row["limits"] = {k: {"lo": lim.lo, "hi": lim.hi} for k, lim in (t.limits or {}).items()}
        row["type"] = t.type
    return {"label_texts": label_texts,
            "verification": {"total": final.total.name, "ok": final.total == TotalStatus.OK,
                             "tools": [{"id": r.tool_id, "status": r.status.name, "message": r.message,
                                        "time_ms": round(r.time_ms, 1)} for r in final.tools]}}


HOLE_FLOOR_FRACTION = 0.5     # a hole's open-area floor sits at most at this share of its lowest good read
HOLE_MIN_GOOD_PCT = 15.0      # a hole that reads below this on a good round shows no clear opening: left out


def hole_floors(prog: Program, checks: list[dict[str, Any]], rows: dict[str, dict[str, Any]]) -> list[tuple[str, str]]:
    """lane LABEL (2026-11-28): the open-area floor of every hole check at most HOLE_FLOOR_FRACTION of its lowest read
    on the build's good rounds (live: 5 rounds read 57-63 %, the tune put the floor at 41.75 and good triggers read
    36-41 %); a hole whose lowest good read is under HOLE_MIN_GOOD_PCT shows no clear opening and is returned with the
    reason (left out). Changes 'checks' in place."""
    out: list[tuple[str, str]] = []
    for c in checks:
        t = prog.tool(c.get("tool_id") or "")
        if t is None or c.get("kind") != "open_area" or (rows.get(t.id) or {}).get("kind") != "hole":
            continue
        low = c.get("min")
        if low is None:
            continue
        if low < HOLE_MIN_GOOD_PCT:
            out.append((t.id, f"{t.name}: the opening reads only {low:.0f} % on a good round (of {c.get('n')}): no "
                              "clear opening in the close-up, a blocked hole could not be told from it - left out"))
            continue
        cap = round(HOLE_FLOOR_FRACTION * float(low), 2)
        if c.get("lo") is not None and c["lo"] > cap:
            c["lo"], c["changed"] = cap, True
            c["margin"] = float(low) - cap
            c["rule"] = (c.get("rule") or "") + f"; at most {HOLE_FLOOR_FRACTION:g} x the lowest good read ({low:.1f})"
            c.setdefault("notes", []).append(f"Floor set to half the lowest good read ({low:.1f} %): the good part "
                                             "reads well above it, a blocked hole (about 0 %) well below.")
    return out


def _tune(prog: Program, imgs: dict[str, np.ndarray], rounds: list[dict[str, np.ndarray]],
          rows: dict[str, dict[str, Any]], notes: list[str], report: dict[str, Any],
          dropped: list[dict[str, str]] | None = None) -> dict[str, Any]:
    """Limits from several rounds of the good part (lane TUNE): run the program taught on round 1 on every round, set
    each judged value's limits from all rounds (auto_limits rules), run again, and mark checks that are unstable here
    (reason + suggestion) or that were not OK on a good round (off by default in the Review step)."""
    from .auto_limits import (
        apply,
        pose_ambiguity,
        propose_program,
        rejudge,
        tool_samples,
    )
    sets = [imgs] + [dict(r) for r in rounds]
    runs = [execute(prog, s) for s in sets]
    samples = [tool_samples(ex) for ex in runs]
    old = prog.model_copy(deep=True)
    prop = propose_program(prog, samples)
    for tid, why in hole_floors(prog, prop["checks"], rows):
        if dropped is not None:
            _drop(prog, [tid], dropped, why)
        prop["checks"] = [c for c in prop["checks"] if c.get("tool_id") != tid]
        notes.append(why + ".")
        if tid in rows:
            rows[tid].update({"status": "left out", "why": why})
            rows[tid].pop("tool", None)
    position, pos_flag = _position_check(prog, sets, samples, prop, pose_ambiguity(samples), propose_program)
    tuned, changes = apply(prog, prop["checks"])
    prog.tools = tuned.tools
    good = _good_outline(prog, sets, runs, pos_flag, notes)       # lane FLASH
    if good["taught"]:
        runs = [execute(prog, s) for s in sets]                    # the flash / short-shot values are measured now
        pos_flag = pos_flag - set(good["kept"])
    # the measured values do not depend on the limits: every round is judged again from its values (as the engine's
    # judge does) - only round 1 runs once more, for the verification shown in the Review step
    first_ex = execute(prog, sets[0])
    failed: dict[str, list[int]] = {}
    verdicts: list[dict[str, Any]] = []
    for i, ex in enumerate(runs, start=1):
        if i == 1:
            sts = {r.tool_id: r.status.name for r in first_ex.tools}
            gate = {r.tool_id: r.gating for r in first_ex.tools}
            total = first_ex.total.name
        else:
            j = rejudge(ex, old, prog)
            sts, gate, total = j["statuses"], j["gating"], j["new"]
        bad = [tid for tid, st in sts.items() if gate.get(tid, True) and st not in ("OK", "DISABLED", "REPORT_ONLY")]
        for tid in bad:
            failed.setdefault(tid, []).append(i)
        verdicts.append({"round": i, "total": total, "not_ok": bad})
    off: list[str] = []
    for tid, rs in failed.items():
        spec = prog.tool(tid)
        if spec is None or tid == "locator":
            continue
        if spec.fixture and spec.fixture in failed and set(rs) <= set(failed[spec.fixture]):
            continue                                       # follows its close-up's "picture in place"
        off.append(tid)
    off += [tid for tid in sorted(pos_flag) if tid != "locator" and tid not in off]
    by_tool: dict[str, list[dict[str, Any]]] = {}
    for c in prop["checks"]:
        name = c["value"]
        vals = [(i + 1, (s.get(c["tool_id"]) or {}).get("values", {}).get(name)) for i, s in enumerate(samples)]
        vals = [(i, float(v)) for i, v in vals if isinstance(v, (int, float)) and not isinstance(v, bool)]
        lo, hi = c.get("lo"), c.get("hi")
        if vals and (lo is not None or hi is not None):
            dist = [(min(v - lo if lo is not None else math.inf, hi - v if hi is not None else math.inf), i)
                    for i, v in vals]
            c["worst_round"] = min(dist)[1]
        c["values_by_round"] = [[i, round(v, 4)] for i, v in vals]
        by_tool.setdefault(c["tool_id"], []).append(c)
    for t in prog.tools:                                   # every judged check gets a review row ("picture in place")
        if t.id in by_tool and not any((r.get("tool") or r["id"]) == t.id for r in rows.values()):
            rows[t.id] = {"id": t.id, "name": t.name or t.id, "shot": t.camera_role if t.camera_role != MAIN
                          else "overview", "check": "Close-up shows the taught area" if t.type == "locate.pattern"
                          else (t.name or t.type), "tool": t.id}
    first = {r.tool_id: r for r in first_ex.tools}
    for tid, row in rows.items():
        t = prog.tool(row.get("tool") or tid)
        if t is None:
            continue
        checks = by_tool.get(t.id, [])
        row["stats"] = checks
        row["rounds_failed"] = failed.get(t.id, [])
        row["off_default"] = t.id in off
        reasons = [x for c in checks for x in c.get("reasons") or []]
        if row["rounds_failed"]:
            reasons.append(f"Not OK on the good part in round{'s' if len(row['rounds_failed']) > 1 else ''} "
                           f"{', '.join(str(x) for x in row['rounds_failed'])} of {len(sets)}.")
        if t.id in pos_flag:
            reasons.append(position["reason"])
        if t.id in good["rows"]:
            row["good_outline"] = good["rows"][t.id]
        row["unstable"] = bool(reasons) or any(c.get("unstable") for c in checks)
        row["reasons"] = reasons
        row["suggestion"] = (position["suggestion"] if t.id in pos_flag else None) or next(
            (c["suggestion"] for c in checks if c.get("suggestion")), None) or (
            "Check this tool's window and settings in Program Studio - or leave it out." if row["unstable"] else None)
        r = first.get(t.id)
        if r is not None:
            row["status"] = r.status.name
            row["values"] = {k: (round(x, 3) if isinstance(x, float) else x) for k, x in (r.values or {}).items()
                             if isinstance(x, (int, float, str))}
        row["limits"] = {k: {"lo": lim.lo, "hi": lim.hi} for k, lim in (t.limits or {}).items()}
    report["verification"] = {"total": first_ex.total.name, "ok": first_ex.total == TotalStatus.OK,
                              "tools": [{"id": r.tool_id, "status": r.status.name, "message": r.message,
                                         "time_ms": round(r.time_ms, 1)} for r in first_ex.tools]}
    ok_rounds = sum(1 for v in verdicts if v["total"] == "OK")
    unstable = sorted({c["tool_id"] for c in prop["checks"] if c.get("unstable")} | set(off) | pos_flag)
    notes.append(f"Limits set from {len(sets)} rounds of the good part ({prop['rules']} rules): OK on {ok_rounds} of "
                 f"{len(sets)} rounds" + (f"; unstable here: {', '.join(unstable)}" if unstable else "") + ".")
    if position.get("ambiguous"):
        notes.append(position["reason"] + (" The outline check's limits were learned over both poses."
                                           if position.get("learned_over_both") else
                                           " The outline check judges flash / short shots against the good part "
                                           "(its drawing compare only big shape errors)." if good["kept"] else
                                           " The outline check is left out by default."))
    return {"rules": prop["rules"], "rounds": len(sets), "checks": prop["checks"], "changes": changes,
            "verdicts": verdicts, "off_default": off, "unstable": unstable, "ok_rounds": ok_rounds,
            "position": position}


GOOD_CAD_GROSS = 10.0      # drawing values of an outline check kept for its good outline: worst round + 10 points


def _good_outline(prog: Program, sets: list[dict[str, np.ndarray]], runs: list[Any], pos_flag: set[str],
                  notes: list[str]) -> dict[str, Any]:
    """Lane FLASH: every outline check (inspect.silhouette) also learns the part's OWN outline from the rounds (the
    locator's pose of each round), with flash / short-shot limits from leave-one-out runs over them, so flash and short
    shots are judged against the good part, not only against the drawing. When the position is not unique here (the
    drawing compare then moves with the pose), the check stays in: its drawing values get wide limits (worst round +
    GOOD_CAD_GROSS points: wrong part, big shape errors) and the good-part compare - which lines itself up with the
    part - does the fine work. Returns {"taught": ids, "kept": ids un-flagged, "rows": per tool summary}."""
    from ..tools.cad_tools import GOOD_KEY, learn_good_outline
    from .auto_limits import good_outline_limits
    out: dict[str, Any] = {"taught": [], "kept": [], "rows": {}}
    for t in [t for t in prog.tools if t.type == "inspect.silhouette" and t.enabled]:
        fid = str(t.params.get("cad_tool") or t.fixture or "")
        items = []
        cad: dict[str, list[float]] = {}
        for s, ex in zip(sets, runs):
            loc = next((x for x in ex.tools if x.tool_id == fid), None)
            img = s.get(t.camera_role)
            part = (loc.values or {}).get("part_number") if loc is not None else None
            if loc is None or loc.pose is None or img is None or loc.status != ToolStatus.OK or not part:
                continue
            items.append((img, loc.pose, str(part)))
            mine = next((x for x in ex.tools if x.tool_id == t.id), None)
            for k, v in ((mine.values or {}) if mine is not None else {}).items():
                if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)):
                    cad.setdefault(k, []).append(float(v))
        if len(items) < 2:
            notes.append(f"{t.name or t.id}: the good outline needs 2 or more located rounds - drawing compare only.")
            continue
        try:
            learned = learn_good_outline(prog.resources, t, items)
        except (ValueError, KeyError, cv2.error) as exc:
            notes.append(f"{t.name or t.id}: the good outline could not be learned ({exc}) - drawing compare only.")
            continue
        limits, lnotes = good_outline_limits(learned)
        lim = dict(t.limits)
        lim.update(limits)
        if t.id in pos_flag:
            for k in ("missing_pct", "extra_pct", "largest_missing_pct", "largest_extra_pct"):
                if cad.get(k):
                    lim[k] = Limits(hi=round(min(100.0, max(cad[k]) + GOOD_CAD_GROSS), 2), unit="%")
            if cad.get("out_of_view_pct"):
                lim["out_of_view_pct"] = Limits(hi=round(max(1.0, max(cad["out_of_view_pct"]) + 1.0), 2), unit="%")
            out["kept"].append(t.id)
        t.limits = lim
        res = dict(prog.resources.get(GOOD_KEY) or {})
        res[t.id] = learned["refs"]
        prog.resources[GOOD_KEY] = res
        out["taught"].append(t.id)
        out["rows"][t.id] = {"rounds": len(items), "flash_mm2_hi": limits["flash_mm2"].hi,
                             "short_mm2_hi": limits["short_mm2"].hi, "notes": learned["notes"] + lnotes,
                             "drawing_gross": t.id in out["kept"]}
        notes.append(f"{t.name or t.id}: the part's own outline learned from {len(items)} rounds - extra material "
                     f"(flash?) up to {limits['flash_mm2'].hi:g} mm2 and missing material (short shot?) up to "
                     f"{limits['short_mm2'].hi:g} mm2 against the good part.")
    return out


def _position_check(prog: Program, sets: list[dict[str, np.ndarray]], samples: list[dict[str, dict[str, Any]]],
                    prop: dict[str, Any], position: dict[str, Any], propose: Any) -> tuple[dict[str, Any], set[str]]:
    """Lane STABLE: when the CAD locator's position is not unique on the teaching rounds (auto_limits.pose_ambiguity),
    the outline checks (inspect.silhouette) are measured at the other pose of each such round as well and their
    limits learned over both poses (prop["checks"] is updated in place). If that is not stable - or there is no other
    pose to measure - the outline checks are flagged 'position not unique here' and left out by default; the locator
    row always carries the reason. Never a limit the other pose breaks. Returns (position, flagged tool ids)."""
    if not position.get("ambiguous"):
        return position, set()
    sil = [t for t in prog.tools if t.type == "inspect.silhouette" and t.limits]
    ids = {t.id for t in sil}
    extra: list[dict[str, dict[str, Any]]] = []
    if sil and position.get("alt"):
        from ..tools.cad_tools import silhouette_values_at
        for rnd, alt in sorted(position["alt"].items()):
            img = sets[rnd - 1].get(MAIN)
            if img is None or not alt.get("part_number"):
                continue
            got: dict[str, dict[str, Any]] = {}
            for t in sil:
                try:
                    vals = silhouette_values_at(prog.resources, t, img, str(alt["part_number"]), alt["x_px"],
                                                alt["y_px"], alt["angle_deg"], alt["scale"])
                except Exception:                           # noqa: BLE001, S112 - not measurable there: not learned over both
                    continue
                got[t.id] = {"status": ToolStatus.OK, "values": vals, "gating": True}
            if got:
                extra.append(got)
    stable = False
    if sil and extra:
        both = {c["key"]: c for c in propose(prog, samples + extra, only=ids)["checks"]}
        for c in both.values():
            c.setdefault("notes", []).append(f"Learned over both poses of the part ({len(extra)} round(s) measured at "
                                             "the locator's second pose too).")
        prop["checks"] = [both.get(c["key"], c) if c["tool_id"] in ids else c for c in prop["checks"]]
        stable = not any(c.get("unstable") for c in both.values())
    elif sil and not position.get("close_rounds"):
        # the rounds themselves landed in different poses: their samples already cover both
        stable = not any(c.get("unstable") for c in prop["checks"] if c["tool_id"] in ids)
    position = dict(position, learned_over_both=bool(sil) and stable, alt={str(k): v for k, v in
                                                                           position.get("alt", {}).items()})
    flagged = {"locator"} | (set() if stable else ids)
    return position, flagged


def leave_out(prog: Program, ids: list[str] | set[str]) -> tuple[Program, list[str]]:
    """A copy of the program without the given checks, the checks that follow them (fixture) and aimed close-up roles
    with no check left. Returns (program, ids removed). The locator always stays."""
    out = prog.model_copy(deep=True)
    from ..model.required_checks import required_checks

    protected = {"locator", *required_checks(out)}
    parent = {tool.id: tool.fixture for tool in out.tools}
    for key in list(protected):
        fixture = parent.get(key)
        while fixture and fixture not in protected:
            protected.add(fixture)
            fixture = parent.get(fixture)
    gone = {i for i in ids if i not in protected and out.tool(i) is not None}
    changed = True
    while changed:
        changed = False
        for t in out.tools:
            if t.id not in gone and t.fixture in gone:
                gone.add(t.id)
                changed = True
    out.tools = [t for t in out.tools if t.id not in gone]
    used = {t.camera_role or MAIN for t in out.tools}
    out.cameras = [c for c in out.cameras if c.aim is None or c.role in used]
    return out, sorted(gone)


def verify(prog: Program, imgs: dict[str, np.ndarray]) -> dict[str, Any]:
    """Run the program on pictures (role -> image): total and per-tool status."""
    ex = execute(prog, imgs)
    return {"total": ex.total.name, "ok": ex.total == TotalStatus.OK,
            "tools": {r.tool_id: {"status": r.status.name, "message": r.message,
                                  "values": {k: x for k, x in (r.values or {}).items() if isinstance(x, (int, float))}}
                      for r in ex.tools}}
