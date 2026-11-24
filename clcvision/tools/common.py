"""Shared building blocks for every inspection tool (lane N2).

Why one kit: PLC reason codes, operator texts, ROI rules, image-format handling and limit judgement must
mean exactly the same thing for every check, otherwise a technician cannot trust a reason code across
tools. A tool implements only 'evaluate'; everything at the boundary lives here.

Reason codes (per tool, 1..99; the executor reports 'tool index * 100 + reason'):

* 1..19  - a judged value is outside its limits; code = 1-based position of the value in VALUES.
* 20..89 - tool-specific findings (not found, unreadable, wrong colour ...), listed in each tool.
* 90..99 - common conditions, see COMMON_REASONS.

Image conventions: frames are Mono8, Mono16 or BGR8. Grey values are always expressed on the 0..255
scale so thresholds keep their meaning when a station moves from Mono8 to Mono16 (uint16 frames are
treated as MSB-aligned full scale, grey = value / 257). Coordinates are pixel-centred (lane 12 s3.5).
"""
from __future__ import annotations

import math
import numbers
from dataclasses import dataclass, replace
from typing import Any, ClassVar, Iterable

import cv2
import numpy as np

from ..model.geometry import Pose2D, bounding_box, roi_mask
from ..model.program import Limits, ROISpec, ToolSpec
from ..model.results import Overlay, ToolResult
from ..model.status import ToolStatus
from .base import ToolContext, register

R_ROI_OUTSIDE = 90
R_ROI_EMPTY = 91
R_IMAGE = 92
R_PARAM = 93
R_NOT_TAUGHT = 94
R_NO_IMAGE = 95
R_CONFIG = 96
R_FIXTURE_NOT_OK = 97
R_BUDGET = 98
R_EXCEPTION = 99

COMMON_REASONS: dict[int, tuple[str, str]] = {
    R_ROI_OUTSIDE: ("ROI outside image",
                    "Check part seating and the fixture; keep the ROI at least 90 % inside the field of view."),
    R_ROI_EMPTY: ("ROI empty", "Draw an ROI with a non-zero size."),
    R_IMAGE: ("Unsupported image", "Use Mono8, Mono16 or BGR8 frames (colour tools need BGR8)."),
    R_PARAM: ("Invalid tool parameter or limit", "Correct the tool settings in the program editor."),
    R_NOT_TAUGHT: ("Tool not taught", "Teach the tool on known-good parts and save the program."),
    R_NO_IMAGE: ("No image for the camera role", "Check the camera binding and trigger for this role."),
    R_CONFIG: ("Program configuration error", "Fix the fixture reference / tool ids in the program editor."),
    R_FIXTURE_NOT_OK: ("Not executed: fixture tool not OK",
                       "Fix the locating tool first (part present and seated?)."),
    R_BUDGET: ("Not executed: cycle-time budget exceeded",
               "Reduce ROI sizes or tool count, or raise the program's cycle-time budget."),
    R_EXCEPTION: ("Unexpected tool failure", "Save the image and report the message to vision engineering."),
}

TOOL_CLASSES: dict[str, type["BaseTool"]] = {}


class ParamError(ValueError):
    """A tool parameter or limit is invalid. The tool reports ERROR / reason 93 (fail closed)."""


class ToolFailure(Exception):
    """Raised inside 'evaluate' to end the tool with NG or ERROR and a reason code.

    Values, overlays and the pose collected before the failure are still reported (diagnostics)."""

    def __init__(self, status: ToolStatus, reason: int, detail: str = "") -> None:
        super().__init__(detail)
        self.status = status
        self.reason = reason
        self.detail = detail


