"""3D registration of a CAD model to one image - the teach-time half of locate.cad.

Ported idea (original station, outline_locator.py): the outline seen in the picture is compared with the drawing's
outline from evenly spread viewing directions; the best views are refined into a full rigid pose by pulling the
drawing's silhouette boundary onto the observed boundary, then onto the image edges. Differences from the original:

* the part is segmented with GrabCut seeded by the operator's search area (the tool ROI), instead of a dozen colour
  threshold proposals - one ROI drawn round the part on a good image is the teach input;
* this runs once at teach (and for the hand-mirrored twin), never per frame: run time uses the projected outline;
* a known pose (for example the original station's recorded cad_pose) can be given as a hint: the view search is
  skipped and only the refinement runs.
"""
from __future__ import annotations

import hashlib
import math
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np
from scipy.optimize import least_squares
from scipy.spatial import cKDTree

from .model import CadModel
from .render import CameraPose, project, silhouette_mask

GRID = 64
RASTER = 128
TARGET_AREA = 900.0
_VIEW_CACHE: dict[tuple[str, int], dict[str, Any]] = {}


class RegistrationError(RuntimeError):
    """The drawing could not be lined up with the part in the image."""


@dataclass
class Registration:
    pose: CameraPose
    iou: float                    # silhouette vs segmented part
    edge_fit_px: float            # median distance of the silhouette boundary to image edges (full-res px)
    timing_ms: float
    info: dict[str, Any] = field(default_factory=dict)


def directions(count: int) -> np.ndarray:
    """Rotation matrices (rows = camera axes in model coordinates) looking at the part from spread directions."""
    out = []
    golden = math.pi * (3.0 - math.sqrt(5.0))
    for i in range(count):
        z = 1.0 - 2.0 * (i + 0.5) / count
        r = math.sqrt(max(0.0, 1.0 - z * z))
        az = np.array([math.cos(golden * i) * r, math.sin(golden * i) * r, z])
        helper = np.array([0.0, 0.0, 1.0]) if abs(az[2]) < 0.9 else np.array([1.0, 0.0, 0.0])
        ax = np.cross(helper, az)
        ax /= np.linalg.norm(ax)
        ay = np.cross(az, ax)
        out.append(np.stack([ax, ay, az]))
    return np.asarray(out)


def _fill_largest(mask: np.ndarray) -> np.ndarray:
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    out = np.zeros_like(mask)
    if contours:
        cv2.drawContours(out, [max(contours, key=cv2.contourArea)], -1, 255, -1)
    return out


def canonical(mask: np.ndarray) -> tuple[np.ndarray, dict[str, float]] | None:
    """Silhouette centred, scaled to a fixed area and turned so its principal axis is level (64 x 64 bool)."""
    m = cv2.moments(mask, binaryImage=True)
    area = m["m00"]
    if area < 30:
        return None
    cx, cy = m["m10"] / area, m["m01"] / area
    angle = 0.5 * math.atan2(2.0 * m["mu11"], m["mu20"] - m["mu02"])
    k = math.sqrt(TARGET_AREA / area)
    c, s = math.cos(-angle) * k, math.sin(-angle) * k
    mat = np.array([[c, -s, GRID / 2 - (c * cx - s * cy)], [s, c, GRID / 2 - (s * cx + c * cy)]])
    can = cv2.warpAffine(mask, mat, (GRID, GRID), flags=cv2.INTER_LINEAR) > 127
    return can, {"cx": cx, "cy": cy, "angle": angle, "area": area}


