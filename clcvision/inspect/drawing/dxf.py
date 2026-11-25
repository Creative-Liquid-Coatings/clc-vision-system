"""ASCII DXF import (2026-11-25, lane DRAW).

Reads LINE, ARC, CIRCLE, LWPOLYLINE (with bulges), POLYLINE/VERTEX, SPLINE (NURBS, sampled), ELLIPSE, INSERT (blocks
flattened, nested, arrays), TEXT/MTEXT/ATTRIB notes, DIMENSION texts and the header's $INSUNITS. Geometry on frozen or
switched-off layers, on DEFPOINTS and dimension blocks is ignored; dashed / hidden / centre lines are kept as open paths
only (they never form a part outline). Binary DXF is refused with a plain instruction.
"""
from __future__ import annotations

import math
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from .geometry import Primitive, arc_points, bulge_points, circle_points
from .model import DrawingError, build

MAX_BYTES = 40 * 1024 * 1024
MAX_ENTITIES = 400_000
MAX_POINTS = 4_000_000
MAX_DEPTH = 8
MAX_INSTANCES = 20_000
INSUNITS_MM = {1: 25.4, 2: 304.8, 3: 1_609_344.0, 4: 1.0, 5: 10.0, 6: 1000.0, 7: 1_000_000.0, 8: 25.4e-6,
               9: 0.0254, 10: 914.4, 11: 1e-7, 12: 1e-6, 13: 1e-3, 14: 100.0}
INSUNITS_NAME = {0: "unitless", 1: "inches", 2: "feet", 3: "miles", 4: "millimetres", 5: "centimetres", 6: "metres",
                 7: "kilometres", 8: "microinches", 9: "mils", 10: "yards", 11: "angstroms", 12: "nanometres",
                 13: "microns", 14: "decimetres"}
UNIT_OVERRIDE = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "inch": 25.4, "in": 25.4, "ft": 304.8}
HIDDEN_LT = re.compile(r"hidden|dash|center|centre|phantom|dot|divide|border", re.IGNORECASE)
DIM_LAYER = re.compile(r"(^|[^a-z])(dim|dims|dimension|dimensions|defpoints)([^a-z]|$)", re.IGNORECASE)


@dataclass
class Entity:
    type: str
    tags: list[tuple[int, str]]
    children: list[Entity] = field(default_factory=list)   # VERTEX of POLYLINE, ATTRIB of INSERT

    def get(self, code: int, default: Any = None) -> Any:
        for c, v in self.tags:
            if c == code:
                return v
        return default

    def f(self, code: int, default: float = 0.0) -> float:
        v = self.get(code)
        if v is None:
            return default
        try:
            return float(v)
        except ValueError:
            return default

    def i(self, code: int, default: int = 0) -> int:
        try:
            return int(float(self.get(code, default)))
        except (TypeError, ValueError):
            return default

    def all(self, code: int) -> list[str]:
        return [v for c, v in self.tags if c == code]


