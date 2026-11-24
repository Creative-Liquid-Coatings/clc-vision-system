"""Readability check on master images from a fixed camera (night 2, lane SETUP, 2026-11-23).

Answers in the first minutes with a new camera position: can this picture work for the arch liner?

* Data Matrix module size (px per module). Read with code.read's own "anywhere" search (labels and code-like
  patches, 1x / 2x / 3x crops); when nothing decodes, estimated from the size of the label it sits on (the 18 x 18
  code is about 0.193 of the label's long side on the RH arch liner label, measured on the zoom-14000 close-ups:
  label 669 px, code 131 px, so module ~ long side / 93). Verdicts: >= 3 px good, 2-3 marginal, < 2 too small.
  code.read notes: about 3 px per module reads but is marginal, about 2 px reads nothing.
* Date-sticker print height (px): capital height of the print on the sticker (text.char_height on the sticker cut out
  at its own angle). >= 15 px good, 9-15 marginal, < 9 too small (text.read scales print to 32 px before OCR, and
  below about 9 px the strokes merge).
* Focus: 10-90 % edge width (px) of the Data Matrix modules or the label edge, from contrast / steepest gradient
  (a Gaussian-blurred step of contrast C has a steepest slope of C / (sigma * sqrt(2 pi)) and a 10-90 % width of
  2.56 sigma). <= 2.5 px sharp, <= 4 px soft, more blurred. Also the quality.image Tenengrad value for the record.
* Exposure: clipped share of the part area and of the label paper, dark share of the part area.
"""
from __future__ import annotations

import math
import re
from typing import Any

import cv2
import numpy as np

from ..tools.code import (
    _formats,
    _label_threshold,
    _rect_area,
    code_blobs,
    code_likeness,
    module_size,
    search_codes,
)
from ..tools.text import TextRegion, char_height, find_labels, print_edge_px, upright

DM_GOOD, DM_MARGINAL = 3.0, 2.0
PRINT_GOOD, PRINT_MARGINAL = 15.0, 9.0
EDGE_SHARP, EDGE_SOFT = 2.5, 4.0
CLIP_LEVEL, DARK_LEVEL = 250, 8
PAPER_DIM = 100.0        # label paper median below this grey level: too dark (the part itself may be black)
BRIGHT_DIM = 80.0        # without a label: the part's brightest 1 % below this: too dark
LABEL_TO_MODULE = 93.0          # label long side / module size on the RH arch liner label (18 x 18 code)
STICKER_PRINT_RATIO = 0.27      # capital height / sticker short side on the CLC date sticker (close-ups)
ARCH_RE = re.compile(r"\d{5}[A-Z]6303458\d[A-Z]{2}\d{6}")
CLOSER = "Move the camera closer or use a higher-resolution camera."

Box = tuple[int, int, int, int]


def region_box(region: Any, shape: tuple[int, ...]) -> Box:
    """(x0, y0, x1, y1) of a {x, y, w, h} region clipped to the image; the whole image when region is empty."""
    h, w = shape[:2]
    if not region:
        return 0, 0, w, h
    try:
        x, y, rw, rh = (float(region[k]) for k in ("x", "y", "w", "h"))
    except (KeyError, TypeError, ValueError):
        raise ValueError("region must be {x, y, w, h} in image pixels") from None
    if not all(math.isfinite(v) for v in (x, y, rw, rh)):
        raise ValueError("region must hold finite numbers")
    x0, y0 = max(0, int(round(x))), max(0, int(round(y)))
    x1, y1 = min(w, int(round(x + rw))), min(h, int(round(y + rh)))
    if x1 - x0 < 32 or y1 - y0 < 32:
        raise ValueError("the part area is smaller than 32 x 32 pixels")
    return x0, y0, x1, y1


def gray_u8(image: np.ndarray) -> np.ndarray:
    if image.ndim == 3:
        image = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    if image.dtype != np.uint8:
        image = cv2.convertScaleAbs(image, alpha=255.0 / max(1.0, float(image.max())))
    return image


def _verdict(value: float | None, good: float, marginal: float) -> str:
    if value is None:
        return "not_found"
    return "good" if value >= good else "marginal" if value >= marginal else "too_small"