# --------------------------------------------------------------------------------------------- schema
@dataclass(frozen=True)
class ParamSpec:
    """One user-editable parameter. type: float | int | bool | str | enum | str_list | float_list."""
    name: str
    type: str
    default: Any
    description: str
    unit: str = ""
    choices: tuple[str, ...] = ()
    minimum: float | None = None
    maximum: float | None = None
    nullable: bool = False
    length: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "type": self.type, "default": self.default, "description": self.description,
                "unit": self.unit, "choices": list(self.choices), "min": self.minimum, "max": self.maximum,
                "nullable": self.nullable, "length": self.length}

    def coerce(self, value: Any) -> Any:
        """Validated, normalised value. Raises ParamError (never guesses: a typo must not run silently)."""
        if value is None:
            if self.nullable:
                return None
            raise ParamError(f"parameter '{self.name}' needs a value")
        kind = self.type
        if kind == "float":
            return self._bounded(self._number(value))
        if kind == "int":
            number = self._number(value)
            if not number.is_integer():
                raise ParamError(f"parameter '{self.name}' must be a whole number, got {value!r}")
            return int(self._bounded(number))
        if kind == "bool":
            if not isinstance(value, (bool, np.bool_)):
                raise ParamError(f"parameter '{self.name}' must be true or false, got {value!r}")
            return bool(value)
        if kind == "str":
            if not isinstance(value, str):
                raise ParamError(f"parameter '{self.name}' must be text, got {value!r}")
            return value
        if kind == "enum":
            if not isinstance(value, str) or value not in self.choices:
                raise ParamError(f"parameter '{self.name}' must be one of {list(self.choices)}, got {value!r}")
            return value
        if kind == "str_list":
            if isinstance(value, str) or not isinstance(value, (list, tuple)) \
                    or not all(isinstance(v, str) for v in value):
                raise ParamError(f"parameter '{self.name}' must be a list of text, got {value!r}")
            bad = [v for v in value if self.choices and v not in self.choices]
            if bad:
                raise ParamError(f"parameter '{self.name}': {bad} not in {list(self.choices)}")
            return list(value)
        if kind == "float_list":
            if isinstance(value, str) or not isinstance(value, (list, tuple)):
                raise ParamError(f"parameter '{self.name}' must be a list of numbers, got {value!r}")
            items = [self._bounded(self._number(v)) for v in value]
            if self.length is not None and len(items) != self.length:
                raise ParamError(f"parameter '{self.name}' needs exactly {self.length} numbers")
            return items
        raise ParamError(f"parameter '{self.name}' has unsupported schema type {kind!r}")

    def _number(self, value: Any) -> float:
        if isinstance(value, (bool, np.bool_)) or not isinstance(value, numbers.Real):
            raise ParamError(f"parameter '{self.name}' must be a number, got {value!r}")
        number = float(value)
        if not math.isfinite(number):
            raise ParamError(f"parameter '{self.name}' must be finite, got {value!r}")
        return number

    def _bounded(self, number: float) -> float:
        if self.minimum is not None and number < self.minimum:
            raise ParamError(f"parameter '{self.name}' = {number:g} is below the minimum {self.minimum:g}")
        if self.maximum is not None and number > self.maximum:
            raise ParamError(f"parameter '{self.name}' = {number:g} is above the maximum {self.maximum:g}")
        return number


@dataclass(frozen=True)
class ValueSpec:
    """One reported value. teach says which limits teach derives ("both" | "lo" | "hi" | None).

    Teach half-width = max(4 sigma, rel x |mean|, floor) (lane brief); rel is 0 where a percentage of
    the value is meaningless (positions, counts)."""
    name: str
    unit: str
    description: str
    numeric: bool = True
    teach: str | None = None
    floor: float = 0.0
    rel: float = 0.15
    action: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "unit": self.unit, "description": self.description, "numeric": self.numeric,
                "teach": self.teach}


def parse_params(raw: dict[str, Any], schema: Iterable[ParamSpec]) -> dict[str, Any]:
    """Defaults filled in, every value validated; unknown keys are an error (a typo must not run)."""
    specs = {p.name: p for p in schema}
    unknown = sorted(set(raw) - set(specs))
    if unknown:
        raise ParamError(f"unknown parameter(s) {unknown}; allowed: {sorted(specs)}")
    return {name: p.coerce(raw[name] if name in raw else p.default) for name, p in specs.items()}


def describe_limits(lim: Limits) -> str:
    if lim.lo is not None and lim.hi is not None:
        return f"[{lim.lo:.4g}, {lim.hi:.4g}]"
    if lim.lo is not None:
        return f">= {lim.lo:.4g}"
    if lim.hi is not None:
        return f"<= {lim.hi:.4g}"
    return "(no bound)"


