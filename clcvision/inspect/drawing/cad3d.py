"""3D CAD drawings (2026-11-25, lane DRAW): the qualified finished-solid meshes (npz + json) the station already uses
for locate.cad / inspect.silhouette, imported into the Drawings store, previewed and compared with a picture.

Import: the archive is validated by clcvision.cad.model.load_model (strict: allow_pickle=False, exactly vertices / faces
/ basis, mesh checksum). Optional clip sites (cad_feature_sites.json). A STEP file can be attached as the source
document, but the station cannot tessellate STEP (no CAD kernel): the mesh must come from the CAD export.
Compare: the part is segmented (segment.py), the model's rigid pose is registered on that silhouette
(clcvision.cad.register), the drawing silhouette is projected (clcvision.cad.render) and judged like
inspect.silhouette (tools.cad_tools.silhouette_compare: short shot / flash), plus per-edge deviation in mm, the mounting
holes (open where the drawing has them) and the clip sites (where they are in the picture). With the other hand's
model available (an LH/RH mirror pair), both are registered; the hand is named by text on the part or by the inside
structure (auto_cad.side_and_hand). The outline alone never names it: mirror twins have mirror outlines.
"""
from __future__ import annotations

import json
import math
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from scipy.spatial import cKDTree

from ...cad.model import CadModel, CadModelError, load_model
from ...cad.register import RegistrationError, register
from ...cad.render import CameraPose, project, silhouette_mask
from .geometry import perimeter, resample, seg_points, split_by_corners
from .model import DrawingError
from .segment import PartShape, SegmentError, from_partmap, segment_part, to_bgr
from .. import hand as handmod

SIL_PARAMS = {"band_mm": 25.0, "work_px": 240, "tolerance_mm": 2.0, "min_tolerance_px": 4.0, "iterations": 1,
              "min_region_px": 30.0}
AREA_MARGIN = 0.10          # the drawn area is grown by this share of its size before the part is segmented (QA2 #6)
CUT_SHARE = 0.01            # share of the fitted drawing outside the drawn area that counts as "the area cuts the part"
FEATURE_WORDS = {"mount_hole": "Mounting hole", "mounting_hole": "Mounting hole", "hole": "Hole", "clip": "Clip",
                 "clip_site": "Clip", "slot": "Slot", "tab": "Tab", "rib": "Rib", "boss": "Boss", "pin": "Pin",
                 "stud": "Stud", "tower": "Clip tower"}
NO_HAND = "RH or LH cannot be told from this view"
OUTLINE_ONLY = "the hand cannot be told from the outline alone"     # same words as auto_cad.OUTLINE_ONLY


def plain_name(fid: Any) -> str:
    """'mount_hole_5' -> 'Mounting hole 5', 'clip_1' -> 'Clip 1' (QA2 #24: no raw ids on the picture or in tables)."""
    s = str(fid or "").strip()
    m = re.match(r"^(.*?)[\s_\-]*(\d+)$", s)
    base, n = (m.group(1), m.group(2)) if m and m.group(1) else (s, "")
    key = re.sub(r"[\s\-]+", "_", base.strip("_- ").lower())
    word = FEATURE_WORDS.get(key) or (base.replace("_", " ").replace("-", " ").strip().capitalize() or "Feature")
    return f"{word} {int(n)}" if n else word


def grow_area(region: Any, size: tuple[int, int], margin: float) -> np.ndarray | None:
    """The drawn area grown by 'margin' x its larger side (a dilation, so a tight outline drawn ON the part edge gets
    background all round), clipped to the picture. None when there is no area."""
    if region is None or len(region) < 3:
        return None
    reg = np.asarray(region, np.float64).reshape(-1, 2)
    w, h = size
    lo, hi = reg.min(axis=0), reg.max(axis=0)
    r = max(0.0, float(margin)) * float(max(hi - lo))
    if r < 1.0:
        return np.column_stack([np.clip(reg[:, 0], 0, w - 1), np.clip(reg[:, 1], 0, h - 1)])
    q = min(1.0, 900.0 / float(max(hi - lo) + 2 * r + 4))
    off = lo - r - 2
    cw, ch = math.ceil((hi[0] - lo[0] + 2 * r + 4) * q) + 1, math.ceil((hi[1] - lo[1] + 2 * r + 4) * q) + 1
    m = np.zeros((ch, cw), np.uint8)
    cv2.fillPoly(m, [np.round((reg - off) * q * 16).astype(np.int32).reshape(-1, 1, 2)], 255, cv2.LINE_8, 4)
    k = max(1, round(r * q))
    m = cv2.dilate(m, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * k + 1, 2 * k + 1)))
    cs, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not cs:
        return None
    c = max(cs, key=cv2.contourArea).reshape(-1, 2).astype(np.float64) / q + off
    return np.column_stack([np.clip(c[:, 0], 0, w - 1), np.clip(c[:, 1], 0, h - 1)])


