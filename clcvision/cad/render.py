"""Projection and silhouette rendering of a CAD model for a camera pose (pinhole, principal point at the centre).

Why silhouette edges instead of filling triangles: the finished-solid meshes have ~94 k triangles. Filling each one
(the original station's render_mask) costs ~130 ms per view in a Python loop, and cv2.fillPoly over all of them at
once uses the even-odd rule (overlapping triangles cancel). The outer outline of a projected solid is made of mesh
edges whose two triangles face opposite ways (plus open boundary edges). Drawing only those edges and flood-filling
the outside gives the filled outer silhouette in a few milliseconds, with through-holes filled - which is what both
the locator and the silhouette check compare against (labels and holes inside the part are not part of the outline).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np

from .model import CadModel


@dataclass(frozen=True)
class CameraPose:
    """Rigid model pose in the camera frame (OpenCV convention) and the focal length in px of the full frame."""
    rvec: tuple[float, float, float]
    tvec: tuple[float, float, float]
    f: float

    def to_dict(self) -> dict[str, Any]:
        return {"rvec": [float(v) for v in self.rvec], "tvec": [float(v) for v in self.tvec], "f": float(self.f)}

    @staticmethod
    def from_dict(d: dict[str, Any]) -> CameraPose:
        r = [float(v) for v in d["rvec"]]
        t = [float(v) for v in d["tvec"]]
        f = float(d["f"])
        if len(r) != 3 or len(t) != 3 or not all(math.isfinite(v) for v in (*r, *t, f)) or f <= 0:
            raise ValueError("camera pose needs 3 finite rvec, 3 finite tvec and f > 0")
        return CameraPose((r[0], r[1], r[2]), (t[0], t[1], t[2]), f)

    def rotation(self) -> np.ndarray:
        return cv2.Rodrigues(np.asarray(self.rvec, np.float64))[0]

    def mirrored(self, axis: int) -> CameraPose:
        """Pose that shows the mirror-image model (model axis 'axis' negated) as the horizontal mirror image of this
        view (about the principal point): R' = Fx R D, t' = Fx t with Fx = diag(-1, 1, 1), D = model reflection."""
        fx = np.diag([-1.0, 1.0, 1.0])
        d = np.eye(3)
        d[axis, axis] = -1.0
        r = fx @ self.rotation() @ d
        t = fx @ np.asarray(self.tvec, np.float64)
        rv = cv2.Rodrigues(r)[0].ravel()
        return CameraPose((float(rv[0]), float(rv[1]), float(rv[2])), (float(t[0]), float(t[1]), float(t[2])), self.f)


def camera_points(points: np.ndarray, pose: CameraPose) -> np.ndarray:
    return np.asarray(points, np.float64).reshape(-1, 3) @ pose.rotation().T + np.asarray(pose.tvec, np.float64)


def project(points: np.ndarray, pose: CameraPose, size: tuple[int, int], scale: float = 1.0) -> np.ndarray:
    """Image px (pixel-centred, of an image 'size' = (w, h) reduced by 'scale') of 3D model points (mm).
    Points at or behind the camera come back as NaN."""
    xc = camera_points(points, pose)
    z = xc[:, 2]
    ok = z > 1e-6
    out = np.full((len(xc), 2), np.nan)
    f = pose.f * scale
    cx, cy = size[0] * scale / 2.0, size[1] * scale / 2.0
    out[ok, 0] = f * xc[ok, 0] / z[ok] + cx
    out[ok, 1] = f * xc[ok, 1] / z[ok] + cy
    return out


def silhouette_edges(model: CadModel, pose: CameraPose) -> tuple[np.ndarray, np.ndarray] | None:
    """(projected vertices at full scale, (K, 2) vertex index pairs of outline-capable edges); None if the part is
    (partly) behind the camera."""
    xc = camera_points(model.vertices, pose)
    if float(xc[:, 2].min()) <= 1.0:
        return None
    # lane SPEED2: the face normals component by component on 1-D columns (the same products and differences as
    # np.cross / einsum on (N, 3) rows - checked equal on random poses - without the row gathers and temporaries)
    f = model.faces
    X, Y, Z = xc[:, 0], xc[:, 1], xc[:, 2]
    f0, f1, f2 = f[:, 0], f[:, 1], f[:, 2]
    ax, ay, az = X[f0], Y[f0], Z[f0]
    ux, uy, uz = X[f1] - ax, Y[f1] - ay, Z[f1] - az
    vx, vy, vz = X[f2] - ax, Y[f2] - ay, Z[f2] - az
    facing = ((uy * vz - uz * vy) * ax + (uz * vx - ux * vz) * ay + (ux * vy - uy * vx) * az) < 0.0
    adj = model.edge_faces
    boundary = adj[:, 1] < 0
    second = np.where(boundary, adj[:, 0], adj[:, 1])
    keep = boundary | (facing[adj[:, 0]] != facing[second])
    uv = np.empty((len(xc), 2))
    uv[:, 0] = pose.f * xc[:, 0] / xc[:, 2]
    uv[:, 1] = pose.f * xc[:, 1] / xc[:, 2]
    return uv, model.edges[keep]


def _flood_filled(canvas: np.ndarray) -> np.ndarray | None:
    """Filled silhouette of a drawn edge canvas: everything not 4-connected to the canvas frame. None = no undrawn
    pixel on the frame (the caller returns a full mask, as before)."""
    border = np.argwhere(np.r_[canvas[0], canvas[-1], canvas[:, 0], canvas[:, -1]] == 0)
    if border.size == 0:
        return None
    flood = canvas.copy()
    holder = np.zeros((flood.shape[0] + 2, flood.shape[1] + 2), np.uint8)
    cv2.floodFill(flood, holder, (0, 0), 128, flags=4)
    return (flood != 128).astype(np.uint8) * 255


DEEP_MARGIN_PX = 2.5     # guided drawing: a skipped edge's midpoint pixel lies this much deeper than its half length


def _deep_inside(filled: np.ndarray, pts: np.ndarray) -> np.ndarray:
    """Which edges (fixed-point px, shift 4, canvas coordinates) lie wholly inside 'filled', with room to spare.

    An edge drawn by cv2 (LINE_8) only sets pixels whose centres are within ~0.71 px of the ideal segment; every point
    of the segment is within half its length of its midpoint, and the midpoint within 0.71 px of its pixel centre c.
    So when the exact Euclidean distance from c to the nearest pixel outside 'filled' exceeds half the length + 2.5 px,
    none of the edge's pixels can be outside."""
    dist = cv2.distanceTransform(filled, cv2.DIST_L2, cv2.DIST_MASK_PRECISE)
    h, w = filled.shape
    p = pts.astype(np.float64) / 16.0
    mid = 0.5 * (p[:, 0] + p[:, 1])
    half = 0.5 * np.hypot(p[:, 1, 0] - p[:, 0, 0], p[:, 1, 1] - p[:, 0, 1])
    cx, cy = np.rint(mid[:, 0]), np.rint(mid[:, 1])
    ok = (cx >= 0) & (cx < w) & (cy >= 0) & (cy < h)
    deep = np.zeros(len(pts), bool)
    ix, iy = cx[ok].astype(np.intp), cy[ok].astype(np.intp)
    deep[ok] = dist[iy, ix] > half[ok] + DEEP_MARGIN_PX
    return deep