def to_jsonable(value: Any) -> Any:
    """Python scalars only (results go to JSON, SQLite and the PLC); NaN/inf become None (Nil)."""
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, (float, np.floating)):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, (list, tuple)):
        return [to_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    return value


# ---------------------------------------------------------------------------------------------- image
class FrameImage:
    """Validated view of the frame; crops are converted on demand so tools touch only their ROI."""

    def __init__(self, image: Any) -> None:
        if not isinstance(image, np.ndarray):
            raise ToolFailure(ToolStatus.ERROR, R_IMAGE, f"image is {type(image).__name__}, not an array")
        img = image[:, :, 0] if image.ndim == 3 and image.shape[2] == 1 else image
        if img.ndim == 2 and img.dtype in (np.uint8, np.uint16):
            self.color = False
        elif img.ndim == 3 and img.shape[2] == 3 and img.dtype == np.uint8:
            self.color = True
        else:
            raise ToolFailure(ToolStatus.ERROR, R_IMAGE, f"unsupported frame {img.dtype} {img.shape}")
        if img.shape[0] < 2 or img.shape[1] < 2:
            raise ToolFailure(ToolStatus.ERROR, R_IMAGE, f"frame too small {img.shape}")
        self.image = img
        self.height, self.width = int(img.shape[0]), int(img.shape[1])
        self.shape = (self.height, self.width)

    def _crop(self, box: tuple[int, int, int, int] | None) -> np.ndarray:
        if box is None:
            return self.image
        x0, y0, x1, y1 = box
        return self.image[y0:y1, x0:x1]

    def gray(self, box: tuple[int, int, int, int] | None = None) -> np.ndarray:
        """float32 grey on the 0..255 scale (no rounding: sub-pixel tools need the fractions)."""
        crop = self._crop(box)
        if self.color:
            return cv2.cvtColor(crop.astype(np.float32), cv2.COLOR_BGR2GRAY)
        if crop.dtype == np.uint16:
            return crop.astype(np.float32) * np.float32(1.0 / 257.0)
        return crop.astype(np.float32)

    def gray_u8(self, box: tuple[int, int, int, int] | None = None) -> np.ndarray:
        crop = self._crop(box)
        if self.color:
            return cv2.cvtColor(np.ascontiguousarray(crop), cv2.COLOR_BGR2GRAY)
        if crop.dtype == np.uint16:
            return (crop.astype(np.float32) * np.float32(1.0 / 257.0) + 0.5).astype(np.uint8)
        return np.ascontiguousarray(crop)

    def bgr(self, box: tuple[int, int, int, int] | None = None) -> np.ndarray:
        if not self.color:
            raise ToolFailure(ToolStatus.ERROR, R_IMAGE, "this tool needs a colour (BGR8) frame")
        return np.ascontiguousarray(self._crop(box))


# ------------------------------------------------------------------------------------------------ ROI
def polygon_area(poly: np.ndarray) -> float:
    p = np.asarray(poly, np.float64).reshape(-1, 2)
    if len(p) < 3:
        return 0.0
    x, y = p[:, 0], p[:, 1]
    return float(abs(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))) / 2.0)


def clip_polygon(poly: np.ndarray, x0: float, y0: float, x1: float, y1: float) -> np.ndarray:
    """Sutherland-Hodgman clip against an axis-aligned rectangle; area-exact for any simple polygon."""
    pts = [(float(x), float(y)) for x, y in np.asarray(poly, np.float64).reshape(-1, 2)]
    for axis, bound, keep_greater in ((0, x0, True), (0, x1, False), (1, y0, True), (1, y1, False)):
        if not pts:
            break
        out: list[tuple[float, float]] = []
        prev = pts[-1]
        prev_in = prev[axis] >= bound if keep_greater else prev[axis] <= bound
        for cur in pts:
            cur_in = cur[axis] >= bound if keep_greater else cur[axis] <= bound
            if cur_in != prev_in:
                t = (bound - prev[axis]) / (cur[axis] - prev[axis])
                out.append((prev[0] + t * (cur[0] - prev[0]), prev[1] + t * (cur[1] - prev[1])))
            if cur_in:
                out.append(cur)
            prev, prev_in = cur, cur_in
        pts = out
    return np.asarray(pts, np.float64).reshape(-1, 2)


