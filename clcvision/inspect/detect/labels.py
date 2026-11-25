"""Labels / stickers and the printed text on them.

Labels: tools.text.find_labels (bright paper on a darker part, labels stuck across each other split), kept when the
paper is clearly brighter than its surroundings and small against the part (a white part is not a label).
Text: on each label the print is cut into lines (row profile of the dark print, codes blanked out). When Tesseract
is on the station and the letters are big enough, every label is read in ONE Tesseract call (both upright turns
stacked, the better reading kept per label, as tools.text does); otherwise the lines are reported as "text found,
not read" with the reason.
"""
from __future__ import annotations

import math
from typing import Any

import cv2
import numpy as np

from ...tools import text as T
from ...tools.parallel import pmap
from .base import Scene, bgr_to_lab, colour_word, feature, rect_polygon

MAX_LABELS = 12
OCR_LABELS = 6
TARGET_CHAR_PX = 30.0
MIN_READ_CHAR_PX = 7.0
SURE_READ_CHAR_PX = 12.0   # below this only confident words of 3+ characters are kept (lane MAP2: 8 px letters gave 'EO')
OCR_TIMEOUT_S = 8.0


def detect_labels(scene: Scene) -> list[dict[str, Any]]:
    gray = scene.crop_gray
    x0, y0 = scene.box[0], scene.box[1]
    h, w = gray.shape[:2]
    if scene.part_mask is not None:            # the background round the part is no paper
        keep = cv2.resize(cv2.dilate(scene.part_mask, np.ones((5, 5), np.uint8)), (w, h),
                          interpolation=cv2.INTER_NEAREST)
        gray = cv2.bitwise_and(gray, keep)     # keep is 0 / 255: the same as np.where(keep > 0, gray, 0)
    region_area = float(cv2.countNonZero(scene.region_mask)) or float(h * w)
    try:
        regions = find_labels(gray, min_short_px=10.0, max_labels=MAX_LABELS, aspect=1.15)
    except cv2.error:
        regions = []
    part_area = float(np.count_nonzero(scene.part_mask)) / scene.f ** 2 if scene.part_mask is not None \
        else region_area
    bg_med = None
    if scene.part_mask is not None:
        outside = cv2.bitwise_and(cv2.compare(cv2.resize(scene.part_mask, (w, h), interpolation=cv2.INTER_NEAREST),
                                              0, cv2.CMP_EQ), cv2.compare(scene.region_mask, 0, cv2.CMP_GT))
        if cv2.countNonZero(outside) > 2000:
            bg_med = median_u8(scene.crop_gray, outside)
    regions = _not_repeated(regions, part_area)
    out: list[dict[str, Any]] = []
    crop_gray, crop_bgr = scene.crop_gray, scene.crop_bgr
    for reg in regions:
        if not (0 <= reg.cx < w and 0 <= reg.cy < h) or not scene.region_mask[int(reg.cy), int(reg.cx)]:
            continue
        area = reg.length * reg.width
        if area > 0.2 * region_area or reg.width < 8:
            continue
        corners = reg.corners()
        grow = rect_polygon(reg.cx, reg.cy, reg.length + 0.5 * reg.width + 8, 1.5 * reg.width + 8, reg.angle)
        # lane SPEED3: the label's masks are drawn on a window round it (2 px margin, clipped to the crop) instead of
        # three crop-sized masks per label - the same pixels, the same values (15 MP mosaic: 0.7 s -> a few ms)
        p_in, p_ring = np.round(corners).astype(np.int32), np.round(grow).astype(np.int32)
        both = np.vstack([p_in, p_ring])
        wx0, wy0 = max(0, int(both[:, 0].min()) - 2), max(0, int(both[:, 1].min()) - 2)
        wx1, wy1 = min(w, int(both[:, 0].max()) + 3), min(h, int(both[:, 1].max()) + 3)
        if wx1 <= wx0 or wy1 <= wy0:
            continue
        off = np.array([wx0, wy0], np.int32)
        inside = np.zeros((wy1 - wy0, wx1 - wx0), np.uint8)
        cv2.fillPoly(inside, [p_in - off], 255)
        ring = np.zeros_like(inside)
        cv2.fillPoly(ring, [p_ring - off], 255)
        ring[inside > 0] = 0
        core = cv2.erode(inside, np.ones((3, 3), np.uint8))
        if not core.any() or not ring.any():
            continue
        win_gray = crop_gray[wy0:wy1, wx0:wx1]
        core_vals = win_gray[core > 0]
        paper = float(np.percentile(core_vals, 70))
        around = float(np.median(win_gray[ring > 0]))
        contrast = paper - around
        if contrast < 20.0 or paper < 140.0:
            continue
        if bg_med is not None and abs(float(np.median(core_vals)) - bg_med) < 20.0:
            continue                       # the background seen through a hole, not paper
        if area < 0.0015 * part_area:
            continue
        bgr = crop_bgr[wy0:wy1, wx0:wx1][core > 0]
        lab = np.median(bgr_to_lab(bgr), axis=0)
        word = colour_word(lab) if scene.is_color else ("white" if paper > 170 else "light")
        img_corners = corners + np.array([x0, y0])
        cx, cy = reg.cx + x0, reg.cy + y0
        out.append(feature(scene, "label", img_corners, subtype=f"{word} label",
                           confidence=float(min(0.95, 0.55 + contrast / 250.0)),
                           details={"paper": word, "paper_lab": [round(float(v), 1) for v in lab],
                                    "contrast": round(contrast, 1),
                                    "rect": [round(cx, 2), round(cy, 2), round(reg.length, 2), round(reg.width, 2),
                                             round(reg.angle, 2)]}))
    _twins_are_clips(scene, out, part_area)
    return out


