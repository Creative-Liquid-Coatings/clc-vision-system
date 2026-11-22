"""CAD model library: strict numeric loading, checksum pinning, cache, mirror twins, silhouette rendering."""
import json
import time

import numpy as np
import pytest

from clcvision.cad.model import (
    CadLibrary,
    CadModelError,
    edge_topology,
    load_model,
    mirror_axis,
)
from clcvision.cad.render import CameraPose, project, silhouette_mask
from clcvision.testing.cad import FIXTURES, LH, RH, make_library, polygon_iou, poses


@pytest.fixture(scope="module")
def lib_dir(tmp_path_factory):
    return make_library(tmp_path_factory.mktemp("cadlib"))


def test_loads_the_qualified_drawing(lib_dir):
    m = CadLibrary(lib_dir).get(RH)
    assert m.hand == "RH" and len(m.holes) == 5 and m.vertices.shape[1] == 3 and len(m.faces) > 50000
    assert not m.vertices.flags.writeable and not m.faces.flags.writeable
    assert m.summary()["mesh_sha256"] == m.mesh_sha256
    assert CadLibrary(lib_dir).part_numbers() == [LH, RH]
    assert CadLibrary(lib_dir).get(RH) is m                                  # cached per (path, size, mtime)


def test_checksum_change_is_refused(tmp_path):
    for ext in ("npz", "json"):
        (tmp_path / f"{RH}.{ext}").write_bytes((FIXTURES / f"{RH}.{ext}").read_bytes())
    meta = json.loads((tmp_path / f"{RH}.json").read_text())
    meta["mesh_sha256"] = "0" * 64
    (tmp_path / f"{RH}.json").write_text(json.dumps(meta))
    with pytest.raises(CadModelError, match="checksum"):
        load_model(tmp_path / f"{RH}.npz")


def _meta(tmp_path, name="X1"):
    (tmp_path / f"{name}.json").write_text(json.dumps({"part_number": name, "hand": "LH"}))
    return tmp_path / f"{name}.npz"


def test_object_arrays_extra_keys_and_bad_indices_are_refused(tmp_path):
    v = np.zeros((4, 3))
    f = np.array([[0, 1, 2], [0, 2, 3]])
    path = _meta(tmp_path)
    np.savez(path, vertices=np.array([object()] * 4, dtype=object), faces=f, basis=np.eye(3))
    with pytest.raises(CadModelError, match="numeric"):
        load_model(path)
    np.savez(path, vertices=v, faces=f, basis=np.eye(3), extra=v)
    with pytest.raises(CadModelError, match="exactly"):
        load_model(path)
    np.savez(path, vertices=v, faces=f + 5, basis=np.eye(3))
    with pytest.raises(CadModelError, match="faces"):
        load_model(path)
    np.savez(path, vertices=v * np.nan, faces=f, basis=np.eye(3))
    with pytest.raises(CadModelError, match="vertices"):
        load_model(path)
    path.write_bytes(b"not a zip")
    with pytest.raises(CadModelError):
        load_model(path)


def test_metadata_must_be_plain(tmp_path):
    path = tmp_path / "X2.npz"
    np.savez(path, vertices=np.zeros((4, 3)), faces=np.array([[0, 1, 2]]), basis=np.eye(3))
    (tmp_path / "X2.json").write_text(json.dumps({"part_number": "X2", "hand": "middle"}))
    with pytest.raises(CadModelError, match="hand"):
        load_model(path)
    (tmp_path / "X2.json").write_text(json.dumps({"part_number": "../x", "hand": "LH"}))
    with pytest.raises(CadModelError, match="identifier"):
        load_model(path)
    (tmp_path / "X2.json").write_text(json.dumps({"part_number": "X2", "mounting_holes": [{"center": [1, "a", 3]}]}))
    with pytest.raises(CadModelError, match="number"):
        load_model(path)
    with pytest.raises(CadModelError, match="identifier"):
        CadLibrary(tmp_path).get("..\\X2")
    with pytest.raises(CadModelError, match="no CAD model"):
        CadLibrary(tmp_path).get("NOPE")


def test_edge_topology_of_a_tetrahedron():
    faces = np.array([[0, 1, 2], [0, 3, 1], [1, 3, 2], [0, 2, 3]])
    edges, adj = edge_topology(faces)
    assert len(edges) == 6 and (adj >= 0).all()
    edges, adj = edge_topology(faces[:3])
    assert (adj[:, 1] < 0).sum() == 3                                        # open mesh: 3 boundary edges


def test_lh_rh_twin_is_detected(lib_dir):
    lib = CadLibrary(lib_dir)
    assert mirror_axis(lib.get(RH), lib.get(LH)) == 1


def test_silhouette_reproduces_the_original_station_polygon(lib_dir):
    rec = poses()["rh_good"]
    m = CadLibrary(lib_dir).get(RH)
    pose = CameraPose.from_dict(rec["cad_pose"])
    t = time.perf_counter()
    mask = silhouette_mask(m, pose, (1920, 1080))
    took = time.perf_counter() - t
    import cv2
    contour = max(cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)[0], key=cv2.contourArea)
    assert polygon_iou(contour.reshape(-1, 2), np.array(rec["part_polygon_pct"]) * [19.2, 10.8]) > 0.98
    assert took < 0.5
    holes = project(m.hole_centers, pose, (1920, 1080))
    assert np.isfinite(holes).all() and len(holes) == 5


def test_mirrored_pose_renders_the_mirror_image(lib_dir):
    lib = CadLibrary(lib_dir)
    pose = CameraPose.from_dict(poses()["rh_good"]["cad_pose"])
    a = silhouette_mask(lib.get(RH), pose, (1920, 1080)) > 0
    b = silhouette_mask(lib.get(LH), pose.mirrored(1), (1920, 1080)) > 0
    flipped = a[:, ::-1]
    assert (b & flipped).sum() / (b | flipped).sum() > 0.98


def test_camera_pose_validation():
    with pytest.raises(ValueError):
        CameraPose.from_dict({"rvec": [0, 0], "tvec": [0, 0, 1], "f": 1000})
    with pytest.raises(ValueError):
        CameraPose.from_dict({"rvec": [0, 0, 0], "tvec": [0, 0, 1], "f": -1})
