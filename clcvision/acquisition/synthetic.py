"""Synthetic painted-plastic bracket: the demo part, test fixture and SIM-CAM-01 image source.

Why it exists: the engine, the station state machine and the UI need realistic, repeatable images with known
ground truth (pose, defects) before a production camera is installed. Every image is a pure function of its
arguments (seeded noise), so a test, a regression set or a challenge run can re-create the same frame exactly.

Image model
-----------
* Scale PX_PER_MM = 4.0 px/mm; the default 1280 x 960 px image covers 320 x 240 mm.
* Background: dark anodised nest plate (grey ~36) with a darker pocket groove 1.5-3 mm outside the nominal body
  outline and two steel locating pins (6 mm) at (+-72, 0) mm from the image centre. The nest is fixed in the
  image (it does not follow the part), so the pins can serve as camera-position fiducials.
* Lighting: mild radial fall-off (-12 % in the corners), soft drop shadow, Gaussian sensor noise (sigma 2 grey
  levels); metallic paints add flake sparkle on the part.

Part frame (all geometry below is in millimetres)
-------------------------------------------------
Origin = centre of the 120 x 80 mm body bounding box; x along the 120 mm side (to the right in the nominal pose),
y along the 80 mm side (down); angles clockwise-positive on screen, i.e. the clcvision.model.geometry convention.
describe_part(...).pose is the Pose2D (part mm -> image px) of the rendered image.

  Feature           Centre (x, y)   Size            Appearance
  ----------------  --------------  --------------  ----------------------------------------------------------
  Body              (0, 0)          120 x 80        paint colour; 15 x 15 mm 45-degree chamfer at the top-left
                                                    corner (-60, -40) so the orientation is unambiguous;
                                                    0.6 mm light rim on the outline
  Colour panel      (4, 0)          30 x 30         flat pad in the paint colour with a 0.6 mm dark groove
                                                    outline: the colour-ID measurement area
  Snap clip_1       (40, -24)       16 x 10         light grey (~204) with a dark 8 x 2 mm slot and a dark
  Snap clip_2       (40, 24)        16 x 10         0.5 mm border; missing clip = dark 10 x 6 mm window
  Hole + plug       (-34, 24)       hole d 12,      grey plug: 16 mm flange (~82), 10 mm cap (~100);
                                    flange d 16     bare_hole = dark (~16) 12 mm hole, no flange
  Label             (-34, -10)      24 x 24         white sticker with a square ECC200 Data Matrix, 1.0 mm
                                                    modules, text "PT01356769|<seed>" (16 x 16 symbol, 18 mm
                                                    with quiet zone, for seeds of up to 10 digits)

Body outline polygon (clockwise on screen): (-45,-40) (60,-40) (60,40) (-60,40) (-60,-25).

Placement
---------
Nominal pose: part origin at the image centre ((w - 1) / 2, (h - 1) / 2), angle 0 (nominal_pose()). Each seed
adds a deterministic jitter of up to +-3 mm in x and y and +-4 deg; shift_mm and angle_deg add to it.

Defects (DEFECTS)
-----------------
  missing_clip  clip_1 (even seeds) or clip_2 (odd seeds) is absent: dark mounting window instead
  wrong_colour  whole part painted in another palette colour (chosen by seed, BGR distance >= 60)
  bare_hole     the plug is missing
  no_label      no label sticker (bare paint)
  shifted       part off its nest position by (+24, +16) mm and +8 deg, on top of the jitter
  blurred       defocus: Gaussian sigma 4 px (1 mm), combined with any blur argument
  scratch       0.5 mm light scratch (primer showing), 18-24 mm long, inside the colour panel
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import cv2
import numpy as np
import zxingcpp

from ..model.geometry import Pose2D

PX_PER_MM: float = 4.0
DEFAULT_SIZE: tuple[int, int] = (1280, 960)
LABEL_PREFIX = "PT01356769"

COLOURS: dict[str, tuple[int, int, int]] = {
    "forest_green": (52, 98, 38),
    "wimbledon_white": (226, 236, 238),
    "black": (30, 28, 28),
    "silver_metallic": (192, 190, 186),
    "red": (40, 38, 182),
    "blue": (152, 74, 26),
    "oxford_white": (240, 242, 242),
    "magnetic_grey": (94, 92, 88),
    "iconic_silver": (170, 168, 164),
}
"""Approximate BGR appearance of the nine paint colours under the synthetic white light."""

DEFECTS: tuple[str, ...] = ("missing_clip", "wrong_colour", "bare_hole", "no_label", "shifted", "blurred", "scratch")

_METALLIC = frozenset({"silver_metallic", "magnetic_grey", "iconic_silver"})
_JITTER_XY_MM = 3.0
_JITTER_ANGLE_DEG = 4.0
_SHIFTED = (24.0, 16.0, 8.0)
_DEFOCUS_SIGMA_PX = 4.0
_NOISE_SIGMA = 2.0
_SPARKLE_SIGMA = 5.0
_WRONG_COLOUR_MIN_DIST = 60.0

_BODY = ((-45.0, -40.0), (60.0, -40.0), (60.0, 40.0), (-60.0, 40.0), (-60.0, -25.0))
_PANEL = (4.0, 0.0, 30.0, 30.0)
_CLIPS = (("clip_1", 40.0, -24.0), ("clip_2", 40.0, 24.0))
_CLIP_W, _CLIP_H = 16.0, 10.0
_HOLE = (-34.0, 24.0)
_HOLE_D, _FLANGE_D, _CAP_D = 12.0, 16.0, 10.0
_LABEL = (-34.0, -10.0, 24.0, 24.0)
_MODULE_MM = 1.0
_CODE_MAX_MM = 22.0
_PINS_MM = ((-72.0, 0.0), (72.0, 0.0))
_PIN_D = 6.0

PART_GEOMETRY: dict[str, Any] = {
    "units": "mm",
    "px_per_mm": PX_PER_MM,
    "frame": "origin at the centre of the 120 x 80 mm body bounding box; x along the 120 mm side, y down; "
             "angles clockwise-positive on screen",
    "body": {"w": 120.0, "h": 80.0, "chamfer": {"corner": "top-left", "leg_mm": 15.0},
             "polygon": [list(p) for p in _BODY]},
    "colour_panel": {"cx": _PANEL[0], "cy": _PANEL[1], "w": _PANEL[2], "h": _PANEL[3]},
    "clips": [{"id": cid, "cx": cx, "cy": cy, "w": _CLIP_W, "h": _CLIP_H} for cid, cx, cy in _CLIPS],
    "hole": {"cx": _HOLE[0], "cy": _HOLE[1], "d": _HOLE_D, "plug_flange_d": _FLANGE_D, "plug_cap_d": _CAP_D},
    "label": {"cx": _LABEL[0], "cy": _LABEL[1], "w": _LABEL[2], "h": _LABEL[3], "module_mm": _MODULE_MM,
              "format": "DataMatrix", "text": LABEL_PREFIX + "|<seed>"},
    "nest_pins_mm_from_image_centre": [list(p) for p in _PINS_MM],
    "placement_jitter": {"xy_mm": _JITTER_XY_MM, "angle_deg": _JITTER_ANGLE_DEG},
    "shifted_offset": {"dx_mm": _SHIFTED[0], "dy_mm": _SHIFTED[1], "angle_deg": _SHIFTED[2]},
}
"""Read-only description of the part for program authors (copy before modifying; rendering ignores it)."""

# Supersampled sprite: the part is drawn axis-aligned at 2 x scale, area-downsampled (true coverage
# anti-aliasing), then placed with one affine warp, so every feature moves rigidly with the part pose.
_SS = 2
_MARGIN_MM = 3.0
_X0, _Y0 = -60.0 - _MARGIN_MM, -40.0 - _MARGIN_MM
_SPRITE_W = int(round((120.0 + 2 * _MARGIN_MM) * PX_PER_MM))
_SPRITE_H = int(round((80.0 + 2 * _MARGIN_MM) * PX_PER_MM))
_HI = PX_PER_MM * _SS
_MASK64 = (1 << 64) - 1

Colour = tuple[int, int, int]


@dataclass(frozen=True)
class PartTruth:
    """Ground truth of one rendered image: where the part is and what is wrong with it."""
    seed: int
    pose: Pose2D
    requested_colour: str
    colour: str
    defect: str | None
    missing_clip: str | None
    plugged: bool
    label_text: str | None
    blur_sigma_px: float
    scratch_mm: tuple[tuple[float, float], tuple[float, float]] | None

    @property
    def colour_bgr(self) -> Colour:
        return COLOURS[self.colour]

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready form (frame meta, regression manifests)."""
        return {
            "seed": self.seed, "pose": self.pose.to_dict(), "requested_colour": self.requested_colour,
            "colour": self.colour, "colour_bgr": list(self.colour_bgr), "defect": self.defect,
            "missing_clip": self.missing_clip, "plugged": self.plugged, "label_text": self.label_text,
            "blur_sigma_px": self.blur_sigma_px,
            "scratch_mm": [list(p) for p in self.scratch_mm] if self.scratch_mm else None,
        }


