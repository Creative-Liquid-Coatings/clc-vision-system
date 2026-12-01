"""Aimed follow-up shots (CameraRole.aim, runtime/aim.py, 2026-11-21): a PTZ camera zooms onto a code that code.find
located in the overview, the station keeps the sharpest frame of a downward focus bracket, and code.read decodes it.

The fake PTZ camera renders a world image at 4x overview resolution. Its Data Matrix modules are 1 overview px (no
read without zoom) and 4 px at zoom 12000, and the close-up is sharp only within 40 focus units of focus 3400."""
from __future__ import annotations

import itertools
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pydantic
import pytest

from clcvision import engine
from clcvision.acquisition.base import AppliedSettings, Frame, FrameStatus
from clcvision.config import Settings
from clcvision.model.camera import Binding, BindingState
from clcvision.model.geometry import Pose2D
from clcvision.model.program import AimSpec, CameraRole, Limits, Program
from clcvision.model.results import ToolResult
from clcvision.model.status import ToolStatus, TotalStatus
from clcvision.runtime import aim as aimmod
from clcvision.runtime.audit import AuditServiceImpl
from clcvision.runtime.programs import ProgramServiceImpl
from clcvision.runtime.station import StationServiceImpl
from clcvision.store.db import Store
from clcvision.testing.programs import roi_rect, tool
from clcvision.testing.synth import code_image
from clcvision.web.routes.studio import program_problems
from tests.test_runtime_fakes import Clock, FakeLibrary

OV_W, OV_H = 480, 270            # overview frame
WORLD = 4                        # world image: 4 px per overview px
PAN_PX, TILT_PX = 30.0, -29.0    # overview px the view centre moves per +1 degree of pan / tilt
BEST_FOCUS = 3400                # the close-up is sharp here (zoom 12000)
TEXT = "PTZ-OK-0042"
LABEL_AT = (130.0, 190.0)        # label centre in the home overview (px)


SECOND_AT = (380.0, 80.0)         # a print-only label (no code), upper right


def world(label: bool = True, seed: int = 4, second_label: bool = False) -> np.ndarray:
    rng = np.random.default_rng(seed)
    h, w = OV_H * WORLD, OV_W * WORLD
    ys, xs = np.mgrid[0:h, 0:w].astype(np.float32)
    img = np.clip(80 + 15 * np.sin(xs / 23.0 + 3 * np.sin(ys / 91.0)) + rng.normal(0, 4, (h, w)), 0, 255)
    img = img.astype(np.uint8)
    if label:
        code = code_image(TEXT, "DataMatrix", 4)                 # 4 world px = 1 overview px per module
        lab = np.full((code.shape[0] + 60, code.shape[1] + 150), 225, np.uint8)
        lab[30:30 + code.shape[0], 110:110 + code.shape[1]] = np.where(code > 128, 225, code)
        lab[40:50, 15:90] = 40                                    # a line of print
        y0 = int(LABEL_AT[1] * WORLD - lab.shape[0] / 2)
        x0 = int(LABEL_AT[0] * WORLD - lab.shape[1] / 2)
        img[y0:y0 + lab.shape[0], x0:x0 + lab.shape[1]] = lab
    if second_label:
        lab = np.full((90, 200), 225, np.uint8)
        for k in range(4):
            lab[18 + 16 * k:26 + 16 * k, 20:180:3] = 40                     # lines of print
        y0, x0 = int(SECOND_AT[1] * WORLD - 45), int(SECOND_AT[0] * WORLD - 100)
        img[y0:y0 + 90, x0:x0 + 200] = lab
    return img


