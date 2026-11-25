"""CAD helpers of the one-click full program (lane AUTO, 2026-11-25): shaded renders of a drawing, which side of the
part faces the camera, which hand it is, and where the drawing's sites (clip towers, mounting holes) are visible.

Why a shaded render: the outline of a nearly flat part seen from its back (B side, clip towers and ribs) is the
outline of its mirror twin seen from the front (A side). The silhouette alone cannot tell RH-from-B from LH-from-A
(lane PTZREAL: overlap 0.91 vs 0.89, the hand flipped between runs). The inside of the part can: the B side has
towers and ribs, the A side is a smooth show face. Each hypothesis (part, pose) is rendered with simple lighting;
the hypothesis whose rendered creases line up with the creases in the picture wins.

    shade(model, pose, size, scale)        -> Render (intensity, depth, face index, silhouette mask)
    twin_pose(pose, model, axis)           -> the pose that shows the mirror twin with (nearly) the same outline
    side_of(model, pose)                   -> "A" | "B" | "?" (which face looks at the camera)
    side_and_hand(image, candidates, ...)  -> decision with scores and plain-word evidence
    site_points(model)                     -> {site id: {kind, point (model mm), radius_mm}}
    visible(render, points_px, depths)     -> which projected points are not hidden by the part itself
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np

from ..cad.model import CadModel
from ..cad.render import CameraPose, camera_points, project

LIGHT = np.array([-0.35, -0.45, 0.82])            # camera frame: light travels from the upper left into the scene
LIGHT = LIGHT / np.linalg.norm(LIGHT)


@dataclass
class Render:
    intensity: np.ndarray        # float32 (h, w), 0 outside the part, 0.12..1 on it
    depth: np.ndarray            # float32 (h, w), camera z of the visible surface (mm), 0 outside
    face: np.ndarray             # int32 (h, w), index of the visible triangle, -1 outside
    mask: np.ndarray             # uint8 0/255 silhouette
    scale: float
    size: tuple[int, int]        # full-frame (w, h) the pose refers to


def shade(model: CadModel, pose: CameraPose, size: tuple[int, int], scale: float = 1.0,
          light: np.ndarray | None = None) -> Render:
    """Painter's-algorithm render of every triangle (far to near), Lambert shading (two-sided).

    94 k triangles at 640 x 360 take ~0.3-0.6 s; visible depth and the triangle index come along for occlusion tests.
    """
    w, h = round(size[0] * scale), round(size[1] * scale)
    lt = LIGHT if light is None else np.asarray(light, np.float64) / np.linalg.norm(light)
    xc = camera_points(model.vertices, pose)
    uv = project(model.vertices, pose, size, scale)
    f = model.faces
    z = xc[:, 2]
    ok = np.isfinite(uv).all(axis=1) & (z > 1.0)
    fok = ok[f].all(axis=1)
    a, b, c = xc[f[:, 0]], xc[f[:, 1]], xc[f[:, 2]]
    n = np.cross(b - a, c - a)
    nn = np.linalg.norm(n, axis=1)
    n = n / np.maximum(nn, 1e-12)[:, None]
    view = -(a + b + c) / 3.0                             # two-sided: use the normal that faces the camera
    flip = np.einsum("ij,ij->i", n, view) < 0
    n[flip] *= -1.0
    lam = np.clip(np.einsum("ij,j->i", n, -lt), 0.0, 1.0)
    inten = 0.12 + 0.88 * lam
    pu = np.nan_to_num(uv[f], nan=-1e5)                   # (M, 3, 2)
    lo = pu.min(axis=1)
    hi = pu.max(axis=1)
    inside = fok & (hi[:, 0] >= -1) & (hi[:, 1] >= -1) & (lo[:, 0] <= w) & (lo[:, 1] <= h) & (nn > 1e-12)
    idx = np.flatnonzero(inside)
    depth_f = z[f].mean(axis=1)
    idx = idx[np.argsort(-depth_f[idx], kind="stable")]  # far first
    img = np.zeros((h, w, 3), np.float32)
    pts = np.round(np.clip(pu, -1e4, 1e4) * 4.0).astype(np.int32)   # shift=2: quarter-pixel corners
    fill = cv2.fillConvexPoly
    for i in idx.tolist():
        fill(img, pts[i], (float(inten[i]), float(depth_f[i]), float(i + 1)), cv2.LINE_8, 2)
    face = img[..., 2].astype(np.int32) - 1
    mask = (face >= 0).astype(np.uint8) * 255
    return Render(img[..., 0].copy(), img[..., 1].copy(), face, mask, float(scale), (int(size[0]), int(size[1])))


def to_image(r: Render, base: float = 18.0, gain: float = 70.0) -> np.ndarray:
    """A dark painted part as a grey picture (for the simulator scene and for debugging)."""
    return np.clip(base + gain * r.intensity, 0, 255).astype(np.uint8)


# ------------------------------------------------------------------------------------------------ sides and twins
def thin_axis(model: CadModel) -> tuple[np.ndarray, np.ndarray]:
    """(centroid, unit normal of the part's mean plane) - the smallest principal axis of the vertices."""
    v = model.vertices[:: max(1, len(model.vertices) // 20000)]
    c = v.mean(axis=0)
    _, _, vt = np.linalg.svd(v - c, full_matrices=False)
    return c, vt[2] / np.linalg.norm(vt[2])


def b_normal(model: CadModel) -> np.ndarray | None:
    """Unit vector from the part's mean plane towards its B side (the side the clip towers stand on), or None when the
    drawing has no clip sites to tell."""
    c, n = thin_axis(model)
    if not model.sites:
        return None
    s = np.array(list(model.sites.values()), np.float64).reshape(-1, 3)
    d = float(np.mean((s - c) @ n))
    if abs(d) < 1e-6:
        return None
    return n if d > 0 else -n


def side_of(model: CadModel, pose: CameraPose) -> str:
    """'B' when the B side looks at the camera, 'A' for the show face, '?' when the drawing cannot tell."""
    bn = b_normal(model)
    if bn is None:
        return "?"
    c, _ = thin_axis(model)
    r = pose.rotation()
    centre = r @ c + np.asarray(pose.tvec, np.float64)
    towards_camera = -centre / max(np.linalg.norm(centre), 1e-9)
    return "B" if float((r @ bn) @ towards_camera) > 0 else "A"


def twin_pose(pose: CameraPose, model: CadModel, axis: int) -> CameraPose:
    """The pose of the mirror twin (model axis 'axis' negated) that gives (nearly) the same outline as 'model' at
    'pose': the twin turned over about the part's mean plane. For a flat part, RH seen from its B side and LH seen
    from its A side then overlap; refine it on the picture afterwards."""
    c, n = thin_axis(model)
    d = np.eye(3)
    d[axis, axis] = -1.0
    # twin point y = D x; we want R' y + t' = R N x + t with N the mirror about the mean plane of the part
    # (N x = (I - 2nn^T) x + 2 (c.n) n), so R' = R (I - 2nn^T) D and t' = t + R 2 (c.n) n
    refl = np.eye(3) - 2.0 * np.outer(n, n)
    r = pose.rotation() @ refl @ d
    t = np.asarray(pose.tvec, np.float64) + pose.rotation() @ (2.0 * float(c @ n) * n)
    rv = cv2.Rodrigues(r)[0].ravel()
    return CameraPose((float(rv[0]), float(rv[1]), float(rv[2])), (float(t[0]), float(t[1]), float(t[2])), pose.f)


# ------------------------------------------------------------------------------------------------ side / hand decision
def _gray(image: np.ndarray) -> np.ndarray:
    g = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    if g.dtype != np.uint8:
        g = cv2.convertScaleAbs(g, alpha=255.0 / max(1.0, float(g.max())))
    return g


def _grad(img: np.ndarray, sigma: float) -> np.ndarray:
    g = cv2.GaussianBlur(img.astype(np.float32), (0, 0), sigma)
    gx = cv2.Sobel(g, cv2.CV_32F, 1, 0)
    gy = cv2.Sobel(g, cv2.CV_32F, 0, 1)
    return cv2.GaussianBlur(np.sqrt(gx * gx + gy * gy), (0, 0), sigma)


def structure_score(image: np.ndarray, r: Render) -> float:
    """Correlation of the creases inside the part: rendered (shading gradients) against the picture's gradients,
    on the silhouette shrunk away from its outline (the outline is the same for both twins)."""
    w, h = r.intensity.shape[1], r.intensity.shape[0]
    g = cv2.resize(_gray(image), (w, h), interpolation=cv2.INTER_AREA).astype(np.float32)
    k = max(3, int(round(0.025 * max(w, h))))
    inner = cv2.erode(r.mask, np.ones((k, k), np.uint8)) > 0
    if int(inner.sum()) < 200:
        return 0.0
    a = _grad(r.intensity * 255.0, 1.5)[inner]
    b = _grad(g, 1.5)[inner]
    a = a - a.mean()
    b = b - b.mean()
    den = float(np.sqrt((a * a).sum() * (b * b).sum()))
    return float((a * b).sum() / den) if den > 1e-9 else 0.0


OUTLINE_ONLY = "the hand cannot be told from the outline alone"
HAND_WORD = re.compile(r"(?<![A-Z0-9])(RH|LH)(?![A-Z0-9])")


def text_evidence(texts: list[str], candidates: list[dict[str, Any]]) -> dict[str, str]:
    """Part number or hand words read on the part (label OCR / codes): {part_number: why}."""
    out: dict[str, str] = {}
    blob = " ".join(str(t) for t in texts if t).upper()
    if not blob:
        return out
    flat = blob.replace(" ", "")
    for c in candidates:
        pn = str(c["part_number"]).upper()
        if pn and pn in flat:
            out[c["part_number"]] = f"the label reads {c['part_number']}"
    if len(out) != 1:
        out = {}
        words = set(HAND_WORD.findall(blob))
        if len(words) == 1:
            hand = words.pop()
            for c in candidates:
                if str(c.get("hand") or "").upper() == hand:
                    out[c["part_number"]] = f"the label says {hand}"
    return out


def side_and_hand(image: np.ndarray, candidates: list[dict[str, Any]], mask: np.ndarray | None = None, *,
                  texts: list[str] | None = None, work_width: int = 640, margin: float = 0.04) -> dict[str, Any]:
    """Which of the candidates (twins with their registered poses) is in the picture, and which side faces up.

    candidates: [{"part_number", "hand", "model": CadModel, "pose": CameraPose, "iou": silhouette overlap}, ...].
    Decision: a part number / RH / LH read on the label wins; else the inside structure (creases) decides when it
    separates the candidates by at least 'margin'; else unsure. A silhouette overlap that differs by 0.03 or more
    picks the working guess (decided_by "outline") but is never confident: mirror twins have mirror outlines.
    'mask' is accepted for API symmetry (the structure test uses each candidate's own silhouette).
    """
    del mask
    h, w = image.shape[:2]
    scale = min(1.0, work_width / float(w))
    scored = []
    for c in candidates:
        r = shade(c["model"], c["pose"], (w, h), scale)
        s = structure_score(image, r)
        scored.append({"part_number": c["part_number"], "hand": c.get("hand") or "", "iou": float(c.get("iou") or 0.0),
                       "structure": round(s, 4), "side": side_of(c["model"], c["pose"])})
    scored.sort(key=lambda d: -d["structure"])
    evidence: list[str] = []
    told = text_evidence(texts or [], candidates)
    best = scored[0] if scored else None
    confident = False
    how = "none"
    if told and scored:
        pn = next(iter(told))
        best = next(d for d in scored if d["part_number"] == pn)
        evidence.append(told[pn][0].upper() + told[pn][1:] + ".")
        confident, how = True, "label"
    elif len(scored) >= 2:
        gap = scored[0]["structure"] - scored[1]["structure"]
        if gap >= margin and scored[0]["structure"] > 0.05:
            confident, how = True, "structure"
            evidence.append(f"The inside of the part (ribs, towers) matches {scored[0]['part_number']} "
                            f"{scored[0]['hand']} seen from side {scored[0]['side']} "
                            f"(match {scored[0]['structure']:.2f} against {scored[1]['structure']:.2f}).")
        else:
            by_iou = sorted(scored, key=lambda d: -d["iou"])
            if by_iou[0]["iou"] - by_iou[1]["iou"] >= 0.03:
                # mirror twins have mirror outlines (RH from its B side = LH from its A side): the better outline is
                # kept as the working guess, but it never counts as a confident hand (lead decision, RUNTIME2)
                best, confident, how = by_iou[0], False, "outline"
                evidence.append(f"The outline leans to {best['part_number']} {best['hand']} "
                                f"(overlap {by_iou[0]['iou']:.2f} against {by_iou[1]['iou']:.2f}), but {OUTLINE_ONLY}: "
                                "mirror twins have mirror outlines. Zoom in on the label or check the hand by eye.")
            else:
                evidence.append(f"{scored[0]['hand'] or scored[0]['part_number']} or "
                                f"{scored[1]['hand'] or scored[1]['part_number']} cannot be told from this view: "
                                "the outlines are mirror images. Zoom in on the label or check the hand by eye.")
    elif best is not None:
        confident, how = True, "single"
    return {"part_number": best["part_number"] if best else None, "hand": (best["hand"] or "?") if best else "?",
            "side": best["side"] if best else "?", "confident": confident, "decided_by": how,
            "scores": scored, "evidence": evidence}


# ------------------------------------------------------------------------------------------------ sites
def site_points(model: CadModel) -> dict[str, dict[str, Any]]:
    """Sites the drawing knows: clip towers (model.sites) and mounting holes, in model mm."""
    out: dict[str, dict[str, Any]] = {}
    for name, p in sorted(model.sites.items()):
        out[str(name)] = {"kind": "clip", "point": np.asarray(p, np.float64), "radius_mm": 12.0}
    for hole in model.holes:
        out[hole.id] = {"kind": "hole", "point": np.asarray(hole.center, np.float64), "radius_mm": float(hole.radius)}
    return out


def visible(r: Render, points_px: np.ndarray, depths: np.ndarray, tol_mm: float = 25.0) -> np.ndarray:
    """True where a projected model point (full-frame px) is in view and not behind another part of the drawing.

    A hole centre sits in the opening itself: the surface seen there is the hole's own wall or the far side, so the
    test takes the nearest surface within a few px and accepts it when it is not much in front of the point."""
    pts = np.asarray(points_px, np.float64).reshape(-1, 2) * r.scale
    out = np.zeros(len(pts), bool)
    hh, ww = r.depth.shape
    for i, (x, y) in enumerate(pts):
        if not (np.isfinite(x) and np.isfinite(y)) or x < 0 or y < 0 or x >= ww or y >= hh:
            continue
        x0, y0 = int(x), int(y)
        win = r.depth[max(0, y0 - 3):y0 + 4, max(0, x0 - 3):x0 + 4]
        on = win[win > 0]
        if on.size == 0:
            out[i] = True                      # no surface there (through hole / outside the outline): not hidden
            continue
        out[i] = bool(float(on.max()) >= float(depths[i]) - tol_mm)
    return out


def px_per_mm_at(pose: CameraPose, point_mm: np.ndarray, focal_px: float | None = None) -> float:
    """Picture scale (px per mm) at a model point for this pose (pinhole: f / depth)."""
    z = float(camera_points(np.asarray(point_mm, np.float64).reshape(1, 3), pose)[0, 2])
    return float((focal_px or pose.f) / max(z, 1e-6))


def depth_of(pose: CameraPose, points_mm: np.ndarray) -> np.ndarray:
    return camera_points(np.asarray(points_mm, np.float64).reshape(-1, 3), pose)[:, 2]


def outline_of(r: Render, epsilon: float = 1.5) -> list[list[float]]:
    """Outer outline of a render in full-frame px."""
    contours, _ = cv2.findContours(r.mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not contours:
        return []
    c = max(contours, key=cv2.contourArea)
    c = cv2.approxPolyDP(c, epsilon, True).reshape(-1, 2).astype(np.float64) / r.scale
    return [[round(float(x), 1), round(float(y), 1)] for x, y in c]


def angle_between_deg(a: np.ndarray, b: np.ndarray) -> float:
    a = np.asarray(a, np.float64)
    b = np.asarray(b, np.float64)
    cosv = float(a @ b / max(np.linalg.norm(a) * np.linalg.norm(b), 1e-12))
    return math.degrees(math.acos(max(-1.0, min(1.0, cosv))))