def silhouette_mask(model: CadModel, pose: CameraPose, size: tuple[int, int], scale: float = 1.0,
                    box: tuple[int, int, int, int] | None = None, guide: np.ndarray | None = None) -> np.ndarray:
    """Filled outer silhouette (uint8 0/255) of the model at this pose, on an image of 'size' reduced by 'scale'.

    box (x0, y0, x1, y1, in the reduced image) restricts the raster to a window; the part may extend beyond it.
    guide (lane SPEED2): the filled silhouette of a nearby pose on the same raster (e.g. the previous step of a fit).
    Most outline-capable edges lie deep inside the part; drawing them cannot change which pixels the flood fill from
    the frame reaches. With a guide, the edges near the guide's outline are drawn first, the part is filled, and every
    edge not provably deep inside that fill (see _deep_inside) is drawn as well before the final fill - so the result
    is exactly the mask without a guide, whatever the guide (a poor guide only saves less time).
    """
    w, h = round(size[0] * scale), round(size[1] * scale)
    x0, y0, x1, y1 = box if box is not None else (0, 0, w, h)
    out = np.zeros((y1 - y0, x1 - x0), np.uint8)
    found = silhouette_edges(model, pose)
    if found is None:
        return out
    uv, edges = found
    uv = uv * scale + np.array([size[0] * scale / 2.0 - x0, size[1] * scale / 2.0 - y0])
    # draw on a canvas with a 2 px frame so the flood fill can walk round a part that leaves the window
    pad = 2
    canvas = np.zeros((out.shape[0] + 2 * pad, out.shape[1] + 2 * pad), np.uint8)
    lo = np.array([-pad - 1.0, -pad - 1.0])
    hi = np.array([out.shape[1] + pad, out.shape[0] + pad], np.float64)
    seg = uv[edges] + pad                                     # (K, 2, 2)
    inside = np.all((seg >= lo + pad - 1e4) & (seg <= hi + pad + 1e4), axis=(1, 2))
    seg = np.clip(seg[inside], -1e4, 1e4)
    pts = np.round(seg * 16.0).astype(np.int32)
    if guide is not None and guide.shape == out.shape and len(pts) > 2000:
        filled = _guided(canvas, pts, guide, pad)
    else:
        cv2.polylines(canvas, pts.reshape(-1, 2, 1, 2), False, 255, 1, cv2.LINE_8, 4)
        filled = _flood_filled(canvas)
    if filled is None:
        return np.full_like(out, 255)
    return filled[pad:-pad, pad:-pad]