class PtzFleet:
    """One PTZ camera on role main. Frames are rendered from the world for the Pan/Tilt/Zoom/Focus last applied;
    after a move the next moving grabs see a camera still on its way."""

    def __init__(self, scene: np.ndarray, *, moving: int = 3, pan_limit: int = 170, station: str = "station-1") -> None:
        self.scene = scene
        self.pan_limit = pan_limit
        self.state: dict[str, Any] = {"Pan": 0, "Tilt": 0, "Zoom": 0, "Focus": 9000}
        self.moving = moving
        self.left = 0
        self.applied: list[dict[str, Any]] = []
        self.fail_apply = False
        self.drop_focus = 0              # this many focus-only commands are ignored by the focus drive
        self.apply_delay_s = 0.0         # every settings write takes this long (a slow changeover)
        self.rng = np.random.default_rng(1)
        self._ids = itertools.count(1)
        self.binding_ = Binding(station, "main", "PTZ0001", BindingState.VERIFIED,
                                updated_at="2026-11-21T00:00:00+00:00")

    def binding(self, station: str, role: str) -> Binding | None:
        return self.binding_ if role == "main" else None

    def bindings(self) -> list[Binding]:
        return [self.binding_]

    def cameras(self) -> list[dict[str, Any]]:
        return [{"identity": {"serial": "PTZ0001", "production_allowed": True}, "reachable": True}]

    def apply_profile(self, station: str, role: str, profile: Any) -> AppliedSettings:
        if self.fail_apply:
            raise RuntimeError("camera unplugged")
        feats = dict(profile.features)
        self.applied.append(feats)
        if self.apply_delay_s:
            time.sleep(self.apply_delay_s)
        if set(feats) == {"Focus"} and self.drop_focus > 0:      # the focus drive misses the command
            self.drop_focus -= 1
            return AppliedSettings(feats, dict(feats), {}, f"hash-{len(self.applied)}")
        target = dict(feats)
        if "Pan" in feats and abs(int(feats["Pan"])) > self.pan_limit:
            target["Pan"] = int(np.sign(feats["Pan"]) * self.pan_limit)
        read = dict(target)
        if any(k in target and target[k] != self.state.get(k) for k in ("Pan", "Tilt", "Zoom")):
            self.left = self.moving
            for k in ("Pan", "Tilt", "Zoom"):       # like the ValueHD: it reports where the motors are now
                if k in read:
                    read[k] = self.state.get(k)
        self.state.update(target)
        bad = {k: (v, read.get(k)) for k, v in feats.items() if read.get(k) != v}
        return AppliedSettings(feats, read, bad, f"hash-{len(self.applied)}")

    def view(self) -> np.ndarray:
        mag = 1.0 + float(self.state.get("Zoom", 0)) / 4000.0
        cx = (OV_W - 1) / 2.0 + float(self.state.get("Pan", 0)) * PAN_PX + 9.0 * self.left
        cy = (OV_H - 1) / 2.0 + float(self.state.get("Tilt", 0)) * TILT_PX - 5.0 * self.left
        w, h = round(OV_W / mag * WORLD), round(OV_H / mag * WORLD)
        x0, y0 = round((cx + 0.5) * WORLD - w / 2), round((cy + 0.5) * WORLD - h / 2)
        pad = max(0, -x0, -y0, x0 + w - self.scene.shape[1], y0 + h - self.scene.shape[0])
        src = cv2.copyMakeBorder(self.scene, pad, pad, pad, pad, cv2.BORDER_REFLECT) if pad else self.scene
        frame = cv2.resize(src[y0 + pad:y0 + pad + h, x0 + pad:x0 + pad + w], (OV_W, OV_H),
                           interpolation=cv2.INTER_AREA)
        if float(self.state.get("Zoom", 0)) >= 8000:
            sigma = abs(float(self.state.get("Focus", 0)) - BEST_FOCUS) / 40.0
            if sigma > 0.3:
                frame = cv2.GaussianBlur(frame, (0, 0), sigma)
        return frame

    def grab(self, station: str, role: str, timeout_ms: int = 1000) -> Frame:
        img = self.view()
        self.left = max(0, self.left - 1)
        noisy = np.clip(img.astype(np.float32) + self.rng.normal(0, 1.5, img.shape), 0, 255).astype(np.uint8)
        return Frame(noisy, next(self._ids), 0, "PTZ0001", FrameStatus.OK, settings_hash="h")


HOME = {"Pan": 0, "Tilt": 0, "Zoom": 0, "FocusAuto": "Off", "Focus": 9000, "Width": OV_W}
WHOLE = roi_rect((OV_W - 1) / 2.0, (OV_H - 1) / 2.0, OV_W, OV_H)


def aim_spec(**kw: Any) -> AimSpec:
    base = {"target_tool": "find", "zoom": 12000, "focus": BEST_FOCUS, "pan_px_per_deg": PAN_PX,
            "tilt_px_per_deg": TILT_PX, "settle_ms": 0, "max_settle_ms": 2000}
    return AimSpec(**{**base, **kw})


def ptz_program(*, code_first: bool = False, **aim: Any) -> Program:
    find = tool("find", "code.find", WHOLE)
    read = tool("code", "code.read", WHOLE, camera_role="code",
                params={"search": "anywhere", "formats": ["DataMatrix"], "expected_regex": r"PTZ-OK-\d{4}"})
    return Program(number=31, name="Code anywhere", max_cycle_ms=30000,
                   cameras=[CameraRole(role="main", features=dict(HOME)),
                            CameraRole(role="code", aim=aim_spec(**aim))],
                   tools=[read, find] if code_first else [find, read],
                   resources={"regression": {"ok": [], "ng": []}})


def by_id(result: Any) -> dict[str, Any]:
    return {t.tool_id: t for t in result.tools}


# ------------------------------------------------------------------ pure helpers
def test_aim_angles_centre_the_target_with_the_measured_valuehd_geometry():
    a = aim_spec(pan_px_per_deg=30.9, tilt_px_per_deg=-29.0)
    assert aimmod.aim_angles(a, {"Pan": 0, "Tilt": 0}, (680.0, 750.0), (1080, 1920)) == (-9, -7)
    assert aimmod.aim_angles(a, {"Pan": 5, "Tilt": -2}, (959.5, 539.5), (1080, 1920)) == (5, -2)


def test_focus_bracket_steps_down_from_above():
    steps = aimmod.focus_steps(aim_spec(focus=3400, focus_span=150, focus_step=25))
    assert steps[0] == 3550 and steps[-1] == 3250 and len(steps) == 13
    assert all(a > b for a, b in itertools.pairwise(steps))
    assert aimmod.focus_steps(aim_spec(focus=None)) == []
    assert aimmod.focus_steps(aim_spec(focus=3400, focus_span=0)) == [3400]


def test_aim_spec_rejects_a_zero_pixel_scale():
    with pytest.raises(pydantic.ValidationError):
        aim_spec(pan_px_per_deg=0.0)


def test_homing_never_rewrites_format_features_and_matches_the_uvc_driver():
    from clcvision.acquisition import uvc
    assert aimmod.FORMAT_KEYS == set(uvc.FORMAT_FEATURES)
    assert aimmod.home_controls(HOME) == {k: v for k, v in HOME.items() if k != "Width"}


def test_programs_without_an_aim_keep_their_signature():
    plain = Program(number=5, name="plain", cameras=[CameraRole(role="main")])
    assert b'"aim"' not in plain.canonical_json()
    assert b'"aim"' in ptz_program().canonical_json()


