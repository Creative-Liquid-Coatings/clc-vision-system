"""One-click full program - planner (lane AUTO, 2026-11-25): identify (drawing, hand, side, pose), sites projected onto
the overview, shots, route, estimate. The scene is the PTZ simulator showing the station's quarter-fascia drawing
rendered in a known pose (tests/fixtures/autoroute/scene.py)."""
from __future__ import annotations

import contextlib
import math

import numpy as np
import pytest

from clcvision.cad.model import CadLibrary, mirror_axis
from clcvision.cad.render import CameraPose, silhouette_mask
from clcvision.inspect import auto_cad, autoroute
from clcvision.model.program import AimSpec
from clcvision.ptz.control import FeaturePtz, HandleBackend
from clcvision.ptz.model import PtzModel, default_model
from clcvision.ptz.sim import PtzSimDriver
from clcvision.runtime.aim import aim_angles, model_problem
from clcvision.testing.cad import LH, RH, image, poses
from tests.fixtures.autoroute.scene import (
    HOME,
    cad_library,
    fascia_scene,
    overview_truth_px,
)


def _rig(variant="good", hand="RH", time_scale=8.0):
    scene, truth = fascia_scene(variant, hand=hand)
    drv = PtzSimDriver(scene=scene, width=1280, height=720, time_scale=time_scale)
    h = drv.open("PTZSIM-01")
    ptz = FeaturePtz("PTZSIM-01", HandleBackend(lambda: contextlib.nullcontext(h)))
    ptz.move(pan=HOME["pan"], tilt=HOME["tilt"], zoom=HOME["zoom"], autofocus=True, wait=True)
    model = default_model("PTZSIM-01", ptz.ranges(), 1280, 720, name="PTZ simulator")
    return drv, ptz, model, truth


@pytest.fixture(scope="module")
def rh():
    drv, ptz, model, truth = _rig()
    img = ptz.grab().image
    lib = CadLibrary(cad_library())
    ident = autoroute.identify(img, lib, focal=model.f(HOME["zoom"]))
    tpx = overview_truth_px(truth, drv.camera("PTZSIM-01").view())
    return {"img": img, "lib": lib, "ident": ident, "truth": truth, "tpx": tpx, "model": model, "ptz": ptz}


def test_identify_rh_seen_from_the_b_side(rh):
    d = rh["ident"]
    assert d["part_number"] == RH and d["hand"] == "RH"
    assert d["side"] == "B" and d["confident"] and d["decided_by"] == "structure"
    assert d["iou"] > 0.95 and d["confidence"] > 0.8
    alt = {a["part_number"]: a for a in d["alternatives"]}
    assert set(alt) == {RH, LH}
    assert alt[RH]["structure"] > alt[LH]["structure"] + 0.1          # the twin turned over does not fit inside
    assert len(d["outline"]) > 20 and d["timings_ms"]["total"] < 60000


def test_identify_lh_twin():
    drv, ptz, model, truth = _rig(hand="LH")
    lib = CadLibrary(cad_library())
    d = autoroute.identify(ptz.grab().image, lib, focal=model.f(HOME["zoom"]))
    assert (d["part_number"], d["hand"], d["side"]) == (LH, "LH", "B")
    assert d["confident"]


def test_picked_part_is_used(rh):
    d = autoroute.identify(rh["img"], rh["lib"], part_number=RH, focal=rh["model"].f(0))
    assert d["part_number"] == RH and d["hand"] == "RH" and d["side"] == "B"


def test_sites_land_within_a_few_px_of_the_truth(rh):
    model = rh["lib"].get(rh["ident"]["part_number"])
    lx, ly = rh["tpx"]["label"]
    sites = autoroute.plan_sites(rh["ident"], model, label={"x": lx, "y": ly})
    assert {s["id"] for s in sites} == set(rh["truth"]["sites"]) | {"label"}
    errs = {s["id"]: math.hypot(s["x"] - rh["tpx"][s["id"]][0], s["y"] - rh["tpx"][s["id"]][1]) for s in sites}
    assert max(errs.values()) < 5.0, errs
    assert all(s["visible"] and s["enabled"] for s in sites)
    for s in sites:                                       # px/mm from the 3D pose: ~0.94 at ~1.25 m
        assert 0.8 < s["px_per_mm"] < 1.1
        assert abs(s["depth_mm"] - rh["truth"]["sites"].get(s["id"], {"depth_mm": s["depth_mm"]})["depth_mm"]) < 60


