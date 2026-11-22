"""inspect.silhouette: good part passes, synthetic short shot is flagged where it is, partial view is reported as
such (not as a short shot), flash, fixture checks, teach of limits."""
import cv2
import numpy as np
import pytest

from clcvision.engine import execute, teach_tool
from clcvision.model.status import ToolStatus
from clcvision.testing.cad import cad_program, cut_corner, image, make_library
from clcvision.testing.programs import program, roi_rect, tool, with_outcome


@pytest.fixture(scope="module")
def lib_dir(tmp_path_factory):
    return make_library(tmp_path_factory.mktemp("cadlib"))


@pytest.fixture(scope="module")
def rh_img():
    return image("rh_good")


@pytest.fixture(scope="module")
def taught(lib_dir, rh_img):
    """Silhouette taught on the OK image: regions that differ on OK parts (dark flange on dark wood, ribs on the
    white crate) become 'not judged' and the limits come from the OK values."""
    prog = cad_program(lib_dir)
    return with_outcome(prog, teach_tool(prog, "sil", [{"main": rh_img}]))


def _tools(result):
    return {t.tool_id: t for t in result.tools}


def _outline(res):
    return np.array(next(o.points for o in res.overlays if o.kind == "polygon" and o.style != "info"))


def test_good_part_matches_the_drawing(taught, rh_img):
    sil = _tools(execute(taught, {"main": rh_img}))["sil"]
    assert sil.status == ToolStatus.OK, sil.message
    assert sil.values["out_of_view_pct"] == 0 and sil.values["missing_pct"] < 0.5 and sil.values["iou"] > 0.8
    assert 0 < sil.values["ignored_pct"] < 20


def test_untaught_good_part_shows_why_teach_matters(lib_dir, rh_img):
    sil = _tools(execute(cad_program(lib_dir), {"main": rh_img}))["sil"]
    assert sil.values["ignored_pct"] == 0 and sil.values["missing_pct"] > 1.0      # dark flange on dark wood


def test_synthetic_short_shot_is_flagged_at_the_cut(taught, rh_img):
    prog = taught
    outline = _outline(_tools(execute(prog, {"main": rh_img}))["cad"])
    bad, far = cut_corner(rh_img, outline)
    t = _tools(execute(prog, {"main": bad}))
    assert t["cad"].status == ToolStatus.OK                                # the locator still finds the part
    sil = t["sil"]
    assert sil.status == ToolStatus.NG and sil.reason in (2, 4), sil.message
    assert sil.values["out_of_view_pct"] == 0
    where = np.array([sil.values["largest_missing_x_px"], sil.values["largest_missing_y_px"]])
    assert np.linalg.norm(where - far) < 80


def test_partial_view_is_not_a_short_shot(lib_dir, rh_img):
    prog = cad_program(lib_dir, params={"search": "full"})
    outline = _outline(_tools(execute(prog, {"main": rh_img}))["cad"])
    shift = int(-outline[:, 0].min() - 0.25 * np.ptp(outline[:, 0]))
    wood = [int(v) for v in np.median(rh_img[:, :300].reshape(-1, 3), axis=0)]
    moved = cv2.warpAffine(rh_img, np.float32([[1, 0, shift], [0, 1, 0]]), (1920, 1080),
                           borderMode=cv2.BORDER_CONSTANT, borderValue=wood)
    t = _tools(execute(prog, {"main": moved}))
    sil = t["sil"]
    if t["cad"].status != ToolStatus.OK:                                    # locator refuses: never a short shot
        assert sil.status != ToolStatus.OK and sil.reason not in (2, 3, 4)
        return
    assert t["cad"].values["visible_pct"] < 95
    assert sil.values["out_of_view_pct"] > 5
    assert sil.status == ToolStatus.NG and sil.reason == 1, sil.message


def test_flash_is_extra_area(lib_dir, rh_img):
    prog = cad_program(lib_dir)
    outline = _outline(_tools(execute(prog, {"main": rh_img}))["cad"])
    c = outline.mean(axis=0)
    p = outline[np.argmin(outline[:, 1])]                                  # top edge point
    flashed = rh_img.copy()
    colour = rh_img[int(c[1]) - 5:int(c[1]) + 5, int(c[0]) - 5:int(c[0]) + 5].reshape(-1, 3).mean(axis=0)
    cv2.ellipse(flashed, (int(p[0]), int(p[1]) - 10), (60, 30), 0, 0, 360, colour.tolist(), -1)
    sil = _tools(execute(prog, {"main": flashed}))["sil"]
    assert sil.values["extra_pct"] > 0.5


def test_needs_a_cad_fixture(rh_img):
    prog = program(tool("sil", "inspect.silhouette", roi_rect(0, 0, 10, 10)), px_per_mm=1.0)
    sil = _tools(execute(prog, {"main": rh_img}))["sil"]
    assert sil.status == ToolStatus.ERROR and sil.reason == 22


def test_teach_limits_from_ok_images(lib_dir, rh_img):
    prog = cad_program(lib_dir)
    out = teach_tool(prog, "sil", [{"main": rh_img}, {"main": cv2.flip(cv2.flip(rh_img, 1), 1)}])
    lim = out.spec.limits
    assert lim["missing_pct"].hi >= 0.5 and lim["extra_pct"].hi >= 0.5 and lim["largest_missing_pct"].hi >= 0.3
    assert out.report["ok_pass"] == 2
    taught = with_outcome(prog, out)
    assert _tools(execute(taught, {"main": rh_img}))["sil"].status == ToolStatus.OK
