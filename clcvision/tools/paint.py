"""Named paint catalogue and color.paint - which paint is this part? (added 2026-11-21, lane PAINT-OCR).

Ported from the original station's ideas (quick_inspection.py DEFAULT_COLOR_CATALOG, part_features.identify_paint,
inspection_evidence.edge_color_search, paint_chroma.py), not its code. Its lessons, each handled here:

* Bare plastic is not paint. The original's grey moulded body read as a grey or silver catalogue colour and out-voted
  the real painted lip. Here a catalogue entry can be kind "substrate" (taught bare plastic); spots that look like
  it never vote, and a part that shows only bare plastic is "bare plastic", not a paint.
* Glare. Saturated pixels and specular highlights (brighter AND less colourful than the rest of the spot) are
  dropped before measuring; a spot with too few usable pixels is skipped, never guessed.
* Lighting drift. Optional white / grey reference patch in the same picture (label paper, white tile): its taught
  colour gives per-channel gains in linear RGB (von Kries), so a brighter lamp or a warmer light cancels out.
* Close colours are ambiguous. A nearest colour is not automatically the colour: identification needs a margin to
  the runner-up and a confidence (posterior share x spot agreement); otherwise the answer is "ambiguous".
* Camera colour is not spec colour. The nominal swatches of the original's nine paints are only a starting point;
  entries are taught on this station from OK parts (teach) or from a measured patch (web API).
* Label cross-check. A paint code printed on the label (e.g. 2AW in the Data Matrix payload, read by code.read or
  text.read earlier in the program) must agree with the paint identified on the part.

Catalogue resource (program resources["paints"], also the shared station file served by /api/paints):
{"version": 1, "entries": [{"name": "Half Dome", "code": "A9E", "kind": "paint" | "substrate",
  "refs": [[L, a, b], ...], "tolerance": dE00, "display_hex": "#77736e", "taught": true, "n": 14, "source": "..."}]}
Programs carry their own copy so an approved program never changes when the shared catalogue is edited.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np

from ..model.geometry import Pose2D
from ..model.status import ToolStatus
from .base import ToolContext
from .colorimetry import ciede2000
from .common import (
    R_NOT_TAUGHT,
    BaseTool,
    FrameImage,
    ParamError,
    ParamSpec,
    ResultBuilder,
    ToolFailure,
    ValueSpec,
    region_from_polygon,
    register_tool,
)

KINDS = ("paint", "substrate")
CHECKS = ("must_be", "report", "measure")
MIN_SPOT_PIXELS = 12
DARK_LEVEL = 12               # max channel below this: no colour information (shadow, black hole)
DEFAULT_TOLERANCE = 10.0      # dE00 for an untaught (nominal swatch) entry
MAX_REFS = 6

# The original station's nine approved paints (quick_inspection.DEFAULT_COLOR_CATALOG): display swatches, not
# camera colours - teach each one on this station before relying on it.
ORIGINAL_PAINTS: tuple[tuple[str, str, str], ...] = (
    ("1AW", "Midnight", "#17191b"), ("2AW", "Glacier White", "#f0f1ed"), ("2AS", "High Gloss Black", "#050607"),
    ("5AW", "Forest Green", "#4d5828"), ("A7E", "Esker Silver", "#a9aaa6"), ("9AW", "Launch Green", "#9eaa35"),
    ("A9E", "Half Dome", "#77736e"), ("L8E", "Catalina Blue", "#2586bd"), ("V9G", "Borealis Purple", "#66527b"),
)

R_UNKNOWN = 20
R_WRONG = 21
R_PIXELS = 22
R_AMBIGUOUS = 23
R_BARE = 24
R_LABEL = 25
R_WHITE = 26
R_LABEL_UNVERIFIED = 27


# -------------------------------------------------------------------------------------- colour maths
_SRGB_TO_LINEAR = np.array([c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
                            for c in (np.arange(256) / 255.0)], np.float32)


def linear_bgr(bgr: np.ndarray) -> np.ndarray:
    """uint8 BGR (..., 3) -> linear-light BGR float32 0..1 (sRGB transfer curve removed; a lookup table)."""
    return _SRGB_TO_LINEAR[np.asarray(bgr, np.uint8)]


def linear_to_lab(lin: np.ndarray) -> np.ndarray:
    """Linear BGR float (..., 3) -> L*a*b* (D65). Same scale as colorimetry.bgr_to_lab."""
    arr = np.clip(np.asarray(lin, np.float32), 0.0, 1.0)
    lab = cv2.cvtColor(arr.reshape(-1, 1, 3), cv2.COLOR_LBGR2Lab)
    return lab.reshape(arr.shape[:-1] + (3,))


def lab_to_linear(lab: np.ndarray) -> np.ndarray:
    arr = np.asarray(lab, np.float32)
    lin = cv2.cvtColor(arr.reshape(-1, 1, 3), cv2.COLOR_Lab2LBGR)
    return lin.reshape(arr.shape[:-1] + (3,))


def hex_to_lab(text: str) -> list[float]:
    value = text.strip().lstrip("#")
    if not re.fullmatch(r"[0-9a-fA-F]{6}", value):
        raise ValueError(f"not a #rrggbb colour: {text!r}")
    bgr = np.array([[int(value[i:i + 2], 16) for i in (4, 2, 0)]], np.uint8)
    return [round(float(v), 3) for v in linear_to_lab(linear_bgr(bgr))[0]]


def lab_to_hex(lab: Any) -> str:
    lin = lab_to_linear(np.asarray(lab, np.float32)[None, :])[0]
    srgb = np.where(lin <= 0.0031308, 12.92 * lin, 1.055 * np.power(np.clip(lin, 0, 1), 1 / 2.4) - 0.055)
    b, g, r = (int(round(float(np.clip(v, 0, 1)) * 255)) for v in srgb)
    return f"#{r:02x}{g:02x}{b:02x}"


# ------------------------------------------------------------------------------------------ catalogue
@dataclass
class PaintEntry:
    name: str
    code: str = ""
    kind: str = "paint"
    refs: list[list[float]] = field(default_factory=list)
    tolerance: float = DEFAULT_TOLERANCE
    display_hex: str = ""
    taught: bool = False
    n: int = 0
    source: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "code": self.code, "kind": self.kind,
                "refs": [[round(float(v), 3) for v in r] for r in self.refs], "tolerance": round(float(self.tolerance), 3),
                "display_hex": self.display_hex or (lab_to_hex(self.refs[0]) if self.refs else ""),
                "taught": self.taught, "n": int(self.n), "source": self.source}

    def matches(self, wanted: str) -> bool:
        w = wanted.strip().lower()
        return bool(w) and (w == self.name.lower() or (bool(self.code) and w == self.code.lower()))


def parse_entry(raw: Any) -> PaintEntry:
    """One catalogue entry, validated (raises ValueError with a plain-English message)."""
    if not isinstance(raw, dict):
        raise ValueError(f"catalogue entry must be an object, got {raw!r}")  # noqa: TRY004 (callers catch ValueError)
    name = str(raw.get("name") or "").strip()
    if not name:
        raise ValueError("catalogue entry without a name")
    kind = str(raw.get("kind") or "paint")
    if kind not in KINDS:
        raise ValueError(f"'{name}': kind must be one of {list(KINDS)}")
    refs = raw.get("refs")
    if not refs and raw.get("display_hex"):
        refs = [hex_to_lab(str(raw["display_hex"]))]
    if not refs and all(k in raw for k in ("L", "a", "b")):        # color.id style entry
        refs = [[raw["L"], raw["a"], raw["b"]]]
    if not isinstance(refs, list) or not refs:
        raise ValueError(f"'{name}' has no colour (refs, display_hex or L/a/b)")
    clean: list[list[float]] = []
    for ref in refs:
        if not isinstance(ref, (list, tuple)) or len(ref) != 3:
            raise ValueError(f"'{name}': each ref must be [L, a, b]")
        values = [float(v) for v in ref]
        if not all(math.isfinite(v) for v in values) or not 0.0 <= values[0] <= 100.0:
            raise ValueError(f"'{name}': ref {ref} is not a valid L*a*b* colour")
        clean.append(values)
    tolerance = float(raw.get("tolerance", DEFAULT_TOLERANCE))
    if not math.isfinite(tolerance) or tolerance <= 0:
        raise ValueError(f"'{name}': tolerance must be a positive number")
    return PaintEntry(name, str(raw.get("code") or "").strip(), kind, clean, tolerance, str(raw.get("display_hex") or ""),
                      bool(raw.get("taught", False)), int(raw.get("n", 0) or 0), str(raw.get("source") or ""))


def parse_catalogue(raw: Any) -> list[PaintEntry]:
    """Catalogue JSON ({"entries": [...]} or a bare list) -> entries; names must be unique."""
    items = raw.get("entries") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        raise ValueError("the paint catalogue must be a list of entries")  # noqa: TRY004 (callers catch ValueError)
    entries = [parse_entry(item) for item in items]
    names = [e.name.lower() for e in entries]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        raise ValueError(f"paint names must be unique: {dupes}")
    return entries


def catalogue_json(entries: list[PaintEntry]) -> dict[str, Any]:
    return {"version": 1, "entries": [e.to_dict() for e in entries]}


def default_catalogue() -> list[PaintEntry]:
    """The original station's nine paints as nominal (untaught) entries."""
    return [PaintEntry(name, code, "paint", [hex_to_lab(hx)], DEFAULT_TOLERANCE, hx, False, 0,
                       "nominal swatch from the original station's catalogue - teach on this camera before use")
            for code, name, hx in ORIGINAL_PAINTS]


