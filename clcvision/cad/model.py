"""CAD model library: strict, numeric-only loading of part drawings (finished-solid meshes).

Why strict: a CAD archive comes from outside the station (an export of the customer's STEP file). It must never be
able to execute code or smuggle in objects, so archives are opened with allow_pickle=False, must contain exactly the
three numeric arrays 'vertices' (N x 3 float, mm), 'faces' (M x 3 int) and 'basis' (3 x 3 float), and the
metadata JSON may only hold plain numbers, text and lists of them. A checksum in the metadata (mesh_sha256) pins the
qualified geometry: a changed mesh file is refused instead of silently moving every taught position.

The archive layout is the one the original station (Neo, cad_part_models/<part>.npz + .json) produced, so its
qualified models load unchanged. Programs reference models by part number only (resources["cad"]["part_numbers"]);
the folder comes from resources["cad"]["library"], else CLCV_CAD_DIR, else <data dir>/cad_models.
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
MAX_VERTICES = 2_000_000
_PART_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


class CadModelError(ValueError):
    """A CAD model is missing, malformed or does not match its qualified checksum."""


@dataclass(frozen=True)
class MountingHole:
    id: str
    center: tuple[float, float, float]
    radius: float


@dataclass(frozen=True)
class CadModel:
    """One finished-solid drawing. Arrays are read-only so cached models cannot be altered by a tool."""
    part_number: str
    hand: str                      # "LH" | "RH" | "" (not handed)
    revision: str
    vertices: np.ndarray           # (N, 3) float64, mm
    faces: np.ndarray              # (M, 3) int32
    holes: tuple[MountingHole, ...]
    mesh_sha256: str
    sites: dict[str, tuple[float, float, float]] = field(default_factory=dict)   # named drawing sites (clip towers)
    edges: np.ndarray | None = None         # (E, 2) int32 unique undirected edges
    edge_faces: np.ndarray | None = None    # (E, 2) int32 adjacent faces, -1 = boundary edge

    @property
    def hole_centers(self) -> np.ndarray:
        return np.array([h.center for h in self.holes], np.float64).reshape(-1, 3)

    @property
    def extent_mm(self) -> float:
        return float(np.linalg.norm(self.vertices.max(axis=0) - self.vertices.min(axis=0)))

    def summary(self) -> dict[str, Any]:
        return {"part_number": self.part_number, "hand": self.hand, "revision": self.revision,
                "vertices": len(self.vertices), "triangles": len(self.faces), "holes": len(self.holes),
                "extent_mm": round(self.extent_mm, 1), "mesh_sha256": self.mesh_sha256}


def _number(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise CadModelError(f"{what} must be a finite number, got {value!r}")
    return float(value)


def _point3(value: Any, what: str) -> tuple[float, float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise CadModelError(f"{what} must be three numbers")
    return (_number(value[0], what), _number(value[1], what), _number(value[2], what))


def read_mesh(path: Path) -> tuple[np.ndarray, np.ndarray, str]:
    """(vertices, faces, sha256) of a numeric CAD archive; anything else raises CadModelError."""
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise CadModelError(f"CAD archive {path.name} not found") from exc
    if size > MAX_ARCHIVE_BYTES:
        raise CadModelError(f"CAD archive {path.name} is {size} bytes (limit {MAX_ARCHIVE_BYTES})")
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    try:
        with np.load(io.BytesIO(raw), allow_pickle=False) as data:
            if set(data.files) != {"vertices", "faces", "basis"}:
                raise CadModelError(f"{path.name} must contain exactly vertices, faces and basis "
                                    f"(has {sorted(data.files)})")
            vertices, faces, basis = data["vertices"], data["faces"], data["basis"]
    except CadModelError:
        raise
    except (ValueError, OSError, KeyError, EOFError) as exc:   # not an npz, object arrays (pickle refused), truncated
        raise CadModelError(f"{path.name} is not a numeric CAD archive: {exc}") from exc
    if (vertices.ndim != 2 or vertices.shape[1] != 3 or not 4 <= len(vertices) <= MAX_VERTICES
            or not np.issubdtype(vertices.dtype, np.floating) or not np.isfinite(vertices).all()
            or float(np.abs(vertices).max()) > 1e6):
        raise CadModelError(f"{path.name}: vertices must be N x 3 finite floats (mm)")
    if (faces.ndim != 2 or faces.shape[1] != 3 or len(faces) == 0 or not np.issubdtype(faces.dtype, np.integer)
            or int(faces.min()) < 0 or int(faces.max()) >= len(vertices)):
        raise CadModelError(f"{path.name}: faces must be M x 3 vertex indices")
    if basis.shape != (3, 3) or not np.issubdtype(basis.dtype, np.floating) or not np.isfinite(basis).all():
        raise CadModelError(f"{path.name}: basis must be a finite 3 x 3 matrix")
    return np.ascontiguousarray(vertices, np.float64), np.ascontiguousarray(faces, np.int32), digest


def edge_topology(faces: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Unique undirected edges and their (up to two) adjacent faces; -1 marks a boundary edge.

    Precomputed once per model so a silhouette (edges between a front- and a back-facing triangle) is a vectorised
    test per view instead of a per-triangle raster loop (94 k triangles: ~130 ms with fillConvexPoly).
    """
    m = len(faces)
    directed = np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]])
    owner = np.tile(np.arange(m, dtype=np.int32), 3)
    lo = np.minimum(directed[:, 0], directed[:, 1]).astype(np.int64)
    hi = np.maximum(directed[:, 0], directed[:, 1]).astype(np.int64)
    key = lo * (int(faces.max()) + 1) + hi
    order = np.argsort(key, kind="stable")
    key_sorted = key[order]
    starts = np.flatnonzero(np.r_[True, key_sorted[1:] != key_sorted[:-1]])
    counts = np.diff(np.r_[starts, len(key_sorted)])
    first = order[starts]
    edges = np.stack([lo[first], hi[first]], axis=1).astype(np.int32)
    adj = np.full((len(starts), 2), -1, np.int32)
    adj[:, 0] = owner[first]
    has_two = counts >= 2
    adj[has_two, 1] = owner[order[starts[has_two] + 1]]
    return edges, adj


