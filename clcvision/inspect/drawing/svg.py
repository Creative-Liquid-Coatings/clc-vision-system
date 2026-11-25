"""SVG import (2026-11-25, lane DRAW): path (M L H V C S Q T A Z, absolute and relative), rect (rounded corners),
circle, ellipse, line, polyline, polygon, use, nested groups with transforms (matrix, translate, scale, rotate, skewX,
skewY) and text notes. Units: the root width/height (mm, cm, in, pt, px at 96 dpi) together with the viewBox give the
millimetres per user unit; without units 1 user unit = 1 mm is assumed (and said).
"""
from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from typing import Any

import numpy as np

from .geometry import Primitive, circle_points
from .model import DrawingError, build

MAX_BYTES = 30 * 1024 * 1024
MAX_ELEMENTS = 200_000
UNIT_MM = {"mm": 1.0, "cm": 10.0, "in": 25.4, "pt": 25.4 / 72, "pc": 25.4 / 6, "px": 25.4 / 96, "q": 0.25,
           "m": 1000.0}
NUM = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
SKIP = {"defs", "clippath", "mask", "symbol", "marker", "pattern", "metadata", "title", "desc", "style", "script",
        "lineargradient", "radialgradient", "filter", "font", "foreignobject"}


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def _length(v: str | None) -> tuple[float | None, str]:
    if not v:
        return None, ""
    m = re.match(r"\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*([a-zA-Z%]*)", v)
    if not m:
        return None, ""
    return float(m.group(1)), m.group(2).lower()


def _num(v: str | None, default: float = 0.0) -> float:
    x, unit = _length(v)
    if x is None:
        return default
    if unit in UNIT_MM and unit != "px":
        return x * UNIT_MM[unit] / UNIT_MM["px"]    # an absolute unit inside user space: px based (CSS)
    return x


def parse_transform(s: str | None) -> np.ndarray:
    m = np.eye(3)
    if not s:
        return m
    for name, args in re.findall(r"([a-zA-Z]+)\s*\(([^)]*)\)", s):
        a = [float(x) for x in NUM.findall(args)]
        name = name.lower()
        t = np.eye(3)
        if name == "matrix" and len(a) >= 6:
            t = np.array([[a[0], a[2], a[4]], [a[1], a[3], a[5]], [0, 0, 1.0]])
        elif name == "translate" and a:
            t[0, 2] = a[0]
            t[1, 2] = a[1] if len(a) > 1 else 0.0
        elif name == "scale" and a:
            t[0, 0] = a[0]
            t[1, 1] = a[1] if len(a) > 1 else a[0]
        elif name == "rotate" and a:
            r = math.radians(a[0])
            c, s_ = math.cos(r), math.sin(r)
            rot = np.array([[c, -s_, 0], [s_, c, 0], [0, 0, 1.0]])
            if len(a) >= 3:
                tr = np.array([[1, 0, a[1]], [0, 1, a[2]], [0, 0, 1.0]])
                tb = np.array([[1, 0, -a[1]], [0, 1, -a[2]], [0, 0, 1.0]])
                rot = tr @ rot @ tb
            t = rot
        elif name == "skewx" and a:
            t[0, 1] = math.tan(math.radians(a[0]))
        elif name == "skewy" and a:
            t[1, 0] = math.tan(math.radians(a[0]))
        m = m @ t
    return m


def _cubic(p0: np.ndarray, p1: np.ndarray, p2: np.ndarray, p3: np.ndarray, tol: float) -> np.ndarray:
    span = np.hypot(*(p1 - p0)) + np.hypot(*(p2 - p1)) + np.hypot(*(p3 - p2))
    n = int(min(400, max(8, math.sqrt(span / max(tol, 1e-9)) * 1.5)))
    t = np.linspace(0, 1, n + 1)[:, None]
    return ((1 - t) ** 3) * p0 + 3 * ((1 - t) ** 2) * t * p1 + 3 * (1 - t) * t * t * p2 + t ** 3 * p3


def _quad(p0: np.ndarray, p1: np.ndarray, p2: np.ndarray, tol: float) -> np.ndarray:
    span = np.hypot(*(p1 - p0)) + np.hypot(*(p2 - p1))
    n = int(min(400, max(8, math.sqrt(span / max(tol, 1e-9)) * 1.5)))
    t = np.linspace(0, 1, n + 1)[:, None]
    return ((1 - t) ** 2) * p0 + 2 * (1 - t) * t * p1 + t * t * p2


