"""Lane SPEED3 (2026-11-25): a shorter aimed-shot cycle, as program options that are OFF for existing programs.

focus_with_move: the close-up's first focus goes with the move (from above); the still picture on arrival is that step.
home_ahead: the return home after the last close-up is finished and confirmed in the background.
closeup_overlap: each close-up is analysed while the camera moves on; the final run takes those results over only when
    its inputs are the very same (engine.execute closeups), so the judgement is identical.
Today's behaviour without the options is pinned by tests/test_runtime_aim.py (exact command sequences).
"""
from __future__ import annotations

import time
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import numpy as np

from clcvision import engine
from clcvision.model.program import AimSpec, CameraRole, Program
from clcvision.model.status import TotalStatus
from clcvision.runtime import aim as aimmod
from clcvision.tools import options as opts
from tests.test_runtime_aim import (
    BEST_FOCUS,
    HOME,
    aim_spec,
    by_id,
    make_station,
    overview_and_closeup,
    ptz_program,
    tour_program,
    world,
)

__all__ = ["make_station"]          # the fixture, re-used from test_runtime_aim


def with_options(prog: Program, *names: str) -> Program:
    return prog.model_copy(update={"resources": {**prog.resources, "options": {n: True for n in names}}})


def snap(result: Any) -> list[tuple[Any, ...]]:
    def values(v: dict[str, Any]) -> str:
        return repr(sorted((k, x) for k, x in (v or {}).items() if k not in ("ms", "ocr_ms")))
    return [(t.tool_id, int(t.status), t.reason, t.message, values(t.values), repr(t.pose)) for t in result.tools]


def focus_writes(applied: list[dict[str, Any]]) -> list[int]:
    return [a["Focus"] for a in applied if set(a) == {"Focus"}]


# ------------------------------------------------------------------ the options
def test_the_new_options_are_off_unless_the_program_says_true_and_each_has_one_help_line():
    p = ptz_program()
    # lane AIMLIVE (2026-11-25): home_ahead is the default now (the live station waited up to 5.5 s for the return
    # home); a program switches it off with options["home_ahead"] = False
    assert aimmod.home_ahead(p) is True and aimmod.home_ahead(None) is False
    assert aimmod.home_ahead(p.model_copy(update={"resources": {"options": {opts.HOME_AHEAD: False}}})) is False
    for name, fn in ((opts.FOCUS_WITH_MOVE, aimmod.focus_with_move), (opts.CLOSEUP_OVERLAP, aimmod.closeup_overlap)):
        assert fn(p) is False and fn(None) is False
        assert fn(with_options(p, name)) is True
        assert fn(p.model_copy(update={"resources": {"options": {name: "yes"}}})) is False
        assert isinstance(opts.HELP[name], str) and "\n" not in opts.HELP[name]
    assert b'"options"' not in p.canonical_json()           # an existing program's JSON and signature stay the same


# ------------------------------------------------------------------ focus with the move
def test_focus_with_move_sends_the_first_step_with_the_move_and_the_arrival_picture_is_that_step(make_station):
    rig = make_station(world(), with_options(ptz_program(focus_overshoot=300), opts.FOCUS_WITH_MOVE))
    res = rig.station.trigger(user="alice")
    assert res.total == TotalStatus.OK and by_id(res)["code"].values["text"] == "PTZ-OK-0042"
    steps = aimmod.focus_steps(aim_spec())
    aimed = [a for a in rig.fleet.applied if a.get("Zoom") == 12000]
    assert aimed[0]["Focus"] == steps[0]                     # no overshoot: the overview focus 9000 is above it
    assert focus_writes(rig.fleet.applied[rig.fleet.applied.index(aimed[0]):]) == steps[1:]   # still downwards
    shot = rig.station._aim.last["code"]
    assert shot.focus_moved and [f for f, _ in shot.bracket] == steps and shot.focus == BEST_FOCUS


