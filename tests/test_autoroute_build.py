"""One-click full program - capture, teach and build (lane AUTO, 2026-11-25): the PTZ simulator showing the quarter
fascia; the draft passes on the good part, fails on a missing clip / a blocked hole (render variants), the time
estimate matches the simulated camera, Cancel brings the camera back."""
from __future__ import annotations

import contextlib
import time

import pytest

from clcvision.cad.model import CadLibrary
from clcvision.inspect import auto_build, auto_capture, autoroute
from clcvision.inspect.jobs import JobCancelled
from clcvision.ptz.control import FeaturePtz, HandleBackend
from clcvision.ptz.model import default_model
from clcvision.ptz.sim import PtzSimDriver
from clcvision.web.routes.studio import program_problems
from tests.fixtures.autoroute.scene import HOME, cad_library, fascia_scene


def _rig(variant="good", time_scale=8.0):
    scene, truth = fascia_scene(variant)
    drv = PtzSimDriver(scene=scene, width=1280, height=720, time_scale=time_scale)
    h = drv.open("PTZSIM-01")
    ptz = FeaturePtz("PTZSIM-01", HandleBackend(lambda: contextlib.nullcontext(h)))
    ptz.move(pan=HOME["pan"], tilt=HOME["tilt"], zoom=HOME["zoom"], autofocus=True, wait=True)
    return drv, ptz, truth


@pytest.fixture(scope="module")
def built():
    drv, ptz, truth = _rig()
    model = default_model("PTZSIM-01", ptz.ranges(), 1280, 720, name="PTZ simulator")
    over = ptz.grab().image
    lib = CadLibrary(cad_library())
    ident = autoroute.identify(over, lib, focal=model.f(HOME["zoom"]))
    part = lib.get(ident["part_number"])
    label = autoroute.find_label(over, ident, part)
    sites = autoroute.plan_sites(ident, part, label=label)
    plan = autoroute.plan_route(sites, model=model, home=HOME, image_size=(1280, 720))
    seen = []
    cap = auto_capture.capture_shots(ptz, plan, on_shot=lambda shot, img, info: seen.append(shot["id"]))
    shots = {s["id"]: s["image"] for s in cap["shots"]}
    twin = next(a["part_number"] for a in ident["alternatives"] if a["part_number"] != ident["part_number"])
    prog, rep = auto_build.build_program(
        overview=over, ident=ident, plan=plan, sites=sites, shots=shots, ptz_model=model,
        cad_folder=str(cad_library()), name="AUTO test", number=901, twin=twin,
        home_features={"Pan": 0, "Tilt": -30, "Zoom": 0, "FocusAuto": "Continuous"},
        shot_focus={s["id"]: s["focus"] for s in cap["shots"]})
    return {"prog": prog, "rep": rep, "plan": plan, "sites": sites, "label": label, "seen": seen, "cap": cap,
            "ptz": ptz, "model": model, "over": over}


def _closeups(variant, plan):
    drv, ptz, _ = _rig(variant)
    over = ptz.grab().image
    cap = auto_capture.capture_shots(ptz, plan)
    return {"main": over, **{s["id"]: s["image"] for s in cap["shots"]}}


def test_label_found_on_the_overview(built):
    assert built["label"] is not None
    assert any(s["kind"] == "label" for s in built["sites"])


def test_every_shot_captured_in_route_order_and_camera_back_home(built):
    assert built["seen"] == built["plan"]["order"]
    pose = built["ptz"].pose()
    assert (pose["pan"], pose["tilt"], pose["zoom"]) == (HOME["pan"], HOME["tilt"], HOME["zoom"])