def test_route_covers_every_site_with_enough_detail(rh):
    model = rh["lib"].get(rh["ident"]["part_number"])
    lx, ly = rh["tpx"]["label"]
    sites = autoroute.plan_sites(rh["ident"], model, label={"x": lx, "y": ly})
    plan = autoroute.plan_route(sites, model=rh["model"], home=HOME, image_size=(1280, 720))
    covered = [sid for shot in plan["shots"] for sid in shot["sites"]]
    assert sorted(covered) == sorted(s["id"] for s in sites)            # every site exactly once
    assert len(plan["shots"]) < len(sites)                              # neighbours share a close-up
    assert [s["order"] for s in plan["shots"]] == list(range(1, len(plan["shots"]) + 1))
    assert plan["estimate_s"] <= plan["naive_order_s"] + 1e-6
    for shot in plan["shots"]:
        assert shot["detail_ok"], shot
        assert shot["px_per_mm"] >= 0.95 * shot["need_px_per_mm"]
        for x, y in shot["site_px"].values():                         # predicted inside the close-up
            assert 0 <= x < 1280 and 0 <= y < 720
    # switching a site off removes it from the plan
    sites[0]["enabled"] = False
    plan2 = autoroute.plan_route(sites, model=rh["model"], home=HOME, image_size=(1280, 720))
    assert sites[0]["id"] not in [sid for shot in plan2["shots"] for sid in shot["sites"]]


def test_shots_run_in_rising_zoom_when_the_moves_are_close(rh):
    """lane LABEL: rising zoom = each focus comes down onto its value (backlash) and can go with the move."""
    model = rh["lib"].get(rh["ident"]["part_number"])
    lx, ly = rh["tpx"]["label"]
    sites = autoroute.plan_sites(rh["ident"], model, label={"x": lx, "y": ly})
    plan = autoroute.plan_route(sites, model=rh["model"], home=HOME, image_size=(1280, 720))
    zooms = [s["zoom"] for s in plan["shots"]]
    assert plan["order_rule"]
    if plan["order_rule"].startswith("rising"):
        assert zooms == sorted(zooms)
    legs = sum(lg["move_ms"] for lg in plan["legs"])
    assert plan["estimate_s"] <= plan["naive_order_s"] * autoroute.ZOOM_ORDER_SLACK + 1e-6
    assert legs > 0


def test_merge_zoom_keeps_the_detail_share():
    """lane LABEL: two close-ups share one zoomed-out close-up only when every site keeps MERGE_DETAIL of its need."""
    class M:
        def hfov(self, z):
            return 60.0 / (1.0 + z / 4096.0)

        def vfov(self, z):
            return 34.0 / (1.0 + z / 4096.0)

        def f(self, z):
            return 1600.0 * (1.0 + z / 4096.0)
    near = [{"_ae": (0.0, 0.0), "depth_mm": 1000.0, "need_px_per_mm": 3.0},
            {"_ae": (12.0, 4.0), "depth_mm": 1000.0, "need_px_per_mm": 3.0}]
    far = [{"_ae": (0.0, 0.0), "depth_mm": 1000.0, "need_px_per_mm": 4.0},
           {"_ae": (40.0, 20.0), "depth_mm": 1000.0, "need_px_per_mm": 4.0}]
    z = autoroute._merge_zoom(M(), near, 8192.0, 0.0, 16384.0)
    assert z is not None and autoroute._fits(M(), near, z)
    assert all(M().f(z) / x["depth_mm"] >= autoroute.MERGE_DETAIL * x["need_px_per_mm"] for x in near)
    assert autoroute._merge_zoom(M(), far, 8192.0, 0.0, 16384.0) is None      # would lose too much detail


def test_finer_detail_zooms_further(rh):
    model = rh["lib"].get(rh["ident"]["part_number"])
    zs = {}
    for detail in ("quick", "fine"):
        sites = autoroute.plan_sites(rh["ident"], model, detail=detail)
        plan = autoroute.plan_route(sites, model=rh["model"], home=HOME, image_size=(1280, 720))
        zs[detail] = max(s["zoom"] for s in plan["shots"])
    assert zs["fine"] > zs["quick"]


def test_fixed_camera_says_what_detail_is_missing(rh):
    model = rh["lib"].get(rh["ident"]["part_number"])
    sites = autoroute.plan_sites(rh["ident"], model)
    plan = autoroute.plan_route(sites, model=None, home=None, image_size=(1280, 720))
    assert plan["camera"] == "fixed" and plan["shots"] == []
    clip = next(s for s in plan["sites"] if s["kind"] == "clip")
    assert clip["detail_ok"] is False and "focal length" in clip["advice"]


