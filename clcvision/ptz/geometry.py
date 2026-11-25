"""Pinhole geometry of a pan/tilt camera (2026-11-25, lane PTZ).

Angles are degrees. The world frame looks along the camera's home direction: azimuth (az) grows to the right, elevation
(el) grows upwards. A camera pointed at (pan, tilt) first tilts up by `tilt` about its own x axis, then pans right by
`pan` about the vertical axis (the usual pan/tilt head). Image coordinates are pixels, x to the right, y downwards,
pixel centres at integers, principal point at the image centre.

Equirectangular pictures (panoramas, mosaics) are linear in az/el: az = az0 + x / ppd, el = el0 - y / ppd, ppd = pixels
per degree. A pinhole tile is placed into such a picture by remapping every target pixel through the camera (exact),
never by shifting rectangles, so wide tiles keep their perspective right.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

RAD = math.pi / 180.0


def rot(pan_deg: float, tilt_deg: float) -> np.ndarray:
    """Camera -> world rotation (3x3) for a head at pan/tilt degrees."""
    t, p = tilt_deg * RAD, pan_deg * RAD
    rx = np.array([[1.0, 0.0, 0.0], [0.0, math.cos(t), -math.sin(t)], [0.0, math.sin(t), math.cos(t)]])
    ry = np.array([[math.cos(p), 0.0, math.sin(p)], [0.0, 1.0, 0.0], [-math.sin(p), 0.0, math.cos(p)]])
    return ry @ rx


def focal_from_hfov(width: int, hfov_deg: float) -> float:
    return (width / 2.0) / math.tan(hfov_deg * RAD / 2.0)


def hfov_from_focal(width: int, f_px: float) -> float:
    return 2.0 * math.atan((width / 2.0) / max(f_px, 1e-9)) / RAD


@dataclass(frozen=True)
class View:
    """One camera picture: size, focal length (px) and pointing (degrees, the physical optical axis)."""
    width: int
    height: int
    f: float
    pan: float
    tilt: float

    @property
    def cx(self) -> float:
        return (self.width - 1) / 2.0

    @property
    def cy(self) -> float:
        return (self.height - 1) / 2.0

    @property
    def px_per_deg(self) -> float:
        """Picture scale at the centre."""
        return self.f * RAD

    def to_angles(self, x, y):
        """Image pixels -> world az/el (degrees)."""
        x = np.asarray(x, dtype=np.float64)
        y = np.asarray(y, dtype=np.float64)
        r = rot(self.pan, self.tilt)
        cx_, cy_ = (x - self.cx) / self.f, (y - self.cy) / self.f
        wx = r[0, 0] * cx_ + r[0, 1] * cy_ + r[0, 2]
        wy = r[1, 0] * cx_ + r[1, 1] * cy_ + r[1, 2]
        wz = r[2, 0] * cx_ + r[2, 1] * cy_ + r[2, 2]
        az = np.degrees(np.arctan2(wx, wz))
        el = np.degrees(np.arctan2(-wy, np.hypot(wx, wz)))
        return az, el

    def to_pixels(self, az, el):
        """World az/el (degrees) -> image pixels (x, y) and a mask of directions in front of the camera."""
        az = np.radians(np.asarray(az, dtype=np.float64))
        el = np.radians(np.asarray(el, dtype=np.float64))
        dx, dy, dz = np.cos(el) * np.sin(az), -np.sin(el), np.cos(el) * np.cos(az)
        rt = rot(self.pan, self.tilt).T
        cx_ = rt[0, 0] * dx + rt[0, 1] * dy + rt[0, 2] * dz
        cy_ = rt[1, 0] * dx + rt[1, 1] * dy + rt[1, 2] * dz
        cz_ = rt[2, 0] * dx + rt[2, 1] * dy + rt[2, 2] * dz
        front = cz_ > 1e-6
        safe = np.where(front, cz_, 1.0)
        return self.cx + self.f * cx_ / safe, self.cy + self.f * cy_ / safe, front

    def outline(self, n: int = 8):
        """az/el of points along the picture border (clockwise from top-left), n per side."""
        w, h = self.width - 1, self.height - 1
        t = np.linspace(0.0, 1.0, n, endpoint=False)
        xs = np.concatenate([t * w, np.full(n, w), (1 - t) * w, np.zeros(n)])
        ys = np.concatenate([np.zeros(n), t * h, np.full(n, h), (1 - t) * h])
        return self.to_angles(xs, ys)

    def shift_of_centre(self, other: "View") -> tuple[float, float]:
        """Where this view's centre content appears in `other`, relative to other's centre (px)."""
        az, el = self.to_angles(self.cx, self.cy)
        x, y, _ = other.to_pixels(az, el)
        return float(x) - other.cx, float(y) - other.cy


@dataclass(frozen=True)
class Grid:
    """An equirectangular picture grid: az = az0 + x / ppd, el = el0 - y / ppd."""
    az0: float
    el0: float
    ppd: float
    width: int
    height: int

    def angles(self, x, y):
        return (self.az0 + np.asarray(x, dtype=np.float64) / self.ppd,
                self.el0 - np.asarray(y, dtype=np.float64) / self.ppd)

    def pixels(self, az, el):
        return ((np.asarray(az, dtype=np.float64) - self.az0) * self.ppd,
                (self.el0 - np.asarray(el, dtype=np.float64)) * self.ppd)

    @staticmethod
    def around(az_min: float, az_max: float, el_min: float, el_max: float, ppd: float) -> "Grid":
        w = max(1, int(math.ceil((az_max - az_min) * ppd)) + 1)
        h = max(1, int(math.ceil((el_max - el_min) * ppd)) + 1)
        return Grid(float(az_min), float(el_max), float(ppd), w, h)

    def to_dict(self) -> dict:
        return {"az0": self.az0, "el0": self.el0, "ppd": self.ppd, "width": self.width, "height": self.height}


_UP: dict[tuple[int, int, int], tuple[np.ndarray, np.ndarray]] = {}


def smooth_maps(fn, x0: float, y0: float, w: int, h: int, step: int = 8):
    """Evaluate a smooth mapping fn(xs, ys) -> (u, v) for every pixel of a w x h region whose top-left pixel is
    (x0, y0): exactly on a coarse grid (every `step` px) and bilinearly in between. Perspective maps are smooth, so this
    is ~step^2 times cheaper than evaluating every pixel and differs by far less than a pixel."""
    nx, ny = int(math.ceil((w - 1) / step)) + 1, int(math.ceil((h - 1) / step)) + 1
    cx = x0 + np.arange(nx, dtype=np.float64) * step
    cy = y0 + np.arange(ny, dtype=np.float64) * step
    gx, gy = np.meshgrid(cx, cy)
    u, v = fn(gx, gy)
    if step == 1:
        return np.asarray(u, np.float32), np.asarray(v, np.float32)
    key = (w, h, step)
    fx_fy = _UP.get(key)
    if fx_fy is None:
        fx = np.broadcast_to((np.arange(w, dtype=np.float32) / step)[None, :], (h, w)).copy()
        fy = np.broadcast_to((np.arange(h, dtype=np.float32) / step)[:, None], (h, w)).copy()
        fx_fy = _UP[key] = (fx, fy)
        while len(_UP) > 16:
            _UP.pop(next(iter(_UP)))
    import cv2  # noqa: PLC0415 - geometry stays importable without OpenCV for pure math
    uu = cv2.remap(np.asarray(u, np.float32), fx_fy[0], fx_fy[1], cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    vv = cv2.remap(np.asarray(v, np.float32), fx_fy[0], fx_fy[1], cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    return uu, vv


def view_maps_into_grid(view: View, grid: Grid, x0: int, y0: int, w: int, h: int, step: int = 4):
    """cv2.remap maps that sample a camera picture (view) for the grid region [x0, x0+w) x [y0, y0+h)."""
    def fn(gx, gy):
        az, el = grid.angles(gx, gy)
        px, py, front = view.to_pixels(az, el)
        return np.where(front, px, -1e6), np.where(front, py, -1e6)
    return smooth_maps(fn, x0, y0, w, h, step)


def footprint(view: View, grid: Grid, margin: int = 2):
    """Bounding box (x0, y0, w, h) of a camera picture inside the grid, clipped; None when outside."""
    az, el = view.outline(12)
    gx, gy = grid.pixels(az, el)
    x0 = max(0, int(math.floor(float(np.min(gx)))) - margin)
    y0 = max(0, int(math.floor(float(np.min(gy)))) - margin)
    x1 = min(grid.width, int(math.ceil(float(np.max(gx)))) + margin + 1)
    y1 = min(grid.height, int(math.ceil(float(np.max(gy)))) + margin + 1)
    if x1 <= x0 or y1 <= y0:
        return None
    return x0, y0, x1 - x0, y1 - y0
