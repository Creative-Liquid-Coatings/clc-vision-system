"""Teach procedure of locate.cad (wired into engine/teach.py TEACHERS).

1. Line the drawing up with the part on the first OK image (ROI = search area): 3D registration from the CAD alone
   (register.py), plus an optional pose hint (resources["cad"]["pose_hints"][part], e.g. the original station's
   recorded cad_pose). Candidates are arbitrated by the run-time measure itself - edge support of the projected
   outline after a small 2D refinement - so teach keeps whichever pose the locator will reproduce best.
2. Views: the taught part's projected outline (and mounting holes), and for every other configured drawing the
   view showing it in the same presentation: for a mirror-image twin (LH <-> RH) the mirrored pose, which renders
   as the mirror image of the taught outline; otherwise the same pose.
3. Run the tool on all OK / NG images: the pose hint is where OK parts lie; score and contrast limits come from the
   OK scores (like locate.pattern: min(OK) minus a margin); hand_margin is reported (warning when the OK images
   do not separate the hands clearly) - expected_part rejects the other hand.
"""
from __future__ import annotations

import math
from typing import Any

import cv2
import numpy as np

from ..engine.contract import TeachOutcome
from ..engine.teach_core import (
    TeachError,
    TeachSession,
    build_report,
    merged_entry,
    verify,
)
from ..model.program import Limits
from ..model.status import ToolStatus
from ..tools.common import FrameImage, parse_params, region_from_polygon, roi_polygon
from . import views as cadviews
from .match2d import (
    Features,
    SearchWindow,
    build_outline_model,
    locate,
    polygon_centroid,
)
from .model import CadModelError, mirror_axis
from .register import RegistrationError, candidate_poses, edge_refine, segment_part
from .render import CameraPose, project, render_outline


def _bgr(image: np.ndarray) -> np.ndarray:
    import cv2
    img = FrameImage(image).image
    if img.dtype == np.uint16:
        img = (img.astype(np.float32) / 257.0 + 0.5).astype(np.uint8)
    return img if img.ndim == 3 else cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)


def _view(model: Any, pose: CameraPose, size: tuple[int, int]) -> dict[str, Any]:
    outline = render_outline(model, pose, size)
    if len(outline) < 8:
        raise TeachError("teach-cad-outline", f"the drawing of {model.part_number} is not visible at the taught pose",
                         "Draw the ROI round the whole part and teach again.")
    holes = project(model.hole_centers, pose, size) if len(model.holes) else np.zeros((0, 2))
    holes = holes[np.isfinite(holes).all(axis=1)]
    return {"part_number": model.part_number, "hand": model.hand, "pose": pose.to_dict(),
            "outline": [[round(float(x), 2), round(float(y), 2)] for x, y in outline],
            "ref": [round(float(v), 3) for v in polygon_centroid(outline)],
            "holes": [[round(float(x), 2), round(float(y), 2)] for x, y in holes]}


def _support(feat: Features, view: dict[str, Any]) -> float:
    model = build_outline_model("t", view["part_number"], view["hand"], np.asarray(view["outline"]), view["ref"])
    x, y = view["ref"]
    found = locate(feat, [model], SearchWindow((x - 30, y - 30, x + 30, y + 30), 0.0, 4.0, 0.97, 1.03))
    return found[0].rank if found else 0.0