def tool_catalogue(resources: dict[str, Any]) -> list[PaintEntry]:
    raw = resources.get("paints")
    if not raw:
        raise ToolFailure(ToolStatus.ERROR, R_NOT_TAUGHT, "no paint catalogue in the program - copy the station's "
                                                          "catalogue in or teach the paints")
    try:
        entries = parse_catalogue(raw)
    except ValueError as exc:
        raise ToolFailure(ToolStatus.ERROR, R_NOT_TAUGHT, f"paint catalogue is invalid: {exc}") from exc
    if not any(e.kind == "paint" for e in entries):
        raise ToolFailure(ToolStatus.ERROR, R_NOT_TAUGHT, "the paint catalogue has no paints")
    return entries


def reduce_refs(labs: np.ndarray, max_refs: int = MAX_REFS) -> np.ndarray:
    """At most max_refs representative colours: the medoid, then farthest-point picks (keeps the spread of the
    taught lighting / exposure range without storing every image)."""
    labs = np.asarray(labs, np.float64).reshape(-1, 3)
    if len(labs) <= max_refs:
        return labs
    d = ciede2000(labs[:, None, :], labs[None, :, :])
    picks = [int(np.argmin(d.sum(axis=1)))]
    while len(picks) < max_refs:
        picks.append(int(np.argmax(d[:, picks].min(axis=1))))
    return labs[picks]