def test_studio_flags_an_aim_without_home_position_or_target():
    prog = ptz_program(target_tool="nope")
    prog = prog.model_copy(update={"cameras": [CameraRole(role="main", features={"Zoom": 0}), prog.cameras[1]]})
    errors, _ = program_problems(prog)
    assert any("must store Pan, Tilt" in e for e in errors)
    assert any("aim target tool 'nope' does not exist" in e for e in errors)
    assert program_problems(ptz_program())[0] == []


# ------------------------------------------------------------------ executor semantics
def overview_and_closeup(label: bool = True) -> tuple[np.ndarray, np.ndarray]:
    cam = PtzFleet(world(label), moving=0)
    overview = cam.grab("s", "main")
    cam.apply_profile("s", "main", type("P", (), {"features": {"Pan": -4, "Tilt": -2, "Zoom": 12000,
                                                               "Focus": BEST_FOCUS}})())
    return overview.image, cam.grab("s", "main").image


def test_overview_alone_cannot_read_the_code_but_the_close_up_can():
    overview, close = overview_and_closeup()
    ex = engine.execute(ptz_program(), {"main": overview, "code": close})
    tools = by_id(ex)
    assert tools["find"].status == ToolStatus.OK and tools["find"].values["kind"] == "label"
    assert tools["code"].status == ToolStatus.OK and tools["code"].values["text"] == TEXT
    assert TotalStatus(ex.total) == TotalStatus.OK
    read_overview = tool("x", "code.read", WHOLE, params={"search": "anywhere", "formats": ["DataMatrix"]})
    assert engine.execute(Program(number=1, name="o", tools=[read_overview]), {"main": overview}).tools[0].status \
        == ToolStatus.NG


def test_aimed_tools_run_after_their_target_even_when_listed_first():
    overview, close = overview_and_closeup()
    ex = engine.execute(ptz_program(code_first=True), {"main": overview, "code": close})
    assert TotalStatus(ex.total) == TotalStatus.OK and by_id(ex)["code"].values["text"] == TEXT


def test_no_target_means_ng_not_not_evaluated():
    overview, _ = overview_and_closeup(label=False)
    ex = engine.execute(ptz_program(), {"main": overview})
    tools = by_id(ex)
    assert tools["find"].status == ToolStatus.NG
    assert tools["code"].status == ToolStatus.NOT_EXECUTED and tools["code"].reason == 97
    assert TotalStatus(ex.total) == TotalStatus.NG


def test_target_found_but_close_up_missing_is_not_evaluated():
    overview, _ = overview_and_closeup()
    ex = engine.execute(ptz_program(), {"main": overview})
    assert by_id(ex)["code"].status == ToolStatus.ERROR
    assert TotalStatus(ex.total) == TotalStatus.NOT_EVALUATED


def test_an_aim_at_a_missing_tool_is_a_configuration_error():
    overview, close = overview_and_closeup()
    ex = engine.execute(ptz_program(target_tool="ghost"), {"main": overview, "code": close})
    assert by_id(ex)["code"].status == ToolStatus.ERROR and "ghost" in by_id(ex)["code"].message


# ------------------------------------------------------------------ station
class PtzStation:
    def __init__(self, tmp_path: Path, scene: np.ndarray, program: Program, **fleet_kw: Any) -> None:
        self.clock = Clock()
        self.settings = Settings(data_dir=tmp_path / "data", modbus_port=0)
        self.store = Store.for_settings(self.settings)
        self.audit = AuditServiceImpl(self.store, clock=self.clock)
        self.library = FakeLibrary({})
        self.programs = ProgramServiceImpl(self.store, self.audit, self.library, engine, clock=self.clock)
        self.fleet = PtzFleet(scene, **fleet_kw)
        draft = self.programs.save_draft(program, "alice")
        self.station = StationServiceImpl(self.settings, self.fleet, self.programs, self.store, self.audit,
                                          engine, self.library, clock=self.clock)
        self.station.set_mode("test", "setup-user")
        self.station.set_trial(draft.number, draft.revision, "alice")

    def close(self) -> None:
        self.station.close()
        self.store.close()


@pytest.fixture
def make_station(tmp_path):
    made: list[PtzStation] = []

    def build(scene: np.ndarray, program: Program, **kw: Any) -> PtzStation:
        made.append(PtzStation(tmp_path / f"s{len(made)}", scene, program, **kw))
        return made[-1]
    yield build
    for s in made:
        s.close()


def test_station_aims_brackets_focus_reads_and_returns_home(make_station):
    rig = make_station(world(), ptz_program())
    res = rig.station.trigger(user="alice")
    tools = by_id(res)
    assert res.total == TotalStatus.OK, [(t.tool_id, t.status.name, t.message) for t in res.tools]
    assert tools["code"].values["text"] == TEXT
    aimed = [a for a in rig.fleet.applied if a.get("Zoom") == 12000]
    assert aimed[0]["Pan"] == -4 and aimed[0]["Tilt"] == -2 and aimed[0]["Focus"] == 3550
    assert aimed[1] == aimed[0]                                              # same command again: position check
    focus = [a["Focus"] for a in rig.fleet.applied[rig.fleet.applied.index(aimed[0]):] if set(a) == {"Focus"}]
    assert focus == aimmod.focus_steps(aim_spec())[1:]                       # one pass, always downwards
    assert rig.fleet.applied[-1] == {k: v for k, v in HOME.items() if k != "Width"}   # sent home, format untouched
    assert set(res.settings_hashes) == {"main", "code"} and set(res.evidence) >= {"main", "code"}
    assert res.timings_ms["aim"] > 0
    assert rig.station._aim.homing() == ["main"]
    again = rig.station.trigger(user="alice")                                # waits for home, then works again
    assert again.total == TotalStatus.OK and rig.station._aim.homing() == ["main"]


