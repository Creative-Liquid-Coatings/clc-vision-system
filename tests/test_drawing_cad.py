"""3D CAD drawings (2026-11-25, lane DRAW): qualified mesh archives in the Drawings store, preview, hand check."""
from __future__ import annotations

import hashlib
import io
import json

import numpy as np
import pytest

from clcvision.cad.model import load_model
from clcvision.cad.render import CameraPose, silhouette_mask
from clcvision.inspect.drawing import DrawingError, DrawingStore
from clcvision.inspect.drawing.cad3d import compare_cad

# an L-shaped bracket: a 160 x 90 x 4 plate (asymmetric outline) with a 50 mm wall along part of one long edge
OUTLINE = np.array([[0, 0], [160, 0], [160, 35], [110, 90], [0, 90]], float)


def prism(poly: np.ndarray, z0: float, z1: float) -> tuple[np.ndarray, np.ndarray]:
    n = len(poly)
    v = np.vstack([np.column_stack([poly, np.full(n, z0)]), np.column_stack([poly, np.full(n, z1)])])
    f = []
    for i in range(1, n - 1):                    # convex fan caps
        f.append([0, i + 1, i])
        f.append([n, n + i, n + i + 1])
    for i in range(n):
        j = (i + 1) % n
        f.append([i, j, n + j])
        f.append([i, n + j, n + i])
    return v, np.array(f, np.int32)


def subdivide(v: np.ndarray, f: np.ndarray, n: int) -> tuple[np.ndarray, np.ndarray]:
    """Every triangle split into n x n (shared vertices merged): the registration's view search samples vertices,
    so a test mesh needs them spread over its surface like a real CAD export."""
    index: dict[tuple, int] = {}
    pts: list = []
    tris: list = []

    def vid(p):
        k = tuple(np.round(p, 6))
        if k not in index:
            index[k] = len(pts)
            pts.append(p)
        return index[k]

    for a, b, c in f:
        A, B, C = v[a], v[b], v[c]
        grid = {}
        for i in range(n + 1):
            for j in range(n + 1 - i):
                grid[i, j] = vid(A + (B - A) * i / n + (C - A) * j / n)
        for i in range(n):
            for j in range(n - i):
                tris.append([grid[i, j], grid[i + 1, j], grid[i, j + 1]])
                if j < n - i - 1:
                    tris.append([grid[i + 1, j], grid[i + 1, j + 1], grid[i, j + 1]])
    return np.array(pts, np.float64), np.array(tris, np.int32)


def bracket(mirror: bool = False) -> tuple[np.ndarray, np.ndarray]:
    v1, f1 = prism(OUTLINE, 0.0, 4.0)
    v2, f2 = prism(np.array([[0, 0], [100, 0], [100, 4], [0, 4]], float), 4.0, 54.0)
    v = np.vstack([v1, v2])
    f = np.vstack([f1, f2 + len(v1)])
    v, f = subdivide(v, f, 12)
    v = v - np.array([80.0, 45.0, 0.0])
    if mirror:
        v[:, 0] *= -1
        f = f[:, ::-1].copy()
    return v.astype(np.float64), f


def archive(part: str, hand: str, mirror: bool) -> tuple[bytes, bytes]:
    v, f = bracket(mirror)
    buf = io.BytesIO()
    np.savez(buf, vertices=v, faces=f, basis=np.eye(3))
    raw = buf.getvalue()
    sx = -1.0 if mirror else 1.0
    meta = {"part_number": part, "hand": hand, "revision": "A", "units": "mm",
            "mounting_holes": [{"id": "mount_hole_1", "center": [sx * 50.0, 20.0, 4.0], "radius": 3.0}],
            "mesh_sha256": hashlib.sha256(raw).hexdigest()}
    return raw, json.dumps(meta).encode()


SITES = json.dumps({"version": 1, "parts": {"BRK-1": {"clips": {"clip_1": [20.0, 30.0, 4.0]}},
                                             "BRK-2": {"clips": {"clip_1": [-20.0, 30.0, 4.0]}}}}).encode()


@pytest.fixture()
def store(tmp_path):
    s = DrawingStore(tmp_path / "drawings")
    lh = archive("BRK-1", "LH", False)
    rh = archive("BRK-2", "RH", True)
    a = s.create_bundle([("BRK-1.npz", lh[0]), ("BRK-1.json", lh[1]), ("cad_feature_sites.json", SITES),
                         ("BRK-1.stp", b"ISO-10303-21;\nHEADER;\nFILE_NAME('BRK-1.stp');\nENDSEC;")], user="eve")
    b = s.create_bundle([("BRK-2.npz", rh[0]), ("BRK-2.json", rh[1]), ("cad_feature_sites.json", SITES)], user="eve")
    return s, a, b