def teach_entry(entries: list[PaintEntry], name: str, labs: np.ndarray, code: str = "", kind: str = "paint",
                append: bool = False, source: str = "", min_margin: float = 2.0) -> tuple[list[PaintEntry], dict[str, Any]]:
    """Add / update one entry from measured colours (one L*a*b* per OK image or patch).

    Tolerance = max(4, 1.5 x spread + 2) dE00 (spread = largest dE00 of a taught colour from their mean), at most 20:
    wide enough for the taught variation, and it is reported so a too-wide entry is visible. Returns the new list
    (copied, never mutated) and a report with warnings about neighbours that become hard to tell apart."""
    labs = np.asarray(labs, np.float64).reshape(-1, 3)
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {list(KINDS)}")
    if len(labs) == 0 or not np.all(np.isfinite(labs)):
        raise ValueError("no valid measured colour to teach")
    out = [PaintEntry(**{**e.__dict__, "refs": [list(r) for r in e.refs]}) for e in entries]
    index = next((i for i, e in enumerate(out) if e.name.lower() == name.strip().lower()), None)
    old = out[index] if index is not None else None
    count = len(labs)
    if append and old is not None and old.taught:
        count += old.n                                  # stored refs are a reduced set: count what was measured
        labs = np.vstack([np.asarray(old.refs, np.float64), labs])
    mean = labs.mean(axis=0)
    spread = float(ciede2000(labs, mean[None, :]).max())
    tolerance = float(np.clip(max(4.0, 1.5 * spread + 2.0), 4.0, 20.0))
    refs = reduce_refs(labs)
    entry = PaintEntry(name.strip(), (code or (old.code if old else "")).strip(), kind,
                       [[round(float(v), 3) for v in r] for r in refs], round(tolerance, 3),
                       old.display_hex if old and old.display_hex else lab_to_hex(mean), True,
                       int(count), source)
    if index is None:
        out.append(entry)
    else:
        out[index] = entry
    warnings: list[str] = []
    for other in out:
        if other is entry:
            continue
        d = float(ciede2000(np.asarray(entry.refs)[:, None, :], np.asarray(other.refs)[None, :, :]).min())
        if d < max(entry.tolerance, other.tolerance) + min_margin:
            warnings.append(f"'{other.name}' is only {d:.1f} dE00 from '{entry.name}' on this camera: parts may be "
                            "reported as ambiguous between them.")
    if spread > 8.0:
        warnings.append(f"The taught colours spread {spread:.1f} dE00: check the light and that every spot is on paint.")
    report = {"name": entry.name, "lab_mean": [round(float(v), 3) for v in mean], "spread_de": round(spread, 3),
              "tolerance": entry.tolerance, "n": entry.n, "refs": entry.refs, "warnings": warnings}
    return out, report


# ----------------------------------------------------------------------------------------- measuring
def usable_lab(bgr: np.ndarray, glare_level: int, gains: np.ndarray | None) -> tuple[np.ndarray, int, int]:
    """L*a*b* of the usable pixels of one spot, with (glare_px, dark_px) counts.

    Dropped: clipped pixels (any channel >= glare_level), too-dark pixels, and specular highlights - pixels much
    brighter than the spot (L* > median + max(6, 3 robust sigma)) that are also less colourful than its median.
    Lighting gains (linear BGR) are applied before L*a*b*."""
    px = np.asarray(bgr, np.uint8).reshape(-1, 3)
    clipped = px.max(axis=1) >= glare_level
    dark = px.max(axis=1) < DARK_LEVEL
    keep = px[~clipped & ~dark]
    if keep.shape[0] == 0:
        return np.zeros((0, 3), np.float32), int(clipped.sum()), int(dark.sum())
    lin = linear_bgr(keep)
    if gains is not None:
        lin = lin * gains.astype(np.float32)
    lab = linear_to_lab(lin)
    lum = lab[:, 0]
    med = float(np.median(lum))
    mad = float(np.median(np.abs(lum - med))) * 1.4826
    chroma = np.hypot(lab[:, 1], lab[:, 2])
    specular = (lum > med + max(6.0, 3.0 * mad)) & (chroma <= float(np.median(chroma)))
    return lab[~specular], int(clipped.sum() + specular.sum()), int(dark.sum())


