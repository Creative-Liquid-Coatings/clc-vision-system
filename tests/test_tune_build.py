"""Lane TUNE: limits from several rounds of the good part in the program builder (PTZ simulator, quarter fascia).

Round 1 teaches the checks; rounds 2..N go back to the overview pose, take a fresh overview and every close-up again;
every limit comes from all rounds (inspect/auto_limits.py). The draft passes every round and still fails a missing
clip and a blocked hole."""
from __future__ import annotations

import contextlib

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
def tuned():
    drv, ptz, truth = _rig()
    model = default_model("PTZSIM-01", ptz.ranges(), 1280, 720, name="PTZ simulator")
    over = ptz.grab().image
    lib = CadLibrary(cad_library())
    ident = autoroute.identify(over, lib, focal=model.f(HOME["zoom"]))
    part = lib.get(ident["part_number"])
    label = autoroute.find_label(over, ident, part)
    sites = autoroute.plan_sites(ident, part, label=label)
    plan = autoroute.plan_route(sites, model=model, home=HOME, image_size=(1280, 720))
    ptz.move(pan=HOME["pan"] + 10, tilt=HOME["tilt"] + 5, zoom=HOME["zoom"], wait=True)   # start away from home
    seen, overviews = [], []
    cap = auto_capture.capture_rounds(
        ptz, plan, home=HOME, rounds=3, on_shot=lambda rnd, shot, img, info: seen.append((rnd, shot["id"])),
        on_overview=lambda rnd, img, info: overviews.append(rnd))
    extra = []
    for rd in cap["rounds"][1:]:
        extra.append({"main": rd["overview"], **{s["id"]: s["image"] for s in rd["shots"]}})
    shots = {s["id"]: s["image"] for s in cap["shots"]}
    twin = next(a["part_number"] for a in ident["alternatives"] if a["part_number"] != ident["part_number"])
    prog, rep = auto_build.build_program(
        overview=over, ident=ident, plan=plan, sites=sites, shots=shots, ptz_model=model,
        cad_folder=str(cad_library()), name="TUNE test", number=902, twin=twin,
        home_features={"Pan": 0, "Tilt": -30, "Zoom": 0, "FocusAuto": "Continuous"},
        shot_focus={s["id"]: s["focus"] for s in cap["shots"]}, rounds=extra)
    return {"prog": prog, "rep": rep, "plan": plan, "cap": cap, "seen": seen, "overviews": overviews, "ptz": ptz,
            "extra": extra, "over": over, "shots": shots}


def _closeups(variant, plan):
    drv, ptz, _ = _rig(variant)
    over = ptz.grab().image
    cap = auto_capture.capture_shots(ptz, plan)
    return {"main": over, **{s["id"]: s["image"] for s in cap["shots"]}}


def test_rounds_visit_every_closeup_and_the_overview_in_between(tuned):
    order = tuned["plan"]["order"]
    assert tuned["seen"] == [(r, sid) for r in (1, 2, 3) for sid in order]
    assert tuned["overviews"] == [2, 3]                      # round 1 uses the stored overview
    assert all(rd["overview"] is not None for rd in tuned["cap"]["rounds"][1:])
    pose = tuned["ptz"].pose()                               # back where it started (not the home pose)
    assert (pose["pan"], pose["tilt"]) == (HOME["pan"] + 10, HOME["tilt"] + 5)


def test_limits_come_from_all_rounds(tuned):
    tune = tuned["rep"]["tune"]
    assert tune and tune["rounds"] == 3 and tuned["rep"]["rounds"] == 3
    holes = [c for c in tune["checks"] if c["tool_id"].startswith("mount_hole_") and c["value"] == "area_pct"]
    assert holes and all(c["n"] == 3 for c in holes)
    for c in holes:                                          # below the smallest good value, above the 5 % floor
        assert 5.0 <= c["lo"] < c["min"], c
        assert c["margin"] == pytest.approx(c["min"] - c["lo"], abs=1e-6)
        assert tuned["prog"].tool(c["tool_id"]).limits["area_pct"].lo == c["lo"]


def test_review_rows_carry_the_spread_and_the_limit(tuned):
    rows = {r["id"]: r for r in tuned["rep"]["rows"]}
    r = rows["mount_hole_1"]
    st = r["stats"][0]
    assert {"min", "mean", "max", "lo", "margin", "unstable", "reasons"} <= set(st)
    assert st["min"] <= st["mean"] <= st["max"]
    assert any(k.endswith("_at") for k in rows)              # "picture in place" checks are reviewed too
    assert r["limits"]["area_pct"]["lo"] == st["lo"]


def test_every_round_passes_and_the_draft_is_valid(tuned):
    tune = tuned["rep"]["tune"]
    assert tuned["rep"]["verification"]["ok"], tuned["rep"]["verification"]
    on = auto_build.leave_out(tuned["prog"], tune["off_default"])[0]
    assert not program_problems(on)[0]
    for i, imgs in enumerate([{"main": tuned["over"], **tuned["shots"]}] + tuned["extra"], start=1):
        v = auto_build.verify(on, imgs)
        assert v["total"] == "OK", (i, {k: x for k, x in v["tools"].items() if x["status"] != "OK"})


def test_missing_clip_and_blocked_hole_still_fail(tuned):
    prog = auto_build.leave_out(tuned["prog"], tuned["rep"]["tune"]["off_default"])[0]
    v = auto_build.verify(prog, _closeups("no-clip:clip_1", tuned["plan"]))
    assert v["total"] == "NG" and v["tools"]["clip_1"]["status"] != "OK", v
    v = auto_build.verify(prog, _closeups("blocked:mount_hole_3", tuned["plan"]))
    assert v["total"] == "NG" and v["tools"]["mount_hole_3"]["status"] != "OK", v


def test_one_round_keeps_the_single_picture_limits_and_says_so(tuned):
    # build_program without rounds: no tune report, a note asking for more rounds
    rep = tuned["rep"]
    assert any("rounds of the good part" in n for n in rep["notes"])
    assert "limits from 3 rounds" in tuned["prog"].notes


def test_cancel_between_rounds_restores_the_start_pose(tuned):
    drv, ptz, _ = _rig()
    n = {"shots": 0}

    def check():
        if n["shots"] >= len(tuned["plan"]["shots"]):        # after round 1
            raise JobCancelled("cancelled")

    def on_shot(rnd, shot, img, info):
        n["shots"] += 1

    with pytest.raises(JobCancelled):
        auto_capture.capture_rounds(ptz, tuned["plan"], home=HOME, rounds=3, check=check, on_shot=on_shot)
    assert n["shots"] == len(tuned["plan"]["shots"])
    pose = ptz.pose()
    assert (pose["pan"], pose["tilt"], pose["zoom"]) == (HOME["pan"], HOME["tilt"], HOME["zoom"])


def test_leave_out_drops_followers_and_empty_closeups(tuned):
    prog = tuned["prog"]
    at = next(t.id for t in prog.tools if t.id.endswith("_at"))
    role = prog.tool(at).camera_role
    cut, gone = auto_build.leave_out(prog, [at])
    assert at in gone and all(t.fixture != at for t in cut.tools)
    assert role not in {c.role for c in cut.cameras}
    assert cut.tool("locator") is not None and auto_build.leave_out(prog, ["locator"])[0].tool("locator") is not None
