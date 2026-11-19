"""Auto-detect proposals (lane S): ToolSpec-compatible proposals in program geometry, proven with the engine on
the scanned good frames, taught, and able to catch real defects."""
from __future__ import annotations

import math

import numpy as np
import pytest

from clcvision.acquisition.synthetic import render_part_with_truth
from clcvision.engine import execute, tool_types
from clcvision.model.program import Program, ToolSpec
from clcvision.model.status import ToolStatus, TotalStatus
from clcvision.scan import scan_features
from clcvision.scan.build import apply_to_program, build_program, prove, quality_gate
from clcvision.scan.propose import program_scale, propose, to_roi
from clcvision.model.geometry import Pose2D
from clcvision.model.program import CameraRole

PX_PER_MM = 4.0


def noisy(img, n=4, seed=1):
    rng = np.random.default_rng(seed)
    return [np.clip(img.astype(np.float32) + rng.normal(0, 2.0, img.shape), 0, 255).astype(np.uint8) for _ in range(n)]


@pytest.fixture(scope="module")
def synthetic():
    img, truth = render_part_with_truth(7)
    frames = noisy(img)
    return frames, scan_features(frames), truth


def test_proposals_are_valid_toolspecs(synthetic):
    _, scan, _ = synthetic
    props = propose(scan, px_per_mm=PX_PER_MM)
    types = {t["type"]: t for t in tool_types()}
    assert props[0]["kind"] == "locator" and props[0]["tool"]["type"] == "locate.pattern"
    assert props[0]["tool"]["fixture"] is None
    ids = [p["tool"]["id"] for p in props]
    assert len(ids) == len(set(ids))
    for p in props:
        spec = ToolSpec.model_validate(p["tool"])
        assert spec.type in types, spec.type
        assert spec.roi.shape in types[spec.type]["roi_shapes"]
        assert spec.name and spec.reasons and all(r.action for r in spec.reasons)
        if p["kind"] != "locator":
            assert spec.fixture == "locator"
    # geometry: a clip ROI in the locator frame maps back onto the candidate (mm = (px - origin) / px_per_mm)
    loc = props[0]["roi_px"]
    clip = next(p for p in props if p["name"].startswith("Clip"))
    roi = ToolSpec.model_validate(clip["tool"]).roi
    assert math.isclose(roi.cx * PX_PER_MM + loc["cx"], clip["roi_px"]["cx"], abs_tol=0.05)
    assert math.isclose(roi.cy * PX_PER_MM + loc["cy"], clip["roi_px"]["cy"], abs_tol=0.05)
    assert math.isclose(roi.w * PX_PER_MM, clip["roi_px"]["w"], abs_tol=0.05)
    image_frame = propose(scan, px_per_mm=PX_PER_MM, include_locator=False)
    assert all(p["tool"]["fixture"] is None for p in image_frame)


def test_to_roi_inverts_a_rotated_pose():
    pose = Pose2D(300.0, 200.0, math.radians(30), 4.0)
    shape = {"shape": "rect", "cx": 340.0, "cy": 260.0, "w": 40.0, "h": 20.0, "angle_deg": 45.0}
    roi = to_roi(shape, pose)
    back = pose.apply(np.array([[roi.cx, roi.cy]], float))[0]
    assert np.allclose(back, (340.0, 260.0), atol=1e-2)
    assert math.isclose(roi.angle_deg, 15.0, abs_tol=1e-6) and math.isclose(roi.w, 10.0)