@dataclass(frozen=True)
class RoiRegion:
    polygon: np.ndarray                 # (N, 2) image px, pixel-centred
    box: tuple[int, int, int, int]      # x0, y0, x1, y1 (exclusive), clipped to the image
    mask: np.ndarray                    # uint8 0/255, shape of the box
    pixels: int


def roi_polygon(roi: ROISpec, pose: Pose2D) -> np.ndarray:
    if roi.shape == "polygon" and len(roi.points) < 3:
        raise ToolFailure(ToolStatus.ERROR, R_ROI_EMPTY, "polygon ROI needs at least 3 points")
    poly = np.asarray(roi.to_geometry().polygon_px(pose), np.float64)
    if not np.all(np.isfinite(poly)):
        raise ToolFailure(ToolStatus.ERROR, R_ROI_EMPTY, "ROI geometry is not finite")
    return poly


def region_from_polygon(poly: np.ndarray, shape: tuple[int, int]) -> RoiRegion:
    """Applies the common ROI rules: empty -> ERROR 91; less than 90 % inside the image -> ERROR 90."""
    h, w = shape
    area = polygon_area(poly)
    if not math.isfinite(area) or area < 0.5:
        raise ToolFailure(ToolStatus.ERROR, R_ROI_EMPTY, f"ROI area {area:.2f} px2")
    inside = polygon_area(clip_polygon(poly, -0.5, -0.5, w - 0.5, h - 0.5)) / area
    if inside < 0.9:
        raise ToolFailure(ToolStatus.ERROR, R_ROI_OUTSIDE, f"only {inside * 100:.0f} % of the ROI is inside the image")
    x0, y0, x1, y1 = bounding_box(poly, shape)
    if x1 <= x0 or y1 <= y0:
        raise ToolFailure(ToolStatus.ERROR, R_ROI_EMPTY, "ROI covers no pixel")
    mask = roi_mask((y1 - y0, x1 - x0), poly - np.array([x0, y0], np.float64))
    pixels = int(cv2.countNonZero(mask))
    if pixels == 0:
        raise ToolFailure(ToolStatus.ERROR, R_ROI_EMPTY, "ROI covers no pixel centre")
    return RoiRegion(poly, (x0, y0, x1, y1), mask, pixels)


@dataclass(frozen=True)
class LocalFrame:
    """ROI-local frame in part mm: centre, size, angle (deg, clockwise) and the outline around the centre."""
    cx: float
    cy: float
    w: float
    h: float
    angle_deg: float
    outline: np.ndarray


def local_frame(roi: ROISpec) -> LocalFrame:
    if roi.shape == "rect":
        if roi.w <= 0 or roi.h <= 0:
            raise ToolFailure(ToolStatus.ERROR, R_ROI_EMPTY, f"rect ROI {roi.w:g} x {roi.h:g} mm")
        hw, hh = roi.w / 2.0, roi.h / 2.0
        outline = np.array([[-hw, -hh], [hw, -hh], [hw, hh], [-hw, hh]], np.float64)
        return LocalFrame(roi.cx, roi.cy, roi.w, roi.h, roi.angle_deg, outline)
    if roi.shape == "circle":
        if roi.r <= 0:
            raise ToolFailure(ToolStatus.ERROR, R_ROI_EMPTY, f"circle ROI radius {roi.r:g} mm")
        a = np.linspace(0.0, 2.0 * math.pi, 72, endpoint=False)
        outline = np.stack([roi.r * np.cos(a), roi.r * np.sin(a)], axis=1)
        return LocalFrame(roi.cx, roi.cy, 2.0 * roi.r, 2.0 * roi.r, 0.0, outline)
    pts = np.asarray(roi.points, np.float64).reshape(-1, 2)
    if len(pts) < 3:
        raise ToolFailure(ToolStatus.ERROR, R_ROI_EMPTY, "polygon ROI needs at least 3 points")
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    if float((hi - lo).min()) <= 0:
        raise ToolFailure(ToolStatus.ERROR, R_ROI_EMPTY, "polygon ROI has no area")
    c = (lo + hi) / 2.0
    return LocalFrame(float(c[0]), float(c[1]), float(hi[0] - lo[0]), float(hi[1] - lo[1]), 0.0, pts - c)


