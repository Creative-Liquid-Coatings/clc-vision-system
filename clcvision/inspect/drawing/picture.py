"""Pictures of drawings (2026-11-25, lane DRAW): PNG / JPEG / BMP / TIFF scans or exports of a drawing.

Two kinds are understood: a filled silhouette (dark part on a light sheet) and a line drawing (outline and holes drawn
as strokes). Small separate marks (text, arrows, dimension numbers) are dropped before the outline is traced; a sheet
border is skipped. The scale is only known when the user gives it (mm per pixel or dots per inch); otherwise the model
stays in picture pixels and a comparison takes the size from the part (and says so).
"""
from __future__ import annotations

import struct
from typing import Any

import cv2
import numpy as np

from .geometry import Primitive
from .model import DrawingError, build

MAX_BYTES = 60 * 1024 * 1024
MAX_PIXELS = 80_000_000


def file_dpi(data: bytes) -> float | None:
    """Dots per inch written in a PNG (pHYs) or JPEG (JFIF) file, if any."""
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            pos = 8
            while pos + 8 <= len(data) and pos < 1_000_000:
                ln = struct.unpack(">I", data[pos:pos + 4])[0]
                typ = data[pos + 4:pos + 8]
                if typ == b"pHYs" and ln >= 9:
                    px, py, unit = struct.unpack(">IIB", data[pos + 8:pos + 17])
                    if unit == 1 and px > 0:
                        return px * 0.0254
                    return None
                if typ == b"IDAT":
                    return None
                pos += 12 + ln
        if data[:2] == b"\xff\xd8" and data[6:11] == b"JFIF\x00":
            unit = data[13]
            xd = struct.unpack(">H", data[14:16])[0]
            if unit == 1 and xd > 1:
                return float(xd)
            if unit == 2 and xd > 1:
                return xd * 2.54
    except (struct.error, IndexError):
        return None
    return None


def _contour_depths(hier: np.ndarray) -> list[int]:
    n = len(hier)
    depth = [0] * n
    for i in range(n):
        d, p = 0, hier[i][3]
        while p != -1 and d < 100:
            d, p = d + 1, hier[p][3]
        depth[i] = d
    return depth


