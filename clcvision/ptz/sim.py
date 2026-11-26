"""PTZ simulator camera (driver id "ptzsim", development and tests only; 2026-11-25, lane PTZ).

A pan/tilt/zoom camera looking at a large procedural workshop scene: a table with an arch-liner-like black part (clips,
holes, scratches, a white date label with a 2-D code), a painted bracket with slots and a barcode, a ruler, posters on
the back wall and a plain room outside. It renders what the camera would see with a pinhole model:

- pointing: pan/tilt in degrees (DirectShow-style controls Pan -170..170, Tilt -90..90, step 1), driven by motors with a
  start latency, limited speed, a small landing wobble and backlash (the image lags the motor by half the backlash in the
  direction of the last move);
- zoom 0..16384: magnification exp(k * zoom), 1x .. 7.7x (the ValueHD measured 2.1x at 6000 and 3.5x at 10000),
  horizontal field of view 62 deg at zoom 0 (30.9 px/deg on a 1920 px sensor, as measured on 2026-11-21); the optical
  axis drifts slightly with zoom (boresight), as real zoom lenses do; (62 deg = 1920 / 30.9 is the small-angle
  figure; the pinhole field of view for f = 1770 px is 57 deg);
- focus 0..16383 with backlash: sharp at a zoom-dependent value; autofocus converges to it after the zoom stops;
  blur grows with the distance from it; motion blur while moving; sensor noise.

Read-back is the LIVE motor position (like the ValueHD), so a position is confirmed only once the picture is still.
The camera state lives in the driver, so a re-opened handle finds the camera where it was left. Frames carry
meta["ptz"] = {pan, tilt, zoom, focus} (what the camera reports) so captures know their pose. Like the synthetic camera
it has WEAK identity, production_allowed False and NON_PRODUCTION frames; the registry builds it only on development
instances with CLCV_PTZ_SIM=1 (and CLCV_DEV_CAMERAS=1).

time_scale > 1 runs the camera's clock faster than real time (tests): motion, settling and frame intervals shrink.

clock= / sleep= / wall= (tests, lane FLAKY 2026-11-25): the camera's time base. By default the camera runs on
time.monotonic() x time_scale and stamps frames with time.time(), so a CPU stall on a busy PC moves the camera on and
changes which frames a controller sees. A test passes one virtual clock instead: clock() = simulated seconds,
sleep(s) = wait s simulated seconds for the next frame (advance the virtual clock), wall() = the matching wall-clock
seconds for frame timestamps (give the same wall() to FeaturePtz(wall=...)). The whole capture is then the same at
any CPU load.
"""
from __future__ import annotations

import copy
import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np

from .. import __version__
from ..acquisition.base import AppliedSettings, Frame, FrameStatus
from ..acquisition.common import CameraNotFoundError, settings_digest
from ..model.camera import (
    CameraIdentity,
    CameraInfo,
    CameraProfile,
    DriverInfo,
    IdentityStrength,
)
from .geometry import Grid, View, focal_from_hfov, smooth_maps

SIM_PREFIX = "PTZSIM-"
DEFAULT_SERIAL = "PTZSIM-01"


# ------------------------------------------------------------------------------------------------ optics and motion
@dataclass
class SimOptics:
    width: int = 1280
    height: int = 720
    hfov0: float = 57.0                 # degrees at zoom 0 (30.9 px/deg at the centre of 1920 px)
    zoom_max: int = 16384
    mag_max: float = 7.7                # magnification at zoom_max (exponential in between)
    bore_pan: float = 1.30              # optical-axis drift at zoom_max (deg), linear in zoom; the real HD Camera
    bore_tilt: float = -0.15            # drifts ~0.57 deg right by zoom 4000, ~1.3 deg by 12288 (real_frames_check)
    backlash_pan: float = 0.20          # deg
    backlash_tilt: float = 0.15
    backlash_focus: float = 200.0       # focus units
    dof: float = 110.0                  # focus units per px of blur sigma
    noise: float = 2.0                  # grey levels (sigma)
    pan_range: tuple[int, int] = (-170, 170)
    tilt_range: tuple[int, int] = (-90, 90)
    focus_range: tuple[int, int] = (0, 16383)
    # like the real HD Camera (2026-11-25, lane PTZ2; see real_like()): a tilt unit is not a pan unit, the Pan/Tilt
    # read-back is an echo of the command on a coarse grid, and the longest zooms are dark
    tilt_unit: float = 1.0              # degrees per tilt unit (the real head: about 0.88)
    echo_grid: float | None = None      # Pan/Tilt read-back = the command rounded to this grid (units); None = live
    dark_zoom: float | None = None      # above this zoom the picture gets darker ...
    dark_floor: float = 0.12            # ... down to this brightness factor at zoom_max (plus some extra blur)

    def mag(self, zoom: float) -> float:
        k = math.log(self.mag_max) / self.zoom_max
        return math.exp(k * min(max(zoom, 0.0), self.zoom_max))

    def f(self, zoom: float) -> float:
        return focal_from_hfov(self.width, self.hfov0) * self.mag(zoom)

    def boresight(self, zoom: float) -> tuple[float, float]:
        t = min(max(zoom, 0.0), self.zoom_max) / self.zoom_max
        return self.bore_pan * t, self.bore_tilt * t

    def brightness(self, zoom: float) -> float:
        if self.dark_zoom is None or zoom <= self.dark_zoom:
            return 1.0
        t = min(1.0, (zoom - self.dark_zoom) / max(self.zoom_max - self.dark_zoom, 1.0))
        return 1.0 - (1.0 - self.dark_floor) * t

    def sharp_focus(self, zoom: float) -> float:
        """The focus value that is sharp at this zoom (scene distance fixed): high at wide angle, low zoomed in."""
        t = min(max(zoom, 0.0), self.zoom_max) / self.zoom_max
        return 600.0 + 14600.0 * (1.0 - t) ** 1.4