def test_station_without_a_label_is_ng_and_never_moves(make_station):
    program = ptz_program()
    program.resources["required_checks"] = {
        "code": {"type": "code.read", "camera_role": "code", "fixture": None, "minimums": {},
                 "fixed_params": {"formats": ["DataMatrix"], "expected_regex": r"PTZ-OK-\d{4}"}},
    }
    rig = make_station(world(label=False), program)
    res = rig.station.trigger(user="alice")
    assert res.total == TotalStatus.NG and res.first_fail == "find"
    assert by_id(res)["code"].status == ToolStatus.NOT_EXECUTED
    diagnostic = by_id(res)["_label_overview"]
    assert not diagnostic.gating and diagnostic.values["count"] == 0
    assert res.timings_ms["label_overview"] > 0
    assert not any(a.get("Zoom") == 12000 for a in rig.fleet.applied)


def test_station_out_of_focus_window_is_not_judged(make_station):
    # a focus window that misses the label: the whole bracket is blurred. Lane AIMLIVE (2026-11-25): such a close-up
    # is retaken once and then refused as "close-up not sharp" (NOT_EVALUATED), never judged as a false NG
    # (a long max settle: the fake's heavy blur makes each grab slow under load, 150-400 ms)
    rig = make_station(world(), ptz_program(focus=5000, max_settle_ms=10000))
    res = rig.station.trigger(user="alice")
    assert res.total == TotalStatus.NOT_EVALUATED
    assert any("not sharp" in t.message for t in res.tools), [t.message for t in res.tools]


def test_station_camera_that_never_settles_is_not_evaluated_and_still_goes_home(make_station):
    rig = make_station(world(), ptz_program(max_settle_ms=300), moving=10 ** 6)
    res = rig.station.trigger(user="alice")
    assert res.total == TotalStatus.NOT_EVALUATED
    assert rig.fleet.applied[-1] == {k: v for k, v in HOME.items() if k != "Width"}


def test_station_camera_failure_during_the_aim_is_not_evaluated(make_station):
    rig = make_station(world(), ptz_program())
    rig.station.trigger(user="alice")                                        # settings applied, camera home
    rig.fleet.fail_apply = True
    res = rig.station.trigger(user="alice")
    assert res.total == TotalStatus.NOT_EVALUATED


def test_station_camera_that_stops_short_of_the_target_is_not_evaluated(make_station):
    rig = make_station(world(), ptz_program(), pan_limit=2)                 # the aim needs Pan -4
    res = rig.station.trigger(user="alice")
    assert res.total == TotalStatus.NOT_EVALUATED
    station = by_id(res)["_station"]
    assert "did not reach Pan=-4 (it reports -2)" in station.message


def test_off_target_tolerates_the_live_position_jitter():
    assert aimmod.off_target({"Pan": -9, "Tilt": -7, "Zoom": 11950}, {"Pan": -9, "Tilt": -7, "Zoom": 12000}) == {}
    assert aimmod.off_target({"Pan": -9, "Zoom": 0}, {"Pan": -9, "Zoom": 12000}) == {"Zoom": (12000, 0)}
    assert aimmod.off_target({}, {"Tilt": 3}) == {"Tilt": (3, None)}


def test_station_averages_frames_at_the_best_focus_after_coming_back_from_above(make_station):
    rig = make_station(world(), ptz_program(average=3))
    res = rig.station.trigger(user="alice")
    assert res.total == TotalStatus.OK and by_id(res)["code"].values["text"] == TEXT
    focus = [a["Focus"] for a in rig.fleet.applied if set(a) == {"Focus"}]
    steps = aimmod.focus_steps(aim_spec())
    assert focus[:len(steps) - 1] == steps[1:]                               # the bracket, downwards
    assert focus[len(steps) - 1:] == [steps[0], BEST_FOCUS]                  # back above, then down onto the best


def test_average_of_one_takes_the_sharpest_bracket_frame_as_is(make_station):
    rig = make_station(world(), ptz_program(average=1))
    rig.station.trigger(user="alice")
    focus = [a["Focus"] for a in rig.fleet.applied if set(a) == {"Focus"}]
    assert focus == aimmod.focus_steps(aim_spec())[1:]



# ------------------------------------------------------------------ label tour: one aimed role per label found
def tour_program(**aim: Any) -> Program:
    def find(k: int):
        return tool(f"find_{k}", "code.find", WHOLE, params={"kinds": "labels", "order": "position", "rank": k})

    def reader(k: int):
        return tool(f"code_{k}", "code.read", WHOLE, camera_role=f"label_{k}",
                    params={"search": "anywhere", "formats": ["DataMatrix"], "presence": "if_present"})
    cams = [CameraRole(role="main", features=dict(HOME))]
    cams += [CameraRole(role=f"label_{k}", aim=aim_spec(target_tool=f"find_{k}", focus_overshoot=300, **aim))
             for k in (1, 2)]
    tools = [find(1), find(2), reader(1), reader(2),
             tool("codes", "code.summary", WHOLE, params={"expected_regex": r"PTZ-OK-\d{4}"})]
    return Program(number=33, name="Label tour", max_cycle_ms=60000, cameras=cams, tools=tools,
                   resources={"regression": {"ok": [], "ng": []}})


