"""Extents model of one PTZ camera, and the calibration job that measures it (2026-11-25, lane PTZ).

What the model knows (data_dir/ptz/<serial>.json):
- ranges: the camera's own control ranges (pan, tilt, zoom, focus: min, max, step, default) = its extents;
- zoom -> focal length in pixels (so horizontal / vertical field of view and px per degree at every zoom), as a table
  interpolated in log space (zoom lenses are close to exponential: the ValueHD measured 2.1x at 6000, 3.5x at 10000);
- pan/tilt units -> degrees (DirectShow reports degrees, so 1.0 unless calibration finds an inverted axis: the sign);
- boresight: how far the optical axis drifts with zoom (degrees, relative to the widest zoom);
- backlash of pan, tilt (units) and focus, measured by approaching the same position from both sides;
- settle time: ms = base + per_deg * |pan/tilt move| + per_zoom * |zoom move| (fitted to every move it timed).

World directions: az = (pan - backlash_pan/2 * dir) * pan_deg_per_unit + boresight_pan(zoom), where dir is the
direction of the last pan move (+1 when the position was approached from below); likewise el for tilt. The simulator
follows the same physics, so tests can check the fit against its truth.

Calibration (calibrate()): at a few zoom levels it moves by known steps (about 12 % of the picture), measures the
picture shift with phase correlation and fits the focal length through the exact pinhole geometry; the zoom chain
(each level's picture shrunk by the measured zoom ratio and correlated with the centre of the previous level's picture)
gives the boresight drift and cross-checks the ratio; a last move at an intermediate zoom validates the interpolation.
Without a calibration the model is a default: the known ValueHD numbers for that camera, else a generic 60 deg lens.
"""
from __future__ import annotations

import json
import math
import os
import re
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from .control import (
    ECHO_TOL,
    STILL_FRAMES,
    STILL_LEVEL,
    FeaturePtz,
    PtzError,
    change,
    thumbnail,
)
from .geometry import RAD, View, focal_from_hfov, hfov_from_focal, smooth_maps
from .stitch import phase_shift

MODEL_VERSION = 1
STEP_FRACTION = 0.12        # calibration steps move the picture by about this fraction of its width
MIN_RESPONSE = 0.05
DARK_LEVEL = 25.0           # mean grey level below which a skipped zoom level is reported as "too dark"
RATIO_SLACK = 1.6           # a measured zoom step may differ from the prior lens curve's step by at most this factor
STRONG_RESPONSE = 0.25      # both matches at least this good: the level's f_tilt / f_pan counts towards the tilt scale
WEAK_AGREE = 0.08           # both matches weak: pan and tilt must give the same scale within this share, or no level
PAN_PREFERRED = 0.5         # the pan fit is used unless its match is below this fraction of the tilt match
LEVEL_RESPONSE = 0.1        # a zoom level counts only when at least one of its two matches reaches this


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def safe_name(serial: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(serial))[:80] or "camera"


@dataclass
class ZoomPoint:
    zoom: float
    f_px: float
    bore_pan: float = 0.0
    bore_tilt: float = 0.0