def teach_locate_cad(session: TeachSession) -> TeachOutcome:
    from ..tools.cad_tools import CadLocate
    spec = session.spec
    params = parse_params(spec.params, CadLocate.PARAMS)
    lib = cadviews.library(session.resources)
    parts = list(params["part_numbers"]) or cadviews.configured_parts(session.resources) or lib.part_numbers()
    if not parts:
        raise TeachError("teach-cad-no-model", f"no CAD drawings in {lib.folder}",
                         "Copy the part's .npz + .json drawing into the CAD folder or set resources cad.library.")
    taught_part = params["expected_part"].strip() or parts[0]
    if taught_part not in parts:
        parts.insert(0, taught_part)
    try:
        models = {p: lib.get(p) for p in parts}
    except CadModelError as exc:
        raise TeachError("teach-cad-model", str(exc), "Fix or re-export the CAD drawing.") from exc
    first = session.ok[0]
    image = _bgr(first.ctx.image)
    h, w = image.shape[:2]
    size = (w, h)
    poly = roi_polygon(spec.roi, first.ctx.pose)
    box = region_from_polygon(poly, (h, w)).box
    if (box[2] - box[0]) * (box[3] - box[1]) > 0.9 * w * h:
        raise TeachError("teach-cad-roi", "the ROI covers the whole image",
                         "Draw the ROI round the part on the first OK image (it is the teach search area).")
    model = models[taught_part]
    hints = ((session.resources.get("cad") or {}).get("pose_hints") or {}) if isinstance(session.resources.get("cad"), dict) else {}
    hint = None
    if isinstance(hints.get(taught_part), dict):
        try:
            hint = CameraPose.from_dict(hints[taught_part])
        except (KeyError, TypeError, ValueError) as exc:
            raise TeachError("teach-cad-hint", f"pose hint of {taught_part} is invalid: {exc}",
                             "Fix resources cad.pose_hints.") from exc
    focal = params["focal_px"] or (hint.f if hint else 0.615 * w)
    feat = Features(image)
    scored: list[tuple[float, str, CameraPose, dict[str, Any], dict[str, Any]]] = []
    seg = segment_part(image, box)

    def consider(name: str, pose: CameraPose, info: dict[str, Any]) -> None:
        # edge support alone favours small outlines that fit clutter anywhere; the view must also cover the
        # segmented part (overlap with the GrabCut mask), so the rank is the mean of both
        try:
            view = _view(model, pose, size)
        except TeachError:
            return
        filled = np.zeros(seg.shape, np.uint8)
        cv2.fillPoly(filled, [np.rint(np.asarray(view["outline"])).astype(np.int32)], 255)
        a, b = filled > 0, seg > 0
        overlap = float((a & b).sum()) / max(1.0, float((a | b).sum()))
        support = _support(feat, view)
        scored.append((0.5 * support + 0.5 * overlap, name, pose, view,
                       {**info, "edge_rank": round(support, 3), "segment_iou": round(overlap, 3)}))

    if hint is not None:
        consider("pose hint", hint, {})
        consider("pose hint, edge-refined", edge_refine(image, model, hint, box), {})
    else:
        try:
            for i, pose in enumerate(candidate_poses(image, model, box, focal, mask=seg)):
                consider(f"CAD view search #{i + 1}", pose, {})
        except RegistrationError as exc:
            session.notes.append(f"3D registration: {exc}")
        scored.sort(key=lambda s: -s[0])
        for rank0, name, pose, _view0, _info in list(scored[:2]):
            consider(name + ", edge-refined", edge_refine(image, model, pose, box), {"before": round(rank0, 3)})
    if not scored:
        raise TeachError("teach-cad-register", "the drawing could not be lined up with the part on OK image #1",
                         "Draw the ROI tightly round the part (part fully inside, little background) and teach again.")
    scored.sort(key=lambda s: -s[0])
    rank, how, pose, taught_view, reg_info = scored[0]
    if rank < 0.4:
        raise TeachError("teach-cad-register", f"the drawing fits the part poorly on OK image #1 (fit {rank:.2f})",
                         "Check the part number, draw the ROI round the part and teach again.")
    views = [taught_view]
    warnings: list[str] = []
    for part in parts:
        if part == taught_part:
            continue
        other = models[part]
        axis = mirror_axis(model, other)
        if axis is None:
            warnings.append(f"{part} is not a mirror image of {taught_part}: it is searched in the taught pose")
            views.append(_view(other, pose, size))
        else:
            views.append(_view(other, pose.mirrored(axis), size))
    entry: dict[str, Any] = {"image_size": [w, h], "px_per_mm": float(first.ctx.px_per_mm), "views": views,
                             "hint": None, "taught_part": taught_part}
    resources = {**session.resources, "cad_views": merged_entry(session.program, "cad_views", spec.id, entry)}
    run_spec = spec.model_copy(update={"params": {**spec.params, "search": "full"}, "limits": {}})
    found: dict[str, list[dict[str, Any]]] = {"ok": [], "ng": []}
    for sample, res in session.run(run_spec, resources):
        v = res.values
        if not isinstance(v.get("part_number"), str):
            if sample.label == "ok":
                raise TeachError("teach-measure-failed", f"drawing not found on OK image #{sample.index}: {res.message}",
                                 "Check that every OK image shows the part, or remove the image from the OK set.")
            continue
        found[sample.label].append({"image": sample.index, **{k: v.get(k) for k in (
            "part_number", "hand", "score", "contrast", "hand_margin", "x_px", "y_px", "angle_deg", "scale")}})
    ok = found["ok"]
    wrong = [f["image"] for f in ok if f["part_number"] != taught_part]
    if wrong:
        warnings.append(f"OK image(s) {wrong} look like another drawing than {taught_part} - check those parts")
    good = [f for f in ok if f["part_number"] == taught_part] or ok
    # refuse instead of teaching a wrong view: on a cluttered bench the CAD-only view search can settle on a view
    # that fits background edges somewhere else; such a teach would "pass" with low limits and locate nothing real
    first_found = next((f for f in ok if f["image"] == first.index), None)
    median_score = float(np.median([float(f["score"]) for f in good]))
    inside_roi = first_found is not None and box[0] <= first_found["x_px"] <= box[2] and \
        box[1] <= first_found["y_px"] <= box[3]
    if median_score < 0.6 or not inside_roi:
        raise TeachError("teach-cad-fit", f"the drawing does not line up with the OK parts (pose from {how}, median "
                         f"score {median_score:.2f}, found {'inside' if inside_roi else 'outside'} the ROI on image #1)",
                         "Give a pose hint (resources cad.pose_hints, e.g. the original station's cad_pose), draw the "
                         "ROI tightly round the part on a plain background, or check the part number.")
    ang = np.radians([f["angle_deg"] for f in good])
    hint_pose = {"x": float(np.median([f["x_px"] for f in good])), "y": float(np.median([f["y_px"] for f in good])),
                 "angle_deg": float(math.degrees(math.atan2(np.sin(ang).mean(), np.cos(ang).mean()))),
                 "scale": float(np.median([f["scale"] for f in good]))}
    spread = {"x_px": float(np.ptp([f["x_px"] for f in good])), "y_px": float(np.ptp([f["y_px"] for f in good])),
              "angle_deg": float(np.ptp([f["angle_deg"] for f in good]))}
    entry["hint"] = hint_pose
    cad_views = merged_entry(session.program, "cad_views", spec.id, entry)
    resources = {**session.resources, "cad_views": cad_views}
    limits = dict(spec.limits)
    scores = [float(f["score"]) for f in good]
    contrasts = [float(f["contrast"]) for f in good]
    margins = [float(f["hand_margin"]) for f in good]
    limits["score"] = Limits(lo=round(max(0.4, min(scores) - 0.08), 4))
    limits["contrast"] = Limits(lo=round(max(0.25, min(contrasts) - 0.15), 4))
    # hand_margin stays report-only: a part partly out of frame fits both hands about equally, and a margin limit
    # would then fail the locator instead of letting inspect.silhouette report "out of view". Use expected_part to
    # reject the other hand.
    if len(views) > 1:
        if min(margins) < 0.05:
            warnings.append(f"left / right hand are close on OK images (hand margin {min(margins):.3f}): "
                            "add a feature check that tells the hands apart")
    new_params = dict(spec.params)
    if max(spread["x_px"], spread["y_px"]) + 30 > params["hint_margin_px"]:
        new_params["hint_margin_px"] = float(math.ceil(max(spread["x_px"], spread["y_px"]) + 40))
    if spread["angle_deg"] + 3 > params["hint_angle_deg"]:
        new_params["hint_angle_deg"] = float(min(90.0, math.ceil(spread["angle_deg"] + 5)))
    new_spec = spec.model_copy(update={"limits": limits, "params": new_params})
    verification = verify(session, new_spec, resources)
    values = {"score": {"ok": scores, "ng": [f["score"] for f in found["ng"]], "lo": limits["score"].lo},
              "contrast": {"ok": contrasts, "lo": limits["contrast"].lo},
              "hand_margin": {"ok": margins, "lo": None}}
    report = build_report(session, new_spec, verification, values, warnings, min_ok=1,
                          cad={"taught_part": taught_part, "pose_from": how, "fit": round(rank, 3),
                               "registration": reg_info, "candidates": [(s[1], round(s[0], 3)) for s in scored],
                               "views": [(v["part_number"], v["hand"]) for v in views], "hint": hint_pose,
                               "spread": spread, "found": found})
    return TeachOutcome(spec=new_spec, resources={"cad_views": cad_views}, report=report)