def test_cad_archive_import_preview_and_twin(store):
    s, a, b = store
    assert a["format"] == "cad3d" and a["part_number"] == "BRK-1" and a["hand"] == "LH" and a["source"] == "source.stp"
    m = s.model(a["id"])
    assert m["cad"]["mounting_holes"][0]["diameter"] == 6.0 and m["cad"]["sites"][0]["id"] == "clip_1"
    assert 155.0 < m["summary"]["outline_size"][0] < 190.0                      # the plate, seen along its thin axis
    svg = s.preview_path(a["id"]).read_text()
    assert "dw-outline" in svg and "dw-hole" in svg and "dw-site" in svg
    assert s.twin(a["id"]) == b["id"] and s.twin(b["id"]) == a["id"]
    assert s.cad_model(a["id"]).hand == "LH"


def test_cad_archive_strict_checks(tmp_path):
    s = DrawingStore(tmp_path / "d")
    raw, meta = archive("BRK-1", "LH", False)
    bad = json.loads(meta)
    bad["mesh_sha256"] = "0" * 64
    with pytest.raises(DrawingError, match="checksum"):
        s.create_bundle([("BRK-1.npz", raw), ("BRK-1.json", json.dumps(bad).encode())])
    buf = io.BytesIO()
    np.savez(buf, vertices=np.array([object()] * 4, dtype=object), faces=np.zeros((1, 3), np.int32), basis=np.eye(3))
    with pytest.raises(DrawingError, match="refused"):
        s.create_bundle([("X.npz", buf.getvalue()), ("X.json", b'{"part_number": "X"}')])
    with pytest.raises(DrawingError, match="metadata"):
        s.create_bundle([("BRK-1.npz", raw)])
    with pytest.raises(DrawingError, match="needs its metadata"):
        s.create("BRK-1.npz", raw)
    assert s.list() == [] and not any((tmp_path / "d").iterdir())             # refused uploads leave nothing behind
    step = s.create("part.stp", b"ISO-10303-21;\nHEADER;\nFILE_NAME('part.stp');\nENDSEC;")
    assert step["format"] == "step" and "mesh" in " ".join(step["warnings"])


def _picture(model_path_meta, pose: CameraPose, size=(960, 720)) -> np.ndarray:
    m = load_model(*model_path_meta)
    mask = silhouette_mask(m, pose, size)
    img = np.full((size[1], size[0], 3), 200, np.uint8)
    img[mask > 0] = 45
    return img


def test_compare_cad_finds_the_hand(store, tmp_path):
    s, a, b = store
    lh, rh = s.cad_model(a["id"]), s.cad_model(b["id"])
    import cv2
    rv = cv2.Rodrigues(np.array([0.5, -0.35, 0.2]))[0]
    pose = CameraPose(tuple(float(x) for x in cv2.Rodrigues(rv)[0].ravel()), (0.0, 0.0, 520.0), 700.0)
    d = s.root / a["id"]
    img = _picture((d / "original.npz", d / "original.json"), pose)
    rep = compare_cad(img, lh, twin=rh, tolerance_mm=2.0, focal=700.0)
    assert not rep["hand"]["wrong_hand"]
    assert rep["transform"]["iou"] > 0.9 and rep["verdict"] == "OK", rep["reasons"]
    assert rep["silhouette"]["missing_pct"] < 2.0 and rep["features"][0]["id"] == "mount_hole_1"
    # a flat silhouette picture has only the outline: mirror twins have mirror outlines, so comparing against the
    # other hand's drawing must not say "wrong hand" (nor a confident right hand) - it says the hand is not told
    # (lead decision RUNTIME2: the outline alone is never a confident hand)
    unsure = compare_cad(img, rh, twin=lh, tolerance_mm=2.0, focal=700.0)
    assert unsure["hand"]["wrong_hand"] is False and unsure["hand"]["confident"] is False
    said = " ".join(unsure["warnings"] + unsure["reasons"] + unsure["hand"]["evidence"])
    assert "cannot be told from the outline alone" in said, said
    assert not any("Wrong hand" in r for r in unsure["reasons"])
    # real evidence (the LH part number read on the label) still finds the wrong hand
    wrong = compare_cad(img, rh, twin=lh, tolerance_mm=2.0, focal=700.0, hint_text="BRK-1")
    assert wrong["hand"]["wrong_hand"] is True and wrong["hand"]["found"] == "LH"
    assert wrong["verdict"] == "NG" and "Wrong hand" in wrong["reasons"][0], wrong["reasons"]