def test_station_tours_every_label_reads_all_codes_and_goes_home_once(make_station):
    rig = make_station(world(second_label=True), tour_program())
    res = rig.station.trigger(user="alice")
    tools = by_id(res)
    assert res.total == TotalStatus.OK, [(t.tool_id, t.status.name, t.message) for t in res.tools]
    assert tools["codes"].values["count"] == 1 and tools["codes"].values["texts"] == TEXT
    assert tools["code_1"].values["count"] == 0                             # the print-only label: nothing to read
    applied = rig.fleet.applied
    zoomed = [i for i, a in enumerate(applied) if a.get("Zoom") == 12000]
    assert len({(applied[i]["Pan"], applied[i]["Tilt"]) for i in zoomed}) == 2     # two labels visited
    assert applied[zoomed[0]]["Focus"] == 3550 + 300 and applied[zoomed[0] + 2] == {"Focus": 3550}  # from above
    # (the overview settings land the focus above first, before the tour: not a return home)
    homes = [i for i, a in enumerate(applied) if a.get("Zoom") == 0 and "Width" not in a and i > zoomed[0]]
    assert len(homes) == 1 and homes[0] > zoomed[-1]                        # home once, after the last label
    assert applied[homes[0]]["Focus"] == HOME["Focus"] + 300                # lands above; wait_home comes down
    again = rig.station.trigger(user="alice")
    assert again.total == TotalStatus.OK, [(t.tool_id, t.status.name, t.reason, t.message) for t in again.tools
                                           if t.status != ToolStatus.OK]
    assert {"Focus": HOME["Focus"]}.items() <= rig.fleet.applied[homes[0] + 1].items() or any(
        a.get("Focus") == HOME["Focus"] and a.get("Zoom") == 0 for a in rig.fleet.applied[homes[0] + 1:])


def test_a_tour_cut_short_still_sends_the_camera_home(make_station):
    rig = make_station(world(second_label=True), tour_program(), pan_limit=3)   # the upper label needs Pan 5
    res = rig.station.trigger(user="alice")
    assert res.total == TotalStatus.NOT_EVALUATED
    assert rig.fleet.applied[-1].get("Zoom") == 0 and rig.station._aim.homing() == ["main"]



# ------------------------------------------------------------------ a focus drive that misses: focus once more
def test_a_blurred_bracket_is_focused_again_and_the_code_still_reads(make_station):
    rig = make_station(world(), ptz_program())
    assert rig.station.trigger(user="alice").total == TotalStatus.OK            # sets this target's sharpness
    steps = aimmod.focus_steps(aim_spec())
    rig.fleet.drop_focus = len(steps)              # the whole first bracket stays at the first step: blurred
    res = rig.station.trigger(user="alice")
    assert res.total == TotalStatus.OK, [(t.tool_id, t.status.name, t.message) for t in res.tools]
    shot = rig.station._aim.last["code"]
    assert shot.retried and abs(shot.focus - BEST_FOCUS) <= 50
    assert len(shot.bracket) == 2 * len(steps)
    assert res.timings_ms["aim_code_settle"] >= 0


def test_a_softer_label_is_adopted_after_one_retry(make_station):
    rig = make_station(world(), ptz_program())
    assert rig.station.trigger(user="alice").total == TotalStatus.OK
    assert not rig.station._aim.last["code"].retried
    rig.fleet.scene = cv2.GaussianBlur(rig.fleet.scene, (0, 0), 2.5)            # softer print from now on
    rig.station.trigger(user="alice")
    assert rig.station._aim.last["code"].retried                                 # the first time: one more pass
    rig.station.trigger(user="alice")
    assert not rig.station._aim.last["code"].retried                             # then this level is normal



# ------------------------------------------------------------------ a camera changeover is not inspection time
def settings_program(max_cycle_ms: int = 400) -> Program:
    return Program(number=32, name="Settings first", max_cycle_ms=max_cycle_ms,
                   cameras=[CameraRole(role="main", features=dict(HOME))], tools=[tool("find", "code.find", WHOLE)],
                   resources={"regression": {"ok": [], "ng": []}})


def test_arming_a_trial_writes_the_camera_settings_before_the_first_part(make_station):
    rig = make_station(world(), settings_program())
    assert rig.fleet.applied and rig.fleet.applied[0] == dict(HOME)            # written when the trial was armed
    before = len(rig.fleet.applied)
    res = rig.station.trigger(user="alice")
    assert res.total == TotalStatus.OK, [(t.tool_id, t.status.name, t.message) for t in res.tools]
    assert len(rig.fleet.applied) == before and "settings" not in res.timings_ms   # the first part waits for nothing


def test_a_slow_camera_changeover_does_not_eat_the_inspection_budget(make_station):
    rig = make_station(world(), settings_program(max_cycle_ms=400))
    rig.fleet.apply_delay_s = 0.6
    rig.station._profile_keys.clear()            # as after a camera swap: the settings are written on this trigger
    res = rig.station.trigger(user="alice")
    assert res.total == TotalStatus.OK, [(t.tool_id, t.status.name, t.message) for t in res.tools]   # was TIMEOUT
    assert res.timings_ms["settings"] >= 600



# ------------------------------------------------------------------ fixture programs: fixed taught targets (2026-11-22)
MARK_AT = (330.0, 120.0)          # a dark mark on the part: the fixture locator (locate.blob) finds the part by it
LABEL_OFFSET = (LABEL_AT[0] - 329.5, LABEL_AT[1] - 119.5)       # taught: code label relative to the located mark
SECOND_OFFSET = (SECOND_AT[0] - 329.5, SECOND_AT[1] - 119.5)    # taught: print-only sticker relative to the mark


