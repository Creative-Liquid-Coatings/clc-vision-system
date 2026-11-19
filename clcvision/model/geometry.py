"""Geometry contract.

Conventions (docs/ARCHITECTURE.md):
* Image coordinates: x to the right, y down, origin at the CENTRE of the top-left pixel (pixel-centred).
* Angles: radians internally; positive = clockwise on screen (y-down image coordinates).
* Part (fixture) coordinates: millimetres, same handedness as the image.
* Pose2D maps part millimetres -> image pixels:  p_img = s * R(theta) @ p_mm + t,
  where s = pixels per millimetre (from the camera calibration) and t = image position of the part origin.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np


@dataclass(frozen=True)
class Pose2D:
    x: float        # image x (px) of the part origin
    y: float        # image y (px) of the part origin
    theta: float    # radians, clockwise-positive on screen
    scale: float    # pixels per millimetre

    @staticmethod
    def identity(px_per_mm: float = 1.0) -> "Pose2D":
        """Image frame expressed in millimetres from the top-left pixel centre."""
        return Pose2D(0.0, 0.0, 0.0, float(px_per_mm))

    def matrix(self) -> np.ndarray:
        c, s = math.cos(self.theta), math.sin(self.theta)
        return np.array([[self.scale * c, -self.scale * s, self.x],
                         [self.scale * s, self.scale * c, self.y]], dtype=np.float64)

    def apply(self, pts_mm) -> np.ndarray:
        p = np.asarray(pts_mm, dtype=np.float64).reshape(-1, 2)
        m = self.matrix()
        return p @ m[:, :2].T + m[:, 2]

    def inverse_apply(self, pts_px) -> np.ndarray:
        p = np.asarray(pts_px, dtype=np.float64).reshape(-1, 2) - np.array([self.x, self.y])
        c, s = math.cos(self.theta), math.sin(self.theta)
        r = np.array([[c, -s], [s, c]])
        return (p @ r) / self.scale

    def compose(self, local_x_mm: float, local_y_mm: float, local_theta: float = 0.0) -> "Pose2D":
        """Image pose of a sub-frame placed at (x, y, theta) in this part frame (same scale)."""
        o = self.apply([[local_x_mm, local_y_mm]])[0]
        return Pose2D(float(o[0]), float(o[1]), self.theta + local_theta, self.scale)

    def to_dict(self) -> dict:
        return {"x": self.x, "y": self.y, "theta_deg": math.degrees(self.theta), "px_per_mm": self.scale}


@dataclass(frozen=True)
class RectROI:
    """Rotated rectangle in part millimetres (centre, size, angle in degrees, clockwise-positive)."""
    cx: float
    cy: float
    w: float
    h: float
    angle_deg: float = 0.0

    def corners_mm(self) -> np.ndarray:
        a = math.radians(self.angle_deg)
        c, s = math.cos(a), math.sin(a)
        hw, hh = self.w / 2.0, self.h / 2.0
        local = np.array([[-hw, -hh], [hw, -hh], [hw, hh], [-hw, hh]], dtype=np.float64)
        r = np.array([[c, -s], [s, c]])
        return local @ r.T + np.array([self.cx, self.cy])

    def polygon_px(self, pose: Pose2D) -> np.ndarray:
        return pose.apply(self.corners_mm())


@dataclass(frozen=True)
class CircleROI:
    cx: float
    cy: float
    r: float

    def polygon_px(self, pose: Pose2D, n: int = 72) -> np.ndarray:
        a = np.linspace(0.0, 2.0 * math.pi, n, endpoint=False)
        pts = np.stack([self.cx + self.r * np.cos(a), self.cy + self.r * np.sin(a)], axis=1)
        return pose.apply(pts)


@dataclass(frozen=True)
class PolygonROI:
    points: tuple[tuple[float, float], ...]

    def polygon_px(self, pose: Pose2D) -> np.ndarray:
        return pose.apply(np.asarray(self.points, dtype=np.float64))


def roi_mask(shape_hw, polygon_px: np.ndarray) -> np.ndarray:
    """uint8 mask (0/255) of a pixel-centred polygon, drawn with 1/16 px precision."""
    h, w = int(shape_hw[0]), int(shape_hw[1])
    mask = np.zeros((h, w), np.uint8)
    pts = np.round(np.asarray(polygon_px, dtype=np.float64) * 16.0).astype(np.int32).reshape(-1, 1, 2)
    cv2.fillPoly(mask, [pts], 255, lineType=cv2.LINE_8, shift=4)
    return mask


def bounding_box(polygon_px: np.ndarray, shape_hw) -> tuple[int, int, int, int]:
    """Integer (x0, y0, x1, y1) box clipped to the image, x1/y1 exclusive."""
    p = np.asarray(polygon_px, dtype=np.float64)
    h, w = int(shape_hw[0]), int(shape_hw[1])
    x0 = max(0, int(math.floor(p[:, 0].min())))
    y0 = max(0, int(math.floor(p[:, 1].min())))
    x1 = min(w, int(math.ceil(p[:, 0].max())) + 1)
    y1 = min(h, int(math.ceil(p[:, 1].max())) + 1)
    return x0, y0, x1, y1