def test_without_the_option_the_move_goes_above_the_bracket_as_before(make_station):
    rig = make_station(world(), ptz_program(focus_overshoot=300))
    rig.station.trigger(user="alice")
    aimed = [a for a in rig.fleet.applied if a.get("Zoom") == 12000]
    assert aimed[0]["Focus"] == aimmod.focus_steps(aim_spec())[0] + 300
    assert not rig.station._aim.last["code"].focus_moved


def test_focus_with_move_never_comes_up_onto_a_focus(make_station):
    home = {**HOME, "Focus": 1000}                           # the overview focus is BELOW the close-up's bracket
    prog = ptz_program(focus_overshoot=300)
    prog = prog.model_copy(update={"cameras": [CameraRole(role="main", features=home), prog.cameras[1]]})
    rig = make_station(world(), with_options(prog, opts.FOCUS_WITH_MOVE))
    rig.station.trigger(user="alice")
    aimed = [a for a in rig.fleet.applied if a.get("Zoom") == 12000]
    assert aimed[0]["Focus"] == aimmod.focus_steps(aim_spec())[0] + 300      # above the bracket first, as before
    assert not rig.station._aim.last["code"].focus_moved


def test_quick_focus_with_the_move_takes_the_shot_on_arrival(make_station):
    rig = make_station(world(), with_options(ptz_program(focus_overshoot=300), opts.QUICK_FOCUS, opts.FOCUS_WITH_MOVE))
    first = rig.station.trigger(user="alice")                # no reference yet: the whole bracket
    assert first.total == TotalStatus.OK
    n = len(rig.fleet.applied)
    second = rig.station.trigger(user="alice")
    assert second.total == TotalStatus.OK and by_id(second)["code"].values["text"] == "PTZ-OK-0042"
    shot = rig.station._aim.last["code"]
    assert shot.quick and shot.focus_moved and shot.focus == BEST_FOCUS and len(shot.bracket) == 1
    later = rig.fleet.applied[n:]
    aimed = [a for a in later if a.get("Zoom") == 12000]
    assert aimed[0]["Focus"] == BEST_FOCUS and focus_writes(later[later.index(aimed[0]):]) == []   # no focus step


def test_a_blurred_arrival_goes_back_above_the_bracket_and_runs_it(make_station):
    rig = make_station(world(), with_options(ptz_program(focus_overshoot=300), opts.QUICK_FOCUS, opts.FOCUS_WITH_MOVE))
    rig.station.trigger(user="alice")
    rig.station._aim._best_focus = {k: BEST_FOCUS + 150 for k in rig.station._aim._best_focus}   # off now
    n = len(rig.fleet.applied)
    res = rig.station.trigger(user="alice")
    shot = rig.station._aim.last["code"]
    steps = aimmod.focus_steps(aim_spec())
    assert res.total == TotalStatus.OK and not shot.quick and shot.focus_moved
    assert focus_writes(rig.fleet.applied[n:])[:len(steps) + 1] == [steps[0] + 300] + steps   # above, then down
    assert shot.focus == BEST_FOCUS


def test_the_tour_keeps_a_focus_that_already_came_down_onto_the_next_close_up(make_station):
    rig = make_station(world(second_label=True), with_options(tour_program(), opts.QUICK_FOCUS, opts.FOCUS_WITH_MOVE))
    assert rig.station.trigger(user="alice").total == TotalStatus.OK
    n = len(rig.fleet.applied)
    res = rig.station.trigger(user="alice")
    assert res.total == TotalStatus.OK, [(t.tool_id, t.status.name, t.message) for t in res.tools]
    later = rig.fleet.applied[n:]
    zoomed = [a for a in later if a.get("Zoom") == 12000]
    assert all(a["Focus"] == BEST_FOCUS for a in zoomed)                 # both close-ups: no overshoot, no steps
    assert focus_writes(later) == []                                     # no focus step at all
    assert all(rig.station._aim.last[r].focus_moved and rig.station._aim.last[r].quick for r in ("label_1", "label_2"))