def test_capture_poses_are_the_runtime_aim(rh):
    """The planner aims exactly like runtime/aim.py, so the taught close-ups are the run-time close-ups."""
    model = rh["lib"].get(rh["ident"]["part_number"])
    calibrated = PtzModel.from_dict({**rh["model"].to_dict(), "calibrated": "2026-11-25T15:00:00+00:00",
                                     "source": "calibration"})
    # an uncalibrated camera: linear pixel aim (as before); a calibrated one: the exact pinhole aim (lane RUNTIME2) -
    # in both cases the very aim the station computes at run time (it loads the same saved model)
    for ptz_model, kind in ((rh["model"], "linear"), (calibrated, "model")):
        sites = autoroute.plan_sites(rh["ident"], model)
        plan = autoroute.plan_route(sites, model=ptz_model, home=HOME, image_size=(1280, 720))
        assert plan["aim"] == kind
        ppd_pan, ppd_tilt = plan["overview_px_per_deg"]
        home = {"Pan": HOME["pan"], "Tilt": HOME["tilt"], "Zoom": HOME["zoom"]}
        for shot in plan["shots"]:
            spec = AimSpec(camera_role="main", target_tool="locator", zoom=shot["zoom"], pan_px_per_deg=ppd_pan,
                           tilt_px_per_deg=ppd_tilt)
            use = ptz_model if not model_problem(ptz_model, spec, home, (720, 1280)) else None
            assert (use is None) == (kind == "linear")
            pan, tilt = aim_angles(spec, home, (shot["x"], shot["y"]), (720, 1280), model=use)
            assert (round(pan), round(tilt)) == (shot["pan"], shot["tilt"])


def test_order_route_two_opt_beats_nearest_neighbour():
    pts = np.array([[0, 0], [1, 0], [3, 0], [2, 0.1], [2, 3], [0, 3]], float)
    cost = np.linalg.norm(pts[:, None] - pts[None], axis=2)
    order = autoroute.order_route(cost)
    assert sorted(order) == [1, 2, 3, 4, 5]
    best = min(autoroute._tour_cost(list(p), cost) for p in __import__("itertools").permutations(range(1, 6)))
    assert autoroute._tour_cost(order, cost) == pytest.approx(best)


def test_side_and_hand_on_the_real_fixture_photos():
    """rh_good.jpg / lh_good.jpg (station photos with recorded poses): the inside structure tells the hands apart."""
    lib = CadLibrary(cad_library())
    rhm, lhm = lib.get(RH), lib.get(LH)
    axis = mirror_axis(rhm, lhm)
    for name in ("rh_good", "lh_good"):
        rec = poses()[name]
        pose = CameraPose.from_dict(rec["cad_pose"])
        m = rhm if rec["part_number"] == RH else lhm
        other = lhm if m is rhm else rhm
        tw = auto_cad.twin_pose(pose, m, axis)
        a = silhouette_mask(m, pose, (1920, 1080), 0.25) > 0
        b = silhouette_mask(other, tw, (1920, 1080), 0.25) > 0
        assert (a & b).sum() / (a | b).sum() > 0.85              # the twin turned over has nearly the same outline
        d = auto_cad.side_and_hand(image(name), [
            {"part_number": m.part_number, "hand": m.hand, "model": m, "pose": pose, "iou": 0.9},
            {"part_number": other.part_number, "hand": other.hand, "model": other, "pose": tw, "iou": 0.9}])
        assert d["part_number"] == rec["part_number"] and d["confident"] and d["decided_by"] == "structure"


def test_label_text_overrides_the_structure():
    lib = CadLibrary(cad_library())
    rhm, lhm = lib.get(RH), lib.get(LH)
    cands = [{"part_number": RH, "hand": "RH"}, {"part_number": LH, "hand": "LH"}]
    assert auto_cad.text_evidence(["RH MIDNIGHT", "Item # PT01216409-B-002"], cands) == {RH: "the label says RH"}
    assert auto_cad.text_evidence(["26241A" + LH + "1AW000039"], cands) == {LH: f"the label reads {LH}"}
    assert auto_cad.text_evidence(["RH and LH"], cands) == {}
    assert auto_cad.side_of(rhm, part_pose_b(rhm)) == "B"
    assert auto_cad.b_normal(lhm) is not None


def part_pose_b(model):
    from tests.fixtures.autoroute.scene import part_pose
    return part_pose(model, side="B")


def test_nothing_to_find_is_a_plain_error():
    lib = CadLibrary(cad_library())
    flat = np.full((720, 1280, 3), 140, np.uint8)
    with pytest.raises(autoroute.AutoRouteError, match="background"):
        autoroute.identify(flat, lib)
