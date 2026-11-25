"""Map a part into a measured drawing (2026-11-25, lane DRAW): no drawing needed.

    measured = reverse(image, partmap=None, region=None, px_per_mm=None, title="", capture_id=None)
    to_dxf(measured) -> str (R12 ASCII DXF, mm)      to_svg(measured) -> str

The outline, the through-holes (circles with diameters), slots (length x width) and other openings come from the part
map when present (else from segmentation inside the region); the part map's other features (codes, labels, clips, tabs,
fasteners, marks...) become labelled marks. Coordinates: millimetres from the top-left corner of the part's bounding box
in the picture's orientation (picture pixels when the scale is unknown - the drawing then says so).
"""
from __future__ import annotations

import math
import time
from typing import Any

import cv2
import numpy as np

from .geometry import classify_closed, polygon_area
from .model import DrawingError
from .segment import PartShape, SegmentError, from_partmap, segment_part

MARK_TYPES = ("code", "label", "text", "clip", "tab", "edge", "color", "fastener", "scratch", "spot", "dent", "stain",
              "mark", "other")


def _r(v: float, nd: int = 3) -> float:
    return float(round(float(v), nd))


def reverse(image: np.ndarray | None, *, partmap: dict[str, Any] | None = None, region: Any = None,
            px_per_mm: float | None = None, title: str = "", capture_id: str | None = None,
            scale_source: str = "given") -> dict[str, Any]:
    t0 = time.perf_counter()
    part: PartShape | None = None
    if partmap:
        part = from_partmap(partmap)
        if px_per_mm is None and partmap.get("px_per_mm"):
            px_per_mm = float(partmap["px_per_mm"])
            scale_source = "part map"
        if region is None:
            region = partmap.get("region")
    if part is None:
        if image is None:
            raise DrawingError("No picture and no part map to measure.")
        try:
            part = segment_part(image, region)
        except SegmentError as exc:
            raise DrawingError(str(exc), exc.action) from exc
    known = px_per_mm is not None and px_per_mm > 0
    f = 1.0 / float(px_per_mm) if known else 1.0
    units = "mm" if known else "px"
    origin = part.outer.min(axis=0)

    def u(p: np.ndarray) -> np.ndarray:
        return (np.asarray(p, np.float64).reshape(-1, 2) - origin) * f

    eps_px = max(0.35, 0.05 / f) if known else 0.5
    simp = cv2.approxPolyDP(part.outer.astype(np.float32).reshape(-1, 1, 2), eps_px, True).reshape(-1, 2)
    outline = u(simp)
    hi = u(part.outer).max(axis=0)
    holes, slots, cutouts = [], [], []
    for h in part.holes:
        cl = classify_closed(h, loose=True)
        if cl["shape"] == "circle":
            c = u(np.array([cl["center"]]))[0]
            holes.append({"id": f"H{len(holes) + 1:02d}", "center": [_r(c[0]), _r(c[1])],
                          "diameter": _r(cl["diameter"] * f)})
        elif cl["shape"] == "slot":
            c = u(np.array([cl["center"]]))[0]
            slots.append({"id": f"S{len(slots) + 1:02d}", "center": [_r(c[0]), _r(c[1])],
                          "length": _r(cl["length"] * f), "width": _r(cl["width"] * f), "angle": _r(cl["angle"], 2),
                          "ends": cl.get("ends", "round")})
        else:
            hp = cv2.approxPolyDP(h.astype(np.float32).reshape(-1, 1, 2), eps_px, True).reshape(-1, 2)
            pts = u(hp)
            lo2, hi2 = pts.min(axis=0), pts.max(axis=0)
            cutouts.append({"id": f"C{len(cutouts) + 1:02d}", "points": np.round(pts, 3).tolist(),
                            "size": [_r(hi2[0] - lo2[0]), _r(hi2[1] - lo2[1])],
                            "area": _r(polygon_area(pts))})
    marks = []
    for ft in (partmap or {}).get("features") or []:
        if ft.get("type") in ("hole", "slot") or ft.get("type") not in MARK_TYPES:
            continue
        c = ft.get("center")
        if not c:
            continue
        cc = u(np.array([c]))[0]
        poly = ft.get("polygon") or []
        label = ft.get("type", "mark")
        content = (ft.get("content") or "").strip()
        if ft.get("subtype"):
            label += f" ({ft['subtype']})"
        marks.append({"id": ft.get("id") or f"F{len(marks) + 1:03d}", "type": ft.get("type"), "label": label,
                      "content": content[:60], "center": [_r(cc[0]), _r(cc[1])],
                      "polygon": np.round(u(np.asarray(poly)), 3).tolist() if len(poly) >= 3 else [],
                      "size": ft.get("size_mm") if known else ft.get("size_px")})
    notes = [f"Measured from {'capture ' + capture_id if capture_id else 'a picture'}"
             + (f" at {px_per_mm:.4g} px/mm ({scale_source})" if known else " without a scale: sizes in pixels"),
             f"Part outline from the {part.source}"]
    return {"version": 1, "format": "measured", "title": title or "Measured part", "capture": capture_id,
            "units": units, "scale_known": known, "px_per_mm": _r(px_per_mm, 6) if known else None,
            "scale_source": scale_source if known else "none", "origin_px": [_r(origin[0], 2), _r(origin[1], 2)],
            "outline": np.round(outline, 3).tolist(), "holes": holes, "slots": slots, "cutouts": cutouts,
            "marks": marks, "overall": {"width": _r(hi[0]), "height": _r(hi[1])},
            "area": _r(part.area * f * f), "source": part.source, "notes": notes,
            "markings_ignored": len(part.markings), "timings_ms": {"total_ms": _r((time.perf_counter() - t0) * 1000.0, 1)}}