@dataclass
class Spot:
    centre: tuple[float, float]
    outline: np.ndarray
    lab: np.ndarray | None
    used: int
    glare: int
    nearest: str = ""
    kind: str = ""


@dataclass
class Ranked:
    entry: PaintEntry
    de: float


def rank(lab: np.ndarray, entries: list[PaintEntry], k_l: float = 1.0) -> list[Ranked]:
    """Catalogue entries by dE00 to lab (each entry: its nearest reference), nearest first."""
    out = []
    for e in entries:
        de = float(ciede2000(np.asarray(lab, np.float64)[None, :], np.asarray(e.refs, np.float64), k_l=k_l).min())
        out.append(Ranked(e, de))
    out.sort(key=lambda r: r.de)
    return out


def posterior(ranked: list[Ranked]) -> float:
    """Share of the best entry among all, with a Gaussian likelihood per entry (sigma = tolerance / 2). Two
    entries at similar distance share the probability, so a close runner-up lowers the confidence."""
    if not ranked:
        return 0.0
    logs = np.array([-0.5 * (r.de / max(r.entry.tolerance / 2.0, 1e-6)) ** 2 for r in ranked])
    w = np.exp(logs - logs.max())
    return float(w[0] / w.sum())


def white_gains(bgr: np.ndarray, white_lab: list[float], glare_level: int) -> tuple[np.ndarray, np.ndarray]:
    """Per-channel linear gains that bring the measured reference patch to its taught colour, and the patch's
    measured (uncorrected) L*a*b*. Raises ToolFailure 26 when the patch is unusable."""
    px = np.asarray(bgr, np.uint8).reshape(-1, 3)
    if px.shape[0] < MIN_SPOT_PIXELS:
        raise ToolFailure(ToolStatus.ERROR, R_WHITE, "white reference patch is too small")
    clipped = px.max(axis=1) >= glare_level
    if clipped.mean() > 0.3:
        raise ToolFailure(ToolStatus.ERROR, R_WHITE, f"{100 * clipped.mean():.0f} % of the white reference is "
                                                     "overexposed: lower the exposure or move the patch")
    lin = np.median(linear_bgr(px[~clipped]), axis=0)
    if float(lin.min()) < 0.02:
        raise ToolFailure(ToolStatus.ERROR, R_WHITE, "white reference patch is too dark to correct the light")
    ref = lab_to_linear(np.asarray(white_lab, np.float32)[None, :])[0]
    gains = np.clip(ref / lin, 0.33, 3.0)
    return gains, linear_to_lab(lin[None, :])[0]


def _part_polygon(pose: Pose2D, cx: float, cy: float, w: float, h: float) -> np.ndarray:
    corners = [[cx - w / 2, cy - h / 2], [cx + w / 2, cy - h / 2], [cx + w / 2, cy + h / 2], [cx - w / 2, cy + h / 2]]
    return np.asarray(pose.apply(corners), np.float64)


def sample_spots(ctx: ToolContext, img: FrameImage, region, params: dict[str, Any]) -> list[tuple[np.ndarray, np.ndarray]]:
    """(BGR pixels, outline polygon in image px) for every spot: the listed spots (part mm, through the fixture),
    else a grid x grid split of the ROI."""
    spots: list[tuple[np.ndarray, np.ndarray]] = []
    flat = params["spots"]
    if flat:
        if len(flat) % 2:
            raise ParamError("spots needs x, y pairs (part mm)")
        radius = params["spot_radius_mm"] * ctx.pose.scale
        centres = np.asarray(ctx.pose.apply(np.asarray(flat, np.float64).reshape(-1, 2).tolist()), np.float64)
        angles = np.linspace(0, 2 * math.pi, 16, endpoint=False)
        for cx, cy in centres:
            outline = np.stack([cx + radius * np.cos(angles), cy + radius * np.sin(angles)], axis=1)
            x0, y0 = max(0, int(math.floor(cx - radius))), max(0, int(math.floor(cy - radius)))
            x1, y1 = min(img.width, int(math.ceil(cx + radius)) + 1), min(img.height, int(math.ceil(cy + radius)) + 1)
            full = (radius <= cx <= img.width - 1 - radius and radius <= cy <= img.height - 1 - radius)
            if x1 - x0 < 1 or y1 - y0 < 1 or (params["check"] == "measure" and not full):
                spots.append((np.zeros((0, 3), np.uint8), outline))
                continue
            yy, xx = np.mgrid[y0:y1, x0:x1]
            inside = (xx - cx) ** 2 + (yy - cy) ** 2 <= radius * radius
            spots.append((img.bgr((x0, y0, x1, y1))[inside], outline))
        return spots
    x0, y0, x1, y1 = region.box
    bgr = img.bgr(region.box)
    n = params["grid"]
    xs = np.linspace(0, x1 - x0, n + 1).round().astype(int)
    ys = np.linspace(0, y1 - y0, n + 1).round().astype(int)
    for j in range(n):
        for i in range(n):
            cell = region.mask[ys[j]:ys[j + 1], xs[i]:xs[i + 1]] > 0
            outline = np.array([[xs[i], ys[j]], [xs[i + 1] - 1, ys[j]], [xs[i + 1] - 1, ys[j + 1] - 1],
                                [xs[i], ys[j + 1] - 1]], np.float64) + [x0, y0]
            spots.append((bgr[ys[j]:ys[j + 1], xs[i]:xs[i + 1]][cell], outline))
    return spots


