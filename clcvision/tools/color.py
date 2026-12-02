"""Colour tools: colour identification against a catalogue (fail closed) and colour-matching area.

Lane 11 s2.5: the station *identifies* colours (classification with a reject option); ΔE certification
stays with the spectrophotometer. Identification rejects "unknown" when the best match is too far
(max_de) or not clearly better than the runner-up (min_margin) - an ambiguous colour must never pass.
L*a*b* is computed with OpenCV's float path (BGR/255, sRGB curve, D65) - an uncalibrated camera Lab, so
catalogue entries must be taught on this station (teach_tool) rather than typed from a spec sheet.
"""
from __future__ import annotations

from typing import Any

import numpy as np

from ..model.status import ToolStatus
from .base import ToolContext
from .colorimetry import bgr_to_lab, ciede2000, trimmed_lab_mean
from .common import (R_NOT_TAUGHT, BaseTool, FrameImage, ParamSpec, ResultBuilder, ToolFailure, ValueSpec,
                     register_tool)

MIN_PIXELS = 20
CLIPPED = 254


def roi_lab_pixels(img: FrameImage, box: tuple[int, int, int, int], mask: np.ndarray) -> np.ndarray:
    """L*a*b* of the ROI pixels, without clipped (glare) pixels. Raises ToolFailure when too few remain."""
    bgr = img.bgr(box)[mask > 0]
    usable = bgr[bgr.max(axis=1) < CLIPPED]
    if usable.shape[0] < MIN_PIXELS:
        raise ToolFailure(ToolStatus.ERROR, 22, f"{usable.shape[0]} usable pixels (glare or tiny ROI)")
    return bgr_to_lab(usable)


def catalogue(resources: dict[str, Any]) -> list[tuple[str, np.ndarray]]:
    entries = resources.get("colors") or []
    if not isinstance(entries, list) or not entries:
        raise ToolFailure(ToolStatus.ERROR, R_NOT_TAUGHT, "colour catalogue is empty - teach the colours")
    out = []
    for entry in entries:
        try:
            name = str(entry["name"])
            lab = np.array([float(entry["L"]), float(entry["a"]), float(entry["b"])], np.float64)
        except (KeyError, TypeError, ValueError) as exc:
            raise ToolFailure(ToolStatus.ERROR, R_NOT_TAUGHT, f"invalid catalogue entry {entry!r}") from exc
        if not name or not np.all(np.isfinite(lab)):
            raise ToolFailure(ToolStatus.ERROR, R_NOT_TAUGHT, f"invalid catalogue entry {entry!r}")
        out.append((name, lab))
    return out


