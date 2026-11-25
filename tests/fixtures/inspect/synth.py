"""Synthetic parts for the part-map tests (Inspect workspace, lane MAP): a dark part with holes, clips, a white label
with a 2-D code (zxing-cpp's writer) and printed text, and a scratch, on a textured background."""
from __future__ import annotations

import cv2
import numpy as np
import zxingcpp

PART = np.array([[420, 260], [1380, 220], [1460, 820], [520, 900], [380, 600]], np.int32)
HOLES = [(620, 420, 22), (1180, 760, 18)]                     # (x, y, r): see-through
CLIPS = [(1340, 330), (1360, 470), (1380, 610), (1400, 740)]  # clip centres (repeated L-shaped brackets)
LABEL = (760, 330, 300, 170)                                   # x, y, w, h
SCRATCH = ((900, 640), (1080, 700))


def code_image(text: str, fmt: str = "QRCode", scale: int = 5) -> np.ndarray:
    b = zxingcpp.create_barcode(text, getattr(zxingcpp.BarcodeFormat, fmt))
    img = np.asarray(b.to_image(scale=scale, add_quiet_zones=False))
    return img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)


def make_part(seed: int = 0, *, code: str = "PN:CLC-12345 SN:000777", fmt: str = "QRCode", part_grey: int = 38,
              clips: bool = True, scratch: bool = True, label_text: str = "CLC PART 12345", shift=(0, 0),
              size=(1920, 1080), clip_list=None) -> np.ndarray:
    rng = np.random.default_rng(seed)
    w, h = size
    yy, xx = np.mgrid[0:h, 0:w]
    bg = 135 + 18 * np.sin(xx / 37.0 + 0.3 * np.sin(yy / 50.0)) + rng.normal(0, 3, (h, w))
    img = np.dstack([bg * 0.85, bg * 0.95, bg]).clip(0, 255).astype(np.uint8)
    background = img.copy()
    dx, dy = shift
    part = PART + np.array([dx, dy])
    cv2.fillPoly(img, [part], (part_grey, part_grey + 2, part_grey + 4))
    noise = rng.normal(0, 2.0, (h, w, 1))
    mask = np.zeros((h, w), np.uint8)
    cv2.fillPoly(mask, [part], 255)
    img = np.where(mask[..., None] > 0, (img.astype(np.float32) + noise).clip(0, 255), img).astype(np.uint8)
    for x, y, r in HOLES:                  # see-through: the background shows
        hm = np.zeros((h, w), np.uint8)
        cv2.circle(hm, (x + dx, y + dy), r, 255, -1, cv2.LINE_AA)
        img[hm > 0] = background[hm > 0]
    for (cx, cy) in (clip_list if clip_list is not None else (CLIPS if clips else [])):
        cx, cy = cx + dx, cy + dy
        cv2.rectangle(img, (cx - 22, cy - 16), (cx + 22, cy + 16), (205, 210, 212), -1)
        cv2.rectangle(img, (cx - 22, cy - 16), (cx - 8, cy + 30), (205, 210, 212), -1)
        cv2.circle(img, (cx + 8, cy), 6, (90, 92, 95), -1, cv2.LINE_AA)
    lx, ly, lw, lh = LABEL
    lx, ly = lx + dx, ly + dy
    cv2.rectangle(img, (lx, ly), (lx + lw, ly + lh), (236, 238, 238), -1)
    if code:
        c = code_image(code, fmt)
        s = min(lh - 30, 120) / float(max(c.shape))
        c = cv2.resize(c, None, fx=s, fy=s, interpolation=cv2.INTER_NEAREST)
        ch, cw = c.shape
        ox, oy = lx + lw - cw - 18, ly + (lh - ch) // 2
        img[oy:oy + ch, ox:ox + cw] = np.where(c[..., None] < 128, 20, 236).astype(np.uint8)
    if label_text:
        cv2.putText(img, label_text[:10], (lx + 12, ly + 50), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (25, 25, 25), 2,
                    cv2.LINE_AA)
        cv2.putText(img, "LOT 4471", (lx + 12, ly + 95), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (25, 25, 25), 2, cv2.LINE_AA)
    if scratch:
        (x1, y1), (x2, y2) = SCRATCH
        cv2.line(img, (x1 + dx, y1 + dy), (x2 + dx, y2 + dy), (95, 97, 99), 2, cv2.LINE_AA)
    return cv2.GaussianBlur(img, (3, 3), 0.7)


def region(margin: int = 40, shift=(0, 0)) -> list[list[int]]:
    x0, y0 = PART.min(axis=0) - margin + np.array(shift)
    x1, y1 = PART.max(axis=0) + margin + np.array(shift)
    return [[int(x0), int(y0)], [int(x1), int(y0)], [int(x1), int(y1)], [int(x0), int(y1)]]