def slot_outline(s: dict[str, Any], tol: float = 0.01) -> np.ndarray:
    """Tessellated outline of a measured slot (view coordinates)."""
    c = np.asarray(s["center"], np.float64)
    a = math.radians(float(s.get("angle", 0.0)))
    L, W = float(s["length"]), float(s["width"])
    ux, uy = math.cos(a), math.sin(a)
    if s.get("ends") == "square":
        h, r = L / 2, W / 2
        return np.array([c + (-h * ux - r * -uy, -h * uy - r * ux), c + (h * ux - r * -uy, h * uy - r * ux),
                         c + (h * ux + r * -uy, h * uy + r * ux), c + (-h * ux + r * -uy, -h * uy + r * ux)])
    h, r = (L - W) / 2, W / 2
    n = 24
    pts = []
    for sign in (1, -1):
        cc = c + sign * h * np.array([ux, uy])
        base = a - math.pi / 2 if sign == 1 else a + math.pi / 2
        t = base + np.linspace(0, math.pi, n + 1)
        pts.append(np.column_stack([cc[0] + r * np.cos(t), cc[1] + r * np.sin(t)]))
    return np.vstack(pts)


# ------------------------------------------------------------------------------------------------ DXF (R12 ASCII)
class _Dxf:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def tag(self, code: int, value: Any) -> None:
        if isinstance(value, float):
            value = f"{value:.6f}".rstrip("0").rstrip(".") if abs(value) < 1e12 else f"{value:.6g}"
            if value in ("", "-0"):
                value = "0"
        self.lines.append(f"{code:>3}")
        self.lines.append(str(value))

    def text(self) -> str:
        return "\r\n".join(self.lines) + "\r\n"


def _dxf_text(s: str) -> str:
    return "".join(ch if 32 <= ord(ch) < 127 else ("%%c" if ch == "\u00d8" else "?") for ch in s)[:240]