def _arc(p0: np.ndarray, rx: float, ry: float, phi_deg: float, large: bool, sweep: bool, p1: np.ndarray,
         tol: float) -> tuple[np.ndarray, float | None]:
    """SVG elliptical arc (endpoint parameterisation, SVG 1.1 F.6.5). Returns (points, radius if circular)."""
    if rx == 0 or ry == 0 or np.allclose(p0, p1):
        return np.vstack([p0, p1]), None
    rx, ry = abs(rx), abs(ry)
    phi = math.radians(phi_deg)
    c, s = math.cos(phi), math.sin(phi)
    dx, dy = (p0 - p1) / 2.0
    x1p, y1p = c * dx + s * dy, -s * dx + c * dy
    lam = (x1p / rx) ** 2 + (y1p / ry) ** 2
    if lam > 1:
        rx, ry = rx * math.sqrt(lam), ry * math.sqrt(lam)
    num = rx * rx * ry * ry - rx * rx * y1p * y1p - ry * ry * x1p * x1p
    den = rx * rx * y1p * y1p + ry * ry * x1p * x1p
    coef = math.sqrt(max(0.0, num / den)) if den > 0 else 0.0
    if large == sweep:
        coef = -coef
    cxp, cyp = coef * rx * y1p / ry, -coef * ry * x1p / rx
    mid = (p0 + p1) / 2.0
    cx, cy = c * cxp - s * cyp + mid[0], s * cxp + c * cyp + mid[1]

    def ang(ux: float, uy: float, vx: float, vy: float) -> float:
        a = math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)
        return a

    t1 = ang(1, 0, (x1p - cxp) / rx, (y1p - cyp) / ry)
    dt = ang((x1p - cxp) / rx, (y1p - cyp) / ry, (-x1p - cxp) / rx, (-y1p - cyp) / ry)
    if not sweep and dt > 0:
        dt -= 2 * math.pi
    elif sweep and dt < 0:
        dt += 2 * math.pi
    r = max(rx, ry)
    step = 2 * math.acos(max(0.0, 1 - tol / r)) if r > tol else math.pi / 8
    n = int(min(720, max(4, math.ceil(abs(dt) / max(step, 1e-3)), math.ceil(abs(dt) / (math.pi / 16)))))
    t = t1 + np.linspace(0, dt, n + 1)
    x = cx + rx * np.cos(t) * c - ry * np.sin(t) * s
    y = cy + rx * np.cos(t) * s + ry * np.sin(t) * c
    pts = np.column_stack([x, y])
    pts[0], pts[-1] = p0, p1
    return pts, (rx if abs(rx - ry) < 1e-9 * rx else None)


def _path_tokens(d: str) -> list[str]:
    return re.findall(r"[MmZzLlHhVvCcSsQqTtAa]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", d)