@dataclass
class SimMotion:
    pan_speed: float = 45.0             # deg/s
    tilt_speed: float = 30.0
    zoom_speed: float = 4200.0          # units/s (zoom 2000 -> 14000 took 2.9 s on the ValueHD)
    focus_speed: float = 9000.0
    focus_latency: float = 0.02         # s before a focus command starts the lens (the real HD Camera: see real_like)
    latency: float = 0.15               # s before a commanded move starts
    wobble: float = 0.03                # deg, landing oscillation amplitude (ValueHD lands within 0.03 deg)
    wobble_tau: float = 0.08            # s
    af_tau: float = 0.20                # s, autofocus convergence time constant
    af_delay: float = 0.10              # s after the zoom stops
    # test-only faults of the real HD Camera (lane LENS, 2026-11-25; all off by default, see lane-lens/REPORT.md):
    zoom_tracking: bool = False         # manual focus follows the zoom (the lens keeps its offset from the sharp curve)
    drop_focus_while_zoom: bool = False  # a focus-only write while the zoom motor moves is dropped
    runaway_writes: tuple[int, ...] = ()  # these focus-only writes (1 = the first) send the zoom off to the wide end
    runaway_rate: float = 0.0           # ... or each focus-only write with this probability (seeded)
    runaway_speed: float = 1000.0       # zoom units/s of such a runaway (live: ~1000, the focus dragged ~1700 u/s)
    runaway_latency: float = 0.05       # s from the focus write to the zoom running off (live: climbing at the 1st read)
    lens_runaway_writes: tuple[int, ...] = ()  # these focus-only writes send the FOCUS up instead (zoom steady, live
    lens_runaway_speed: float = 1700.0  # 21:12:19: +1700 units/s, as an autofocus search) until the next focus write
    runaway_moves: tuple[int, ...] = ()  # these commands carrying a zoom (1 = the first) drive it to the wide end
                                         # instead (live 21:17:47 / 21:18:49 / 21:19:20, while the move settled)


@dataclass
class _Axis:
    """One motor: position over time from (t0, p0) to target at speed; dir = direction of the last move."""
    pos: float
    speed: float
    latency: float
    target: float = 0.0
    t0: float = 0.0
    p0: float = 0.0
    dir: int = 1
    arrived: float = -1e9

    def __post_init__(self) -> None:
        self.target = self.p0 = self.pos

    def command(self, target: float, now: float) -> None:
        cur = self.at(now)
        if abs(target - cur) < 1e-9 and abs(target - self.target) < 1e-9:
            return
        self.p0, self.t0, self.target = cur, now + self.latency, float(target)
        if target != cur:
            self.dir = 1 if target > cur else -1
        dur = abs(target - cur) / self.speed
        self.arrived = self.t0 + dur

    def at(self, now: float) -> float:
        if now <= self.t0:
            return self.p0
        if now >= self.arrived:
            return self.target
        frac = (now - self.t0) / max(self.arrived - self.t0, 1e-9)
        return self.p0 + (self.target - self.p0) * frac

    def moving(self, now: float) -> bool:
        return now < self.arrived

    def velocity(self, now: float) -> float:
        return self.speed * self.dir if self.t0 < now < self.arrived else 0.0


def real_like(width: int = 1280, height: int = 720, *, latency: float = 0.75, **over: Any) -> tuple[SimOptics, SimMotion]:
    """Optics and motion of the simulator configured like the real ValueHD HD Camera (measured 2026-11-25, lane
    PTZREAL): Pan/Tilt read-back is an echo of the command on a 5/3-degree grid, the picture starts moving 0.6-0.9 s
    after a command, a tilt unit is about 12 % smaller than a pan unit, and the longest zoom is too dark to measure."""
    optics = SimOptics(width=width, height=height, tilt_unit=0.88, echo_grid=5.0 / 3.0, dark_zoom=12800.0,
                       dark_floor=0.03)
    motion = SimMotion(latency=latency)
    for k, v in over.items():
        setattr(optics if hasattr(optics, k) else motion, k, v)
    return optics, motion


# ------------------------------------------------------------------------------------------------ scene
def _noise(rng: np.random.Generator, h: int, w: int, cell_px: float) -> np.ndarray:
    """Smooth noise with features about cell_px wide, zero mean, unit-ish amplitude."""
    gh, gw = max(2, int(h / max(cell_px, 1.0)) + 2), max(2, int(w / max(cell_px, 1.0)) + 2)
    small = rng.standard_normal((gh, gw)).astype(np.float32)
    return cv2.resize(small, (w, h), interpolation=cv2.INTER_CUBIC)


def _poly(img: np.ndarray, pts: np.ndarray, colour: tuple[int, int, int]) -> None:
    cv2.fillPoly(img, [np.round(pts * 16).astype(np.int32)], colour, lineType=cv2.LINE_AA, shift=4)