def trace_picture(grey: np.ndarray) -> tuple[np.ndarray, dict[str, Any]]:
    """Part mask (255 = part material) of a drawing picture and how it was found."""
    h, w = grey.shape[:2]
    blur = cv2.GaussianBlur(grey, (3, 3), 0)
    _t, ink = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    border = np.concatenate([ink[0, :], ink[-1, :], ink[:, 0], ink[:, -1]])
    if float((border > 0).mean()) > 0.6:              # light lines on a dark sheet
        ink = 255 - ink
    # drop small separate marks (text, arrows): components much smaller than the picture
    n, lab, st, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    small = max(h, w) * 0.03
    keep = np.zeros(n, bool)
    for i in range(1, n):
        bw, bh = st[i, cv2.CC_STAT_WIDTH], st[i, cv2.CC_STAT_HEIGHT]
        keep[i] = max(bw, bh) >= small
    ink = (keep[lab]).astype(np.uint8) * 255
    if not ink.any():
        raise DrawingError("No drawing lines found in the picture.",
                           "Use a sharp, high-contrast picture of the drawing (dark lines on white).")
    contours, hier = cv2.findContours(ink, cv2.RETR_TREE, cv2.CHAIN_APPROX_NONE)
    hier = hier[0]
    depth = _contour_depths(hier)
    areas = [cv2.contourArea(c) for c in contours]
    # sheet border: an outer contour covering almost the whole picture
    base_depth = 0
    tops = [i for i in range(len(contours)) if depth[i] == 0]
    big = max(tops, key=lambda i: areas[i])
    x, y, bw, bh = cv2.boundingRect(contours[big])
    rect_like = areas[big] > 0.9 * bw * bh
    frame = bw * bh > 0.85 * w * h and rect_like
    if frame:
        # the part sits inside the border: contours two levels deeper start the part
        base_depth = 2
        inner = [i for i in range(len(contours)) if depth[i] == 2]
        if not inner:
            raise DrawingError("Only a sheet border was found in the picture, no part outline.")
        big = max(inner, key=lambda i: areas[i])
    filled = np.zeros((h, w), np.uint8)
    cv2.drawContours(filled, contours, big, 255, -1)
    ink_share = float(((ink > 0) & (filled > 0)).sum()) / max(1.0, float((filled > 0).sum()))
    sw = 1
    half = 0.0
    if ink_share > 0.6:
        mode = "silhouette"
        mask = np.zeros((h, w), np.uint8)
        cv2.drawContours(mask, contours, big, 255, -1)
        for i in range(len(contours)):
            if hier[i][3] == big and areas[i] > 4:
                cv2.drawContours(mask, contours, i, 0, -1)
    else:
        mode = "line drawing"
        # stroke width = ink area / half the ink edge length; the mask is grown by half of it (to the stroke centres)
        inked = ((ink > 0) & (filled > 0)).astype(np.uint8) * 255
        edges, _h = cv2.findContours(inked, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
        edge_len = sum(cv2.arcLength(c, True) for c in edges) or 1.0
        stroke = 2.0 * float((inked > 0).sum()) / edge_len
        sw = max(0, int(round(stroke / 2.0)))
        # QA2 #19: the mask is NOT grown here any more (a whole-pixel dilation by round(stroke / 2) put hole edges
        # up to a pixel past the stroke centre: holes read 1.7 % large); read_picture moves every traced edge to the
        # stroke centre line with sub-pixel precision instead (half the measured stroke width)
        half = max(0.0, stroke / 2.0)
        mask = np.zeros((h, w), np.uint8)
        # descendants of 'big': odd relative depth = inner edge of a stroke (material starts), even = outer edge of the
        # next stroke; material regions are relative depth 1 mod 4, hole interiors 3 mod 4
        members = []
        for i in range(len(contours)):
            p, d = i, 0
            while p != -1 and p != big:
                p, d = hier[p][3], d + 1
            if p == big and i != big:
                members.append((d, i))
        members.sort()
        for d, i in members:
            if d % 2 == 0:
                continue
            region = np.zeros((h, w), np.uint8)
            cv2.drawContours(region, contours, i, 255, -1)
            if d % 4 == 1:
                mask[region > 0] = 255
            else:
                mask[region > 0] = 0
        if not mask.any():
            raise DrawingError("The outline in the picture is not closed.",
                               "Use a picture where the part outline is one closed line.")
        mask = cv2.bitwise_and(mask, filled)
    # where the true edge lies from the traced pixel centres (+ = the material grows), outer edge / hole edge:
    # a filled silhouette's edge is half a pixel beyond its boundary pixels; on a line drawing the material mask
    # includes the innermost ink pixels of the outline stroke (half a stroke minus half a pixel short of the centre).
    # Holes are cleared with their boundary pixels (drawContours fills the traced pixels too), so the material
    # starts one pixel later: 1.5 px back (minus half a stroke on a line drawing)
    offsets = (0.5, 1.5) if mode == "silhouette" else (half - 0.5, 1.5 - half)
    return mask, {"mode": mode, "stroke_px": sw, "half_stroke_px": round(half, 3), "sheet_border": bool(frame),
                  "base_depth": base_depth, "edge_offset_px": [round(offsets[0], 3), round(offsets[1], 3)]}


def _offset_edge(pts: np.ndarray, dist: float, outer: bool) -> np.ndarray:
    """Move a traced mask edge (pixel centres of the boundary pixels) by 'dist' px away from the material: + = the
    material grows. For an outer edge that is outwards, for a hole edge into the hole."""
    if len(pts) < 5 or abs(dist) < 1e-6:
        return pts
    t = np.roll(pts, -2, axis=0) - np.roll(pts, 2, axis=0)
    n = np.column_stack([t[:, 1], -t[:, 0]])
    ln = np.hypot(n[:, 0], n[:, 1])
    ln[ln == 0] = 1.0
    n /= ln[:, None]
    # orient n out of the polygon (probe with the shoelace sign: positive area = clockwise in image coordinates)
    x, y = pts[:, 0], pts[:, 1]
    signed = 0.5 * float((x * np.roll(y, -1) - np.roll(x, -1) * y).sum())
    if signed < 0:
        n = -n
    # n now points out of the traced loop; material lies inside an outer loop and outside a hole loop
    return pts + n * (dist if outer else -dist)


def read_picture(data: bytes, *, mm_per_px: float | None = None, dpi: float | None = None) -> dict[str, Any]:
    if len(data) > MAX_BYTES:
        raise DrawingError("The picture is larger than 60 MB.")
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_GRAYSCALE)
    if img is None:
        raise DrawingError("Not a picture this station can read.", "Upload a PNG or JPEG of the drawing, or a DXF/SVG.")
    if img.shape[0] * img.shape[1] > MAX_PIXELS:
        raise DrawingError("The picture is too large (more than 80 megapixels).")
    mask, how = trace_picture(img)
    warnings: list[str] = []
    fdpi = file_dpi(data)
    if mm_per_px and mm_per_px > 0:
        scale, units, known, note = float(mm_per_px), "mm", True, f"scale set by the user: {mm_per_px:g} mm per pixel"
    elif dpi and dpi > 0:
        scale, units, known, note = 25.4 / float(dpi), "mm", True, f"scale set by the user: {dpi:g} dots per inch"
    else:
        scale, units, known = 1.0, "px", False
        note = "picture of a drawing without a scale: sizes are in picture pixels"
        warnings.append("The picture has no scale, so the drawing is in pixels. A comparison takes the size from the "
                        "part; give mm per pixel or dpi on upload to compare real sizes.")
    contours, hier = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    off_outer, off_hole = (float(v) for v in how.get("edge_offset_px") or (0.0, 0.0))
    prims = []
    for ci, c in enumerate(contours):
        if cv2.contourArea(c) < 9:
            continue
        pts = c.reshape(-1, 2).astype(np.float64)
        outer = hier is None or hier[0][ci][3] == -1
        # QA2 #19: from the traced pixel centres to the true edge (silhouette) or the stroke centre line (line drawing)
        pts = _offset_edge(pts, off_outer if outer else off_hole, outer)
        # pixel-centre contour of the mask: smooth the staircase a little
        if len(pts) >= 9:
            kern = np.ones(5) / 5.0
            xs = np.convolve(np.concatenate([pts[-2:, 0], pts[:, 0], pts[:2, 0]]), kern, mode="valid")
            ys = np.convolve(np.concatenate([pts[-2:, 1], pts[:, 1], pts[:2, 1]]), kern, mode="valid")
            pts = np.column_stack([xs, ys])
        prims.append(Primitive(pts * scale, True, "traced", "picture"))
    if not prims:
        raise DrawingError("No part outline found in the picture.")
    info = {**how, "width_px": int(img.shape[1]), "height_px": int(img.shape[0]), "mm_per_px": scale if known else None,
            "file_dpi": fdpi}
    return build(prims, fmt="picture", units=units, scale_known=known, unit_note=note, warnings=warnings,
                 join_tol=scale * 0.5, traced=True, info=info)