@register_tool
class ColorId(BaseTool):
    """color.id - identify the paint colour in the ROI against resources["colors"] (CIEDE2000).

    Measurement: trimmed mean L*a*b* of the ROI (drop the darkest/brightest trim_pct % by L*; clipped
    pixels excluded). Decision: nearest catalogue colour by ΔE00; "unknown" when the best ΔE00 > max_de or
    the margin to the second best < min_margin (single-entry catalogue: margin not applied, reported None).
    Params: expected (colour name the part must have; empty = any known colour passes); max_de (6.0);
    min_margin (1.0); trim_pct (5).
    Values: colour (name or "unknown"), de, margin, L, a, b.
    Reasons: 2 de / 3 margin / 4-6 L a b out of limits (if limits are set); 20 colour not identified
    (unknown / ambiguous: wrong paint, contamination or lighting drift - check the part and the white
    tile); 21 wrong colour (part painted in another catalogue colour - quarantine, check the paint
    line); 22 too few usable pixels (glare, ERROR); 92 mono frame (colour needs BGR8); 94 empty catalogue.
    """

    TYPE = "color.id"
    LABEL = "Colour ID"
    CATEGORY = "color"
    DESCRIPTION = "Identifies the paint colour against the taught catalogue (CIEDE2000, rejects unknown)."
    PARAMS = (
        ParamSpec("expected", "str", None, "Colour the part must have (empty = any known colour)", nullable=True),
        ParamSpec("max_de", "float", 6.0, "Largest accepted ΔE00 to the best catalogue colour", "dE00",
                  minimum=0.1),
        ParamSpec("min_margin", "float", 1.0, "Required ΔE00 gap between best and second best", "dE00",
                  minimum=0.0),
        ParamSpec("trim_pct", "float", 5.0, "Darkest/brightest share dropped by L*", "%", minimum=0.0,
                  maximum=40.0),
    )
    VALUES = (
        ValueSpec("colour", "", "Identified colour name or 'unknown'", numeric=False),
        ValueSpec("de", "dE00", "ΔE00 to the identified colour", action="Colour drift: check paint and lighting."),
        ValueSpec("margin", "dE00", "ΔE00 gap to the runner-up", action="Colours too close: review the catalogue."),
        ValueSpec("L", "", "Measured L*", action="Check paint and lighting."),
        ValueSpec("a", "", "Measured a*", action="Check paint and lighting."),
        ValueSpec("b", "", "Measured b*", action="Check paint and lighting."),
    )
    REASONS = {
        20: ("Colour not identified", "Wrong paint, contamination or lighting drift: check the part and the "
                                      "white reference tile."),
        21: ("Wrong colour", "Part painted in another colour: quarantine it and check the paint line."),
        22: ("Too few usable colour pixels", "Glare or tiny ROI: move the ROI to a flat painted area."),
    }

    def evaluate(self, ctx: ToolContext, img: FrameImage, params: dict[str, Any], out: ResultBuilder) -> None:
        region = self.region(ctx, img, out)
        if not img.color:
            img.bgr()                                 # raises the mono-frame ERROR (92)
        colours = catalogue(ctx.resources)
        lab = trimmed_lab_mean(roi_lab_pixels(img, region.box, region.mask), params["trim_pct"])
        out.set("L", lab[0])
        out.set("a", lab[1])
        out.set("b", lab[2])
        des = ciede2000(lab[None, :], np.stack([c[1] for c in colours]))
        order = np.argsort(des)
        best = int(order[0])
        de = float(des[best])
        margin = float(des[order[1]] - de) if len(colours) > 1 else None
        out.set("de", de)
        out.set("margin", margin)
        known = de <= params["max_de"] and (margin is None or margin >= params["min_margin"])
        name = colours[best][0] if known else "unknown"
        out.set("colour", name)
        out.draw("text", [region.polygon.mean(axis=0)], name)
        if not known:
            why = f"best {colours[best][0]} dE00 {de:.2f}"
            why += f", margin {margin:.2f}" if margin is not None else ""
            raise ToolFailure(ToolStatus.NG, 20, why)
        if params["expected"] is not None and name != params["expected"]:
            raise ToolFailure(ToolStatus.NG, 21, f"found {name}, expected {params['expected']}")


@register_tool
class ColorArea(BaseTool):
    """color.area - pixels whose colour lies within a ΔE00 radius of a reference L*a*b*.

    Params: reference [L, a, b] (teach sets it from OK parts), or paint_code to use
    a taught entry in the program's paint catalogue; max_de (radius, default 5).
    Values: area_px, area_pct (of the ROI), area_mm2. Teach derives area_pct limits.
    Reasons: 1-3 area out of limits -> paint missing / overspray / masking error (check the part);
    92 mono frame; 94 reference not taught; 90/91/93 common errors.
    """

    TYPE = "color.area"
    LABEL = "Colour area"
    CATEGORY = "color"
    DESCRIPTION = "Area of pixels within a ΔE00 radius of a reference colour (coverage, masking, overspray)."
    PARAMS = (
        ParamSpec("reference", "float_list", None, "Reference colour [L*, a*, b*] (set by teach)", length=3,
                  minimum=-200.0, maximum=200.0, nullable=True),
        ParamSpec("paint_code", "str", None, "Use a paint taught in this program's catalogue as the matching colour",
                  nullable=True),
        ParamSpec("max_de", "float", 5.0, "Colour radius", "dE00", minimum=0.1),
    )
    VALUES = (
        ValueSpec("area_px", "px", "Matching pixels", action="Coverage problem: check paint and masking."),
        ValueSpec("area_pct", "%", "Matching share of the ROI", teach="both", floor=1.0,
                  action="Coverage problem: check paint and masking."),
        ValueSpec("area_mm2", "mm2", "Matching area", action="Coverage problem: check paint and masking."),
    )

    def evaluate(self, ctx: ToolContext, img: FrameImage, params: dict[str, Any], out: ResultBuilder) -> None:
        region = self.region(ctx, img, out)
        bgr = img.bgr(region.box)
        if params["paint_code"]:
            from .paint import tool_catalogue

            entry = next((item for item in tool_catalogue(ctx.resources) if item.matches(params["paint_code"])), None)
            if entry is None or entry.kind != "paint" or not entry.taught:
                raise ToolFailure(ToolStatus.ERROR, R_NOT_TAUGHT,
                                  f"paint {params['paint_code']} must be taught on this camera before checking area")
            references = entry.refs
        elif params["reference"] is not None:
            references = [params["reference"]]
        else:
            raise ToolFailure(ToolStatus.ERROR, R_NOT_TAUGHT, "reference colour not set - teach the tool")
        inside = region.mask > 0
        pixels = bgr_to_lab(bgr[inside])
        de = np.minimum.reduce([ciede2000(pixels, np.asarray(ref, np.float64)[None, :])
                                for ref in references])
        count = int(np.count_nonzero(de <= params["max_de"]))
        out.set("area_px", count)
        out.set("area_pct", 100.0 * count / region.pixels)
        out.set("area_mm2", count / ctx.px_per_mm ** 2)


