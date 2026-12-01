"""code.read - 1-D / 2-D code reading with zxing-cpp, with fallback passes before failing.

Why fallback passes: DPM and printed labels on painted parts vary in contrast and polarity. Each pass is
a deterministic image transform (CLAHE, inversion, 2x upscale); the pass that succeeded is reported so a
code drifting towards unreadable (needs CLAHE today, fails tomorrow) shows up in the trend data.

search = "anywhere" (added 2026-11-21, for a code that may sit anywhere on the part): zxing-cpp run on a whole
1920 x 1080 frame misses a small code among busy texture (wood grain, ribs, other print), yet reads the same code
at once in a crop around its label. So the ROI is first searched for code candidates: bright compact rectangles
(labels) and compact patches of dense edges (codes marked or printed straight onto the part). Each candidate crop
is decoded at 1x and 2x with both zxing binarizers. Only when no candidate decodes do the whole-ROI passes run,
without the 2x upscale of a large ROI (about 200 ms at 1080p; the 2x candidate crops already cover it).
Measured on CLC03-IT017 with an 18x18 Data Matrix at about 3 px per module on a grey Nissan arch liner in a
1920 x 1080 frame: every whole-frame pass found nothing; search "anywhere" read it in about 70 ms (tool time).
At about 3 px per module the read is still marginal (it flips with small crop or JPEG changes) and at about 2 px
per module nothing reads it: frame the code at 4 px per module or more for a reliable read.
"""
from __future__ import annotations

import math
import re
from typing import Any

import cv2
import numpy as np
import zxingcpp

from ..model.geometry import Pose2D
from ..model.program import Limits
from ..model.status import ToolStatus
from .base import ToolContext
from .common import BaseTool, FrameImage, ParamError, ParamSpec, ResultBuilder, ToolFailure, ValueSpec, register_tool
from .parallel import pmap

PASSES = ("plain", "clahe", "inverted", "upscale2x")
SEARCH_MODES = ("roi", "anywhere", "labels")
PRESENCE_MODES = ("required", "if_present")
MAX_CANDIDATES = 12            # candidate crops decoded per image (labels first, then dense-edge patches)
UPSCALE_MAX_PX = 1_000_000     # "anywhere": the whole-ROI 2x pass only runs on ROIs up to about 1 MP
LABEL_MIN_GREY = 110.0         # a label must be at least this bright (0-255)
BINARIZERS = (("", zxingcpp.Binarizer.LocalAverage), ("-global", zxingcpp.Binarizer.GlobalHistogram))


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


def _pass_view(gray: np.ndarray, name: str) -> tuple[np.ndarray, float]:
    if name == "plain":
        return gray, 1.0
    if name == "clahe":
        return cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8)).apply(gray), 1.0
    if name == "inverted":
        return 255 - gray, 1.0
    return cv2.resize(gray, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC), 2.0