def nominal_pose(size: tuple[int, int] = DEFAULT_SIZE) -> Pose2D:
    """Pose of a perfectly seated part (no jitter): origin at the image centre, angle 0."""
    w, h = _check_size(size)
    return Pose2D((w - 1) / 2.0, (h - 1) / 2.0, 0.0, PX_PER_MM)


def describe_part(seed: int, *, defect: str | None = None, colour: str = "forest_green",
                  shift_mm: tuple[float, float] = (0.0, 0.0), angle_deg: float = 0.0, blur: float = 0.0,
                  size: tuple[int, int] = DEFAULT_SIZE) -> PartTruth:
    """Ground truth for render_part() with the same arguments (cheap: nothing is drawn)."""
    if defect is not None and defect not in DEFECTS:
        raise ValueError(f"unknown defect {defect!r}; expected one of {DEFECTS}")
    if colour not in COLOURS:
        raise ValueError(f"unknown colour {colour!r}; expected one of {tuple(COLOURS)}")
    if blur < 0 or not math.isfinite(blur):
        raise ValueError("blur must be a finite sigma >= 0 (pixels)")
    seed = int(seed)
    nominal = nominal_pose(size)
    place = _rng(seed, 0)
    jx, jy = (float(v) for v in place.uniform(-_JITTER_XY_MM, _JITTER_XY_MM, 2))
    dx = jx + float(shift_mm[0])
    dy = jy + float(shift_mm[1])
    angle = float(place.uniform(-_JITTER_ANGLE_DEG, _JITTER_ANGLE_DEG)) + float(angle_deg)
    if defect == "shifted":
        dx, dy, angle = dx + _SHIFTED[0], dy + _SHIFTED[1], angle + _SHIFTED[2]
    pose = Pose2D(nominal.x + dx * PX_PER_MM, nominal.y + dy * PX_PER_MM, math.radians(angle), PX_PER_MM)

    rng = _rng(seed, 2)
    paint = colour
    if defect == "wrong_colour":
        base = np.asarray(COLOURS[colour], np.float64)
        options = [name for name, bgr in COLOURS.items() if name != colour
                   and float(np.linalg.norm(np.asarray(bgr, np.float64) - base)) >= _WRONG_COLOUR_MIN_DIST]
        paint = options[int(rng.integers(len(options)))]
    scratch = None
    if defect == "scratch":
        a = math.radians(float(rng.uniform(20.0, 70.0))) * (1.0 if rng.random() < 0.5 else -1.0)
        half = float(rng.uniform(18.0, 24.0)) / 2.0
        cx = _PANEL[0] + float(rng.uniform(-3.0, 3.0))
        cy = _PANEL[1] + float(rng.uniform(-3.0, 3.0))
        hx, hy = math.cos(a) * half, math.sin(a) * half
        scratch = ((cx - hx, cy - hy), (cx + hx, cy + hy))
    sigma = float(blur)
    if defect == "blurred":
        sigma = math.hypot(sigma, _DEFOCUS_SIGMA_PX)
    return PartTruth(
        seed=seed, pose=pose, requested_colour=colour, colour=paint, defect=defect,
        missing_clip=_CLIPS[seed % 2][0] if defect == "missing_clip" else None,
        plugged=defect != "bare_hole",
        label_text=None if defect == "no_label" else f"{LABEL_PREFIX}|{seed}",
        blur_sigma_px=sigma, scratch_mm=scratch)