def _decode(data: bytes) -> str:
    if data.startswith(b"AutoCAD Binary DXF"):
        raise DrawingError("This is a binary DXF file.", "Save the drawing as ASCII DXF (in the CAD program: Save As, "
                           "DXF, ASCII / text format) and upload again.")
    for enc in ("utf-8", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def _pairs(text: str) -> Iterator[tuple[int, str]]:
    lines = text.splitlines()
    n = len(lines) - (len(lines) % 2)
    for k in range(0, n, 2):
        raw = lines[k].strip()
        try:
            code = int(raw)
        except ValueError as exc:
            raise DrawingError(f"This file is not a readable DXF drawing (line {k + 1} is not DXF: {raw[:20]!r}).") from exc
        yield code, lines[k + 1].strip() if code not in (1, 3) else lines[k + 1].rstrip("\r\n")


def _sections(pairs: list[tuple[int, str]]) -> dict[str, list[tuple[int, str]]]:
    out: dict[str, list[tuple[int, str]]] = {}
    i, n = 0, len(pairs)
    while i < n:
        if pairs[i] == (0, "SECTION") and i + 1 < n and pairs[i + 1][0] == 2:
            name = pairs[i + 1][1].upper()
            j = i + 2
            while j < n and pairs[j] != (0, "ENDSEC"):
                j += 1
            out[name] = pairs[i + 2:j]
            i = j + 1
        else:
            i += 1
    return out


def _entities(tags: list[tuple[int, str]]) -> list[Entity]:
    """Split tags at code 0; attach VERTEX/ATTRIB to their POLYLINE/INSERT."""
    flat: list[Entity] = []
    cur: Entity | None = None
    for c, v in tags:
        if c == 0:
            cur = Entity(v.upper(), [])
            flat.append(cur)
            if len(flat) > MAX_ENTITIES:
                raise DrawingError(f"The drawing has more than {MAX_ENTITIES} entities.",
                                   "Export only the part's view (not the whole sheet or 3D model) and upload again.")
        elif cur is not None:
            cur.tags.append((c, v))
    out: list[Entity] = []
    owner: Entity | None = None
    for e in flat:
        if e.type in ("VERTEX", "ATTRIB") and owner is not None:
            owner.children.append(e)
            continue
        if e.type == "SEQEND":
            owner = None
            continue
        owner = e if (e.type == "POLYLINE" or (e.type == "INSERT" and e.i(66) == 1)) else None
        out.append(e)
    return out


def _clean_mtext(s: str) -> str:
    s = s.replace("\\P", "\n").replace("\\~", " ")
    s = re.sub(r"\\[ACcFfHhLlOoQqTtWwKk][^;\\{}]*;?", "", s)
    s = re.sub(r"\\S([^;]*)\^([^;]*);", r"\1/\2", s)
    s = s.replace("{", "").replace("}", "").replace("\\\\", "\\")
    return _special(s).strip()


def _special(s: str) -> str:
    return (s.replace("%%c", "\u00d8").replace("%%C", "\u00d8").replace("%%d", "\u00b0").replace("%%D", "\u00b0")
            .replace("%%p", "\u00b1").replace("%%P", "\u00b1").replace("%%u", "").replace("%%U", "")
            .replace("%%o", "").replace("%%O", ""))


@dataclass
class _Ctx:
    blocks: dict[str, tuple[tuple[float, float], list[Entity]]]
    hidden_layers: set[str]
    off_layers: set[str]
    tol: float
    prims: list[Primitive] = field(default_factory=list)
    hidden: list[Primitive] = field(default_factory=list)
    notes: list[dict[str, Any]] = field(default_factory=list)
    dims: list[dict[str, Any]] = field(default_factory=list)
    skipped: dict[str, int] = field(default_factory=dict)
    points: int = 0
    instances: int = 0


def _ocs_flip(e: Entity) -> bool:
    return e.f(230, 1.0) < 0


def _apply(m: np.ndarray, pts: np.ndarray) -> np.ndarray:
    return pts @ m[:2, :2].T + m[:2, 2]


def _similar(m: np.ndarray) -> float | None:
    """Uniform scale of the 2 x 2 part when it is a similarity (rotation/mirror + uniform scale), else None."""
    a = m[:2, :2]
    s1 = math.hypot(a[0, 0], a[1, 0])
    s2 = math.hypot(a[0, 1], a[1, 1])
    if s1 <= 0 or abs(s1 - s2) > 1e-6 * s1 or abs(a[0, 0] * a[0, 1] + a[1, 0] * a[1, 1]) > 1e-6 * s1 * s1:
        return None
    return s1


def _nurbs(degree: int, knots: np.ndarray, ctrl: np.ndarray, weights: np.ndarray, samples: int) -> np.ndarray:
    n = len(ctrl)
    p = degree
    t0, t1 = knots[p], knots[n]
    if t1 <= t0:
        return ctrl.copy()
    t = np.linspace(t0, t1, samples)
    t[-1] = t1 - (t1 - t0) * 1e-9
    # degree-0 basis
    m = len(knots) - 1
    basis = np.zeros((samples, m))
    for i in range(m):
        if knots[i + 1] > knots[i]:
            basis[:, i] = (t >= knots[i]) & (t < knots[i + 1])
    for d in range(1, p + 1):
        nb = np.zeros((samples, m - d))
        for i in range(m - d):
            den1 = knots[i + d] - knots[i]
            den2 = knots[i + d + 1] - knots[i + 1]
            a = (t - knots[i]) / den1 * basis[:, i] if den1 > 0 else 0.0
            b = (knots[i + d + 1] - t) / den2 * basis[:, i + 1] if den2 > 0 else 0.0
            nb[:, i] = a + b
        basis = nb
    basis = basis[:, :n] * weights[None, :]
    den = basis.sum(axis=1)
    den[den == 0] = 1.0
    return (basis @ ctrl) / den[:, None]


class DxfReader:
    def __init__(self, text: str, *, unit_override: str | None = None) -> None:
        self.pairs = list(_pairs(text))
        if not self.pairs:
            raise DrawingError("The file is empty.")
        self.sections = _sections(self.pairs)
        if "ENTITIES" not in self.sections:
            raise DrawingError("Not a DXF drawing (no ENTITIES section).",
                               "Export the drawing as DXF (ASCII) and upload again.")
        self.header = self._header()
        self.warnings: list[str] = []
        ins = self.header.get("$INSUNITS")
        try:
            ins_code = int(float(ins)) if ins is not None else 0
        except ValueError:
            ins_code = 0
        if unit_override and unit_override in UNIT_OVERRIDE:
            self.mm = UNIT_OVERRIDE[unit_override]
            self.unit_note = f"units set by the user: {unit_override}"
        elif ins_code in INSUNITS_MM:
            self.mm = INSUNITS_MM[ins_code]
            self.unit_note = f"drawing units: {INSUNITS_NAME[ins_code]} ($INSUNITS {ins_code})"
        else:
            self.mm = 1.0
            self.unit_note = "the drawing does not say its units; millimetres assumed"
            self.warnings.append("The drawing does not say its units: millimetres were assumed. If it is in inches, "
                                 "upload it again with units set to inch.")
        self.ins_code = ins_code
        self.layers, self.hidden_layers, self.off_layers = self._layers()
        self.blocks = self._blocks()

    def _header(self) -> dict[str, str]:
        out: dict[str, str] = {}
        tags = self.sections.get("HEADER", [])
        for k, (c, v) in enumerate(tags):
            if c == 9 and k + 1 < len(tags):
                out[v.upper()] = tags[k + 1][1]
        return out

    def _layers(self) -> tuple[dict[str, dict[str, Any]], set[str], set[str]]:
        layers: dict[str, dict[str, Any]] = {}
        hidden: set[str] = set()
        off: set[str] = set()
        ents = _entities(self.sections.get("TABLES", []))
        for e in ents:
            if e.type != "LAYER":
                continue
            name = (e.get(2) or "").upper()
            if not name:
                continue
            lt = e.get(6) or ""
            flags = e.i(70)
            color = e.i(62, 7)
            layers[name] = {"linetype": lt, "flags": flags, "color": color}
            if HIDDEN_LT.search(lt):
                hidden.add(name)
            if flags & 1 or color < 0:
                off.add(name)
        return layers, hidden, off

    def _blocks(self) -> dict[str, tuple[tuple[float, float], list[Entity]]]:
        out: dict[str, tuple[tuple[float, float], list[Entity]]] = {}
        ents = _entities(self.sections.get("BLOCKS", []))
        cur: str | None = None
        base = (0.0, 0.0)
        body: list[Entity] = []
        for e in ents:
            if e.type == "BLOCK":
                cur = e.get(2) or e.get(3) or ""
                base = (e.f(10), e.f(20))
                body = []
            elif e.type == "ENDBLK":
                if cur is not None:
                    out[cur.upper()] = (base, body)
                cur = None
            elif cur is not None:
                body.append(e)
        return out

    # ------------------------------------------------------------------ entities
    def read(self) -> dict[str, Any]:
        tol = 0.01 / self.mm                          # 0.01 mm chord error, in drawing units
        ctx = _Ctx(self.blocks, self.hidden_layers, self.off_layers, tol)
        ents = _entities(self.sections["ENTITIES"])
        self._walk(ents, np.eye(3), ctx, 0, "0")
        f = self.mm
        flip = np.array([f, -f])

        def to_view(p: Primitive) -> Primitive:
            circ = None
            if p.circle is not None:
                circ = (p.circle[0] * f, -p.circle[1] * f, p.circle[2] * f)
            return Primitive(p.points * flip, p.closed, p.kind, p.layer, circ, p.breaks, p.kinds,
                             [None if r is None else r * f for r in p.radius])

        prims = [to_view(p) for p in ctx.prims]
        notes = [{**n, "pos": [n["pos"][0] * f, -n["pos"][1] * f], "height": n["height"] * f} for n in ctx.notes]
        dims = []
        for d in ctx.dims:
            val = d["value"]
            if val is not None and d["kind"] in ("linear", "aligned", "diameter", "radius", "ordinate"):
                val = val * f
            dims.append({**d, "value": None if val is None else round(val, 4),
                         "pos": None if d["pos"] is None else [d["pos"][0] * f, -d["pos"][1] * f]})
        warnings = list(self.warnings)
        if ctx.skipped:
            warnings.append("Ignored: " + ", ".join(f"{n} {k}" for k, n in sorted(ctx.skipped.items())) + ".")
        model = build(prims, fmt="dxf", units="mm", scale_known=True, unit_note=self.unit_note, notes=notes,
                      dimensions=dims, warnings=warnings, join_tol=max(1e-4, 0.02),
                      info={"insunits": self.ins_code, "acadver": self.header.get("$ACADVER", ""),
                            "hidden_paths": len(ctx.hidden), "layers": sorted(self.layers)[:200]})
        for hp in ctx.hidden[:500]:
            model["paths"].append({"layer": hp.layer, "points": np.round(hp.points * flip, 4).tolist(),
                                   "hidden": True})
        return model

    def _skip(self, ctx: _Ctx, what: str) -> None:
        ctx.skipped[what] = ctx.skipped.get(what, 0) + 1

    def _add(self, ctx: _Ctx, m: np.ndarray, prim: Primitive, hidden: bool) -> None:
        pts = _apply(m, prim.points)
        ctx.points += len(pts)
        if ctx.points > MAX_POINTS:
            raise DrawingError("The drawing is too detailed to import (more than 4 million points).",
                               "Export only the part's view and upload again.")
        circ = None
        if prim.circle is not None:
            s = _similar(m)
            if s is not None:
                c = _apply(m, np.array([[prim.circle[0], prim.circle[1]]]))[0]
                circ = (float(c[0]), float(c[1]), prim.circle[2] * s)
        s = _similar(m)
        rad = [None if (r is None or s is None) else r * s for r in prim.radius]
        out = Primitive(pts, prim.closed, prim.kind, prim.layer, circ, prim.breaks, prim.kinds, rad)
        (ctx.hidden if hidden else ctx.prims).append(out)

    def _walk(self, ents: list[Entity], m: np.ndarray, ctx: _Ctx, depth: int, parent_layer: str) -> None:
        for e in ents:
            layer = (e.get(8) or "0")
            if layer == "0" and depth > 0:
                layer = parent_layer
            lu = layer.upper()
            if lu in ctx.off_layers:
                self._skip(ctx, "entities on hidden or frozen layers")
                continue
            lt = e.get(6) or ""
            hidden = bool(HIDDEN_LT.search(lt)) or (lu in ctx.hidden_layers and not lt.upper() == "CONTINUOUS")
            t = e.type
            try:
                if t in ("TEXT", "MTEXT", "ATTRIB"):
                    self._text(e, m, ctx)
                    continue
                if t == "DIMENSION":
                    self._dimension(e, m, ctx)
                    continue
                if t == "INSERT":
                    self._insert(e, m, ctx, depth, layer)
                    continue
                if DIM_LAYER.search(layer) or lu == "DEFPOINTS":
                    self._skip(ctx, "entities on dimension layers")
                    continue
                prims = self._geometry(e, ctx.tol)
            except (ValueError, IndexError, ZeroDivisionError, np.linalg.LinAlgError):
                self._skip(ctx, f"unreadable {t}")
                continue
            if prims is None:
                if t not in ("POINT", "SEQEND", "VIEWPORT", "ATTDEF", "ENDBLK", "BLOCK"):
                    self._skip(ctx, t)
                continue
            for p in prims:
                p.layer = layer
                self._add(ctx, m, p, hidden)

    def _text(self, e: Entity, m: np.ndarray, ctx: _Ctx) -> None:
        if e.type == "MTEXT":
            raw = "".join(e.all(3)) + (e.get(1) or "")
            text = _clean_mtext(raw)
        else:
            text = _special(e.get(1) or "")
        if not text.strip():
            return
        p = _apply(m, np.array([[e.f(10), e.f(20)]]))[0]
        s = _similar(m) or 1.0
        ctx.notes.append({"text": text[:500], "pos": [float(p[0]), float(p[1])], "height": e.f(40, 2.5) * s,
                          "kind": e.type.lower(), "layer": e.get(8) or "0"})

    def _dimension(self, e: Entity, m: np.ndarray, ctx: _Ctx) -> None:
        kinds = {0: "linear", 1: "aligned", 2: "angular", 3: "diameter", 4: "radius", 5: "angular", 6: "ordinate"}
        kind = kinds.get(e.i(70) & 7, "linear")
        raw = e.get(42)
        value = None
        try:
            value = float(raw) if raw is not None else None
        except ValueError:
            value = None
        s = _similar(m) or 1.0
        if value is not None and kind not in ("angular",):
            value *= s
        text = _clean_mtext(e.get(1) or "")
        shown = f"{value * (self.mm if kind != 'angular' else 1):.2f}" if value is not None else ""
        if not text or text == "<>":
            text = ("\u00d8" if kind == "diameter" else "R" if kind == "radius" else "") + shown
        elif "<>" in text:
            text = text.replace("<>", shown)
        pos = None
        if e.get(11) is not None:
            p = _apply(m, np.array([[e.f(11), e.f(21)]]))[0]
            pos = [float(p[0]), float(p[1])]
        ctx.dims.append({"text": text[:200], "value": value, "kind": kind, "pos": pos})

    def _insert(self, e: Entity, m: np.ndarray, ctx: _Ctx, depth: int, layer: str) -> None:
        for a in e.children:
            if a.type == "ATTRIB":
                self._text(a, m, ctx)
        name = (e.get(2) or "").upper()
        if name.startswith("*D") or name.startswith("*X"):
            return
        blk = ctx.blocks.get(name)
        if blk is None:
            self._skip(ctx, "inserts of missing blocks")
            return
        if depth >= MAX_DEPTH:
            self._skip(ctx, "blocks nested too deep")
            return
        (bx, by), body = blk
        sx, sy = e.f(41, 1.0), e.f(42, 1.0)
        rot = math.radians(e.f(50, 0.0))
        cols, rows = max(1, e.i(70, 1)), max(1, e.i(71, 1))
        dx, dy = e.f(44, 0.0), e.f(45, 0.0)
        ix, iy = e.f(10), e.f(20)
        flip = _ocs_flip(e)
        for r in range(rows):
            for c in range(cols):
                ctx.instances += 1
                if ctx.instances > MAX_INSTANCES:
                    raise DrawingError("The drawing repeats blocks too many times to import.",
                                       "Explode the arrays in the CAD program or export only the part's view.")
                cr, sr = math.cos(rot), math.sin(rot)
                ox, oy = c * dx, r * dy
                ox, oy = ox * cr - oy * sr, ox * sr + oy * cr
                t = np.array([[1, 0, ix + ox], [0, 1, iy + oy], [0, 0, 1.0]])
                rm = np.array([[cr, -sr, 0], [sr, cr, 0], [0, 0, 1.0]])
                sm = np.array([[sx, 0, 0], [0, sy, 0], [0, 0, 1.0]])
                bm = np.array([[1, 0, -bx], [0, 1, -by], [0, 0, 1.0]])
                local = t @ rm @ sm @ bm
                if flip:
                    local = np.diag([-1.0, 1.0, 1.0]) @ local
                self._walk(body, m @ local, ctx, depth + 1, layer)

    def _geometry(self, e: Entity, tol: float) -> list[Primitive] | None:
        t = e.type
        flip = _ocs_flip(e)

        def ocs(p: np.ndarray) -> np.ndarray:
            if flip:
                p = p.copy()
                p[:, 0] = -p[:, 0]
            return p

        if t == "LINE":
            p = np.array([[e.f(10), e.f(20)], [e.f(11), e.f(21)]])
            if np.hypot(*(p[1] - p[0])) == 0:
                return []
            return [Primitive(p, False, "line")]
        if t == "CIRCLE":
            cx, cy, r = e.f(10), e.f(20), e.f(40)
            if r <= 0:
                return []
            if flip:
                cx = -cx
            return [Primitive(circle_points(cx, cy, r, tol), True, "circle", circle=(cx, cy, r))]
        if t == "ARC":
            cx, cy, r = e.f(10), e.f(20), e.f(40)
            if r <= 0:
                return []
            pts = arc_points(cx, cy, r, math.radians(e.f(50)), math.radians(e.f(51)), tol)
            return [Primitive(ocs(pts), False, "arc", radius=[r])]
        if t == "LWPOLYLINE":
            verts: list[list[float]] = []
            for c, v in e.tags:
                if c == 10:
                    verts.append([float(v), 0.0, 0.0])
                elif c == 20 and verts:
                    verts[-1][1] = float(v)
                elif c == 42 and verts:
                    verts[-1][2] = float(v)
            return self._poly(verts, bool(e.i(70) & 1), tol, ocs)
        if t == "POLYLINE":
            flags = e.i(70)
            if flags & (16 | 64):
                return None
            verts = [[v.f(10), v.f(20), v.f(42)] for v in e.children if v.type == "VERTEX" and not (v.i(70) & 16)]
            return self._poly(verts, bool(flags & 1), tol, ocs if not flags & 8 else (lambda p: p))
        if t == "SPLINE":
            return self._spline(e, tol)
        if t == "ELLIPSE":
            cx, cy = e.f(10), e.f(20)
            ax, ay = e.f(11), e.f(21)
            ratio = e.f(40, 1.0)
            t0, t1 = e.f(41, 0.0), e.f(42, 2 * math.pi)
            sgn = -1.0 if e.f(230, 1.0) < 0 else 1.0
            bx, by = -ay * ratio * sgn, ax * ratio * sgn
            while t1 <= t0:
                t1 += 2 * math.pi
            full = abs((t1 - t0) - 2 * math.pi) < 1e-6
            a = math.hypot(ax, ay)
            n = max(24, min(720, int(math.ceil((t1 - t0) / (2 * math.acos(max(0.0, 1 - tol / max(a, 1e-9))) + 1e-9)))))
            tt = np.linspace(t0, t1, n, endpoint=not full)
            pts = np.column_stack([cx + ax * np.cos(tt) + bx * np.sin(tt), cy + ay * np.cos(tt) + by * np.sin(tt)])
            circ = (cx, cy, a) if full and abs(ratio - 1) < 1e-9 else None
            return [Primitive(pts, full, "ellipse", circle=circ)]
        if t in ("HATCH", "SOLID", "3DFACE", "MESH", "IMAGE", "WIPEOUT", "LEADER", "MLEADER", "TOLERANCE",
                 "REGION", "3DSOLID", "BODY", "RAY", "XLINE", "OLE2FRAME", "ACAD_TABLE", "MLINE"):
            return None
        return None

    def _poly(self, verts: list[list[float]], closed: bool, tol: float, ocs: Any) -> list[Primitive]:
        if len(verts) < 2:
            return []
        pts: list[np.ndarray] = []
        breaks: list[int] = []
        kinds: list[str] = []
        radii: list[float | None] = []
        n = len(verts)
        count = 0
        last = n if closed else n - 1
        for k in range(last):
            a, b = verts[k], verts[(k + 1) % n]
            p1, p2 = np.array(a[:2]), np.array(b[:2])
            if np.hypot(*(p2 - p1)) == 0:
                continue
            piece = bulge_points(p1, p2, a[2], tol)
            breaks.append(count)
            if abs(a[2]) > 1e-9:
                theta = 4 * math.atan(a[2])
                kinds.append("arc")
                radii.append(float(np.hypot(*(p2 - p1)) / (2 * math.sin(abs(theta) / 2))))
            else:
                kinds.append("line")
                radii.append(None)
            pts.append(piece[:-1])
            count += len(piece) - 1
        if not pts:
            return []
        if closed:
            arr = np.vstack(pts)
        else:
            arr = np.vstack(pts + [np.array([verts[-1][:2]], float)])
        return [Primitive(ocs(arr), closed, "poly", breaks=breaks, kinds=kinds, radius=radii)]

    def _spline(self, e: Entity, tol: float) -> list[Primitive]:
        degree = max(1, e.i(71, 3))
        flags = e.i(70)
        knots = np.array([float(v) for v in e.all(40)])
        weights = np.array([float(v) for v in e.all(41)])
        cx = [float(v) for v in e.all(10)]
        cy = [float(v) for v in e.all(20)]
        ctrl = np.column_stack([cx, cy[:len(cx)]]) if cx and len(cy) >= len(cx) else np.zeros((0, 2))
        fx = [float(v) for v in e.all(11)]
        fy = [float(v) for v in e.all(21)]
        closed = bool(flags & 1)
        if len(ctrl) >= degree + 1 and len(knots) == len(ctrl) + degree + 1:
            if len(weights) != len(ctrl):
                weights = np.ones(len(ctrl))
            span = float(np.hypot(*np.diff(ctrl, axis=0).T).sum())
            samples = int(min(4000, max(16 * len(ctrl), span / max(tol * 20, 1e-9))))
            samples = max(samples, 32)
            pts = _nurbs(degree, knots, ctrl, weights, samples)
            if closed and np.hypot(*(pts[0] - pts[-1])) < tol * 10:
                pts = pts[:-1]
            return [Primitive(pts, closed, "spline")]
        if len(fx) >= 2 and len(fy) >= len(fx):
            pts = np.column_stack([fx, fy[:len(fx)]])
            return [Primitive(pts, closed, "spline")]
        return []


def read_dxf(data: bytes, *, units: str | None = None) -> dict[str, Any]:
    """Parse ASCII DXF bytes into the drawing model (see model.py)."""
    if len(data) > MAX_BYTES:
        raise DrawingError("The DXF file is larger than 40 MB.", "Export only the part's view and upload again.")
    text = _decode(data)
    return DxfReader(text, unit_override=(units or "").lower() or None).read()