# ------------------------------------------------------------------ home ahead
def test_home_ahead_confirms_the_return_in_the_background_and_the_next_trigger_does_not_wait(make_station):
    rig = make_station(world(), with_options(ptz_program(focus_overshoot=300), opts.HOME_AHEAD))
    assert rig.station.trigger(user="alice").total == TotalStatus.OK
    thread, outcome = rig.station._aim._ahead["main"]
    thread.join(10)
    assert outcome.get("done") and outcome.get("error") is None
    home = {k: v for k, v in HOME.items() if k != "Width"}
    assert rig.fleet.applied[-1] == home                                  # confirmed and landed (focus from above)
    assert rig.fleet.applied[-2] == {**home, "Focus": HOME["Focus"] + 300}
    n = len(rig.fleet.applied)
    again = rig.station.trigger(user="alice")
    assert again.total == TotalStatus.OK
    first_aimed = next(i for i, a in enumerate(rig.fleet.applied[n:]) if a.get("Zoom") == 12000)
    assert first_aimed == 0                                               # no second confirmation before the grab
    assert again.timings_ms.get("home", 0.0) < 200.0


def test_home_ahead_confirms_again_when_the_program_view_was_edited_meanwhile(make_station):
    rig = make_station(world(), with_options(ptz_program(), opts.HOME_AHEAD))
    rig.station.trigger(user="alice")
    rig.station._aim._ahead["main"][0].join(10)
    edited = {**HOME, "Pan": 1}
    got = rig.station._aim.wait_home("main", edited)
    assert got is None and rig.fleet.applied[-1] == {k: v for k, v in edited.items() if k != "Width"}


def test_home_ahead_off_leaves_the_confirmation_to_the_next_trigger(make_station):
    prog = ptz_program(focus_overshoot=300)
    prog = prog.model_copy(update={"resources": {**(prog.resources or {}), "options": {opts.HOME_AHEAD: False}}})
    rig = make_station(world(), prog)
    rig.station.trigger(user="alice")
    assert rig.station._aim._ahead == {}
    assert rig.fleet.applied[-1] == {**{k: v for k, v in HOME.items() if k != "Width"}, "Focus": HOME["Focus"] + 300}


# ------------------------------------------------------------------ close-ups analysed while the camera moves on
def test_closeups_taken_over_give_the_same_execution():
    overview, close = overview_and_closeup()
    prog = tour_program()
    images = {"main": overview, "label_1": close, "label_2": close}
    found = {r.tool_id: r for r in engine.execute(aimmod.overview_program(prog), {"main": overview}).tools}
    early = engine.execute(prog, {"main": overview, "label_1": close}, reuse=found)
    closeups = {r.tool_id: r for r in early.tools if r.tool_id == "code_1"}
    plain = engine.execute(prog, images, reuse=found)
    over = engine.execute(prog, images, reuse=found, closeups=closeups)
    assert snap(over) == snap(plain) and over.total == plain.total
    assert by_id(over)["code_1"].time_ms == closeups["code_1"].time_ms        # taken over, not computed again


def test_closeups_are_never_taken_over_for_readers_or_without_the_phase_one_results():
    overview, close = overview_and_closeup()
    prog = tour_program()
    images = {"main": overview, "label_1": close, "label_2": close}
    found = {r.tool_id: r for r in engine.execute(aimmod.overview_program(prog), {"main": overview}).tools}
    early = engine.execute(prog, {"main": overview, "label_1": close}, reuse=found)
    fake = {r.tool_id: replace(r, message="from the early run", time_ms=12345.0)
            for r in early.tools if r.tool_id in ("code_1", "codes")}
    over = engine.execute(prog, images, reuse=found, closeups=fake)
    assert by_id(over)["code_1"].message == "from the early run"            # an upstream-free close-up tool
    assert by_id(over)["codes"].message != "from the early run"             # code.summary reads earlier results
    alone = engine.execute(prog, images, closeups=fake)                      # no phase-1 results: nothing taken
    assert by_id(alone)["code_1"].message != "from the early run"