def label_candidates(gray: np.ndarray, box: Box) -> list[dict[str, Any]]:
    """Bright compact labels in box (image px), largest first: box, rect area, code-likeness."""
    x0, y0, x1, y1 = box
    sub = gray[y0:y1, x0:x1]
    threshold = _label_threshold(sub)
    out = []
    for kind, (bx0, by0, bx1, by1), _ in code_blobs(sub, max_candidates=24):
        if kind != "label":
            continue
        b = (bx0, by0, bx1, by1)
        inner = sub[by0 + max(1, (by1 - by0) // 8):by1 - max(1, (by1 - by0) // 8),
                    bx0 + max(1, (bx1 - bx0) // 8):bx1 - max(1, (bx1 - bx0) // 8)]
        out.append({"box": [bx0 + x0, by0 + y0, bx1 + x0, by1 + y0], "area": float(_rect_area(sub, b, threshold)),
                    "score": float(code_likeness(inner))})
    out.sort(key=lambda c: -c["area"])
    return out


def find_data_matrix(gray: np.ndarray, box: Box) -> dict[str, Any] | None:
    """The arch liner's Data Matrix decoded anywhere in box (image px), or None."""
    x0, y0, x1, y1 = box
    sub = gray[y0:y1, x0:x1]
    decoded, used = search_codes(sub, _formats(["DataMatrix"]), allow_3x=True)
    if not decoded:
        return None
    barcode, corners = next(((b, c) for b, c in decoded if ARCH_RE.fullmatch(b.text)), decoded[0])
    m = module_size(barcode, corners, sub)
    pts = corners + np.array([x0, y0], np.float64)
    return {"text": barcode.text, "module_px": round(float(m), 2) if m else None, "decode_pass": used,
            "corners": [[round(float(x), 1), round(float(y), 1)] for x, y in pts],
            "centre": [round(float(pts[:, 0].mean()), 1), round(float(pts[:, 1].mean()), 1)]}


def _inside(pt, box) -> bool:
    return box[0] <= pt[0] <= box[2] and box[1] <= pt[1] <= box[3]


def _overlap(a, b) -> bool:
    return not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])


def sticker_print(gray: np.ndarray, box: list[int], rect: tuple | None = None) -> dict[str, Any] | None:
    """The sticker in box cut out at its own angle: its region (image px) and the capital height of its print.
    rect (cx, cy, long, short, angle; image px) is the paper blob's own rectangle, used when the label search of
    text.read does not find the sticker on its own (a white sticker on a white part)."""
    x0, y0, x1, y1 = box
    side = max(x1 - x0, y1 - y0)
    pad = int(0.3 * side) + 4
    cx0, cy0 = max(0, x0 - pad), max(0, y0 - pad)
    cx1, cy1 = min(gray.shape[1], x1 + pad), min(gray.shape[0], y1 + pad)
    crop = gray[cy0:cy1, cx0:cx1]
    short = min(x1 - x0, y1 - y0)
    regions = find_labels(crop, max(8.0, 0.3 * short), 2, scale=2 if short < 80 else 4)
    reg = regions[0] if regions else None
    if rect is not None:
        own = TextRegion(rect[0] - cx0, rect[1] - cy0, rect[2], rect[3], rect[4])
        if reg is None or math.hypot(reg.cx - own.cx, reg.cy - own.cy) > 0.5 * own.length                 or reg.length > 1.6 * own.length or reg.width > 1.5 * own.width:
            reg = own
    if reg is None:
        return None
    patch = upright(crop, reg)
    smooth = cv2.medianBlur(patch, 3)
    if float(np.median(smooth)) < 100:
        smooth = 255 - smooth
    _, ink = cv2.threshold(smooth, 0, 1, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    h = char_height(ink)
    edge = print_edge_px(patch)
    return {"print_px": round(float(h), 1) if h else None, "edge_px": round(float(edge), 1) if edge is not None else None, "short_px": round(float(reg.width), 1),
            "long_px": round(float(reg.length), 1), "angle_deg": round(float(reg.angle), 1),
            "centre": [round(float(reg.cx + cx0), 1), round(float(reg.cy + cy0), 1)]}


def edge_width(gray: np.ndarray, box: list[int] | Box) -> float | None:
    """10-90 % edge width (px) of the sharpest edges in box: 1.02 x contrast / steepest slope."""
    x0, y0, x1, y1 = (int(v) for v in box)
    sub = gray[max(0, y0):y1, max(0, x0):x1].astype(np.float32)
    if sub.size < 64:
        return None
    contrast = float(np.percentile(sub, 97) - np.percentile(sub, 3))
    if contrast < 20:
        return None
    gx = cv2.Sobel(sub, cv2.CV_32F, 1, 0, ksize=3) / 8.0
    gy = cv2.Sobel(sub, cv2.CV_32F, 0, 1, ksize=3) / 8.0
    slope = float(np.percentile(np.hypot(gx, gy), 99))
    if slope <= 1e-3:
        return None
    return round(1.0226 * contrast / slope, 2)


def tenengrad(gray: np.ndarray, box: Box) -> float:
    x0, y0, x1, y1 = box
    sub = gray[y0:y1, x0:x1].astype(np.float32)
    gx = cv2.Sobel(sub, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(sub, cv2.CV_32F, 0, 1, ksize=3)
    return round(float((gx * gx + gy * gy).mean()), 1)


def check(image: np.ndarray, region: Any = None, *, read_sticker=None) -> dict[str, Any]:
    """Readability of one master image (plain-words messages in each item's "message").

    read_sticker(box) -> text | None (optional): reads the date on a sticker candidate, used to tell the sticker
    from other small labels (OCR is slow, so the caller decides)."""
    gray = gray_u8(image)
    box = region_box(region, gray.shape)
    labels = label_candidates(gray, box)
    dm = find_data_matrix(gray, box)
    out: dict[str, Any] = {"image_size": [int(gray.shape[1]), int(gray.shape[0])], "region": list(box)}
    dm_label = None
    if dm is not None:
        dm_label = next((c for c in labels if _inside(dm["centre"], c["box"])), None)
        module = dm["module_px"]
        estimated = False
    else:
        shaped = [c for c in labels if c["score"] >= 0.1 and 1.4 <= _aspect(c["box"]) <= 2.8]
        dm_label = shaped[0] if shaped else None
        module = round(max(_sides(dm_label["box"])) / LABEL_TO_MODULE, 2) if dm_label else None
        estimated = dm_label is not None
    verdict = _verdict(module, DM_GOOD, DM_MARGINAL)
    msg = {"good": "Code: {m} px per module - good.",
           "marginal": "Code: {m} px per module - marginal. It reads, but a closer camera is safer.",
           "too_small": "Code: {m} px per module - too small. " + CLOSER,
           "not_found": "Code: no Data Matrix label found. Check that the label faces the camera."}[verdict]
    if verdict == "too_small" and dm is None:
        msg = "Code: about {m} px per module (from the label size), it cannot be read - too small. " + CLOSER
    elif verdict != "not_found" and dm is None:
        msg = "Code: about {m} px per module (from the label size), but it did not read. Check focus and light."
        verdict = "marginal" if verdict == "good" else verdict
    out["code"] = {"verdict": verdict, "module_px": module, "estimated": estimated, "read": dm is not None,
                   "text": dm["text"] if dm else None, "corners": dm["corners"] if dm else None,
                   "label_box": dm_label["box"] if dm_label else None,
                   "label_area": dm_label["area"] if dm_label else None,
                   "message": msg.format(m="%.1f" % module if module is not None else "?")}
    out["sticker"] = _sticker(gray, box, dm_label, read_sticker)
    width = None
    if dm is not None:
        xs = [p[0] for p in dm["corners"]]
        ys = [p[1] for p in dm["corners"]]
        width = edge_width(gray, (min(xs), min(ys), max(xs) + 1, max(ys) + 1))
    elif dm_label is not None:
        width = edge_width(gray, _grow(dm_label["box"], 4, gray.shape))
    elif labels:                   # a blurred code is not code-like any more: the biggest bright label's edge
        width = edge_width(gray, _grow(labels[0]["box"], 4, gray.shape))
    if width is None:              # no label at all: the sharpest edges of the part area
        width = edge_width(gray, box)
    fv = "unknown" if width is None else "sharp" if width <= EDGE_SHARP else "soft" if width <= EDGE_SOFT else "blurred"
    out["focus"] = {"verdict": fv, "edge_px": width, "tenengrad": tenengrad(gray, box),
                    "message": {"sharp": "Focus: sharp (edges %s px).",
                                "soft": "Focus: a little soft (edges %s px). Turn the focus ring slowly and check again.",
                                "blurred": "Focus: blurred (edges %s px). Focus the lens on the label.",
                                "unknown": "Focus: no label edge to measure.%s"}[fv] % (width if width else "")}
    out["exposure"] = _exposure(gray, box, dm_label)
    order = {"good": 0, "sharp": 0, "ok": 0, "marginal": 1, "soft": 1, "unknown": 1, "not_found": 2,
             "too_small": 3, "blurred": 3, "too_bright": 2, "too_dark": 2}
    worst = max(order.get(out[k]["verdict"], 1) for k in ("code", "sticker", "focus", "exposure"))
    out["overall"] = "good" if worst == 0 else "marginal" if worst == 1 else "poor"
    out["can_work"] = out["code"]["verdict"] in ("good", "marginal") and \
        out["sticker"]["verdict"] in ("good", "marginal")
    return out


def _aspect(box) -> float:
    w, h = _sides(box)
    return max(w, h) / max(1.0, min(w, h))


def _sides(box) -> tuple[float, float]:
    return float(box[2] - box[0]), float(box[3] - box[1])


def _grow(box, px, shape) -> Box:
    return (max(0, box[0] - px), max(0, box[1] - px), min(shape[1], box[2] + px), min(shape[0], box[3] + px))


def paper_blobs(gray: np.ndarray, box: Box) -> list[dict[str, Any]]:
    """Bright compact paper blobs in box (image px), largest first, at the label level of code.find and at a high level
    just under the brightest paper. The high level separates a white sticker from a white part (its bright rim and
    glare merge with the sticker at the label level); unlike code.find's candidates, long stickers up to 6.5 : 1 count
    (the CLC date sticker is about 3.96 : 1, at code.find's 4 : 1 limit)."""
    x0, y0, x1, y1 = box
    sub = gray[y0:y1, x0:x1]
    levels = {round(_label_threshold(sub)), round(max(200.0, float(np.percentile(sub, 99.7)) - 12.0))}
    out: list[dict[str, Any]] = []
    for level in sorted(levels):
        mask = cv2.morphologyEx((sub >= level).astype(np.uint8), cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
        n, lab, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        for i in range(1, n):
            bx, by, bw, bh, area = (int(v) for v in stats[i])
            if area < 150 or area > 0.25 * sub.size:
                continue
            blob = (lab[by:by + bh, bx:bx + bw] == i).astype(np.uint8)
            contours, _ = cv2.findContours(blob, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            (rcx, rcy), (rw, rh), ang = cv2.minAreaRect(max(contours, key=cv2.contourArea))
            if rw * rh <= 0 or area / (rw * rh) < 0.6 or max(rw, rh) / max(1.0, min(rw, rh)) > 6.5:
                continue
            b = [bx + x0, by + y0, bx + bw + x0, by + bh + y0]
            if any(_iou(b, o["box"]) > 0.5 for o in out):
                continue
            rect = (float(rcx + bx + x0), float(rcy + by + y0), float(max(rw, rh)), float(min(rw, rh)),
                    float(ang + 90.0 if rw < rh else ang))
            out.append({"box": b, "area": float(rw * rh), "score": 0.0, "rect": rect})
    out.sort(key=lambda c: -c["area"])
    return out


def _iou(a, b) -> float:
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def _sticker(gray, box, dm_label, read_sticker) -> dict[str, Any]:
    ref = dm_label["area"] if dm_label else None
    labels = paper_blobs(gray, box)
    cands = [c for c in labels if dm_label is None or not _overlap(c["box"], dm_label["box"])]
    if ref:
        cands = [c for c in cands if 0.03 * ref <= c["area"] <= 0.8 * ref]
    cands = [c for c in cands if min(_sides(c["box"])) >= 8][:14]
    items = []
    for c in cands:
        sp = sticker_print(gray, c["box"], c.get("rect"))
        if sp is None:
            continue
        ratio = sp["long_px"] / max(1.0, sp["short_px"])
        if not 2.0 <= ratio <= 6.5:
            continue
        # sticker-like first: print of character size found and the CLC sticker's long shape (about 4 : 1)
        rank = (0 if sp["print_px"] else 1, 0 if 2.8 <= ratio <= 5.5 else 1, -c["area"])
        items.append((rank, {**c, **sp, "text": None}))
    items.sort(key=lambda it: it[0])
    best = items[0][1] if items else None
    if read_sticker is not None:
        for _, item in items[:4]:
            text = read_sticker(item["box"])
            if text:
                best = {**item, "text": text}
                break
    if best is None:
        return {"verdict": "not_found", "print_px": None, "box": None, "text": None, "estimated": False,
                "message": "Sticker: no date sticker found. Put a dated CLC sticker on the part for the pictures."}
    h, estimated = best["print_px"], False
    if h is None:
        h, estimated = round(STICKER_PRINT_RATIO * best["short_px"], 1), True
    verdict = _verdict(h, PRINT_GOOD, PRINT_MARGINAL)
    msg = {"good": "Sticker print: %s px high - good.",
           "marginal": "Sticker print: %s px high - marginal. A closer camera is safer.",
           "too_small": "Sticker print: %s px high - too small. " + CLOSER}[verdict] % ("%.0f" % h)
    if best.get("text"):
        msg += " Read: " + best["text"]
    return {"verdict": verdict, "print_px": h, "estimated": estimated, "box": best["box"], "area": best["area"],
            "centre": best["centre"], "short_px": best["short_px"], "long_px": best["long_px"],
            "angle_deg": best["angle_deg"], "edge_px": best.get("edge_px"), "text": best.get("text"), "message": msg}


def _exposure(gray, box, dm_label) -> dict[str, Any]:
    """Exposure in plain words. Darkness is judged on the label paper when a label was found (night 2, QA lane): the
    black Midnight part is dark by nature, and "too dark" on it pushed technicians to over-expose the label."""
    x0, y0, x1, y1 = box
    part = gray[y0:y1, x0:x1]
    clip = 100.0 * float(np.mean(part >= CLIP_LEVEL))
    dark = 100.0 * float(np.mean(part <= DARK_LEVEL))
    mean = float(part.mean())
    paper_clip = paper_level = None
    if dm_label is not None:
        lx0, ly0, lx1, ly1 = dm_label["box"]
        lab = gray[ly0:ly1, lx0:lx1]
        paper = lab[lab >= np.percentile(lab, 40)] if lab.size else lab
        if paper.size:
            paper_clip = round(100.0 * float(np.mean(paper >= CLIP_LEVEL)), 1)
            paper_level = round(float(np.median(paper)), 1)
    brightest = float(np.percentile(part, 99)) if part.size else 0.0
    if (paper_clip is not None and paper_clip > 25.0) or clip > 5.0:
        verdict, msg = "too_bright", "Exposure: too bright - the label is washed out. Lower the exposure or the light."
    elif paper_level is not None and paper_level < PAPER_DIM:
        verdict, msg = "too_dark", ("Exposure: too dark - the label paper is dim (grey %.0f). Raise the exposure or add "
                                    "light." % paper_level)
    elif paper_level is None and brightest < BRIGHT_DIM:
        verdict, msg = "too_dark", "Exposure: too dark. Raise the exposure or add light."
    else:
        verdict = "ok"
        msg = "Exposure: good." + (" Label paper at grey %.0f." % paper_level if paper_level is not None else "")
    return {"verdict": verdict, "clipped_pct": round(clip, 2), "dark_pct": round(dark, 2), "mean": round(mean, 1),
            "label_clipped_pct": paper_clip, "label_level": paper_level, "message": msg}