def _guided(canvas: np.ndarray, pts: np.ndarray, guide: np.ndarray, pad: int) -> np.ndarray | None:
    """silhouette_mask's guided drawing (identical result, see there); canvas is drawn on."""
    g = np.zeros_like(canvas)
    g[pad:-pad, pad:-pad] = guide
    first = ~_deep_inside(g, pts)                        # near (or outside) the guide's outline
    cv2.polylines(canvas, pts[first].reshape(-1, 2, 1, 2), False, 255, 1, cv2.LINE_8, 4)
    if canvas[0, 0]:
        # the flood seed itself is drawn: take the plain path (draw everything) rather than reason about it
        cv2.polylines(canvas, pts[~first].reshape(-1, 2, 1, 2), False, 255, 1, cv2.LINE_8, 4)
        return _flood_filled(canvas)
    filled = _flood_filled(canvas)
    if filled is None:
        cv2.polylines(canvas, pts[~first].reshape(-1, 2, 1, 2), False, 255, 1, cv2.LINE_8, 4)
        return _flood_filled(canvas)
    rest = pts[~first]
    late = rest[~_deep_inside(filled, rest)]
    if len(late):
        cv2.polylines(canvas, late.reshape(-1, 2, 1, 2), False, 255, 1, cv2.LINE_8, 4)
        filled = _flood_filled(canvas)
    return filled


def outline_polygon(mask: np.ndarray, epsilon: float = 1.0) -> np.ndarray:
    """Outer outline (N, 2) float px of the largest blob in a silhouette mask (empty array if none)."""
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not contours:
        return np.zeros((0, 2))
    c = max(contours, key=cv2.contourArea)
    if epsilon > 0:
        c = cv2.approxPolyDP(c, epsilon, True)
    return c.reshape(-1, 2).astype(np.float64)


def render_outline(model: CadModel, pose: CameraPose, size: tuple[int, int], epsilon: float = 1.0) -> np.ndarray:
    """Outline polygon of the model at this pose in full-frame px (pixel-centred)."""
    return outline_polygon(silhouette_mask(model, pose, size), epsilon)