def fixture_world(mark: bool = True, shift: tuple[int, int] = (0, 0)) -> np.ndarray:
    """The label world with a locator mark; shift = the whole part moved by (dx, dy) overview px."""
    img = world(second_label=True)
    if mark:
        x, y = int(MARK_AT[0] * WORLD), int(MARK_AT[1] * WORLD)
        img[y - 24:y + 24, x - 24:x + 24] = 10
    return np.roll(img, (shift[1] * WORLD, shift[0] * WORLD), axis=(0, 1)) if shift != (0, 0) else img


def fixture_program(**aim: Any) -> Program:
    """No label search: the locator places both aimed shots (a code label and a sticker) at taught spots."""
    locator = tool("locator", "locate.blob", roi_rect(MARK_AT[0], MARK_AT[1], 80, 80),
                   params={"polarity": "dark", "threshold_mode": "fixed", "threshold": 30.0, "orientation": "none"})
    read = tool("code", "code.read", WHOLE, camera_role="label",
                params={"search": "anywhere", "formats": ["DataMatrix"], "expected_regex": r"PTZ-OK-\d{4}"})
    paper = tool("sticker_paper", "presence.area", roi_rect((OV_W - 1) / 2.0, (OV_H - 1) / 2.0, 100, 40),
                 camera_role="sticker", params={"mode": "bright", "threshold": 200.0},
                 limits={"area_pct": Limits(lo=50.0)})
    cams = [CameraRole(role="main", features=dict(HOME)),
            CameraRole(role="label", aim=aim_spec(target_tool="locator", target_offset_mm=LABEL_OFFSET, **aim)),
            CameraRole(role="sticker", aim=aim_spec(target_tool="locator", target_offset_mm=SECOND_OFFSET, **aim))]
    return Program(number=34, name="Fixture", max_cycle_ms=60000, cameras=cams, tools=[locator, read, paper],
                   resources={"regression": {"ok": [], "ng": []}})


def test_target_point_carries_a_fixed_offset_through_the_locator_pose():
    located = ToolResult("locator", ToolStatus.OK, pose=Pose2D(100.0, 50.0, 0.0, 2.0))
    assert aimmod.target_point(located) == (100.0, 50.0)                      # no offset: the tool's origin
    assert aimmod.target_point(located, (10.0, -5.0)) == (120.0, 40.0)        # 2 px per mm
    turned = ToolResult("locator", ToolStatus.OK, pose=Pose2D(100.0, 50.0, np.pi / 2, 1.0))
    x, y = aimmod.target_point(turned, (10.0, 0.0))
    assert abs(x - 100.0) < 1e-9 and abs(y - 60.0) < 1e-9                    # a turned part turns the spot with it
    assert aimmod.target_point(ToolResult("locator", ToolStatus.OK), (1.0, 1.0)) is None


def test_aims_without_a_fixed_offset_keep_their_signature():
    plain = ptz_program()
    assert b"target_offset_mm" not in plain.canonical_json()
    code_cam = plain.cameras[1]
    fixed_cam = code_cam.model_copy(update={"aim": code_cam.aim.model_copy(update={"target_offset_mm": (5.0, 0.0)})})
    fixed = plain.model_copy(update={"cameras": [plain.cameras[0], fixed_cam]})
    assert b'"target_offset_mm":[5.0,0.0]' in fixed.canonical_json()
    assert fixed.plc_signature() != plain.plc_signature()
    with pytest.raises(pydantic.ValidationError):
        aim_spec(target_offset_mm=(float("nan"), 0.0))


def test_fixture_program_aims_at_both_taught_spots_in_one_trip(make_station):
    rig = make_station(fixture_world(), fixture_program())
    res = rig.station.trigger(user="alice")
    tools = by_id(res)
    assert res.total == TotalStatus.OK, [(t.tool_id, t.status.name, t.message) for t in res.tools]
    assert tools["code"].values["text"] == TEXT
    assert tools["sticker_paper"].values["area_pct"] > 80                   # the sticker fills the close-up centre
    applied = rig.fleet.applied
    zoomed = [i for i, a in enumerate(applied) if a.get("Zoom") == 12000]
    assert [(applied[i]["Pan"], applied[i]["Tilt"]) for i in zoomed][::2] == [(-4, -2), (5, 2)]   # label, sticker
    homes = [i for i, a in enumerate(applied) if a.get("Zoom") == 0 and "Width" not in a]
    assert len(homes) == 1 and homes[0] > zoomed[-1]                        # no trip home between the two spots
    assert set(res.evidence) >= {"main", "label", "sticker"}
    assert res.timings_ms["aim_label"] > 0 and res.timings_ms["aim_sticker"] > 0


def test_fixture_aims_follow_the_part_where_the_locator_finds_it(make_station):
    rig = make_station(fixture_world(shift=(30, 0)), fixture_program())    # the part sits 30 px to the right
    res = rig.station.trigger(user="alice")
    assert res.total == TotalStatus.OK, [(t.tool_id, t.status.name, t.message) for t in res.tools]
    zoomed = [a for a in rig.fleet.applied if a.get("Zoom") == 12000]
    assert (zoomed[0]["Pan"], zoomed[0]["Tilt"]) == (-3, -2)               # (130 + 30 - 239.5) / 30 px per degree


def test_fixture_without_the_part_is_ng_and_never_moves(make_station):
    rig = make_station(fixture_world(mark=False), fixture_program())
    res = rig.station.trigger(user="alice")
    tools = by_id(res)
    assert res.total == TotalStatus.NG and res.first_fail == "locator"
    assert tools["code"].status == ToolStatus.NOT_EXECUTED and tools["sticker_paper"].status == ToolStatus.NOT_EXECUTED
    assert not any(a.get("Zoom") == 12000 for a in rig.fleet.applied)