def canonical_to_image(frame: LocalFrame, pose: Pose2D, rows: int, cols: int) -> np.ndarray:
    """2x3 matrix: canonical sample (col, row) -> image px. Samples sit at the centres of a cols x rows grid."""
    sx, sy = frame.w / cols, frame.h / rows
    d = np.array([[sx, 0.0, -frame.w / 2.0 + 0.5 * sx], [0.0, sy, -frame.h / 2.0 + 0.5 * sy], [0, 0, 1.0]])
    a = math.radians(frame.angle_deg)
    c, s = math.cos(a), math.sin(a)
    r = np.array([[c, -s, frame.cx], [s, c, frame.cy], [0, 0, 1.0]])
    p = np.vstack([pose.matrix(), [0.0, 0.0, 1.0]])
    return (p @ r @ d)[:2]


@dataclass(frozen=True)
class CanonicalPatch:
    """The ROI resampled upright (bilinear on float32): x along the ROI x axis, y along its y axis."""
    gray: np.ndarray            # float32 (rows, cols), grey 0..255
    mask: np.ndarray            # uint8 0/255 (rows, cols): sample lies inside the ROI shape
    to_image: np.ndarray        # 2x3 canonical (col, row) -> image px
    step_mm: tuple[float, float]
    frame: LocalFrame

    def image_points(self, cols_rows: np.ndarray) -> np.ndarray:
        p = np.asarray(cols_rows, np.float64).reshape(-1, 2)
        return p @ self.to_image[:, :2].T + self.to_image[:, 2]


def canonical_shape(frame: LocalFrame, px_per_mm: float) -> tuple[int, int]:
    return max(1, int(round(frame.h * px_per_mm))), max(2, int(round(frame.w * px_per_mm)))


def sample_canonical(img: FrameImage, roi: ROISpec, pose: Pose2D,
                     shape: tuple[int, int] | None = None) -> CanonicalPatch:
    """Transform the ROI, not the image (lane 05 s4.1): only the ROI footprint is converted and warped."""
    frame = local_frame(roi)
    rows, cols = shape or canonical_shape(frame, pose.scale)
    a = canonical_to_image(frame, pose, rows, cols)
    corners = np.array([[-0.5, -0.5], [cols - 0.5, -0.5], [cols - 0.5, rows - 0.5], [-0.5, rows - 0.5]])
    foot = corners @ a[:, :2].T + a[:, 2]
    x0 = max(0, int(math.floor(foot[:, 0].min())) - 2)
    y0 = max(0, int(math.floor(foot[:, 1].min())) - 2)
    x1 = min(img.width, int(math.ceil(foot[:, 0].max())) + 3)
    y1 = min(img.height, int(math.ceil(foot[:, 1].max())) + 3)
    if x1 - x0 < 2 or y1 - y0 < 2:
        raise ToolFailure(ToolStatus.ERROR, R_ROI_OUTSIDE, "ROI footprint is outside the image")
    src = img.gray((x0, y0, x1, y1))
    shifted = a.copy()
    shifted[0, 2] -= x0
    shifted[1, 2] -= y0
    gray = cv2.warpAffine(src, shifted, (cols, rows), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                          borderMode=cv2.BORDER_REPLICATE)
    sx, sy = frame.w / cols, frame.h / rows
    if roi.shape == "rect":
        mask = np.full((rows, cols), 255, np.uint8)
    else:
        outline = (frame.outline + np.array([frame.w / 2.0, frame.h / 2.0])) / np.array([sx, sy]) - 0.5
        mask = roi_mask((rows, cols), outline)
    return CanonicalPatch(gray, mask, a, (sx, sy), frame)


