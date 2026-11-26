"""Lane STABLE: locate.cad reports how unique its pose is and gives the same pose for the same picture;
inspect.silhouette's optional local alignment; the drawing compare (no local_align) is unchanged."""
import math

import numpy as np
import pytest

from clcvision.cad import views as cadviews
from clcvision.engine import execute
from clcvision.model.geometry import Pose2D
from clcvision.model.status import ToolStatus
from clcvision.testing.cad import cad_program, image, make_library
from clcvision.tools import cad_tools
from clcvision.tools.common import FrameImage, parse_params


@pytest.fixture(scope="module")
def lib_dir(tmp_path_factory):
    return make_library(tmp_path_factory.mktemp("cadlib"))


@pytest.fixture(scope="module")
def rh_img():
    return image("rh_good")


def _tools(result):
    return {t.tool_id: t for t in result.tools}


def test_locator_reports_pose_margin_and_is_repeatable(lib_dir, rh_img):
    prog = cad_program(lib_dir)
    a = _tools(execute(prog, {"main": rh_img}))["cad"]
    b = _tools(execute(prog, {"main": rh_img.copy()}))["cad"]
    assert a.status == ToolStatus.OK
    for k in ("x_px", "y_px", "angle_deg", "scale", "pose_margin", "poses"):
        assert a.values[k] == b.values[k], k
    assert a.values["pose_from"] in ("best", "taught pose")
    assert a.values["pose_margin"] > 0.03                     # the recorded part fits in one place only
    if a.values["poses"] > 1:
        assert {"alt_x_px", "alt_y_px", "alt_angle_deg", "alt_scale"} <= set(a.values)


def test_locator_noise_keeps_the_pose(lib_dir, rh_img):
    prog = cad_program(lib_dir)
    rng = np.random.default_rng(7)
    got = []
    for _ in range(3):
        noisy = np.clip(rh_img.astype(np.float64) + rng.normal(0, 3.0, rh_img.shape), 0, 255).astype(np.uint8)
        v = _tools(execute(prog, {"main": noisy}))["cad"].values
        got.append((v["angle_deg"], v["scale"]))
    a = np.array(got)
    assert np.ptp(a[:, 0]) <= 0.5 and np.ptp(a[:, 1]) <= 0.005, got


def test_silhouette_local_align_is_opt_in(lib_dir, rh_img):
    prog = cad_program(lib_dir)
    sil = _tools(execute(prog, {"main": rh_img}))["sil"]
    assert "align_dx_px" not in sil.values                   # default: measured at the fixture's pose as before
    for t in prog.tools:
        if t.id == "sil":
            t.params = dict(t.params or {}, local_align=True)
    sil2 = _tools(execute(prog, {"main": rh_img}))["sil"]
    assert sil2.status in (ToolStatus.OK, ToolStatus.NG)       # untaught program: the dark flange may count
    assert abs(sil2.values["align_deg"]) <= cad_tools.ALIGN_DEG + 1e-9
    assert abs(sil2.values["align_scale"] - 1.0) <= cad_tools.ALIGN_SCALE + 1e-9


def test_polish_pulls_an_offset_fixture_back_to_the_part(lib_dir, rh_img):
    prog = cad_program(lib_dir)
    v = _tools(execute(prog, {"main": rh_img}))["cad"].values
    entry = cadviews.view_entry(prog.resources, "cad")
    ppm = float(entry["px_per_mm"])
    true = Pose2D(v["x_px"], v["y_px"], math.radians(v["angle_deg"]), ppm * v["scale"])
    off = Pose2D(true.x + 5.0, true.y - 4.0, true.theta + math.radians(0.4), true.scale)
    p = cad_tools.polish_pose(FrameImage(rh_img), entry, v["part_number"], off)
    assert math.hypot(p.x - true.x, p.y - true.y) < math.hypot(off.x - true.x, off.y - true.y)
    assert abs(p.theta - true.theta) < abs(off.theta - true.theta) + 1e-9


def test_drawing_compare_without_local_align_measures_at_the_given_outline(lib_dir, rh_img):
    prog = cad_program(lib_dir)
    v = _tools(execute(prog, {"main": rh_img}))["cad"].values
    entry = cadviews.view_entry(prog.resources, "cad")
    view = cadviews.view_for(entry, v["part_number"])
    pose = Pose2D(v["x_px"], v["y_px"], math.radians(v["angle_deg"]), float(entry["px_per_mm"]) * v["scale"])
    poly = cadviews.outline_in_image(view, entry, pose)
    params = {"tolerance_mm": 2.0, "band_mm": 25.0, "work_px": 240, "iterations": 1}
    st = cad_tools.silhouette_compare(FrameImage(rh_img), poly, pose.scale, parse_params(params,
                                      cad_tools.SilhouetteInspect.PARAMS) | {"local_align": False})
    assert "align" not in st and "aligned_outline" not in st and st["iou"] > 0.8


def test_a_flash_blob_is_one_large_extra_region(lib_dir, rh_img):
    import cv2
    prog = cad_program(lib_dir)
    good = _tools(execute(prog, {"main": rh_img}))
    outline = np.array(next(o.points for o in good["cad"].overlays if o.kind == "polygon" and o.style != "info"))
    c = outline.mean(axis=0)
    p = outline[np.argmin(outline[:, 1])]
    flashed = rh_img.copy()
    colour = rh_img[int(c[1]) - 5:int(c[1]) + 5, int(c[0]) - 5:int(c[0]) + 5].reshape(-1, 3).mean(axis=0)
    cv2.ellipse(flashed, (int(p[0]), int(p[1]) - 10), (60, 30), 0, 0, 360, colour.tolist(), -1)
    sil = _tools(execute(prog, {"main": flashed}))["sil"]
    g = good["sil"].values
    assert sil.values["largest_extra_pct"] > g["largest_extra_pct"] + 0.3
    assert sil.values["largest_extra_pct"] <= sil.values["extra_pct"] + 1e-9