class _Recording:
    """The engine module, recording the keyword arguments of each execute call."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(engine, name)

    def execute(self, *a: Any, **kw: Any) -> Any:
        self.calls.append(kw)
        return engine.execute(*a, **kw)


def test_station_overlap_judges_exactly_as_without_it(make_station):
    results = {}
    for name, prog in (("off", tour_program()), ("on", with_options(tour_program(), opts.CLOSEUP_OVERLAP))):
        rig = make_station(world(second_label=True), prog)
        rec = _Recording()
        rig.station._engine = rec
        results[name] = rig.station.trigger(user="alice")
        final = rec.calls[-1]
        if name == "on":
            assert set(final.get("closeups") or {}) >= {"code_1"}           # label_1 analysed during the move
            assert len(rec.calls) == 3                                       # phase 1, early label_1, final
        else:
            assert "closeups" not in final and len(rec.calls) == 2
    assert results["on"].total == results["off"].total == TotalStatus.OK
    assert snap(results["on"]) == snap(results["off"])


# ------------------------------------------------------------------ the real-like simulator (real time, scaled x4)
def test_quick_focus_with_the_move_on_the_real_like_simulator_is_as_sharp_and_shorter():
    from clcvision.ptz.sim import PtzSimDriver, real_like, shared_scene
    from tests.test_runtime2_aim import SimFleet
    w, h = 640, 360
    optics, motion = real_like(w, h, latency=0.75)
    drv = PtzSimDriver(scene=shared_scene(7), width=w, height=h, time_scale=4.0, optics=optics, motion=motion)
    fleet = SimFleet(drv.open("PTZSIM-01"))
    cam = drv.camera("PTZSIM-01")
    home = CameraRole(role="main", features={"Pan": -10, "Tilt": -15, "Zoom": 2000, "FocusAuto": "Off",
                                             "Focus": round(optics.sharp_focus(2000))})
    fleet.apply_profile("station-1", "main", SimpleNamespace(features=home.features))
    cam.sleep(4.0)
    v = cam.view()
    lx, ly, _ = v.to_pixels(-17.4, -16.3)
    f0 = optics.f(2000)
    rad = np.pi / 180.0
    a = AimSpec(target_tool="t", zoom=12000, focus=int(round(optics.sharp_focus(12000) / 50) * 50), focus_span=50,
                focus_step=50, focus_overshoot=300, pan_px_per_deg=f0 * rad, tilt_px_per_deg=-f0 * rad * optics.tilt_unit,
                settle_ms=850, max_settle_ms=8000)         # (sim ms: > the 0.75 s command delay)
    close = CameraRole(role="close", aim=a)
    out: dict[str, list[Any]] = {"full": [], "fast": []}
    for arm in ("full", "fast", "full", "fast", "full", "fast"):
        s = aimmod.AimShooter(fleet, "station-1", sleep=lambda t: time.sleep(t / 4.0))
        s.shoot(close, home, (float(lx), float(ly)), (h, w))              # learns the focus (and goes home)
        s.wait_home("main")
        t0 = time.perf_counter()
        frame, shot = s.shoot(close, home, (float(lx), float(ly)), (h, w), quick=arm == "fast",
                              focus_move=arm == "fast")
        assert frame is not None and not shot.error, shot
        out[arm].append(((time.perf_counter() - t0) * 4.0, shot, aimmod.sharpness(frame.image)))
        s.wait_home("main")
    for _, shot, _ in out["fast"]:
        assert shot.quick and shot.focus_moved and len(shot.bracket) == 1, shot
    full_t = sorted(x[0] for x in out["full"])[1]
    fast_t = sorted(x[0] for x in out["fast"])[1]
    full_s = sorted(x[2] for x in out["full"])[1]
    fast_s = sorted(x[2] for x in out["fast"])[1]
    assert fast_s >= 0.9 * full_s, (fast_s, full_s)
    assert fast_t < full_t - 0.3, (fast_t, full_t)                           # simulated seconds per shot