def view_templates(model: CadModel, count: int = 360) -> dict[str, Any]:
    """Canonical silhouettes of the model from 'count' directions (orthographic), cached per model."""
    key = (model.mesh_sha256, count)
    hit = _VIEW_CACHE.get(key)
    if hit is not None:
        return hit
    rots = directions(count)
    pts = model.vertices[:: max(1, len(model.vertices) // 12000)]
    per_mm = (RASTER - 12) / model.extent_mm
    outlines, info = [], []
    for rot in rots:
        flat = pts @ rot.T
        pix = np.rint(flat[:, :2] * per_mm + RASTER / 2).astype(np.int32)
        raster = np.zeros((RASTER, RASTER), np.uint8)
        raster[np.clip(pix[:, 1], 0, RASTER - 1), np.clip(pix[:, 0], 0, RASTER - 1)] = 255
        raster = _fill_largest(cv2.morphologyEx(raster, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8)))
        can = canonical(raster)
        if can is None:
            outlines.append(np.zeros(GRID * GRID, np.float32))
            info.append(None)
            continue
        outlines.append(can[0].reshape(-1).astype(np.float32))
        d = dict(can[1])
        d["cx_mm"] = (d["cx"] - RASTER / 2) / per_mm
        d["cy_mm"] = (d["cy"] - RASTER / 2) / per_mm
        d["area_mm2"] = d["area"] / per_mm ** 2
        info.append(d)
    arr = np.asarray(outlines)
    out = {"rots": rots, "outlines": arr, "sizes": arr.sum(axis=1), "info": info}
    _VIEW_CACHE[key] = out
    return out


def segment_part(image: np.ndarray, box: tuple[int, int, int, int], iterations: int = 5) -> np.ndarray:
    """Full-frame uint8 mask of the part inside 'box' (GrabCut seeded by the box), holes filled."""
    h, w = image.shape[:2]
    bgr = image if image.ndim == 3 else cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    x0, y0, x1, y1 = box
    mx, my = int(0.08 * (x1 - x0)) + 4, int(0.08 * (y1 - y0)) + 4
    cx0, cy0, cx1, cy1 = max(0, x0 - mx), max(0, y0 - my), min(w, x1 + mx), min(h, y1 + my)
    crop = bgr[cy0:cy1, cx0:cx1]
    k = min(1.0, 420.0 / max(1, crop.shape[1]))
    small = cv2.resize(crop, (max(8, int(crop.shape[1] * k)), max(8, int(crop.shape[0] * k))), interpolation=cv2.INTER_AREA)
    rect = (max(1, int((x0 - cx0) * k)), max(1, int((y0 - cy0) * k)),
            max(4, int((x1 - x0) * k) - 2), max(4, int((y1 - y0) * k) - 2))
    rect = (rect[0], rect[1], min(rect[2], small.shape[1] - rect[0] - 1), min(rect[3], small.shape[0] - rect[1] - 1))
    labels = np.zeros(small.shape[:2], np.uint8)
    cv2.setRNGSeed(12345)
    cv2.grabCut(small, labels, rect, np.zeros((1, 65)), np.zeros((1, 65)), iterations, cv2.GC_INIT_WITH_RECT)
    fg = ((labels == cv2.GC_FGD) | (labels == cv2.GC_PR_FGD)).astype(np.uint8) * 255
    fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    fg = _fill_largest(fg)
    out = np.zeros((h, w), np.uint8)
    out[cy0:cy1, cx0:cx1] = cv2.resize(fg, (crop.shape[1], crop.shape[0]), interpolation=cv2.INTER_NEAREST)
    return out


def hypotheses(model: CadModel, mask: np.ndarray, focal: float, size: tuple[int, int], keep: int = 4) -> list[dict[str, Any]]:
    obs = canonical(mask)
    if obs is None:
        return []
    can, seen = obs
    tmpl = view_templates(model)
    found = []
    for view, turn in ((can.reshape(-1).astype(np.float32), 0.0), (can[::-1, ::-1].reshape(-1).astype(np.float32), math.pi)):
        overlap = tmpl["outlines"] @ view
        iou = overlap / np.maximum(tmpl["sizes"] + float(view.sum()) - overlap, 1.0)
        for idx in np.argsort(-iou)[:keep]:
            d = tmpl["info"][int(idx)]
            if d is None:
                continue
            roll = seen["angle"] - d["angle"] + turn
            spin = np.array([[math.cos(roll), -math.sin(roll), 0.0], [math.sin(roll), math.cos(roll), 0.0], [0, 0, 1.0]])
            rot = spin @ tmpl["rots"][int(idx)]
            ppm = math.sqrt(seen["area"] / d["area_mm2"])
            depth = focal / ppm
            centre = spin[:2, :2] @ np.array([d["cx_mm"], d["cy_mm"]])
            tvec = [(seen["cx"] - size[0] / 2) / ppm - centre[0], (seen["cy"] - size[1] / 2) / ppm - centre[1], depth]
            rv = cv2.Rodrigues(rot)[0].ravel()
            found.append({"coarse_iou": float(iou[idx]),
                          "pose": CameraPose((float(rv[0]), float(rv[1]), float(rv[2])),
                                             (float(tvec[0]), float(tvec[1]), float(tvec[2])), float(focal))})
    found.sort(key=lambda h: -h["coarse_iou"])
    return found


def reduced_size(w: int, h: int, scale: float) -> tuple[int, int]:
    """(width, height) of an image reduced by 'scale', rounded exactly like render.silhouette_mask (an odd height such
    as 1755 * 0.5 must give the same 878 rows on both sides, or the IoU arrays do not line up)."""
    return round(w * scale), round(h * scale)


class _Views:
    """Silhouette masks and boundary points of one model on one reduced image, memoised by pose (lane SPEED2).

    A registration renders the same pose several times: the end pose of every fit is rendered by the overlap check,
    by the first round of the edge refinement and by the final edge-fit measure. The results are pure functions of
    (model, pose, size, scale), so a memo gives exactly the same arrays. Only end poses ('keep') are memorised; the
    poses inside a fit are rendered once anyway.
    """

    def __init__(self, model: CadModel, size: tuple[int, int], scale: float) -> None:
        self.model, self.size, self.scale = model, size, scale
        self._masks: dict[tuple[Any, ...], np.ndarray] = {}
        self._bpts: dict[tuple[Any, ...], np.ndarray | None] = {}
        self._last: tuple[np.ndarray, np.ndarray] | None = None     # (rvec + tvec, mask) of the latest render

    def _guide(self, pose: CameraPose) -> np.ndarray | None:
        """The latest mask when it was rendered at a nearby pose (a step of the same fit): silhouette_mask's guide.
        The result does not depend on the guide; a far one would only cost time."""
        if self._last is None:
            return None
        x = np.r_[pose.rvec, pose.tvec]
        prev, mask = self._last
        d = np.abs(x - prev)
        if float(d[:3].max()) < 0.05 and float(d[3:].max()) < 0.05 * max(1.0, float(np.abs(x[3:]).max())):
            return mask
        return None

    @staticmethod
    def key(pose: CameraPose) -> tuple[Any, ...]:
        return (tuple(float(v) for v in pose.rvec), tuple(float(v) for v in pose.tvec), float(pose.f))

    def mask(self, pose: CameraPose, keep: bool = False) -> np.ndarray:
        k = self.key(pose)
        hit = self._masks.get(k)
        if hit is None:
            hit = silhouette_mask(self.model, pose, self.size, self.scale, guide=self._guide(pose))
            hit.setflags(write=False)
            self._last = (np.r_[pose.rvec, pose.tvec], hit)
            if keep:
                self._masks[k] = hit
        return hit

    def boundary(self, pose: CameraPose, n: int = 260) -> np.ndarray | None:
        k = self.key(pose) + (n,)
        if k in self._bpts:
            return self._bpts[k]
        out = _boundary_from_mask(self.model, pose, self.mask(pose), self.size, self.scale, n)
        if out is not None:
            out.setflags(write=False)
        self._bpts[k] = out
        return out


def _boundary_from_mask(model: CadModel, pose: CameraPose, mask: np.ndarray, size: tuple[int, int], scale: float,
                        n: int = 260) -> np.ndarray | None:
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not contours:
        return None
    c = max(contours, key=cv2.contourArea)[:, 0]
    if len(c) < 30:
        return None
    samples = c[np.linspace(0, len(c) - 1, min(n, len(c))).astype(int)].astype(np.float64)
    uv = project(model.vertices, pose, size, scale)
    ok = np.isfinite(uv).all(axis=1)
    # lane SPEED2: an unbalanced tree builds ~1.7x faster; a nearest-neighbour query is exact whatever the tree's
    # shape (checked: the same 3D points on 80 random poses, duplicate vertices included)
    _d, nearest = cKDTree(uv[ok], balanced_tree=False, compact_nodes=False).query(samples)
    return model.vertices[ok][nearest]


def _boundary_points(model: CadModel, pose: CameraPose, size: tuple[int, int], scale: float, n: int = 260) -> np.ndarray | None:
    return _boundary_from_mask(model, pose, silhouette_mask(model, pose, size, scale), size, scale, n)


def _iou(model: CadModel, pose: CameraPose, observed: np.ndarray, size: tuple[int, int], scale: float,
         views: _Views | None = None) -> float:
    r = (views.mask(pose, keep=True) if views is not None else silhouette_mask(model, pose, size, scale)) > 0
    o = observed > 0
    return float((r & o).sum()) / max(1.0, float((r | o).sum()))


def _fit(model: CadModel, pose: CameraPose, distance: np.ndarray, size: tuple[int, int], scale: float,
         rounds: int, clip: float, views: _Views | None = None) -> CameraPose:
    x = np.r_[pose.rvec, pose.tvec]
    f = pose.f
    fs = f * scale
    cx, cy = size[0] * scale / 2.0, size[1] * scale / 2.0
    h, w = distance.shape
    for _ in range(rounds):
        p = CameraPose(tuple(x[:3]), tuple(x[3:]), f)
        bpts = views.boundary(p) if views is not None else _boundary_points(model, p, size, scale)
        if bpts is None:
            break

        def residual(q: np.ndarray, bpts: np.ndarray = bpts) -> np.ndarray:
            # lane SPEED2: render.project inlined (the same operations in the same order: R from cv2.Rodrigues of
            # the same 3 numbers, points @ R.T + t, f * x / z + c); the general path stays for points behind the camera
            xc = bpts @ cv2.Rodrigues(np.asarray(q[:3], np.float64))[0].T + np.asarray(q[3:], np.float64)
            z = xc[:, 2]
            if bool((z > 1e-6).all()):
                uv = np.empty((len(xc), 2))
                uv[:, 0] = fs * xc[:, 0] / z + cx
                uv[:, 1] = fs * xc[:, 1] / z + cy
            else:
                uv = project(bpts, CameraPose(tuple(q[:3]), tuple(q[3:]), f), size, scale)
            if not np.isfinite(uv).all():
                return np.full(len(bpts), clip)
            u = np.clip(uv[:, 0], 0, w - 1.001)
            v = np.clip(uv[:, 1], 0, h - 1.001)
            out = np.hypot(uv[:, 0] - u, uv[:, 1] - v)
            x0, y0 = u.astype(int), v.astype(int)
            fx, fy = u - x0, v - y0
            val = (distance[y0, x0] * (1 - fx) * (1 - fy) + distance[y0, x0 + 1] * fx * (1 - fy)
                   + distance[y0 + 1, x0] * (1 - fx) * fy + distance[y0 + 1, x0 + 1] * fx * fy)
            return np.minimum(val + out, clip)

        sol = least_squares(residual, x, method="trf", loss="soft_l1", f_scale=3.0, max_nfev=40,
                            x_scale=np.r_[0.05, 0.05, 0.05, 5.0, 5.0, 20.0])
        x = sol.x
    return CameraPose(tuple(float(v) for v in x[:3]), tuple(float(v) for v in x[3:]), f)


_RESULTS: OrderedDict[str, Registration] = OrderedDict()
_RESULTS_LOCK = threading.Lock()
RESULT_CACHE = 8


def _result_key(image: np.ndarray, model: CadModel, box: tuple[int, int, int, int], focal: float,
                hint: CameraPose | None, mask: np.ndarray | None) -> str:
    hsh = hashlib.blake2b(digest_size=20)
    for arr in (image, mask):
        if arr is None:
            hsh.update(b"none")
            continue
        a = np.ascontiguousarray(arr)
        hsh.update(repr((a.shape, a.dtype.str)).encode())
        hsh.update(memoryview(a).cast("B"))
    hsh.update(repr((model.mesh_sha256, model.part_number, tuple(int(v) for v in box), float(focal),
                     None if hint is None else _Views.key(hint))).encode())
    return hsh.hexdigest()


def register(image: np.ndarray, model: CadModel, box: tuple[int, int, int, int], *, focal: float | None = None,
             hint: CameraPose | None = None, mask: np.ndarray | None = None) -> Registration:
    """Rigid pose of 'model' for the part inside 'box' (full-frame px). Raises RegistrationError when it fails.

    Speed (lane SPEED2, 2026-11-25; identical poses and scores): each pose is rendered once (_Views), the fit's
    residual is computed without the general projection's overhead, and the same image + drawing + area + start pose
    answers from a small cache (the Inspect page often compares the same capture again with other settings).
    Fitting the candidate views side by side on threads was tried and dropped: the fit is held by the GIL (no gain)
    and concurrent BLAS calls hung once (OpenBLAS thread server)."""
    t0 = time.perf_counter()
    w = image.shape[1]
    focal_used = float(focal or (hint.f if hint else 0.615 * w))
    key = _result_key(image, model, box, focal_used, hint, mask)
    with _RESULTS_LOCK:
        hit = _RESULTS.get(key)
        if hit is not None:
            _RESULTS.move_to_end(key)
    if hit is not None:
        return Registration(hit.pose, hit.iou, hit.edge_fit_px, (time.perf_counter() - t0) * 1000.0, dict(hit.info))
    reg = _register(image, model, box, focal_used, hint, mask, t0)
    with _RESULTS_LOCK:
        _RESULTS[key] = reg
        while len(_RESULTS) > RESULT_CACHE:
            _RESULTS.popitem(last=False)
    return Registration(reg.pose, reg.iou, reg.edge_fit_px, reg.timing_ms, dict(reg.info))


def _register(image: np.ndarray, model: CadModel, box: tuple[int, int, int, int], focal: float,
              hint: CameraPose | None, mask: np.ndarray | None, t0: float) -> Registration:
    h, w = image.shape[:2]
    size = (w, h)
    observed = mask if mask is not None else segment_part(image, box)
    if int((observed > 0).sum()) < 0.002 * w * h:
        raise RegistrationError("no part found inside the search area (segmentation is empty)")
    scale = 0.5
    obs_small = cv2.resize(observed, reduced_size(w, h, scale), interpolation=cv2.INTER_NEAREST)
    edge = cv2.morphologyEx(obs_small, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8))
    dist_mask = cv2.GaussianBlur(cv2.distanceTransform(255 - edge, cv2.DIST_L2, 3), (0, 0), 1.0)
    hyps = [{"coarse_iou": None, "pose": hint}] if hint is not None else hypotheses(model, observed, focal, size)
    if not hyps:
        raise RegistrationError("the segmented part has no usable outline")
    views = _Views(model, size, scale)

    def fit_one(hyp: dict[str, Any]) -> tuple[float, CameraPose]:
        pose = _fit(model, hyp["pose"], dist_mask, size, scale, rounds=3, clip=60.0, views=views)
        return _iou(model, pose, obs_small, size, scale, views), pose

    best: tuple[float, CameraPose] | None = None
    tried = []
    for hyp in hyps[:6]:
        iou, pose = fit_one(hyp)
        tried.append(round(iou, 3))
        if best is None or iou > best[0]:
            best = (iou, pose)
        if iou > 0.93:
            break
    assert best is not None
    iou, pose = best
    # final pull onto real image edges near the observed boundary (the segmentation is a few px soft)
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    small_gray = cv2.resize(cv2.GaussianBlur(gray, (0, 0), 1.2), reduced_size(w, h, scale), interpolation=cv2.INTER_AREA)
    edges = cv2.Canny(small_gray, 30, 90)
    band = cv2.dilate(edge, np.ones((15, 15), np.uint8))
    edges[band == 0] = 0
    dist_edge = cv2.distanceTransform(255 - edges, cv2.DIST_L2, 3)
    refined = _fit(model, pose, dist_edge, size, scale, rounds=2, clip=10.0, views=views)
    iou2 = _iou(model, refined, obs_small, size, scale, views)
    if iou2 >= iou - 0.03:
        pose, iou = refined, iou2
    bpts = views.boundary(pose)
    fit_px = float("nan")
    if bpts is not None:
        uv = project(bpts, pose, size, scale)
        ok = np.isfinite(uv).all(axis=1) & (uv[:, 0] >= 0) & (uv[:, 1] >= 0) & (uv[:, 0] < dist_edge.shape[1] - 1) \
            & (uv[:, 1] < dist_edge.shape[0] - 1)
        if ok.any():
            fit_px = float(np.median(dist_edge[uv[ok, 1].astype(int), uv[ok, 0].astype(int)])) / scale
    if iou < 0.6:
        raise RegistrationError(f"the drawing does not fit the part (best silhouette overlap {iou:.2f})")
    return Registration(pose, iou, fit_px, (time.perf_counter() - t0) * 1000.0,
                        {"hypotheses": tried, "from_hint": hint is not None})


