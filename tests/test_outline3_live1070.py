"""Lane OUTLINE3: the outline check must not call the locator's position noise "flash".

Live case (No.102 rev 1, 2026-11-26): result #1070 was NG "Extra material (flash?) 2760 mm2 at the lower left corner"
on the same untouched good part that read 0 mm2 a trigger before (#1138 the same later). The locator jumps between
poses ~1.4 deg / 2.5 % apart on the static part; the part is separated from the background starting from the drawing
at that pose, and at the drawing's lower-left tip the search band runs to the crop's edge, where nothing anchors the
background: at #1070's pose the dark cabinet post next to the tip was taken for part, 0.5 px away (#1077's pose, same
picture) it was not. The fix: extra material over the limit that reaches the crop's edge is checked again with the
part separated where the taught good outline lines up with it; only what both see counts.

Fixture: a full-resolution crop of #1070's overview (x 540-1350, y 280-920 of 1920 x 1080 - every pixel the check
uses), the program's CAD view and taught good outline (16#D78F8D42) and the live locator poses of #1069 / #1070 /
#1077 moved by the crop offset."""
from __future__ import annotations

import json
import math
from pathlib import Path

import cv2
import pytest

from clcvision.model.geometry import Pose2D
from clcvision.model.program import ToolSpec
from clcvision.model.status import ToolStatus
from clcvision.tools import cad_tools as ct
from clcvision.tools.common import ResultBuilder, ToolFailure

HERE = Path(__file__).resolve().parent / "fixtures" / "outline3"
PART = "PT01356769"


@pytest.fixture(scope="module")
def live():
    doc = json.loads((HERE / "no102_outline.json").read_text(encoding="utf-8"))
    img = cv2.imread(str(HERE / "no102_1070_crop.png"), cv2.IMREAD_COLOR)
    assert img is not None and img.shape == (640, 810, 3)
    return doc, img


def _spec(doc, **params):
    t = doc["tool"]
    return ToolSpec.model_validate({"id": t["id"], "type": "inspect.silhouette", "fixture": t["fixture"],
                                    "params": {**t["params"], **params}, "limits": t["limits"]})


def _pose(doc, rid, dx=0.0, dy=0.0, ddeg=0.0, dscale=0.0):
    p = doc["poses"][str(rid)]
    x0, y0 = doc["crop"][:2]
    return Pose2D(p["x"] - x0 + dx, p["y"] - y0 + dy, math.radians(p["theta_deg"] + ddeg),
                  p["px_per_mm"] * (1.0 + dscale))


def _run(doc, img, pose, **params):
    """The outline check's good-part judgement at this locator pose: (status, reason, values)."""
    spec = _spec(doc, **params)
    res = doc["resources"]
    st = ct.observe_silhouette(res, spec, img, PART, pose)
    tool = ct.SilhouetteInspect(spec)
    out = ResultBuilder(spec)
    try:
        tool._good_part(st, st["_pose"], ct.good_outline_ref(res, spec.id, PART), st["_params"], out, pose,
                        st["_recheck"])
    except ToolFailure as exc:
        return exc.status, exc.reason, out.values
    # only the good-part values are measured here (the drawing values are not set: their checks would say "not
    # measured"); 15 / 16 = flash_mm2 / short_mm2
    fails = [f for f in tool.judge(out.values, tool.effective_limits()) if f[0] in (15, 16)]
    return (ToolStatus.NG if fails else ToolStatus.OK), (fails[0][0] if fails else 0), out.values


def test_the_live_false_ng_reproduces_without_the_recheck(live):
    doc, img = live
    lim = doc["tool"]["limits"]["flash_mm2"]["hi"]
    status, reason, v = _run(doc, img, _pose(doc, 1070), good_recheck=False)
    assert status == ToolStatus.NG and reason == 15                    # "Against the good part: Extra material"
    assert v["flash_mm2"] > 10 * lim and v["flash_where"] == "at the lower left corner"   # 2760 mm2, as live
    status, _r, v = _run(doc, img, _pose(doc, 1077), good_recheck=False)   # the same picture, 0.5 px away
    assert status == ToolStatus.OK and v["flash_mm2"] == 0.0