def teach_silhouette(session: TeachSession) -> TeachOutcome:
    """inspect.silhouette: (1) regions that differ from the drawing on OK parts are learned as 'not judged' -
    typically a dark flange against a dark background, or ribs standing on a white support - stored per part number
    in part mm (resources["silhouette_ignore"][tool id][part] = polygons); (2) upper limits by the numeric rule on
    the OK images with those regions excluded. Report: ignored_pct shows how much of the drawing is not judged."""
    from ..engine.teach_core import teach_limits
    spec = session.spec
    learned: dict[str, list[list[list[float]]]] = {}
    base_resources = {**session.resources,
                      "silhouette_ignore": merged_entry(session.program, "silhouette_ignore", spec.id, {})}
    loose = spec.model_copy(update={"limits": {}})
    for sample, res in session.run(loose, base_resources):
        if sample.label != "ok":
            continue
        fid = spec.params.get("cad_tool") or spec.fixture
        up = sample.ctx.upstream.get(fid) if fid else None
        part = up.values.get("part_number") if up is not None else None
        if res.status == ToolStatus.ERROR or not isinstance(part, str):
            raise TeachError("teach-measure-failed", f"silhouette not measurable on OK image #{sample.index}: "
                             f"{res.message}", "Teach the CAD locator first; check the OK images.")
        pose = sample.ctx.pose
        c, s_ = math.cos(-pose.theta), math.sin(-pose.theta)
        for o in res.overlays:
            if o.kind != "polygon" or o.style != "warn":
                continue
            pts = np.asarray(o.points, np.float64) - np.array([pose.x, pose.y])
            mm = (pts @ np.array([[c, -s_], [s_, c]]).T) / pose.scale
            learned.setdefault(part, []).append([[round(float(x), 3), round(float(y), 3)] for x, y in mm])
    ignore = merged_entry(session.program, "silhouette_ignore", spec.id, learned)
    resources = {**session.resources, "silhouette_ignore": ignore}
    new_spec, values = teach_limits(session, spec, resources)
    verification = verify(session, new_spec, resources)
    ignored = [m["values"].get("ignored_pct") for m in verification["measured"]["ok"]]
    warnings = []
    if ignored and max(v or 0 for v in ignored) > 15:
        warnings.append(f"{max(ignored):.0f} % of the drawing is not judged (it differs on OK parts too): improve the "
                        "background contrast round the part (plain matt backing) for full coverage")
    report = build_report(session, new_spec, verification, values, warnings,
                          silhouette={"ignored_regions": {k: len(v) for k, v in learned.items()},
                                      "ignored_pct_ok": ignored})
    return TeachOutcome(spec=new_spec, resources={"silhouette_ignore": ignore}, report=report)


__all__ = ["ToolStatus", "teach_locate_cad", "teach_silhouette"]
