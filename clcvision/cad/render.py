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
    def from_dict(d: dict[str, Any]) -> "CameraPose":
        r = [float(v) for v in d["rvec"]]
        t = [float(v) for v in d["tvec"]]
        f = float(d["f"])
        if len(r) != 3 or len(t) != 3 or not all(math.isfinite(v) for v in (*r, *t, f)) or f <= 0:
            raise ValueError("camera pose needs 3 finite rvec, 3 finite tvec and f > 0")
        return CameraPose((r[0], r[1], r[2]), (t[0], t[1], t[2]), f)

    def rotation(self) -> np.ndarray:
        return cv2.Rodrigues(np.asarray(self.rvec, np.float64))[0]

    def mirrored(self, axis: int) -> "CameraPose":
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
    f = model.faces
    a, b, c = xc[f[:, 0]], xc[f[:, 1]], xc[f[:, 2]]
    normal = np.cross(b - a, c - a)
    facing = np.einsum("ij,ij->i", normal, a) < 0.0          # True: front-facing (normal towards the camera)
    adj = model.edge_faces
    boundary = adj[:, 1] < 0
    second = np.where(boundary, adj[:, 0], adj[:, 1])
    keep = boundary | (facing[adj[:, 0]] != facing[second])
    uv = np.empty((len(xc), 2))
    uv[:, 0] = pose.f * xc[:, 0] / xc[:, 2]
    uv[:, 1] = pose.f * xc[:, 1] / xc[:, 2]
    return uv, model.edges[keep]


def silhouette_mask(model: CadModel, pose: CameraPose, size: tuple[int, int], scale: float = 1.0,
                    box: tuple[int, int, int, int] | None = None) -> np.ndarray:
    """Filled outer silhouette (uint8 0/255) of the model at this pose, on an image of 'size' reduced by 'scale'.

    box (x0, y0, x1, y1, in the reduced image) restricts the raster to a window; the part may extend beyond it.
    """
    w, h = int(round(size[0] * scale)), int(round(size[1] * scale))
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
    cv2.polylines(canvas, list(pts.reshape(-1, 2, 1, 2)), False, 255, 1, cv2.LINE_8, 4)
    # outside = everything 4-connected to the canvas frame that is not an edge pixel
    flood = canvas.copy()
    holder = np.zeros((flood.shape[0] + 2, flood.shape[1] + 2), np.uint8)
    border = np.argwhere(np.r_[canvas[0], canvas[-1], canvas[:, 0], canvas[:, -1]] == 0)
    if border.size == 0:
        return np.full_like(out, 255)
    cv2.floodFill(flood, holder, (0, 0), 128, flags=4)
    filled = (flood != 128).astype(np.uint8) * 255
    return filled[pad:-pad, pad:-pad]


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
