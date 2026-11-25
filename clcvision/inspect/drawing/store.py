"""Imported drawings on disk (2026-11-25, lane DRAW): <data_dir>/drawings/<id>/

    original.<dxf|svg|png|jpg|...>   the uploaded file, unchanged
    drawing.json                    the parsed model (model.py)
    preview.svg                     what the drawing looks like (reverse.drawing_svg)
    meta.json                       id, title, filename, format, units, bytes, created, user, summary, warnings

Ids sort by creation time: d20261125-110501-1a2b3c.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ...cad.model import CadModelError
from .cad3d import cad_drawing_model, load_cad, step_document_model
from .dxf import read_dxf
from .model import DrawingError
from .picture import read_picture
from .reverse import drawing_svg
from .svg import read_svg

ID_RE = re.compile(r"^d\d{8}-\d{6}-[0-9a-f]{6}$")
PICTURE_EXT = {"png", "jpg", "jpeg", "bmp", "tif", "tiff"}
STEP_EXT = {"stp", "step"}
ALL_EXT = {"dxf", "svg"} | PICTURE_EXT | STEP_EXT
MAX_UPLOAD = 60 * 1024 * 1024


class DrawingNotFound(KeyError):
    pass


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _write_json(path: Path, obj: Any) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def detect_format(filename: str, data: bytes) -> str:
    ext = (filename.rsplit(".", 1)[-1] if "." in filename else "").lower()
    head = data[:2048]
    if ext in STEP_EXT or head.startswith(b"ISO-10303-21"):
        return "step"
    if ext == "npz" or head.startswith(b"PK\x03\x04") and ext not in ("svg", "dxf"):
        raise DrawingError("A 3D CAD archive (.npz) needs its metadata file.",
                           "Upload the part's .npz together with its .json (and cad_feature_sites.json if there is "
                           "one) in one go.")
    if ext == "pdf" or head.startswith(b"%PDF"):
        raise DrawingError("PDF drawings cannot be read on this station (no PDF reader is installed).",
                           "Export the drawing from the CAD program as DXF (best), SVG or PNG and upload that file.")
    if ext in ("dwg",) or head.startswith(b"AC10"):
        raise DrawingError("DWG files cannot be read; DXF can.",
                           "In the CAD program use Save As / Export, DXF (ASCII), and upload that file.")
    if ext == "dxf" or head.lstrip().startswith(b"0\r\nSECTION") or head.lstrip().startswith(b"0\nSECTION") \
            or head.startswith(b"AutoCAD Binary DXF") or b"\nSECTION" in head[:200] and b"HEADER" in head[:400]:
        return "dxf"
    if ext == "svg" or b"<svg" in head.lower():
        return "svg"
    if ext in PICTURE_EXT or head[:8] == b"\x89PNG\r\n\x1a\n" or head[:2] == b"\xff\xd8" or head[:2] == b"BM" \
            or head[:4] in (b"II*\x00", b"MM\x00*"):
        return "picture"
    raise DrawingError(f"'{filename}' is not a drawing file this station can read.",
                       "Upload a DXF (ASCII), SVG or a picture (PNG / JPEG) of the drawing.")


def _mesh_sha(npz: bytes, meta_json: bytes) -> str:
    """The mesh checksum of a CAD archive: the one its .json declares (what load_model checks), else of the .npz."""
    try:
        doc = json.loads(meta_json.decode("utf-8-sig"))
        sha = doc.get("mesh_sha256") if isinstance(doc, dict) else None
    except (UnicodeDecodeError, ValueError):
        sha = None
    if isinstance(sha, str) and re.match(r"^[0-9a-fA-F]{64}$", sha):
        return sha.lower()
    return hashlib.sha256(npz).hexdigest()


def parse_drawing(filename: str, data: bytes, *, units: str | None = None, mm_per_px: float | None = None,
                  dpi: float | None = None) -> dict[str, Any]:
    fmt = detect_format(filename, data)
    t0 = time.perf_counter()
    if fmt == "step":
        model = step_document_model(filename, data)
    elif fmt == "dxf":
        model = read_dxf(data, units=units)
    elif fmt == "svg":
        model = read_svg(data, units=units)
    else:
        model = read_picture(data, mm_per_px=mm_per_px, dpi=dpi)
    model["parse_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
    return model


class DrawingStore:
    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)
        self._lock = threading.RLock()
        self._last: str | None = None

    def _new_id(self) -> str:
        while True:
            t = time.time()
            prefix = "d" + time.strftime("%Y%m%d-%H%M%S", time.localtime(t)) + "-" + format(int((t % 1) * 1000), "03x")
            if self._last is None or prefix > self._last:
                self._last = prefix
                return prefix + secrets.token_hex(2)[:3]
            time.sleep(0.001)

    def _dir(self, did: str) -> Path:
        if not isinstance(did, str) or not ID_RE.match(did):
            raise DrawingNotFound(did)
        d = self.root / did
        if not (d / "meta.json").is_file():
            raise DrawingNotFound(did)
        return d

    def create(self, filename: str, data: bytes, *, user: str = "", title: str = "", units: str | None = None,
               mm_per_px: float | None = None, dpi: float | None = None) -> dict[str, Any]:
        if len(data) > MAX_UPLOAD:
            raise DrawingError("The file is larger than 60 MB.", "Export only the part's view and upload again.")
        if not data:
            raise DrawingError("The file is empty.", "Choose the drawing file again.")
        safe_name = re.sub(r"[^\w.\- ]", "_", (filename or "drawing").strip())[:120] or "drawing"
        model = parse_drawing(safe_name, data, units=units, mm_per_px=mm_per_px, dpi=dpi)
        ext = (safe_name.rsplit(".", 1)[-1].lower() if "." in safe_name else "")
        if ext not in ALL_EXT:
            ext = {"dxf": "dxf", "svg": "svg"}.get(model["format"], "png")
        self.root.mkdir(parents=True, exist_ok=True)
        with self._lock:
            did = self._new_id()
            d = self.root / did
            d.mkdir(parents=True)
        (d / f"original.{ext}").write_bytes(data)
        _write_json(d / "drawing.json", model)
        (d / "preview.svg").write_text(drawing_svg(model), encoding="utf-8")
        meta = {"id": did, "title": (title or safe_name.rsplit(".", 1)[0])[:120], "filename": safe_name,
                "format": model["format"], "units": model["units"], "scale_known": model["scale_known"],
                "unit_note": model.get("unit_note", ""), "bytes": len(data), "original": f"original.{ext}",
                "created": _now(), "user": str(user or ""), "summary": model["summary"],
                "warnings": model.get("warnings", []), "parse_ms": model.get("parse_ms")}
        _write_json(d / "meta.json", meta)
        return meta

    def create_bundle(self, files: list[tuple[str, bytes]], *, user: str = "", title: str = "", units: str | None = None,
                      mm_per_px: float | None = None, dpi: float | None = None) -> dict[str, Any]:
        """One upload of one or more files: a single drawing file, or a 3D CAD archive (.npz + .json, optional
        cad_feature_sites.json and the .stp source)."""
        empty = [n for n, d in files if not d]
        files = [(re.sub(r"[^\w.\- ]", "_", (n or "file").strip())[:120] or "file", d) for n, d in files if d]
        if not files:
            if empty:
                raise DrawingError(f"'{empty[0] or 'The file'}' is empty (0 bytes).",
                                   "Save or export the drawing again and upload the new file.")
            raise DrawingError("No file received.", "Choose the drawing file(s) again.")
        if sum(len(d) for _n, d in files) > MAX_UPLOAD + 70 * 1024 * 1024:
            raise DrawingError("The files are too large.")
        ext = {n: (n.rsplit(".", 1)[-1].lower() if "." in n else "") for n, _d in files}
        npz = [(n, d) for n, d in files if ext[n] == "npz"]
        if not npz:
            if len(files) == 1 and ext[files[0][0]] == "json":
                raise DrawingError(f"'{files[0][0]}' alone is not a drawing: it is the metadata of a 3D CAD archive.",
                                   "Upload the part's .npz together with this .json in one go.")
            if len(files) == 1:
                return self.create(files[0][0], files[0][1], user=user, title=title, units=units, mm_per_px=mm_per_px,
                                   dpi=dpi)
            steps = [(n, d) for n, d in files if ext[n] in STEP_EXT]
            if len(steps) == len(files) == 1 or (steps and len(files) == len(steps)):
                return self.create(steps[0][0], steps[0][1], user=user, title=title)
            raise DrawingError("Upload one drawing at a time (a DXF, SVG or picture), or a 3D CAD archive "
                               "(.npz + .json).")
        if len(npz) != 1:
            raise DrawingError("Upload one 3D CAD archive (.npz) at a time, with its .json.")
        npz_name, npz_data = npz[0]
        metas, sites, step = None, None, None
        for n, d in files:
            if ext[n] == "json":
                try:
                    doc = json.loads(d.decode("utf-8-sig"))
                except (UnicodeDecodeError, ValueError) as exc:
                    raise DrawingError(f"{n} is not valid JSON.") from exc
                if isinstance(doc, dict) and isinstance(doc.get("parts"), dict):
                    sites = (n, d)
                elif isinstance(doc, dict):
                    if metas is None or n.rsplit(".", 1)[0] == npz_name.rsplit(".", 1)[0]:
                        metas = (n, d)
            elif ext[n] in STEP_EXT:
                step = (n, d)
        if metas is None:
            raise DrawingError("The 3D CAD archive's metadata (.json with the part number and mesh checksum) is "
                               "missing.", "Upload the .npz and its .json together.")
        self.root.mkdir(parents=True, exist_ok=True)
        with self._lock:
            did = self._new_id()
            d = self.root / did
            d.mkdir(parents=True)
        try:
            (d / "original.npz").write_bytes(npz_data)
            (d / "original.json").write_bytes(metas[1])
            if sites:
                (d / "sites.json").write_bytes(sites[1])
            step_ext = None
            if step:
                step_ext = step[0].rsplit(".", 1)[-1].lower()
                (d / f"source.{step_ext}").write_bytes(step[1])
            t0 = time.perf_counter()
            try:
                cm = load_cad(d)
            except CadModelError as exc:
                raise DrawingError(f"The 3D CAD archive was refused: {exc}",
                                   "Use the qualified .npz + .json exactly as the CAD export produced them.") from exc
            model = cad_drawing_model(cm, source_step=step[0] if step else None)
            model["parse_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
        except Exception:
            shutil.rmtree(d, ignore_errors=True)
            raise
        _write_json(d / "drawing.json", model)
        (d / "preview.svg").write_text(drawing_svg(model), encoding="utf-8")
        auto = f"{cm.part_number} {cm.hand} rev {cm.revision}".replace("  ", " ").strip()
        meta = {"id": did, "title": (title or auto)[:120], "filename": npz_name, "format": "cad3d", "units": "mm",
                "scale_known": True, "unit_note": model["unit_note"], "bytes": sum(len(x) for _n, x in files),
                "original": "original.npz", "created": _now(), "user": str(user or ""), "summary": model["summary"],
                "warnings": model.get("warnings", []), "parse_ms": model.get("parse_ms"),
                "part_number": cm.part_number, "hand": cm.hand, "revision": cm.revision,
                "mesh_sha256": cm.mesh_sha256, "files": [n for n, _d in files],
                "source": f"source.{step_ext}" if step else None}
        _write_json(d / "meta.json", meta)
        return meta

    def cad_model(self, did: str) -> Any:
        """The validated CadModel of a 3D drawing (strict load every time; the CAD library caches its own)."""
        d = self._dir(did)
        try:
            return load_cad(d)
        except CadModelError as exc:
            raise DrawingError(f"The stored 3D CAD archive was refused: {exc}") from exc

    def twin(self, did: str) -> str | None:
        """Id of the other hand's 3D drawing (same base part family: a stored cad3d drawing whose hand is the
        opposite one and whose mesh is the mirror image), if any."""
        me = self.meta(did)
        if me.get("format") != "cad3d" or me.get("hand") not in ("LH", "RH"):
            return None
        want = "RH" if me["hand"] == "LH" else "LH"
        from ...cad.model import mirror_axis
        mine = None
        for other in self.list():
            if other.get("format") != "cad3d" or other.get("hand") != want:
                continue
            try:
                mine = mine or self.cad_model(did)
                if mirror_axis(mine, self.cad_model(other["id"]), tolerance_mm=1.0) is not None:
                    return other["id"]
            except (DrawingError, OSError, ValueError):
                continue
        return None

    def import_cad_library(self, folder: Path | str, part_number: str, *, user: str = "") -> dict[str, Any]:
        """Copy one model of the station's CAD library (<part>.npz + .json + cad_feature_sites.json) in."""
        folder = Path(folder)
        if not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$", part_number or ""):
            raise DrawingError("Not a part number.")
        npz, js = folder / f"{part_number}.npz", folder / f"{part_number}.json"
        if not npz.is_file() or not js.is_file():
            raise DrawingError(f"Part {part_number} is not in the CAD library.")
        files = [(npz.name, npz.read_bytes()), (js.name, js.read_bytes())]
        # QA2 #27: the same model (same mesh checksum) already in the drawings -> that one, not a duplicate
        same = self.find_mesh(_mesh_sha(files[0][1], files[1][1]))
        if same is not None:
            return {**same, "already": True,
                    "message": f"{part_number} is already in the drawings as '{same.get('title') or same['id']}'."}
        for cand in (folder / "cad_feature_sites.json", folder.parent / "cad_feature_sites.json"):
            if cand.is_file():
                files.append((cand.name, cand.read_bytes()))
                break
        return self.create_bundle(files, user=user)

    def find_mesh(self, sha: str | None) -> dict[str, Any] | None:
        """The stored 3D drawing whose mesh checksum is 'sha', if any."""
        if not sha:
            return None
        for other in self.list(limit=1000):
            if other.get("format") == "cad3d" and str(other.get("mesh_sha256") or "").lower() == sha.lower():
                return other
        return None

    def meta(self, did: str) -> dict[str, Any]:
        return json.loads((self._dir(did) / "meta.json").read_text(encoding="utf-8"))

    def model(self, did: str) -> dict[str, Any]:
        return json.loads((self._dir(did) / "drawing.json").read_text(encoding="utf-8"))

    def preview_path(self, did: str) -> Path:
        return self._dir(did) / "preview.svg"

    def original_path(self, did: str) -> Path:
        m = self.meta(did)
        return self._dir(did) / m["original"]

    def list(self, limit: int = 200) -> list[dict[str, Any]]:
        if not self.root.is_dir():
            return []
        out = []
        for name in sorted((p.name for p in self.root.iterdir() if ID_RE.match(p.name)), reverse=True):
            try:
                out.append(self.meta(name))
            except (DrawingNotFound, ValueError, OSError):
                continue
            if len(out) >= limit:
                break
        return out

    def delete(self, did: str) -> dict[str, Any]:
        d = self._dir(did)
        meta = self.meta(did)
        shutil.rmtree(d, ignore_errors=True)
        return meta
