"""Lane STABLE: the builder's rounds notice an ambiguous CAD position (never a limit the other pose breaks), and the
capture rounds no longer put every picture into the build report's JSON."""
import json

import numpy as np
import pytest

from clcvision.engine import execute, teach_tool
from clcvision.inspect import auto_limits
from clcvision.inspect.auto_build import _position_check
from clcvision.inspect.auto_capture import Round
from clcvision.inspect.auto_limits import pose_ambiguity, propose_program, tool_samples
from clcvision.inspect.captures import _jsonable
from clcvision.testing.cad import cad_program, image, make_library
from clcvision.testing.programs import with_outcome


def _loc(**v):
    return {"locator": {"status": None, "values": v, "gating": True}}


def test_unique_rounds_are_not_ambiguous():
    s = [_loc(pose_margin=0.2, angle_deg=0.3 + 0.05 * i, scale=0.934, x_px=1010, y_px=646) for i in range(5)]
    p = pose_ambiguity(s)
    assert not p["ambiguous"] and p["min_margin"] == 0.2 and "reason" not in p


def test_a_close_second_pose_is_ambiguous_and_names_it():
    s = [_loc(pose_margin=0.2, angle_deg=0.3, scale=0.934) for _ in range(5)]
    s[2] = _loc(pose_margin=0.01, angle_deg=0.3, scale=0.934, alt_x_px=1028.0, alt_y_px=651.0, alt_angle_deg=-4.4,
                alt_scale=0.987, part_number="P1")
    p = pose_ambiguity(s)
    assert p["ambiguous"] and p["close_rounds"] == [3] and 3 in p["alt"]
    assert p["reason"].startswith("Position not unique here") and "round 3" in p["reason"]
    assert "4.7" in p["reason"] and p["suggestion"] == auto_limits.POSITION_SUGGESTION


def test_rounds_in_two_poses_are_ambiguous():
    s = [_loc(pose_margin=0.15, angle_deg=a, scale=sc) for a, sc in ((-4.4, 0.987), (0.6, 0.949), (-4.3, 0.986))]
    p = pose_ambiguity(s)
    assert p["ambiguous"] and not p["close_rounds"] and p["angle_spread_deg"] > 4.5 and "different poses" in p["reason"]


def test_programs_without_a_cad_locator_are_never_ambiguous():
    assert not pose_ambiguity([{"locator": {"values": {"x_px": 1.0}}}, {}])["ambiguous"]


def test_round_reads_like_a_dict_but_writes_a_one_line_summary():
    img = np.zeros((1080, 1920, 3), np.uint8)
    rd = Round({"round": 2, "overview": img, "overview_info": {"ok": True},
                "shots": [{"id": "shot_01", "image": img}, {"id": "shot_02", "image": img}]})
    assert rd["overview"] is img and rd["shots"][0]["image"] is img and len(rd) == 4 and dict(rd)["round"] == 2
    text = json.dumps({"capture": {"rounds": [rd], "elapsed_s": 31.8}}, default=_jsonable, indent=1)
    assert len(text) < 400 and "round 2: 1920x1080 overview + 2 close-ups (shot_01, shot_02)" in text


@pytest.fixture(scope="module")
def taught(tmp_path_factory):
    lib = make_library(tmp_path_factory.mktemp("cadlib"))
    img = image("rh_good")
    prog = cad_program(lib)
    return with_outcome(prog, teach_tool(prog, "sil", [{"main": img}])), img


def test_ambiguous_rounds_learn_the_outline_over_both_poses(taught):
    prog, img = taught
    ex = execute(prog, {"main": img})
    samples = [tool_samples(ex)]
    v = samples[0]["cad"]["values"]
    prop = propose_program(prog, samples)
    # the "other pose": the same part 3 deg / 2 % off - the outline measured there is clearly worse
    alt = {"x_px": v["x_px"] + 6.0, "y_px": v["y_px"], "angle_deg": v["angle_deg"] + 3.0, "scale": v["scale"] * 0.98,
           "part_number": v["part_number"]}
    position = {"ambiguous": True, "close_rounds": [1], "alt": {1: alt}, "reason": "Position not unique here: x.",
                "suggestion": auto_limits.POSITION_SUGGESTION}
    pos, flagged = _position_check(prog, [{"main": img}], samples, prop, position, propose_program)
    from clcvision.tools.cad_tools import silhouette_values_at
    there = silhouette_values_at(prog.resources, prog.tool("sil"), img, alt["part_number"], alt["x_px"], alt["y_px"],
                                 alt["angle_deg"], alt["scale"])
    rows = {c["value"]: c for c in prop["checks"] if c["tool_id"] == "sil"}
    for name, row in rows.items():
        if row.get("hi") is not None and name in there:
            assert there[name] <= row["hi"] + 1e-9, (name, there[name], row["hi"])   # the other pose passes
    assert "locator" in flagged
    assert pos["learned_over_both"] == ("sil" not in flagged)


def test_ambiguous_without_a_measurable_second_pose_flags_the_outline(taught):
    prog, img = taught
    samples = [tool_samples(execute(prog, {"main": img}))]
    prop = propose_program(prog, samples)
    position = {"ambiguous": True, "close_rounds": [1], "alt": {}, "reason": "Position not unique here: x.",
                "suggestion": auto_limits.POSITION_SUGGESTION}
    pos, flagged = _position_check(prog, [{"main": img}], samples, prop, position, propose_program)
    assert flagged == {"locator", "sil"} and not pos["learned_over_both"]
