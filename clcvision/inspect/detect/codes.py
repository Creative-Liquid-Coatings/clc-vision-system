"""Codes on the part map: every symbology zxing-cpp reads, decoded content and part-number parsing.

Search: tools.code.search_codes (the code reader's "anywhere" search: label and dense-texture candidates, each crop
decoded at 1x/2x/3x with two binarizers), then whole-region passes when no candidate decodes. A code-like spot that
does not decode (too small, blurred) is reported as subtype "unread" so the user knows to look closer.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import cv2
import numpy as np
import zxingcpp

from ...tools import code as C
from ...tools.parallel import pmap
from .base import Scene, box_polygon, feature

FORMAT_NAMES = ("DataMatrix,QRCode,MicroQRCode,Aztec,PDF417,Code128,Code39,Code93,Codabar,EAN13,EAN8,UPCA,UPCE,ITF,"
                "DataBar,DataBarExp")
FORMATS = zxingcpp.barcode_formats_from_str(FORMAT_NAMES)
WHOLE_2X_MAX_PX = 1_200_000
SEARCH_MAX_PX = 6_000_000      # bigger pictures (scour mosaics) are searched at this size; label crops at full size
GS = "\x1d"

# GS1 application identifiers this map names (fixed length or variable up to GS)
GS1_AI = {"00": ("SSCC", 18), "01": ("GTIN", 14), "02": ("GTIN of contents", 14), "10": ("Batch / lot", None),
          "11": ("Production date", 6), "13": ("Packaging date", 6), "15": ("Best before", 6), "17": ("Expiry", 6),
          "21": ("Serial number", None), "22": ("Variant", None), "240": ("Part number", None),
          "241": ("Customer part number", None), "250": ("Secondary serial", None), "30": ("Count", None),
          "37": ("Count of items", None), "400": ("Order number", None), "90": ("Company internal", None)}
# The CLC / OEM liner label Data Matrix: date code, plant letter, part, paint code, serial (night 2 recipe)
LINER_RE = re.compile(r"(\d{5})([A-Z])(\d{7})(\d[A-Z]{2})(\d{6})")
PART_TOKEN_RE = re.compile(r"\b([A-Z]{1,4}\d{5,}(?:-[A-Z0-9]{1,4}){0,3})\b")
KEY_VALUE_RE = re.compile(r"\b(P/?N|PART(?:\s*NO\.?)?|S/?N|SERIAL|LOT|BATCH|ITEM|REV)\s*[:#=]?\s*([A-Z0-9][A-Z0-9\-./]{2,})",
                          re.IGNORECASE)


def parse_code(text: str | None) -> dict[str, Any]:
    """What a decoded text says, in plain fields: {"scheme", "fields": {name: value}, "part_numbers": [...]}."""
    out: dict[str, Any] = {"scheme": "text", "fields": {}, "part_numbers": []}
    if not text:
        return out
    t = text.strip()
    for prefix in ("]d2", "]Q3", "]C1", "]e0"):
        if t.startswith(prefix):
            t = t[len(prefix):]
            out["scheme"] = "GS1"
    m = LINER_RE.fullmatch(t)
    if m:
        out["scheme"] = "liner label"
        out["fields"] = {"Date code": m.group(1), "Plant / maker": m.group(2), "Part": m.group(3),
                         "Paint code": m.group(4), "Serial": m.group(5)}
        out["part_numbers"] = [m.group(3)]
        out["paint_code"] = m.group(4)
        return out
    if out["scheme"] == "GS1" or GS in t or re.match(r"^\(\d{2,4}\)", t) or re.fullmatch(r"01\d{14}.*", t):
        fields = _gs1(t)
        if fields:
            out["scheme"] = "GS1"
            out["fields"] = fields
            out["part_numbers"] = [v for k, v in fields.items() if k in ("Part number", "Customer part number", "GTIN")]
            return out
    if re.match(r"^[a-z]+://", t, re.IGNORECASE):
        out["scheme"] = "link"
        out["fields"] = {"Link": t[:200]}
        return out
    for key, value in KEY_VALUE_RE.findall(t.upper()):
        name = {"PN": "Part number", "P/N": "Part number", "SN": "Serial number", "S/N": "Serial number",
                "SERIAL": "Serial number", "LOT": "Batch / lot", "BATCH": "Batch / lot", "ITEM": "Item",
                "REV": "Revision"}.get(key.replace(" ", ""), "Part number" if key.startswith("PART") else key)
        out["fields"].setdefault(name, value)
        if name in ("Part number", "Item"):
            out["part_numbers"].append(value)
    for token in PART_TOKEN_RE.findall(t.upper()):
        if token not in out["part_numbers"]:
            out["part_numbers"].append(token)
    if out["fields"] or out["part_numbers"]:
        out["scheme"] = "fields"
    return out


def _gs1(t: str) -> dict[str, str]:
    """GS1 element string: (01)... human form or raw with GS separators."""
    fields: dict[str, str] = {}
    if t.startswith("("):
        for ai, value in re.findall(r"\((\d{2,4})\)([^(]*)", t):
            fields[GS1_AI.get(ai, (f"AI {ai}", None))[0]] = value.strip()
        return fields
    i = 0
    while i < len(t):
        ai = next((a for a in sorted(GS1_AI, key=len, reverse=True) if t.startswith(a, i)), None)
        if ai is None:
            break
        name, length = GS1_AI[ai]
        i += len(ai)
        if length:
            fields[name] = t[i:i + length]
            i += length
        else:
            end = t.find(GS, i)
            end = len(t) if end < 0 else end
            fields[name] = t[i:end]
            i = end + 1
        while i < len(t) and t[i] == GS:
            i += 1
    return fields if len(fields) >= 1 and i >= len(t) - 1 else {}


def _whole_count(gray: np.ndarray) -> int:
    return 3 if gray.size <= WHOLE_2X_MAX_PX else 2


def _whole_view(gray: np.ndarray, i: int) -> list[tuple[Any, np.ndarray]]:
    """Whole-area pass i (0 plain, 1 CLAHE, 2 the 2x upscale): (codes found, in gray px)."""
    if i == 0:
        view, scale = gray, 1.0
    elif i == 1:
        view, scale = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8)).apply(gray), 1.0
    else:
        view, scale = cv2.resize(gray, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC), 2.0
    found = [b for b in zxingcpp.read_barcodes(view, formats=FORMATS, try_invert=True) if b.valid]
    return [(b, (C._corners(b) + 0.5) / scale - 0.5) for b in found]


def _whole_passes(gray: np.ndarray) -> list[tuple[Any, np.ndarray]]:
    """The whole-area passes one after the other: the first pass that reads anything wins."""
    for i in range(_whole_count(gray)):
        found = _whole_view(gray, i)
        if found:
            return found
    return []


def _first_found(results: list[list[tuple[Any, np.ndarray]]]) -> list[tuple[Any, np.ndarray]]:
    return next((r for r in results if r), [])


def _search(gray: np.ndarray, cands: list[tuple[str, tuple[int, int, int, int]]],
            allow_3x: bool) -> tuple[list[tuple[Any, np.ndarray]], str]:
    """tools.code.search_codes on given candidates (the same decodes, merged in the same order): the part map
    finds its candidates once and uses them for the unread spots too."""
    decoded: list[tuple[Any, np.ndarray]] = []
    used = ""
    crops = pmap(lambda c: C._decode_crop(gray[c[1][1]:c[1][3], c[1][0]:c[1][2]], FORMATS, allow_3x), cands)
    for (kind, (bx0, by0, _x1, _y1)), (found, scale, how) in zip(cands, crops, strict=True):
        for b in found:
            corners = (C._corners(b) + 0.5) / scale - 0.5 + np.array([bx0, by0], np.float64)
            centre, size = corners.mean(axis=0), float(np.linalg.norm(corners[2] - corners[0]))
            if any(o.text == b.text and np.linalg.norm(c.mean(axis=0) - centre) < 0.5 * size for o, c in decoded):
                continue
            decoded.append((b, corners))
            used = used or kind + how
    return decoded, used


def detect_codes(scene: Scene) -> list[dict[str, Any]]:
    gray = scene.crop_gray
    x0, y0 = scene.box[0], scene.box[1]
    # a big mosaic is searched at about SEARCH_MAX_PX (15 MP: 2.6 s -> ~1 s); codes on labels are read again from
    # full-resolution label crops (read_on_labels), small loose codes need the full picture's detail anyway
    k = min(1.0, (SEARCH_MAX_PX / float(gray.size)) ** 0.5)
    view = gray if k >= 1.0 else cv2.resize(gray, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
    # lane SPEED3: the candidate search and every whole-area pass run side by side (zxing-cpp and OpenCV release the
    # GIL); the whole-area result is used only when no candidate decodes, the first pass in the old order that reads
    # anything wins. A big view (mosaic) starts its whole-area passes only when the search read nothing (two 6 MP
    # passes were waited for although the label candidate had read the code). The code candidates are found once
    # (24, the search takes the first 16 - the same list) and reused for the unread spots on a picture searched at
    # full size; on a reduced view the full-size candidates for the unread spots are found alongside.
    pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="codes")
    try:
        early = view.size <= WHOLE_2X_MAX_PX
        whole = [pool.submit(_whole_view, view, i) for i in range(_whole_count(view))] if early else []
        f_blobs = pool.submit(C.code_blobs, gray, 24) if view is not gray else None
        blobs = C.code_blobs(view, 24)
        decoded, how = _search(view, [(kind, crop) for kind, _, crop in blobs[:16]], True)
        if not decoded:
            if not early:
                whole = [pool.submit(_whole_view, view, i) for i in range(_whole_count(view))]
            decoded = _first_found([f.result() for f in whole])
            how = "whole area" if decoded else ""
        unread_blobs = blobs if f_blobs is None else f_blobs.result()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)   # a whole-area pass still running is not needed any more
    if k < 1.0:
        decoded = [(b, (corners + 0.5) / k - 0.5) for b, corners in decoded]
    rmask = scene.region_mask
    out: list[dict[str, Any]] = []
    for b, corners in decoded:
        cx, cy = corners.mean(axis=0)
        if not rmask[int(np.clip(cy, 0, rmask.shape[0] - 1)), int(np.clip(cx, 0, rmask.shape[1] - 1))]:
            continue
        fmt = C._format_name(b.format)
        module = C.module_size(b, corners, gray)
        parsed = parse_code(b.text)
        details = {"format": fmt, "module_px": round(float(module), 2) if module else None, "decode_pass": how,
                   "parsed": parsed, "symbol_version": str((b.extra or {}).get("Version", "")) if isinstance(
                       getattr(b, "extra", None), dict) else ""}
        if module and module < 3.0:
            details["note"] = (f"Read at {module:.1f} px per module: marginal. For a reliable read frame the code at "
                               "4 px per module or more.")
        out.append(feature(scene, "code", corners + np.array([x0, y0]), subtype=fmt, content=b.text,
                           confidence=0.99 if not module or module >= 3.0 else 0.85, details=details))
    out += _unread(scene, gray, decoded, unread_blobs)
    return out


def read_on_labels(scene: Scene) -> list[dict[str, Any]]:
    """Codes on labels that the picture-wide search missed, read from full-resolution crops of each label (lane
    PTZREAL: the label code of a 15 MP scour mosaic read from a crop, not from the whole mosaic)."""
    gray = scene.crop_gray
    x0, y0 = scene.box[0], scene.box[1]
    H, W = gray.shape
    out: list[dict[str, Any]] = []
    boxes = []
    for lab in scene.labels[:6]:
        poly = np.asarray(lab["polygon"], np.float64)
        if poly.shape[0] < 3 or any(c["content"] and _inside_poly(c["center"], poly) for c in scene.codes):
            continue
        lo, hi = poly.min(axis=0), poly.max(axis=0)
        pad = 0.15 * (hi - lo)
        bx0, by0 = (int(max(0, v)) for v in lo - pad - (x0, y0))
        bx1, by1 = (int(min(m, v)) for v, m in zip(hi + pad - (x0, y0), (W, H), strict=True))
        if bx1 - bx0 < 16 or by1 - by0 < 16:
            continue
        boxes.append((bx0, by0, bx1, by1))
    # every pass of every label crop side by side (lane SPEED3); per label the first pass that reads wins, as before
    tasks = [(i, j) for i, (bx0, by0, bx1, by1) in enumerate(boxes)
             for j in range(_whole_count(gray[by0:by1, bx0:bx1]))]
    got = pmap(lambda t: _whole_view(gray[boxes[t[0]][1]:boxes[t[0]][3], boxes[t[0]][0]:boxes[t[0]][2]], t[1]), tasks)
    for i, (bx0, by0, _bx1, _by1) in enumerate(boxes):
        for b, corners in _first_found([r for (li, _), r in zip(tasks, got, strict=True) if li == i]):
            corners = corners + (bx0, by0)
            fmt = C._format_name(b.format)
            module = C.module_size(b, corners, gray)
            out.append(feature(scene, "code", corners + np.array([x0, y0]), subtype=fmt, content=b.text,
                               confidence=0.99 if not module or module >= 3.0 else 0.85,
                               details={"format": fmt, "module_px": round(float(module), 2) if module else None,
                                        "decode_pass": "label crop", "parsed": parse_code(b.text)}))
    return out


def _inside_poly(pt: Any, poly: np.ndarray) -> bool:
    return cv2.pointPolygonTest(poly.astype(np.float32), (float(pt[0]), float(pt[1])), False) >= 0


def _unread(scene: Scene, gray: np.ndarray, decoded: list[tuple[Any, np.ndarray]],
            blobs: list[Any] | None = None) -> list[dict[str, Any]]:
    """Square, busy spots that look like a 2-D code but did not decode (blobs: C.code_blobs(gray, 24) if known)."""
    x0, y0 = scene.box[0], scene.box[1]
    out: list[dict[str, Any]] = []
    centres = [c.mean(axis=0) for _, c in decoded]
    for kind, (bx0, by0, bx1, by1), _ in (C.code_blobs(gray, max_candidates=24) if blobs is None else blobs):
        if kind != "texture":
            continue
        w, h = bx1 - bx0, by1 - by0
        if w < 8 or h < 8 or max(w, h) > 1.6 * min(w, h) or w * h > 0.04 * gray.size:
            continue
        cx, cy = (bx0 + bx1) / 2.0, (by0 + by1) / 2.0
        if not scene.region_mask[int(cy), int(cx)]:
            continue
        if any(abs(c[0] - cx) < w and abs(c[1] - cy) < h for c in centres):
            continue
        interior = C._interior(gray, (bx0, by0, bx1, by1), 0.1)
        busy = C.code_likeness(interior)
        if busy < 0.35:
            continue
        # a 2-D code alternates dark and light in both directions about equally
        gx = float(np.abs(np.diff(interior.astype(np.float32), axis=1)).mean()) if interior.shape[1] > 2 else 0.0
        gy = float(np.abs(np.diff(interior.astype(np.float32), axis=0)).mean()) if interior.shape[0] > 2 else 0.0
        if min(gx, gy) < 0.55 * max(gx, gy, 1e-6):
            continue
        out.append(feature(scene, "code", box_polygon(bx0 + x0, by0 + y0, bx1 + x0, by1 + y0), subtype="unread",
                           content=None, confidence=0.3 + 0.3 * min(1.0, busy),
                           details={"note": "Looks like a 2-D code but did not read at this resolution. Use Deep "
                                            "inspect or a closer picture (about 4 px per module reads reliably).",
                                    "busy": round(busy, 3)}))
        if len(out) >= 4:
            break
    return out