def white_patch(ctx: ToolContext, img: FrameImage, params: dict[str, Any]) -> tuple[np.ndarray, np.ndarray] | None:
    """BGR pixels and outline of the white reference patch, None when the tool has none."""
    if params["white_roi"] is None:
        return None
    cx, cy, w, h = params["white_roi"]
    if w <= 0 or h <= 0:
        raise ParamError("white_roi needs a positive width and height")
    poly = _part_polygon(ctx.pose, cx, cy, w, h)
    try:
        reg = region_from_polygon(poly, img.shape)
    except ToolFailure as exc:
        raise ToolFailure(ToolStatus.ERROR, R_WHITE, f"white reference patch: {exc.detail}") from exc
    return img.bgr(reg.box)[reg.mask > 0], poly


@dataclass
class Measurement:
    spots: list[Spot]
    lab: np.ndarray | None          # robust median over the paint spots
    paint_spots: list[Spot]
    bare_spots: list[Spot]
    glare_pct: float
    gains: np.ndarray | None
    white_lab_measured: np.ndarray | None


def measure(ctx: ToolContext, img: FrameImage, region, params: dict[str, Any], entries: list[PaintEntry] | None,
            white_lab: list[float] | None) -> Measurement:
    """Spots -> usable pixels -> per-spot median L*a*b* -> substrate spots set aside -> median over paint spots.

    entries None (teach) means no substrate filtering: every usable spot counts."""
    if not img.color:
        img.bgr()                                     # raises the mono-frame ERROR (92)
    gains, measured_white = None, None
    patch = white_patch(ctx, img, params)
    if patch is not None and white_lab is not None:
        gains, measured_white = white_gains(patch[0], white_lab, params["glare_level"])
    elif patch is not None:
        measured_white = linear_to_lab(np.median(linear_bgr(patch[0][patch[0].max(axis=1) < params["glare_level"]]),
                                                 axis=0)[None, :])[0] if patch[0].size else None
    spots: list[Spot] = []
    total = glare = 0
    for pixels, outline in sample_spots(ctx, img, region, params):
        lab, g, _dark = usable_lab(pixels, params["glare_level"], gains)
        total += len(pixels)
        glare += g
        centre = tuple(float(v) for v in outline.mean(axis=0))
        spot = Spot(centre, outline, np.median(lab, axis=0) if len(lab) >= MIN_SPOT_PIXELS else None, len(lab), g)
        spots.append(spot)
    paint_spots, bare_spots = [], []
    for s in spots:
        if s.lab is None:
            continue
        if entries:
            best = rank(s.lab, entries, params["lightness_weight"])[0]
            s.nearest, s.kind = best.entry.name, best.entry.kind
            if best.entry.kind == "substrate":
                bare_spots.append(s)
                continue
        paint_spots.append(s)
    lab = np.median(np.stack([s.lab for s in paint_spots]), axis=0) if paint_spots else None
    return Measurement(spots, lab, paint_spots, bare_spots, 100.0 * glare / max(1, total), gains, measured_white)


def label_paint_code(ctx: ToolContext, tool_id: str | None, regex: re.Pattern[str] | None,
                     entries: list[PaintEntry]) -> str | None:
    """Paint code printed on the label, from an earlier code.read / text.read result (None when not found)."""
    if not tool_id:
        return None
    res = ctx.upstream.get(tool_id)
    if res is None:
        raise ToolFailure(ToolStatus.ERROR, 96, f"label tool '{tool_id}' has no result (it must run before this tool)")
    text = " | ".join(str(res.values.get(k) or "") for k in ("texts", "text")).upper()
    if regex is not None:
        m = regex.search(text)
        return m.group(1).upper() if m and m.groups() else (m.group(0).upper() if m else None)
    hits = []
    for e in entries:
        if e.kind == "paint" and e.code:
            m = re.search(rf"(?<![A-Z0-9]){re.escape(e.code.upper())}(?![A-Z0-9])", text)
            if m:
                hits.append((m.start(), e.code.upper()))
    return min(hits)[1] if hits else None