@dataclass
class PtzScene:
    """The world the simulator looks at: an equirectangular work area (detailed) inside a plain room (coarse)."""
    work: np.ndarray
    grid: Grid
    room: np.ndarray
    room_grid: Grid
    pyramid: list[np.ndarray] = field(default_factory=list)
    features: dict[str, Any] = field(default_factory=dict)

    def _level(self, ppd_needed: float) -> tuple[np.ndarray, float]:
        """The pyramid level whose resolution is closest above the needed one (no aliasing when zoomed out)."""
        if not self.pyramid:
            self.pyramid.append(self.work)
        ratio = self.grid.ppd / max(ppd_needed, 1e-6)
        k = int(math.floor(math.log2(ratio))) if ratio >= 2.0 else 0
        k = min(k, 6)
        while len(self.pyramid) <= k:
            self.pyramid.append(cv2.pyrDown(self.pyramid[-1]))
        return self.pyramid[k], 2.0 ** k

    def sample_maps(self, gx: np.ndarray, gy: np.ndarray, ppd_needed: float) -> np.ndarray:
        """Scene colours at work-picture coordinates (float32 maps, work px) for a picture of ppd_needed px/deg."""
        img, scale = self._level(ppd_needed)
        mx = gx / np.float32(scale)          # pyrDown keeps the even samples: level px i = work px 2^k * i
        my = gy / np.float32(scale)
        out = cv2.remap(img, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=(0, 0, 0))
        inside = (gx >= 0) & (gy >= 0) & (gx <= self.grid.width - 1) & (gy <= self.grid.height - 1)
        if inside.all():
            return out
        # work px -> az/el -> room px (both grids are linear in az/el)
        rs = self.room_grid.ppd / self.grid.ppd
        rx = (gx - np.float32((self.room_grid.az0 - self.grid.az0) * self.grid.ppd)) * np.float32(rs)
        ry = (gy - np.float32((self.grid.el0 - self.room_grid.el0) * self.grid.ppd)) * np.float32(rs)
        room = cv2.remap(self.room, rx, ry, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        out[~inside] = room[~inside]
        return out

    def sample(self, az: np.ndarray, el: np.ndarray, ppd_needed: float) -> np.ndarray:
        """Scene colours at world directions (az/el arrays, degrees) for a picture of ppd_needed px per degree."""
        gx, gy = self.grid.pixels(az, el)
        return self.sample_maps(gx.astype(np.float32), gy.astype(np.float32), ppd_needed)

    def truth(self, grid: Grid) -> np.ndarray:
        """Ground truth: the scene as an equirectangular picture on this grid (no blur, no noise)."""
        def fn(x, y):
            return self.grid.pixels(*grid.angles(x, y))
        gx, gy = smooth_maps(fn, 0, 0, grid.width, grid.height, 8)
        return self.sample_maps(gx, gy, grid.ppd)


def make_scene(seed: int = 7, *, az_range: tuple[float, float] = (-60.0, 60.0),
               el_range: tuple[float, float] = (-45.0, 15.0), ppd: float = 40.0) -> PtzScene:
    """A deterministic workshop scene. Units on the work picture: degrees -> px by ppd."""
    rng = np.random.default_rng(seed)
    grid = Grid.around(az_range[0], az_range[1], el_range[0], el_range[1], ppd)
    h, w = grid.height, grid.width

    def P(az: float, el: float) -> tuple[float, float]:
        x, y = grid.pixels(az, el)
        return float(x), float(y)

    def pts(seq: list[tuple[float, float]]) -> np.ndarray:
        return np.array([P(a, e) for a, e in seq], dtype=np.float64)

    # back wall + table, multi-scale texture so every zoomed tile has something to register on
    tex = (0.55 * _noise(rng, h, w, 4.0 * ppd) + 0.35 * _noise(rng, h, w, 1.0 * ppd)
           + 0.25 * _noise(rng, h, w, 0.25 * ppd) + 0.30 * _noise(rng, h, w, 2.5))
    img = np.empty((h, w, 3), np.float32)
    img[:] = (150, 156, 160)                                     # wall (BGR)
    _, ty = P(0, -2.0)
    table = np.zeros((h, w), np.float32)
    table[int(max(0, ty)):, :] = 1.0
    img = img * (1 - table[..., None]) + np.array([112, 128, 140], np.float32) * table[..., None]
    img += tex[..., None] * np.array([14, 14, 14], np.float32)
    img = np.clip(img, 0, 255).astype(np.uint8)

    feats: dict[str, Any] = {"parts": []}
    # posters on the wall (big colour blocks + text): wide-angle texture for panoramas
    for i in range(9):
        a0 = -55 + i * 12.5 + rng.uniform(-2, 2)
        e0 = rng.uniform(3, 11)
        wa, we = rng.uniform(4, 8), rng.uniform(3, 6)
        col = tuple(int(c) for c in rng.integers(40, 220, 3))
        _poly(img, pts([(a0, e0), (a0 + wa, e0), (a0 + wa, e0 - we), (a0, e0 - we)]), col)
        x, y = P(a0 + 0.4, e0 - we * 0.55)
        cv2.putText(img, f"BAY {i + 1}", (int(x), int(y)), cv2.FONT_HERSHEY_SIMPLEX, 0.05 * ppd, (250, 250, 250),
                    max(1, int(0.12 * ppd)), cv2.LINE_AA)

    # ruler along the table front
    x0, y0 = P(-50, -40.0)
    x1, _ = P(50, -40.0)
    cv2.rectangle(img, (int(x0), int(y0)), (int(x1), int(y0 + 1.2 * ppd)), (40, 200, 230), -1)
    a = -50.0
    while a <= 50.0:
        x, y = P(a, -40.0)
        long_ = abs(a - round(a)) < 1e-6
        cv2.line(img, (int(x), int(y)), (int(x), int(y + (0.8 if long_ else 0.4) * ppd)), (20, 20, 20),
                 max(1, int(0.03 * ppd)), cv2.LINE_AA)
        a += 0.25

    # part 1: black arch liner with clips, holes, scratches and a label with a 2-D code
    arch = [(-34, -10), (-28, -7.5), (-20, -6.5), (-10, -7.0), (-2, -9.0), (2, -12), (2, -27), (-4, -30), (-30, -30),
            (-36, -26), (-37, -15)]
    liner = pts(arch)
    _poly(img, liner, (38, 38, 40))
    grain = _noise(rng, h, w, 0.08 * ppd)
    mask = np.zeros((h, w), np.uint8)
    cv2.fillPoly(mask, [np.round(liner).astype(np.int32)], 255)
    sel = mask > 0
    img[sel] = np.clip(img[sel].astype(np.float32) + grain[sel][:, None] * 9.0, 0, 255).astype(np.uint8)
    feats["parts"].append({"name": "arch liner", "polygon_deg": arch})
    for (ca, ce) in ((-31, -12), (-31, -24), (-6, -11), (-6, -25), (-18, -27.5)):
        _poly(img, pts([(ca - 1.2, ce + 0.7), (ca + 1.2, ce + 0.7), (ca + 1.2, ce - 0.7), (ca - 1.2, ce - 0.7)]),
              (175, 178, 182))
        xa, ya = P(ca - 1.0, ce + 0.35)
        xb, _ = P(ca + 1.0, ce + 0.35)
        cv2.line(img, (int(xa), int(ya)), (int(xb), int(ya)), (235, 238, 240), max(1, int(0.08 * ppd)), cv2.LINE_AA)
        xc, yc = P(ca, ce)
        cv2.circle(img, (int(xc), int(yc)), max(2, int(0.25 * ppd)), (60, 60, 64), -1, cv2.LINE_AA)
    for (ha, he) in ((-24, -10), (-14, -10.5), (-24, -22), (-12, -22)):
        xc, yc = P(ha, he)
        cv2.circle(img, (int(xc), int(yc)), max(2, int(0.35 * ppd)), (12, 12, 12), -1, cv2.LINE_AA)
    for _ in range(6):                                           # scratches: thin bright random walks
        a, e = rng.uniform(-30, -4), rng.uniform(-26, -12)
        path = [(a, e)]
        ang = rng.uniform(0, 2 * math.pi)
        for _ in range(12):
            ang += rng.normal(0, 0.25)
            a, e = a + 0.25 * math.cos(ang), e + 0.25 * math.sin(ang)
            path.append((a, e))
        cv2.polylines(img, [np.round(pts(path)).astype(np.int32)], False, (150, 152, 156), max(1, int(0.03 * ppd)),
                      cv2.LINE_AA)
    # label
    la, le = -22.0, -14.0
    _poly(img, pts([(la, le), (la + 7.0, le), (la + 7.0, le - 3.4), (la, le - 3.4)]), (232, 234, 236))
    for i, line in enumerate(("7/28/2026 6:27:24PM CLC", "PN 84512-A  LOT 26241", "SER 000039")):
        x, y = P(la + 0.3, le - 0.75 - i * 0.8)
        cv2.putText(img, line, (int(x), int(y)), cv2.FONT_HERSHEY_SIMPLEX, 0.0135 * ppd, (20, 20, 20),
                    max(1, int(0.03 * ppd)), cv2.LINE_AA)
    n = 18
    code = rng.integers(0, 2, (n, n)).astype(np.uint8)
    code[:, 0] = 1
    code[-1, :] = 1
    code[0, ::2] = 1
    code[0, 1::2] = 0
    code[1::2, -1] = 0
    code[::2, -1] = 1
    qa, qe, qs = la + 4.6, le - 0.35, 2.2
    x0, y0 = P(qa, qe)
    x1, y1 = P(qa + qs, qe - qs)
    big = cv2.resize((1 - code) * 255, (max(n, int(x1 - x0)), max(n, int(y1 - y0))), interpolation=cv2.INTER_NEAREST)
    yy, xx = int(y0), int(x0)
    img[yy:yy + big.shape[0], xx:xx + big.shape[1]] = big[..., None]
    feats["label_deg"] = [la, le, 7.0, 3.4]
    feats["code_deg"] = [qa, qe, qs]

    # part 2: blue bracket with slots, tabs and a barcode
    br = [(10, -12), (30, -12), (30, -16), (26, -16), (26, -24), (14, -24), (14, -16), (10, -16)]
    _poly(img, pts(br), (150, 90, 30))
    feats["parts"].append({"name": "bracket", "polygon_deg": br})
    for sa in (16.0, 21.0):
        _poly(img, pts([(sa, -18), (sa + 3, -18), (sa + 3, -19.2), (sa, -19.2)]), (25, 20, 18))
    for ta in (10.0, 28.0):
        _poly(img, pts([(ta, -16), (ta + 2, -16), (ta + 2, -17.5), (ta, -17.5)]), (170, 110, 45))
    ba, be = 15.0, -20.5
    _poly(img, pts([(ba, be), (ba + 10, be), (ba + 10, be - 3), (ba, be - 3)]), (240, 240, 240))
    a = ba + 0.5
    while a < ba + 9.5:
        wbar = float(rng.choice([0.08, 0.16, 0.24]))
        if rng.random() < 0.55:
            _poly(img, pts([(a, be - 0.3), (a + wbar, be - 0.3), (a + wbar, be - 2.3), (a, be - 2.3)]), (10, 10, 10))
        a += wbar + float(rng.choice([0.08, 0.16]))
    x, y = P(ba + 2.5, be - 2.85)
    cv2.putText(img, "84512-A", (int(x), int(y)), cv2.FONT_HERSHEY_SIMPLEX, 0.012 * ppd, (10, 10, 10),
                max(1, int(0.025 * ppd)), cv2.LINE_AA)

    # room: coarse, covers everything the head can reach
    rppd = 4.0
    rgrid = Grid.around(-215.0, 215.0, -100.0, 100.0, rppd)
    rh, rw = rgrid.height, rgrid.width
    room = np.empty((rh, rw, 3), np.float32)
    ys = np.arange(rh, dtype=np.float32)[:, None]
    el_r = rgrid.el0 - ys / rppd
    room[:] = (120, 122, 125)
    room += ((el_r / 100.0) * 40.0)[..., None]
    room += (_noise(rng, rh, rw, 6.0 * rppd) * 18.0)[..., None]
    for _ in range(25):
        a0, e0 = rng.uniform(-210, 200), rng.uniform(-60, 60)
        x, y = rgrid.pixels(a0, e0)
        col = tuple(float(c) for c in rng.integers(60, 200, 3))
        cv2.rectangle(room, (int(x), int(y)), (int(x + rng.uniform(10, 60)), int(y + rng.uniform(10, 50))), col, -1)
    room = np.clip(room, 0, 255).astype(np.uint8)
    # blend the work area's border into the room so the seam is not a hard edge
    return PtzScene(work=img, grid=grid, room=room, room_grid=rgrid, features=feats)


_SCENES: dict[tuple[Any, ...], PtzScene] = {}
_SCENE_LOCK = threading.Lock()


def shared_scene(seed: int = 7, *, az_range: tuple[float, float] = (-60.0, 60.0),
                 el_range: tuple[float, float] = (-45.0, 15.0), ppd: float = 40.0) -> PtzScene:
    key = (seed, tuple(az_range), tuple(el_range), float(ppd))
    with _SCENE_LOCK:
        sc = _SCENES.get(key)
        if sc is None:
            sc = _SCENES[key] = make_scene(seed, az_range=az_range, el_range=el_range, ppd=ppd)
            while len(_SCENES) > 4:
                _SCENES.pop(next(iter(_SCENES)))
        return sc


# ------------------------------------------------------------------------------------------------ the camera
class SimCamera:
    """The physical simulated camera: motors, optics, focus. Shared by every handle opened on it."""

    def __init__(self, scene: PtzScene, *, optics: SimOptics | None = None, motion: SimMotion | None = None,
                 time_scale: float = 1.0, fps: float = 30.0, home: tuple[int, int, int] = (-2, -12, 2000),
                 seed: int = 1, clock: Callable[[], float] | None = None,
                 sleep: Callable[[float], None] | None = None, wall: Callable[[], float] | None = None) -> None:
        self.scene = scene
        self._clock = clock
        self._sleeper = sleep
        self._wall = wall
        self.optics = optics or SimOptics()
        self.motion = motion or SimMotion()
        self.time_scale = max(1e-3, float(time_scale))
        self.fps = float(fps)
        self.home = home
        self._rng = np.random.default_rng(seed)
        self._lock = threading.RLock()
        self._mono0 = time.monotonic()
        m = self.motion
        now = 0.0
        self.pan = _Axis(float(home[0]), m.pan_speed, m.latency)
        self.tilt = _Axis(float(home[1]), m.tilt_speed, m.latency)
        self.zoom = _Axis(float(home[2]), m.zoom_speed, m.latency)
        f0 = self.optics.sharp_focus(home[2])
        self.focus = _Axis(round(f0), m.focus_speed, m.focus_latency)
        self.autofocus = True
        self._af_t = now
        self._fbase_t = now                   # zoom_tracking: when the focus was last set
        self.focus_writes = 0                 # focus-only writes received (test-only fault counters)
        self.zoom_writes = 0                  # commands carrying a zoom (runaway_moves counts these)
        self.dropped_focus = 0
        self.runaways = 0
        self._fault_rng = np.random.default_rng(seed + 100)
        self.frames = 0
        self.renders_ms: list[float] = []
        self._view_cache: tuple[Any, np.ndarray] | None = None
        self._noise_bank: list[np.ndarray] | None = None

    # -- time
    def now(self) -> float:
        if self._clock is not None:
            return float(self._clock())
        return (time.monotonic() - self._mono0) * self.time_scale

    def sleep(self, sim_seconds: float) -> None:
        if self._sleeper is not None:
            self._sleeper(sim_seconds)
        elif sim_seconds > 0:
            time.sleep(sim_seconds / self.time_scale)

    def wall_ns(self) -> int:
        """Frame timestamp (wall clock, ns): time.time_ns(), or the injected wall clock of a virtual time base."""
        if self._wall is not None:
            return int(float(self._wall()) * 1e9)
        return time.time_ns()

    # -- control
    def command(self, *, pan: float | None = None, tilt: float | None = None, zoom: float | None = None,
                focus: float | None = None, autofocus: bool | None = None) -> None:
        o = self.optics
        with self._lock:
            t = self.now()
            self._advance_af(t)
            if pan is not None:
                self.pan.command(float(min(max(round(pan), o.pan_range[0]), o.pan_range[1])), t)
            if tilt is not None:
                self.tilt.command(float(min(max(round(tilt), o.tilt_range[0]), o.tilt_range[1])), t)
            if zoom is not None:
                self.zoom_writes += 1
                if self.zoom_writes in self.motion.runaway_moves:
                    self.runaways += 1                     # test-only: this move's zoom drives off to the wide end
                    z = self.zoom
                    z.speed = self.motion.runaway_speed
                    z.command(0.0, t)
                    z.speed = self.motion.zoom_speed
                else:
                    self.zoom.command(float(min(max(round(zoom), 0), o.zoom_max)), t)
            if autofocus is not None:
                if self.autofocus and not autofocus and self.motion.zoom_tracking:
                    self._rebase_focus(t, self.focus.at(t))
                self.autofocus = bool(autofocus)
            if focus is not None and not self.autofocus:
                self._focus_command(float(focus), t, only=pan is None and tilt is None and zoom is None)

    def _focus_at(self, t: float) -> float:
        """The lens's focus position: the focus motor, plus (zoom_tracking) what the zoom dragged it since the focus
        motor stopped (a focus sent with a move lands about where it was sent; live 8111 -> 7856-7913, phys1: a zoom
        alone drags it fully, +1000 zoom moved it 10117 -> 8568)."""
        f = self.focus.at(t)
        if self.motion.zoom_tracking and not self.autofocus:
            o = self.optics
            ref = min(t, max(self.focus.arrived, self._fbase_t))
            f += o.sharp_focus(self.zoom.at(t)) - o.sharp_focus(self.zoom.at(ref))
            f = min(max(f, o.focus_range[0]), o.focus_range[1])
        return f

    def _rebase_focus(self, t: float, value: float) -> None:
        """zoom_tracking: the focus motor holds value now (the drag so far becomes its position)."""
        ax = self.focus
        ax.pos = ax.p0 = ax.target = float(value)
        ax.t0 = ax.arrived = t - 1e-9
        self._fbase_t = t

    def _focus_command(self, value: float, t: float, *, only: bool) -> None:
        """A manual focus write. only = a focus-only write (not part of a move): the test-only faults apply to it."""
        o, m = self.optics, self.motion
        value = float(min(max(round(value), o.focus_range[0]), o.focus_range[1]))
        if only:
            self.focus_writes += 1
            if m.drop_focus_while_zoom and self.zoom.moving(t):
                self.dropped_focus += 1                    # the camera is busy zooming: the write is lost
                return
            if self.focus_writes in m.runaway_writes or (m.runaway_rate and self._fault_rng.random() < m.runaway_rate):
                self.runaways += 1                         # the zoom drives off to the wide end
                z = self.zoom
                z.speed, z.latency = m.runaway_speed, m.runaway_latency
                z.command(0.0, t)
                z.speed, z.latency = m.zoom_speed, m.latency
        if m.zoom_tracking:
            self._rebase_focus(t, self._focus_at(t))
        if only and self.focus_writes in m.lens_runaway_writes:
            self.runaways += 1                             # the lens runs up and away from what was sent
            ax = self.focus
            ax.speed = m.lens_runaway_speed
            ax.command(float(o.focus_range[1]), t)
            ax.speed = m.focus_speed
            return
        self.focus.command(value, t)

    def _advance_af(self, t: float) -> None:
        """Autofocus: the focus motor follows the sharp value with a first-order lag once the zoom is still."""
        if not self.autofocus:
            self._af_t = t
            return
        dt = t - self._af_t
        if dt <= 0:
            return
        self._af_t = t
        if self.zoom.moving(t) or t < self.zoom.arrived + self.motion.af_delay:
            return
        want = self.optics.sharp_focus(self.zoom.at(t))
        cur = self.focus.at(t)
        nxt = want + (cur - want) * math.exp(-dt / self.motion.af_tau)
        ax = self.focus
        if abs(nxt - cur) > 1e-6:
            ax.dir = 1 if nxt > cur else -1
        ax.pos = ax.p0 = ax.target = nxt
        ax.t0 = ax.arrived = -1e9

    def reported(self) -> dict[str, Any]:
        """What the camera reports: live integer motor positions, or (echo_grid) the last command rounded to the
        camera's internal grid, whatever the motors are doing (the real HD Camera over DirectShow)."""
        with self._lock:
            t = self.now()
            self._advance_af(t)
            g = self.optics.echo_grid
            if g:
                # like the real head: -21 reads -20, -23 reads -22 (grid steps truncated toward zero)
                pan = int(round(int(self.pan.target / g) * g))
                tilt = int(round(int(self.tilt.target / g) * g))
            else:
                pan, tilt = int(round(self.pan.at(t))), int(round(self.tilt.at(t)))
            return {"pan": pan, "tilt": tilt,
                    "zoom": int(round(self.zoom.at(t))), "focus": int(round(self._focus_at(t))),
                    "autofocus": self.autofocus}

    def moving(self) -> bool:
        with self._lock:
            t = self.now()
            return any(a.moving(t) for a in (self.pan, self.tilt, self.zoom)) or (
                not self.autofocus and self.focus.moving(t))

    def physical(self, t: float | None = None) -> dict[str, float]:
        """Truth: where the optical axis really points (deg), zoom and focus, incl. backlash, wobble, boresight."""
        with self._lock:
            t = self.now() if t is None else t
            self._advance_af(t)
            o, m = self.optics, self.motion
            out: dict[str, float] = {}
            for name, ax, b in (("pan", self.pan, o.backlash_pan), ("tilt", self.tilt, o.backlash_tilt)):
                p = ax.at(t) - b / 2.0 * ax.dir
                if name == "tilt":
                    p *= o.tilt_unit
                since = t - ax.arrived
                if 0.0 <= since < 6 * m.wobble_tau and abs(ax.target - ax.p0) > 0.5:
                    p += m.wobble * math.exp(-since / m.wobble_tau) * math.sin(2 * math.pi * 6.0 * since)
                out[name] = p
            z = self.zoom.at(t)
            bp, bt = o.boresight(z)
            out["pan"] += bp
            out["tilt"] += bt
            out["zoom"] = z
            out["focus"] = self._focus_at(t) - o.backlash_focus / 2.0 * self.focus.dir
            out["speed"] = math.hypot(self.pan.velocity(t), self.tilt.velocity(t))
            out["zoom_speed"] = abs(self.zoom.velocity(t))
            return out

    def view(self, phys: dict[str, float] | None = None) -> View:
        p = phys or self.physical()
        return View(self.optics.width, self.optics.height, self.optics.f(p["zoom"]), p["pan"], p["tilt"])

    # -- picture
    def render(self) -> tuple[np.ndarray, dict[str, Any], dict[str, float]]:
        t0 = time.perf_counter()
        with self._lock:
            phys = self.physical()
            rep = self.reported()
            self.frames += 1
            seq = self.frames
            noise_seed = int(self._rng.integers(0, 2**31 - 1))
        o = self.optics
        v = self.view(phys)
        key = (round(v.pan, 5), round(v.tilt, 5), round(v.f, 4))
        cached = self._view_cache
        if cached is not None and cached[0] == key:
            img = cached[1]
        else:
            def fn(x, y):
                return self.scene.grid.pixels(*v.to_angles(x, y))
            gx, gy = smooth_maps(fn, 0, 0, o.width, o.height, 8)
            img = self.scene.sample_maps(gx, gy, v.px_per_deg)
            self._view_cache = (key, img)
        sigma = abs(phys["focus"] - o.sharp_focus(phys["zoom"])) / o.dof
        sigma = math.hypot(sigma, min(15.0, 0.25 * phys["speed"] * v.px_per_deg / 60.0))
        if phys["zoom_speed"] > 0:
            sigma = math.hypot(sigma, 2.0)
        bright = o.brightness(phys["zoom"])
        if bright < 1.0:
            sigma = math.hypot(sigma, 6.0 * (1.0 - bright))
        sigma = min(sigma, 12.0)
        if sigma > 0.3:
            img = cv2.GaussianBlur(img, (0, 0), sigma)
        if bright < 1.0:
            img = (img.astype(np.float32) * np.float32(bright)).astype(np.uint8)
        if o.noise > 0:     # fresh noise every frame (a fixed pattern would correlate between frames)
            n = np.random.default_rng(noise_seed).standard_normal(img.shape[:2], dtype=np.float32) * np.float32(o.noise)
            img = np.clip(img.astype(np.float32) + n[..., None], 0, 255).astype(np.uint8)
        self.renders_ms.append((time.perf_counter() - t0) * 1000.0)
        del self.renders_ms[:-50]
        return img, {"seq": seq, **rep, "truth": {"pan": round(phys["pan"], 4), "tilt": round(phys["tilt"], 4),
                                                  "zoom": round(phys["zoom"], 1)}}, phys


class PtzSimHandle:
    """An opened simulator camera. Implements the UVC-style controls interface (apply_profile with Pan / Tilt / Zoom /
    Focus / FocusAuto, controls(), latest()) so the same PTZ adapter drives it and a real USB PTZ camera."""

    def __init__(self, identity: CameraIdentity, cam: SimCamera) -> None:
        self.identity = identity
        self.cam = cam
        self._lock = threading.Lock()
        self._closed = False
        self._applied: AppliedSettings | None = None
        self._extra: dict[str, Any] = {}
        self._grab_ms: list[float] = []

    @property
    def closed(self) -> bool:
        return self._closed

    def _check(self) -> None:
        if self._closed:
            raise RuntimeError(f"camera handle {self.identity.serial} is closed")

    # ------------------------------------------------------------------ frames
    def _frame(self) -> Frame:
        img, rep, _ = self.cam.render()
        settings_hash = self._applied.settings_sha256 if self._applied else None
        ptz = {k: rep[k] for k in ("pan", "tilt", "zoom", "focus")}
        h, w = img.shape[:2]
        return Frame(image=img, frame_id=rep["seq"], timestamp_ns=self.cam.wall_ns(), camera_serial=self.identity.serial,
                     status=FrameStatus.NON_PRODUCTION, settings_hash=settings_hash,
                     meta={"source": "ptzsim", "device": "PTZ simulator", "size": f"{w}x{h}", "defect": None,
                           "ptz": ptz, "autofocus": rep["autofocus"], "sim_truth": rep.get("truth")})

    def grab(self, timeout_ms: int = 1000) -> Frame:
        """A fresh frame: exposed one frame interval after the call."""
        self._check()
        t0 = time.monotonic()
        if self.cam.fps > 0:
            self.cam.sleep(1.0 / self.cam.fps)
        frame = self._frame()
        took = (time.monotonic() - t0) * 1000.0
        self._grab_ms.append(took)
        del self._grab_ms[:-50]
        frame.meta.update(trigger_to_frame_ms=round(took, 1), fresh=True, frames_waited=1)
        return frame

    def latest(self, max_wait_ms: int = 2000) -> Frame | None:
        self._check()
        return self._frame()

    # ------------------------------------------------------------------ settings
    def _controls(self) -> dict[str, dict[str, Any]]:
        o = self.cam.optics
        rep = self.cam.reported()

        def ctl(lo: float, hi: float, default: float, value: float, auto_capable: bool = False, auto: bool = False,
                step: int = 1) -> dict[str, Any]:
            return {"group": "camera", "min": int(lo), "max": int(hi), "step": step, "default": int(default),
                    "auto_capable": auto_capable, "manual_capable": True, "value": int(value), "auto": auto}

        return {"Pan": ctl(*o.pan_range, 0, rep["pan"]), "Tilt": ctl(*o.tilt_range, 0, rep["tilt"]),
                "Zoom": ctl(0, o.zoom_max, 0, rep["zoom"]),
                "Focus": ctl(*o.focus_range, o.sharp_focus(0), rep["focus"], True, rep["autofocus"])}

    def controls(self) -> dict[str, Any]:
        ctl = self._controls()
        o = self.cam.optics
        mode = {"pixel_format": "BGR", "width": o.width, "height": o.height, "fps": self.cam.fps}
        g = list(self._grab_ms)
        return {"device": "PTZ simulator", "path": "simulation", "modes": [mode], "format": dict(mode),
                "active_mode": dict(mode), "best_mode": dict(mode), "controls": ctl,
                "capabilities": {"ptz": True, "ptz_controls": ["Pan", "Tilt", "Zoom"], "focus": True,
                                 "autofocus": True, "exposure": False, "gain": False, "white_balance": False,
                                 "fixed": []},
                "error": "", "frames": self.cam.frames,
                "timing": {"grabs": len(g), "last_ms": round(g[-1], 1) if g else None,
                           "avg_ms": round(sum(g) / len(g), 1) if g else None, "max_ms": round(max(g), 1) if g else None,
                           "fps": self.cam.fps, "fresh_frames": 1},
                "last_frame_age_ms": 0.0, "reconnects": 0}

    def apply_profile(self, profile: CameraProfile) -> AppliedSettings:
        self._check()
        req = dict(profile.features)
        kw: dict[str, Any] = {}
        for key, name in (("Pan", "pan"), ("Tilt", "tilt"), ("Zoom", "zoom")):
            if key in req:
                kw[name] = float(req[key])
        if "FocusAuto" in req:
            kw["autofocus"] = str(req["FocusAuto"]) == "Continuous"
        elif "Focus" in req:
            kw["autofocus"] = False                       # a manual value switches the control to manual
        if "Focus" in req and not kw.get("autofocus", False):
            kw["focus"] = float(req["Focus"])
        with self._lock:
            self.cam.command(**kw)
            for k, v in req.items():
                if k not in ("Pan", "Tilt", "Zoom", "Focus", "FocusAuto"):
                    self._extra[k] = v
            rep = self.cam.reported()
            read_back: dict[str, Any] = {k: v for k, v in req.items()}
            mism: dict[str, tuple[Any, Any]] = {}
            for key, name in (("Pan", "pan"), ("Tilt", "tilt"), ("Zoom", "zoom"), ("Focus", "focus")):
                if key in req:
                    read_back[key] = rep[name]
                    tol = 200.0 if key == "Zoom" else (1.0 if key != "Focus" else 0.5)
                    try:
                        if abs(float(req[key]) - float(rep[name])) > tol:
                            mism[key] = (req[key], rep[name])
                    except (TypeError, ValueError):
                        mism[key] = (req[key], rep[name])
            if "FocusAuto" in req:
                read_back["FocusAuto"] = "Continuous" if rep["autofocus"] else "Off"
            self._applied = AppliedSettings(requested=copy.deepcopy(req), read_back=read_back, mismatches=mism,
                                            settings_sha256=settings_digest({k: v for k, v in req.items()}))
            return self._applied

    def close(self) -> None:
        self._closed = True


class PtzSimDriver:
    """One or more simulated PTZ cameras ("PTZSIM-01", ...), all looking at the same scene."""

    driver_id = "ptzsim"

    def __init__(self, *, serials: tuple[str, ...] = (DEFAULT_SERIAL,), width: int = 1280, height: int = 720,
                 time_scale: float = 1.0, fps: float = 30.0, scene: PtzScene | None = None,
                 optics: SimOptics | None = None, motion: SimMotion | None = None, seed: int = 7,
                 clock: Callable[[], float] | None = None, sleep: Callable[[float], None] | None = None,
                 wall: Callable[[], float] | None = None) -> None:
        self._serials = tuple(serials)
        self._time_base = {"clock": clock, "sleep": sleep, "wall": wall}     # see the module text (tests)
        self._width, self._height = int(width), int(height)
        self._time_scale, self._fps = float(time_scale), float(fps)
        self._scene = scene
        self._optics, self._motion = optics, motion
        self._seed = seed
        self._cams: dict[str, SimCamera] = {}
        self._lock = threading.Lock()

    def camera(self, serial: str) -> SimCamera:
        """The physical simulated camera (tests read its truth here)."""
        if serial not in self._serials:
            raise CameraNotFoundError(f"PTZ simulator {serial!r} does not exist (only {', '.join(self._serials)})")
        with self._lock:
            cam = self._cams.get(serial)
            if cam is None:
                scene = self._scene or shared_scene(self._seed)
                optics = copy.deepcopy(self._optics) if self._optics else SimOptics(width=self._width,
                                                                                    height=self._height)
                cam = self._cams[serial] = SimCamera(scene, optics=optics, motion=copy.deepcopy(self._motion),
                                                     time_scale=self._time_scale, fps=self._fps,
                                                     seed=len(self._cams) + 1, **self._time_base)
            return cam

    def identity(self, serial: str) -> CameraIdentity:
        return CameraIdentity(serial=serial, vendor="CLC", model="PTZ simulator", driver_id=self.driver_id,
                              firmware=__version__, interface="simulation", strength=IdentityStrength.WEAK,
                              production_allowed=False)

    def info(self) -> DriverInfo:
        return DriverInfo(driver_id=self.driver_id, label="PTZ simulator (development only)", installed=True,
                          ready=True, version=__version__,
                          notes="Simulated pan/tilt/zoom camera looking at a workshop scene. Frames are NON_PRODUCTION.",
                          production=False)

    def discover(self) -> list[CameraInfo]:
        return [CameraInfo(identity=self.identity(s), reachable=True, status="weak-identity",
                           details={"name": "PTZ simulator", "sim": True,
                                    "max_resolution": f"{self._width}x{self._height}", "ptz": True})
                for s in self._serials]

    def open(self, serial: str) -> PtzSimHandle:
        return PtzSimHandle(self.identity(serial), self.camera(serial))
