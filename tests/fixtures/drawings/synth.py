"""Synthetic drawings and pictures for the drawing tests (lane DRAW, 2026-11-25).

A small asymmetric plate (mm, y down) with a rounded corner, a chamfer, two round holes and a slot; a tiny DXF and SVG
writer for it; and a renderer that draws it into a picture at a known scale, rotation, mirror and position.
"""
from __future__ import annotations

import math

import cv2
import numpy as np

PLATE_W, PLATE_H = 120.0, 80.0


def _arc(cx: float, cy: float, r: float, a0: float, a1: float, n: int = 48) -> np.ndarray:
    t = np.linspace(math.radians(a0), math.radians(a1), n)
    return np.column_stack([cx + r * np.cos(t), cy + r * np.sin(t)])


def plate(move_edge_mm: float = 0.0) -> dict:
    """Outline (closed, y down): top edge, rounded top-right corner R15, right edge, chamfer at the bottom right,
    a notch step on the bottom edge, left edge. move_edge_mm pushes the right edge outward (x)."""
    W, H = PLATE_W + move_edge_mm, PLATE_H
    pts = [np.array([[0.0, 0.0], [W - 15.0, 0.0]]),
           _arc(W - 15.0, 15.0, 15.0, -90, 0)[1:],
           np.array([[W, H - 10.0], [W - 10.0, H], [45.0, H], [45.0, H - 12.0], [20.0, H - 12.0], [20.0, H],
                     [0.0, H]])]
    outline = np.vstack(pts)
    holes = [{"kind": "circle", "center": (25.0, 22.0), "d": 10.0},
             {"kind": "circle", "center": (95.0, 55.0), "d": 6.0},
             {"kind": "slot", "center": (62.0, 28.0), "length": 24.0, "width": 8.0}]
    return {"outline": outline, "holes": holes}


def slot_pts(c: tuple[float, float], length: float, width: float, n: int = 32) -> np.ndarray:
    h, r = (length - width) / 2, width / 2
    a = _arc(c[0] + h, c[1], r, -90, 90, n)
    b = _arc(c[0] - h, c[1], r, 90, 270, n)
    return np.vstack([a, b])


def hole_pts(h: dict, n: int = 96) -> np.ndarray:
    if h["kind"] == "circle":
        t = np.linspace(0, 2 * math.pi, n, endpoint=False)
        return np.column_stack([h["center"][0] + h["d"] / 2 * np.cos(t), h["center"][1] + h["d"] / 2 * np.sin(t)])
    return slot_pts(h["center"], h["length"], h["width"])


# ------------------------------------------------------------------------------------------------ tiny writers
def dxf(part: dict, *, insunits: int | None = 4, scale: float = 1.0, use_block: bool = False,
        extra: str = "") -> bytes:
    """DXF of the plate in CAD coordinates (y up): outline as LINE + ARC entities, holes as CIRCLE, slot as an
    LWPOLYLINE with bulges; a TEXT note and a DIMENSION; optionally the holes inside a BLOCK + INSERT."""
    f = scale
    out: list[str] = []

    def t(code: int, val: object) -> None:
        out.append(str(code))
        out.append(str(val))

    W = PLATE_W
    H = PLATE_H

    def Y(y: float) -> float:
        return (H - y) * f

    t(0, "SECTION"); t(2, "HEADER")
    if insunits is not None:
        t(9, "$INSUNITS"); t(70, insunits)
    t(0, "ENDSEC")
    blocks: list[str] = []
    ents: list[tuple[int, object]] = []

    def e(*pairs: tuple[int, object]) -> None:
        ents.extend(pairs)

    # outline (y up): (0,H)->(W-15,H) line, arc R15 centre (W-15, H-15) from 90 to 0 (clockwise) = ARC 0..90
    e((0, "LINE"), (8, "OUTLINE"), (10, 0.0), (20, Y(0)), (11, (W - 15) * f), (21, Y(0)))
    e((0, "ARC"), (8, "OUTLINE"), (10, (W - 15) * f), (20, Y(15)), (40, 15 * f), (50, 0.0), (51, 90.0))
    e((0, "LINE"), (8, "OUTLINE"), (10, W * f), (20, Y(15)), (11, W * f), (21, Y(H - 10)))
    pts = [(W, H - 10.0), (W - 10.0, H), (45.0, H), (45.0, H - 12.0), (20.0, H - 12.0), (20.0, H), (0.0, H),
           (0.0, 0.0)]
    for a, b in zip(pts[:-1], pts[1:]):
        e((0, "LINE"), (8, "OUTLINE"), (10, a[0] * f), (20, Y(a[1])), (11, b[0] * f), (21, Y(b[1])))
    hole_ents: list[tuple[int, object]] = []
    for h in part["holes"]:
        cx, cy = h["center"]
        if h["kind"] == "circle":
            hole_ents += [(0, "CIRCLE"), (8, "HOLES"), (10, cx * f), (20, Y(cy)), (40, h["d"] / 2 * f)]
        else:
            hh, r = (h["length"] - h["width"]) / 2, h["width"] / 2
            v = [(cx - hh, cy - r), (cx + hh, cy - r), (cx + hh, cy + r), (cx - hh, cy + r)]
            hole_ents += [(0, "LWPOLYLINE"), (8, "HOLES"), (90, 4), (70, 1)]
            # in y-up coordinates the order (x-, top) -> (x+, top) -> (x+, bottom) -> (x-, bottom) is clockwise
            for k, (x, y) in enumerate(v):
                hole_ents += [(10, x * f), (20, Y(y))]
                if k in (1, 3):
                    hole_ents += [(42, -1.0)]
    if use_block:
        blocks += ["0", "SECTION", "2", "BLOCKS", "0", "BLOCK", "8", "0", "2", "HOLESET", "70", "0",
                   "10", "0.0", "20", "0.0"]
        for c, v in hole_ents:
            blocks += [str(c), str(v)]
        blocks += ["0", "ENDBLK", "0", "ENDSEC"]
        e((0, "INSERT"), (8, "0"), (2, "HOLESET"), (10, 0.0), (20, 0.0))
    else:
        ents.extend(hole_ents)
    e((0, "TEXT"), (8, "NOTES"), (10, 5 * f), (20, Y(-8)), (40, 3.5 * f), (1, "PLATE A-100 %%c10 HOLES"))
    e((0, "MTEXT"), (8, "NOTES"), (10, 5 * f), (20, Y(-14)), (40, 2.5 * f), (1, "{\\fArial|b0;MATERIAL\\PPP 3 mm}"))
    e((0, "DIMENSION"), (8, "DIMS"), (2, "*D1"), (10, 0.0), (20, Y(-4)), (11, 60 * f), (21, Y(-4)), (70, 0),
      (1, ""), (42, W * f))
    out += blocks
    t(0, "SECTION"); t(2, "ENTITIES")
    for c, v in ents:
        t(c, v)
    if extra:
        out.extend(extra.strip("\n").split("\n"))
    t(0, "ENDSEC"); t(0, "EOF")
    return ("\n".join(out) + "\n").encode("utf-8")