def measure_patch(image: np.ndarray, box: tuple[int, int, int, int], white_box: tuple[int, int, int, int] | None = None,
                  white_lab: list[float] | None = None, glare_level: int = 250) -> dict[str, Any]:
    """L*a*b* of one rectangular patch (x0, y0, x1, y1 px) of a BGR image, with the same glare rejection and optional
    white-reference correction as color.paint - for teaching a catalogue entry from a measured patch (web API).
    Raises ValueError with a plain-English message when the patch cannot be measured."""
    if image.ndim != 3 or image.shape[2] != 3:
        raise ValueError("paint needs a colour (BGR) image")
    h, w = image.shape[:2]

    def crop(b: tuple[int, int, int, int]) -> np.ndarray:
        x0, y0, x1, y1 = (int(round(v)) for v in b)
        x0, y0, x1, y1 = max(0, x0), max(0, y0), min(w, x1), min(h, y1)
        if x1 - x0 < 2 or y1 - y0 < 2:
            raise ValueError(f"patch {list(b)} is outside the {w} x {h} image or too small")
        return image[y0:y1, x0:x1].reshape(-1, 3)

    gains = None
    if white_box is not None:
        if white_lab is None:
            raise ValueError("a white reference patch needs its taught colour (white_lab)")
        try:
            gains, _ = white_gains(crop(white_box), white_lab, glare_level)
        except ToolFailure as exc:
            raise ValueError(exc.detail) from exc
    px = crop(box)
    lab, glare, _dark = usable_lab(px, glare_level, gains)
    if len(lab) < MIN_SPOT_PIXELS:
        raise ValueError(f"only {len(lab)} usable pixels in the patch ({100 * glare / max(1, len(px)):.0f} % glare)")
    return {"lab": [round(float(v), 3) for v in np.median(lab, axis=0)], "used_px": len(lab),
            "glare_pct": round(100.0 * glare / max(1, len(px)), 2),
            "gains": [round(float(g), 4) for g in gains] if gains is not None else None}