def binarize(gray: np.ndarray, mask: np.ndarray, polarity: str, mode: str, threshold: float,
             min_contrast: float) -> tuple[np.ndarray, float | None]:
    """0/255 foreground inside the mask. Returns (binary, level); level None = no contrast (nothing found).

    Otsu is fail-closed: when the two Otsu classes differ by less than min_contrast grey levels the
    ROI is uniform (e.g. part missing) and nothing is foreground, instead of splitting noise into blobs."""
    inside = mask > 0
    values = gray[inside]
    if values.size == 0:
        return np.zeros(gray.shape, np.uint8), None
    if mode == "otsu":
        u8 = np.clip(values + 0.5, 0, 255).astype(np.uint8).reshape(-1, 1)
        t, _ = cv2.threshold(u8, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        level = float(t) + 0.5
        lo, hi = values[values < level], values[values >= level]
        if lo.size == 0 or hi.size == 0 or float(hi.mean() - lo.mean()) < min_contrast:
            return np.zeros(gray.shape, np.uint8), None
    else:
        level = float(threshold)
    fg = gray >= level if polarity == "bright" else gray < level
    return ((fg & inside).astype(np.uint8)) * 255, level


# ----------------------------------------------------------------------------------------- tool base
class ResultBuilder:
    """Collects values, overlays and the pose while a tool evaluates."""

    def __init__(self, spec: ToolSpec) -> None:
        self.spec = spec
        self.values: dict[str, Any] = {}
        self.pose: Pose2D | None = None
        self._overlays: list[tuple[Overlay, bool]] = []

    def set(self, name: str, value: Any) -> None:
        self.values[name] = to_jsonable(value)

    def draw(self, kind: str, points: Any, label: str = "", style: str | None = None) -> None:
        """Overlay in image px. style None = follows the verdict (ok / ng); else "warn" or "info"."""
        pts = np.asarray(points, np.float64).reshape(-1, 2)
        overlay = Overlay(kind, [[float(x), float(y)] for x, y in pts], label, style or "ok")
        self._overlays.append((overlay, style is None))

    def result(self, status: ToolStatus, reason: int | None = None, message: str = "",
               action: str = "") -> ToolResult:
        verdict = "ok" if status == ToolStatus.OK else "ng"
        overlays = [replace(o, style=verdict) if follows else o for o, follows in self._overlays]
        return ToolResult(tool_id=self.spec.id, status=status, values=dict(self.values), reason=reason,
                          message=message, action=action, gating=self.spec.gating, pose=self.pose,
                          overlays=overlays)


class BaseTool:
    """Base for every lane-N2 tool: parameter parsing, limit judgement, reason texts, fail-closed errors."""

    TYPE: ClassVar[str] = ""
    LABEL: ClassVar[str] = ""
    CATEGORY: ClassVar[str] = ""
    DESCRIPTION: ClassVar[str] = ""
    PARAMS: ClassVar[tuple[ParamSpec, ...]] = ()
    VALUES: ClassVar[tuple[ValueSpec, ...]] = ()
    REASONS: ClassVar[dict[int, tuple[str, str]]] = {}
    DEFAULT_LIMITS: ClassVar[dict[str, Limits]] = {}
    ROI_SHAPES: ClassVar[tuple[str, ...]] = ("rect", "circle", "polygon")
    PROVIDES_POSE: ClassVar[bool] = False
    LIMIT_STATUS: ClassVar[ToolStatus] = ToolStatus.NG     # quality.image overrides: ERROR

    def __init__(self, spec: ToolSpec) -> None:
        self.spec = spec

    def evaluate(self, ctx: ToolContext, img: FrameImage, params: dict[str, Any], out: ResultBuilder) -> None:
        raise NotImplementedError

    def run(self, ctx: ToolContext) -> ToolResult:
        out = ResultBuilder(self.spec)
        try:
            params = parse_params(self.spec.params, self.PARAMS)
            limits = self.effective_limits()
            if self.spec.roi.shape not in self.ROI_SHAPES:
                raise ParamError(f"{self.TYPE} needs a {' or '.join(self.ROI_SHAPES)} ROI, "
                                 f"got {self.spec.roi.shape}")
            self.evaluate(ctx, FrameImage(ctx.image), params, out)
        except ParamError as exc:
            return self.finish(out, ToolStatus.ERROR, R_PARAM, str(exc))
        except ToolFailure as fail:
            return self.finish(out, fail.status, fail.reason, fail.detail)
        failures = self.judge(out.values, limits)
        if failures:
            return self.finish(out, self.LIMIT_STATUS, failures[0][0], "; ".join(d for _, d in failures))
        return out.result(ToolStatus.OK)

    # -- judgement -------------------------------------------------------------------------------
    def effective_limits(self) -> dict[str, Limits]:
        names = {v.name: v for v in self.VALUES}
        merged = dict(self.DEFAULT_LIMITS)
        for name, lim in self.spec.limits.items():
            spec = names.get(name)
            if spec is None:
                raise ParamError(f"limit for unknown value '{name}'; {self.TYPE} reports {sorted(names)}")
            if not spec.numeric:
                raise ParamError(f"value '{name}' is text and cannot carry numeric limits")
            for bound in (lim.lo, lim.hi):
                if bound is not None and not math.isfinite(bound):
                    raise ParamError(f"limit for '{name}' is not finite")
            if lim.lo is not None and lim.hi is not None and lim.lo > lim.hi:
                raise ParamError(f"limit for '{name}' has lo > hi")
            merged[name] = lim
        return merged

    def judge(self, values: dict[str, Any], limits: dict[str, Limits]) -> list[tuple[int, str]]:
        failures: list[tuple[int, str]] = []
        for index, spec in enumerate(self.VALUES, start=1):
            lim = limits.get(spec.name)
            if lim is None:
                continue
            x = values.get(spec.name)
            if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x):
                failures.append((index, f"{spec.name} not measured"))
            elif not lim.check(float(x)):
                unit = f" {spec.unit}" if spec.unit else ""
                failures.append((index, f"{spec.name} = {x:.4g}{unit} outside {describe_limits(lim)}"))
        return failures

    # -- reasons ---------------------------------------------------------------------------------
    @classmethod
    def default_reasons(cls) -> dict[int, tuple[str, str]]:
        reasons: dict[int, tuple[str, str]] = {}
        for index, value in enumerate(cls.VALUES, start=1):
            if value.numeric:
                reasons[index] = (f"{value.name} out of limits", value.action or
                                  "Check the part; if the part is good, review the limits with quality.")
        reasons.update(cls.REASONS)
        reasons.update(COMMON_REASONS)
        return reasons

    def reason_info(self, code: int) -> tuple[str, str]:
        text, action = self.default_reasons().get(code, (f"Reason {code}", ""))
        for custom in self.spec.reasons:          # user wording from the program wins
            if custom.code == code:
                return custom.text or text, custom.action or action
        return text, action

    def finish(self, out: ResultBuilder, status: ToolStatus, reason: int, detail: str) -> ToolResult:
        text, action = self.reason_info(reason)
        message = f"{text}: {detail}" if detail else text
        return out.result(status, reason, message, action)

    # -- schema ----------------------------------------------------------------------------------
    @classmethod
    def describe(cls) -> dict[str, Any]:
        return {
            "type": cls.TYPE, "label": cls.LABEL, "category": cls.CATEGORY, "description": cls.DESCRIPTION,
            "roi_shapes": list(cls.ROI_SHAPES), "provides_pose": cls.PROVIDES_POSE,
            "limit_status": cls.LIMIT_STATUS.name,
            "params": [p.to_dict() for p in cls.PARAMS],
            "values": [v.to_dict() for v in cls.VALUES],
            "default_limits": {k: v.model_dump() for k, v in cls.DEFAULT_LIMITS.items()},
            "reasons": [{"code": c, "text": t, "action": a} for c, (t, a) in sorted(cls.default_reasons().items())],
        }

    # -- helpers for subclasses --------------------------------------------------------------------
    def region(self, ctx: ToolContext, img: FrameImage, out: ResultBuilder, label: str = "") -> RoiRegion:
        """ROI through the fixture pose, checked (empty / outside) and always drawn."""
        poly = roi_polygon(self.spec.roi, ctx.pose)
        out.draw("polygon", poly, label or short_label(self.spec))
        return region_from_polygon(poly, img.shape)


def short_label(spec: Any, limit: int = 28) -> str:
    """A tool's name for its frame on the picture (the id when it has none), cut to limit characters."""
    name = str(getattr(spec, "name", "") or getattr(spec, "id", "") or "")
    return name if len(name) <= limit else name[:limit - 1].rstrip() + "\u2026"


def register_tool(cls: type[BaseTool]) -> type[BaseTool]:
    """Registers the class with the frozen registry (tools.base) and keeps it for tool_types()."""
    if not cls.TYPE:
        raise ValueError(f"{cls.__name__} has no TYPE")
    TOOL_CLASSES[cls.TYPE] = cls
    register(cls.TYPE)(cls)
    return cls
