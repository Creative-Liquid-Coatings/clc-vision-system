"""Lane SPEED3 (2026-11-25): fast CAD registration / render for Inspect identify and the 3D drawing compare, the pose
kept per capture (cad-pose artifact), and the judging tools' path left exactly as it was."""
from __future__ import annotations

import hashlib
import io
import json

import cv2
import numpy as np
import pytest

from clcvision.cad import register as reg_mod
from clcvision.cad import render
from clcvision.cad.model import load_model, mirror_axis
from clcvision.cad.render import CameraPose, project, silhouette_mask
from clcvision.inspect import auto_cad, cadpose
from clcvision.inspect.drawing.cad3d import compare_cad

OUTLINE = np.array([[0, 0], [160, 0], [160, 35], [110, 90], [0, 90]], float)


def _prism(poly, z0, z1):
    n = len(poly)
    v = np.vstack([np.column_stack([poly, np.full(n, z0)]), np.column_stack([poly, np.full(n, z1)])])
    f = []
    for i in range(1, n - 1):
        f.append([0, i + 1, i])
        f.append([n, n + i, n + i + 1])
    for i in range(n):
        j = (i + 1) % n
        f.append([i, j, n + j])
        f.append([i, n + j, n + i])
    return v, np.array(f, np.int32)


def _subdivide(v, f, n):
    index, pts, tris = {}, [], []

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


def _model(tmp_path, part="BRK-1", hand="LH", mirror=False):
    v1, f1 = _prism(OUTLINE, 0.0, 4.0)
    v2, f2 = _prism(np.array([[0, 0], [100, 0], [100, 4], [0, 4]], float), 4.0, 54.0)
    v = np.vstack([v1, v2])
    f = np.vstack([f1, f2 + len(v1)])
    v, f = _subdivide(v, f, 12)
    v = v - np.array([80.0, 45.0, 0.0])
    if mirror:
        v[:, 0] *= -1
        f = f[:, ::-1].copy()
    buf = io.BytesIO()
    np.savez(buf, vertices=v, faces=f, basis=np.eye(3))
    raw = buf.getvalue()
    meta = {"part_number": part, "hand": hand, "revision": "A", "units": "mm",
            "mesh_sha256": hashlib.sha256(raw).hexdigest()}
    (tmp_path / f"{part}.npz").write_bytes(raw)
    (tmp_path / f"{part}.json").write_text(json.dumps(meta))
    return load_model(tmp_path / f"{part}.npz", tmp_path / f"{part}.json")


POSE = CameraPose(tuple(float(x) for x in np.array([0.5, -0.35, 0.2])), (0.0, 0.0, 520.0), 700.0)
SIZE = (960, 720)


def _picture(model, pose=POSE):
    mask = silhouette_mask(model, pose, SIZE)
    img = np.full((SIZE[1], SIZE[0], 3), 200, np.uint8)
    img[mask > 0] = 45
    return img, mask


def _px(model, a, b):
    pa, pb = project(model.vertices[::7], a, SIZE), project(model.vertices[::7], b, SIZE)
    return float(np.nanmax(np.hypot(*(pa - pb).T)))


def test_fast_silhouette_is_the_exact_one_to_a_pixel(tmp_path):
    m = _model(tmp_path)
    for scale in (0.25, 0.5, 1.0):
        exact = silhouette_mask(m, POSE, SIZE, scale) > 0
        fast = render.silhouette_fast(m, POSE, SIZE, scale)
        diff = exact != (fast.mask > 0)
        edge = cv2.morphologyEx(exact.astype(np.uint8), cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8)) > 0
        assert diff.sum() <= 0.02 * edge.sum() + 2, (scale, int(diff.sum()), int(edge.sum()))
        assert fast.uv.shape == (len(m.vertices), 2)


def test_register_fast_finds_the_pose_and_refines_a_start_pose(tmp_path):
    m = _model(tmp_path)
    img, mask = _picture(m)
    box = (0, 0, SIZE[0], SIZE[1])
    reg_mod._RESULTS.clear()
    full = reg_mod.register(img, m, box, focal=700.0, mask=mask, fast=True)
    assert full.iou > 0.93 and not full.info["from_hint"] and _px(m, full.pose, POSE) < 2.5
    reg_mod._RESULTS.clear()
    exact = reg_mod.register(img, m, box, focal=700.0, mask=mask)
    assert exact.pose == full.pose          # without a start pose the fast path is the full search itself
    # a start pose a little off (as Identify on another outline would leave it) is only refined
    start = CameraPose((0.53, -0.33, 0.18), (4.0, -3.0, 530.0), 700.0)
    hinted = reg_mod.register(img, m, box, focal=700.0, mask=mask, hint=start, fast=True)
    assert hinted.info["from_hint"] and hinted.info["hypotheses"] and len(hinted.info["hypotheses"]) == 1
    assert hinted.iou > 0.93 and _px(m, hinted.pose, POSE) < 2.5
    # a start pose found with another focal length keeps its direction and scales its distance
    other_f = CameraPose(start.rvec, start.tvec, 650.0)
    again = reg_mod.register(img, m, box, focal=700.0, mask=mask, hint=other_f, fast=True)
    assert again.pose.f == 700.0 and again.iou > 0.93