# ------------------------------------------------------------------------------------------------ tool
@register_tool
class ColorPaint(BaseTool):
    """color.paint - which paint is this part? Nearest named paint of the catalogue (CIEDE2000), with confidence.

    Measures several spots (spots: x, y pairs in part mm with spot_radius_mm; empty = a grid x grid split of the
    ROI), drops glare / saturated / dark pixels, takes each spot's median L*a*b*, sets aside spots that look like
    taught bare plastic (catalogue kind "substrate") and takes the median over the remaining paint spots. With
    white_roi (a label or white tile in the same picture, [cx, cy, w, h] part mm) the light is first corrected to
    the reference colour taught in white_lab. See the module notes for the reasoning.
    Decision: identified when dE00 to the best paint <= its tolerance, the margin to the runner-up >= min_margin,
    confidence (posterior share x share of spots agreeing) >= min_confidence and at least min_spots spots agree;
    otherwise unknown (too far from every paint) or ambiguous. check must_be: NG unless the part is identified as
    expected (a name or a paint code; empty = any known paint) - and, with label_tool, as the paint code on the
    label. check report: never NG on the paint, only reports it (measurement ERRORs still show).
    Values: de, margin, confidence (0-1), agreement (0-1), spots_used, bare_spots, glare_pct, L, a, b, white_gain
    (mean lighting gain, 1 = none), paint, code, second (runner-up), label_code, decision.
    Reasons: 1-11 value out of limits; 20 unknown paint; 21 wrong paint; 22 too few usable pixels (ERROR: glare /
    exposure / ROI); 23 ambiguous; 24 only bare plastic visible; 25 label paint code differs from the part;
    26 white reference unusable (ERROR); 92 mono frame; 94 catalogue missing / white reference not taught.
    """

    TYPE = "color.paint"
    LABEL = "Paint identification"
    CATEGORY = "color"
    DESCRIPTION = "Names the paint (nearest catalogue paint, CIEDE2000) with confidence; glare, bare plastic and " \
                  "lighting drift handled."
    PARAMS = (
        ParamSpec("expected", "str", None, "Paint the part must have: name or paint code (empty = any known paint)",
                  nullable=True),
        ParamSpec("check", "enum", "must_be", "must_be: NG unless identified (as expected); report: only report the "
                  "paint; measure: record colour without a catalogue or paint claim", choices=CHECKS),
        ParamSpec("spots", "float_list", [], "Spot centres x1, y1, x2, y2, ... in part mm (empty = grid over the ROI)",
                  minimum=-100000.0, maximum=100000.0),
        ParamSpec("spot_radius_mm", "float", 2.0, "Spot radius", "mm", minimum=0.05),
        ParamSpec("grid", "int", 3, "Grid cells per side when no spots are listed", minimum=1, maximum=8),
        ParamSpec("min_margin", "float", 2.0, "Required dE00 gap between the best and the second paint", "dE00",
                  minimum=0.0),
        ParamSpec("min_confidence", "float", 0.6, "Least confidence (0-1) to name the paint", minimum=0.0,
                  maximum=1.0),
        ParamSpec("min_spots", "int", 2, "Spots that must agree on the paint (fewer usable: all of them)", minimum=1,
                  maximum=64),
        ParamSpec("lightness_weight", "float", 1.0, "CIEDE2000 kL: 2 counts lightness half (exposure moves lightness "
                  "more than hue)", minimum=0.5, maximum=4.0),
        ParamSpec("glare_level", "int", 250, "A pixel with a channel at or above this is clipped glare", minimum=128,
                  maximum=255),
        ParamSpec("white_roi", "float_list", None, "White / grey reference patch [cx, cy, w, h] in part mm (optional)",
                  length=4, minimum=-100000.0, maximum=100000.0, nullable=True),
        ParamSpec("white_lab", "float_list", None, "Taught L*a*b* of the reference patch (set by teach)", length=3,
                  minimum=-200.0, maximum=200.0, nullable=True),
        ParamSpec("require_label_match", "bool", False, "In must_be mode, require a successful paint-code read, a "
                  "taught paint reference, and the full minimum number of agreeing spots."),
        ParamSpec("require_taught", "bool", False, "Require the identified paint to be taught from this station's "
                  "camera, even when the part has no paint code on its label."),
        ParamSpec("label_tool", "str", None, "Earlier code.read / text.read whose text holds the paint code",
                  nullable=True),
        ParamSpec("label_regex", "str", None, "Regex with one group for the paint code in the label text (empty = "
                  "any catalogue code as a separate word)", nullable=True),
    )
    VALUES = (
        ValueSpec("de", "dE00", "dE00 to the identified paint", action="Paint drift or light change: check paint "
                  "and lighting."),
        ValueSpec("margin", "dE00", "dE00 gap to the runner-up", action="Paints too close on this camera."),
        ValueSpec("confidence", "", "Confidence 0-1 (posterior share x spot agreement)",
                  action="Uncertain paint: check the light and the spots."),
        ValueSpec("agreement", "", "Share of paint spots naming the same paint"),
        ValueSpec("spots_used", "", "Spots with enough usable pixels", action="Glare or ROI off the part."),
        ValueSpec("usable_px", "px", "Total usable colour pixels"),
        ValueSpec("bare_spots", "", "Spots that show bare plastic"),
        ValueSpec("glare_pct", "%", "Pixels dropped as glare", action="Too much glare: change the light or ROI."),
        ValueSpec("L", "", "Measured L* (after light correction)"),
        ValueSpec("a", "", "Measured a*"),
        ValueSpec("b", "", "Measured b*"),
        ValueSpec("white_gain", "", "Mean light-correction gain (1 = none)", action="Light changed a lot: check lamps."),
        ValueSpec("text", "", "Measurement summary when no colour is identified", numeric=False),
        ValueSpec("paint", "", "Identified paint (or unknown / ambiguous / bare plastic)", numeric=False),
        ValueSpec("code", "", "Paint code of the identified paint", numeric=False),
        ValueSpec("second", "", "Runner-up paint", numeric=False),
        ValueSpec("label_code", "", "Paint code read on the label", numeric=False),
        ValueSpec("decision", "", "identified / unknown / ambiguous / bare plastic / measured only (unqualified)", numeric=False),
    )
    REASONS = {
        R_UNKNOWN: ("Paint not recognised", "Unknown paint, contamination or a light change: check the part and the "
                                            "white reference, or teach this paint."),
        R_WRONG: ("Wrong paint", "Part painted in another colour: quarantine it and check the paint line."),
        R_PIXELS: ("Too few usable colour pixels", "Glare, over-exposure or the spots are off the part: check the light "
                                                   "and the ROI."),
        R_AMBIGUOUS: ("Paint ambiguous", "Two paints look alike here: check the light, add spots on clear paint, or "
                                         "re-teach both paints."),
        R_BARE: ("Only bare plastic visible", "No painted surface in the spots: check the part (unpainted?) and that "
                                              "the spots sit on paint."),
        R_LABEL: ("Label paint code differs", "The label names another paint than the part shows: wrong label or wrong "
                                              "part - quarantine it."),
        R_LABEL_UNVERIFIED: ("Label paint code unverified", "Read the expected paint code from a verified label "
                                                       "before accepting the measured paint."),
        R_WHITE: ("White reference unusable", "The reference patch is missing, covered, too dark or overexposed: check "
                                              "it and the exposure."),
    }

    def evaluate(self, ctx: ToolContext, img: FrameImage, params: dict[str, Any], out: ResultBuilder) -> None:
        label_regex = None
        if params["label_regex"]:
            try:
                label_regex = re.compile(params["label_regex"], re.IGNORECASE)   # never .upper(): \d would become \D
            except re.error as exc:
                raise ParamError(f"label_regex is not a valid regular expression: {exc}") from exc
        region = self.region(ctx, img, out)
        measure_only = params["check"] == "measure"
        if measure_only and self.spec.gating:
            raise ParamError("measurement-only paint tools must be report-only; use must_be to gate the inspection")
        entries = [] if measure_only else tool_catalogue(ctx.resources)
        if params["white_roi"] is not None and params["white_lab"] is None:
            raise ToolFailure(ToolStatus.ERROR, R_NOT_TAUGHT, "white reference colour not taught - teach the tool")
        m = measure(ctx, img, region, params, entries, params["white_lab"])
        report = params["check"] == "report"
        out.set("spots_used", len(m.paint_spots) + len(m.bare_spots))
        out.set("usable_px", sum(s.used for s in m.paint_spots + m.bare_spots))
        out.set("bare_spots", len(m.bare_spots))
        out.set("glare_pct", m.glare_pct)
        out.set("white_gain", float(np.mean(m.gains)) if m.gains is not None else 1.0)
        if m.white_lab_measured is not None:
            poly = white_patch(ctx, img, params)
            if poly is not None:
                out.draw("polygon", poly[1], "white ref", style="info")
        for s in m.spots:
            label = s.nearest or ("glare" if s.lab is None else "")
            out.draw("polygon", s.outline, label, style="warn" if s.lab is None else "info" if s.kind == "substrate"
                     else None)
        label_tool = params["label_tool"]
        required = params["require_label_match"] and not report
        upstream = ctx.upstream.get(label_tool) if label_tool else None
        if (required or measure_only) and (upstream is None or upstream.status != ToolStatus.OK):
            label_code = None
        else:
            label_code = label_paint_code(ctx, label_tool, label_regex, entries)
        out.set("label_code", label_code or "")
        usable = len(m.paint_spots) + len(m.bare_spots)
        minimum = params["min_spots"] if measure_only else 1
        if usable < minimum:
            raise ToolFailure(ToolStatus.ERROR, R_PIXELS, f"{usable}/{minimum} required spots have "
                                                          f"{MIN_SPOT_PIXELS} usable pixels ({m.glare_pct:.0f} % glare)")
        if m.lab is None:
            out.set("paint", "bare plastic")
            out.set("decision", "bare plastic")
            if not report:
                raise ToolFailure(ToolStatus.NG, R_BARE, f"all {usable} usable spots look like bare plastic")
            return
        out.set("L", m.lab[0])
        out.set("a", m.lab[1])
        out.set("b", m.lab[2])
        if measure_only:
            out.set("decision", "measured only (unqualified)")
            lightness, a, b = m.lab
            out.set("text", f"L* {lightness:.1f}  a* {a:.1f}  b* {b:.1f} · reference not qualified")
            return
        paints = [e for e in entries if e.kind == "paint"]
        ranked = rank(m.lab, paints, params["lightness_weight"])
        best = ranked[0]
        margin = ranked[1].de - best.de if len(ranked) > 1 else None
        votes = [rank(s.lab, paints, params["lightness_weight"])[0].entry.name for s in m.paint_spots]
        agreeing = votes.count(best.entry.name)
        agreement = agreeing / len(votes)
        confidence = posterior(ranked) * agreement
        out.set("de", best.de)
        out.set("margin", margin)
        out.set("confidence", confidence)
        out.set("agreement", agreement)
        out.set("second", ranked[1].entry.name if len(ranked) > 1 else "")
        need = params["min_spots"] if required else min(params["min_spots"], len(votes))
        why = f"nearest {best.entry.name} dE00 {best.de:.1f} (tolerance {best.entry.tolerance:.1f})"
        if margin is not None:
            why += f", {ranked[1].entry.name} {margin:.1f} further"
        why += f", confidence {confidence:.2f}, {agreeing}/{len(votes)} spots agree"
        if best.de > best.entry.tolerance:
            decision, reason = "unknown", R_UNKNOWN
        elif (margin is not None and margin < params["min_margin"]) or confidence < params["min_confidence"] \
                or agreeing < need:
            decision, reason = "ambiguous", R_AMBIGUOUS
        else:
            decision, reason = "identified", None
        name = best.entry.name if decision == "identified" else decision
        out.set("paint", name)
        out.set("code", best.entry.code if decision == "identified" else "")
        out.set("decision", decision)
        out.draw("text", [region.polygon.mean(axis=0)], f"{name} ({confidence:.0%})")
        if report:
            return
        if reason is not None:
            raise ToolFailure(ToolStatus.NG, reason, why)
        if required and not label_code:
            raise ToolFailure(ToolStatus.ERROR, R_LABEL_UNVERIFIED, "no successful label read identified a paint code")
        if (required or params["require_taught"]) and not best.entry.taught:
            raise ToolFailure(ToolStatus.ERROR, R_NOT_TAUGHT, f"{best.entry.name} is a nominal swatch, not a taught paint")
        if label_code is not None and best.entry.code.upper() != label_code:
            raise ToolFailure(ToolStatus.NG, R_LABEL, f"label says {label_code}, part looks {best.entry.name} "
                                                      f"({best.entry.code or 'no code'})")
        if params["expected"] and not best.entry.matches(params["expected"]):
            raise ToolFailure(ToolStatus.NG, R_WRONG, f"found {best.entry.name}, expected {params['expected']}")