def _compact_blobs(mask: np.ndarray, min_area: float, max_area: float,
                   min_fill: float) -> list[tuple[int, int, int, int]]:
    """Bounding boxes (x, y, w, h) of compact, roughly rectangular blobs, largest first."""
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    blobs = []
    for i in range(1, n):
        x, y, w, h, area = (int(v) for v in stats[i])
        if not (min_area <= area <= max_area) or not 1.0 / MAX_ASPECT <= w / h <= MAX_ASPECT:
            continue
        sub = (labels[y:y + h, x:x + w] == i).astype(np.uint8)
        contours, _ = cv2.findContours(sub, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        (_, _), (rw, rh), _ = cv2.minAreaRect(max(contours, key=cv2.contourArea))
        if rw * rh <= 0 or area / (rw * rh) < min_fill or not 1.0 / MAX_ASPECT <= rw / rh <= MAX_ASPECT:
            continue
        blobs.append((area, x, y, w, h))
    blobs.sort(reverse=True)
    return [(x, y, w, h) for _, x, y, w, h in blobs]


def _iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def code_candidates(gray: np.ndarray, max_candidates: int = MAX_CANDIDATES) -> list[tuple[str, tuple[int, int, int, int]]]:
    """Where a code may be: ("label" | "texture", (x0, y0, x1, y1)) crops with a quiet-zone margin."""
    return [(kind, box) for kind, _, box in code_blobs(gray, max_candidates)]


Box = tuple[int, int, int, int]


def _label_threshold(gray: np.ndarray) -> float:
    """Grey level from which a pixel counts as label paper."""
    return max(LABEL_MIN_GREY, float(np.percentile(gray, 97)) - 25.0)


def _rect_area(gray: np.ndarray, box: Box, threshold: float) -> float:
    """Area of the turned rectangle around the paper blob in box: a label's own size whatever its angle. The upright
    box of a label turned 45 degrees is up to twice its area: a date sticker turned on the Midnight part could pass
    the Data Matrix label search's minimum area and, scoring higher, take the label's place (2026-11-22)."""
    x0, y0, x1, y1 = box
    upright = float((x1 - x0) * (y1 - y0))
    paper = cv2.morphologyEx((gray[y0:y1, x0:x1] >= threshold).astype(np.uint8), cv2.MORPH_CLOSE,
                             np.ones((5, 5), np.uint8))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(paper)
    if n < 2:
        return upright
    points = cv2.findNonZero((labels == 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))).astype(np.uint8))
    (_, _), (rw, rh), _ = cv2.minAreaRect(points)
    return min(upright, float(rw * rh)) if rw * rh > 0 else upright


# Longest side over shortest of a candidate. 5 (was 4): the CLC date sticker measures about 4.0:1 and was missed
# whenever blur or the fixed camera's scale made it a little longer (night-2 setup lane, 2026-11-23).
MAX_ASPECT = 5.0