def _area_mask(poly: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    m = np.zeros((size[1], size[0]), np.uint8)
    cv2.fillPoly(m, [np.round(np.asarray(poly, np.float64) * 16).astype(np.int32).reshape(-1, 1, 2)], 255,
                 cv2.LINE_8, 4)
    return m


def _outside_polygon(poly: np.ndarray, size: tuple[int, int], pad: float = 4.0) -> np.ndarray:
    """One polygon covering the picture OUTSIDE 'poly' (a keyhole: frame, bridge, poly backwards) - the form the
    silhouette check's ignore list takes (one fillPoly per polygon)."""
    p = np.asarray(poly, np.float64).reshape(-1, 2)
    w, h = size
    i0 = int(np.argmin(p[:, 0] + p[:, 1]))
    inner = np.vstack([np.roll(p, -i0, axis=0), p[i0:i0 + 1]])
    outer = np.array([[-pad, -pad], [w + pad, -pad], [w + pad, h + pad], [-pad, h + pad], [-pad, -pad]])
    return np.vstack([outer, inner, outer[:1]])


def partmap_outline_confident(pm: dict[str, Any] | None, size: tuple[int, int]) -> tuple[bool, str]:
    """Is the part map's outline good enough to stand for the part (PTZREAL: on mosaics it beats a fresh
    segmentation: overlap 0.78 -> 0.93, 21 s -> 6 s)? Not when it is tiny, fills the whole picture / its region,
    or runs along the region border (the segmentation then took the whole area)."""
    if not isinstance(pm, dict) or not pm.get("outline") or len(pm["outline"]) < 8:
        return False, "the part map has no outline"
    try:
        out = np.asarray(pm["outline"], np.float64).reshape(-1, 2)
    except (TypeError, ValueError):
        return False, "the part map outline is not readable"
    if not np.isfinite(out).all():
        return False, "the part map outline is not readable"
    w, h = size
    a = abs(float(cv2.contourArea(out.astype(np.float32))))
    if a < 0.002 * w * h:
        return False, "the part map outline is very small"
    if a > 0.92 * w * h:
        return False, "the part map outline fills the whole picture"
    reg = pm.get("region")
    if reg and len(reg) >= 3:
        try:
            rp = np.asarray(reg, np.float64).reshape(-1, 2).astype(np.float32)
        except (TypeError, ValueError):
            rp = None
        if rp is not None:
            ra = abs(float(cv2.contourArea(rp)))
            if ra > 0 and a > 0.97 * ra:
                return False, "the part map outline fills its whole area"
            side = float(max(np.ptp(rp, axis=0)))
            d = np.array([abs(cv2.pointPolygonTest(rp, (float(x), float(y)), True)) for x, y in
                          out[:: max(1, len(out) // 300)]])
            if len(d) and float((d < 0.01 * side + 1.0).mean()) > 0.4:
                return False, "the part map outline runs along its area border"
    return True, "part map outline"


def hand_hint(texts: list[str], model: CadModel, twin: CadModel | None) -> dict[str, Any] | None:
    """The hand named by text read on the part (label / OCR / code content): a part number of one twin, or the word
    RH / LH. None when nothing (or both hands) is named."""
    up = " ".join(t for t in texts if isinstance(t, str)).upper()
    if not up.strip():
        return None
    found: dict[str, str] = {}
    for m in [model] + ([twin] if twin is not None else []):
        pn = str(m.part_number or "").upper()
        if pn and m.hand in ("RH", "LH") and re.search(r"(?<![A-Z0-9])" + re.escape(pn) + r"(?![0-9])", up):
            found.setdefault(m.hand, f"the part number {m.part_number} ({m.hand}) is printed on the part")
    words = set(re.findall(r"(?<![A-Z0-9])(RH|LH)(?![A-Z0-9])", up))
    for wd in words:
        found.setdefault(wd, f"the text on the part reads '{wd}'")
    if len(found) != 1:
        return None
    hand, why = next(iter(found.items()))
    return {"hand": hand, "evidence": why}


def _border_share(outer: np.ndarray, area: np.ndarray | None) -> float:
    """Share of a part outline that runs along the border of 'area' (within 1.2 % of its size + 2 px)."""
    if area is None or len(area) < 3 or len(outer) < 3:
        return 0.0
    ap = np.asarray(area, np.float64).reshape(-1, 2).astype(np.float32)
    side = float(max(np.ptp(ap, axis=0)))
    pts = np.asarray(outer, np.float64)[:: max(1, len(outer) // 400)]
    d = np.array([abs(cv2.pointPolygonTest(ap, (float(x), float(y)), True)) for x, y in pts])
    return float((d < 0.012 * side + 2.0).mean()) if len(d) else 0.0


def _side_and_hand_fn() -> Callable[..., dict[str, Any]] | None:
    """The A/B-side + hand decision. Lane HAND: inspect/hand.decide - the same decision as Inspect > Identify and the
    one-click wizard (text on the part, then the ribs / clip towers inside the outline), over both sides of both
    hands; it replaces auto_cad.side_and_hand here."""
    return _hand_decide


def _hand_decide(image: np.ndarray, candidates: list[dict[str, Any]], mask: Any = None, texts: Any = None,
                 fast: bool = False) -> dict[str, Any]:
    d = handmod.decide(image, [dict(c) for c in candidates], texts=list(texts or []), fast=fast)
    return {"side": d["side"], "hand": d["hand"], "part_number": d["part_number"], "confident": d["confident"],
            "decided_by": d["decided_by"], "evidence": d["evidence"], "scores": d["scores"]}


def _partmap_texts(pm: dict[str, Any] | None) -> list[str]:
    if not isinstance(pm, dict):
        return []
    out = [str(f.get("content")) for f in pm.get("features") or [] if isinstance(f, dict) and f.get("content")]
    ident = pm.get("identify")
    if isinstance(ident, dict):
        for key in ("text", "texts", "words"):
            v = ident.get(key)
            if isinstance(v, str):
                out.append(v)
            elif isinstance(v, list):
                out += [str(x) for x in v if isinstance(x, str)]
    return out


def _jsonable_sites(raw: Any, part: str) -> dict[str, Any]:
    """Clip sites of 'part' from a cad_feature_sites.json document ({"parts": {pn: {"clips": {name: [x,y,z]}}}})."""
    if not isinstance(raw, dict):
        return {}
    entry = (raw.get("parts") or {}).get(part) if isinstance(raw.get("parts"), dict) else None
    if not isinstance(entry, dict):
        return {}
    clips = entry.get("clips") or {}
    return dict(clips) if isinstance(clips, dict) else {}


def load_cad(folder: Path) -> CadModel:
    """The CAD model stored in a drawing folder (original.npz + original.json [+ sites.json])."""
    sites = {}
    meta = json.loads((folder / "original.json").read_text(encoding="utf-8-sig"))
    part = str(meta.get("part_number") or "")
    sp = folder / "sites.json"
    if sp.is_file():
        try:
            sites = _jsonable_sites(json.loads(sp.read_text(encoding="utf-8-sig")), part)
        except ValueError:
            sites = {}
    return load_model(folder / "original.npz", folder / "original.json", sites)


def _pca_pose(model: CadModel, size: tuple[int, int] = (1200, 900)) -> CameraPose:
    """A pose looking along the model's thinnest direction (the 'drawing view'), filling about 80 % of 'size'."""
    v = model.vertices[:: max(1, len(model.vertices) // 20000)]
    c = v.mean(axis=0)
    _u, _s, vt = np.linalg.svd(v - c, full_matrices=False)
    ax, ay, az = vt[0], vt[1], vt[2]
    if np.linalg.det(np.stack([ax, ay, az])) < 0:
        az = -az
    rot = np.stack([ax, ay, az])
    rv = cv2.Rodrigues(rot)[0].ravel()
    flat = (v - c) @ rot.T
    span = np.ptp(flat[:, :2], axis=0)
    f = 3000.0
    z = f * max(span[0] / (0.8 * size[0]), span[1] / (0.8 * size[1])) + float(np.ptp(flat[:, 2]))
    t = -rot @ c + np.array([0.0, 0.0, z])
    return CameraPose((float(rv[0]), float(rv[1]), float(rv[2])), (float(t[0]), float(t[1]), float(t[2])), f)


def cad_drawing_model(model: CadModel, *, source_step: str | None = None) -> dict[str, Any]:
    """The Drawings-store model of a CAD archive: summary, holes, sites and a projected 2D outline (drawing view)."""
    size = (1200, 900)
    pose = _pca_pose(model, size)
    mask = silhouette_mask(model, pose, size)
    cs, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    zc = float((model.vertices.mean(axis=0) @ pose.rotation().T + np.asarray(pose.tvec))[2])
    mm_per_px = zc / pose.f
    outline = []
    if cs:
        c = max(cs, key=cv2.contourArea).reshape(-1, 2).astype(np.float64)
        c = cv2.approxPolyDP(c.astype(np.float32).reshape(-1, 1, 2), 0.8, True).reshape(-1, 2).astype(np.float64)
        outline = c * mm_per_px
    holes = []
    hp = project(model.hole_centers, pose, size) if len(model.holes) else np.zeros((0, 2))
    for h, p in zip(model.holes, hp):
        holes.append({"id": h.id, "center_3d": [round(v, 3) for v in h.center], "diameter": round(2 * h.radius, 3),
                      "view": [round(float(p[0]) * mm_per_px, 3), round(float(p[1]) * mm_per_px, 3)]})
    sites = []
    if model.sites:
        names = list(model.sites)
        sp = project(np.array([model.sites[n] for n in names]), pose, size)
        for n, p in zip(names, sp):
            sites.append({"id": n, "center_3d": [round(v, 3) for v in model.sites[n]],
                          "view": [round(float(p[0]) * mm_per_px, 3), round(float(p[1]) * mm_per_px, 3)]})
    pts = np.asarray(outline, np.float64).reshape(-1, 2)
    lo = pts.min(axis=0) if len(pts) else np.zeros(2)
    hi = pts.max(axis=0) if len(pts) else np.zeros(2)
    loops = []
    if len(pts) >= 3:
        segs = split_by_corners(pts)
        loops.append({"id": "L001", "role": "outline", "parent": None, "layer": "silhouette",
                      "points": np.round(pts, 3).tolist(), "area": round(float(cv2.contourArea(pts.astype(np.float32))), 2),
                      "perimeter": round(perimeter(pts), 2),
                      "segments": [{"id": f"E{k + 1:02d}", "start": int(s["start"]), "end": int(s["end"]), "kind": "edge",
                                    "radius": None, "length": round(perimeter(seg_points(pts, s), closed=False), 2)}
                                   for k, s in enumerate(segs)], "shape": {"shape": "other"}})
    summ = model.summary()
    warnings = ["3D drawing: comparisons register the part's pose in the picture (part number and hand); the outline "
                "shown is the view along the part's thinnest direction."]
    return {"version": 1, "format": "cad3d", "units": "mm", "scale_known": True,
            "unit_note": "3D CAD mesh in millimetres", "bbox": [round(float(lo[0]), 3), round(float(lo[1]), 3),
                                                                 round(float(hi[0]), 3), round(float(hi[1]), 3)],
            "outline": "L001" if loops else None, "loops": loops, "paths": [], "notes": [], "dimensions": [],
            "warnings": warnings,
            "summary": {"outline_size": [round(float(hi[0] - lo[0]), 2), round(float(hi[1] - lo[1]), 2)],
                        "outline_area": loops[0]["area"] if loops else 0.0, "holes": len(holes), "slots": 0,
                        "cutouts": 0, "hole_diameters": sorted(h["diameter"] for h in holes), "outlines": 1,
                        "loops": len(loops), "open_paths": 0, "notes": 0, "dimensions": 0,
                        "clip_sites": len(sites)},
            "cad": {**summ, "mounting_holes": holes, "sites": sites, "source_step": source_step,
                    "view_pose": pose.to_dict()},
            "info": {}}


def step_document_model(filename: str, data: bytes) -> dict[str, Any]:
    head = data[:4000].decode("latin-1", "replace")
    names = []
    for key in ("FILE_NAME", "FILE_DESCRIPTION"):
        i = head.find(key)
        if i >= 0:
            names.append(head[i:head.find(";", i) + 1][:300])
    return {"version": 1, "format": "step", "units": "mm", "scale_known": True,
            "unit_note": "STEP source document (not tessellated on this station)", "bbox": [0, 0, 0, 0],
            "outline": None, "loops": [], "paths": [], "notes": [{"text": n, "pos": None, "height": 0, "kind": "header"}
                                                                for n in names],
            "dimensions": [],
            "warnings": ["STEP is kept as the source document only: this station has no CAD kernel to turn STEP into "
                         "a mesh. Upload the processed mesh (part .npz + .json from the CAD export) to compare parts."],
            "summary": {"outline_size": [0, 0], "outline_area": 0, "holes": 0, "slots": 0, "cutouts": 0,
                        "hole_diameters": [], "outlines": 0, "loops": 0, "open_paths": 0, "notes": len(names),
                        "dimensions": 0}, "info": {"filename": filename}}


def _filled(part: PartShape, shape: tuple[int, int]) -> np.ndarray:
    m = np.zeros(shape, np.uint8)
    cv2.fillPoly(m, [np.round(part.outer * 16).astype(np.int32).reshape(-1, 1, 2)], 255, cv2.LINE_8, 4)
    return m


def compare_cad(image: np.ndarray, model: CadModel, *, region: Any = None, partmap: dict[str, Any] | None = None,
                tolerance_mm: float = 2.0, twin: CadModel | None = None, focal: float | None = None,
                progress: Callable[[float, str], None] | None = None, capture_kind: str | None = None,
                use_partmap: Any = "auto", area_margin: float = AREA_MARGIN,
                hint_text: str | list[str] | None = None, start_poses: dict[str, Any] | None = None,
                fast: bool = True, cancel_check: Callable[[], None] | None = None,
                _second_pass: bool = False, _focal_source: str | None = None,
                _min_start_iou: float | None = None) -> dict[str, Any]:
    """Compare the part in 'image' with a 3D drawing (see the module doc).

    region: the area drawn round the part (picture px) - grown by 'area_margin' x its size before the part is
    segmented, so the verdict does not depend on how tightly it was drawn; where the fitted drawing still leaves the
    grown area, that part is not judged and the report says "The area cuts the part".
    partmap / use_partmap: the part map's outline stands for the part when use_partmap is True, or "auto" (default)
    and the outline is confident (partmap_outline_confident); False = always segment.
    twin: the other hand's model. The hand is decided by clcvision.inspect.auto_cad.side_and_hand (A side / B side
    first) when that module is installed, helped by text on the part (hint_text, part map text: "RH" / "LH" or a twin's
    part number); without it the better silhouette fit names the hand (the behaviour before).
    start_poses (lane SPEED3): {part number: pose} found before on this picture - by Identify (also read from
    partmap["identify"]) or by an earlier compare (the capture artifact cad-pose.json, inspect/cadpose.py). The
    registration then only refines that pose (cad.register fast=True: ~0.3 s instead of a view search); without one
    for the twin, the twin starts from the drawing's pose turned over (as Identify does), and the side check renders
    with auto_cad.shade_fast. Without any start pose the compare is the one of before (full view search, side by side
    in worker processes, identical results). fast=False refines start poses with the full-quality fit instead.

    Lane COMPARE (2026-11-26, live false NG 'Short shot 4.1 %' on the good RH part):
    - focal: without a given focal length the start poses' own one is used (Identify lines the drawing up with the
      camera's known focal length; the route passes none). Only when none is known is 0.615 x width assumed, and then,
      before an NG is called, the fit is tried at other lens focal lengths (_focal_sweep) and the best one kept.
    - the part is cut out round the start pose (Identify / an earlier compare on this picture) when there is one, so a
      wide area judges the same as a close one; without a start pose an area that holds more than the part (the
      cut-out runs along its line) with a poor fit is refused with plain advice instead of a verdict on furniture.
    - the verdict and its limits are explained in plain words (judged["explain"], judged["can_see"]).
    """
    prog = progress or (lambda f, t: None)
    t0 = time.perf_counter()
    img = to_bgr(image)
    h, w = img.shape[:2]
    tol = float(tolerance_mm)
    warnings: list[str] = []
    models_all = [model] + ([twin] if twin is not None else [])
    starts = _start_poses(start_poses, partmap, (w, h), models_all)
    focal_px, focal_source = _resolve_focal(focal, starts, w)
    if _focal_source:
        focal_source = _focal_source
    seg_region = region
    cut_out: dict[str, Any] = {"source": "drawn area" if region is not None and len(region) >= 3 else None}
    if region is not None and len(region) >= 3:
        sb = _start_box(starts, start_poses, models_all, (w, h), region)
        if sb is not None:
            seg_region = sb["polygon"]
            cut_out = {"source": "round the pose found before", "from": sb["from"], "box": sb["box"],
                       "drawn_to_part": sb["drawn_to_part"]}
    prog(0.05, "Finding the part")
    part = None
    pm_ok, pm_why = partmap_outline_confident(partmap, (w, h)) if partmap else (False, "no part map")
    want_pm = use_partmap is True or (isinstance(use_partmap, str) and use_partmap.lower() in ("yes", "true", "on")) \
        or (use_partmap == "auto" and pm_ok)
    reseg: dict[str, Any] = {}
    hand_mask = None
    if region is not None and len(region) >= 3:
        # lane HAND: a drawn area -> the part cut out the way Identify and the wizard do it (inspect/hand.part_mask:
        # GrabCut with a wide background ring), before the part map's outline (QA4 live: the part map of a too-wide
        # area was the drawer cabinet) and before the colour split (it took the cabinet behind the part's concave
        # edge for part, and the drawing then lined up as the other hand: NG 'short shot 8.7 %')
        try:
            hm, hm_info = handmod.part_mask(img, np.asarray(seg_region, np.float64).reshape(-1, 2), fill_holes=False)
        except cv2.error:            # pragma: no cover - degenerate picture
            hm, hm_info = None, {"loose": True, "why": "GrabCut failed"}
        reseg["hand_mask"] = {k: v for k, v in hm_info.items() if k in ("share", "border", "loose", "why", "ms")}
        if hm is not None and not hm_info.get("loose"):
            got = _shape_from_mask(hm, hm_info)
            if got is not None:
                part, hand_mask = got, hm
                reseg["used"] = "hand mask"
    if part is None and partmap and want_pm:
        part = from_partmap(partmap)
    elif part is None and partmap and use_partmap == "auto":
        warnings.append(f"The part map outline was not used ({pm_why}): the part was found in the picture again.")
    user_area = None
    if region is not None and len(region) >= 3:
        user_area = np.asarray(region, np.float64).reshape(-1, 2)
    elif part is not None and isinstance(partmap, dict) and partmap.get("region") and len(partmap["region"]) >= 3:
        try:
            user_area = np.asarray(partmap["region"], np.float64).reshape(-1, 2)
        except (TypeError, ValueError):
            user_area = None
    grown = grow_area(user_area, (w, h), area_margin) if user_area is not None else None
    if part is None:
        try:
            part = segment_part(img, region)
        except SegmentError as exc:
            if grown is None:
                raise DrawingError(str(exc), exc.action) from exc
            part, reseg["first"] = None, str(exc)
        # QA2 #6: an area drawn ON the part edge puts the background sample (a ring just inside the area) on the
        # part: the colour split then fails (GrabCut fallback), the part fills most of the area or runs along its
        # border. Find the part again in the area grown by the margin and keep the cleaner of the two.
        touch = _border_share(part.outer, user_area) if part is not None and user_area is not None else 0.0
        info1 = part.info if part is not None else {}
        tight = part is None or touch > 0.05 or info1.get("method") == "grabcut" or             float(info1.get("part_share") or 0.0) > 0.6
        if grown is not None and tight:
            reseg.update(touch_drawn=round(touch, 3), first_method=info1.get("method"),
                         first_share=info1.get("part_share"))
            try:
                p2 = segment_part(img, grown)
                touch2 = _border_share(p2.outer, grown)
                reseg.update(touch_grown=round(touch2, 3), grown_method=p2.info.get("method"))
                worse = touch2 > touch + 0.05 or (p2.info.get("method") == "grabcut" and
                                                  info1.get("method") == "colour distance")
                if part is None or not worse:
                    part = p2
                    reseg["used"] = "grown area"
            except SegmentError as exc:
                if part is None:
                    raise DrawingError(str(exc), exc.action) from exc
                reseg["grown_error"] = str(exc)
    lo = np.floor(part.outer.min(axis=0)).astype(int)
    hi = np.ceil(part.outer.max(axis=0)).astype(int)
    pad = 10
    box = (max(0, lo[0] - pad), max(0, lo[1] - pad), min(w, hi[0] + pad), min(h, hi[1] + pad))
    mask = hand_mask if hand_mask is not None else _filled(part, (h, w))
    timings = {"part_ms": round((time.perf_counter() - t0) * 1000.0, 1)}
    prog(0.2, f"Registering {model.part_number} {model.hand}".strip())
    t1 = time.perf_counter()
    tried = []
    start_used: dict[str, str] = {}
    # lane HAND: both sides of both hands (each drawing on its own - from its start pose when there is one - and
    # each turned over from the other); the side module (_side_and_hand_fn -> inspect/hand.decide, shared with
    # Identify and the wizard: text on the part, then the ribs / clip towers inside the outline) picks one
    models = [model] + ([twin] if twin is not None else [])
    try:
        hyps = handmod.hypotheses(img, mask, box, models, focal=focal_px, fast=fast,
                                  check=cancel_check,
                                  start_poses={pn: sp for pn, (sp, _how) in starts.items() if sp is not None},
                                  min_start_iou=START_MIN_IOU if _min_start_iou is None else _min_start_iou, register_fn=lambda *a, **k: register(*a, **k),
                                  progress=lambda fr, t: prog(0.2 + 0.35 * fr, t))
    except handmod.HandError as exc:
        raise DrawingError(f"The 3D drawing could not be lined up with the part: {exc}",
                           "Check that this is the right part number, that the whole part is in the picture and in the "
                           "drawn area, and try again.") from exc
    for c in hyps:
        if c.get("started"):
            start_used.setdefault(c["part_number"], str(starts.get(c["part_number"], (None, "start pose"))[1]))
    for c in hyps:
        src = str(c.get("source") or "")
        if src.startswith("turned over from ") and src[len("turned over from "):] in start_used:
            start_used.setdefault(c["part_number"], "the drawing's pose turned over")
    timings["register_ms"] = round((time.perf_counter() - t1) * 1000.0, 1)
    # ------------------------------------------------------------------ side, then hand
    t_h = time.perf_counter()
    texts = _partmap_texts(partmap)
    if isinstance(hint_text, str):
        texts.append(hint_text)
    elif isinstance(hint_text, list):
        texts += [str(x) for x in hint_text if isinstance(x, str)]
    hint = hand_hint(texts, model, twin)
    decision: dict[str, Any] = {"method": "silhouette", "side": None, "confident": True, "evidence": [],
                                "scores": []}
    sh_fn = _side_and_hand_fn() if twin is not None and len({c["part_number"] for c in hyps}) > 1 else None
    if sh_fn is not None:
        cands = [{k: c[k] for k in ("part_number", "hand", "model", "pose", "iou", "side", "source", "edge_fit_px")}
                 for c in hyps]
        try:
            try:
                sh = sh_fn(img, cands, mask=mask, texts=texts, fast=False)
            except TypeError:
                try:
                    sh = sh_fn(img, cands, mask=mask, texts=texts)
                except TypeError:
                    sh = sh_fn(img, cands, mask=mask)
        except Exception as exc:  # noqa: BLE001 - a failing helper must not fail the comparison
            sh = None
            decision["evidence"].append(f"The side check failed ({type(exc).__name__}); only the outline is left, "
                                        f"and {OUTLINE_ONLY}.")
        if isinstance(sh, dict):
            by = str(sh.get("decided_by") or "")
            decision = {"method": "side and hand", "side": sh.get("side"), "decided_by": by or None,
                        "hand": sh.get("hand") if sh.get("hand") in ("RH", "LH") else None,
                        "confident": bool(sh.get("confident")) and sh.get("hand") in ("RH", "LH"),
                        "evidence": [str(e) for e in (sh.get("evidence") or [])][:12],
                        "scores": sh.get("scores") if isinstance(sh.get("scores"), list) else [],
                        "part_number": sh.get("part_number")}
            # an outline-only difference is never a confident hand (mirror twins have mirror outlines): the side
            # module reports it as decided_by "outline", confident False (lead decision, lane RUNTIME2); a side
            # module that still calls it confident is overruled
            if by == "outline":
                decision["confident"] = False
    # geometry (pose, silhouette, holes): the decided hypothesis (its part number and side); unsure -> the best
    # outline overlap (a mirror twin at the mirrored pose has nearly the same silhouette, so short shot / flash are
    # judged the same whichever hand the part is)
    geo = None
    if decision.get("confident") and decision.get("part_number"):
        mine = [c for c in hyps if c["part_number"] == decision["part_number"]]
        same_side = [c for c in mine if c["side"] == decision.get("side")]
        geo = max(same_side or mine, key=lambda c: c["iou"]) if (same_side or mine) else None
    if geo is None:
        geo = max(hyps, key=lambda c: c["iou"])
    by_pn: dict[str, dict[str, Any]] = {}
    for c in sorted(hyps, key=lambda c: -c["iou"]):
        by_pn.setdefault(c["part_number"], c)
    by_pn[geo["part_number"]] = geo
    tried = sorted(((float(c["iou"]), c["model"], _Fit(c)) for c in by_pn.values()), key=lambda x: -x[0])
    own = next((x for x in tried if x[1] is model), (0.0, model, RegistrationError("not lined up")))
    best_iou, best_model, reg = float(geo["iou"]), geo["model"], _Fit(geo)
    pose = reg.pose
    if twin is None:
        decision["side"] = geo["side"]
    if decision["method"] == "silhouette":
        decision["hand"] = best_model.hand if twin is not None else None
        if twin is not None:
            # only the outline is left here (the side check is missing or failed): never a confident hand
            decision.update(confident=False, decided_by="outline")
            decision["evidence"].append(f"silhouette overlap {model.hand} {own[0]:.3f}, " + ", ".join(
                f"{c.hand} {float(i):.3f}" for i, c, _r in tried if c is not model))
    if hint is not None:
        decision["evidence"].append(hint["evidence"])
        if twin is not None and decision["method"] == "silhouette" and hint["hand"] != decision["hand"] and \
                _side_and_hand_fn() is None:
            # text on the part against a bare silhouette: a mirror twin seen from the back has the other hand's
            # silhouette, so the text wins
            decision.update(hand=hint["hand"], confident=True, method="text on the part")
        elif not decision["confident"]:
            decision.update(hand=hint["hand"], confident=True, method="text on the part")
        elif decision["hand"] and decision["hand"] != hint["hand"]:
            warnings.append(f"The text on the part says {hint['hand']} but the shape says {decision['hand']}: "
                            "check the part.")
            decision["confident"] = False
    timings["hand_ms"] = round((time.perf_counter() - t_h) * 1000.0, 1)
    if decision["confident"] and decision.get("hand") and geo["hand"] != decision["hand"]:
        # lane HAND: the hand came from text on the part after the side check: the geometry follows it (the hand's
        # best hypothesis among the outlines that fit, by its inside)
        mine = [c for c in hyps if c["hand"] == decision["hand"]]
        if mine:
            top_iou = max(c["iou"] for c in hyps)
            inside = {(s.get("part_number"), s.get("side")): float(s.get("structure") or 0.0)
                      for s in decision.get("scores") or [] if isinstance(s, dict)}
            geo = max(mine, key=lambda c: (c["iou"] >= top_iou - handmod.OUTLINE_BAND,
                                           inside.get((c["part_number"], c["side"]), 0.0), c["iou"]))
            by_pn[geo["part_number"]] = geo
            tried = sorted(((float(c["iou"]), c["model"], _Fit(c)) for c in by_pn.values()), key=lambda x: -x[0])
            own = next((x for x in tried if x[1] is model), own)
            best_iou, best_model, reg = float(geo["iou"]), geo["model"], _Fit(geo)
            pose = reg.pose
            if not decision.get("side"):
                decision["side"] = geo["side"]
    # ------------------------------------------------------------------ lane COMPARE: area and focal length
    started = any(c.get("started") for c in hyps)
    border = float((reseg.get("hand_mask") or {}).get("border") or 0.0)

    def second_pass(poses: dict[str, Any]) -> dict[str, Any] | None:
        """The compare again, cut out round 'poses' (this picture's first fit, kept as the start at >= SECOND_START_MIN
        overlap); None (go on with the first pass) when it fails or lines the drawing up worse (25c476: a dropped
        first fit and a fresh search gave overlap 0.75 and 2.2 px/mm)."""
        try:
            rep2 = compare_cad(
                image, model, region=region, partmap=partmap, tolerance_mm=tolerance_mm, twin=twin,
                focal=focal_px if focal_source != "assumed" else focal, progress=progress, capture_kind=capture_kind,
                use_partmap=use_partmap, area_margin=area_margin, hint_text=hint_text, start_poses=poses, fast=fast,
                cancel_check=cancel_check, _second_pass=True, _focal_source=focal_source,
                _min_start_iou=SECOND_START_MIN)
        except DrawingError:
            return None
        if float(rep2["transform"].get("iou") or 0.0) < best_iou - SECOND_WORSE:
            return None
        return _again(t0, rep2)

    if not _second_pass and cut_out.get("source") == "round the pose found before":
        # the pose found before placed the cut-out; when the drawing lines up elsewhere (a rough start pose: the box
        # clipped the part's tip on 25c476 and it read 'missing') cut the part out again round the fit
        fitted = {c["part_number"]: {"pose": c["pose"].to_dict(), "iou": round(float(c["iou"]), 4),
                                     "source": "the first fit in the cut-out"} for c in by_pn.values()}
        nb = _start_box({pn: (CameraPose.from_dict(v["pose"]), v["source"]) for pn, v in fitted.items()}, fitted,
                        models_all, (w, h), region)
        if nb is not None and max(abs(a - b) for a, b in zip(nb["box"], cut_out["box"])) > RECUT_MOVE_PX:
            rep2 = second_pass(fitted)
            if rep2 is not None:
                return rep2
            warnings.append("Cutting the part out again round the fitted drawing did not line it up better: the "
                            "first cut-out is judged.")
    if user_area is not None and cut_out.get("source") == "drawn area" and not started:
        fit_box = _pose_box(best_model, pose, (w, h))
        drawn_px = float(cv2.contourArea(user_area.astype(np.float32)))
        if not _second_pass and fit_box is not None and best_iou >= FIT_GOOD and \
                drawn_px > SECOND_PASS_WIDE * fit_box[4]:
            # a wide area without a pose found before: cut the part out again round the drawing as it lined up
            again = {c["part_number"]: {"pose": c["pose"].to_dict(), "iou": round(float(c["iou"]), 4),
                                        "source": "the first fit in the drawn area"} for c in by_pn.values()}
            rep2 = second_pass(again)
            if rep2 is not None:
                return rep2
        if border > LOOSE_AREA_BORDER and (best_iou < FIT_GOOD or not decision["confident"]):
            raise DrawingError(
                f"The drawn area holds more than the part: what stands out runs along the drawn line for "
                f"{100.0 * border:.0f} % of its outline, and the drawing lines up only loosely (outline overlap "
                f"{best_iou:.2f}; a good fit is {FIT_GOOD:.2f} or more{'' if decision['confident'] else ', hand not sure'})"
                " - a verdict here would judge the furniture, not the part.",
                "Draw the area round the part (a little wider than the part is enough), or press Identify first: the "
                "compare then cuts the part out round the pose Identify found, whatever area is drawn.")
    focal_info: dict[str, Any] = {"focal_px": round(float(focal_px), 1), "source": focal_source}
    if focal_source == "assumed":
        quick = _material_at(img, best_model, pose, (w, h), user_area, grown, tol, hand_mask, part.outer)
        if _material_reasons(quick["judged"]):
            # before an NG on an assumed lens: the wrong focal length bends the drawing's outline (live: 4.1 %
            # 'missing' on the good part at the assumed 1181 px, 2.0 % at the camera's 1604 px)
            t_f = time.perf_counter()
            g = _focal_sweep(img, best_model, pose, box, mask, cancel_check)
            focal_info["tried"] = [round(ASSUMED_FOCAL * w * k, 1) for k in FOCAL_SWEEP]
            if g is not None and float(g.iou) >= best_iou + FOCAL_GAIN:
                focal_info.update(focal_px=round(float(g.pose.f), 1), source="estimated from the fit",
                                  overlap_before=round(best_iou, 4), overlap_after=round(float(g.iou), 4))
                geo = dict(geo, pose=g.pose, iou=float(g.iou), edge_fit_px=float(g.edge_fit_px)
                           if math.isfinite(float(g.edge_fit_px)) else None)
                by_pn[geo["part_number"]] = geo
                tried = sorted(((float(c["iou"]), c["model"], _Fit(c)) for c in by_pn.values()), key=lambda x: -x[0])
                own = next((x for x in tried if x[1] is model), own)
                best_iou, reg = float(geo["iou"]), _Fit(geo)
                pose = reg.pose
            timings["focal_ms"] = round((time.perf_counter() - t_f) * 1000.0, 1)
    hand_found = decision.get("hand") if decision["confident"] else None
    wrong_hand = twin is not None and hand_found is not None and hand_found != model.hand
    if twin is not None and not decision["confident"]:
        side = decision.get("side")
        where = " (seen from the B side)" if side == "B" else (" (the visible side could not be told)" if side == "?"
                                                                else "")
        warnings.insert(0, f"{NO_HAND}{where}: short shot and flash are judged against the better-fitting "
                           f"{best_model.part_number} {best_model.hand}.")
        if decision.get("decided_by") == "outline":
            warnings.insert(1, f"Only the outline separates the two drawings, and {OUTLINE_ONLY}: mirror twins have "
                               "mirror outlines. Read the label or check the hand by eye.")
    if twin is None and hint is not None and hint["hand"] != model.hand and model.hand in ("RH", "LH"):
        warnings.append(f"The text on the part says {hint['hand']}, the drawing is {model.hand}: check that this is "
                        "the right drawing (the other hand's drawing is not on file).")
    hand_model = model if not wrong_hand else (twin if twin is not None and twin.hand == hand_found else best_model)
    prog(0.6, "Comparing with the drawing")
    t2 = time.perf_counter()
    mat = _material_at(img, best_model, pose, (w, h), user_area, grown, tol, hand_mask, part.outer)
    poly, ppm, zc, ignore, stats = mat["poly"], mat["ppm"], mat["zc"], mat["ignore"], mat["stats"]
    # ------------------------------------------------------------------ does the area cut the part? (QA2 #6)
    area_info: dict[str, Any] = {"drawn": user_area is not None, "margin": round(float(area_margin), 3),
                                 "grown_px": np.round(grown, 1).tolist()[:400] if grown is not None else None,
                                 "outside_drawn_pct": 0.0, "outside_grown_pct": 0.0, "cuts_part": False,
                                 "segmentation": reseg or None, "cut_out": cut_out,
                                 "second_pass": bool(_second_pass)}
    sil_px = mat["sil_px"]
    if user_area is not None and sil_px > 0:
        out_user = mat["out_user"]
        area_info["outside_drawn_pct"] = round(100.0 * out_user, 2)
        area_info["outside_grown_pct"] = round(100.0 * mat["out_grown"], 2)
        drawn_px = mat["drawn_px"]
        if drawn_px > 0 and sil_px / drawn_px < WIDE_AREA:
            if cut_out.get("source") == "round the pose found before" or _second_pass:
                warnings.append(f"The drawn area is about {drawn_px / sil_px:.0f} times the part: the part was cut out "
                                "round the drawing as it lined up, so furniture in the area is not judged.")
            else:
                warnings.append(f"The drawn area is about {drawn_px / sil_px:.0f} times the part: furniture next to the "
                                "part can be judged as flash and the hand may not be told - draw the area closer round "
                                "the part.")
        if out_user > CUT_SHARE:
            area_info["cuts_part"] = True
            msg = (f"The area cuts the part: draw it a little wider ({100.0 * out_user:.0f} % of the drawing's "
                   "outline lies outside the drawn area")
            msg += (": that part was not judged)." if ignore else "; it was judged with a margin round the area).")
            warnings.insert(0, msg)
    # per-edge deviation (signed: + part beyond the drawing, - missing), in mm at the part's depth
    outer_pts, outer_n = part.outer_with_normals(0.5)
    tree = cKDTree(outer_pts)
    segs = split_by_corners(poly)
    seg_out = []
    all_dev = []
    for k, sg in enumerate(segs):
        p = resample(seg_points(poly, sg), 1.0, closed=False)[0]
        d, j = tree.query(p)
        sign = np.where(((p - outer_pts[j]) * outer_n[j]).sum(axis=1) > 0, -1.0, 1.0)
        dev = d * sign / ppm
        all_dev.append(dev)
        ia = int(np.argmax(np.abs(dev)))
        thin = np.linspace(0, len(p) - 1, min(len(p), 120)).astype(int)
        p90 = float(np.percentile(np.abs(dev), 90))
        seg_out.append({"id": f"E{k + 1:02d}", "kind": "edge", "radius": None,
                        "length": round(perimeter(p, closed=False) / ppm, 2), "max_dev": round(float(abs(dev[ia])), 3),
                        "signed_max": round(float(dev[ia]), 3), "mean_dev": round(float(np.abs(dev).mean()), 3),
                        "p90_dev": round(p90, 3),
                        "status": "ok" if p90 <= tol else "out", "where_px": np.round(p[ia], 1).tolist(),
                        "points_px": np.round(p[thin], 1).tolist(), "dev": np.round(dev[thin], 3).tolist()})
    devs = np.concatenate(all_dev) if all_dev else np.zeros(1)
    features = []
    if len(best_model.holes):
        hp = project(best_model.hole_centers, pose, (w, h))
        for hole, p in zip(best_model.holes, hp):
            r_px = hole.radius * pose.f / max(1e-6, float((np.asarray(hole.center) @ pose.rotation().T + np.asarray(pose.tvec))[2]))
            entry = {"id": hole.id, "name": plain_name(hole.id), "type": "hole", "center_px": None,
                     "drawing": {"diameter": round(2 * hole.radius, 3)}, "polygon_px": []}
            if not np.isfinite(p).all() or not (0 <= p[0] < w and 0 <= p[1] < h):
                entry.update(status="out of view", note="Outside the picture.")
            else:
                entry["center_px"] = np.round(p, 1).tolist()
                entry["polygon_px"] = np.round(np.column_stack([p[0] + r_px * np.cos(np.linspace(0, 6.283, 24)),
                                                                p[1] + r_px * np.sin(np.linspace(0, 6.283, 24))]),
                                               1).tolist()
                ring = np.column_stack([p[0] + 0.5 * r_px * np.cos(np.linspace(0, 6.283, 16)),
                                        p[1] + 0.5 * r_px * np.sin(np.linspace(0, 6.283, 16))])
                pts = np.vstack([p[None, :], ring])
                open_share = 1.0 - float(part.contains_fast(pts).mean())
                entry["open_share"] = round(open_share, 3)
                if open_share >= 0.5:
                    entry["status"] = "found"
                else:
                    entry["status"] = "not seen"
                    entry["note"] = ("No opening seen here: the hole may be missing, or it faces away from the camera "
                                     "(seen side-on it looks closed).")
            features.append(entry)
    for name, xyz in (best_model.sites or {}).items():
        p = project(np.array([xyz]), pose, (w, h))[0]
        inside_pic = bool(np.isfinite(p).all() and 0 <= p[0] < w and 0 <= p[1] < h)
        features.append({"id": name, "name": plain_name(name), "type": "clip site",
                         "status": "located" if inside_pic else "out of view",
                         "center_px": np.round(p, 1).tolist() if inside_pic else None, "polygon_px": [],
                         "note": "Clip tower position from the drawing." if inside_pic else "Outside the picture."})
    material = {"missing": [], "extra": []}
    for kind, key in (("missing", "missing_contours"), ("extra", "extra_contours")):
        for c in stats[key][:30]:
            c = np.asarray(c, np.float64)
            a = float(cv2.contourArea(c.astype(np.float32))) / (ppm * ppm)
            material[kind].append({"kind": kind, "area": round(a, 2), "center_px": np.round(c.mean(axis=0), 1).tolist(),
                                   "polygon_px": np.round(c, 1).tolist()[:200], "depth": None})
    timings["compare_ms"] = round((time.perf_counter() - t2) * 1000.0, 1)
    reasons = []
    if wrong_hand:
        if decision["method"] == "silhouette":
            reasons.append(f"Wrong hand: the part fits {best_model.part_number} {best_model.hand} better than "
                           f"{model.part_number} {model.hand} (overlap {best_iou:.2f} against {own[0]:.2f}).")
        else:
            other = twin if twin is not None and twin.hand == hand_found else None
            pn = f"{other.part_number} {other.hand}" if other is not None else hand_found
            why = "; ".join(decision["evidence"][:2]) or decision["method"]
            reasons.append(f"Wrong hand: the part is {pn}, the drawing is {model.part_number} {model.hand} ({why}).")
    out = [s for s in seg_out if s["status"] == "out"]
    # the verdict is the station's silhouette check (inspect.silhouette default limits); the per-edge deviations of a
    # 3D part are shown for information (a 3D edge at another depth than the part's centre reads a few mm off)
    # lane HAND: judged on what BOTH the station's silhouette check and the part cut-out (inspect/hand.part_mask)
    # call missing / extra, and only on areas thicker than an edge band: on the live black RH panel the dark side
    # walls and flanges against the dark cabinet read as "no material" (8 % short shot on the good part)
    judged = mat["judged"]
    reasons += _material_reasons(judged)
    judged["focal"] = focal_info
    if judged["band_missing_pct"] + judged["band_extra_pct"] + judged.get("side_wall_missing_pct", 0.0) >= 0.5:
        warnings.append(f"Not judged: thin bands along the edge (up to {BAND_MM:g} mm wide: "
                        f"{judged['band_missing_pct']:.1f} % 'missing', {judged['band_extra_pct']:.1f} % 'extra') and "
                        f"side walls seen edge-on ({judged.get('side_wall_missing_pct', 0.0):.1f} % 'missing') - dark "
                        "walls and flanges against a dark background read as background, and the moulding is not the "
                        "drawing to the millimetre. Small defects need the program's taught good outline (Silhouette "
                        "tool).")
    if stats["out_of_view_pct"] > 1.0:
        reasons.append(f"{stats['out_of_view_pct']:.0f} % of the part is outside the picture.")
    verdict = "NG" if reasons else "OK"
    if not reasons:
        reasons.append(f"No short shot or flash the compare can see at this scale (judged: missing "
                       f"{judged['missing_pct']:.1f} %, largest {judged['largest_missing_mm2']:.0f} mm\u00b2; extra "
                       f"{judged['extra_pct']:.1f} %, largest {judged['largest_extra_mm2']:.0f} mm\u00b2).")
    if judged.get("can_see"):
        warnings.append(judged["can_see"])
    if focal_info.get("source") == "estimated from the fit":
        warnings.append(f"The camera's focal length is not known: the drawing lined up best at {focal_info['focal_px']:.0f} "
                        f"px (outline overlap {focal_info['overlap_before']:.2f} -> {focal_info['overlap_after']:.2f}). "
                        "Press Identify first, or calibrate the camera, for exact sizes.")
    elif focal_info.get("source") == "assumed":
        warnings.append(f"The camera's focal length is not known: {focal_info['focal_px']:.0f} px was assumed. Press "
                        "Identify first, or calibrate the camera, for exact sizes.")
    if out:
        worst = max(out, key=lambda s: s["p90_dev"])
        warnings_edges = [f"{len(out)} of {len(seg_out)} edges lie more than {tol:g} mm from the drawing for most of "
                          f"their length (worst {worst['id']}, {worst['signed_max']:+.1f} mm); the verdict uses the "
                          "silhouette check."]
    else:
        warnings_edges = []
    n_oov = sum(1 for f in features if f["status"] == "out of view")
    if n_oov:
        names = [f["name"] for f in features if f["status"] == "out of view"]
        warnings_edges.append(f"Out of view: {short_list(names)}.")
    warnings = warnings + warnings_edges + [
        "Sizes are in mm at the part's distance from the camera (from the registered 3D pose).",
        "Mounting holes that face away from the camera look closed; they are reported as not seen, not as missing."]
    timings["total_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
    rv, tv = pose.rvec, pose.tvec
    return {
        "version": 1, "kind": "cad3d", "verdict": verdict, "reasons": reasons, "tolerance": tol, "unit": "mm",
        "scale": {"px_per_mm": round(ppm, 5), "source": "3D pose", "note": "Scale from the registered 3D pose.",
                  "drawing_units": "mm"},
        "transform": {"pose": pose.to_dict(), "iou": round(float(reg.iou), 4),
                      "edge_fit_px": None if not math.isfinite(reg.edge_fit_px) else round(reg.edge_fit_px, 2),
                      "mirrored": False, "angle_deg": round(math.degrees(float(np.linalg.norm(rv))), 2),
                      "scale_px_per_unit": round(ppm, 5), "distance_mm": round(zc, 1),
                      "candidates": [{"part_number": c.part_number, "hand": c.hand, "iou": round(float(i), 4),
                                      "pose": None if isinstance(r_, Exception) else r_.pose.to_dict(),
                                      "start": start_used.get(c.part_number)}
                                     for i, c, r_ in tried], "tvec": [round(v, 2) for v in tv],
                      "start": start_used.get(best_model.part_number), "fast": bool(fast),
                      "fitted": f"{best_model.part_number} {best_model.hand}".strip()},
        "hand": {"expected": model.hand,
                 "found": (hand_found or decision.get("hand") or best_model.hand) if twin is not None else best_model.hand,
                 "part_number": (hand_model.part_number if hand_found else best_model.part_number),
                 "wrong_hand": wrong_hand, "checked_twin": twin is not None,
                 "confident": bool(decision["confident"]) if twin is not None else None,
                 "side": decision.get("side"), "method": decision["method"],
                 "evidence": decision["evidence"], "scores": _plain(decision.get("scores") or [])},
        "silhouette": {k: (round(float(v), 3) if isinstance(v, (int, float)) and math.isfinite(float(v)) else None)
                       for k, v in stats.items() if not k.endswith("_contours")},
        "judged": judged,
        "area": area_info,
        "part": {"source": part.source, "outline_px": np.round(part.outer[np.linspace(0, len(part.outer) - 1,
                 min(800, len(part.outer))).astype(int)], 1).tolist(), "holes_px": [], "area": None,
                 "info": part.info, "markings_ignored": len(part.markings),
                 "partmap": {"used": part.source == "part map", "confident": pm_ok, "why": pm_why,
                             "capture_kind": capture_kind, "setting": str(use_partmap)}},
        "outline": {"max_dev": round(float(np.abs(devs).max()), 3), "mean_dev": round(float(np.abs(devs).mean()), 3),
                    "within_share": round(float((np.abs(devs) <= tol).mean()), 4), "segments_out": len(out),
                    "segments": len(seg_out), "id": "L001", "segments_list": seg_out},
        "features": features, "material": material,
        "summary": {"edges": len(seg_out), "edges_out": len(out), "features": len(features),
                    "found": sum(1 for f in features if f["status"] in ("found", "located")),
                    "missing": 0, "moved": 0, "wrong_size": 0, "extra": 0,
                    "not_seen": sum(1 for f in features if f["status"] == "not seen"), "out_of_view": n_oov,
                    "max_dev": round(float(np.abs(devs).max()), 3), "mean_dev": round(float(np.abs(devs).mean()), 3)},
        "warnings": warnings, "timings_ms": timings, "image_size": [int(w), int(h)],
    }


WIDE_AREA = 0.33         # lane HAND: the drawing covers less than this share of the drawn area -> 'draw it closer'
BAND_MM = 10.0           # lane HAND: missing / extra areas no thicker than this along the edge are not judged
# lane HAND, measured on the black RH arch panel: the good part (live HD Camera x 3 pictures x 2 areas, reference photo
# rh_good) judges at most 3.1 % / 1.44 % missing and 2.3 % / 1.64 % extra; a corner cut of 70 px radius
# (testing.cut_corner) gives a 1.96 % area, 110 px 2.71 %. Smaller defects need the program's taught good outline.
JUDGE_LIMITS = {"missing_pct": 4.0, "largest_missing_pct": 1.8, "extra_pct": 3.0, "largest_extra_pct": 2.0}
# lane COMPARE, measured on the live HD Camera overview (1.44 px/mm; 03eeca, 25c476, 2c98e9, 0f071a, 3c715e, results
# #1027-#1060; script's / tight / wide areas): what the fit leaves along a good part's edge is long and at most ~16 mm
# thick (missing) / ~11 mm thick and ~250 mm2 (extra); a short shot or flash is a compact area. One compact area over
# these is NG whatever its share of the part (a 110 px corner cut: ~2000 mm2, 23 mm thick; flash 110 x 70 px: ~900 mm2,
# 18 mm thick).
REGION_LIMITS = {"missing": {"thick_mm": 22.0, "mm2": 1000.0}, "extra": {"thick_mm": 15.0, "mm2": 800.0}}


SIDE_WALL = 0.35         # drawing surfaces seen this edge-on (|normal . view axis| below it) are side walls


def _side_walls(model: CadModel, pose: CameraPose, size: tuple[int, int]) -> np.ndarray | None:
    """Full-frame mask of the drawing's surfaces seen nearly edge-on (side walls, the flange's rim): dark and in
    shadow on a real part, they read as background (lh_good: a 4.6 % 'short shot' along the left wall)."""
    try:
        from ..auto_cad import shade
        w, h = size
        sc = min(1.0, 960.0 / float(w))
        r = shade(model, pose, (w, h), sc, light=np.array([0.0, 0.0, 1.0]))
        wall = ((r.mask > 0) & (r.intensity < SIDE_WALL)).astype(np.uint8) * 255
        wall = cv2.dilate(wall, np.ones((3, 3), np.uint8))
        return cv2.resize(wall, (w, h), interpolation=cv2.INTER_NEAREST)
    except Exception:  # noqa: BLE001 - without the render every missing area is judged
        return None


def _judge_material(stats: dict[str, Any], hand_mask: np.ndarray | None, sil: np.ndarray, ppm: float,
                    ignore: list[np.ndarray] | None = None, walls: np.ndarray | None = None) -> dict[str, Any]:
    """Missing / extra material the verdict judges (% of the drawing's area): the station's silhouette check's areas,
    kept only where the part cut-out agrees (when there is one), split into edge bands (thickness <= BAND_MM) that
    are reported only, and thicker areas that are judged."""
    h, w = sil.shape[:2]
    area = float((sil > 0).sum()) or 1.0
    ppm = float(ppm) if ppm and math.isfinite(float(ppm)) and ppm > 0 else 1.0
    out: dict[str, Any] = {"method": "station check AND part cut-out" if hand_mask is not None else "station check",
                           "band_mm": BAND_MM, "limits": dict(JUDGE_LIMITS)}
    regions: list[dict[str, Any]] = []
    skip = None
    if ignore:
        skip = np.zeros((h, w), np.uint8)
        for q in ignore:
            q = np.asarray(q, np.float64).reshape(-1, 2)
            if len(q) >= 3:
                cv2.fillPoly(skip, [np.round(q).astype(np.int32)], 255)
    for kind, key in (("missing", "missing_contours"), ("extra", "extra_contours")):
        m = np.zeros((h, w), np.uint8)
        for c in stats.get(key) or []:
            c = np.asarray(c, np.float64).reshape(-1, 2)
            if len(c) >= 3:
                cv2.fillPoly(m, [np.round(c).astype(np.int32)], 255)
        if hand_mask is not None:
            agree = ((sil > 0) & (hand_mask == 0)) if kind == "missing" else ((sil == 0) & (hand_mask > 0))
            m[~agree] = 0
        if skip is not None:
            m[skip > 0] = 0
        wall_px = 0.0
        if kind == "missing" and walls is not None:
            on_wall = (m > 0) & (walls > 0)
            wall_px = float(on_wall.sum())
            m[on_wall] = 0
        judged_px, band_px, largest = 0.0, 0.0, 0.0
        n, lab, st, cen = cv2.connectedComponentsWithStats((m > 0).astype(np.uint8))
        for i in range(1, n):
            x, y, bw, bh, a = (int(v) for v in st[i])
            one = (lab[y:y + bh, x:x + bw] == i).astype(np.uint8)
            dt = cv2.distanceTransform(np.pad(one, 1), cv2.DIST_L2, 3)
            thick_mm = 2.0 * float(dt.max()) / ppm
            if thick_mm <= BAND_MM:
                band_px += a
            else:
                judged_px += a
                largest = max(largest, float(a))
            if a >= 0.0005 * area:
                regions.append({"kind": kind, "mm2": round(a / (ppm * ppm), 1), "pct": round(100.0 * a / area, 3),
                                "thick_mm": round(thick_mm, 1), "judged": thick_mm > BAND_MM,
                                "center_px": [round(float(cen[i][0]), 1), round(float(cen[i][1]), 1)],
                                "box_px": [x, y, bw, bh]})
        out[f"{kind}_pct"] = round(100.0 * judged_px / area, 3)
        out[f"largest_{kind}_pct"] = round(100.0 * largest / area, 3)
        out[f"largest_{kind}_mm2"] = round(largest / (ppm * ppm), 1)
        out[f"band_{kind}_pct"] = round(100.0 * band_px / area, 3)
        if kind == "missing":
            out["side_wall_missing_pct"] = round(100.0 * wall_px / area, 3)
    regions.sort(key=lambda r: -r["mm2"])
    out["regions"] = regions[:16]
    out["area_mm2"] = round(area / (ppm * ppm), 1)
    out["px_per_mm"] = round(ppm, 4)
    out["region_limits"] = {k: dict(v) for k, v in REGION_LIMITS.items()}
    out.update(_explain(out))
    return out


def _explain(j: dict[str, Any]) -> dict[str, Any]:
    """Plain words for the verdict's limits at this picture's scale (lane COMPARE): what size of defect the compare can
    see, and what it does not judge."""
    ppm = float(j.get("px_per_mm") or 0.0)
    area = float(j.get("area_mm2") or 0.0)
    lim = j.get("limits") or JUDGE_LIMITS
    if ppm <= 0 or area <= 0:
        return {}
    one_miss = lim["largest_missing_pct"] / 100.0 * area
    one_extra = lim["largest_extra_pct"] / 100.0 * area
    rl = j.get("region_limits") or REGION_LIMITS
    rm, re_ = rl["missing"], rl["extra"]
    can = (f"At this scale ({ppm:.2f} px/mm, {1.0 / ppm:.1f} mm per pixel) the drawing compare calls NG for: missing "
           f"material in one place at least {rm['thick_mm']:.0f} mm across ({rm['thick_mm'] * ppm:.0f} px) and "
           f"{rm['mm2']:.0f} mm\u00b2 (a bite of about {math.sqrt(rm['mm2'] * 2):.0f} x {math.sqrt(rm['mm2'] / 2):.0f} mm), "
           f"or over {one_miss:.0f} mm\u00b2 in one place, or {lim['missing_pct']:g} % of the part in all; extra "
           f"material (flash) in one place at least {re_['thick_mm']:.0f} mm out from the edge ({re_['thick_mm'] * ppm:.0f} "
           f"px) and {re_['mm2']:.0f} mm\u00b2, or over {one_extra:.0f} mm\u00b2 in one place, or {lim['extra_pct']:g} % "
           f"in all.")
    nots = (f"Not judged: bands up to {BAND_MM:g} mm wide along the edge (the moulding is not the drawing to the "
            "millimetre, and the fit is not either) and side walls seen edge-on (dark walls against a dark background "
            "read as background). Smaller defects need a closer picture (zoom or Deep inspect) or the program's taught "
            "good outline (Silhouette tool).")
    return {"can_see": can, "not_judged": nots,
            "explain": f"Judged: missing {j.get('missing_pct', 0):.1f} % (largest {j.get('largest_missing_mm2', 0):.0f} "
                       f"mm\u00b2), extra {j.get('extra_pct', 0):.1f} % (largest {j.get('largest_extra_mm2', 0):.0f} "
                       f"mm\u00b2) of the part's {area:.0f} mm\u00b2."}


def _material_reasons(j: dict[str, Any]) -> list[str]:
    """NG reasons from the judged material (empty = no short shot / flash the compare can see)."""
    lim = j.get("limits") or JUDGE_LIMITS
    out = []
    if j["missing_pct"] > lim["missing_pct"]:
        out.append(f"Short shot: {j['missing_pct']:.1f} % of the drawing area has no material (limit "
                   f"{lim['missing_pct']:g} %).")
    elif j["largest_missing_pct"] > lim["largest_missing_pct"]:
        out.append(f"Short shot: one area of {j['largest_missing_mm2']:.0f} mm\u00b2 has no material (limit "
                   f"{lim['largest_missing_pct'] / 100.0 * float(j.get('area_mm2') or 0):.0f} mm\u00b2).")
    if j["extra_pct"] > lim["extra_pct"]:
        out.append(f"Flash: {j['extra_pct']:.1f} % material outside the drawing (limit {lim['extra_pct']:g} %).")
    elif j["largest_extra_pct"] > lim["largest_extra_pct"]:
        out.append(f"Flash: one area of {j['largest_extra_mm2']:.0f} mm\u00b2 of material outside the drawing (limit "
                   f"{lim['largest_extra_pct'] / 100.0 * float(j.get('area_mm2') or 0):.0f} mm\u00b2).")
    rl = j.get("region_limits") or REGION_LIMITS
    for kind, word, text in (("missing", "Short shot", "has no material"),
                             ("extra", "Flash", "of material outside the drawing")):
        if any(s.startswith(word) for s in out):
            continue
        big = [g for g in (j.get("regions") or []) if g["kind"] == kind and
               g["thick_mm"] >= rl[kind]["thick_mm"] and g["mm2"] >= rl[kind]["mm2"]]
        if big:
            g = max(big, key=lambda g: g["mm2"])
            out.append(f"{word}: one area of {g['mm2']:.0f} mm\u00b2, {g['thick_mm']:.0f} mm across, {text} near "
                       f"({g['center_px'][0]:.0f}, {g['center_px'][1]:.0f}) px (limit: {rl[kind]['mm2']:.0f} mm\u00b2 and "
                       f"{rl[kind]['thick_mm']:.0f} mm across).")
    return out


REFIT_CAP_MM = 12.0      # lane COMPARE: outline points further than this from the part are left out of the 2D refit
REFIT_KEEP = 0.8         # ... and only the closest 80 % of the drawing's outline points line it up
REFIT_MAX_SCALE = 0.12   # a 2D refit that changes the size by more than this (or turns more than REFIT_MAX_DEG) is
REFIT_MAX_DEG = 5.0      # not used


def _umeyama2d(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """2x3 similarity (scale, rotation, shift) that maps points a onto b in the least-squares sense."""
    ma, mb = a.mean(axis=0), b.mean(axis=0)
    da, db = a - ma, b - mb
    cov = db.T @ da / len(a)
    u, s, vt = np.linalg.svd(cov)
    d = np.eye(2)
    if np.linalg.det(u) * np.linalg.det(vt) < 0:
        d[1, 1] = -1.0
    rot = u @ d @ vt
    var = float((da ** 2).sum() / len(a)) or 1.0
    k = float(np.trace(np.diag(s) @ d)) / var
    t = mb - k * rot @ ma
    return np.hstack([k * rot, t[:, None]])


def _refit_2d(poly: np.ndarray, part_outer: np.ndarray | None, ppm: float) -> dict[str, Any] | None:
    """Lines the drawing's projected outline up with the part's outline in the picture (2D similarity, trimmed: the
    outline points far from the part - a short shot, flash, a dark side wall - do not pull). The 3D fit maximises the
    overlap of the whole silhouette, so it shrinks or moves the drawing into a missing corner (live picture with a
    110 px corner cut: 7 % smaller, and the cut read as 'within the drawing'); this refit is what the material is judged
    against. None when there is no outline or the refit would change the size / angle implausibly."""
    if part_outer is None or len(part_outer) < 30 or len(poly) < 30:
        return None
    pts = resample(np.asarray(poly, np.float64), 3.0, closed=True)[0]
    tgt = np.asarray(part_outer, np.float64)
    tree = cKDTree(tgt)
    cap = max(6.0, REFIT_CAP_MM * ppm)
    a = np.hstack([np.eye(2), np.zeros((2, 1))])
    d0, _ = tree.query(pts)
    keep0 = d0 <= min(cap, float(np.quantile(d0, REFIT_KEEP)))
    for _ in range(15):
        cur = pts @ a[:, :2].T + a[:, 2]
        d, j = tree.query(cur)
        thr = max(1.5, min(cap, float(np.quantile(d, REFIT_KEEP))))
        keep = d <= thr
        if keep.sum() < 30:
            return None
        a_new = _umeyama2d(pts[keep], tgt[j[keep]])
        if np.abs(a_new - a).max() < 1e-4:
            a = a_new
            break
        a = a_new
    cur = pts @ a[:, :2].T + a[:, 2]
    d1, _ = tree.query(cur)
    keep1 = d1 <= min(cap, float(np.quantile(d1, REFIT_KEEP)))
    scale = float(np.sqrt(abs(np.linalg.det(a[:, :2]))))
    ang = float(np.degrees(np.arctan2(a[1, 0], a[0, 0])))
    before, after = float(d0[keep0].mean()) if keep0.any() else float("nan"), \
        float(d1[keep1].mean()) if keep1.any() else float("nan")
    if abs(scale - 1.0) > REFIT_MAX_SCALE or abs(ang) > REFIT_MAX_DEG or not after <= before + 0.25:
        return None
    return {"matrix": a, "scale": round(scale, 4), "angle_deg": round(ang, 2),
            "shift_px": [round(float(a[0, 2] + (a[:, :2] @ pts.mean(axis=0))[0] - pts.mean(axis=0)[0]), 1),
                         round(float(a[1, 2] + (a[:, :2] @ pts.mean(axis=0))[1] - pts.mean(axis=0)[1]), 1)],
            "residual_px": [round(before, 2), round(after, 2)]}


def _material_at(img: np.ndarray, model: CadModel, pose: CameraPose, size: tuple[int, int],
                 user_area: np.ndarray | None, grown: np.ndarray | None, tol: float,
                 hand_mask: np.ndarray | None, part_outer: np.ndarray | None = None) -> dict[str, Any]:
    """The drawing's silhouette at 'pose' against the part: the station's silhouette check (short shot / flash) and
    the judged material (_judge_material), plus how much of the drawing lies outside the drawn area."""
    from ...tools.cad_tools import (
        silhouette_compare,  # import only: the station's own short shot / flash logic
    )
    from ...tools.common import FrameImage
    w, h = size
    sil = silhouette_mask(model, pose, (w, h))
    cs, _ = cv2.findContours(sil, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not cs:
        raise DrawingError("The drawing's outline is not in the picture at the registered pose.")
    poly = max(cs, key=cv2.contourArea).reshape(-1, 2).astype(np.float64)
    zc = float((model.vertices.mean(axis=0) @ pose.rotation().T + np.asarray(pose.tvec))[2])
    ppm = pose.f / zc
    walls = _side_walls(model, pose, (w, h))
    refit = _refit_2d(poly, part_outer, ppm)
    if refit is not None:
        a = refit["matrix"]
        poly = poly @ a[:, :2].T + a[:, 2]
        sil = cv2.warpAffine(sil, a, (w, h), flags=cv2.INTER_NEAREST, borderValue=0)
        if walls is not None:
            walls = cv2.warpAffine(walls, a, (w, h), flags=cv2.INTER_NEAREST, borderValue=0)
        ppm = ppm * refit["scale"]
    sil_px = float((sil > 0).sum())
    ignore = None
    out_user = out_grown = drawn_px = 0.0
    if user_area is not None and sil_px > 0:
        out_user = float(((sil > 0) & (_area_mask(user_area, (w, h)) == 0)).sum()) / sil_px
        if grown is not None:
            out_grown = float(((sil > 0) & (_area_mask(grown, (w, h)) == 0)).sum()) / sil_px
            if out_grown > 0.005:
                ignore = [_outside_polygon(grown, (w, h))]
        drawn_px = float((_area_mask(user_area, (w, h)) > 0).sum())
    stats = silhouette_compare(FrameImage(img), poly, ppm, dict(SIL_PARAMS, tolerance_mm=tol), ignore)
    judged = _judge_material(stats, hand_mask, sil, ppm, ignore, walls)
    judged["refit_2d"] = {k: v for k, v in refit.items() if k != "matrix"} if refit is not None else None
    return {"sil": sil, "poly": poly, "zc": zc, "ppm": ppm, "sil_px": sil_px, "ignore": ignore, "out_user": out_user,
            "out_grown": out_grown, "drawn_px": drawn_px, "stats": stats, "judged": judged}


class _Fit:
    """A hypothesis of inspect/hand in the shape of a cad.register result (pose, iou, edge_fit_px)."""

    def __init__(self, c: dict[str, Any]) -> None:
        self.pose = c["pose"]
        self.iou = float(c["iou"])
        e = c.get("edge_fit_px")
        self.edge_fit_px = float(e) if e is not None else float("nan")


def _shape_from_mask(mask: np.ndarray, info: dict[str, Any]) -> PartShape | None:
    """PartShape (outer outline + openings) from a part mask (inspect/hand.part_mask)."""
    cs, hier = cv2.findContours((mask > 0).astype(np.uint8), cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    if not cs or hier is None:
        return None
    hier = hier[0]
    outer_i = max((i for i in range(len(cs)) if hier[i][3] < 0), key=lambda i: cv2.contourArea(cs[i]), default=None)
    if outer_i is None or cv2.contourArea(cs[outer_i]) < 100:
        return None
    holes = [cs[i].reshape(-1, 2).astype(np.float64) for i in range(len(cs))
             if hier[i][3] == outer_i and cv2.contourArea(cs[i]) >= 12 and len(cs[i]) >= 4]
    return PartShape(cs[outer_i].reshape(-1, 2).astype(np.float64), holes, "segmentation",
                     {"method": "grabcut (wide ring, lane HAND)", "part_share": info.get("share"),
                      "border": info.get("border")})


START_MIN_IOU = 0.85     # SPEED3: a refined start pose is kept when the drawing's outline overlap is at least this
# (lane COMPARE: was 0.9; the good black RH part on the live HD Camera fits at 0.89-0.91, so Identify's pose was dropped
# and the full view search ran - 8 s, and on a defective part it wandered: a corner cut read 7 % smaller and OK)


def _pose_of(v: Any) -> CameraPose | None:
    if isinstance(v, CameraPose):
        return v
    if isinstance(v, dict):
        try:
            return CameraPose.from_dict(v)
        except (KeyError, TypeError, ValueError):
            return None
    return None


def _start_poses(given: dict[str, Any] | None, partmap: dict[str, Any] | None, size: tuple[int, int],
                 models: list[CadModel]) -> dict[str, tuple[CameraPose, str]]:
    """{part number: (start pose, where it came from)} for the drawings being compared: the given poses first
    (cad-pose artifact: Identify or an earlier compare of this capture), else the poses Identify stored in the part
    map. Poses for another picture size are not used."""
    want = {m.part_number for m in models}
    out: dict[str, tuple[CameraPose, str]] = {}
    for pn, v in (given or {}).items():
        src = "a pose found before on this picture"
        if isinstance(v, dict) and "pose" in v:
            src = str(v.get("source") or src)
            v = v["pose"]
        p = _pose_of(v)
        if pn in want and p is not None:
            out[str(pn)] = (p, src)
    ident = partmap.get("identify") if isinstance(partmap, dict) else None
    reg = ident.get("cad_registration") if isinstance(ident, dict) else None
    cands = reg.get("candidates") if isinstance(reg, dict) else None
    pm_size = partmap.get("image_size") if isinstance(partmap, dict) else None
    if isinstance(cands, dict) and (not pm_size or [int(v) for v in pm_size] == [int(size[0]), int(size[1])]):
        for pn, c in cands.items():
            p = _pose_of(c.get("pose")) if isinstance(c, dict) else None
            if pn in want and pn not in out and p is not None:
                out[str(pn)] = (p, "the pose Identify found")
    return out


# lane COMPARE (2026-11-26) ------------------------------------------------------------------------------------
ASSUMED_FOCAL = 0.615      # x picture width: the focal length assumed when none is known (a ~78 deg wide lens)
FOCAL_SWEEP = (0.8, 1.15, 1.36, 1.6, 1.9)   # x the assumed one: lenses from ~90 to ~46 deg across, tried before an NG
FOCAL_GAIN = 0.01          # a swept focal length is kept when the outline overlap gains at least this
START_BOX_MARGIN = 0.15    # the part is cut out in the start pose's drawing box grown by this share of its size
START_BOX_MIN_PAD = 24     # ... and by at least this many px
START_BOX_MIN_IOU = 0.85   # start poses that fitted worse than this do not place the cut-out (25c476: an old
                           # Identify's wrong-hand pose at 0.83 placed a box that clipped the part, and the fit went wrong)
# The box round a good pose found before replaces ANY drawn area, also a close one: then every area judges the same
# cut-out (measured: with Casey's box as the cut-out the 110 px corner cut near the box's corner read only 1034 mm2 and
# was OK; with the box round Identify's pose 2666 mm2, NG).
LOOSE_AREA_BORDER = 0.10   # the cut-out runs along the drawn line for this share of its outline: the area holds more
FIT_GOOD = 0.85            # ... and a fit below this overlap (or an unsure hand) is refused, not judged
SECOND_PASS_WIDE = 1.30    # drawn area > this x the fitted drawing's box (no start pose): cut out again round the fit
RECUT_MOVE_PX = 8.0        # the box round the fitted drawing moved more than this from the cut-out: cut out again
SECOND_START_MIN = 0.75    # ... and the first fit is the second pass's start pose down to this overlap
SECOND_WORSE = 0.01        # a second pass that lines the drawing up worse than the first by more than this is dropped


def _again(t0: float, rep: dict[str, Any]) -> dict[str, Any]:
    """A second pass's report with the first pass's time added."""
    total = (time.perf_counter() - t0) * 1000.0
    rep["timings_ms"]["first_pass_ms"] = round(total - float(rep["timings_ms"].get("total_ms") or 0.0), 1)
    rep["timings_ms"]["total_ms"] = round(total, 1)
    return rep


def _pose_box(model: CadModel, pose: CameraPose, size: tuple[int, int]) -> tuple[float, ...] | None:
    """(x0, y0, x1, y1, area px) of the drawing's silhouette at 'pose' (a quarter-size render), or None."""
    w, h = size
    k = min(1.0, 480.0 / float(max(w, h)))
    try:
        s = silhouette_mask(model, pose, (w, h), scale=k)
    except Exception:  # noqa: BLE001
        return None
    ys, xs = np.nonzero(s)
    if len(xs) < 50:
        return None
    x0, x1, y0, y1 = xs.min() / k, (xs.max() + 1) / k, ys.min() / k, (ys.max() + 1) / k
    return (x0, y0, x1, y1, (x1 - x0) * (y1 - y0))


def _resolve_focal(focal: float | None, starts: dict[str, tuple[CameraPose, str]], w: int) -> tuple[float, str]:
    """(focal length px, where it came from): given > a start pose's own (Identify's first: it lines the drawing up
    with the camera's known focal length) > assumed (ASSUMED_FOCAL x width). Live 2026-11-26: the route passed none,
    the start pose from Identify (f 1604) was refined at the assumed 1181 and dropped, and the good part read 4.1 %
    short (wrong perspective)."""
    if focal is not None and float(focal) > 0:
        return float(focal), "given"
    found = sorted(((0 if "Identify" in str(src) else 1, float(p.f)) for p, src in starts.values()
                    if p is not None and p.f and math.isfinite(float(p.f)) and float(p.f) > 0
                    and "first fit" not in str(src)))
    if found:
        return found[0][1], "start pose"
    return ASSUMED_FOCAL * float(w), "assumed"


def _start_iou(given: dict[str, Any] | None, pn: str) -> float | None:
    v = (given or {}).get(pn)
    try:
        return float(v["iou"]) if isinstance(v, dict) and v.get("iou") is not None else None
    except (TypeError, ValueError):
        return None


def _start_box(starts: dict[str, tuple[CameraPose, str]], given: dict[str, Any] | None, models: list[CadModel],
               size: tuple[int, int], region: Any) -> dict[str, Any] | None:
    """The box the part is cut out in when a pose was found before on this picture: the drawing's box at that pose,
    grown by START_BOX_MARGIN, kept inside the drawn area grown by AREA_MARGIN. None when there is no trustworthy start
    pose, or it lies mostly outside the drawn area (another part)."""
    w, h = size
    try:
        ra = np.asarray(region, np.float64).reshape(-1, 2)
    except (TypeError, ValueError):
        return None
    if len(ra) < 3:
        return None
    gx0, gy0 = ra.min(axis=0)
    gx1, gy1 = ra.max(axis=0)
    mx, my = AREA_MARGIN * (gx1 - gx0), AREA_MARGIN * (gy1 - gy0)
    gx0, gy0, gx1, gy1 = max(0.0, gx0 - mx), max(0.0, gy0 - my), min(w - 1.0, gx1 + mx), min(h - 1.0, gy1 + my)
    for m in models:                      # the compared drawing first, then its twin
        sp = starts.get(m.part_number)
        if sp is None:
            continue
        pose, src = sp
        iou = _start_iou(given, m.part_number)
        if iou is not None and iou < START_BOX_MIN_IOU:
            continue
        k = min(1.0, 480.0 / float(max(w, h)))
        try:
            s = silhouette_mask(m, pose, (w, h), scale=k)
        except Exception:  # noqa: BLE001, S112 - a pose that cannot be drawn places nothing
            continue
        ys, xs = np.nonzero(s)
        if len(xs) < 50:
            continue
        x0, x1, y0, y1 = xs.min() / k, (xs.max() + 1) / k, ys.min() / k, (ys.max() + 1) / k
        inside = float(((xs / k >= gx0) & (xs / k <= gx1) & (ys / k >= gy0) & (ys / k <= gy1)).mean())
        if inside < 0.8:
            continue
        bw, bh = x1 - x0, y1 - y0
        px, py = max(START_BOX_MIN_PAD, START_BOX_MARGIN * bw), max(START_BOX_MIN_PAD, START_BOX_MARGIN * bh)
        bx0, by0 = max(gx0, x0 - px), max(gy0, y0 - py)
        bx1, by1 = min(gx1, x1 + px), min(gy1, y1 + py)
        if bx1 - bx0 < 16 or by1 - by0 < 16:
            continue
        drawn = float(cv2.contourArea(ra.astype(np.float32)))
        box = [round(float(v), 1) for v in (bx0, by0, bx1, by1)]
        return {"polygon": [[box[0], box[1]], [box[2], box[1]], [box[2], box[3]], [box[0], box[3]]], "box": box,
                "from": str(src), "drawn_to_part": round(drawn / max(1.0, bw * bh), 2)}
    return None


def _focal_sweep(img: np.ndarray, model: CadModel, pose: CameraPose, box: tuple[int, int, int, int],
                 mask: np.ndarray | None, check: Callable[[], None] | None = None) -> Any:
    """The best outline fit of 'model' refined from 'pose' at each FOCAL_SWEEP focal length (None if none fits)."""
    base = ASSUMED_FOCAL * float(img.shape[1])
    best = None
    for k in FOCAL_SWEEP:
        try:
            g = register(img, model, box, focal=base * k, hint=pose, mask=mask, fast=True, check=check)
        except RegistrationError:
            continue
        if best is None or g.iou > best.iou:
            best = g
    return best


def _mirrored(pose: CameraPose, model: CadModel, twin: CadModel) -> CameraPose | None:
    """The twin's pose that shows the same outline (auto_cad.twin_pose), when the two are mirror images."""
    try:
        from ...cad.model import mirror_axis
        from ..auto_cad import twin_pose
    except ImportError:
        return None
    axis = mirror_axis(model, twin)
    return twin_pose(pose, model, axis) if axis is not None else None


def short_list(items: list[str], keep: int = 3) -> str:
    """'A, B, C and 28 more' (QA2 #25: reason lines stay one line)."""
    items = [str(x) for x in items]
    if len(items) <= keep + 1:
        return ", ".join(items)
    return ", ".join(items[:keep]) + f" and {len(items) - keep} more"


def _plain(v: Any, depth: int = 0) -> Any:
    """JSON-safe copy of the side/hand scores (numbers rounded, no numpy, no models)."""
    if depth > 4:
        return None
    if isinstance(v, dict):
        return {str(k): _plain(x, depth + 1) for k, x in list(v.items())[:30]
                if not isinstance(x, (CadModel, CameraPose, np.ndarray))}
    if isinstance(v, (list, tuple)):
        return [_plain(x, depth + 1) for x in list(v)[:30]]
    if isinstance(v, (bool, str)) or v is None:
        return v
    if isinstance(v, (int, float, np.integer, np.floating)):
        f = float(v)
        return round(f, 4) if math.isfinite(f) else None
    return str(v)[:200]


def is_cad_error(exc: BaseException) -> bool:
    return isinstance(exc, CadModelError)