# ------------------------------------------------------------------ an edited draft's settings reach the camera (2026-11-22)
def test_an_edited_drafts_camera_settings_are_written_before_the_next_grab(make_station):
    """A draft keeps its number and revision while it is edited; its new camera settings must still reach the camera
    before the next overview grab. Live: an exposure edit ran the next trigger with the old exposure (the pending
    return home re-applied the old view settings and the profile cache, keyed by number and revision, skipped)."""
    program = ptz_program()
    program.cameras[0].features["ExposureTime"] = 5000.0
    rig = make_station(world(), program)
    assert rig.station.trigger(user="alice").total == TotalStatus.OK
    draft = rig.programs.get(program.number, 1)
    edited = draft.model_copy(deep=True)
    edited.cameras[0].features["ExposureTime"] = 2500.0
    saved = rig.programs.save_draft(edited, "alice")
    assert (saved.number, saved.revision) == (draft.number, draft.revision)          # edited in place
    rig.station.set_trial(saved.number, saved.revision, "alice")
    first = len(rig.fleet.applied)
    assert rig.station.trigger(user="alice").total == TotalStatus.OK
    applied = rig.fleet.applied[first:]
    zoom_in = next(i for i, a in enumerate(applied) if a.get("Zoom") == 12000)       # the aimed shot: after the grab
    exposures = [a["ExposureTime"] for a in applied[:zoom_in] if "ExposureTime" in a]
    assert exposures and exposures[-1] == 2500.0, exposures                          # the overview used the edit


def test_an_edited_home_view_is_reached_before_the_next_grab(make_station):
    """The armed draft's overview view (Pan) is edited in Program Studio while the camera is returning from an aimed
    shot (no re-arm): the next trigger lets the camera get to the new view instead of failing once with 'did not
    return to Pan ...'."""
    program = ptz_program()
    rig = make_station(world(), program)
    assert rig.station.trigger(user="alice").total == TotalStatus.OK            # leaves a return trip pending
    edited = rig.programs.get(program.number, 1).model_copy(deep=True)
    edited.cameras[0].features["Pan"] = 3
    rig.programs.save_draft(edited, "alice")                                   # same number and revision
    first = len(rig.fleet.applied)
    res = rig.station.trigger(user="alice")
    assert res.total == TotalStatus.OK, [(t.tool_id, t.status.name, t.message) for t in res.tools]
    applied = rig.fleet.applied[first:]
    zoom_in = next(i for i, a in enumerate(applied) if a.get("Zoom") == 12000)
    assert [a["Pan"] for a in applied[:zoom_in] if a.get("Zoom") == 0][-1] == 3     # the overview from the new view


# ------------------------------------------------------------------ labels anywhere: search first, taught spot reported (2026-11-22)
MOVED_AT = (250.0, 210.0)         # the same code label stuck elsewhere on the part


def label_world(at: tuple[float, float] | None) -> np.ndarray:
    """fixture_world with its code label at another place on the part (at), or without it (None)."""
    img = fixture_world()
    code = code_image(TEXT, "DataMatrix", 4)
    h, w = code.shape[0] + 60, code.shape[1] + 150                       # the label patch of world()
    y0, x0 = int(LABEL_AT[1] * WORLD - h / 2), int(LABEL_AT[0] * WORLD - w / 2)
    lab = img[y0:y0 + h, x0:x0 + w].copy()
    img[y0:y0 + h, x0:x0 + w] = world(label=False)[y0:y0 + h, x0:x0 + w]  # bare part where it used to be
    if at is not None:
        y1, x1 = int(at[1] * WORLD - h / 2), int(at[0] * WORLD - w / 2)
        img[y1:y1 + h, x1:x1 + w] = lab
    return img


def search_program() -> Program:
    """Program 11's pattern: a code.find over the whole located part is the aim target, so the close-up goes where the
    label is; a report-only code.find at the taught spot says when it is not at its usual place."""
    locator = tool("locator", "locate.blob", roi_rect(MARK_AT[0], MARK_AT[1], 80, 80),
                   params={"polarity": "dark", "threshold_mode": "fixed", "threshold": 30.0, "orientation": "none"})
    find = tool("find", "code.find", roi_rect(-89.5, 15.5, 440, 250), fixture="locator",
                params={"kinds": "labels", "min_area_mm2": 1500.0})                       # whole part, labels only
    usual = tool("usual", "code.find", roi_rect(LABEL_OFFSET[0], LABEL_OFFSET[1], 150, 100), fixture="locator",
                 params={"kinds": "labels", "min_area_mm2": 1500.0}, gating=False)
    read = tool("code", "code.read", WHOLE, camera_role="label",
                params={"search": "anywhere", "formats": ["DataMatrix"], "expected_regex": r"PTZ-OK-\d{4}"})
    cams = [CameraRole(role="main", features=dict(HOME)), CameraRole(role="label", aim=aim_spec(target_tool="find"))]
    return Program(number=35, name="Label search", max_cycle_ms=60000, cameras=cams,
                   tools=[locator, find, usual, read], resources={"regression": {"ok": [], "ng": []}})


@pytest.mark.parametrize("at, pan_tilt, usual", [(LABEL_AT, (-4, -2), "OK"), (MOVED_AT, (0, -3), "NG")])
def test_the_close_up_follows_the_label_wherever_it_is_on_the_part(make_station, at, pan_tilt, usual):
    rig = make_station(label_world(at), search_program())
    res = rig.station.trigger(user="alice")
    tools = by_id(res)
    assert res.total == TotalStatus.OK, [(t.tool_id, t.status.name, t.message) for t in res.tools]
    assert tools["code"].values["text"] == TEXT                                # read where it was found
    zoomed = [a for a in rig.fleet.applied if a.get("Zoom") == 12000]
    assert (zoomed[0]["Pan"], zoomed[0]["Tilt"]) == pan_tilt
    assert tools["usual"].status == ToolStatus.REPORT_ONLY and tools["usual"].values["judgement"] == usual