def load_model(npz_path: Path, json_path: Path | None = None, sites: dict[str, Any] | None = None) -> CadModel:
    """Load and validate one model (archive + metadata JSON)."""
    npz_path = Path(npz_path)
    json_path = Path(json_path) if json_path is not None else npz_path.with_suffix(".json")
    try:
        meta = json.loads(json_path.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        raise CadModelError(f"CAD metadata {json_path.name} not found") from exc
    except ValueError as exc:
        raise CadModelError(f"CAD metadata {json_path.name} is not valid JSON: {exc}") from exc
    if not isinstance(meta, dict):
        raise CadModelError(f"CAD metadata {json_path.name} must be a JSON object")
    part = str(meta.get("part_number") or npz_path.stem)
    if not _PART_RE.match(part):
        raise CadModelError(f"part number {part!r} is not a plain identifier")
    hand = str(meta.get("hand") or "").upper()
    if hand not in ("LH", "RH", ""):
        raise CadModelError(f"{part}: hand must be LH, RH or empty, got {hand!r}")
    vertices, faces, digest = read_mesh(npz_path)
    expected = meta.get("mesh_sha256")
    if expected and str(expected).lower() != digest:
        raise CadModelError(f"{part}: the mesh checksum changed (expected {str(expected)[:12]}..., file "
                            f"{digest[:12]}...); restore the qualified geometry or re-qualify the model")
    holes = []
    for i, h in enumerate(meta.get("mounting_holes") or []):
        if not isinstance(h, dict):
            raise CadModelError(f"{part}: mounting hole #{i + 1} must be an object")
        holes.append(MountingHole(str(h.get("id") or f"hole_{i + 1}"), _point3(h.get("center"), f"{part} hole center"),
                                  _number(h.get("radius", 0.0), f"{part} hole radius")))
    named: dict[str, tuple[float, float, float]] = {}
    for name, point in (sites or {}).items():
        named[str(name)] = _point3(point, f"{part} site {name}")
    edges, adj = edge_topology(faces)
    for arr in (vertices, faces, edges, adj):
        arr.setflags(write=False)
    return CadModel(part, hand, str(meta.get("revision") or ""), vertices, faces, tuple(holes), digest, named,
                    edges, adj)


def default_library_dir() -> Path:
    env = os.environ.get("CLCV_CAD_DIR")
    if env:
        return Path(env)
    from ..config import DEFAULT_DATA_DIR
    return Path(os.environ.get("CLCV_DATA", DEFAULT_DATA_DIR)) / "cad_models"


class CadLibrary:
    """Folder of <part>.npz + <part>.json (+ optional cad_feature_sites.json). Models are cached per process by
    (path, size, mtime): loading and validating a 1.5 MB mesh with its edge topology costs ~150 ms, once."""

    _cache: dict[tuple[str, int, int], CadModel] = {}
    _lock = threading.Lock()

    def __init__(self, folder: Path | str | None = None) -> None:
        self.folder = Path(folder) if folder else default_library_dir()

    def part_numbers(self) -> list[str]:
        if not self.folder.is_dir():
            return []
        return sorted(p.stem for p in self.folder.glob("*.npz") if p.with_suffix(".json").is_file())

    def _sites(self, part: str) -> dict[str, Any]:
        for candidate in (self.folder / "cad_feature_sites.json", self.folder.parent / "cad_feature_sites.json"):
            if candidate.is_file():
                try:
                    data = json.loads(candidate.read_text(encoding="utf-8-sig"))
                except (OSError, ValueError):
                    return {}
                entry = ((data.get("parts") or {}).get(part) or {}) if isinstance(data, dict) else {}
                return dict(entry.get("clips") or {}) if isinstance(entry, dict) else {}
        return {}

    def get(self, part_number: str) -> CadModel:
        if not _PART_RE.match(str(part_number)):
            raise CadModelError(f"part number {part_number!r} is not a plain identifier")
        npz = self.folder / f"{part_number}.npz"
        try:
            st = npz.stat()
        except OSError as exc:
            raise CadModelError(f"no CAD model for part {part_number} in {self.folder}") from exc
        key = (str(npz.resolve()), int(st.st_size), int(st.st_mtime_ns))
        with self._lock:
            hit = self._cache.get(key)
        if hit is not None:
            return hit
        model = load_model(npz, npz.with_suffix(".json"), self._sites(part_number))
        with self._lock:
            self._cache[key] = model
        return model


_MIRROR: dict[tuple[Any, ...], int | None] = {}
_MIRROR_LOCK = threading.Lock()


def mirror_axis(a: CadModel, b: CadModel, tolerance_mm: float = 0.5) -> int | None:
    """Model axis k such that b == a with coordinate k negated (an LH/RH pair drawn as mirror images), else None.

    Used to place the other hand in the same presentation as the taught one: its silhouette is then the mirror
    image of the taught silhouette, which is exactly how a left-hand part looks next to a right-hand part.
    The answer depends only on the two meshes: it is kept per mesh pair (lane SPEED3; ~0.2 s per call before).
    """
    key = (a.mesh_sha256, len(a.vertices), b.mesh_sha256, len(b.vertices), float(tolerance_mm))
    with _MIRROR_LOCK:
        if key in _MIRROR:
            return _MIRROR[key]
    axis = _mirror_axis(a, b, tolerance_mm)
    with _MIRROR_LOCK:
        if len(_MIRROR) > 256:
            _MIRROR.clear()
        _MIRROR[key] = axis
    return axis


def _mirror_axis(a: CadModel, b: CadModel, tolerance_mm: float) -> int | None:
    from scipy.spatial import cKDTree
    sample = a.vertices[:: max(1, len(a.vertices) // 3000)]
    tree = cKDTree(b.vertices)
    for axis in range(3):
        probe = sample.copy()
        probe[:, axis] *= -1.0
        dist, _ = tree.query(probe)
        if float(np.median(dist)) <= tolerance_mm and float(np.percentile(dist, 95)) <= 5 * tolerance_mm:
            return axis
    return None