def to_dxf(m: dict[str, Any]) -> str:
    """R12 ASCII DXF of a measured drawing: layers OUTLINE, HOLES, SLOTS, CUTOUTS, FEATURES (dashed), DIMS, NOTES."""
    H = float(m["overall"]["height"])
    W = float(m["overall"]["width"])

    def Y(y: float) -> float:
        return H - float(y)

    d = _Dxf()
    d.tag(999, "Creative Liquid Coatings Vision System - measured drawing")
    d.tag(0, "SECTION"); d.tag(2, "HEADER")
    d.tag(9, "$ACADVER"); d.tag(1, "AC1009")
    d.tag(9, "$INSUNITS"); d.tag(70, 4 if m["units"] == "mm" else 0)
    d.tag(9, "$MEASUREMENT"); d.tag(70, 1)
    d.tag(9, "$EXTMIN"); d.tag(10, -0.1 * W); d.tag(20, -0.15 * H); d.tag(30, 0.0)
    d.tag(9, "$EXTMAX"); d.tag(10, 1.1 * W); d.tag(20, 1.1 * H); d.tag(30, 0.0)
    d.tag(0, "ENDSEC")
    d.tag(0, "SECTION"); d.tag(2, "TABLES")
    d.tag(0, "TABLE"); d.tag(2, "LTYPE"); d.tag(70, 2)
    d.tag(0, "LTYPE"); d.tag(2, "CONTINUOUS"); d.tag(70, 0); d.tag(3, "Solid line"); d.tag(72, 65); d.tag(73, 0)
    d.tag(40, 0.0)
    d.tag(0, "LTYPE"); d.tag(2, "DASHED"); d.tag(70, 0); d.tag(3, "Dashed __ __ __"); d.tag(72, 65); d.tag(73, 2)
    d.tag(40, 0.75); d.tag(49, 0.5); d.tag(49, -0.25)
    d.tag(0, "ENDTAB")
    layers = [("OUTLINE", 7, "CONTINUOUS"), ("HOLES", 1, "CONTINUOUS"), ("SLOTS", 1, "CONTINUOUS"),
              ("CUTOUTS", 6, "CONTINUOUS"), ("FEATURES", 3, "DASHED"), ("DIMS", 2, "CONTINUOUS"),
              ("NOTES", 8, "CONTINUOUS")]
    d.tag(0, "TABLE"); d.tag(2, "LAYER"); d.tag(70, len(layers))
    for name, color, lt in layers:
        d.tag(0, "LAYER"); d.tag(2, name); d.tag(70, 0); d.tag(62, color); d.tag(6, lt)
    d.tag(0, "ENDTAB")
    d.tag(0, "ENDSEC")
    d.tag(0, "SECTION"); d.tag(2, "ENTITIES")
    th = max(0.8, round(0.018 * max(W, H), 2))

    def poly(pts: Any, layer: str, closed: bool = True, bulges: list[float] | None = None,
             ltype: str | None = None) -> None:
        d.tag(0, "POLYLINE"); d.tag(8, layer)
        if ltype:
            d.tag(6, ltype)
        d.tag(66, 1); d.tag(10, 0.0); d.tag(20, 0.0); d.tag(30, 0.0); d.tag(70, 1 if closed else 0)
        for k, (x, y) in enumerate(pts):
            d.tag(0, "VERTEX"); d.tag(8, layer); d.tag(10, float(x)); d.tag(20, Y(y)); d.tag(30, 0.0)
            if bulges and bulges[k]:
                d.tag(42, float(bulges[k]))
        d.tag(0, "SEQEND"); d.tag(8, layer)

    def text(x: float, y: float, s: str, layer: str, h: float = th) -> None:
        d.tag(0, "TEXT"); d.tag(8, layer); d.tag(10, float(x)); d.tag(20, Y(y)); d.tag(30, 0.0); d.tag(40, float(h))
        d.tag(1, _dxf_text(s))

    def line(a: tuple[float, float], b: tuple[float, float], layer: str, ltype: str | None = None) -> None:
        d.tag(0, "LINE"); d.tag(8, layer)
        if ltype:
            d.tag(6, ltype)
        d.tag(10, float(a[0])); d.tag(20, Y(a[1])); d.tag(30, 0.0)
        d.tag(11, float(b[0])); d.tag(21, Y(b[1])); d.tag(31, 0.0)

    poly(m["outline"], "OUTLINE")
    for h in m["holes"]:
        d.tag(0, "CIRCLE"); d.tag(8, "HOLES"); d.tag(10, float(h["center"][0])); d.tag(20, Y(h["center"][1]))
        d.tag(30, 0.0); d.tag(40, float(h["diameter"]) / 2)
        text(h["center"][0] + h["diameter"] / 2 + th * 0.3, h["center"][1] - th * 0.3,
             f"{h['id']} %%c{h['diameter']:.2f}", "DIMS", th * 0.8)
    for s in m["slots"]:
        c = np.asarray(s["center"], np.float64)
        a = math.radians(float(s["angle"]))
        u = np.array([math.cos(a), math.sin(a)])
        v = np.array([-u[1], u[0]])
        L, Wd = float(s["length"]), float(s["width"])
        if s.get("ends") == "square":
            hh, r = L / 2, Wd / 2
            pts = [c - u * hh + v * r, c + u * hh + v * r, c + u * hh - v * r, c - u * hh - v * r]
            poly(pts, "SLOTS")
        else:
            hh, r = (L - Wd) / 2, Wd / 2
            pts = [c - u * hh + v * r, c + u * hh + v * r, c + u * hh - v * r, c - u * hh - v * r]
            dx = np.array([[p[0], Y(p[1])] for p in pts])
            area = 0.5 * float(np.dot(dx[:, 0], np.roll(dx[:, 1], -1)) - np.dot(dx[:, 1], np.roll(dx[:, 0], -1)))
            b = 1.0 if area > 0 else -1.0
            poly(pts, "SLOTS", bulges=[0.0, b, 0.0, b])
        text(c[0] + th * 0.5, c[1] - Wd / 2 - th * 0.4, f"{s['id']} {L:.2f} x {Wd:.2f}", "DIMS", th * 0.8)
    for c in m["cutouts"]:
        poly(c["points"], "CUTOUTS")
        cc = np.asarray(c["points"]).mean(axis=0)
        text(cc[0], cc[1], f"{c['id']} {c['size'][0]:.1f} x {c['size'][1]:.1f}", "DIMS", th * 0.7)
    for mk in m["marks"]:
        x, y = mk["center"]
        s = th * 0.6
        line((x - s, y), (x + s, y), "FEATURES")
        line((x, y - s), (x, y + s), "FEATURES")
        if len(mk.get("polygon") or []) >= 3:
            pts = mk["polygon"]
            for k in range(len(pts)):
                line(tuple(pts[k]), tuple(pts[(k + 1) % len(pts)]), "FEATURES", "DASHED")
        label = f"{mk['id']} {mk['label']}" + (f": {mk['content']}" if mk.get("content") else "")
        text(x + s * 1.3, y - s * 0.3, label, "NOTES", th * 0.7)
    # overall dimensions (lines + text; plain entities read by every program)
    off = th * 2.2
    line((0, H + off), (W, H + off), "DIMS")
    line((0, H + off * 0.4), (0, H + off * 1.4), "DIMS")
    line((W, H + off * 0.4), (W, H + off * 1.4), "DIMS")
    text(W / 2 - th * 2.5, H + off + th * 1.3, f"{W:.2f}", "DIMS")
    line((-off, 0), (-off, H), "DIMS")
    line((-off * 0.4, 0), (-off * 1.4, 0), "DIMS")
    line((-off * 0.4, H), (-off * 1.4, H), "DIMS")
    text(-off - th * 4.5, H / 2, f"{H:.2f}", "DIMS")
    for k, note in enumerate(m.get("notes") or []):
        text(0, -th * (1.8 + 1.5 * k), note, "NOTES", th * 0.7)
    text(0, -th * (1.8 + 1.5 * len(m.get("notes") or [])), f"Units: {m['units']}", "NOTES", th * 0.7)
    d.tag(0, "ENDSEC")
    d.tag(0, "EOF")
    return d.text()