def parse_path(d: str, tol: float) -> list[Primitive]:
    """Subpaths of an SVG path as primitives (user units, before the element transform)."""
    toks = _path_tokens(d)
    out: list[Primitive] = []
    i = 0
    cur = np.zeros(2)
    start = np.zeros(2)
    pts: list[np.ndarray] = []
    breaks: list[int] = []
    kinds: list[str] = []
    radii: list[float | None] = []
    count = 0
    last_ctrl: np.ndarray | None = None
    last_cmd = ""
    cmd = ""

    def flush(closed: bool) -> None:
        nonlocal pts, breaks, kinds, radii, count
        if pts:
            arr = np.vstack(pts + [cur[None, :]])
            if closed and np.hypot(*(arr[0] - arr[-1])) < 1e-9 and len(arr) > 2:
                arr = arr[:-1]
            if len(arr) >= 2:
                out.append(Primitive(arr, closed, "path", breaks=list(breaks), kinds=list(kinds), radius=list(radii)))
        pts, breaks, kinds, radii, count = [], [], [], [], 0

    def add(piece: np.ndarray, kind: str, r: float | None = None) -> None:
        nonlocal count
        if len(piece) < 2:
            return
        breaks.append(count)
        kinds.append(kind)
        radii.append(r)
        pts.append(piece[:-1])
        count += len(piece) - 1

    def nums(k: int) -> list[float]:
        nonlocal i
        vals = []
        for _ in range(k):
            if i >= len(toks) or toks[i].isalpha():
                raise DrawingError("An SVG path has a broken 'd' attribute.", "Save the SVG again from the CAD or "
                                   "drawing program (plain SVG) and upload again.")
            vals.append(float(toks[i]))
            i += 1
        return vals

    def flag() -> bool:
        nonlocal i
        t = toks[i]
        if t in ("0", "1"):
            i += 1
            return t == "1"
        # packed flags like "11" or "01.5": split the first character off
        v = t[0] == "1"
        toks[i] = t[1:]
        if toks[i] == "":
            i += 1
        return v

    while i < len(toks):
        t = toks[i]
        if t.isalpha():
            cmd = t
            i += 1
        elif not cmd:
            raise DrawingError("An SVG path does not start with a move.")
        rel = cmd.islower()
        c = cmd.upper()
        base = cur if rel else np.zeros(2)
        if c == "M":
            x, y = nums(2)
            flush(False)
            cur = base + (x, y)
            start = cur.copy()
            cmd = "l" if rel else "L"            # following pairs are line-tos
            last_ctrl = None
        elif c == "Z":
            if pts or not np.allclose(cur, start):
                if not np.allclose(cur, start):
                    add(np.vstack([cur, start]), "line")
                    cur = start.copy()
                flush(True)
            cur = start.copy()
            last_ctrl = None
            cmd = ""
            if i < len(toks) and not toks[i].isalpha():
                cmd = "l" if rel else "L"
        elif c == "L":
            x, y = nums(2)
            nxt = base + (x, y)
            add(np.vstack([cur, nxt]), "line")
            cur = nxt
            last_ctrl = None
        elif c == "H":
            (x,) = nums(1)
            nxt = np.array([cur[0] + x if rel else x, cur[1]])
            add(np.vstack([cur, nxt]), "line")
            cur = nxt
            last_ctrl = None
        elif c == "V":
            (y,) = nums(1)
            nxt = np.array([cur[0], cur[1] + y if rel else y])
            add(np.vstack([cur, nxt]), "line")
            cur = nxt
            last_ctrl = None
        elif c in ("C", "S"):
            if c == "C":
                a = nums(6)
                p1, p2, p3 = base + a[0:2], base + a[2:4], base + a[4:6]
            else:
                a = nums(4)
                p1 = 2 * cur - last_ctrl if (last_ctrl is not None and last_cmd in "CS") else cur.copy()
                p2, p3 = base + a[0:2], base + a[2:4]
            add(_cubic(cur, p1, p2, p3, tol), "curve")
            last_ctrl = p2
            cur = p3
        elif c in ("Q", "T"):
            if c == "Q":
                a = nums(4)
                p1, p2 = base + a[0:2], base + a[2:4]
            else:
                a = nums(2)
                p1 = 2 * cur - last_ctrl if (last_ctrl is not None and last_cmd in "QT") else cur.copy()
                p2 = base + a[0:2]
            add(_quad(cur, p1, p2, tol), "curve")
            last_ctrl = p1
            cur = p2
        elif c == "A":
            rx, ry, rot = nums(3)
            large = flag()
            sweep = flag()
            x, y = nums(2)
            nxt = base + (x, y)
            piece, r = _arc(cur, rx, ry, rot, large, sweep, nxt, tol)
            add(piece, "arc" if r is not None else "curve", r)
            cur = nxt
            last_ctrl = None
        else:
            i += 1
        last_cmd = c
    flush(False)
    return out