def test_judging_path_never_takes_the_fast_render(tmp_path, monkeypatch):
    """locate.cad / inspect.silhouette teach with candidate_poses / edge_refine and Inspect's old callers with
    register(fast=False): none of them may reach the fast render (program results stay identical)."""
    m = _model(tmp_path)
    img, mask = _picture(m)

    def boom(*a, **k):
        raise AssertionError("fast render used on the judging path")

    monkeypatch.setattr(reg_mod, "silhouette_fast", boom)
    reg_mod._RESULTS.clear()
    r = reg_mod.register(img, m, (0, 0, SIZE[0], SIZE[1]), focal=700.0, mask=mask)
    assert "fast" not in r.info and r.iou > 0.9
    poses = reg_mod.candidate_poses(img, m, (0, 0, SIZE[0], SIZE[1]), 700.0, keep=1)
    assert poses


def test_view_search_side_by_side_is_identical(tmp_path, monkeypatch):
    """The candidate views fitted in worker processes give exactly the one-after-the-other result."""
    from clcvision.cad import workers
    m = _model(tmp_path)
    img, mask = _picture(m, CameraPose((2.6, 0.4, -0.3), (10.0, -5.0, 560.0), 700.0))
    box = (0, 0, SIZE[0], SIZE[1])
    monkeypatch.setattr(workers, "PROCS", 1)
    reg_mod._RESULTS.clear()
    one = reg_mod.register(img, m, box, focal=700.0, mask=mask)
    monkeypatch.setattr(workers, "PROCS", 3)
    reg_mod._RESULTS.clear()
    side = reg_mod.register(img, m, box, focal=700.0, mask=mask)
    assert side.pose == one.pose and side.iou == one.iou and side.info == one.info
    # the painter's renders of two twins side by side are the renders of shade()
    auto_cad._SHADES.clear()
    auto_cad.shade_many([(m, one.pose, SIZE, 0.5, False), (m, POSE, SIZE, 0.5, False)])
    a = auto_cad.shade(m, one.pose, SIZE, 0.5)
    b = auto_cad._shade(m, one.pose, SIZE, 0.5)
    assert np.array_equal(a.intensity, b.intensity) and np.array_equal(a.face, b.face)


def test_shade_fast_matches_the_painter_and_the_cache_hands_out_copies(tmp_path):
    m = _model(tmp_path)
    a = auto_cad._shade(m, POSE, SIZE, 0.5)
    b = auto_cad.shade_fast(m, POSE, SIZE, 0.5)
    on = a.mask > 0
    assert ((a.mask > 0) != (b.mask > 0)).sum() <= 0.02 * on.sum()
    assert float(np.abs(a.intensity - b.intensity)[on & (b.mask > 0)].mean()) < 0.02
    assert float(np.abs(a.depth - b.depth)[on & (b.mask > 0)].mean()) < 0.5
    auto_cad._SHADES.clear()
    r1 = auto_cad.shade(m, POSE, SIZE, 0.5)
    r1.intensity[:] = 0.0                           # a caller that paints on its render ...
    r2 = auto_cad.shade(m, POSE, SIZE, 0.5)
    assert np.array_equal(r2.intensity, a.intensity)  # ... does not change the next one
    assert np.array_equal(auto_cad.shade(m, POSE, SIZE, 0.5, fast=True).face, b.face)


def test_mirror_axis_is_kept_per_mesh_pair(tmp_path, monkeypatch):
    lh = _model(tmp_path, "BRK-1", "LH", False)
    rh = _model(tmp_path, "BRK-2", "RH", True)
    assert mirror_axis(lh, rh) == 0
    from clcvision.cad import model as model_mod

    monkeypatch.setattr(model_mod, "_mirror_axis", lambda *a, **k: pytest.fail("not cached"))
    assert mirror_axis(lh, rh) == 0


class _Store:
    def __init__(self):
        self.docs = {}

    def save_json(self, cid, name, obj):
        self.docs[(cid, name)] = json.loads(json.dumps(obj))

    def load_json(self, cid, name):
        return self.docs.get((cid, name))