def test_every_proposal_runs_ok_on_the_good_frames(synthetic):
    """All proposals (also the unselected ones) judged OK on every good frame before teaching (only the locator
    template is taught first), and still OK after teaching."""
    frames, scan, _ = synthetic
    props = propose(scan, px_per_mm=PX_PER_MM)
    tools = [quality_gate(scan.region.box, PX_PER_MM)] + [ToolSpec.model_validate(p["tool"]) for p in props]
    resources = {"colors": [c for p in props for c in (p.get("resources") or {}).get("colors", [])]}
    program = Program(number=901, name="all proposals", cameras=[CameraRole(role="main", nominal_mm_per_px=0.25)],
                      tools=tools, resources=resources)
    proven, report = prove(program, frames, teach="all")
    assert report["dropped"] == [] and report["replaced"] == [], (report["dropped"], report["replaced"])
    assert all(v["ok"] == v["n"] for v in report["pre_teach"].values()), report["pre_teach"]
    assert report["all_ok"]
    taught = [k for k, v in report["tools"].items() if v.get("taught")]
    assert len(taught) == len(proven.tools)
    for f in frames:
        ex = execute(proven, {"main": f})
        assert ex.total == TotalStatus.OK
        assert all(r.status == ToolStatus.OK for r in ex.tools)


@pytest.fixture(scope="module")
def draft(synthetic):
    frames, scan, _ = synthetic
    return build_program(scan, frames, number=902, name="Auto-detect draft", part_numbers=["PT01356769"],
                         px_per_mm=PX_PER_MM, author="test")


def test_draft_program_is_complete_and_proven(draft, synthetic):
    program, report = draft
    _, scan, _ = synthetic
    types = [t.type for t in program.tools]
    assert types[0] == "quality.image" and types[1] == "locate.pattern"
    for needed in ("presence.area", "code.read", "color.id", "measure.circle"):
        assert needed in types, needed
    assert report["all_ok"] and not report["dropped"] and not report["config_errors"]
    assert program.cameras[0].nominal_mm_per_px == pytest.approx(0.25)
    assert "templates" in program.resources and program.resources["colors"]
    names = [t.name for t in program.tools]
    assert "Clip 1 present" in names and "Part locator" in names and "Image quality" in names
    assert all(t.gating for t in program.tools)
    assert report["prove_ms"] < 20000
    img, _ = render_part_with_truth(7)
    fresh = noisy(img, 1, seed=99)[0]                                   # a frame the teach never saw
    assert execute(program, {"main": fresh}).total == TotalStatus.OK


@pytest.mark.parametrize("defect,expect", [("missing_clip", "Clip"), ("no_label", ("Label", "Code"))])
def test_draft_program_catches_defects(draft, defect, expect):
    program, _ = draft
    img, truth = render_part_with_truth(7, defect=defect)
    ex = execute(program, {"main": img})
    assert ex.total == TotalStatus.NG
    failed = [program.tool(r.tool_id).name for r in ex.tools if r.status == ToolStatus.NG]
    assert any(name.startswith(expect) for name in failed), failed


def test_apply_to_existing_program_reuses_its_locator(draft, synthetic):
    frames, scan, _ = synthetic
    program, _ = draft
    base = program.model_copy(deep=True)
    base.tools = [t for t in base.tools if not t.name.startswith("Clip")]
    clip_ids = [c.id for c in scan.candidates if c.name.startswith("Clip")]
    out, report = apply_to_program(base, scan, frames, clip_ids, teach="all")
    assert report["fixture"] == "locator" and report["all_ok"]
    added = [out.tool(i) for i in report["added"]]
    assert len(added) == len(clip_ids) and all(t.fixture == "locator" for t in added)
    assert len({t.id for t in out.tools}) == len(out.tools)
    assert not any(t.type == "locate.pattern" and t.id != "locator" for t in out.tools)
    # again: ids stay unique
    out2, rep2 = apply_to_program(out, scan, frames, clip_ids[:1], teach="none")
    assert len({t.id for t in out2.tools}) == len(out2.tools) and rep2["added"][0] != clip_ids[0]


def test_program_scale():
    prog = Program(number=1, name="x", cameras=[CameraRole(role="main", nominal_mm_per_px=0.2)])
    assert program_scale(prog, "main") == pytest.approx(5.0)
    assert program_scale(prog.model_dump(mode="json"), "main") == pytest.approx(5.0)
    assert program_scale(None) == 1.0
