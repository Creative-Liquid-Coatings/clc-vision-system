"""Program option fast_locator (lane SPEED2, 2026-11-25): big locator templates refine on the pyramid level where the
template is at most ~1 MP, then one sub-pixel look on the full picture. On for new programs, off (absent) for programs
saved before - those find exactly what they found before."""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest

from clcvision.model.program import Program
from clcvision.tools.matching import FAST_MAX_PIXELS, PatternModel
from clcvision.tools.options import (
    FAST_LOCATOR,
    HELP,
    fast_locator,
    new_program_options,
    with_new_program_options,
)

STATIC = Path(__file__).resolve().parents[1] / "clcvision" / "web" / "static" / "studio"


def _scene(w: int, h: int, seed: int = 3) -> np.ndarray:
    rng = np.random.default_rng(seed)
    img = cv2.GaussianBlur(rng.integers(0, 256, (h, w)).astype(np.uint8), (0, 0), 3.0)
    img = cv2.normalize(img, None, 0, 255, cv2.NORM_MINMAX)
    for k in range(40):                                   # some edges and blobs to lock onto
        x, y = int(rng.integers(0, w - 80)), int(rng.integers(0, h - 80))
        cv2.rectangle(img, (x, y), (x + int(rng.integers(20, 80)), y + int(rng.integers(20, 80))), int(rng.integers(0, 256)), -1)
    return img


def _shifted(img: np.ndarray, dx: float, dy: float, angle: float) -> np.ndarray:
    h, w = img.shape
    m = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), angle, 1.0)
    m[:, 2] += (dx, dy)
    return cv2.warpAffine(img, m, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)


def test_option_is_absent_for_existing_programs_and_on_for_new_ones():
    assert fast_locator(None) is False and fast_locator({}) is False
    assert fast_locator({"options": {FAST_LOCATOR: "yes"}}) is False          # only a real true switches it on
    assert fast_locator({"options": {FAST_LOCATOR: True}}) is True
    assert new_program_options() == {FAST_LOCATOR: True}
    res = with_new_program_options({"cad": {"x": 1}, "options": {FAST_LOCATOR: False, "other": 2}})
    assert res == {"cad": {"x": 1}, "options": {FAST_LOCATOR: False, "other": 2}}   # an explicit choice is kept
    assert with_new_program_options() == {"options": {FAST_LOCATOR: True}}
    assert HELP[FAST_LOCATOR]
    prog = Program(number=5, name="old")
    assert fast_locator(prog.resources) is False


def test_studio_new_programs_start_with_the_fast_locator_and_show_one_line_of_help():
    js = (STATIC / "studio.js").read_text(encoding="utf-8")
    assert "options: { fast_locator: true }" in js
    dialogs = (STATIC / "dialogs.js").read_text(encoding="utf-8")
    assert 'field("Fast locator"' in dialogs and "fast_locator" in dialogs


def test_small_templates_are_found_exactly_as_before():
    scene = _scene(900, 700)
    templ = scene[200:500, 250:650].copy()                 # 0.12 MP: always refined at full size
    img = _shifted(scene, 3.4, -2.2, 1.3)
    slow = PatternModel(templ, None, (200.0, 150.0), 5.0)
    fast = PatternModel(templ, None, (200.0, 150.0), 5.0, fast=True)
    assert fast.refine_level == 0
    assert fast.find(img, 1) == slow.find(img, 1)


@pytest.mark.parametrize("dx,dy,angle", [(4.3, -3.6, 0.0), (-7.75, 5.2, 1.7), (2.1, 9.4, -3.2)])
def test_big_templates_refine_on_a_reduced_level_within_a_tenth_of_a_pixel(dx, dy, angle):
    scene = _scene(1700, 1300)
    templ = scene[100:1200, 150:1550].copy()               # 1400 x 1100 = 1.54 MP
    assert templ.size > FAST_MAX_PIXELS
    img = _shifted(scene, dx, dy, angle)
    ref = (700.0, 550.0)
    slow = PatternModel(templ, None, ref, 5.0).find(img, 1)
    fast_model = PatternModel(templ, None, ref, 5.0, fast=True)
    assert fast_model.refine_level == 1 and fast_model.levels[1].templ.size <= FAST_MAX_PIXELS
    fast = fast_model.find(img, 1)
    assert slow and fast
    s, f = slow[0], fast[0]
    assert abs(f.x - s.x) <= 0.1 and abs(f.y - s.y) <= 0.1, (s, f)
    assert abs(f.angle_deg - s.angle_deg) <= 0.05, (s, f)
    assert abs(f.score - s.score) <= 0.01, (s, f)           # the score is still the full-size correlation


def test_the_locate_tool_reads_the_program_option(monkeypatch):
    from clcvision.engine import execute, teach_tool
    from clcvision.testing.programs import program, roi_rect, tool, with_outcome
    from clcvision.testing.synth import make_part_image
    from clcvision.tools import locate

    master = make_part_image(640, 480, px_per_mm=4.0, center=(320.0, 240.0), seed=1)
    prog = program(tool("loc", "locate.pattern", roi_rect(80, 60, 70, 50)))
    prog = with_outcome(prog, teach_tool(prog, "loc", [{"main": master.image}]))
    seen: list[bool] = []
    real = locate.pattern_model

    def spy(res, px_per_mm, angle_range, levels, fast=False):
        seen.append(fast)
        return real(res, px_per_mm, angle_range, levels, fast=fast)

    monkeypatch.setattr(locate, "pattern_model", spy)
    old = execute(prog, {"main": master.image})
    new_prog = prog.model_copy(update={"resources": with_new_program_options(prog.resources)})
    new = execute(new_prog, {"main": master.image})
    assert seen == [False, True]
    # a small template is refined at full size either way: the same pose
    assert old.tools[0].values["x_px"] == new.tools[0].values["x_px"]
    assert old.tools[0].values["y_px"] == new.tools[0].values["y_px"]
