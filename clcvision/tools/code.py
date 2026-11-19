"""code.read - 1-D / 2-D code reading with zxing-cpp, with fallback passes before failing.

Why fallback passes: DPM and printed labels on painted parts vary in contrast and polarity. Each pass is
a deterministic image transform (CLAHE, inversion, 2x upscale); the pass that succeeded is reported so a
code drifting towards unreadable (needs CLAHE today, fails tomorrow) shows up in the trend data.
"""
from __future__ import annotations

import math
import re
from typing import Any

import cv2
import numpy as np
import zxingcpp

from ..model.status import ToolStatus
from .base import ToolContext
from .common import BaseTool, FrameImage, ParamError, ParamSpec, ResultBuilder, ToolFailure, ValueSpec, register_tool

PASSES = ("plain", "clahe", "inverted", "upscale2x")


def _format_name(fmt: Any) -> str:
    name = getattr(fmt, "name", None)
    return name if isinstance(name, str) and name else repr(fmt).split(".")[-1].strip(">")


def _formats(names: list[str]):
    if not names:
        raise ParamError("parameter 'formats' needs at least one code format")
    bad = [n for n in names if not hasattr(zxingcpp.BarcodeFormat, n)]
    if bad:
        raise ParamError(f"unknown code format(s) {bad}")
    return zxingcpp.barcode_formats_from_str(",".join(names))


def _corners(barcode: Any) -> np.ndarray:
    p = barcode.position
    return np.array([[q.x, q.y] for q in (p.top_left, p.top_right, p.bottom_right, p.bottom_left)], np.float64)


def module_size(barcode: Any, corners: np.ndarray, gray: np.ndarray) -> float | None:
    """Module size (px): symbol geometry when zxing reports the version, else run lengths on the mid line."""
    width = 0.5 * (np.linalg.norm(corners[1] - corners[0]) + np.linalg.norm(corners[2] - corners[3])) + 1.0
    height = 0.5 * (np.linalg.norm(corners[3] - corners[0]) + np.linalg.norm(corners[2] - corners[1])) + 1.0
    extra = barcode.extra if isinstance(barcode.extra, dict) else {}
    version = str(extra.get("Version", ""))
    name = _format_name(barcode.format)
    match = re.fullmatch(r"(\d+)x(\d+)", version)
    if name == "DataMatrix" and match:
        return float(0.5 * (height / int(match.group(1)) + width / int(match.group(2))))
    if name == "QRCode" and version.isdigit():
        return float(0.5 * (width + height) / (17 + 4 * int(version)))
    left, right = 0.5 * (corners[0] + corners[3]), 0.5 * (corners[1] + corners[2])
    n = int(max(8, math.ceil(np.linalg.norm(right - left))))
    xs = np.clip(np.round(np.linspace(left[0], right[0], n)).astype(int), 0, gray.shape[1] - 1)
    ys = np.clip(np.round(np.linspace(left[1], right[1], n)).astype(int), 0, gray.shape[0] - 1)
    line = gray[ys, xs].astype(np.float32)
    dark = line < 0.5 * (float(line.min()) + float(line.max()))
    edges = np.nonzero(np.diff(dark.astype(np.int8)))[0]
    runs = np.diff(edges)
    if runs.size < 3:
        return None
    runs = np.sort(runs)
    return float(runs[: max(1, runs.size // 3)].mean())


@register_tool
class CodeRead(BaseTool):
    """code.read - decode DataMatrix / QR / Code128 (any zxing-cpp format) inside the ROI.

    Passes, stopping at the first that decodes: plain, CLAHE (local contrast), inverted (light-on-dark
    DPM), 2x upscale (small modules). The ROI's bounding box is decoded (quiet zones intact).
    Params: formats (zxing-cpp names, default DataMatrix, QRCode, Code128); expected_regex (the decoded
    text must fully match; empty = any text).
    Values: text, format, count (codes decoded), module_px (estimated module size), decode_pass.
    Reasons: 3 count out of limits -> missing or extra label; 4 module_px out of limits -> print scale /
    focus (check the printer and the lens); 20 no code decoded -> label missing, damaged, out of focus or
    wrong format (check label, focus, lighting); 21 text does not match the expected pattern -> wrong
    label / part number (quarantine the part, check label stock); 90/91/93 common errors.
    """

    TYPE = "code.read"
    LABEL = "Code reader"
    CATEGORY = "identify"
    DESCRIPTION = "Reads 1-D / 2-D codes and checks the text against a pattern."
    PARAMS = (
        ParamSpec("formats", "str_list", ["DataMatrix", "QRCode", "Code128"], "Code formats to try (zxing-cpp names)"),
        ParamSpec("expected_regex", "str", None, "Regular expression the whole text must match (empty = any)",
                  nullable=True),
    )
    VALUES = (
        ValueSpec("text", "", "Decoded text", numeric=False),
        ValueSpec("format", "", "Code format", numeric=False),
        ValueSpec("count", "", "Codes decoded in the ROI", action="Missing or extra label: check the part."),
        ValueSpec("module_px", "px", "Estimated module size", action="Check print scale and focus."),
        ValueSpec("decode_pass", "", "Image pass that decoded (plain, clahe, inverted, upscale2x)", numeric=False),
    )
    REASONS = {
        20: ("No code decoded", "Label missing, damaged, out of focus or wrong format: check label, focus, lighting."),
        21: ("Code text does not match", "Wrong label or part number: quarantine the part, check the label stock."),
    }

    def evaluate(self, ctx: ToolContext, img: FrameImage, params: dict[str, Any], out: ResultBuilder) -> None:
        formats = _formats(params["formats"])
        try:
            pattern = re.compile(params["expected_regex"]) if params["expected_regex"] is not None else None
        except re.error as exc:
            raise ParamError(f"expected_regex is not a valid regular expression: {exc}") from exc
        region = self.region(ctx, img, out)
        gray = img.gray_u8(region.box)
        found, used = [], ""
        for name in PASSES:
            if name == "plain":
                view, scale = gray, 1.0
            elif name == "clahe":
                view, scale = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8)).apply(gray), 1.0
            elif name == "inverted":
                view, scale = 255 - gray, 1.0
            else:
                view, scale = cv2.resize(gray, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC), 2.0
            found = [b for b in zxingcpp.read_barcodes(view, formats=formats, try_invert=False) if b.valid]
            if found:
                used = name
                break
        x0, y0 = region.box[0], region.box[1]
        decoded = []
        for b in found:
            corners = (_corners(b) + 0.5) / scale - 0.5
            decoded.append((b, corners))
        decoded.sort(key=lambda item: (item[1][:, 1].min(), item[1][:, 0].min()))
        out.set("count", len(decoded))
        if not decoded:
            raise ToolFailure(ToolStatus.NG, 20, "tried " + ", ".join(PASSES))
        chosen = decoded[0]
        if pattern is not None:
            chosen = next((d for d in decoded if pattern.fullmatch(d[0].text)), decoded[0])
        barcode, corners = chosen
        out.set("text", barcode.text)
        out.set("format", _format_name(barcode.format))
        out.set("module_px", module_size(barcode, corners, gray))
        out.set("decode_pass", used)
        for b, c in decoded:
            out.draw("polygon", c + np.array([x0, y0]), b.text)
        if pattern is not None and not pattern.fullmatch(barcode.text):
            raise ToolFailure(ToolStatus.NG, 21, f"read {barcode.text!r}, expected /{pattern.pattern}/")