# ------------------------------------------------------------------------------------------------ SVG
def _esc(s: str) -> str:
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))


def _path(pts: Any, closed: bool = True) -> str:
    p = np.asarray(pts, np.float64).reshape(-1, 2)
    if len(p) == 0:
        return ""
    s = "M" + " L".join(f"{x:.3f},{y:.3f}" for x, y in p)
    return s + (" Z" if closed else "")


def to_svg(m: dict[str, Any]) -> str:
    W = float(m["overall"]["width"])
    H = float(m["overall"]["height"])
    th = max(0.8, round(0.018 * max(W, H), 2))
    pad = th * 6
    vb = (-pad, -th * 8, W + 2 * pad, H + th * 8 + pad + th * 3 * (len(m.get("notes") or []) + 1))
    unit = "mm" if m["units"] == "mm" else "px"
    sw = max(0.15, 0.0025 * max(W, H))
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{vb[2]:.2f}{unit}" height="{vb[3]:.2f}{unit}" '
           f'viewBox="{vb[0]:.3f} {vb[1]:.3f} {vb[2]:.3f} {vb[3]:.3f}" class="measured-drawing">',
           f"<title>{_esc(m.get('title') or 'Measured part')}</title>",
           f'<g id="outline" class="dw-outline" fill="none" stroke="#000" stroke-width="{sw * 2:.3f}">'
           f'<path d="{_path(m["outline"])}"/></g>',
           f'<g id="holes" class="dw-hole" fill="none" stroke="#000" stroke-width="{sw * 1.5:.3f}">']
    for h in m["holes"]:
        out.append(f'<circle cx="{h["center"][0]:.3f}" cy="{h["center"][1]:.3f}" r="{h["diameter"] / 2:.3f}">'
                   f'<title>{_esc(h["id"])} diameter {h["diameter"]:.2f} {unit}</title></circle>')
    out.append("</g>")
    out.append(f'<g id="slots" class="dw-slot" fill="none" stroke="#000" stroke-width="{sw * 1.5:.3f}">')
    for s in m["slots"]:
        out.append(f'<path d="{_path(slot_outline(s))}"><title>{_esc(s["id"])} {s["length"]:.2f} x '
                   f'{s["width"]:.2f} {unit}</title></path>')
    for c in m["cutouts"]:
        out.append(f'<path d="{_path(c["points"])}"><title>{_esc(c["id"])}</title></path>')
    out.append("</g>")
    fs = th
    out.append(f'<g id="dims" class="dw-dim" fill="#000" stroke="#000" stroke-width="{sw:.3f}" '
               f'font-family="sans-serif" font-size="{fs:.2f}">')
    off = th * 2.2
    out.append(f'<path fill="none" d="M0,{-off:.3f} H{W:.3f} M0,{-off * 1.4:.3f} V{-off * 0.4:.3f} M{W:.3f},'
               f'{-off * 1.4:.3f} V{-off * 0.4:.3f} M{-off:.3f},0 V{H:.3f} M{-off * 1.4:.3f},0 H{-off * 0.4:.3f} '
               f'M{-off * 1.4:.3f},{H:.3f} H{-off * 0.4:.3f}"/>')
    out.append(f'<text stroke="none" x="{W / 2:.3f}" y="{-off - th * 0.5:.3f}" text-anchor="middle">{W:.2f}</text>')
    out.append(f'<text stroke="none" x="{-off - th * 0.5:.3f}" y="{H / 2:.3f}" text-anchor="end">{H:.2f}</text>')
    for h in m["holes"]:
        out.append(f'<text stroke="none" font-size="{fs * 0.8:.2f}" x="{h["center"][0] + h["diameter"] / 2 + th * 0.3:.3f}" '
                   f'y="{h["center"][1] - th * 0.3:.3f}">{_esc(h["id"])} \u00d8{h["diameter"]:.2f}</text>')
    for s in m["slots"]:
        out.append(f'<text stroke="none" font-size="{fs * 0.8:.2f}" x="{s["center"][0]:.3f}" '
                   f'y="{s["center"][1] - s["width"] / 2 - th * 0.4:.3f}" text-anchor="middle">{_esc(s["id"])} '
                   f'{s["length"]:.2f} x {s["width"]:.2f}</text>')
    out.append("</g>")
    out.append(f'<g id="features" class="dw-mark" fill="none" stroke="#000" stroke-width="{sw:.3f}" '
               f'stroke-dasharray="{th * 0.6:.2f} {th * 0.4:.2f}" font-family="sans-serif" font-size="{fs * 0.7:.2f}">')
    for mk in m["marks"]:
        x, y = mk["center"]
        if len(mk.get("polygon") or []) >= 3:
            out.append(f'<path d="{_path(mk["polygon"])}"/>')
        label = f"{mk['id']} {mk['label']}" + (f": {mk['content']}" if mk.get("content") else "")
        out.append(f'<path stroke-dasharray="none" d="M{x - th * 0.6:.3f},{y:.3f} h{th * 1.2:.3f} M{x:.3f},'
                   f'{y - th * 0.6:.3f} v{th * 1.2:.3f}"/>')
        out.append(f'<text fill="#000" stroke="none" x="{x + th:.3f}" y="{y - th * 0.3:.3f}">{_esc(label)}</text>')
    out.append("</g>")
    out.append(f'<g id="notes" class="dw-note" fill="#000" font-family="sans-serif" font-size="{fs * 0.7:.2f}">')
    for k, note in enumerate((m.get("notes") or []) + [f"Units: {m['units']}"]):
        out.append(f'<text x="0" y="{H + pad * 0.6 + th * 1.5 * (k + 1):.3f}">{_esc(note)}</text>')
    out.append("</g></svg>")
    return "\n".join(out) + "\n"


