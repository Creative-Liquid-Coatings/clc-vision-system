"""Lane OUTLINE3: synthetic locator position noise (turn 1.5 deg, size 2 %, a few px) must not change the outline
check's verdict - good parts stay good, a flash and a short shot stay caught - and the line-up values must show the
noise. A pose far off is "Position off", not flash."""
from __future__ import annotations

import math

import numpy as np
import pytest

from clcvision.engine import execute, teach_tool
from clcvision.model.geometry import Pose2D
from clcvision.model.status import ToolStatus
from clcvision.testing.cad import cad_program, make_library
from clcvision.testing.programs import with_outcome
from clcvision.tools import cad_tools as ct
from clcvision.tools.common import ResultBuilder, ToolFailure
from tests.test_flash_outline import BACK, PART, _paste, drawing_outline, make_scene

NOISE = [(0.0, 0.0, 0.0, 0.0), (1.5, 0.0, 0.0, 0.0), (-1.5, 0.0, 0.0, 0.0), (0.0, 0.02, 0.0, 0.0),
         (0.0, -0.02, 0.0, 0.0), (1.5, 0.02, 3.0, -3.0), (-1.5, -0.02, -3.0, 3.0)]


@pytest.fixture(scope="module")
def lib_dir(tmp_path_factory):
    return make_library(tmp_path_factory.mktemp("outline3lib"))


@pytest.fixture(scope="module")
def outline(lib_dir):
    return drawing_outline(lib_dir)


@pytest.fixture(scope="module")
def taught(lib_dir, outline):
    prog = cad_program(lib_dir)
    out = teach_tool(prog, "sil", [{"main": make_scene(outline, s)} for s in range(5)])
    return with_outcome(prog, out)


def _located(prog, img):
    cad = {t.tool_id: t for t in execute(prog, {"main": img}).tools}["cad"]
    return cad.pose, cad.values["part_number"]


def _noisy(p, d):
    deg, sc, dx, dy = d
    return Pose2D(p.x + dx, p.y + dy, p.theta + math.radians(deg), p.scale * (1.0 + sc))


def _run(prog, img, pose, part, **params):
    """The outline check's good-part judgement at this locator pose: (status, reason, values)."""
    spec = prog.tool("sil").model_copy(deep=True)
    spec.params = {**(spec.params or {}), **params}
    st = ct.observe_silhouette(prog.resources, spec, img, part, pose)
    tool = ct.SilhouetteInspect(spec)
    out = ResultBuilder(spec)
    try:
        tool._good_part(st, st["_pose"], ct.good_outline_ref(prog.resources, "sil", part), st["_params"], out, pose,
                        st["_recheck"])
    except ToolFailure as exc:
        return exc.status, exc.reason, out.values
    fails = [f for f in tool.judge(out.values, tool.effective_limits()) if f[0] in (15, 16)]
    return (ToolStatus.NG if fails else ToolStatus.OK), (fails[0][0] if fails else 0), out.values


def test_good_parts_stay_good_under_locator_noise(taught, outline):
    for seed in (91, 92):
        img = make_scene(outline, seed)
        pose, part = _located(taught, img)
        lined = []
        for d in NOISE:
            status, _r, v = _run(taught, img, _noisy(pose, d), part)
            assert status == ToolStatus.OK, (d, v.get("flash_mm2"), v.get("short_mm2"))
            lined.append((d[0] + v["good_corr_deg"], (1 + d[1]) * (1 + v["good_corr_scale_pct"] / 100)))
        th = [a for a, _ in lined]
        sc = [b for _, b in lined]
        assert max(th) - min(th) < 0.6, th                        # the noise was 3 deg wide
        assert max(sc) - min(sc) < 0.012, sc                      # ... and 4 %


def test_the_line_up_values_show_the_noise(taught, outline):
    img = make_scene(outline, 93)
    pose, part = _located(taught, img)
    _s, _r, v0 = _run(taught, img, pose, part)
    for d in ((1.5, 0.0, 0.0, 0.0), (-1.5, 0.0, 0.0, 0.0), (0.0, 0.02, 0.0, 0.0)):
        _s, _r, v = _run(taught, img, _noisy(pose, d), part)
        assert abs(v["good_corr_deg"] - v0["good_corr_deg"] + d[0]) < 0.3, v["good_corr_deg"]
        expect = 100.0 * ((1 + v0["good_corr_scale_pct"] / 100) / (1.0 + d[1]) - 1.0)
        assert abs(v["good_corr_scale_pct"] - expect) < 0.5, v["good_corr_scale_pct"]
        assert v["good_corr_mm"] > 3.0


@pytest.mark.parametrize("kind", ["flash", "short"])
def test_a_flash_and_a_short_shot_stay_caught_under_locator_noise(taught, outline, kind):
    base = make_scene(outline, 94)
    c = outline[int(np.argmax(outline[:, 1]))]                    # the lowest corner of the outline
    if kind == "flash":
        img = _paste(base, (c[0], c[1] + 4), (40, 12), PART)    # sticks out ~16 px (inside the 25 mm band)
    else:
        img = _paste(base, (c[0], c[1] - 20), (60, 40), BACK)
    pose, part = _located(taught, img)
    for d in NOISE:
        status, reason, v = _run(taught, img, _noisy(pose, d), part)
        assert status == ToolStatus.NG and reason == (15 if kind == "flash" else 16), (d, v.get(f"{kind}_mm2"))


def test_a_far_off_pose_is_position_off(taught, outline):
    img = make_scene(outline, 95)
    pose, part = _located(taught, img)
    status, reason, v = _run(taught, img, _noisy(pose, (5.5, 0.07, 0.0, 0.0)), part)
    assert status == ToolStatus.NG and reason == ct.R_POSE_OFF
    assert "flash_mm2" not in v
    sil = {t.tool_id: t for t in execute(taught, {"main": img}).tools}["sil"]
    assert sil.status == ToolStatus.OK, sil.message
    assert {"good_corr_deg", "good_corr_scale_pct", "good_corr_mm", "flash_recheck_mm2"} <= set(sil.values)
    assert sil.values["flash_recheck_mm2"] == 0.0