@pytest.mark.parametrize("rid", [1069, 1070, 1077])
def test_with_the_recheck_every_live_pose_reads_good(live, rid):
    doc, img = live
    lim = doc["tool"]["limits"]
    status, _r, v = _run(doc, img, _pose(doc, rid))
    assert status == ToolStatus.OK
    assert v["flash_mm2"] < 0.5 * lim["flash_mm2"]["hi"] and v["short_mm2"] < 0.5 * lim["short_mm2"]["hi"]
    if rid == 1070:
        assert v["flash_recheck_mm2"] > 2000.0                     # the first reading is kept as a value
    else:
        assert v["flash_recheck_mm2"] == 0.0                       # nothing over the limit: no second separation


def test_noisy_locator_poses_read_good(live):
    """The locator's noise on this static part, and more: +-3 px, +-1.5 deg, +-2 % around #1070's pose."""
    doc, img = live
    for d in ((0, 0, 1.5, 0), (0, 0, -1.5, 0), (0, 0, 0, 0.02), (0, 0, 0, -0.02), (3, -3, 1.5, 0.02),
              (-3, 3, -1.5, -0.02), (2.0, 0, 0.7, 0.01), (0, 2.0, -0.7, -0.01)):
        status, _r, v = _run(doc, img, _pose(doc, 1070, *d))
        assert status == ToolStatus.OK, (d, v.get("flash_mm2"), v.get("flash_recheck_mm2"))


def test_the_line_up_shows_the_locator_noise(live):
    doc, img = live
    lined = []
    for rid in (1069, 1070, 1077):
        _s, _r, v = _run(doc, img, _pose(doc, rid))
        located = _pose(doc, rid)
        lined.append((math.degrees(located.theta) + v["good_corr_deg"], located.scale * (1 + v["good_corr_scale_pct"] / 100)))
        assert v["good_corr_mm"] < 15.0 and 0.5 < v["good_fit_mm"] < 3.0
    th = [a for a, _ in lined]
    sc = [b for _, b in lined]
    assert max(th) - min(th) < 0.5                                 # the locator said 2.40 .. 3.78 deg
    assert (max(sc) - min(sc)) / sc[0] < 0.008                     # ... and px/mm 1.4315 .. 1.4597 (2 %)


@pytest.fixture(scope="module")
def live1138():
    img = cv2.imread(str(HERE / "no102_1138_crop.png"), cv2.IMREAD_COLOR)
    assert img is not None and img.shape == (640, 810, 3)
    return img


def test_the_second_live_false_ng_short_at_the_upper_right(live, live1138):
    """#1138 (50-trigger run, 05:5x): NG "Material missing (short shot?) 473 mm2 at the upper right corner" on the
    same good part, at the locator's pose 2.28 deg / px/mm 1.433 (its other poses: 3.6 deg / 1.46)."""
    doc, _img = live
    lim = doc["tool"]["limits"]["short_mm2"]["hi"]
    status, reason, v = _run(doc, live1138, _pose(doc, 1138), good_recheck=False)
    assert status == ToolStatus.NG and reason == 16 and v["short_mm2"] > 2 * lim
    assert v["short_where"] == "at the upper right corner"
    status, _r, v = _run(doc, live1138, _pose(doc, 1138))
    assert status == ToolStatus.OK, v.get("short_mm2")
    assert v["short_recheck_mm2"] > 2 * lim and v["short_mm2"] < 0.5 * lim


def test_a_far_off_position_is_said_plainly_not_called_flash(live):
    doc, img = live
    status, reason, v = _run(doc, img, _pose(doc, 1070, 40.0, -25.0, 9.0, 0.12))
    assert status == ToolStatus.NG and reason == ct.R_POSE_OFF
    assert ct.SilhouetteInspect.default_reasons()[ct.R_POSE_OFF][0] == "Position off"
    assert "flash_mm2" not in v                                    # not judged as flash / short shot