def svg(part: dict, *, units: str = "mm", group_transform: str = "") -> bytes:
    """SVG of the plate: outline as a path with an arc command, holes as circles, slot as a path, a text note."""
    W, H = PLATE_W, PLATE_H
    d = (f"M0,0 H{W - 15} A15,15 0 0 1 {W},15 V{H - 10} L{W - 10},{H} H45 V{H - 12} H20 V{H} H0 Z")
    items = [f'<path d="{d}" fill="none" stroke="black"/>']
    for h in part["holes"]:
        if h["kind"] == "circle":
            items.append(f'<circle cx="{h["center"][0]}" cy="{h["center"][1]}" r="{h["d"] / 2}" fill="none" '
                         f'stroke="black"/>')
        else:
            cx, cy = h["center"]
            hh, r = (h["length"] - h["width"]) / 2, h["width"] / 2
            items.append(f'<path d="M{cx - hh},{cy - r} h{2 * hh} a{r},{r} 0 0 1 0,{2 * r} h{-2 * hh} '
                         f'a{r},{r} 0 0 1 0,{-2 * r} z" fill="none" stroke="black"/>')
    items.append('<text x="5" y="-5" font-size="3">PLATE A-100</text>')
    body = "".join(items)
    if group_transform:
        body = f'<g transform="{group_transform}">{body}</g>'
    if units == "mm":
        head = '<svg xmlns="http://www.w3.org/2000/svg" width="140mm" height="100mm" viewBox="-10 -10 140 100">'
    else:
        head = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="-10 -10 140 100">'
    return (head + body + "</svg>").encode("utf-8")


# ------------------------------------------------------------------------------------------------ renderer
def transform(scale: float, angle_deg: float, mirror: bool, tx: float, ty: float) -> np.ndarray:
    a = math.radians(angle_deg)
    r = np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]]) * scale
    if mirror:
        r = r @ np.diag([-1.0, 1.0])
    return np.column_stack([r, [tx, ty]])


def render(part: dict, m: np.ndarray, size: tuple[int, int] = (1280, 960), *, drop_hole: int | None = None,
           extra_hole: tuple[float, float, float] | None = None, bg: int = 205, fg: int = 55, noise: float = 3.0,
           seed: int = 3, ss: int = 4) -> np.ndarray:
    """Grey picture (as BGR) of the part placed by m (mm -> px), anti-aliased by supersampling."""
    w, h = size
    big = np.full((h * ss, w * ss), bg, np.uint8)

    def P(p: np.ndarray) -> np.ndarray:
        q = (p @ m[:, :2].T + m[:, 2]) * ss
        return np.round(q * 16).astype(np.int32).reshape(-1, 1, 2)

    cv2.fillPoly(big, [P(part["outline"])], fg, cv2.LINE_8, 4)
    for k, hd in enumerate(part["holes"]):
        if k == drop_hole:
            continue
        cv2.fillPoly(big, [P(hole_pts(hd))], bg, cv2.LINE_8, 4)
    if extra_hole is not None:
        cx, cy, d = extra_hole
        cv2.fillPoly(big, [P(hole_pts({"kind": "circle", "center": (cx, cy), "d": d}))], bg, cv2.LINE_8, 4)
    img = cv2.resize(big, (w, h), interpolation=cv2.INTER_AREA).astype(np.float32)
    rng = np.random.default_rng(seed)
    img += rng.normal(0, noise, img.shape).astype(np.float32)
    img = np.clip(img, 0, 255).astype(np.uint8)
    return cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