# ------------------------------------------------------------------------------------- label colour cross-check
# (lane LABEL, 2026-11-28) label.read compares the colour NAME printed on a label (e.g. MIDNIGHT) with the paint the
# station measured (a color.id / color.paint result's L*, a*, b*). Only the colour family is compared: the camera's
# light makes a black part read L* 20-30 with a warm cast (a* 10-26), which must still count as black.
FAMILY_OF_NAME = {
    "MIDNIGHT": "black", "BLACK": "black", "ONYX": "black", "OBSIDIAN": "black", "JET": "black", "NOIR": "black",
    "WHITE": "white", "GLACIER": "white", "PEARL": "white", "SNOW": "white", "ARCTIC": "white", "IVORY": "white",
    "GREY": "grey", "GRAY": "grey", "SILVER": "grey", "GRAPHITE": "grey", "SLATE": "grey", "CHARCOAL": "grey",
    "RED": "red", "BLUE": "blue", "GREEN": "green", "YELLOW": "yellow", "ORANGE": "orange", "BROWN": "brown",
    "BEIGE": "beige", "TAN": "beige", "BRONZE": "brown", "GOLD": "yellow", "PURPLE": "purple",
}
FAMILY_NEIGHBOURS = {frozenset(("black", "grey")), frozenset(("grey", "white")), frozenset(("brown", "orange")),
                     frozenset(("red", "orange")), frozenset(("beige", "white")), frozenset(("beige", "brown"))}


def colour_family(L: float, a: float, b: float) -> str:
    """Colour family of a measured L*a*b* colour: black, grey, white or a hue family (red, orange, yellow, green,
    blue, purple, brown, beige). Dark colours with a moderate cast count as black (the station's warm light)."""
    import math
    c = math.hypot(a, b)
    if L < 36 and c < 30:
        return "black"
    if L > 72 and c < 25:
        return "white"
    if c < 14:
        return "grey" if L <= 72 else "white"
    h = (math.degrees(math.atan2(b, a)) + 360.0) % 360.0
    if h < 30 or h >= 345:
        return "red"
    if h < 70:
        return "brown" if L < 45 else ("beige" if c < 30 and L > 60 else "orange")
    if h < 105:
        return "yellow"
    if h < 200:
        return "green"
    if h < 290:
        return "blue"
    return "purple"


def name_family(name: str | None, learned: dict[str, str] | None = None) -> str | None:
    """Family a printed colour name stands for: the program's taught pairs first (e.g. MIDNIGHT=black), then the
    built-in words; None when the name is not known (the cross-check is then left out, not failed)."""
    if not name:
        return None
    up = " ".join(str(name).upper().split())
    for k, v in (learned or {}).items():
        if " ".join(str(k).upper().split()) == up:
            return str(v).strip().lower() or None
    for word in up.split():
        if word in FAMILY_OF_NAME:
            return FAMILY_OF_NAME[word]
    return None


def families_agree(said: str, measured: str) -> bool:
    """Same family, or neighbours a camera can confuse (black/grey, grey/white, ...)."""
    return said == measured or frozenset((said, measured)) in FAMILY_NEIGHBOURS
