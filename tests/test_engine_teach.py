"""teach_tool: round trips (teach on OK -> OK passes, NG fails), reports, warnings and refusals."""
import pytest

from clcvision.engine import TeachError, execute, teach_tool
from clcvision.engine.teach_types import learn_regex
from clcvision.model.status import ToolStatus, TotalStatus
from clcvision.testing.programs import program, roi_circle, roi_rect, tool, with_outcome
from clcvision.testing.synth import code_image, make_part_image, paste

S = 4.0


def img(**kw):
    kw.setdefault("seed", 0)
    return {"main": make_part_image(640, 480, px_per_mm=S, **kw).image}


@pytest.fixture(scope="module")
def located():
    """Program with a taught pattern locator 'loc' (part frame = synthetic part frame)."""
    prog = program(tool("loc", "locate.pattern", roi_rect(80, 60, 70, 50)))
    return with_outcome(prog, teach_tool(prog, "loc", [img(center=(320, 240), seed=1)]))


def oks(n=4):
    return [img(center=(320 + 3 * i, 240 - 2 * i), angle_deg=2.0 * i - 3, seed=30 + i) for i in range(n)]


def test_pattern_teach_stores_template_and_score_limit(located):
    loc = located.tools[0]
    entry = located.resources["templates"]["loc"]
    assert {"png_b64", "ref_x", "ref_y", "px_per_mm"} <= set(entry)
    assert entry["ref_x"] == pytest.approx(140.0, abs=0.6) and entry["px_per_mm"] == S
    assert 0.5 <= loc.limits["score"].lo <= 0.95


def test_pattern_teach_with_circle_roi_stores_mask():
    prog = program(tool("loc", "locate.pattern", roi_circle(80, 60, 30)))
    out = teach_tool(prog, "loc", [img(center=(320, 240), seed=1)], [img(present=False, seed=2)])
    assert "mask_png_b64" in out.resources["templates"]["loc"]
    assert out.report["ok_pass"] == 1 and out.report["ng_reject"] == 1


def test_presence_round_trip(located):
    hole = tool("hole", "presence.area", roi_rect(15, 6, 12, 12), fixture="loc", params={"mode": "dark"})
    prog = located.model_copy(update={"tools": located.tools + [hole]})
    ngs = [img(center=(322, 238), hole=False, seed=50)]
    out = teach_tool(prog, "hole", oks(), ngs)
    lim = out.spec.limits["area_pct"]
    vals = out.report["values"]["area_pct"]
    # NG lies below the OK class: the limit moves to the midpoint (never tighter than mean - half) and a presence
    # check becomes one-sided - more of the feature than the taught parts is not a defect.
    assert lim.lo is not None and lim.hi is None and lim.unit == "%"
    assert vals["rule"].startswith("midpoint")
    assert lim.lo <= vals["mean"] - vals["half_width"] + 1e-6
    assert max(vals["ng"]) < lim.lo < min(vals["ok"])
    rep = out.report
    assert rep["ok_pass"] == 4 and rep["ng_reject"] == 1 and rep["values"]["area_pct"]["margin"] > 0
    assert rep["values"]["area_pct"]["ng_inside"] == 0 and not rep["warnings"]
    taught = with_outcome(prog, out)
    assert execute(taught, img(center=(310, 250), angle_deg=5, seed=60)).total == TotalStatus.OK
    assert execute(taught, img(center=(310, 250), angle_deg=5, hole=False, seed=61)).total == TotalStatus.NG
    assert prog.tools[-1].limits == {}                                   # input program untouched


def test_edge_width_teach_warns_when_ng_inside_limits(located):
    gap = tool("gap", "edge.width", roi_rect(-20, 0, 8, 10), fixture="loc")
    prog = located.model_copy(update={"tools": located.tools + [gap]})
    out = teach_tool(prog, "gap", oks(), [img(center=(320, 240), slot_w=3.0, seed=70),
                                          img(center=(320, 240), slot_w=2.02, seed=71)])
    rep = out.report
    assert out.spec.limits["width_mm"].lo < 2.0 < out.spec.limits["width_mm"].hi
    assert rep["results"]["ng"] == ["NG", "OK"]
    assert any("NG image #2 passes" in w for w in rep["warnings"])
    assert rep["values"]["width_mm"]["ng_inside"] == 1


