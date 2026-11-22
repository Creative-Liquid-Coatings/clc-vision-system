"""locate.cad on real captures (original station's Half Dome samples): hand, pose vs the recorded drawing pose,
fixture for downstream tools, hint search, wrong hand, not taught, teach with a pose hint."""
import time

import numpy as np
import pytest

from clcvision.engine import execute, teach_tool
from clcvision.model.status import ToolStatus
from clcvision.testing.cad import (
    LH,
    RH,
    cad_program,
    image,
    make_library,
    polygon_iou,
    poses,
)
from clcvision.testing.programs import with_outcome
from clcvision.tools.base import create
from clcvision.tools.common import TOOL_CLASSES


@pytest.fixture(scope="module")
def lib_dir(tmp_path_factory):
    return make_library(tmp_path_factory.mktemp("cadlib"))


@pytest.fixture(scope="module")
def rh_img():
    return image("rh_good")


@pytest.fixture(scope="module")
def lh_img():
    return image("lh_good")


def _cad(result):
    return next(t for t in result.tools if t.tool_id == "cad")


def _outline(res):
    return np.array(next(o.points for o in res.overlays if o.kind == "polygon" and o.style != "info"))


def test_finds_right_hand_part_where_the_original_did(lib_dir, rh_img):
    res = _cad(execute(cad_program(lib_dir, silhouette=False), {"main": rh_img}))
    assert res.status == ToolStatus.OK, res.message
    assert res.values["part_number"] == RH and res.values["hand"] == "RH"
    assert res.values["score"] > 0.7 and res.values["contrast"] > 0.7 and res.values["hand_margin"] > 0.05
    assert abs(res.values["angle_deg"]) < 2 and abs(res.values["scale"] - 1) < 0.03
    recorded = np.array(poses()["rh_good"]["part_polygon_pct"]) * [19.2, 10.8]
    assert polygon_iou(_outline(res), recorded) > 0.95
    assert res.pose is not None and res.pose.x == pytest.approx(res.values["x_px"])


def test_tells_left_from_right_hand(lib_dir, lh_img):
    res = _cad(execute(cad_program(lib_dir, silhouette=False), {"main": lh_img}))
    assert res.status == ToolStatus.OK, res.message
    assert res.values["hand"] == "LH" and res.values["part_number"] == LH and res.values["hand_margin"] > 0.05
    recorded = np.array(poses()["lh_good"]["part_polygon_pct"]) * [19.2, 10.8]
    assert polygon_iou(_outline(res), recorded) > 0.85


def test_wrong_hand_is_ng_with_its_own_reason(lib_dir, lh_img):
    res = _cad(execute(cad_program(lib_dir, params={"expected_part": RH}, silhouette=False), {"main": lh_img}))
    assert res.status == ToolStatus.NG and res.reason == 21 and "LH" in res.message
    assert res.values["hand"] == "LH"


def test_pose_hint_is_faster_and_agrees(lib_dir, rh_img):
    full = cad_program(lib_dir, params={"search": "full"}, silhouette=False)
    cold = _cad(execute(full, {"main": rh_img}))
    hint = {"x": cold.values["x_px"] + 15, "y": cold.values["y_px"] - 10, "angle_deg": 2.0, "scale": 1.0}
    prog = cad_program(lib_dir, params={"search": "hint"}, hint=hint, silhouette=False)
    spec = prog.tool("cad")
    from clcvision.testing.programs import context
    ctx = context(rh_img, spec, px_per_mm=1.0, resources=prog.resources)
    create(spec).run(ctx)                                                 # warm caches
    t = time.perf_counter()
    res = create(spec).run(ctx)
    took = time.perf_counter() - t
    assert res.status == ToolStatus.OK and res.values["search"] == "hint"
    assert abs(res.values["x_px"] - cold.values["x_px"]) < 2 and abs(res.values["y_px"] - cold.values["y_px"]) < 2
    assert took < 1.0