class SvgReader:
    def __init__(self, data: bytes, *, unit_override: str | None = None) -> None:
        head = data[:4096].lower()
        if b"<!entity" in data.lower():
            raise DrawingError("The SVG file declares XML entities, which are not accepted.",
                               "Save the SVG again as plain SVG and upload again.")
        try:
            self.root = ET.fromstring(data)
        except ET.ParseError as exc:
            raise DrawingError(f"Not a readable SVG file ({exc}).", "Save the drawing again as plain SVG.") from exc
        if _local(self.root.tag) != "svg":
            raise DrawingError("The file is XML but not SVG." if b"<svg" not in head else "The SVG root is missing.")
        self.warnings: list[str] = []
        self.ids: dict[str, ET.Element] = {}
        for el in self.root.iter():
            eid = el.get("id")
            if eid:
                self.ids[eid] = el
        self.mm_per_unit, self.unit_note, self.root_m = self._units(unit_override)
        self.tol = 0.01 / self.mm_per_unit
        self.prims: list[Primitive] = []
        self.notes: list[dict[str, Any]] = []
        self.count = 0

    def _units(self, override: str | None) -> tuple[float, str, np.ndarray]:
        w, wu = _length(self.root.get("width"))
        h, hu = _length(self.root.get("height"))
        vb = [float(x) for x in NUM.findall(self.root.get("viewBox") or "")]
        m = np.eye(3)
        if len(vb) == 4 and vb[2] > 0 and vb[3] > 0:
            m = np.array([[1, 0, -vb[0]], [0, 1, -vb[1]], [0, 0, 1.0]])
        if override and override in ("mm", "cm", "inch", "in", "m", "px", "pt"):
            key = "in" if override == "inch" else override
            return UNIT_MM[key], f"units set by the user: {override}", m
        if w is not None and wu in UNIT_MM and wu != "px" and wu != "":
            width_mm = w * UNIT_MM[wu]
            if len(vb) == 4 and vb[2] > 0:
                return width_mm / vb[2], f"from the SVG size ({w:g} {wu}) and viewBox", m
            return UNIT_MM["px"], f"SVG size in {wu}, no viewBox: user units are px (96 per inch)", m
        if w is not None and wu == "px":
            if len(vb) == 4 and vb[2] > 0:
                return (w * UNIT_MM["px"]) / vb[2], "from the SVG size in px (96 per inch)", m
            return UNIT_MM["px"], "SVG units are px (96 per inch)", m
        self.warnings.append("The SVG does not say its size in real units: 1 drawing unit = 1 mm was assumed. Upload "
                             "it again with the right units if that is wrong.")
        return 1.0, "SVG has no real units; 1 unit = 1 mm assumed", m

    def read(self) -> dict[str, Any]:
        self._walk(self.root, self.root_m, 0)
        f = self.mm_per_unit
        prims = []
        for p in self.prims:
            circ = None if p.circle is None else (p.circle[0] * f, p.circle[1] * f, p.circle[2] * f)
            prims.append(Primitive(p.points * f, p.closed, p.kind, p.layer, circ, p.breaks, p.kinds,
                                   [None if r is None else r * f for r in p.radius]))
        notes = [{**n, "pos": [n["pos"][0] * f, n["pos"][1] * f], "height": n["height"] * f} for n in self.notes]
        return build(prims, fmt="svg", units="mm", scale_known=True, unit_note=self.unit_note, notes=notes,
                     warnings=self.warnings, join_tol=0.02, info={"mm_per_unit": f})

    def _style(self, el: ET.Element) -> dict[str, str]:
        out = {}
        for part in (el.get("style") or "").split(";"):
            if ":" in part:
                k, v = part.split(":", 1)
                out[k.strip().lower()] = v.strip()
        return out

    def _walk(self, el: ET.Element, m: np.ndarray, depth: int) -> None:
        if depth > 40:
            return
        for ch in list(el):
            self.count += 1
            if self.count > MAX_ELEMENTS:
                raise DrawingError("The SVG has too many elements to import.", "Export only the part's view.")
            tag = _local(ch.tag)
            if tag in SKIP:
                continue
            st = self._style(ch)
            if (ch.get("display") or st.get("display")) == "none" or (ch.get("visibility") or
                                                                      st.get("visibility")) == "hidden":
                continue
            cm = m @ parse_transform(ch.get("transform"))
            layer = ch.get("{http://www.inkscape.org/namespaces/inkscape}label") or ch.get("id") or "0"
            if tag in ("g", "svg", "a", "switch"):
                if tag == "svg" and depth > 0:
                    cm = cm @ np.array([[1, 0, _num(ch.get("x"))], [0, 1, _num(ch.get("y"))], [0, 0, 1.0]])
                self._walk(ch, cm, depth + 1)
                continue
            if tag == "use":
                href = ch.get("{http://www.w3.org/1999/xlink}href") or ch.get("href") or ""
                target = self.ids.get(href.lstrip("#"))
                if target is not None and target is not ch:
                    um = cm @ np.array([[1, 0, _num(ch.get("x"))], [0, 1, _num(ch.get("y"))], [0, 0, 1.0]])
                    wrapper = ET.Element("g")
                    wrapper.append(target)
                    self._walk(wrapper, um, depth + 1)
                continue
            if tag == "text":
                text = " ".join("".join(ch.itertext()).split())
                if text:
                    x, y = _num(ch.get("x")), _num(ch.get("y"))
                    p = cm @ np.array([x, y, 1.0])
                    size = _num(ch.get("font-size") or st.get("font-size"), 3.0)
                    self.notes.append({"text": text[:500], "pos": [float(p[0]), float(p[1])],
                                       "height": float(size * math.sqrt(abs(np.linalg.det(cm[:2, :2])))),
                                       "kind": "text", "layer": layer})
                continue
            for p in self._shape(tag, ch):
                p.layer = layer
                pts = p.points @ cm[:2, :2].T + cm[:2, 2]
                circ = None
                if p.circle is not None:
                    a = cm[:2, :2]
                    s1, s2 = math.hypot(a[0, 0], a[1, 0]), math.hypot(a[0, 1], a[1, 1])
                    if abs(s1 - s2) < 1e-9 * max(s1, 1e-12) and abs(a[0, 0] * a[0, 1] + a[1, 0] * a[1, 1]) < 1e-9:
                        c = cm @ np.array([p.circle[0], p.circle[1], 1.0])
                        circ = (float(c[0]), float(c[1]), p.circle[2] * s1)
                self.prims.append(Primitive(pts, p.closed, p.kind, layer, circ, p.breaks, p.kinds, p.radius))

    def _shape(self, tag: str, el: ET.Element) -> list[Primitive]:
        g = lambda k, d=0.0: _num(el.get(k), d)
        tol = self.tol
        if tag == "path":
            return parse_path(el.get("d") or "", tol)
        if tag == "rect":
            x, y, w, h = g("x"), g("y"), g("width"), g("height")
            if w <= 0 or h <= 0:
                return []
            rx, ry = el.get("rx"), el.get("ry")
            rxv = _num(rx) if rx is not None else (_num(ry) if ry is not None else 0.0)
            ryv = _num(ry) if ry is not None else rxv
            rxv, ryv = min(rxv, w / 2), min(ryv, h / 2)
            if rxv <= 0 or ryv <= 0:
                pts = np.array([[x, y], [x + w, y], [x + w, y + h], [x, y + h]], float)
                return [Primitive(pts, True, "poly", breaks=[0, 1, 2, 3], kinds=["line"] * 4, radius=[None] * 4)]
            d = (f"M{x + rxv},{y} H{x + w - rxv} A{rxv},{ryv} 0 0 1 {x + w},{y + ryv} V{y + h - ryv} "
                 f"A{rxv},{ryv} 0 0 1 {x + w - rxv},{y + h} H{x + rxv} A{rxv},{ryv} 0 0 1 {x},{y + h - ryv} "
                 f"V{y + ryv} A{rxv},{ryv} 0 0 1 {x + rxv},{y} Z")
            return parse_path(d, tol)
        if tag == "circle":
            cx, cy, r = g("cx"), g("cy"), g("r")
            if r <= 0:
                return []
            return [Primitive(circle_points(cx, cy, r, tol), True, "circle", circle=(cx, cy, r))]
        if tag == "ellipse":
            cx, cy, rx, ry = g("cx"), g("cy"), g("rx"), g("ry")
            if rx <= 0 or ry <= 0:
                return []
            n = max(32, min(720, int(2 * math.pi * max(rx, ry) / max(tol * 20, 1e-9))))
            t = np.linspace(0, 2 * math.pi, n, endpoint=False)
            pts = np.column_stack([cx + rx * np.cos(t), cy + ry * np.sin(t)])
            circ = (cx, cy, rx) if abs(rx - ry) < 1e-9 * rx else None
            return [Primitive(pts, True, "ellipse", circle=circ)]
        if tag == "line":
            pts = np.array([[g("x1"), g("y1")], [g("x2"), g("y2")]])
            return [Primitive(pts, False, "line")] if np.hypot(*(pts[1] - pts[0])) > 0 else []
        if tag in ("polyline", "polygon"):
            v = [float(x) for x in NUM.findall(el.get("points") or "")]
            pts = np.array(v[: len(v) // 2 * 2], float).reshape(-1, 2)
            if len(pts) < 2:
                return []
            n = len(pts)
            return [Primitive(pts, tag == "polygon", "poly", breaks=list(range(n)), kinds=["line"] * n,
                              radius=[None] * n)]
        return []


def read_svg(data: bytes, *, units: str | None = None) -> dict[str, Any]:
    if len(data) > MAX_BYTES:
        raise DrawingError("The SVG file is larger than 30 MB.", "Export only the part's view and upload again.")
    return SvgReader(data, unit_override=(units or "").lower() or None).read()
