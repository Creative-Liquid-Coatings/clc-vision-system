"""presence.pattern_count: copies of a taught pattern anywhere in the ROI, so clips are found wherever they sit."""
from __future__ import annotations

import base64

import cv2
import numpy as np

from clcvision import engine
from clcvision.model.program import CameraRole, Limits, Program
from clcvision.model.status import ToolStatus
from clcvision.testing.programs import roi_rect, tool

WHOLE = roi_rect(399.5, 299.5, 800, 600)


def clip(angle: float = 0.0) -> np.ndarray:
    """A metal U-nut on a black bracket: bright plate with a dark triangular hole."""
    c = np.full((40, 52), 35, np.uint8)
    cv2.rectangle(c, (6, 8), (45, 31), 215, -1)
    cv2.fillPoly(c, [np.array([[20, 12], [34, 19], [20, 26]], np.int32)], 25)
    if angle:
        m = cv2.getRotationMatrix2D(((c.shape[1] - 1) / 2, (c.shape[0] - 1) / 2), angle, 1.0)
        c = cv2.warpAffine(c, m, (c.shape[1], c.shape[0]), borderValue=35)
    return c


def scene(spots: list[tuple[int, int, float]], seed: int = 5) -> np.ndarray:
    rng = np.random.default_rng(seed)
    img = np.clip(rng.normal(60, 6, (600, 800)), 0, 255).astype(np.uint8)
    for x, y, a in spots:
        c = clip(a)
        h, w = c.shape
        img[y - h // 2:y - h // 2 + h, x - w // 2:x - w // 2 + w] = c
    img[60:100, 600:700] = 220          # a plain label: bright, but not a clip
    img[500:512, 100:300] = 230         # a bright edge highlight
    return img


SPOTS = [(150, 150, 0.0), (420, 330, 6.0), (650, 450, -8.0)]


def program(roi=WHOLE, limits=None, **params) -> Program:
    master = scene(SPOTS)
    x, y = SPOTS[0][:2]
    templ = master[y - 20:y + 20, x - 26:x + 26]
    png = base64.b64encode(cv2.imencode(".png", templ)[1].tobytes()).decode()
    res = {"templates": {"clip_model": {"png_b64": png, "ref_x": 25.5, "ref_y": 19.5, "px_per_mm": 1.0}}}
    model = tool("clip_model", "locate.pattern", roi_rect(x - 0.5, y - 0.5, 52, 40)).model_copy(update={"enabled": False})
    count = tool("clips", "presence.pattern_count", roi, params={"model": "clip_model", **params})
    if limits is not None:
        count = count.model_copy(update={"limits": limits})
    return Program(number=7, name="clips", tools=[model, count], resources=res, cameras=[CameraRole(role="main")])


def clips(prog: Program, img: np.ndarray):
    return {t.tool_id: t for t in engine.execute(prog, {"main": img}).tools}["clips"]


def test_counts_every_copy_wherever_it_sits_and_ignores_other_bright_things():
    res = clips(program(), scene(SPOTS))
    assert res.status == ToolStatus.OK and res.values["count"] == 3
    found = [tuple(float(v) for v in p.split(",")) for p in res.values["positions"].split("; ")]
    for (x, y, _), (fx, fy) in zip(sorted(SPOTS, key=lambda s: s[1]), found):
        assert abs(fx - x) < 3 and abs(fy - y) < 3
    assert res.values["lowest_score"] > 0.8


def test_a_missing_clip_fails_the_taught_count():
    prog = program(limits={"count": Limits(lo=3, hi=3)})
    res = clips(prog, scene(SPOTS[:2]))
    assert res.status == ToolStatus.NG and res.values["count"] == 2


def test_only_copies_inside_the_roi_count():
    res = clips(program(roi=roi_rect(250.0, 200.0, 500.0, 400.0)), scene(SPOTS))
    assert res.values["count"] == 2


def test_a_missing_model_is_an_error_not_a_pass():
    res = clips(program(model=""), scene(SPOTS))
    assert res.status == ToolStatus.ERROR
