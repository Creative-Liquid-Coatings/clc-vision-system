"""surface.scratch / surface.spots / surface.variation through the engine: registration, run, judge, overlays,
exclusions, teach (lane DEFECT)."""
import numpy as np
import pytest

from clcvision.engine import catalog, execute, teach
from clcvision.engine import teach_tool
from clcvision.model.status import ToolStatus, TotalStatus
from clcvision.testing.programs import program, roi_rect, run_tool, tool, with_outcome
from clcvision.testing.synth import Defect, make_part_image
from clcvision.tools.surface import exclusion_rects, place_words, teach_surface_variation
from clcvision.tools.common import ParamError
from tests.fixtures.defects import surfaces as S

PPM = 4.0   # run_tool / program default scale (px per mm)


def _surface(seed: int = 0, w: int = 640, h: int = 480) -> np.ndarray:
    return S.make_surface(w, h, seed=seed, grain=3.0, gradient=30.0, noise=2.0)


def _scratched(seed: int = 0) -> np.ndarray:
    img = _surface(seed)
    S.scratch(img, 300.0, 220.0, 25.0, 120.0, 2.0, -30.0)        # 30 mm long dark scratch near the middle
    return S.quantize(img)


# ------------------------------------------------------------------------------------------------ catalog
def test_registered_in_defect_group_with_descriptions():
    types = {t["type"]: t for t in catalog.tool_types()}
    for name in ("surface.scratch", "surface.spots", "surface.variation"):
        assert name in types, name
        assert types[name]["category"] == "defect"
        assert types[name]["label"] and len(types[name]["description"]) > 20


# ---------------------------------------------------------------------------------------- surface.scratch
def test_scratch_found_outlined_and_explained():
    spec = tool("scr", "surface.scratch", roi_rect(80, 60, 140, 100))
    res = run_tool(_scratched(), spec)
    assert res.status == ToolStatus.NG and res.reason == 1, res.message
    assert res.values["count"] == 1
    assert 25.0 < res.values["longest_mm"] < 36.0                 # 120 px drawn = 30 mm at 4 px/mm
    assert "scratch" in res.message and "mm" in res.message and "px)" in res.message
    outlines = [o for o in res.overlays if o.label.startswith("scratch")]
    assert len(outlines) == 1
    pts = np.asarray(outlines[0].points)
    assert abs(pts[:, 0].mean() - 300) < 12 and abs(pts[:, 1].mean() - 220) < 12


def test_clean_surface_passes():
    spec = tool("scr", "surface.scratch", roi_rect(80, 60, 140, 100))
    for seed in range(3):
        res = run_tool(S.quantize(_surface(seed + 50)), spec)
        assert res.status == ToolStatus.OK, res.message
        assert res.values["count"] == 0 and res.values["where"] == ""


def test_exclusion_area_hides_the_scratch():
    spec = tool("scr", "surface.scratch", roi_rect(80, 60, 140, 100),
                params={"exclude_rects_mm": [75.0, 55.0, 45.0, 30.0]})     # covers the scratch (300, 220 px)
    res = run_tool(_scratched(), spec)
    assert res.status == ToolStatus.OK, res.message
    assert any(o.label == "not inspected" for o in res.overlays)


def test_exclusion_list_must_be_groups_of_four():
    with pytest.raises(ParamError):
        exclusion_rects([1.0, 2.0, 3.0])
    with pytest.raises(ParamError):
        exclusion_rects([1.0, 2.0, 0.0, 3.0])
    spec = tool("scr", "surface.scratch", roi_rect(80, 60, 140, 100), params={"exclude_rects_mm": [1.0, 2.0, 3.0]})
    res = run_tool(_scratched(), spec)
    assert res.status != ToolStatus.OK


def test_polarity_filter_and_min_length():
    light_only = tool("scr", "surface.scratch", roi_rect(80, 60, 140, 100), params={"polarity": "light"})
    assert run_tool(_scratched(), light_only).status == ToolStatus.OK        # the scratch is dark
    longer = tool("scr", "surface.scratch", roi_rect(80, 60, 140, 100), params={"min_length_mm": 40.0})
    assert run_tool(_scratched(), longer).status == ToolStatus.OK            # 30 mm < 40 mm