def test_hint_mode_reports_not_found_when_the_part_is_elsewhere(lib_dir, rh_img):
    prog = cad_program(lib_dir, params={"search": "hint"}, hint={"x": 300, "y": 200, "angle_deg": 0, "scale": 1},
                       silhouette=False)
    res = _cad(execute(prog, {"main": rh_img}))
    assert res.status == ToolStatus.NG and res.reason in (1, 2)


def test_not_taught_and_schema(lib_dir, rh_img):
    prog = cad_program(lib_dir, silhouette=False)
    prog = prog.model_copy(update={"resources": {"cad": prog.resources["cad"]}})
    res = _cad(execute(prog, {"main": rh_img}))
    assert res.status == ToolStatus.ERROR and res.reason == 94
    d = TOOL_CLASSES["locate.cad"].describe()
    assert d["provides_pose"] and d["category"] == "locate"
    assert {"score", "hand", "part_number", "x_px", "angle_deg", "scale"} <= {v["name"] for v in d["values"]}
    assert TOOL_CLASSES["inspect.silhouette"].describe()["category"] == "defect"


def test_drawing_is_on_the_overlay(lib_dir, rh_img):
    res = _cad(execute(cad_program(lib_dir, silhouette=False), {"main": rh_img}))
    labels = [o.label for o in res.overlays]
    assert any(label.startswith(RH) for label in labels) and "holes" in labels


def test_teach_with_pose_hint(lib_dir, rh_img):
    prog = cad_program(lib_dir, silhouette=False)
    res = dict(prog.resources)
    res.pop("cad_views")
    res["cad"] = {**res["cad"], "pose_hints": {RH: poses()["rh_good"]["cad_pose"]}}
    prog = prog.model_copy(update={"resources": res})
    out = teach_tool(prog, "cad", [{"main": rh_img}])
    entry = out.resources["cad_views"]["cad"]
    assert [v["hand"] for v in entry["views"]] == ["RH", "LH"]
    assert entry["hint"] is not None and out.report["cad"]["pose_from"].startswith("pose hint")
    assert out.report["ok_pass"] == 1 and out.spec.limits["score"].lo >= 0.4
    taught = with_outcome(prog, out)
    found = _cad(execute(taught, {"main": rh_img}))
    assert found.status == ToolStatus.OK and found.values["search"] == "hint" and found.values["hand"] == "RH"
    recorded = np.array(poses()["rh_good"]["part_polygon_pct"]) * [19.2, 10.8]
    assert polygon_iou(_outline(found), recorded) > 0.95


def test_teach_needs_an_roi_round_the_part(lib_dir, rh_img):
    from clcvision.engine import TeachError
    from clcvision.testing.programs import roi_rect
    prog = cad_program(lib_dir, silhouette=False)
    spec = prog.tool("cad").model_copy(update={"roi": roi_rect(960, 540, 1920, 1080)})
    prog = prog.model_copy(update={"tools": [spec]})
    with pytest.raises(TeachError, match="ROI"):
        teach_tool(prog, "cad", [{"main": rh_img}])


def test_teach_refuses_a_drawing_that_does_not_line_up(lib_dir, rh_img):
    """A wrong view must not be taught with lowered limits: the CAD-only search on a cluttered bench, or a wrong
    pose hint, is refused with an actionable message instead."""
    from clcvision.engine import TeachError
    prog = cad_program(lib_dir, silhouette=False)
    res = dict(prog.resources)
    res.pop("cad_views")
    wrong = dict(poses()["rh_good"]["cad_pose"])
    wrong["rvec"] = [wrong["rvec"][0] + 1.2, wrong["rvec"][1] - 0.9, wrong["rvec"][2]]      # a very different view
    res["cad"] = {**res["cad"], "pose_hints": {RH: wrong}}
    prog = prog.model_copy(update={"resources": res})
    with pytest.raises(TeachError, match="pose hint|line up|fits the part poorly"):
        teach_tool(prog, "cad", [{"main": rh_img}])
