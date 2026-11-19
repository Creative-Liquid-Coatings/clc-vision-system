"""render_overlays and tool_types (the UI catalogue)."""
import numpy as np

from clcvision.engine import TEACHABLE_TYPES, execute, render_overlays, tool_types
from clcvision.model.results import Overlay, ToolResult
from clcvision.model.status import ToolStatus, TotalStatus
from clcvision.testing.programs import program, roi_rect, tool
from clcvision.testing.synth import make_part_image


def test_render_draws_by_status_without_touching_input():
    image = make_part_image(seed=1).image
    before = image.copy()
    ex = execute(program(tool("hole", "presence.area", roi_rect(95, 66, 12, 12), params={"mode": "dark"})),
                 {"main": image})
    out = render_overlays(image, ex.tools, ex)
    assert out.shape == (480, 640, 3) and out.dtype == np.uint8
    assert np.array_equal(image, before)
    green = (out[:, :, 1] > 150) & (out[:, :, 0] < 120) & (out[:, :, 2] < 120)
    assert green[40:].any()                                        # OK ROI drawn green
    assert (out[:10, :, 1] > 100).all()                            # green OK banner


def test_render_mono16_ng_error_and_styles():
    image = (np.full((100, 120), 30000, np.uint16))
    results = [
        ToolResult("a", ToolStatus.NG, overlays=[Overlay("polygon", [[10, 10], [50, 10], [50, 50]], "a")]),
        ToolResult("b", ToolStatus.ERROR, overlays=[Overlay("circle", [[80, 60], [90, 60]]),
                                                    Overlay("point", [[80, 60]], style="warn"),
                                                    Overlay("line", [[0, 0], [1e9, 1e9]]),
                                                    Overlay("polygon", [[float("nan"), 1], [2, 3]])]),
    ]
    out = render_overlays(image, results, TotalStatus.NOT_EVALUATED)
    red = (out[:, :, 2] > 180) & (out[:, :, 1] < 80)
    magenta = (out[:, :, 0] > 180) & (out[:, :, 2] > 180) & (out[:, :, 1] < 80)
    assert red[30:].any() and magenta.any()


def test_tool_types_schema_complete():
    types = tool_types()
    names = {t["type"] for t in types}
    assert {"locate.pattern", "locate.blob", "presence.area", "presence.blob_count", "edge.position", "edge.width",
            "measure.circle", "color.id", "color.area", "code.read", "compare.template", "quality.image"} <= names
    for t in types:
        if t["category"] == "other":
            continue
        assert t["label"] and t["description"] and t["roi_shapes"] and t["teachable"] == (t["type"] in TEACHABLE_TYPES)
        assert t["values"], t["type"]
        for p in t["params"]:
            assert p["name"] and p["type"] and p["description"] and "default" in p
            if p["type"] == "enum":
                assert p["default"] in p["choices"]
        for v in t["values"]:
            assert v["name"] and "unit" in v and v["description"]
        codes = {r["code"] for r in t["reasons"]}
        assert set(range(90, 100)) <= codes and all(r["text"] and r["action"] for r in t["reasons"])
    pattern = next(t for t in types if t["type"] == "locate.pattern")
    assert pattern["provides_pose"] and pattern["default_limits"]["score"]["lo"] == 0.6