def test_a_label_missing_from_the_part_is_ng_and_nothing_is_read(make_station):
    rig = make_station(label_world(None), search_program())
    res = rig.station.trigger(user="alice")
    tools = by_id(res)
    assert res.total == TotalStatus.NG and res.first_fail == "find"
    assert tools["code"].status == ToolStatus.NOT_EXECUTED and "text" not in tools["code"].values
    assert not any(a.get("Zoom") == 12000 for a in rig.fleet.applied)



# ------------------------------------------------------- Jarvis 2026-11-22: overview focus from above, self-healing
def test_the_overview_focus_is_written_last_and_approached_from_above(make_station):
    # The ValueHD's focus move was cut short by the pan/tilt/zoom writes that follow it in one batch (asked 14900, it
    # stopped at 14230): the overview was blurred and every trigger NOT EVALUATED. The focus is now written on its
    # own after the other settings; with aimed shots (overshoot 300) it lands above first and comes down onto it.
    rig = make_station(world(second_label=True), tour_program())
    res = rig.station.trigger(user="alice")
    assert res.total == TotalStatus.OK, [(t.tool_id, t.status.name, t.message) for t in res.tools]
    first = rig.fleet.applied.index(dict(HOME))
    assert rig.fleet.applied[first + 1] == {"FocusAuto": "Off", "Focus": HOME["Focus"] + 300}
    assert rig.fleet.applied[first + 2] == {"FocusAuto": "Off", "Focus": HOME["Focus"]}


def test_without_aimed_shots_the_overview_focus_is_written_again_on_its_own(make_station):
    rig = make_station(world(), ptz_program())
    rig.station.trigger(user="alice")
    first = rig.fleet.applied.index(dict(HOME))
    assert rig.fleet.applied[first + 1] == {"FocusAuto": "Off", "Focus": HOME["Focus"]}


def test_camera_settings_are_written_again_after_a_not_evaluated_inspection(make_station, monkeypatch):
    rig = make_station(world(), ptz_program())
    assert rig.station.trigger(user="alice").total == TotalStatus.OK
    writes = sum(1 for a in rig.fleet.applied if a == dict(HOME))
    real = rig.station._evidence.save_image

    def disk_full(*args, **kw):
        raise OSError("disk full")

    monkeypatch.setattr(rig.station._evidence, "save_image", disk_full)
    assert rig.station.trigger(user="alice").total == TotalStatus.NOT_EVALUATED
    assert not rig.station._profile_keys
    monkeypatch.setattr(rig.station._evidence, "save_image", real)
    assert rig.station.trigger(user="alice").total == TotalStatus.OK
    assert sum(1 for a in rig.fleet.applied if a == dict(HOME)) > writes


def _reports_its_position(rig: Any) -> None:
    rig.fleet.controls = lambda serial: {"controls": {k: {"value": v} for k, v in rig.fleet.state.items()}}


def test_a_camera_moved_since_the_last_inspection_is_set_up_again(make_station):
    # A power cycle sends the ValueHD to its own home with autofocus on; the station kept its cached settings and
    # judged that view as "no part" until the program changed (2026-11-22). One read-only control read per trigger.
    rig = make_station(world(), settings_program(max_cycle_ms=30000))
    _reports_its_position(rig)
    assert rig.station.trigger(user="alice").total == TotalStatus.OK
    writes = rig.fleet.applied.count(dict(HOME))
    assert rig.station.trigger(user="alice").total == TotalStatus.OK
    assert rig.fleet.applied.count(dict(HOME)) == writes              # still in place: nothing written
    rig.fleet.state.update(Pan=4, Tilt=-3, Focus=15000)                # power cycle
    assert rig.station.trigger(user="alice").total == TotalStatus.OK
    assert rig.fleet.applied.count(dict(HOME)) > writes                # written again


def test_a_camera_moved_after_an_aimed_tour_is_sent_home_and_waited_for(make_station):
    # The return trip from the last close-up is confirmed before the next part; a camera moved meanwhile reported
    # "did not return to Pan=0" and the part was NOT EVALUATED. Now the station waits for it to get there.
    rig = make_station(world(), ptz_program())
    _reports_its_position(rig)
    assert rig.station.trigger(user="alice").total == TotalStatus.OK
    rig.fleet.state.update(Pan=4, Tilt=-3, Focus=15000)                # power cycle between two parts
    res = rig.station.trigger(user="alice")
    assert res.total == TotalStatus.OK, [(t.tool_id, t.status.name, t.message) for t in res.tools]


def test_settings_changed_by_hand_are_replaced_before_the_next_inspection(make_station):
    rig = make_station(world(), ptz_program())
    assert rig.station.trigger(user="alice").total == TotalStatus.OK
    writes = rig.fleet.applied.count(dict(HOME))
    rig.station.forget_camera_settings()
    assert rig.station.trigger(user="alice").total == TotalStatus.OK
    assert rig.fleet.applied.count(dict(HOME)) > writes                # written again


def test_driver_small_range_position_mismatch_is_not_hidden_by_legacy_tolerance():
    from types import SimpleNamespace
    from clcvision.runtime.aim import _applied_position

    applied = SimpleNamespace(read_back={"Zoom": 0}, mismatches={"Zoom": (50, 0), "Width": (3840, 1920)})
    assert _applied_position(applied, {"Zoom": 50}) == {"Zoom": (50, 0)}