def test_cad_pose_artifact_round_trip():
    st = _Store()
    pose = {"rvec": [0.1, 0.2, 0.3], "tvec": [1, 2, 300], "f": 700.0}
    ident = {"part_number": "BRK-1", "pose": pose, "iou": 0.95,
             "alternatives": [{"part_number": "BRK-1", "pose": pose, "iou": 0.95},
                              {"part_number": "BRK-2", "pose": dict(pose, tvec=[1, 2, 301]), "iou": 0.9}]}
    cadpose.save(st, "c1", cadpose.from_auto_identify(ident), [960, 720])
    got = cadpose.load(st, "c1", (960, 720))
    assert set(got) == {"BRK-1", "BRK-2"} and got["BRK-2"]["pose"]["tvec"] == [1.0, 2.0, 301.0]
    assert cadpose.load(st, "c1", (1920, 1080)) == {}             # another picture size: not this picture
    rep = {"transform": {"candidates": [{"part_number": "BRK-1", "pose": dict(pose, tvec=[0, 0, 299]), "iou": 0.97},
                                        {"part_number": "BRK-2", "pose": None, "iou": 0.0}]}}
    cadpose.save(st, "c1", cadpose.from_compare(rep), (960, 720))
    got = cadpose.load(st, "c1", (960, 720))
    assert got["BRK-1"]["pose"]["tvec"] == [0.0, 0.0, 299.0] and "earlier compare" in got["BRK-1"]["source"]
    assert got["BRK-2"]["source"] == "the pose Identify found"
    inspect_res = {"cad_registration": {"candidates": {"BRK-1": {"pose": pose, "iou": 0.9}}}}
    assert set(cadpose.from_inspect_identify(inspect_res)) == {"BRK-1"}
    assert cadpose.load(_Store(), "none") == {}


def _shaded_picture(model, pose=POSE):
    """The part as the camera sees it: ribs and walls shaded (the side / hand check needs inside structure)."""
    r = auto_cad._shade(model, pose, SIZE, 1.0)
    img = np.full((SIZE[1], SIZE[0], 3), 200, np.uint8)
    grey = auto_cad.to_image(r)
    img[r.mask > 0] = grey[r.mask > 0, None]
    return img


def test_compare_starts_from_the_pose_identify_found(tmp_path):
    lh = _model(tmp_path, "BRK-1", "LH", False)
    rh = _model(tmp_path, "BRK-2", "RH", True)
    img = _shaded_picture(lh)
    base = compare_cad(img, lh, twin=rh, tolerance_mm=2.0, focal=700.0)        # no start pose: as before
    assert base["transform"]["start"] is None and base["verdict"] == "OK", base["reasons"]
    start = CameraPose((0.52, -0.34, 0.21), (3.0, -2.0, 525.0), 700.0)
    pm = {"image_size": list(SIZE), "identify": {"cad_registration": {"candidates": {
        "BRK-1": {"pose": start.to_dict(), "iou": 0.95}}}}}
    rep = compare_cad(img, lh, twin=rh, tolerance_mm=2.0, focal=700.0, partmap=pm)
    assert rep["transform"]["start"] == "the pose Identify found" and rep["transform"]["fast"] is True
    by_pn = {c["part_number"]: c for c in rep["transform"]["candidates"]}
    assert by_pn["BRK-2"]["start"] == "the drawing's pose turned over"
    assert rep["verdict"] == base["verdict"] and rep["hand"]["found"] == base["hand"]["found"] == "LH"
    assert rep["hand"]["side"] == base["hand"]["side"] and rep["transform"]["iou"] > 0.9
    p1, p0 = (CameraPose.from_dict(r["transform"]["pose"]) for r in (rep, base))
    assert _px(lh, p1, p0) < 1.5
    assert abs(rep["outline"]["mean_dev"] - base["outline"]["mean_dev"]) < 0.2
    # an explicit start pose (the capture's cad-pose artifact) wins over the part map's
    rep2 = compare_cad(img, lh, twin=rh, tolerance_mm=2.0, focal=700.0, partmap=pm,
                       start_poses={"BRK-1": {"pose": p0.to_dict(), "source": "the pose an earlier compare found"},
                                    "BRK-2": {"pose": by_pn["BRK-2"]["pose"], "source": "the pose an earlier "
                                                                                       "compare found"}})
    assert rep2["transform"]["start"] == "the pose an earlier compare found" and rep2["verdict"] == "OK"
    # a start pose for another picture size is not used: the compare of before
    rep3 = compare_cad(img, lh, twin=rh, tolerance_mm=2.0, focal=700.0, partmap=dict(pm, image_size=[1920, 1080]))
    assert rep3["transform"]["start"] is None and rep3["transform"]["pose"] == base["transform"]["pose"]


def test_a_start_pose_that_fits_poorly_falls_back_to_the_search_of_before(tmp_path):
    lh = _model(tmp_path, "BRK-1", "LH", False)
    rh = _model(tmp_path, "BRK-2", "RH", True)
    img = _shaded_picture(lh)
    base = compare_cad(img, lh, twin=rh, tolerance_mm=2.0, focal=700.0)
    wrong = CameraPose((2.9, 0.3, 0.1), (60.0, 40.0, 700.0), 700.0)      # another view, elsewhere in the picture
    rep = compare_cad(img, lh, twin=rh, tolerance_mm=2.0, focal=700.0,
                      start_poses={"BRK-1": wrong.to_dict(), "BRK-2": wrong.to_dict()})
    assert rep["transform"]["start"] is None
    assert rep["transform"]["pose"] == base["transform"]["pose"] and rep["verdict"] == base["verdict"]
    assert rep["outline"] == base["outline"] and rep["hand"]["found"] == base["hand"]["found"]