def code_blobs(gray: np.ndarray, max_candidates: int = MAX_CANDIDATES) -> list[tuple[str, Box, Box]]:
    """Code candidates as (kind, blob box, crop box with a quiet-zone margin); boxes are (x0, y0, x1, y1)."""
    h, w = gray.shape[:2]
    max_area = 0.25 * h * w
    found: list[tuple[str, tuple[int, int, int, int]]] = []
    threshold = _label_threshold(gray)
    bright = cv2.morphologyEx((gray >= threshold).astype(np.uint8), cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    found += [("label", box) for box in _compact_blobs(bright, 150, max_area, 0.6)]
    grad = cv2.morphologyEx(gray, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8))
    otsu, _ = cv2.threshold(grad, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    edges = cv2.morphologyEx((grad >= max(otsu, 25.0)).astype(np.uint8), cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    found += [("texture", box) for box in _compact_blobs(edges, 150, max_area, 0.55)]
    boxes: list[tuple[str, Box, Box]] = []
    for kind, (x, y, bw, bh) in found:
        pad = int(0.25 * max(bw, bh)) + 6
        box = (max(0, x - pad), max(0, y - pad), min(w, x + bw + pad), min(h, y + bh + pad))
        if any(_iou(box, other) > 0.5 for _, _, other in boxes):
            continue
        boxes.append((kind, (x, y, x + bw, y + bh), box))
        if len(boxes) >= max_candidates:
            break
    return boxes


CROP_3X_MAX_PX = 400_000         # candidate crops up to this size also get a 3x pass (up to 3.6 MP decoded)


def _decode_crop(crop: np.ndarray, formats: Any, allow_3x: bool = False) -> tuple[list[Any], float, str]:
    # 3x (added 2026-11-22, param upscale_3x): a sharp Data Matrix at about 4.4 px per module on the Midnight label
    # (zoom 12000) failed 1x and 2x once in 30 live reads (result 678) and read at 3x; it only runs after 1x and 2x
    # found nothing. Opt-in per program, so existing programs keep their behaviour (a 1 px/module code in an
    # overview can read at 3x, which changes what an overview alone decodes).
    scales = (1.0, 2.0, 3.0) if allow_3x and crop.size <= CROP_3X_MAX_PX else (1.0, 2.0)
    for scale in scales:
        view = crop if scale == 1.0 else cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        for suffix, binarizer in BINARIZERS:
            found = [b for b in zxingcpp.read_barcodes(view, formats=formats, binarizer=binarizer, try_invert=True)
                     if b.valid]
            if found:
                return found, scale, ("" if scale == 1.0 else f"-{scale:g}x") + suffix
    return [], 1.0, ""


def search_codes(gray: np.ndarray, formats: Any,
                 max_candidates: int = MAX_CANDIDATES, allow_3x: bool = False, *,
                 labels_first: bool = False) -> tuple[list[tuple[Any, np.ndarray]], str]:
    """Decode every code candidate; returns (barcode, corners in gray px) without duplicates, and the first pass name."""
    decoded: list[tuple[Any, np.ndarray]] = []
    used = ""
    paper = []
    if labels_first:
        # Close-ups can fill the crop with paper; the overview blob finder intentionally excludes such large regions.
        from .text import find_labels
        h, w = gray.shape
        cands = []
        paper = find_labels(gray, min_short_px=24, max_labels=min(max_candidates, 4))
        for label in paper:
            corners = label.corners()
            x0, y0 = np.floor(corners.min(axis=0)).astype(int) - 16
            x1, y1 = np.ceil(corners.max(axis=0)).astype(int) + 16
            cands.append(("paper", (max(0, x0), max(0, y0), min(w, x1), min(h, y1))))
    else:
        cands = code_candidates(gray, max_candidates)
    # every crop is decoded on its own (side by side, lane SPEED); merged in the candidate order as before
    crops = pmap(lambda c: _decode_crop(gray[c[1][1]:c[1][3], c[1][0]:c[1][2]], formats, allow_3x), cands)
    for (kind, (x0, y0, _x1, _y1)), (found, scale, how) in zip(cands, crops):
        for b in found:
            corners = (_corners(b) + 0.5) / scale - 0.5 + np.array([x0, y0], np.float64)
            centre, size = corners.mean(axis=0), float(np.linalg.norm(corners[2] - corners[0]))
            if any(o.text == b.text and np.linalg.norm(c.mean(axis=0) - centre) < 0.5 * size for o, c in decoded):
                continue
            decoded.append((b, corners))
            used = used or kind + how
    if not decoded and paper:
        # A skewed sticker or nearby white trim can make an axis-aligned crop unreadable.
        from .text import upright_transform
        for label in paper[:2]:
            rotation, size = upright_transform(label, margin=4.0)
            upright = cv2.warpAffine(gray, rotation, size, flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
            found, scale, how = _decode_crop(upright, formats, allow_3x)
            if found:
                inverse = cv2.invertAffineTransform(rotation)
                for b in found:
                    corners = (_corners(b) + 0.5) / scale - 0.5
                    decoded.append((b, corners @ inverse[:, :2].T + inverse[:, 2]))
                used = "paper-deskew" + how
                break
    return decoded, used


@register_tool
class CodeRead(BaseTool):
    """code.read - decode DataMatrix / QR / Code128 (any zxing-cpp format) inside the ROI.

    Passes, stopping at the first that decodes: plain, CLAHE (local contrast), inverted (light-on-dark
    DPM), 2x upscale (small modules). The ROI's bounding box is decoded (quiet zones intact).
    search "anywhere": first find code candidates in the ROI (labels, dense-edge patches) and decode each crop,
    so a small code is read wherever it sits on a large ROI (whole part or whole frame); see the module notes.
    Params: formats (zxing-cpp names, default DataMatrix, QRCode, Code128); expected_regex (the decoded
    text must fully match; empty = any text); search (roi = the ROI as one image, the default; anywhere).
    Values: text, format, count (codes decoded), module_px (estimated module size), decode_pass (plain,
    clahe, inverted, upscale2x; with search anywhere also label / texture, -2x for the upscaled crop, -global
    for zxing's global-histogram binarizer).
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
        ParamSpec("upscale_3x", "bool", False, "search anywhere: also try 3x on small code candidates when 1x and 2x "
                  "read nothing (only slower when a read fails)"),
        ParamSpec("search", "enum", "roi", "Decode the ROI as one image, or find codes anywhere in it (labels, "
                  "code-like patches) first; labels = find paper stickers in a close-up", choices=SEARCH_MODES),
        ParamSpec("presence", "enum", "required", "required: no code is NG. if_present: no code is OK (count 0), "
                  "for one close-up of a label tour; judge the part's codes with code.summary",
                  choices=PRESENCE_MODES),
    )
    VALUES = (
        ValueSpec("text", "", "Decoded text", numeric=False),
        ValueSpec("format", "", "Code format", numeric=False),
        ValueSpec("count", "", "Codes decoded in the ROI", action="Missing or extra label: check the part."),
        ValueSpec("module_px", "px", "Estimated module size", action="Check print scale and focus."),
        ValueSpec("decode_pass", "", "Image pass that decoded (plain, clahe, inverted, upscale2x, label, texture)",
                  numeric=False),
        ValueSpec("texts", "", "Every code decoded in the ROI (' | ' between codes)", numeric=False),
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
        anywhere = params["search"] != "roi"
        decoded: list[tuple[Any, np.ndarray]] = []
        used, tried = "", ["code candidates"] if anywhere else []
        if anywhere:
            decoded, used = search_codes(gray, formats, allow_3x=bool(params["upscale_3x"]),
                                         labels_first=params["search"] == "labels")
        if not decoded:
            names = [n for n in PASSES if not (anywhere and n == "upscale2x" and gray.size > UPSCALE_MAX_PX)]

            def attempt(name: str) -> tuple[list[Any], float, Exception | None]:
                try:
                    view, scale = _pass_view(gray, name)
                    return [b for b in zxingcpp.read_barcodes(view, formats=formats, try_invert=False)
                            if b.valid], scale, None
                except Exception as exc:         # raised below only if the one-by-one loop would reach this pass
                    return [], 1.0, exc

            # the passes are tried side by side (lane SPEED); the first in PASSES order that decodes wins, as before
            for name, (found, scale, exc) in zip(names, pmap(attempt, names)):
                tried.append(name)
                if exc is not None:
                    raise exc
                if found:
                    used = name
                    decoded = [(b, (_corners(b) + 0.5) / scale - 0.5) for b in found]
                    break
        x0, y0 = region.box[0], region.box[1]
        decoded.sort(key=lambda item: (item[1][:, 1].min(), item[1][:, 0].min()))
        out.set("count", len(decoded))
        if not decoded:
            if params["presence"] == "if_present":
                # Nothing decoded on this image is not a fault by itself: code.summary judges the part's total.
                # (Failing "seen but unreadable" symbols was tried: zxing also reports checksum failures on
                # regular print, which would fail good parts.)
                out.set("decode_pass", "none")
                return
            raise ToolFailure(ToolStatus.NG, 20, "tried " + ", ".join(tried))
        chosen = decoded[0]
        if pattern is not None:
            chosen = next((d for d in decoded if pattern.fullmatch(d[0].text)), decoded[0])
        barcode, corners = chosen
        out.set("texts", " | ".join(b.text for b, _ in decoded))
        out.set("text", barcode.text)
        out.set("format", _format_name(barcode.format))
        out.set("module_px", module_size(barcode, corners, gray))
        out.set("decode_pass", used)
        for b, c in decoded:
            out.draw("polygon", c + np.array([x0, y0]), b.text)
        if pattern is not None and not pattern.fullmatch(barcode.text):
            raise ToolFailure(ToolStatus.NG, 21, f"read {barcode.text!r}, expected /{pattern.pattern}/")


EDGE_LEVEL = 30                # code.find: morphological gradient (grey levels) that counts as code-like texture


def code_likeness(crop: np.ndarray) -> float:
    """Share (0-1) of the crop that is busy light-and-dark texture: high for a code or a printed label, low for a
    bare label or a plain surface."""
    if crop.size == 0:
        return 0.0
    grad = cv2.morphologyEx(crop, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8))
    return float(np.mean(grad >= EDGE_LEVEL))


def _interior(gray: np.ndarray, box: Box, shrink: float = 0.12) -> np.ndarray:
    """The inside of a candidate: its own border (the edge of a label) would make any label look busy."""
    x0, y0, x1, y1 = box
    dx, dy = max(1, int((x1 - x0) * shrink)), max(1, int((y1 - y0) * shrink))
    return gray[y0 + dy:y1 - dy, x0 + dx:x1 - dx]


@register_tool
class CodeFind(BaseTool):
    """code.find - where is the code? Finds the most code-like spot in the ROI without decoding it (added 2026-11-21).

    For a code too small to decode in the overview image, such as an 18 x 18 Data Matrix at about 1 px per module
    in a picture of the whole part. code.find locates it; an aimed shot (CameraRole.aim, runtime/aim.py) then
    zooms in on it, and code.read decodes the close-up.
    Candidates are those of code.read search "anywhere": bright compact rectangles (labels) and compact dense-edge
    patches (codes printed or marked on the part). Only candidates centred inside the ROI count, so fixture the ROI
    to the part.
    Each candidate gets a code-likeness score: the share of its inside (its own border excluded) that is busy
    light-and-dark texture. A blank label scores low; one with a code or print scores high.
    Any label above min_score ranks before any bare texture, because codes on parts sit on labels far more often
    than they are marked straight onto the part. A weighting was tried first: on the grey arch liner it let a
    busy 21 x 24 px part corner (score 0.62-0.70) beat the label (0.26-0.43) in 2 of 13 live frames.
    Within a kind, the higher score wins; on a tie, the larger candidate.
    kinds = labels keeps labels only; order = position ranks top to bottom; rank picks the k-th candidate, so
    code.find tools with rank 1, 2, 3 give the targets of a label tour (one aimed role per label).
    Pose: the chosen candidate's centre in image px, angle 0. This is the point an aimed shot turns to.
    Values: count (candidates in the ROI), score (code-likeness of the chosen one, 0-1), x_px / y_px (its centre),
    w_px / h_px (its size), kind (label or texture).
    Default limits: count >= 1.
    Reasons: 1 count out of limits -> no label or code on the part (label missing or covered: check the part);
    2 fewer candidates than rank.
    """

    TYPE = "code.find"
    LABEL = "Code finder"
    CATEGORY = "identify"
    DESCRIPTION = "Finds where a code or its label is on the part, for an aimed close-up shot."
    PARAMS = (
        ParamSpec("min_score", "float", 0.1, "Least code-likeness (0-1) for a candidate to count",
                  minimum=0.0, maximum=1.0),
        ParamSpec("kinds", "enum", "any", "Candidates: labels and bare code-like texture, or labels only",
                  choices=("any", "labels")),
        ParamSpec("order", "enum", "score", "Rank by code-likeness, position (top to bottom), or largest label first",
                  choices=("score", "position", "size")),
        ParamSpec("rank", "int", 1, "Which candidate gives the pose: 1 = first, 2 = second, ...", minimum=1,
                  maximum=20),
        ParamSpec("min_area_mm2", "float", 0.0, "Smallest candidate area: keeps bright hardware such as metal clips "
                  "from counting as labels", "mm2", minimum=0.0),
        ParamSpec("exclude_tools", "str_list", [], "Skip the spots earlier code.find tools chose: a date sticker "
                  "search that must not land on the Data Matrix label"),
    )
    REASONS = {2: ("Fewer candidates than the rank",
                   "Fewer labels or codes on the part than expected: check the part.")}
    VALUES = (
        ValueSpec("count", "", "Code candidates in the ROI", action="Label missing or covered: check the part."),
        ValueSpec("score", "", "Code-likeness of the chosen candidate (0-1)"),
        ValueSpec("x_px", "px", "Centre x of the chosen candidate"),
        ValueSpec("y_px", "px", "Centre y of the chosen candidate"),
        ValueSpec("w_px", "px", "Width of the chosen candidate"),
        ValueSpec("h_px", "px", "Height of the chosen candidate"),
        ValueSpec("kind", "", "label or texture", numeric=False),
    )
    DEFAULT_LIMITS = {"count": Limits(lo=1)}
    PROVIDES_POSE = True

    def evaluate(self, ctx: ToolContext, img: FrameImage, params: dict[str, Any], out: ResultBuilder) -> None:
        region = self.region(ctx, img, out)
        gray = img.gray_u8(region.box)
        x0, y0 = region.box[0], region.box[1]
        mask = region.mask
        found: list[tuple[int, float, int, str, Box, float]] = []
        skip = _chosen_boxes(ctx, params["exclude_tools"])
        threshold = _label_threshold(gray)
        for kind, (bx0, by0, bx1, by1), _ in code_blobs(gray):
            if params["kinds"] == "labels" and kind != "label":
                continue
            area = _rect_area(gray, (bx0, by0, bx1, by1), threshold) if kind == "label" else (bx1 - bx0) * (by1 - by0)
            if area / ctx.px_per_mm ** 2 < params["min_area_mm2"]:
                continue                                  # bright hardware (clips), or a smaller label than wanted
            cx, cy = (bx0 + bx1) // 2, (by0 + by1) // 2
            if mask is not None and not mask[min(cy, mask.shape[0] - 1), min(cx, mask.shape[1] - 1)]:
                continue
            if any(sx0 <= x0 + cx <= sx1 and sy0 <= y0 + cy <= sy1 for sx0, sy0, sx1, sy1 in skip):
                continue                                  # another finder's choice, e.g. the Data Matrix label
            score = code_likeness(_interior(gray, (bx0, by0, bx1, by1)))
            if score < params["min_score"]:
                continue
            found.append((0 if kind == "label" else 1, -score, -(bx1 - bx0) * (by1 - by0), kind, (bx0, by0, bx1, by1),
                          score))
        if params["order"] == "position":        # reading order: top to bottom, then left to right
            found.sort(key=lambda f: ((f[4][1] + f[4][3]) / 2.0, (f[4][0] + f[4][2]) / 2.0))
        elif params["order"] == "size":
            found.sort(key=lambda f: (f[0], f[2], f[1]))
        else:
            found.sort(key=lambda f: f[:3])
        pick = params["rank"] - 1
        out.set("count", len(found))
        for i, (_, _, _, kind, (bx0, by0, bx1, by1), _) in enumerate(found):
            if i != pick:
                out.draw("polygon", _box_corners(bx0 + x0, by0 + y0, bx1 + x0, by1 + y0), kind, style="info")
        if not found:
            raise ToolFailure(ToolStatus.NG, 1, "no label or code-like spot in the ROI")
        if pick >= len(found):
            raise ToolFailure(ToolStatus.NG, 2, f"only {len(found)} candidate(s), none ranked {pick + 1}")
        _, _, _, kind, (bx0, by0, bx1, by1), score = found[pick]
        x, y = x0 + (bx0 + bx1 - 1) / 2.0, y0 + (by0 + by1 - 1) / 2.0
        out.set("score", score)
        out.set("x_px", x)
        out.set("y_px", y)
        out.set("w_px", float(bx1 - bx0))
        out.set("h_px", float(by1 - by0))
        out.set("kind", kind)
        out.pose = Pose2D(x, y, 0.0, float(ctx.px_per_mm))
        out.draw("polygon", _box_corners(bx0 + x0, by0 + y0, bx1 + x0, by1 + y0), f"code? ({kind})")


def _chosen_boxes(ctx: ToolContext, tool_ids: Any) -> list[tuple[float, float, float, float]]:
    """Image boxes (x0, y0, x1, y1) chosen by the listed earlier code.find tools, grown by a quarter of their size on
    each side. Added 2026-11-22 for the Midnight fixture program: by code-likeness the date sticker and the Data
    Matrix label swap places from part to part, so the sticker search skips whatever the label search chose."""
    boxes: list[tuple[float, float, float, float]] = []
    for tool_id in tool_ids or ():
        res = ctx.upstream.get(tool_id)
        if res is None:                                   # lane REVIEW F8: never skip an exclusion without a word
            raise ParamError(f"exclude_tools: '{tool_id}' has no result before this tool: list it earlier in the "
                             f"program, on the same camera role, or check the name")
        if res.status in (ToolStatus.DISABLED, ToolStatus.ERROR, ToolStatus.NOT_EXECUTED):
            # lane REVIEW2 R3: a finder that is switched off or did not run chose no spot; skipping nothing would let
            # this search land on the very spot it must avoid
            raise ParamError(f"exclude_tools: '{tool_id}' is {res.status.name}: its spot cannot be skipped")
        values = res.values or {}
        try:
            x, y, w, h = (float(values[k]) for k in ("x_px", "y_px", "w_px", "h_px"))
        except (KeyError, TypeError, ValueError):
            continue                                      # that finder found nothing: nothing to skip
        boxes.append((x - 0.75 * w, y - 0.75 * h, x + 0.75 * w, y + 0.75 * h))
    return boxes


def _box_corners(x0: float, y0: float, x1: float, y1: float) -> np.ndarray:
    return np.array([[x0, y0], [x1 - 1, y0], [x1 - 1, y1 - 1], [x0, y1 - 1]], np.float64)


@register_tool
class CodeSummary(BaseTool):
    """code.summary - every code read on the part, from all code.read tools before it (added 2026-11-21).

    For codes read on several images, such as a label tour (one aimed close-up per label, CameraRole.aim), where
    any single close-up may rightly hold no code. Put this tool LAST in the program: it collects the decoded
    codes of the code.read tools listed in param tools (empty = every code.read result before it) and judges the
    part on the total. Repeats of one code (two overlapping close-ups) count once.
    Values: count (distinct codes), texts (" | " between codes), formats.
    Default limits: count >= 1; teach sets the exact count of the OK parts.
    Reasons: 1 count out of limits -> fewer or more codes read than expected (label missing, covered or
    unreadable); 21 no code matches expected_regex -> wrong label or part number.
    """

    TYPE = "code.summary"
    LABEL = "Codes on the part"
    CATEGORY = "identify"
    DESCRIPTION = "Lists every code read on the part and checks how many there are."
    PARAMS = (
        ParamSpec("tools", "str_list", [], "code.read tool ids to collect (empty = all before this tool)"),
        ParamSpec("expected_regex", "str", None, "At least one code must match this (empty = any)", nullable=True),
    )
    VALUES = (
        ValueSpec("count", "", "Distinct codes read on the part", teach="both", floor=0.5, rel=0.0,
                  action="Label missing, covered or unreadable: check the part."),
        ValueSpec("texts", "", "Every code read (' | ' between codes)", numeric=False),
        ValueSpec("formats", "", "Their formats", numeric=False),
    )
    REASONS = {21: ("No code matches", "Wrong label or part number: quarantine the part, check the label stock.")}
    DEFAULT_LIMITS = {"count": Limits(lo=1)}

    def evaluate(self, ctx: ToolContext, img: FrameImage, params: dict[str, Any], out: ResultBuilder) -> None:
        try:
            pattern = re.compile(params["expected_regex"]) if params["expected_regex"] is not None else None
        except re.error as exc:
            raise ParamError(f"expected_regex is not a valid regular expression: {exc}") from exc
        wanted = list(params["tools"])
        texts: list[str] = []
        formats: list[str] = []
        for tool_id, res in ctx.upstream.items():
            if wanted and tool_id not in wanted:
                continue
            values = res.values or {}
            if "decode_pass" not in values or not (res.status == ToolStatus.OK or values.get("judgement") == "OK"):
                continue                                  # not a code.read result, or nothing trustworthy in it
            found = [t for t in str(values.get("texts") or values.get("text") or "").split(" | ") if t]
            for text in found:
                if text not in texts:
                    texts.append(text)
                    formats.append(str(values.get("format") or ""))
        out.set("count", len(texts))
        out.set("texts", " | ".join(texts))
        out.set("formats", " | ".join(formats))
        if pattern is not None and texts and not any(pattern.fullmatch(t) for t in texts):
            raise ToolFailure(ToolStatus.NG, 21, f"read {' | '.join(texts)!r}, expected /{pattern.pattern}/")