@dataclass
class PtzModel:
    serial: str
    width: int
    height: int
    ranges: dict[str, Any]
    points: list[ZoomPoint]
    pan_deg_per_unit: float = 1.0
    tilt_deg_per_unit: float = 1.0
    backlash_pan: float = 0.0
    backlash_tilt: float = 0.0
    backlash_focus: float | None = None
    settle: dict[str, float] = field(default_factory=lambda: {"base_ms": 600.0, "per_deg_ms": 25.0,
                                                              "per_zoom_ms": 0.25})
    calibrated: str | None = None
    user: str = ""
    source: str = "default"
    validation: dict[str, Any] = field(default_factory=dict)
    calibration: dict[str, Any] = field(default_factory=dict)
    panorama: str | None = None
    notes: list[str] = field(default_factory=list)
    # the part of each axis range that shows the scene (camera units); a panorama of "the full range" stays inside it.
    # The HD Camera's own base fills the picture below tilt about -50 (lane PTZ, 2026-11-25).
    usable: dict[str, list[float]] = field(default_factory=dict)
    proven_zoom: float | None = None            # the longest zoom calibration really measured (None: not calibrated)
    motion: dict[str, Any] = field(default_factory=dict)    # {"readback": "live"|"echo", "delay_s", "settle_s", ...}

    # ------------------------------------------------------------------ optics
    def zrange(self) -> tuple[float, float]:
        z = self.ranges.get("zoom")
        return (float(z["min"]), float(z["max"])) if z else (0.0, 0.0)

    def _pts(self) -> list[ZoomPoint]:
        return sorted(self.points, key=lambda p: p.zoom)

    def f(self, zoom: float | None = None) -> float:
        pts = self._pts()
        if zoom is None or len(pts) == 1:
            return pts[0].f_px
        zs = np.array([p.zoom for p in pts])
        lf = np.log([p.f_px for p in pts])
        z = float(zoom)
        if z <= zs[0]:
            k = (lf[1] - lf[0]) / max(zs[1] - zs[0], 1e-9)
            return float(math.exp(lf[0] + k * (z - zs[0])))
        if z >= zs[-1]:
            k = (lf[-1] - lf[-2]) / max(zs[-1] - zs[-2], 1e-9)
            return float(math.exp(lf[-1] + k * (z - zs[-1])))
        return float(math.exp(np.interp(z, zs, lf)))

    def bore(self, zoom: float | None) -> tuple[float, float]:
        pts = self._pts()
        if zoom is None or len(pts) == 1:
            return pts[0].bore_pan, pts[0].bore_tilt
        zs = [p.zoom for p in pts]
        return (float(np.interp(zoom, zs, [p.bore_pan for p in pts])),
                float(np.interp(zoom, zs, [p.bore_tilt for p in pts])))

    def ppd(self, zoom: float | None = None) -> float:
        return self.f(zoom) * RAD

    def hfov(self, zoom: float | None = None) -> float:
        return hfov_from_focal(self.width, self.f(zoom))

    def vfov(self, zoom: float | None = None) -> float:
        return hfov_from_focal(self.height, self.f(zoom))

    def zoom_for_ppd(self, ppd: float) -> float:
        lo, hi = self.zrange()
        if hi <= lo or self.ppd(hi) <= self.ppd(lo):
            return lo
        if ppd <= self.ppd(lo):
            return lo
        if ppd >= self.ppd(hi):
            return hi
        for _ in range(60):
            mid = (lo + hi) / 2.0
            if self.ppd(mid) < ppd:
                lo = mid
            else:
                hi = mid
        return hi

    def scaled_to(self, width: int, height: int) -> PtzModel:
        """The same camera streaming another resolution (focal length scales with the width)."""
        if width == self.width and height == self.height:
            return self
        s = width / float(self.width)
        d = self.to_dict()
        d["width"], d["height"] = int(width), int(height)
        d["points"] = [{**p, "f_px": p["f_px"] * s} for p in d["points"]]
        return PtzModel.from_dict(d)

    # ------------------------------------------------------------------ pointing
    def world(self, pan: float, tilt: float, zoom: float | None, dir_pan: int = 1, dir_tilt: int = 1) -> tuple[float, float]:
        bp, bt = self.bore(zoom)
        az = (pan - self.backlash_pan / 2.0 * dir_pan) * self.pan_deg_per_unit + bp
        el = (tilt - self.backlash_tilt / 2.0 * dir_tilt) * self.tilt_deg_per_unit + bt
        return az, el

    def units(self, az: float, el: float, zoom: float | None, dir_pan: int = 1, dir_tilt: int = 1) -> tuple[float, float]:
        bp, bt = self.bore(zoom)
        pan = (az - bp) / self.pan_deg_per_unit + self.backlash_pan / 2.0 * dir_pan
        tilt = (el - bt) / self.tilt_deg_per_unit + self.backlash_tilt / 2.0 * dir_tilt
        return pan, tilt

    def view(self, pan: float, tilt: float, zoom: float | None, dir_pan: int = 1, dir_tilt: int = 1,
             size: tuple[int, int] | None = None) -> View:
        az, el = self.world(pan, tilt, zoom, dir_pan, dir_tilt)
        f = self.f(zoom)
        w, h = (self.width, self.height) if size is None else (int(size[0]), int(size[1]))
        if w != self.width:
            f *= w / float(self.width)
        return View(w, h, f, az, el)

    def settle_estimate_ms(self, d_deg: float, d_zoom: float) -> float:
        s = self.settle
        return float(s.get("base_ms", 600.0) + s.get("per_deg_ms", 25.0) * abs(d_deg)
                     + s.get("per_zoom_ms", 0.25) * abs(d_zoom))

    # ------------------------------------------------------------------ views for the UI
    def summary(self) -> dict[str, Any]:
        zlo, zhi = self.zrange()
        return {"calibrated": self.calibrated, "source": self.source, "user": self.user,
                "sensor": [self.width, self.height],
                "hfov_wide": round(self.hfov(zlo), 2), "hfov_tele": round(self.hfov(zhi), 2),
                "vfov_wide": round(self.vfov(zlo), 2), "vfov_tele": round(self.vfov(zhi), 2),
                "px_per_deg_wide": round(self.ppd(zlo), 3), "px_per_deg_tele": round(self.ppd(zhi), 3),
                "zoom_ratio": round(self.f(zhi) / self.f(zlo), 3),
                "pan_deg_per_unit": self.pan_deg_per_unit, "tilt_deg_per_unit": self.tilt_deg_per_unit,
                "backlash": {"pan": round(self.backlash_pan, 3), "tilt": round(self.backlash_tilt, 3),
                             "focus": self.backlash_focus},
                "settle": {k: round(v, 3) for k, v in self.settle.items()},
                "validation": self.validation, "panorama": self.panorama, "notes": list(self.notes),
                "proven_zoom": self.proven_zoom, "tele_proven": self.tele_proven(),
                "motion": {k: v for k, v in (self.motion or {}).items() if k != "moves"}}

    def tele_proven(self) -> bool | None:
        """True when calibration measured the longest zoom; None before any calibration."""
        if not self.calibrated or self.proven_zoom is None:
            return None
        _zlo, zhi = self.zrange()
        step = float((self.ranges.get("zoom") or {}).get("step") or 1)
        return self.proven_zoom >= zhi - step

    def proven(self, zoom: float | None) -> bool:
        """Is the scale at this zoom measured (or interpolated between measured zooms)?"""
        if zoom is None or self.proven_zoom is None or not self.calibrated:
            return bool(self.calibrated)
        step = float((self.ranges.get("zoom") or {}).get("step") or 1)
        return float(zoom) <= self.proven_zoom + step

    def table(self, n: int = 9) -> list[dict[str, Any]]:
        zlo, zhi = self.zrange()
        zs = np.linspace(zlo, zhi, n) if zhi > zlo else [zlo]
        return [{"zoom": round(float(z)), "hfov": round(self.hfov(z), 2), "vfov": round(self.vfov(z), 2),
                 "px_per_deg": round(self.ppd(z), 3), "magnification": round(self.f(z) / self.f(zlo), 3)} for z in zs]

    # ------------------------------------------------------------------ persistence
    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["version"] = MODEL_VERSION
        return d

    @staticmethod
    def from_dict(d: dict[str, Any]) -> PtzModel:
        d = dict(d)
        d.pop("version", None)
        d["points"] = [ZoomPoint(**p) for p in d.get("points") or []]
        known = set(PtzModel.__dataclass_fields__)
        return PtzModel(**{k: v for k, v in d.items() if k in known})

    def save(self, folder: Path) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{safe_name(self.serial)}.json"
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(self.to_dict(), indent=1), encoding="utf-8")
        os.replace(tmp, path)
        return path

    @staticmethod
    def load(folder: Path, serial: str) -> PtzModel | None:
        path = folder / f"{safe_name(serial)}.json"
        if not path.is_file():
            return None
        try:
            return PtzModel.from_dict(json.loads(path.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001 - a corrupt model is replaced by the default (and recalibrated)
            return None


KNOWN = {
    # ValueHD "HD Camera" (USB 2E7E:085C), measured on CLC03-IT017 2026-11-21: 30.9 px/deg at the centre at zoom 0
    # on 1920 px (pinhole f = 1770 px: 57 deg across), 2.1x at zoom 6000 and 3.5x at 10000 (exponential), focus
    # backlash about 200 units. Over VISCA (the original app, COM6) one pan unit moved the picture 2.045 px and one
    # tilt unit 1.971 px at zoom 0 (1920 px): 0.066 / 0.068 deg per unit.
    "valuehd": {"hfov0": 57.0, "mag_max": 7.7, "zoom_max": 16384.0, "backlash_focus": 200.0,
                "settle": {"base_ms": 700.0, "per_deg_ms": 30.0, "per_zoom_ms": 0.24},
                # below tilt -50 the camera looks at its own base (real HD Camera panoramas, lane PTZ 2026-11-25)
                "usable": {"tilt": [-50.0, 90.0]},
                # over DirectShow its Pan/Tilt read-back echoes the command (5/3-deg grid) and the picture starts
                # moving 0.6-0.9 s after a command (lane PTZREAL, 2026-11-25)
                "motion": {"readback": "echo", "delay_s": 0.9}},
}


def apply_known_usable(m: PtzModel, name: str = "") -> PtzModel:
    """A model saved before 'usable' existed (or calibrated from one) gets its camera type's usable range."""
    if m.usable:
        return m
    prof = KNOWN.get(known_profile(name, m.serial) or "", None)
    if prof and prof.get("usable"):
        m.usable = {k: list(v) for k, v in prof["usable"].items()}
    return m


def usable_range(m: PtzModel, axis: str) -> tuple[float, float]:
    """The axis range a panorama covers by default: the usable part of the camera's range."""
    r = m.ranges[axis]
    lo, hi = float(r["min"]), float(r["max"])
    u = (m.usable or {}).get(axis)
    if u and len(u) >= 2:
        a, b = max(lo, min(float(u[0]), float(u[1]))), min(hi, max(float(u[0]), float(u[1])))
        if a < b:
            return a, b
    return lo, hi


def around_view(m: PtzModel, pose: dict[str, Any], zoom: float | None, tiles: float = 3.0, overlap: float = 0.3,
                ) -> tuple[tuple[float, float], tuple[float, float]]:
    """Pan and tilt ranges of a panorama "around the current view": tiles x tiles pictures (3 x 3 = 9) centred on
    where the camera looks now (inside the usable range), instead of the whole range (a 2-4 minute job). The range
    spans (tiles - 1) picture steps at this overlap, so panorama.plan_panorama at the same zoom and overlap plans
    exactly tiles pictures per row and column (QA3-B #6: it planned 6 x 6 = 36)."""
    p0 = float(pose.get("pan") or 0.0)
    t0 = float(pose.get("tilt") or 0.0)
    ov = min(max(float(overlap), 0.1), 0.6)
    n = max(float(tiles), 1.0) - 1.0
    shrink = 1.0 - 1e-6                                   # (tiles - 1) steps exactly, never one more after rounding
    hp = n * (1 - ov) * m.hfov(zoom) / 2.0 / max(abs(m.pan_deg_per_unit), 1e-9) * shrink
    ht = n * (1 - ov) * m.vfov(zoom) / 2.0 / max(abs(m.tilt_deg_per_unit), 1e-9) * shrink
    (pa, pb), (ta, tb) = usable_range(m, "pan"), usable_range(m, "tilt")
    return ((max(pa, p0 - hp), min(pb, p0 + hp)), (max(ta, t0 - ht), min(tb, t0 + ht)))


def known_profile(name: str, serial: str) -> str | None:
    low = f"{name} {serial}".lower()
    if "ptzsim" in low or "ptz simulator" in low or "hd camera" in low or "2e7e" in low or "valuehd" in low:
        return "valuehd"
    return None


def default_model(serial: str, ranges: dict[str, Any], width: int, height: int, name: str = "") -> PtzModel:
    prof = KNOWN.get(known_profile(name, serial) or "", None)
    hfov0 = prof["hfov0"] if prof else 60.0
    z = ranges.get("zoom")
    f0 = focal_from_hfov(width, hfov0)
    pts: list[ZoomPoint] = []
    if z:
        zmax = prof["zoom_max"] if prof else float(z["max"])
        mag_max = prof["mag_max"] if prof else 10.0
        k = math.log(mag_max) / max(zmax - float(z["min"]), 1.0)
        for zz in np.linspace(float(z["min"]), float(z["max"]), 5):
            pts.append(ZoomPoint(float(zz), f0 * math.exp(k * (zz - float(z["min"])))))
    else:
        pts.append(ZoomPoint(0.0, f0))
    m = PtzModel(serial=serial, width=int(width), height=int(height), ranges=dict(ranges), points=pts,
                 source="known camera type (not calibrated)" if prof else "generic lens (not calibrated)")
    if prof:
        m.backlash_focus = prof["backlash_focus"]
        m.settle = dict(prof["settle"])
        m.usable = {k: list(v) for k, v in (prof.get("usable") or {}).items()}
    low = f"{name} {serial}".lower()
    if prof and "ptzsim" not in low and "simulator" not in low and prof.get("motion"):
        m.motion = {**prof["motion"], "source": "known camera type (not measured)"}
    m.notes.append("Not calibrated yet: field of view and aim are estimates. Run Calibrate (about 1-2 minutes).")
    return m


# ------------------------------------------------------------------------------------------------ calibration
CROP = 0.6      # steps are measured on the central part of the picture (edges of a wide lens move faster)


def _crop(img: np.ndarray, crop: float = CROP) -> np.ndarray:
    h, w = img.shape[:2]
    cw, ch = int(w * crop), int(h * crop)
    x0, y0 = (w - cw) // 2, (h - ch) // 2
    return img[y0:y0 + ch, x0:x0 + cw]


def crop_for(hfov_deg: float) -> float:
    """Wide lens: measure on the central part (its edges move faster); narrow lens: the whole picture (big steps)."""
    return CROP if hfov_deg > 20.0 else 0.95


PATCH = 0.3     # second stage: a small central patch, followed into the second picture


def measure(a: np.ndarray, b: np.ndarray, crop: float = CROP) -> tuple[float, float, float]:
    """Picture shift of the central content between two frames: coarse on the central part, then refined on a small
    centre patch of a and the same-size patch of b at the coarse position (nearly uniform motion there)."""
    dx, dy, resp = phase_shift(_crop(a, crop), _crop(b, crop))
    if crop <= PATCH:
        return dx, dy, resp
    h, w = a.shape[:2]
    pw, ph = max(48, int(w * PATCH)), max(48, int(h * PATCH))
    x0, y0 = (w - pw) // 2, (h - ph) // 2
    ix, iy = int(round(dx)), int(round(dy))
    if not (0 <= x0 + ix and x0 + ix + pw <= w and 0 <= y0 + iy and y0 + iy + ph <= h):
        return dx, dy, resp
    rx, ry, r2 = phase_shift(a[y0:y0 + ph, x0:x0 + pw], b[y0 + iy:y0 + iy + ph, x0 + ix:x0 + ix + pw])
    if r2 < MIN_RESPONSE or abs(rx) > 3 or abs(ry) > 3:
        return dx, dy, resp
    return ix + rx, iy + ry, min(resp, r2)


def _predicted_shift(va: View, vb: View, crop: float = CROP) -> tuple[float, float]:
    """Mean displacement (window-weighted, like the correlation) of the central part's content from va to vb."""
    w, h = va.width, va.height
    cw, ch = int(w * crop), int(h * crop)
    x0, y0 = (w - cw) // 2, (h - ch) // 2
    xs = x0 + np.linspace(0, cw - 1, 15)
    ys = y0 + np.linspace(0, ch - 1, 11)
    gx, gy = np.meshgrid(xs, ys)
    wx = 0.5 - 0.5 * np.cos(2 * np.pi * (gx - x0) / max(cw - 1, 1))
    wy = 0.5 - 0.5 * np.cos(2 * np.pi * (gy - y0) / max(ch - 1, 1))
    wt = wx * wy + 1e-9
    az, el = va.to_angles(gx, gy)
    bx, by, front = vb.to_pixels(az, el)
    wt = wt * front
    return float(np.sum((bx - gx) * wt) / np.sum(wt)), float(np.sum((by - gy) * wt) / np.sum(wt))


REFINE_DONE_PX = 0.01       # warp-refined focal fit: residual shift that counts as aligned ...
REFINE_ACCEPT_PX = 0.05     # ... and the most a refined fit may leave (else the mean-shift fit stays)


def _warp_residual(a: np.ndarray, b: np.ndarray, f: float, axis: str, pose: tuple[float, float], step: float,
                   model: PtzModel, crop: float) -> float | None:
    """Shift (px, along the step axis) that is left between the central part of a and picture b warped into a's view
    through the exact pinhole rotation of the step with focal length f; 0 when f is right. None: no usable match."""
    h, w = a.shape[:2]
    p0, t0 = pose
    pdu, tdu = model.pan_deg_per_unit, model.tilt_deg_per_unit
    va = View(w, h, f, p0 * pdu, t0 * tdu)
    if axis == "pan":
        vb = View(w, h, f, (p0 + step) * pdu, t0 * tdu)
    else:
        vb = View(w, h, f, p0 * pdu, (t0 + step) * tdu)
    cw, ch = int(w * crop), int(h * crop)
    x0, y0 = (w - cw) // 2, (h - ch) // 2

    def fn(xs: np.ndarray, ys: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        bx, by, front = vb.to_pixels(*va.to_angles(xs, ys))
        return np.where(front, bx, -1e6), np.where(front, by, -1e6)

    mx, my = smooth_maps(fn, x0, y0, cw, ch, 8)
    inside = (mx >= 0) & (mx <= w - 1) & (my >= 0) & (my <= h - 1)
    ys, xs = np.nonzero(inside)
    if len(xs) < 32 * 32:
        return None
    sx0, sx1, sy0, sy1 = int(xs.min()), int(xs.max()) + 1, int(ys.min()), int(ys.max()) + 1
    if sx1 - sx0 < 32 or sy1 - sy0 < 32 or inside[sy0:sy1, sx0:sx1].mean() < 0.9:
        return None
    wb = cv2.remap(b, mx[sy0:sy1, sx0:sx1], my[sy0:sy1, sx0:sx1], cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    pa = a[y0 + sy0:y0 + sy1, x0 + sx0:x0 + sx1]
    dx, dy, resp = phase_shift(pa, wb)
    if resp < MIN_RESPONSE:
        return None
    return dx if axis == "pan" else dy


def _refine_f(a: np.ndarray, b: np.ndarray, f0: float, axis: str, pose: tuple[float, float], step: float,
              model: PtzModel, crop: float = CROP) -> float:
    """Focal length that makes picture b, warped into a's view through the exact pinhole rotation of the step, land
    on a (lane FLAKY, 2026-11-25).

    _fit_f matches the window-weighted MEAN displacement of the central part, but phase correlation follows where the
    picture's detail is, and across a wide-angle patch the displacement of a step varies by several per cent: on the
    simulator the fit was off by -1.4 % .. +3.3 % depending on the pose (+0.4 % at its home pose; truth known). A
    panorama only corrects tile positions, not scale, so 0.4 % put tiles 2-3.6 px off. After warping, the remaining
    displacement is the same everywhere, so where the detail is no longer matters (RMS error 0.04 % on the same
    poses). Secant iteration from f0 until the residual is below REFINE_DONE_PX (the match's own noise is ~0.005 px);
    f0 is kept when the pictures do not match or no step got the residual below REFINE_ACCEPT_PX."""
    if not (f0 > 0 and math.isfinite(f0)):
        return f0
    f_prev, r_prev = f0, _warp_residual(a, b, f0, axis, pose, step, model, crop)
    if r_prev is None:
        return f0
    best = (abs(r_prev), f0)
    f_cur = f0 * 1.005
    for _ in range(8):
        r_cur = _warp_residual(a, b, f_cur, axis, pose, step, model, crop)
        if r_cur is None:
            break
        best = min(best, (abs(r_cur), f_cur))
        if abs(r_cur) < REFINE_DONE_PX or abs(r_cur - r_prev) < 1e-9:
            break
        f_next = f_cur - r_cur * (f_cur - f_prev) / (r_cur - r_prev)
        if not (0.9 * f0 <= f_next <= 1.1 * f0):
            return f0                       # far from the mean-shift fit: not a fit of this match
        f_prev, r_prev, f_cur = f_cur, r_cur, f_next
    return best[1] if best[0] < REFINE_ACCEPT_PX else f0


def _fit_f(meas: float, f0: float, axis: str, pose: tuple[float, float], step: float, model: PtzModel,
           w: int, h: int, crop: float = CROP) -> float:
    """Focal length that makes the exact pinhole prediction of a step match the measured picture shift (px)."""
    f = f0
    p0, t0 = pose
    for _ in range(8):
        a = View(w, h, f, p0 * model.pan_deg_per_unit, t0 * model.tilt_deg_per_unit)
        if axis == "pan":
            b = View(w, h, f, (p0 + step) * model.pan_deg_per_unit, t0 * model.tilt_deg_per_unit)
            pred = _predicted_shift(a, b, min(crop, PATCH))[0]
        else:
            b = View(w, h, f, p0 * model.pan_deg_per_unit, (t0 + step) * model.tilt_deg_per_unit)
            pred = _predicted_shift(a, b, min(crop, PATCH))[1]
        if abs(pred) < 1e-9:
            break
        f *= abs(meas) / abs(pred)
    return f


# ------------------------------------------------------------------------------------------------ motion timing
MOVE_PROBE_S = 8.0


def _quiet(ptz: FeaturePtz, max_s: float = 6.0) -> tuple[np.ndarray, float]:
    """Wait (bounded) until two consecutive frames agree; returns the last thumbnail and the frame-to-frame change."""
    wall = getattr(ptz, "wall_time", time.time)       # the clock the frame timestamps use (a test may inject one)
    t_end = wall() + max_s
    prev = thumbnail(ptz.grab().image)
    while True:
        th = thumbnail(ptz.grab().image)
        c = change(th, prev)
        prev = th
        if c < STILL_LEVEL or wall() > t_end:
            return th, c


def time_move(ptz: FeaturePtz, *, timeout_s: float = MOVE_PROBE_S, **target_kw: Any) -> dict[str, Any]:
    """Time one move from the pictures: when the picture starts to change after the command (delay), when it is still
    again, and when the read-back first reports the target. A read-back on target before the picture has moved (or
    long before it is still) is an echo of the command, not the motor position."""
    ref, noise = _quiet(ptz)
    thr = max(2.5, 4.0 * noise + 0.5)                 # change against the reference that means "the picture moved"
    still_level = max(STILL_LEVEL, 2.0 * noise + 0.3)
    wall = getattr(ptz, "wall_time", time.time)       # frame_taken() is on this clock too
    t_cmd = wall()
    target = ptz.command(**target_kw)
    pose_at = start_at = still_at = None
    prev: np.ndarray | None = None
    still = reads = frames = 0
    last_quiet = 0.0              # taken time of the last frame after the command that still showed the old view
    while wall() - t_cmd < timeout_s:
        if pose_at is None and reads < 30:          # the read-back first: it must not wait behind a frame
            reads += 1
            p = ptz.pose()
            axes = [a for a in ("pan", "tilt") if a in target]
            if axes and all(p.get(a) is not None and abs(float(p[a]) - float(target[a])) <= ECHO_TOL for a in axes):
                pose_at = wall() - t_cmd
        fr = ptz.grab()
        frames += 1
        taken = ptz.frame_taken(fr) - t_cmd
        th = thumbnail(fr.image)
        if start_at is None:
            if change(th, ref) > thr:
                start_at = max(0.0, taken)
            elif taken > 0:
                last_quiet = taken
        elif prev is not None:
            still = still + 1 if change(th, prev) < still_level else 0
            if still >= STILL_FRAMES:
                still_at = taken
                break
        prev = th
    if pose_at is None or start_at is None:
        readback = None
    elif pose_at < start_at or pose_at < (still_at if still_at is not None else timeout_s) - 0.3:
        readback = "echo"
    else:
        readback = "live"
    # delay_window_s: how precisely the start is known (start minus the last frame that still showed the old view). A
    # command or read-back that blocked for seconds (a DirectShow call stalled 4 s on the live HD Camera, lane LIVE1)
    # leaves no frame between the command and the moved picture: the delay is then only an upper bound.
    return {"target": target, "delay_s": None if start_at is None else round(start_at, 3),
            "delay_window_s": None if start_at is None else round(start_at - last_quiet, 3),
            "still_s": None if still_at is None else round(still_at, 3),
            "readback_on_target_s": None if pose_at is None else round(pose_at, 3), "readback": readback,
            "noise": round(noise, 3), "frames": frames}


def weak_axes_disagree(r_pan: float, r_tilt: float, f_pan: float, f_tilt_scaled: float) -> bool:
    """Both picture matches weak (< STRONG_RESPONSE) and the pan and tilt fits disagree by more than WEAK_AGREE: the
    level's scale is not known. Live HD Camera 2026-11-25 (lane LIVE1), zoom 12288 on the dark part: pan 0.109 gave
    12323 px, tilt 0.073 gave 10702 px; the pan value was taken (+17 % against the 10480 px measured three times before)
    and the 'best' deep inspect placed its 19 tiles from it: 4 of 52 pairs registered, a doubled date sticker."""
    if max(r_pan, r_tilt) >= STRONG_RESPONSE or min(r_pan, r_tilt) < MIN_RESPONSE:
        return False
    lo = max(min(f_pan, f_tilt_scaled), 1e-9)
    return abs(f_pan - f_tilt_scaled) / lo > WEAK_AGREE


DELAY_WINDOW_S = 0.5          # a start time known only within more than this is an upper bound, not a measurement


def _resolved_delays(moves: list[dict[str, Any]]) -> list[float]:
    """The command-to-motion delays that were really measured: starts seen right after a frame that still showed the
    old view (see time_move), without outliers (> 2.5x the median + 0.2 s) when there are three or more. Every later move
    of the camera waits the largest of them, so one stalled call must not set it (live HD Camera: 0.43-0.56 s and one
    4.05 s after a 4 s stall gave a 4.1 s wait on every move and aimed shot)."""
    seen = [m for m in moves if m.get("delay_s") is not None]
    good = [float(m["delay_s"]) for m in seen
            if m.get("delay_window_s") is None or float(m["delay_window_s"]) <= DELAY_WINDOW_S]
    if not good:                     # nothing resolved: the smallest upper bound is the best we know
        return [min(float(m["delay_s"]) for m in seen)] if seen else []
    if len(good) >= 3:
        med = float(np.median(good))
        good = [d for d in good if d <= 2.5 * med + 0.2] or good
    return good


def probe_motion(ptz: FeaturePtz, pan: float, tilt: float, step_pan: float, step_tilt: float,
                 say: Callable[[str], None] = lambda s: None) -> dict[str, Any]:
    """Measure the command-to-motion delay, the settle time and the read-back kind with a few small moves around
    (pan, tilt); leaves the camera at (pan, tilt) and the result applied to ptz."""
    moves = [{"pan": pan + step_pan}, {"pan": pan}, {"tilt": tilt + step_tilt}, {"tilt": tilt}]
    # a split link holds back frames taken before its settle time: off while timing, or the probe measures the link
    split_settle = getattr(ptz.backend, "settle_s", None)
    saved_delay = ptz.delay_s
    if split_settle is not None:
        ptz.backend.settle_s = 0.0
    ptz.delay_s = 0.0
    try:
        out = [time_move(ptz, **m) for m in moves]
    finally:
        if split_settle is not None:
            ptz.backend.settle_s = split_settle
        ptz.delay_s = saved_delay
    delays = _resolved_delays(out)
    stills = [m["still_s"] for m in out if m["still_s"] is not None]
    kinds = [m["readback"] for m in out if m["readback"]]
    res: dict[str, Any] = {"moves": out}
    if kinds:
        res["readback"] = "echo" if kinds.count("echo") > kinds.count("live") else "live"
    if delays:
        res["delay_s"] = round(max(delays) + 0.05, 3)        # the slowest start seen, plus one frame of margin
        res["delay_median_s"] = round(float(np.median(delays)), 3)
    if stills:
        res["settle_s"] = round(float(np.median(stills)), 3)
        res["settle_max_s"] = round(max(stills), 3)
    res["measured"] = _now()
    ptz.set_motion(res)
    if split_settle is not None and res.get("delay_s") is not None:
        ptz.backend.settle_s = float(res["delay_s"])
    say(f"motion: read-back {res.get('readback') or 'unknown'}, picture moves {res.get('delay_median_s', '-')} s after "
        f"a command (wait {res.get('delay_s', '-')} s), still after {res.get('settle_s', '-')} s")
    return res


# ------------------------------------------------------------------------------------------------ calibration
def calibrate(ptz: FeaturePtz, prior: PtzModel, *, levels: int = 5, base: tuple[float, float] | None = None,
              progress: Callable[[float, str], None] | None = None, log: Callable[[str], None] | None = None,
              check: Callable[[], None] | None = None, user: str = "", timeout_s: float = 15.0) -> PtzModel:
    """Measure the extents model of a PTZ camera (see the module text). Leaves the camera where it started.

    2026-11-25 (lane PTZ2, from the real HD Camera): first times a few small moves (command-to-motion delay, settle
    time, live or echo read-back) so every later move settles on the picture; fits the tilt scale separately from the
    pan scale (a tilt unit need not be a pan unit: the aspect of the two fitted focal lengths); a zoom level whose
    picture match is weak (too dark, too plain, too blurred) is left out instead of being extrapolated from noise, and
    the model records the longest zoom it really measured (proven_zoom), so "finest" can say it is unproven."""
    say = log or (lambda s: None)
    prog = progress or (lambda f, t: None)
    chk = check or (lambda: None)
    t_start = time.perf_counter()
    rng = ptz.ranges(refresh=True)
    if not rng.get("pan") or not rng.get("tilt"):
        raise PtzError("Calibration needs a camera that can pan and tilt.")
    start = ptz.pose()
    af = bool((rng.get("focus") or {}).get("auto_capable"))
    if af:
        ptz.command(autofocus=True)
    first = ptz.grab()
    h, w = first.image.shape[:2]
    model = prior.scaled_to(w, h)
    model = PtzModel.from_dict({**model.to_dict(), "ranges": dict(rng)})
    zr = rng.get("zoom")
    zooms: list[float | None] = ([float(round(z / (zr["step"] or 1)) * (zr["step"] or 1))
                                  for z in np.linspace(zr["min"], zr["max"], max(2, int(levels)))] if zr else [None])
    pr, tr = rng["pan"], rng["tilt"]
    widest = zooms[0]
    step_w = max(pr["step"], round(STEP_FRACTION * w / max(model.ppd(widest), 1e-6) / pr["step"]) * pr["step"])
    p0, t0 = base if base else (start["pan"], start["tilt"])
    p0 = min(max(p0, pr["min"] + 2.5 * step_w), pr["max"] - 2.5 * step_w)
    t0 = min(max(t0, tr["min"] + 2.5 * step_w), tr["max"] - 2.5 * step_w)
    p0, t0 = ptz.clamp("pan", p0), ptz.clamp("tilt", t0)
    samples: list[tuple[float, float, float]] = []
    last = {"pan": start["pan"], "tilt": start["tilt"], "zoom": start.get("zoom") or 0.0}
    unsettled = 0

    zoom_now: list[float | None] = [None]       # the level's zoom: sent with every move (a camera whose owner
    settled_ok: list[bool] = [True]              # re-applied its own view meanwhile is put back, and checked)

    def mv(**kw: Any) -> np.ndarray:
        nonlocal unsettled
        chk()
        if kw.get("zoom") is not None:
            zoom_now[0] = kw["zoom"]
        elif zoom_now[0] is not None:
            kw["zoom"] = zoom_now[0]
        res = ptz.move(**kw, timeout_s=timeout_s)
        settled_ok[0] = settled_ok[0] and res.settled
        d_deg = math.hypot(kw.get("pan", last["pan"]) - last["pan"], kw.get("tilt", last["tilt"]) - last["tilt"])
        d_zoom = abs((kw.get("zoom") if kw.get("zoom") is not None else last["zoom"]) - last["zoom"])
        for k in ("pan", "tilt", "zoom"):
            if kw.get(k) is not None:
                last[k] = kw[k]
        if res.settled:
            samples.append((d_deg, d_zoom, res.settle_ms))
        else:
            unsettled += 1
            say(f"move {kw} did not settle within {timeout_s:.0f} s")
        frame, _ = ptz.stable_frame(4)
        return frame.image

    # 1. how this head moves: delay before the picture moves, settle time, live or echo read-back
    prog(0.0, "Timing the camera's moves")
    zkw0 = {"zoom": widest} if widest is not None else {}
    mv(pan=p0, tilt=t0, **zkw0)
    s_probe = max(pr["step"], min(step_w, round(0.08 * w / max(model.ppd(widest), 1e-6))))
    try:
        motion = probe_motion(ptz, p0, t0, s_probe, s_probe, say)
    except PtzError:
        raise
    except Exception as exc:  # noqa: BLE001 - timing is an improvement, not a requirement
        say(f"could not time the camera's moves: {exc}")
        motion = {}

    levels_out: list[dict[str, Any]] = []
    signs = {"pan": 0, "tilt": 0}
    ratio_fix = 1.0
    prev: tuple[np.ndarray, float, float, float] | None = None      # (A image, f, bore_pan, bore_tilt)
    bl_pan: list[tuple[float, float]] = []          # (backlash in degrees, px per degree)
    bl_tilt: list[tuple[float, float]] = []
    aspects: list[float] = []
    points: list[ZoomPoint] = []
    skipped: list[dict[str, Any]] = []
    n_total = len(zooms) + 1
    for li, z in enumerate(zooms):
        chk()
        prog((li + 0.3) / n_total, f"Measuring zoom {z if z is not None else '-'} ({li + 1} of {len(zooms)})")
        f_est = model.f(z) * ratio_fix
        ppu = f_est * RAD * abs(model.pan_deg_per_unit)
        s = max(pr["step"], round(STEP_FRACTION * w / ppu / pr["step"]) * pr["step"])
        st = max(tr["step"], round(STEP_FRACTION * h / ppu / tr["step"]) * tr["step"])
        s, st = min(s, step_w), min(st, step_w)
        zkw = {"zoom": z} if z is not None else {}
        mv(pan=p0 - s, tilt=t0 - st, **zkw)
        if af:
            ptz.autofocus_frame()
        a = mv(pan=p0, tilt=t0)
        b = mv(pan=p0 + s)
        mv(pan=p0 - s)
        d = mv(pan=p0, tilt=t0 + st)
        e = mv(tilt=t0)
        mv(pan=p0 + s)
        fimg = mv(pan=p0)
        cr = crop_for(hfov_from_focal(w, f_est))
        bx, by, rb = measure(a, b, cr)
        dx, dy, rd = measure(a, d, cr)
        _ex, ey, re_ = measure(a, e, cr)
        fx, _fy, rf = measure(e, fimg, cr)
        brightness = float(np.mean(a))
        lvl: dict[str, Any] = {"zoom": z, "step": [s, st], "shift_pan_px": [round(bx, 2), round(by, 2)],
                               "shift_tilt_px": [round(dx, 2), round(dy, 2)], "responses": [round(rb, 3), round(rd, 3)],
                               "brightness": round(brightness, 1)}
        pan_ok, tilt_ok = rb >= MIN_RESPONSE, rd >= MIN_RESPONSE
        if max(rb, rd) < LEVEL_RESPONSE:            # a dark or plain picture can match noise a little: not a level
            pan_ok = tilt_ok = False
        if not pan_ok and not tilt_ok:
            why = "too dark" if brightness < DARK_LEVEL else "picture match too weak"
            say(f"zoom {z}: {why} (responses {rb:.3f}, {rd:.3f}); left out - the scale here is not measured")
            lvl["skipped"] = why
            skipped.append({"zoom": z, "why": why, "responses": [round(rb, 3), round(rd, 3)]})
            levels_out.append(lvl)
            continue
        if signs["pan"] == 0:
            signs["pan"] = (-1 if bx > 0 else 1) if pan_ok else 1
            signs["tilt"] = (1 if dy > 0 else -1) if tilt_ok else 1
            model.pan_deg_per_unit = abs(model.pan_deg_per_unit) * signs["pan"]
            model.tilt_deg_per_unit = abs(model.tilt_deg_per_unit) * signs["tilt"]
        f_pan = _fit_f(bx, f_est, "pan", (p0, t0), s, model, w, h, cr)
        f_tilt = _fit_f(dy, f_est, "tilt", (p0, t0), st, model, w, h, cr)
        if pan_ok:
            f_pan = _refine_f(a, b, f_pan, "pan", (p0, t0), s, model, cr)
        if tilt_ok:
            f_tilt = _refine_f(a, d, f_tilt, "tilt", (p0, t0), st, model, cr)
        if pan_ok and tilt_ok and min(rb, rd) >= STRONG_RESPONSE:
            aspects.append(f_tilt / max(f_pan, 1e-9))
        k_now = float(np.median(aspects)) if aspects else 1.0
        if pan_ok and tilt_ok and aspects and weak_axes_disagree(rb, rd, f_pan, f_tilt / k_now):
            why = (f"weak match: pan and tilt give scales {f_pan:.0f} and {f_tilt / k_now:.0f} px "
                   f"(responses {rb:.3f}, {rd:.3f})")
            say(f"zoom {z}: {why}; left out - the scale here is not measured")
            lvl["skipped"] = why
            skipped.append({"zoom": z, "why": why, "responses": [round(rb, 3), round(rd, 3)]})
            levels_out.append(lvl)
            continue
        # both axes measure the same lens: pan (the wider, more precise step) unless its pictures matched much worse
        # than the tilt ones (the real HD Camera at zoom 12288: pan 0.157 against tilt 0.816, and the pan fit was
        # 10 % off); the tilt fit counts through the tilt scale measured at the levels where both matched well
        if pan_ok and (not tilt_ok or not aspects or rb >= STRONG_RESPONSE or rb >= PAN_PREFERRED * rd):
            f_z, f_from = f_pan, "pan"
        else:
            f_z, f_from = f_tilt / k_now, "tilt"
        lvl["f_from"] = f_from
        # the lens curve can be off, but not by a factor: a step ratio far from the prior's is a bad match
        expect = (model.f(z) / max(model.f(points[-1].zoom), 1e-9)) if points and z is not None else None
        ratio = (f_z / points[-1].f_px) if points else None
        if expect and ratio and not (expect / RATIO_SLACK <= ratio <= expect * RATIO_SLACK):
            say(f"zoom {z}: measured scale {f_z:.0f} px is {ratio:.2f}x the previous level (lens curve: "
                f"{expect:.2f}x) - a bad match, left out")
            lvl["skipped"] = f"scale step {ratio:.2f}x against {expect:.2f}x expected (bad match)"
            skipped.append({"zoom": z, "why": lvl["skipped"], "responses": [round(rb, 3), round(rd, 3)]})
            levels_out.append(lvl)
            continue
        if points and z is not None and z > points[-1].zoom and f_z < points[-1].f_px * 1.02:
            say(f"zoom {z}: measured scale {f_z:.0f} px is not above the previous level's - left out")
            lvl["skipped"] = "scale not above the previous zoom (bad match)"
            skipped.append({"zoom": z, "why": lvl["skipped"], "responses": [round(rb, 3), round(rd, 3)]})
            levels_out.append(lvl)
            continue
        ratio_fix = f_z / max(model.f(z), 1e-9)
        ppu_z = f_z * RAD
        if re_ >= MIN_RESPONSE:
            bl_tilt.append((abs(ey) / ppu_z, ppu_z))
        if rf >= MIN_RESPONSE:
            bl_pan.append((abs(fx) / ppu_z, ppu_z))
        bore_p = bore_t = 0.0
        chain: dict[str, Any] = {}
        if prev is not None:
            a_prev, f_prev, bp_prev, bt_prev = prev
            r = f_z / f_prev
            sw, sh = max(16, int(round(w / r))), max(16, int(round(h / r)))
            small = cv2.resize(a, (sw, sh), interpolation=cv2.INTER_AREA)
            x0, y0 = (w - sw) // 2, (h - sh) // 2
            crop = a_prev[y0:y0 + sh, x0:x0 + sw]
            ox, oy, ro = phase_shift(crop, small)
            px = (x0 + (sw - 1) / 2.0) - ox
            py = (y0 + (sh - 1) / 2.0) - oy
            vprev = View(w, h, f_prev, 0.0, 0.0)
            daz, del_ = vprev.to_angles(px, py)
            caz, cel = vprev.to_angles(vprev.cx, vprev.cy)
            if ro >= MIN_RESPONSE:
                bore_p, bore_t = bp_prev + float(daz - caz), bt_prev + float(del_ - cel)
            else:
                bore_p, bore_t = bp_prev, bt_prev
                say(f"zoom {z}: zoom-chain match too weak ({ro:.3f}); boresight kept")
            chain = {"ratio": round(r, 4), "offset_px": [round(ox, 2), round(oy, 2)], "response": round(ro, 3)}
        points.append(ZoomPoint(float(z if z is not None else 0.0), f_z, bore_p, bore_t))
        prev = (a, f_z, bore_p, bore_t)
        lvl.update({"f_pan": round(f_pan, 2), "f_tilt": round(f_tilt, 2), "f": round(f_z, 2),
                    "hfov": round(hfov_from_focal(w, f_z), 3), "aspect_check": round(f_tilt / max(f_pan, 1e-9), 4),
                    "backlash_px": {"pan": round(fx, 2), "tilt": round(ey, 2)}, "zoom_chain": chain})
        levels_out.append(lvl)
        say(f"zoom {z}: hfov {hfov_from_focal(w, f_z):.2f} deg, {ppu_z:.2f} px/deg")
    if not points:
        raise PtzError("No zoom level gave a usable picture match: point the camera at a lit, textured area "
                       "(not a plain wall) and calibrate again.")
    model.points = points
    # the tilt scale: f_tilt was fitted with the old tilt unit, so a tilt unit is (f_tilt / f_pan) old units
    tilt_scale = float(np.median(aspects)) if aspects else 1.0
    if aspects and abs(tilt_scale - 1.0) > 0.01:
        model.tilt_deg_per_unit = model.tilt_deg_per_unit * tilt_scale
        say(f"tilt scale: {abs(model.tilt_deg_per_unit):.4f} deg per tilt unit (pan {abs(model.pan_deg_per_unit):.4f})")

    def pick(vals: list[tuple[float, float]], dpu: float) -> float:
        if not vals:
            return 0.0
        vals = sorted(vals, key=lambda v: v[1])[len(vals) // 2:]       # the most zoomed-in half: most px per unit
        return float(np.median([v[0] for v in vals])) / max(abs(dpu), 1e-9)

    model.backlash_pan, model.backlash_tilt = pick(bl_pan, model.pan_deg_per_unit), pick(bl_tilt, model.tilt_deg_per_unit)
    model.proven_zoom = max(p.zoom for p in points) if zr else None
    # validation at an intermediate zoom the table did not measure (pan and tilt)
    validation: dict[str, Any] = {}
    good_z = [p.zoom for p in sorted(points, key=lambda p: p.zoom)]
    if zr and len(good_z) >= 2:
        prog(len(zooms) / n_total, "Checking the model at an intermediate zoom")
        zv = float(round((good_z[0] + good_z[1]) / 2.0))
        ppu_v = model.ppd(zv)
        sv = max(pr["step"], round(STEP_FRACTION * w / (ppu_v * abs(model.pan_deg_per_unit)) / pr["step"]) * pr["step"])
        svt = max(tr["step"], round(STEP_FRACTION * h / (ppu_v * abs(model.tilt_deg_per_unit)) / tr["step"]) * tr["step"])
        for _attempt in range(2):          # a check pose the camera did not reach is taken again, once
            settled_ok[0] = True
            mv(pan=p0 - sv, tilt=t0 - svt, zoom=zv)
            if af:
                ptz.autofocus_frame()
            a = mv(pan=p0, tilt=t0)
            b = mv(pan=p0 + sv)
            d = mv(pan=p0, tilt=t0 + svt)
            if settled_ok[0]:
                break
            say("the check moves did not all settle: checking again")
        cr = crop_for(model.hfov(zv))
        bx, _, rb = measure(a, b, cr)
        _, dy, rd = measure(a, d, cr)
        f_meas = _fit_f(bx, model.f(zv), "pan", (p0, t0), sv, model, w, h, cr)
        f_meas_t = _fit_f(dy, model.f(zv), "tilt", (p0, t0), svt, model, w, h, cr)
        if rb >= MIN_RESPONSE:
            f_meas = _refine_f(a, b, f_meas, "pan", (p0, t0), sv, model, cr)
        if rd >= MIN_RESPONSE:
            f_meas_t = _refine_f(a, d, f_meas_t, "tilt", (p0, t0), svt, model, cr)
        err = (model.f(zv) - f_meas) / f_meas * 100.0
        err_t = (model.f(zv) - f_meas_t) / f_meas_t * 100.0
        validation = {"zoom": zv, "predicted_px_per_deg": round(model.ppd(zv), 3),
                      "measured_px_per_deg": round(f_meas * RAD, 3), "error_pct": round(err, 2),
                      "tilt_measured_px_per_deg": round(f_meas_t * RAD, 3), "tilt_error_pct": round(err_t, 2),
                      "response": round(rb, 3), "tilt_response": round(rd, 3),
                      "ok": abs(err) < 3.0 and rb >= MIN_RESPONSE and (rd < MIN_RESPONSE or abs(err_t) < 3.0)}
        if not settled_ok[0]:
            # pictures of a camera that had not arrived say nothing about the model: not a failed check
            validation.update({"ok": None, "not_measured": "the camera did not settle at the check pose twice"})
    # settle-time model
    if len(samples) >= 3:
        arr = np.array(samples)
        a_ = np.column_stack([np.ones(len(arr)), arr[:, 0], arr[:, 1]])
        coef = np.linalg.lstsq(a_, arr[:, 2], rcond=None)[0]
        model.settle = {"base_ms": float(max(coef[0], 50.0)), "per_deg_ms": float(max(coef[1], 0.0)),
                        "per_zoom_ms": float(max(coef[2], 0.0)), "samples": float(len(arr)),
                        "max_ms": float(arr[:, 2].max())}
    prog(0.97, "Returning to the start position")
    back = {"pan": start["pan"], "tilt": start["tilt"]}
    if zr and start.get("zoom") is not None:
        back["zoom"] = start["zoom"]
    try:
        ptz.move(**back, timeout_s=timeout_s)
    except Exception as exc:  # noqa: BLE001 - the model is still good
        say(f"could not return to the start position: {exc}")
    model.motion = {k: v for k, v in motion.items() if k != "moves"}
    model.motion["moves"] = [{k: m.get(k) for k in ("delay_s", "delay_window_s", "still_s", "readback_on_target_s",
                                                    "readback")}
                             for m in motion.get("moves", [])]
    model.validation = validation
    model.calibration = {"levels": levels_out, "base": [p0, t0], "unsettled_moves": unsettled,
                         "seconds": round(time.perf_counter() - t_start, 1), "moves": len(samples) + unsettled,
                         "skipped": skipped, "tilt_scale": round(tilt_scale, 4), "aspects": [round(x, 4) for x in aspects],
                         "move_stats": dict(getattr(ptz, "stats", {}) or {})}
    model.calibrated = _now()
    model.user = user
    model.source = "calibration"
    model.notes = [n for n in model.notes if not n.startswith(("Not calibrated", "Validation", "The longest zoom"))]
    _zlo, zhi = model.zrange()
    if zr and model.proven_zoom is not None and model.proven_zoom < zhi - (zr.get("step") or 1):
        model.notes.append(f"The longest zoom could not be measured (zoom {zhi:g}: {skipped[-1]['why'] if skipped else 'not measured'}): "
                           f"the scale beyond zoom {model.proven_zoom:g} is an estimate, so 'finest' detail is unproven.")
    if validation and validation.get("ok") is False:
        model.notes.append("Validation was outside 3 %: check that the camera looked at a textured, still scene.")
    return model