def median_u8(gray: np.ndarray, mask: np.ndarray) -> float:
    """float(np.median(gray[mask > 0])) of a uint8 picture, from its histogram (no copy of the masked pixels): the
    middle value, or the mean of the two middle values for an even count - exactly what np.median returns."""
    n = int(cv2.countNonZero(mask))
    if n == 0 or n >= 1 << 24:                # float32 histogram counts are exact below 2^24
        return float(np.median(gray[mask > 0]))
    cum = np.cumsum(cv2.calcHist([gray], [0], mask, [256], [0, 256]).ravel().astype(np.int64))
    hi = int(np.searchsorted(cum, n // 2, side="right"))
    if n % 2:
        return float(hi)
    lo = int(np.searchsorted(cum, n // 2 - 1, side="right"))
    return (lo + hi) / 2.0


def find_labels(gray: np.ndarray, min_short_px: float = 24.0, max_labels: int = 6, aspect: float = 1.5,
                scale: int = T.WORK_SCALE) -> list[T.TextRegion]:
    """tools.text.find_labels with the band search of the paper blobs side by side (lane SPEED3: 33 blobs on the
    15 MP mosaic took 0.9 s one after the other). The same steps on the same blobs, merged in the same order, so the
    same labels (tests/test_speed3_partmap.py compares it with tools.text.find_labels)."""
    mask = T.paper_mask(gray, scale)
    min_short = max(3, round(min_short_px / scale))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    found: list[tuple[float, T.TextRegion]] = []
    split: list[tuple[int, int, int, np.ndarray]] = []
    for i in range(1, n):
        x, y, bw, bh, area = (int(v) for v in stats[i])
        if area < min_short * min_short * aspect:
            continue
        blob = (labels[y:y + bh, x:x + bw] == i).astype(np.uint8)
        contours, _ = cv2.findContours(blob, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        (cx, cy), (rw, rh), angle = cv2.minAreaRect(max(contours, key=cv2.contourArea))
        long_side, short_side = max(rw, rh), min(rw, rh)
        if short_side >= min_short and long_side >= aspect * short_side and area >= 0.85 * rw * rh:
            if rw < rh:
                angle += 90.0
            found.append((float(area), T.TextRegion(cx + x, cy + y, long_side, short_side, float(angle))))
            continue
        split.append((len(found), x, y, blob))
        found.append((0.0, None))                         # placeholder: this blob's bands go here, in blob order
    bands = pmap(lambda t: T._bands(t[3], min_short, aspect, 5.0), split)
    merged: list[tuple[float, T.TextRegion]] = []
    slots = {pos: (x, y, b) for (pos, x, y, _), b in zip(split, bands, strict=True)}
    for pos, item in enumerate(found):
        if pos in slots:
            x, y, b = slots[pos]
            merged += [(score, T.TextRegion(r.cx + x, r.cy + y, r.length, r.width, r.angle)) for score, r in b]
        else:
            merged.append(item)
    merged.sort(key=lambda item: -item[0])
    kept: list[T.TextRegion] = []
    covered = np.zeros_like(mask)
    for _, region in merged:
        shape = np.zeros_like(mask)
        cv2.fillPoly(shape, [np.round(region.corners()).astype(np.int32)], 1)
        area = int(shape.sum())
        if area == 0 or int((shape & (1 - covered)).sum()) < T.NEW_PAPER * area:
            continue
        kept.append(region)
        covered |= shape
        if len(kept) >= max_labels:
            break
    s = float(scale)
    return [T.TextRegion((r.cx + 0.5) * s - 0.5, (r.cy + 0.5) * s - 0.5, r.length * s, r.width * s, r.angle)
            for r in kept]


def _upright_patch(gray: np.ndarray, rect: list[float], size: tuple[int, int] = (32, 20)) -> np.ndarray:
    cx, cy, length, width, angle = rect
    rot = _upright_matrix(cx, cy, length, width, angle)
    p = cv2.warpAffine(gray, rot, (max(2, int(round(length))), max(2, int(round(width)))), flags=cv2.INTER_AREA,
                       borderMode=cv2.BORDER_REPLICATE)
    p = cv2.resize(p, size, interpolation=cv2.INTER_AREA).astype(np.float32)
    p -= p.mean()
    n = float(np.linalg.norm(p))
    return p / n if n > 1e-6 else p


def _print_marks(gray: np.ndarray, rect: list[float]) -> int:
    """How many character-sized dark marks the label carries (print has several, a clip's stamped mark one)."""
    cx, cy, length, width, angle = rect
    shrink = max(1.0, 0.08 * width)
    L, W = max(4.0, length - 2 * shrink), max(4.0, width - 2 * shrink)
    rot = _upright_matrix(cx, cy, L, W, angle)
    patch = cv2.warpAffine(gray, rot, (max(2, int(round(L))), max(2, int(round(W)))), flags=cv2.INTER_LINEAR,
                           borderMode=cv2.BORDER_REPLICATE)
    ink = T.dark_print(patch)
    n, _, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    hgt = stats[1:, cv2.CC_STAT_HEIGHT] if n > 1 else np.zeros(0)
    area = stats[1:, cv2.CC_STAT_AREA] if n > 1 else np.zeros(0)
    return int(np.count_nonzero((hgt >= 2) & (hgt <= 0.6 * patch.shape[0]) & (area >= 3)))


def _twins_are_clips(scene: Scene, feats: list[dict[str, Any]], part_area: float) -> None:
    """Small bright 'labels' that carry no print (fewer than 3 character-sized marks) and come in a set of
    similar size (within 1.6 x) are clips, pads or plates: re-typed as clips."""
    plain = []
    for f in feats:
        L, W = f["size_px"]
        if L * W >= 0.01 * part_area or L > 3.0 * max(W, 1.0):
            continue
        marks = _print_marks(scene.gray, f["details"]["rect"])
        f["details"]["print_marks"] = marks
        if marks < 3:
            plain.append(f)
    group: set[int] = set()
    for i in range(len(plain)):
        for j in range(i + 1, len(plain)):
            ai = plain[i]["size_px"][0] * plain[i]["size_px"][1]
            aj = plain[j]["size_px"][0] * plain[j]["size_px"][1]
            ci, cj = plain[i]["center"], plain[j]["center"]
            apart = math.hypot(ci[0] - cj[0], ci[1] - cj[1]) >= 0.6 * (plain[i]["size_px"][0] + plain[j]["size_px"][0])
            if apart and 1 / 1.6 <= math.sqrt(ai / max(aj, 1e-6)) <= 1.6:
                group |= {i, j}            # (crossed labels, e.g. an X of tape, overlap: they are labels, not clips)
    for i in group:
        f = plain[i]
        f["type"], f["subtype"] = "clip", "repeated"
        f["confidence"] = 0.6
        f["details"].update({"group": "P1", "group_size": len(group),
                             "note": "Bright plate without print, one of a similar set: a clip (found by the label "
                                     "search)."})


def _not_repeated(regions: list, part_area: float) -> list:
    """Small bright rectangles that come in look-alike sets (same size within 15 %) are clips or pads, not labels."""
    small = [r for r in regions if r.length * r.width < 0.01 * part_area]
    drop = set()
    for i, a in enumerate(small):
        for b in small[i + 1:]:
            if abs(a.length - b.length) <= 0.15 * max(a.length, b.length) and \
                    abs(a.width - b.width) <= 0.15 * max(a.width, b.width):
                drop.add(id(a))
                drop.add(id(b))
    return [r for r in regions if id(r) not in drop]


# ------------------------------------------------------------------------------------------------ text
def _upright_matrix(cx: float, cy: float, length: float, width: float, angle: float) -> np.ndarray:
    rot = cv2.getRotationMatrix2D((cx, cy), angle, 1.0)
    rot[0, 2] += (length - 1) / 2.0 - cx
    rot[1, 2] += (width - 1) / 2.0 - cy
    return rot


def _lines(ink: np.ndarray) -> list[tuple[int, int, int, int]]:
    """Text lines (x0, y0, x1, y1) of a 0/1 print map by row profile."""
    hgt, wid = ink.shape
    rows = ink.sum(axis=1).astype(np.float64)
    on = rows > max(2.0, 0.02 * wid)
    out: list[tuple[int, int, int, int]] = []
    y = 0
    while y < hgt:
        if not on[y]:
            y += 1
            continue
        ys = y
        while y < hgt and on[y]:
            y += 1
        ye = y
        if ye - ys < 3 or ye - ys > 0.5 * hgt:
            continue
        cols = np.flatnonzero(ink[ys:ye].sum(axis=0) > 0)
        if cols.size < 3:
            continue
        out.append((int(cols[0]), ys, int(cols[-1]) + 1, ye))
    return out


def _labels_ink(scene: Scene, lab: dict[str, Any]) -> tuple[np.ndarray, np.ndarray, list[tuple[int, int, int, int]]]:
    cx, cy, length, width, angle = lab["details"]["rect"]
    shrink = max(2.0, 0.04 * width)
    L, W = max(4.0, length - 2 * shrink), max(4.0, width - 2 * shrink)
    rot = _upright_matrix(cx, cy, L, W, angle)
    patch = cv2.warpAffine(scene.gray, rot, (max(2, int(round(L))), max(2, int(round(W)))), flags=cv2.INTER_CUBIC,
                           borderMode=cv2.BORDER_REPLICATE)
    for code in scene.codes:                       # blank the codes: they are not text
        poly = np.asarray(code["polygon"], np.float64)
        if poly.shape[0] < 3:
            continue
        pp = cv2.transform(poly.reshape(-1, 1, 2), rot).reshape(-1, 2)
        c = pp.mean(axis=0)
        pp = c + (pp - c) * 1.15
        cv2.fillPoly(patch, [np.round(pp).astype(np.int32)], int(np.percentile(patch, 90)))
    ink = T.dark_print(patch)
    ink = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    # an unread 2-D code (or a logo) is a dense block as tall as several text lines: it would merge the lines beside
    # it into one tall 'line' and nothing gets read (lane MAP2: the PTZ close-up of a date label)
    # (found by ink density: a code is about half dark over a window a quarter of the label tall, print far less)
    win = int(max(5, 0.25 * ink.shape[0])) | 1
    dense = cv2.blur(ink.astype(np.float32), (win, win)) > 0.4
    if dense.any():
        ink[cv2.dilate(dense.astype(np.uint8), np.ones((win // 2 + 1, win // 2 + 1), np.uint8)) > 0] = 0
    lines = _lines(ink)
    if lines:                                  # a signature or a logo is not a text line
        med = float(np.median([y1 - y0 for _, y0, _, y1 in lines]))
        lines = [ln for ln in lines if ln[3] - ln[1] <= 2.5 * med]
    return patch, rot, lines


def _to_image(rot: np.ndarray, pts: np.ndarray) -> np.ndarray:
    inv = cv2.invertAffineTransform(rot)
    return cv2.transform(np.asarray(pts, np.float64).reshape(-1, 1, 2), inv).reshape(-1, 2)


def detect_text(scene: Scene) -> list[dict[str, Any]]:
    """Text lines on the labels; reads them when an OCR engine is on the station (option read_text)."""
    out: list[dict[str, Any]] = []
    jobs = []
    for index, lab in enumerate(scene.labels[:OCR_LABELS]):
        patch, rot, lines = _labels_ink(scene, lab)
        if not lines:
            continue
        char_px = float(np.median([y1 - y0 for _, y0, _, y1 in lines]))
        jobs.append((index, lab, patch, rot, lines, char_px))
    if not jobs:
        return out
    exe = T.find_tesseract()
    want = bool(scene.options.get("read_text", True))
    readable = [j for j in jobs if j[5] >= MIN_READ_CHAR_PX]
    readings: dict[int, list[tuple[str, float, np.ndarray]]] = {}
    ocr_note = ""
    if want and exe and readable:
        try:
            readings = _ocr(readable)
        except T.OcrError as exc:
            ocr_note = f"OCR failed: {exc}"
    for index, lab, patch, rot, lines, char_px in jobs:
        got = readings.get(index)
        if got and char_px < SURE_READ_CHAR_PX:   # small print: keep only confident words, not 2-letter guesses
            got = [g for g in got if g[1] >= 60 and len(g[0].strip()) >= 3]
        if got:
            texts = []
            for text, conf, corners in got:
                texts.append(text)
                out.append(feature(scene, "text", corners, subtype="printed", content=text,
                                   confidence=max(0.2, min(0.99, conf / 100.0)),
                                   details={"label": lab.get("_tmp_index", index), "char_px": round(char_px, 1),
                                            "read": True}))
            lab["content"] = " / ".join(texts)[:300]
            lab["details"]["text"] = lab["content"]
            continue
        if not want:
            why = "reading is switched off"
        elif not exe:
            why = "no OCR engine on this station"
        elif char_px < SURE_READ_CHAR_PX:
            why = f"letters about {char_px:.0f} px tall: too small to read here, zoom in (Zoom in and read, Deep inspect)"
        else:
            why = ocr_note or "the reader found no words"
        for x0, y0, x1, y1 in lines[:12]:
            corners = _to_image(rot, np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], np.float64))
            out.append(feature(scene, "text", corners, subtype="printed", content=None, confidence=0.45,
                               details={"label": index, "char_px": round(float(y1 - y0), 1), "read": False,
                                        "note": f"Text found, not read ({why})."}))
        lab["details"]["text_note"] = f"Text found, not read ({why})."
    return out


def _ocr(jobs: list) -> dict[int, list[tuple[str, float, np.ndarray]]]:
    views, meta = [], []
    for index, lab, patch, rot, lines, char_px in jobs:
        factor = float(np.clip(TARGET_CHAR_PX / max(1.0, char_px), 0.5, 4.0))
        for turn in (0, 180):
            views.append(_clean(T.turn_view(patch, turn), factor))
            meta.append((index, turn, factor, patch.shape, rot))
    stack, spans = T.stack_views(views)
    words, _ = T.run_tesseract(stack, psm=11, allow="", timeout_s=OCR_TIMEOUT_S)
    per_view: dict[int, list[Any]] = {}
    for wd in words:
        mid = wd.top + wd.height / 2.0
        k = next((i for i, (a, b) in enumerate(spans) if a <= mid < b), None)
        if k is not None and wd.conf >= 30 and any(ch.isalnum() for ch in wd.text):
            per_view.setdefault(k, []).append(wd)
    best: dict[int, tuple[float, int]] = {}
    for k, ws in per_view.items():
        index = meta[k][0]
        score = sum(w.conf * len(w.text) for w in ws)
        if score > best.get(index, (0.0, -1))[0]:
            best[index] = (score, k)
    out: dict[int, list[tuple[str, float, np.ndarray]]] = {}
    for index, (_, k) in best.items():
        _, turn, factor, (ph, pw), rot = meta[k]
        top = spans[k][0]
        lines: dict[tuple[int, int, int], list[Any]] = {}
        for wd in per_view[k]:
            lines.setdefault(wd.line, []).append(wd)
        result = []
        for ws in sorted(lines.values(), key=lambda ws: (min(w.top for w in ws), min(w.left for w in ws))):
            ws = sorted(ws, key=lambda w: w.left)
            text = " ".join(w.text for w in ws)
            lx0 = min(w.left for w in ws) - 12
            lx1 = max(w.left + w.width for w in ws) - 12
            ly0 = min(w.top for w in ws) - top - 8
            ly1 = max(w.top + w.height for w in ws) - top - 8
            pts = np.array([[lx0, ly0], [lx1, ly0], [lx1, ly1], [lx0, ly1]], np.float64) / factor
            if turn == 180:
                pts = np.array([pw - 1, ph - 1], np.float64) - pts
            corners = _to_image(rot, pts)
            result.append((text, float(np.mean([w.conf for w in ws])), corners))
        out[index] = result
    return out


def _clean(patch: np.ndarray, factor: float) -> np.ndarray:
    """Black print on white, letters about TARGET_CHAR_PX tall, 12 px / 8 px white border (Tesseract's diet)."""
    big = cv2.resize(patch, None, fx=factor, fy=factor, interpolation=cv2.INTER_CUBIC)
    big = cv2.GaussianBlur(big, (3, 3), 0)
    _, bw = cv2.threshold(big, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    return cv2.copyMakeBorder(bw, 8, 8, 12, 12, cv2.BORDER_CONSTANT, value=255)


def label_codes(labels: list[dict[str, Any]], codes: list[dict[str, Any]]) -> None:
    """Note on each label which codes sit on it (centre inside the label)."""
    for lab in labels:
        poly = np.asarray(lab["polygon"], np.float32)
        inside = [c for c in codes if cv2.pointPolygonTest(poly, (float(c["center"][0]), float(c["center"][1])),
                                                            False) >= 0]
        lab["details"]["codes"] = [{"format": c["subtype"], "content": c["content"]} for c in inside]
        if inside and lab["content"] is None:
            read = [c for c in inside if c["content"]]
            if read:
                lab["details"]["code_text"] = read[0]["content"]


def angle_of(poly: Any) -> float:
    p = np.asarray(poly, np.float64)
    d = p[1] - p[0]
    return math.degrees(math.atan2(d[1], d[0]))