def drawing_svg(model: dict[str, Any]) -> str:
    """Preview of an imported drawing (classes dw-outline / dw-hole / dw-slot / dw-cutout / dw-frame / dw-path /
    dw-note, presentation attributes so the file also reads on its own)."""
    if not model.get("loops"):
        label = "STEP source document - upload the processed mesh (.npz + .json) to compare" \
            if model.get("format") == "step" else "No geometry"
        return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 120" class="drawing-preview">'
                '<rect class="dw-frame" x="2" y="2" width="396" height="116" fill="none" stroke="#888"/>'
                f'<text class="dw-note" x="200" y="64" text-anchor="middle" font-family="sans-serif" font-size="12" '
                f'fill="#444">{_esc(label)}</text></svg>\n')
    x0, y0, x1, y1 = [float(v) for v in model["bbox"]]
    w, h = max(x1 - x0, 1e-6), max(y1 - y0, 1e-6)
    pad = 0.04 * max(w, h)
    sw = 0.004 * max(w, h)
    vb = f"{x0 - pad:.3f} {y0 - pad:.3f} {w + 2 * pad:.3f} {h + 2 * pad:.3f}"
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{vb}" preserveAspectRatio="xMidYMid meet" '
           f'class="drawing-preview" data-units="{_esc(model.get("units", "mm"))}">']
    styles = {"outline": ("dw-outline", 1.6), "hole": ("dw-hole", 1.2), "slot": ("dw-slot", 1.2),
              "cutout": ("dw-cutout", 1.2), "island": ("dw-island", 1.0), "frame": ("dw-frame", 0.6)}
    for lp in model.get("loops", []):
        cls, k = styles.get(lp["role"], ("dw-other", 1.0))
        tip = lp["role"]
        sh = lp.get("shape") or {}
        if lp["role"] == "hole" and "diameter" in sh:
            tip += f" diameter {sh['diameter']:.2f}"
        if lp["role"] == "slot" and "length" in sh:
            tip += f" {sh['length']:.2f} x {sh['width']:.2f}"
        out.append(f'<path class="{cls}" data-id="{lp["id"]}" fill="none" stroke="#000" stroke-width="{sw * k:.4f}" '
                   f'd="{_path(lp["points"])}"><title>{_esc(lp["id"])} {_esc(tip)}</title></path>')
    cad = model.get("cad") or {}
    for hole in cad.get("mounting_holes") or []:
        cx, cy = hole["view"]
        out.append(f'<circle class="dw-hole" fill="none" stroke="#000" stroke-width="{sw * 1.2:.4f}" cx="{cx:.3f}" '
                   f'cy="{cy:.3f}" r="{max(hole["diameter"] / 2, sw * 3):.3f}"><title>{_esc(hole["id"])} diameter '
                   f'{hole["diameter"]:.2f} mm</title></circle>')
    for site in cad.get("sites") or []:
        cx, cy = site["view"]
        k = 0.015 * max(w, h)
        out.append(f'<path class="dw-site" fill="none" stroke="#000" stroke-width="{sw:.4f}" '
                   f'd="M{cx - k:.3f},{cy - k:.3f} L{cx + k:.3f},{cy + k:.3f} M{cx - k:.3f},{cy + k:.3f} '
                   f'L{cx + k:.3f},{cy - k:.3f}"><title>{_esc(site["id"])}</title></path>')
    for p in model.get("paths", [])[:1000]:
        out.append(f'<path class="dw-path" fill="none" stroke="#888" stroke-width="{sw * 0.6:.4f}" '
                   f'stroke-dasharray="{sw * 4:.3f} {sw * 3:.3f}" d="{_path(p["points"], False)}"/>')
    for nt in model.get("notes", [])[:300]:
        if nt.get("pos") is None:
            continue
        hgt = max(float(nt.get("height") or 0) or 0.0, 0.012 * max(w, h))
        txt = nt["text"].split("\n")[0][:80]
        out.append(f'<text class="dw-note" fill="#444" font-family="sans-serif" font-size="{hgt:.3f}" '
                   f'x="{nt["pos"][0]:.3f}" y="{nt["pos"][1]:.3f}">{_esc(txt)}</text>')
    out.append("</svg>")
    return "\n".join(out) + "\n"