# ------------------------------------------------------------------------------------------ surface.spots
def test_spots_found_and_measured():
    img = _surface(1)
    S.spot(img, 200.0, 150.0, 5.0, -40.0)
    S.spot(img, 420.0, 300.0, 3.0, 40.0)
    spec = tool("spt", "surface.spots", roi_rect(80, 60, 140, 100))
    res = run_tool(S.quantize(img), spec)
    assert res.status == ToolStatus.NG and res.values["count"] == 2, res.message
    assert 3.0 < res.values["largest_area_mm2"] < 8.0              # r 5 px disc ~ 79 px2 ~ 4.9 mm2
    assert "spot" in res.message
    assert len([o for o in res.overlays if o.label.startswith("spot")]) == 2


def test_spots_include_stains_on_colour():
    img = S.make_surface(640, 480, seed=2, color=True, grain=3.0, gradient=20.0, noise=2.0)
    S.stain(img, 320.0, 240.0, 30.0, (-14.0, -4.0, 16.0))
    spec = tool("spt", "surface.spots", roi_rect(80, 60, 140, 100))
    res = run_tool(S.quantize(img), spec)
    assert res.status == ToolStatus.NG and "stain" in res.message, res.message
    only_spots = tool("spt", "surface.spots", roi_rect(80, 60, 140, 100), params={"include": ["spot"]})
    assert run_tool(S.quantize(img), only_spots).status == ToolStatus.OK


# -------------------------------------------------------------------------------------- surface.variation
@pytest.fixture(scope="module")
def taught_variation():
    loc = tool("loc", "locate.pattern", roi_rect(80, 60, 70, 50))
    var = tool("surf", "surface.variation", roi_rect(0, 0, 50, 30), fixture="loc")
    prog = program(loc, var)
    master = make_part_image(640, 480, px_per_mm=PPM, center=(320, 240), seed=1)
    prog = with_outcome(prog, teach_tool(prog, "loc", [{"main": master.image}]))
    oks = [{"main": make_part_image(640, 480, px_per_mm=PPM, center=(320 + i, 240 - i), angle_deg=i * 0.7,
                                    seed=20 + i).image} for i in range(5)]
    mp = pytest.MonkeyPatch()
    mp.setitem(teach.TEACHERS, "surface.variation", teach_surface_variation)   # engine registration: lead's edit
    try:
        outcome = teach_tool(prog, "surf", oks)
    finally:
        mp.undo()
    return with_outcome(prog, outcome), outcome


def test_variation_teach_stores_model_and_limits(taught_variation):
    prog, outcome = taught_variation
    assert "surf" in outcome.resources["surface_models"]
    assert outcome.spec.limits["count"].hi == 0.0
    assert outcome.report["ok_pass"] == 5, outcome.report


def test_variation_good_passes_defect_fails_at_the_right_place(taught_variation):
    prog, _ = taught_variation
    good = make_part_image(640, 480, px_per_mm=PPM, center=(305.5, 251.2), angle_deg=-6.0, seed=40).image
    ex = execute(prog, {"main": good})
    assert ex.total == TotalStatus.OK, ex.tools[1].message
    bad = make_part_image(640, 480, px_per_mm=PPM, center=(305.5, 251.2), angle_deg=-6.0, seed=41,
                          defect=Defect(8.0, -2.0, 1.5, -45.0)).image
    ex = execute(prog, {"main": bad})
    res = ex.tools[1]
    assert res.status == ToolStatus.NG and res.reason == 1, res.message
    assert res.values["count"] >= 1 and "deviation" in res.message
    outlines = [o for o in res.overlays if o.label.startswith(("darker", "lighter"))]
    assert outlines
    pts = np.asarray(outlines[0].points)
    exp = ex.poses["loc"].apply([[8.0, -2.0]])[0]
    assert abs(pts[:, 0].mean() - exp[0]) < 8 and abs(pts[:, 1].mean() - exp[1]) < 8


def test_variation_not_taught_is_error():
    img = make_part_image(seed=1).image
    res = run_tool(img, tool("s", "surface.variation", roi_rect(80, 60, 20, 10)))
    assert res.status == ToolStatus.ERROR and res.reason == 94


def test_place_words():
    box = (0, 0, 300, 300)
    assert place_words(10, 10, box) == "upper left"
    assert place_words(150, 150, box) == "centre"
    assert place_words(290, 150, box) == "middle right"
    assert place_words(150, 290, box) == "lower middle"