def candidate_poses(image: np.ndarray, model: CadModel, box: tuple[int, int, int, int], focal: float,
                    keep: int = 5, mask: np.ndarray | None = None) -> list[CameraPose]:
    """Several plausible rigid poses (view search on the segmented part, each pulled onto the segmentation once).

    The segmentation can leak into background of a similar colour, so the best silhouette overlap is not always the
    right view; the caller ranks these candidates by how well their outline lies on real image edges."""
    h, w = image.shape[:2]
    size = (w, h)
    observed = mask if mask is not None else segment_part(image, box)
    if int((observed > 0).sum()) < 0.002 * w * h:
        raise RegistrationError("no part found inside the search area (segmentation is empty)")
    scale = 0.5
    obs_small = cv2.resize(observed, reduced_size(w, h, scale), interpolation=cv2.INTER_NEAREST)
    edge = cv2.morphologyEx(obs_small, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8))
    dist_mask = cv2.GaussianBlur(cv2.distanceTransform(255 - edge, cv2.DIST_L2, 3), (0, 0), 1.0)
    out = []
    for hyp in hypotheses(model, observed, focal, size, keep=keep):
        out.append(_fit(model, hyp["pose"], dist_mask, size, scale, rounds=1, clip=60.0))
    return out


def edge_refine(image: np.ndarray, model: CadModel, pose: CameraPose, box: tuple[int, int, int, int],
                rounds: int = 2) -> CameraPose:
    """Pull the silhouette boundary onto Canny edges inside the (slightly grown) search area."""
    h, w = image.shape[:2]
    scale = 0.5
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    small = cv2.resize(cv2.GaussianBlur(gray, (0, 0), 1.2), reduced_size(w, h, scale), interpolation=cv2.INTER_AREA)
    edges = cv2.Canny(small, 30, 90)
    keep = np.zeros_like(edges)
    x0, y0, x1, y1 = (int(v * scale) for v in box)
    keep[max(0, y0 - 10):y1 + 10, max(0, x0 - 10):x1 + 10] = 255
    # only edges near the current outline: the band follows the pose, so clutter far away cannot pull it
    sil = silhouette_mask(model, pose, (w, h), scale)
    band = cv2.dilate(cv2.morphologyEx(sil, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8)), np.ones((21, 21), np.uint8))
    edges[(keep == 0) | (band == 0)] = 0
    dist = cv2.distanceTransform(255 - edges, cv2.DIST_L2, 3)
    return _fit(model, pose, dist, (w, h), scale, rounds=rounds, clip=8.0)