def render_part(seed: int, *, defect: str | None = None, colour: str = "forest_green",
                shift_mm: tuple[float, float] = (0.0, 0.0), angle_deg: float = 0.0, blur: float = 0.0,
                size: tuple[int, int] = DEFAULT_SIZE) -> np.ndarray:
    """BGR uint8 image (h, w, 3) of the bracket on its nest; see the module docstring for the geometry."""
    image, _ = render_part_with_truth(seed, defect=defect, colour=colour, shift_mm=shift_mm,
                                      angle_deg=angle_deg, blur=blur, size=size)
    return image


def render_part_with_truth(seed: int, *, defect: str | None = None, colour: str = "forest_green",
                           shift_mm: tuple[float, float] = (0.0, 0.0), angle_deg: float = 0.0,
                           blur: float = 0.0, size: tuple[int, int] = DEFAULT_SIZE) -> tuple[np.ndarray, PartTruth]:
    """render_part() plus its PartTruth (pose, actual colour, defect details)."""
    truth = describe_part(seed, defect=defect, colour=colour, shift_mm=shift_mm, angle_deg=angle_deg,
                          blur=blur, size=size)
    w, h = _check_size(size)
    sprite, alpha = _part_sprite(truth)
    m = _sprite_to_image(truth.pose)
    part = cv2.warpAffine(sprite, m, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    cover = cv2.warpAffine(alpha, m, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    m_shadow = m.copy()
    m_shadow[:, 2] += (1.2 * PX_PER_MM, 1.6 * PX_PER_MM)
    shadow = _soft_shadow(alpha, m_shadow, w, h)

    a = cover[..., None]
    img = _nest(w, h) * (1.0 - 0.45 * shadow)[..., None]
    img = img * (1.0 - a) + part * a
    img *= _vignette(w, h)[..., None]
    if truth.blur_sigma_px > 0:
        img = cv2.GaussianBlur(img, (0, 0), truth.blur_sigma_px)
    noise_rng = _rng(truth.seed, 1)
    img += noise_rng.standard_normal((h, w, 3), dtype=np.float32) * np.float32(_NOISE_SIGMA)
    if truth.colour in _METALLIC:
        sparkle = noise_rng.standard_normal((h, w), dtype=np.float32) * np.float32(_SPARKLE_SIGMA)
        img += (sparkle * cover)[..., None]
    return np.clip(img + 0.5, 0, 255).astype(np.uint8), truth


def _soft_shadow(alpha: np.ndarray, m: np.ndarray, w: int, h: int) -> np.ndarray:
    """Drop shadow (sigma 2 mm), computed at quarter resolution because it is smooth by construction."""
    q = 4
    mq = m / q
    mq[:, 2] = (m[:, 2] + 0.5) / q - 0.5      # pixel-centred rescale of the translation
    small = cv2.warpAffine(alpha, mq, ((w + q - 1) // q, (h + q - 1) // q), flags=cv2.INTER_LINEAR,
                           borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    small = cv2.GaussianBlur(small, (0, 0), 2.0 * PX_PER_MM / q)
    return cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR)


def _rng(seed: int, stream: int) -> np.random.Generator:
    """Independent deterministic streams (placement, noise, defect details) so a defect never moves the part."""
    return np.random.default_rng(np.random.SeedSequence([int(seed) & _MASK64, stream]))


def _check_size(size: tuple[int, int]) -> tuple[int, int]:
    w, h = int(size[0]), int(size[1])
    if w < 64 or h < 64:
        raise ValueError(f"image size {size} too small")
    return w, h


def _hi_xy(x_mm: float, y_mm: float) -> tuple[float, float]:
    """Part mm -> supersampled sprite pixel (pixel-centred, so the area downsample lands on (x - x0) * scale)."""
    return (x_mm - _X0) * _HI + (_SS - 1) / 2.0, (y_mm - _Y0) * _HI + (_SS - 1) / 2.0


def _fixed(points_mm) -> np.ndarray:
    """Points in OpenCV 4-bit fixed point (shift=4) for sub-pixel accurate anti-aliased drawing."""
    pts = np.array([_hi_xy(float(x), float(y)) for x, y in points_mm], np.float64)
    return np.round(pts * 16.0).astype(np.int32).reshape(-1, 1, 2)


def _poly(img: np.ndarray, points_mm, colour) -> None:
    cv2.fillPoly(img, [_fixed(points_mm)], colour, lineType=cv2.LINE_AA, shift=4)


def _rect(img: np.ndarray, cx: float, cy: float, w: float, h: float, colour) -> None:
    _poly(img, [(cx - w / 2, cy - h / 2), (cx + w / 2, cy - h / 2), (cx + w / 2, cy + h / 2),
                (cx - w / 2, cy + h / 2)], colour)


def _disc(img: np.ndarray, cx: float, cy: float, d: float, colour) -> None:
    u, v = _hi_xy(cx, cy)
    cv2.circle(img, (int(round(u * 16)), int(round(v * 16))), int(round(d / 2.0 * _HI * 16)), colour, -1,
               cv2.LINE_AA, shift=4)


def _stroke(img: np.ndarray, points_mm, colour, width_mm: float, closed: bool) -> None:
    cv2.polylines(img, [_fixed(points_mm)], closed, colour, thickness=max(1, int(round(width_mm * _HI))),
                  lineType=cv2.LINE_AA, shift=4)


def _shade(colour: Colour, factor: float) -> Colour:
    return tuple(int(max(0, min(255, round(c * factor)))) for c in colour)  # type: ignore[return-value]


def _tint(colour: Colour, towards_white: float) -> Colour:
    return tuple(int(round(c + (255 - c) * towards_white)) for c in colour)  # type: ignore[return-value]


def _part_sprite(truth: PartTruth) -> tuple[np.ndarray, np.ndarray]:
    """Axis-aligned part image (float32 BGR, straight colour) and its coverage (float32 0..1)."""
    hi_w, hi_h = _SPRITE_W * _SS, _SPRITE_H * _SS
    paint = truth.colour_bgr
    canvas = np.empty((hi_h, hi_w, 3), np.uint8)
    canvas[:] = paint          # paint everywhere: anti-aliased edges blend paint with paint, never with black
    alpha = np.zeros((hi_h, hi_w), np.uint8)
    _poly(alpha, _BODY, 255)

    px, py, pw, ph = _PANEL
    panel = [(px - pw / 2, py - ph / 2), (px + pw / 2, py - ph / 2), (px + pw / 2, py + ph / 2),
             (px - pw / 2, py + ph / 2)]
    _stroke(canvas, panel, _shade(paint, 0.72), 0.6, closed=True)
    if truth.scratch_mm is not None:
        _stroke(canvas, truth.scratch_mm, (205, 205, 207), 0.5, closed=False)

    for clip_id, cx, cy in _CLIPS:
        if clip_id == truth.missing_clip:
            _rect(canvas, cx, cy, 10.0 + 1.0, 6.0 + 1.0, _shade(paint, 0.55))
            _rect(canvas, cx, cy, 10.0, 6.0, (20, 20, 21))
        else:
            _rect(canvas, cx, cy, _CLIP_W, _CLIP_H, (110, 110, 112))
            _rect(canvas, cx, cy, _CLIP_W - 1.0, _CLIP_H - 1.0, (204, 204, 206))
            _rect(canvas, cx, cy, 8.0, 2.0, (60, 60, 62))

    hx, hy = _HOLE
    if truth.plugged:
        _disc(canvas, hx, hy, _FLANGE_D, (82, 82, 84))
        _disc(canvas, hx, hy, _CAP_D, (100, 100, 102))
        _disc(canvas, hx - 1.6, hy - 1.6, 2.4, (150, 150, 152))
    else:
        _disc(canvas, hx, hy, _HOLE_D + 0.8, _shade(paint, 0.55))
        _disc(canvas, hx, hy, _HOLE_D, (16, 16, 17))

    if truth.label_text is not None:
        lx, ly, lw, lh = _LABEL
        _rect(canvas, lx, ly, lw, lh, (190, 192, 192))
        _rect(canvas, lx, ly, lw - 0.6, lh - 0.6, (236, 240, 240))
        _paste_code(canvas, truth.label_text, lx, ly)

    _stroke(canvas, _BODY, _tint(paint, 0.25), 1.2, closed=True)

    sprite = cv2.resize(canvas, (_SPRITE_W, _SPRITE_H), interpolation=cv2.INTER_AREA).astype(np.float32)
    cover = cv2.resize(alpha, (_SPRITE_W, _SPRITE_H), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
    return sprite, cover


def _paste_code(canvas: np.ndarray, text: str, cx_mm: float, cy_mm: float) -> None:
    """Draw the Data Matrix (quiet zone included) centred on (cx, cy) with module-aligned pixels."""
    modules = _datamatrix_modules(text)
    rows, cols = modules.shape
    module_mm = min(_MODULE_MM, _CODE_MAX_MM / max(rows, cols))
    width, height = int(round(cols * module_mm * _HI)), int(round(rows * module_mm * _HI))
    dark = cv2.resize(modules.astype(np.uint8), (width, height), interpolation=cv2.INTER_NEAREST).astype(bool)
    left, top = _hi_xy(cx_mm - cols * module_mm / 2.0, cy_mm - rows * module_mm / 2.0)
    x0, y0 = int(round(left + 0.5)), int(round(top + 0.5))
    region = canvas[y0:y0 + height, x0:x0 + width]
    region[:] = (236, 240, 240)
    region[dark[:region.shape[0], :region.shape[1]]] = (34, 32, 32)


@lru_cache(maxsize=512)
def _datamatrix_modules(text: str) -> np.ndarray:
    """Module matrix (True = dark) of a square ECC200 symbol including its 1-module quiet zone."""
    barcode = zxingcpp.create_barcode(text, zxingcpp.BarcodeFormat.DataMatrix, force_square=True)
    bitmap = np.asarray(barcode.to_image(scale=1, add_quiet_zones=True), dtype=np.uint8)
    if bitmap.ndim != 2 or bitmap.size == 0:
        raise RuntimeError(f"zxing-cpp returned an unexpected bitmap {bitmap.shape} for {text!r}")
    modules = bitmap < 128
    modules.setflags(write=False)
    return modules


def _sprite_to_image(pose: Pose2D) -> np.ndarray:
    """2 x 3 affine: sprite pixel -> image pixel (sprite pixel u = (x_mm - x0) * px_per_mm)."""
    c, s = math.cos(pose.theta), math.sin(pose.theta)
    rot = np.array([[c, -s], [s, c]], np.float64)
    offset = pose.scale * (rot @ np.array([_X0, _Y0], np.float64)) + np.array([pose.x, pose.y], np.float64)
    return np.hstack([rot * (pose.scale / PX_PER_MM), offset[:, None]])


@lru_cache(maxsize=8)
def _nest(w: int, h: int) -> np.ndarray:
    """Static nest plate (float32 BGR): plate, pocket groove around the nominal outline and two pins."""
    plate = np.empty((h, w, 3), np.float32)
    plate[:] = (38.0, 36.0, 34.0)
    pose = nominal_pose((w, h))
    body = np.zeros((h, w), np.uint8)
    pts = np.round(pose.apply(np.asarray(_BODY)) * 16.0).astype(np.int32).reshape(-1, 1, 2)
    cv2.fillPoly(body, [pts], 255, lineType=cv2.LINE_8, shift=4)

    def grown(mm: float) -> np.ndarray:
        r = int(round(mm * PX_PER_MM))
        return cv2.dilate(body, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1)))

    groove = (grown(3.0) > 0) & ~(grown(1.5) > 0)
    plate[groove] = (26.0, 25.0, 24.0)
    for x_mm, y_mm in _PINS_MM:
        cx, cy = pose.apply([[x_mm, y_mm]])[0]
        centre = (int(round(cx * 16)), int(round(cy * 16)))
        cv2.circle(plate, centre, int(round(_PIN_D / 2 * PX_PER_MM * 16)), (88.0, 88.0, 92.0), -1, cv2.LINE_AA, 4)
        cv2.circle(plate, (centre[0] - 16 * 3, centre[1] - 16 * 3), int(round(1.0 * PX_PER_MM * 16)),
                   (150.0, 150.0, 155.0), -1, cv2.LINE_AA, 4)
    plate.setflags(write=False)
    return plate


@lru_cache(maxsize=8)
def _vignette(w: int, h: int) -> np.ndarray:
    """Radial illumination fall-off: 1.0 in the centre, 0.88 in the corners."""
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    cx, cy = (w - 1) / 2.0, (h - 1) / 2.0
    r2 = ((xx - cx) ** 2 + (yy - cy) ** 2) / np.float32(cx * cx + cy * cy)
    v = (1.0 - 0.12 * r2).astype(np.float32)
    v.setflags(write=False)
    return v