def test_draft_program_shape(built):
    prog, rep = built["prog"], built["rep"]
    assert str(getattr(prog.state, "value", prog.state)) == "draft" and not prog.approved_by
    assert not program_problems(prog)[0]
    aimed = [c for c in prog.cameras if c.aim is not None]
    assert [c.role for c in aimed] == [s["id"] for s in built["plan"]["shots"]]
    assert all(c.aim.target_tool == "locator" and c.aim.camera_role == "main" for c in aimed)
    assert all(c.aim.focus is not None for c in aimed)          # the focus found while capturing, bracketed
    ids = {t.id for t in prog.tools}
    assert {"locator", "silhouette", "clip_1", "clip_2", "label"} <= ids
    assert {f"mount_hole_{i}" for i in range(1, 6)} <= ids
    assert prog.tool("locator").type == "locate.cad"
    assert prog.tool("label").type in ("label.read", "code.read", "code.find")    # lane LABEL: label.read with OCR
    for c in aimed:                                   # the close-up was placed on the overview (aim error measured)
        assert rep["placements"][c.role]["response"] > 0.3


def test_draft_passes_on_its_own_pictures(built):
    assert built["rep"]["verification"]["ok"], built["rep"]["verification"]
    rows = {r["id"]: r for r in built["rep"]["rows"]}
    assert all(rows[f"mount_hole_{i}"]["found"] for i in range(1, 6))
    assert rows["clip_1"]["status"] == "OK" and rows["label"]["status"] == "OK"


def test_missing_clip_fails_only_that_clip(built):
    v = auto_build.verify(built["prog"], _closeups("no-clip:clip_1", built["plan"]))
    bad = {k for k, x in v["tools"].items() if x["status"] != "OK"}
    assert v["total"] == "NG" and bad == {"clip_1"}, v


def test_blocked_hole_fails_only_that_hole(built):
    v = auto_build.verify(built["prog"], _closeups("blocked:mount_hole_3", built["plan"]))
    bad = {k for k, x in v["tools"].items() if x["status"] != "OK"}
    assert v["total"] == "NG" and bad == {"mount_hole_3"}, v


def test_time_estimate_within_30_percent_of_the_simulated_camera(built):
    """Real-time simulator (time_scale 1): moves, settle, focus and grabs as the plan estimated them."""
    drv, ptz, _ = _rig(time_scale=1.0)
    t0 = time.perf_counter()
    auto_capture.capture_shots(ptz, built["plan"])
    took = time.perf_counter() - t0
    est = built["plan"]["estimate_s"]
    assert abs(took - est) <= 0.3 * est, (took, est)


def test_cancel_restores_the_start_pose(built):
    drv, ptz, _ = _rig()
    n = {"shots": 0}

    def check():
        if n["shots"] >= 1:
            raise JobCancelled("cancelled")

    def on_shot(shot, img, info):
        n["shots"] += 1

    with pytest.raises(JobCancelled):
        auto_capture.capture_shots(ptz, built["plan"], check=check, on_shot=on_shot)
    assert n["shots"] == 1
    pose = ptz.pose()
    assert (pose["pan"], pose["tilt"], pose["zoom"]) == (HOME["pan"], HOME["tilt"], HOME["zoom"])


def test_handed_builder_requires_one_pose_and_keeps_label_required(built):
    import cv2

    prog = built["prog"]
    assert prog.resources["required_checks"]["locator"]["fixed_params"]["orientation_required"]
    label = prog.tool("label_code") or prog.tool("label")
    assert prog.resources["required_checks"][label.id]["fixed_params"]["formats"] == ["DataMatrix"]
    art = {"main": built["over"], **{s["id"]: s["image"] for s in built["cap"]["shots"]}}
    h, w = art["main"].shape[:2]
    locator_only = prog.model_copy(update={
        "cameras": prog.cameras[:1], "tools": [prog.tool("locator")],
        "resources": {**prog.resources, "required_checks": {"locator": prog.resources["required_checks"]["locator"]}},
    })
    move = cv2.getRotationMatrix2D((w / 2, h / 2), 4, 1.0)
    move[:, 2] += (20, -12)
    shifted = cv2.warpAffine(art["main"], move, (w, h), borderMode=cv2.BORDER_REPLICATE)
    assert auto_build.verify(locator_only, {"main": shifted})["ok"]
    wrong = cv2.flip(art["main"], 1)
    assert not auto_build.verify(locator_only, {"main": wrong})["ok"]

    # The default selection of unstable checks cannot remove either mandatory check or its fixture.
    cut, removed = auto_build.leave_out(prog, [label.id, label.fixture, "locator"])
    assert not removed and cut.tool(label.id) is not None