def test_circle_teach_through_fixture(located):
    hole = tool("d", "measure.circle", roi_circle(15, 6, 4), fixture="loc")
    prog = located.model_copy(update={"tools": located.tools + [hole]})
    out = teach_tool(prog, "d", oks(), [img(center=(318, 243), hole_d=9.5, seed=80)])
    lim = out.spec.limits["diameter_mm"]
    assert lim.lo < 8.0 < lim.hi and lim.hi < 9.5
    assert out.report["ng_reject"] == 1 and "roundness_mm" in out.spec.limits


def test_colour_teach_adds_catalogue_entry():
    spec = tool("c", "color.id", roi_rect(80, 50, 12, 5), params={"expected": "orange"})
    prog = program(spec, resources={"colors": [{"name": "blue", "L": 40.0, "a": 10.0, "b": -45.0}]})
    ok = [{"main": make_part_image(mode="bgr", center=(320, 240), seed=s).image} for s in range(3)]
    ng = [{"main": make_part_image(mode="bgr", center=(320, 240), patch_bgr=(200, 90, 40), seed=9).image}]
    out = teach_tool(prog, "c", ok, ng)
    names = [c["name"] for c in out.resources["colors"]]
    assert names == ["blue", "orange"]
    assert out.report["ok_pass"] == 3 and out.report["ng_reject"] == 1
    taught = with_outcome(prog, out)
    assert execute(taught, ok[0]).tools[0].values["colour"] == "orange"
    with pytest.raises(TeachError) as err:
        teach_tool(program(tool("c", "color.id", roi_rect(80, 50, 12, 5))), "c", ok)
    assert err.value.code == "teach-colour-name"


def test_code_teach_learns_format_and_pattern():
    def labelled(text, seed):
        part = make_part_image(center=(320, 240), seed=seed).image
        return {"main": paste(part, code_image(text, "DataMatrix", 4), 40, 40)}

    spec = tool("dm", "code.read", roi_rect(25, 20, 40, 30))
    prog = program(spec)
    texts = ["CLC-12345-A7", "CLC-12346-A8", "CLC-22347-A9"]
    out = teach_tool(prog, "dm", [labelled(t, i) for i, t in enumerate(texts)], [labelled("XYZ", 9)])
    assert out.spec.params["formats"] == ["DataMatrix"]
    assert out.spec.params["expected_regex"] == r"CLC\-\d{5}\-A\d{1}"
    assert out.report["ok_pass"] == 3 and out.report["ng_reject"] == 1


def test_learn_regex():
    assert learn_regex(["AB12"]) == r"[A-Z]{2}\d{2}"
    assert learn_regex(["P-001", "P-002", "P-117"]) == r"P\-\d{3}"
    assert learn_regex(["A1", "B22"]) == r"[A-Z]{1}\d{1,2}"
    pattern = learn_regex(["12-ab", "XY-12"])
    assert pattern.startswith("(?:") and "|" in pattern


def test_blob_teach_sets_reference_angle():
    spec = tool("b", "locate.blob", roi_rect(80, 60, 150, 110))
    prog = program(spec)
    master = img(center=(320, 240), angle_deg=20.0, seed=1)
    out = teach_tool(prog, "b", [master])
    assert abs(out.spec.params["ref_angle_deg"] - 20.0) < 5.0         # principal axis of the asymmetric body
    assert "area_mm2" in out.spec.limits
    taught = with_outcome(prog, out)
    assert abs(execute(taught, master).tools[0].values["angle_deg"]) < 0.05
    turned = execute(taught, img(center=(320, 240), angle_deg=25.0, seed=2)).tools[0]
    assert turned.status == ToolStatus.OK and abs(turned.values["angle_deg"] - 5.0) < 0.3


def test_refusals(located):
    with pytest.raises(TeachError) as err:
        teach_tool(located, "ghost", oks(1))
    assert err.value.code == "teach-unknown-tool"
    with pytest.raises(TeachError) as err:
        teach_tool(located, "loc", [])
    assert err.value.code == "teach-no-ok-images"
    dep = tool("hole", "presence.area", roi_rect(15, 6, 12, 12), fixture="loc")
    prog = located.model_copy(update={"tools": located.tools + [dep]})
    with pytest.raises(TeachError) as err:
        teach_tool(prog, "hole", [img(present=False, seed=3)])
    assert err.value.code == "teach-fixture-failed" and err.value.action
    edge = tool("e", "edge.position", roi_rect(80, 60, 5, 5), params={"min_contrast": 50})
    with pytest.raises(TeachError) as err:
        teach_tool(program(edge), "e", [img(present=False, seed=4)])
    assert err.value.code == "teach-measure-failed"
    out = teach_tool(prog, "hole", oks(1), [img(present=False, seed=5)])
    assert any("rejected by fixture" in n for n in out.report["notes"])
