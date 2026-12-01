"""Night 2 (2026-11-23, Jarvis): the automatic trigger (a part placed in the holder and still is inspected once) and
the Test-mode test set (the station tells the white and the black arch liner apart among programs on trial)."""
from __future__ import annotations

import contextlib
import threading
from datetime import datetime, timezone
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from clcvision.model.status import TotalStatus
from clcvision.runtime import autotrigger as AT
from clcvision.runtime.autoselect import AutoSelect
from clcvision.runtime.services import ServiceError
from tests.test_runtime_aim import make_station, ptz_program, world  # noqa: F401 (fixture)


# ---------------------------------------------------------------------------------------------- pictures
def holder(gain: float = 1.0, seed: int = 0) -> np.ndarray:
    """The empty holder: a fixed textured scene with a little sensor noise; gain = another exposure."""
    img = np.full((360, 640, 3), 70, np.float32)
    for x in range(0, 640, 80):
        img[:, x:x + 12] = 120
    cv2.rectangle(img, (40, 40), (600, 320), (160, 160, 160), 6)
    img += np.random.default_rng(seed).normal(0, 2, img.shape)
    return np.clip(img * gain, 0, 255).astype(np.uint8)


def with_part(x: int = 200, seed: int = 0, dark: bool = True) -> np.ndarray:
    img = holder(seed=seed)
    cv2.rectangle(img, (x, 110), (x + 230, 250), (25, 25, 25) if dark else (235, 235, 235), -1)
    return img


# ---------------------------------------------------------------------------------------------- the watcher
def test_the_watcher_inspects_once_per_part_after_it_is_still():
    w = AT.Watcher(AT.small_view(holder()))
    t = [0.0]

    def feed(img: np.ndarray) -> bool:
        t[0] += 0.2
        return w.step(AT.small_view(img), t[0])

    assert not any(feed(holder(seed=s)) for s in range(1, 4)) and w.state == "empty"
    assert not any(feed(with_part(x, seed=s)) for s, x in zip(range(10, 13), (120, 160, 200)))   # sliding in
    assert w.state == "settling"
    fires = [feed(with_part(200, seed=s)) for s in range(20, 28)]                                 # still, 1.6 s
    assert fires.count(True) == 1 and w.state == "waiting_removal"
    assert not any(feed(holder(seed=s)) for s in range(30, 34)) and w.state == "empty"
    fires = [feed(with_part(260, seed=s, dark=False)) for s in range(40, 50)]                     # the next part
    assert fires.count(True) == 1


def test_a_part_taken_away_before_it_is_still_is_not_inspected():
    w = AT.Watcher(AT.small_view(holder()))
    seq = [with_part(150, 1), with_part(190, 2), holder(seed=3), holder(seed=4)]
    assert not any(w.step(AT.small_view(img), 0.2 * i) for i, img in enumerate(seq)) and w.state == "empty"


def test_another_exposure_is_not_taken_for_a_part():
    # the white and the black program write different exposures: the empty holder must still look empty
    ref = AT.small_view(holder())
    assert AT.changed_share(AT.small_view(holder(gain=1.4, seed=3)), ref) < AT.REMOVED_SHARE
    assert AT.changed_share(AT.small_view(with_part(200, seed=4)), ref) > AT.PRESENT_SHARE


# ---------------------------------------------------------------------------------------------- the trigger loop
class StubStation:
    def __init__(self) -> None:
        self.mode, self.busy, self.station_id, self.serial = "test", False, "s1", "CAM-1"
        self._trigger_lock = threading.Lock()
        self._fleet = self
        self.frames: list[np.ndarray] = []
        self.triggers: list[tuple[str, str]] = []
        self.audited: list[str] = []
        self._audit = SimpleNamespace(log=lambda action, user, data: self.audited.append(action))
        self._clock = lambda: datetime(2026, 11, 23, 22, 0, tzinfo=timezone.utc)

    def grab(self, station_id: str, role: str, timeout_ms: int = 0) -> SimpleNamespace:
        return SimpleNamespace(image=self.frames.pop(0), camera_serial=self.serial)

    def binding(self, station_id: str, role: str) -> SimpleNamespace:
        return SimpleNamespace(serial=self.serial)

    def watch_role(self) -> str:
        return "main"

    def trigger(self, *, source: str, user: str, test: bool = False) -> None:
        assert test is True                                          # an automatic inspection is always TEST
        self.triggers.append((source, user))

    def _emit_status(self) -> None:
        pass


def make_at(tmp_path, stub: StubStation) -> AT.AutoTrigger:
    t = [0.0]

    def clock() -> float:
        t[0] += 0.2
        return t[0]
    return AT.AutoTrigger(stub, tmp_path, clock=clock, period_s=60)   # the thread never looks on its own here


def test_auto_trigger_needs_test_mode_and_an_empty_holder_from_this_camera(tmp_path):
    st = StubStation()
    at = make_at(tmp_path, st)
    with pytest.raises(ServiceError):
        at.enable(True, "alice")                                   # no empty holder taught yet
    st.frames = [holder()]
    at.teach_reference("alice")
    st.mode = "production"
    with pytest.raises(ServiceError):
        at.enable(True, "alice")
    st.mode, st.serial = "test", "CAM-2"
    with pytest.raises(ServiceError):
        at.enable(True, "alice")                                   # another camera: teach the holder again
    st.serial = "CAM-1"
    assert at.enable(True, "alice")["enabled"] is True
    assert "station.auto_trigger_reference" in st.audited and "station.auto_trigger" in st.audited
    at.stop()


def test_auto_trigger_inspects_each_part_once_and_stops_in_production(tmp_path):
    st = StubStation()
    at = make_at(tmp_path, st)
    st.frames = [holder()]
    at.teach_reference("alice")
    at.enable(True, "alice")
    st.frames = ([holder(seed=s) for s in range(1, 3)] + [with_part(200, seed=s) for s in range(3, 10)]
                 + [holder(seed=s) for s in range(10, 13)] + [with_part(220, seed=s, dark=False) for s in range(13, 20)])
    while st.frames:
        at.tick()
    assert st.triggers == [("auto", "auto-trigger")] * 2
    assert at.status()["inspections"] == 2
    st.busy = True
    st.frames = [with_part(200, seed=30)]
    assert at.tick() is False and st.frames                       # no look while an inspection runs
    st.busy, st.mode = False, "production"
    at.tick()
    s = at.status()
    assert s["enabled"] is False and "Production" in s["message"]
    at.stop()


def test_the_empty_holder_survives_a_restart(tmp_path):
    st = StubStation()
    make_at(tmp_path, st)
    at = make_at(tmp_path, st)
    st.frames = [holder()]
    at.teach_reference("alice")
    s = make_at(tmp_path, st).status()
    assert s["reference"] is True and s["reference_camera"] == "CAM-1" and s["enabled"] is False


# ---------------------------------------------------------------------------------------------- the test set
class KV:
    def __init__(self) -> None:
        self.d: dict = {}

    def kv_get(self, key, default=None):
        return self.d.get(key, default)

    def kv_set(self, key, value) -> None:
        self.d[key] = value

    def transaction(self):
        return contextlib.nullcontext()


def prog(number: int, revision: int = 1) -> SimpleNamespace:
    return SimpleNamespace(number=number, revision=revision, name=f"P{number}", state="draft", cameras=[], resources={},
                           tools=[SimpleNamespace(enabled=True, gating=True)])


class Progs:
    def __init__(self, *programs: SimpleNamespace) -> None:
        self.by_key = {(p.number, p.revision): p for p in programs}

    def get(self, number, revision=None):
        if (number, revision) in self.by_key:
            return self.by_key[(number, revision)]
        raise ServiceError("not-found", "no such program", "")

    def list(self):
        return list(self.by_key.values())


def identifier(best: int | None, confidence: float = 0.9) -> SimpleNamespace:
    def identify(images, programs, prefer=None, **kw):
        return {"best": None if best is None else {"number": best, "name": f"P{best}"}, "confidence": confidence,
                "margin": 0.3, "decided_by": "locator", "candidates": [],
                "text": "No program's locator found the part in this image."}
    return SimpleNamespace(identify=identify)


SET = [{"number": 31, "revision": 1}, {"number": 32, "revision": 2}]


def selector(best: int | None = 32, confidence: float = 0.9, enable: bool = True) -> AutoSelect:
    sel = AutoSelect(KV(), SimpleNamespace(log=lambda *a: None), Progs(prog(31), prog(32, 2)),
                     identifier=identifier(best, confidence))
    if enable:
        sel.update_test_set({"enabled": True, "programs": SET}, "eng", mode="test")
    return sel


def test_the_test_set_needs_two_programs_test_mode_and_existing_revisions():
    sel = selector(enable=False)
    with pytest.raises(ServiceError):
        sel.update_test_set({"enabled": True, "programs": SET[:1]}, "eng", mode="test")
    with pytest.raises(ServiceError):
        sel.update_test_set({"enabled": True, "programs": SET}, "eng", mode="production")
    with pytest.raises(ServiceError):
        sel.update_test_set({"programs": [{"number": 33, "revision": 1}]}, "eng", mode="test")
    ts = sel.update_test_set({"enabled": True, "programs": SET + SET[:1]}, "eng", mode="test")
    assert ts["enabled"] is True and ts["programs"] == SET                # duplicates dropped


def test_the_test_set_switches_to_the_program_that_recognises_the_part():
    sel = selector(best=32)
    d = sel.decide(None, prog(31), {"main": np.zeros((4, 4), np.uint8)}, "test")
    assert d.kind == "test_set" and d.action == "switched" and d.revision == 2
    calls = []
    station = SimpleNamespace(set_trial=lambda n, r, u: calls.append((n, r, u)),
                              _resolve_program=lambda: (prog(32, 2), []), _reasons=lambda p, r, purpose: [])
    assert sel.apply(station, d, "engineering").number == 32 and calls == [(32, 2, "auto-identify")]
    assert d.tool_result().values["kind"] == "test_set"
    assert sel.decide(None, prog(31), {}, "production") is None            # never in Production mode
    # not recognised: nobody judges the part (NOT EVALUATED), the current program does not (lane REVIEW R2)
    assert selector(best=32, confidence=0.3).decide(None, prog(31), {}, "test").action == "unrecognised"
    assert selector(best=None).decide(None, prog(31), {}, "test").action == "unrecognised"
    assert selector(best=31).decide(None, prog(31), {}, "test").action == "confirmed"


def test_a_station_with_a_test_set_judges_each_part_with_the_program_that_recognises_it(make_station):
    rig = make_station(world(), ptz_program())
    first = rig.station.trial()
    second = rig.programs.save_draft(ptz_program().model_copy(update={"number": 98, "name": "second part"}), "alice")
    rig.station.auto_select.update_test_set(
        {"enabled": True, "programs": [{"number": first["number"], "revision": first["revision"]},
                                       {"number": second.number, "revision": second.revision}]}, "alice", mode="test")
    rig.station.auto_select.identifier = identifier(second.number)
    res = rig.station.trigger(user="alice")
    assert res.total == TotalStatus.OK and res.program_number == second.number
    assert rig.station.trial()["number"] == second.number
    tool = next(t for t in res.tools if t.tool_id == "_identify")
    assert tool.values["kind"] == "test_set" and tool.values["action"] == "switched"
    status = rig.station.status()
    assert status["test_set"]["enabled"] is True and status["auto_trigger"]["available"] is True


def test_unrecognised_part_still_gets_a_label_read_attempt_but_cannot_pass(make_station):
    program = ptz_program()
    program.resources["required_checks"] = {
        "code": {"type": "code.read", "camera_role": "code", "fixture": None, "minimums": {},
                 "fixed_params": {"formats": ["DataMatrix"]}},
    }
    rig = make_station(world(), program)
    second = rig.programs.save_draft(program.model_copy(update={"number": 98}), "alice")
    picks = [{"number": p.number, "revision": p.revision} for p in (program, second)]
    rig.station.auto_select.update_test_set({"enabled": True, "programs": picks}, "alice", mode="test")
    rig.station.auto_select.identifier = identifier(None)
    result = rig.station.trigger(user="alice")
    assert result.total == TotalStatus.NOT_EVALUATED and "main" in result.evidence
    checks = {t.tool_id: t for t in result.tools}
    assert checks["_identify"].values["action"] == "unrecognised"
    assert not checks["_label_overview"].gating and result.timings_ms["label_overview"] > 0


def test_the_api_answers_on_a_station_without_these_features(tmp_path):
    from fastapi.testclient import TestClient
    from clcvision.web.app import create_app
    from clcvision.web.fakes import build_fake_context
    client = TestClient(create_app(build_fake_context(data_dir=tmp_path), version="test"))
    assert client.get("/api/station/auto-trigger").json()["available"] is False
    assert client.get("/api/station/test-set").json()["available"] is False
    r = client.post("/api/station/auto-trigger", json={"enabled": True}, headers={"Cookie": "clcv_user=Jarvis%7Ctechnician"})
    assert r.status_code >= 400


# ---------------------------------------------------------------------------------------------- tool limits (setup lane)
def _small_sticker(text_x: int) -> np.ndarray:
    """A die-cut sticker at the fixed camera's scale: 200 x 51 px, rounded corners, on the dark part."""
    p = np.full((61, 210), 40, np.uint8)
    r = 9
    cv2.rectangle(p, (5 + r, 5), (204 - r, 55), 228, -1)
    cv2.rectangle(p, (5, 5 + r), (204, 55 - r), 228, -1)
    for cx, cy in ((5 + r, 5 + r), (204 - r, 5 + r), (5 + r, 55 - r), (204 - r, 55 - r)):
        cv2.circle(p, (cx, cy), r, 228, -1)
    cv2.putText(p, "7/28/2026", (text_x, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.62, 25, 2, cv2.LINE_AA)
    cv2.putText(p, "6:27:24PM", (text_x, 50), cv2.FONT_HERSHEY_SIMPLEX, 0.62, 25, 2, cv2.LINE_AA)
    return p


def test_a_small_sticker_with_print_close_to_its_edge_is_not_taken_for_cut_print():
    from clcvision.tools import text as T
    good = _small_sticker(9)                       # print about 4 px inside the paper, as on the fixed camera
    assert not T.print_runs_off(good)
    cut = _small_sticker(9)
    cut[18:48, 4:8] = 22                           # a stroke over the sticker's edge
    assert T.print_runs_off(cut)


def test_the_code_finder_takes_a_label_up_to_five_to_one():
    from clcvision.tools import code as C
    assert C.MAX_ASPECT == 5.0
    gray = np.full((300, 600), 40, np.uint8)
    cv2.rectangle(gray, (100, 130), (330, 180), 230, -1)        # 230 x 50: 4.6 to 1, like a long date sticker
    cv2.putText(gray, "7/28/2026 6:27PM", (108, 162), cv2.FONT_HERSHEY_SIMPLEX, 0.6, 20, 2)
    kinds = [k for k, box, _ in C.code_blobs(gray) if k == "label"]
    assert kinds, "the long sticker is not a label candidate"


# ---------------------------------------------------------------------------------------------- QA lane findings
def test_an_unplugged_camera_makes_the_station_not_ready_in_test_mode(make_station):
    rig = make_station(world(), ptz_program())
    assert rig.station.status()["ready"] is True
    rig.fleet.cameras = lambda: [{"identity": {"serial": "PTZ0001"}, "present": False, "status": "weak-identity"}]
    st = rig.station.status()
    why = [r for r in st["not_ready_reasons"] if "not connected" in str(r)]
    assert st["ready"] is False and why and "Use for this station" in str(why[0])
    # (Test-mode triggers are not gated by design: on the real station the grab of an unplugged camera gives
    # NOT EVALUATED; the lamp and the reason are what changed)
    rig.fleet.cameras = lambda: [{"identity": {"serial": "PTZ0001"}, "present": True}]
    assert rig.station.status()["ready"] is True
    rig.fleet.cameras = lambda: []                                   # unknown in Test mode: not blocked
    assert rig.station.status()["ready"] is True


def test_exposure_on_a_black_part_is_judged_on_the_label_paper():
    from clcvision.setup import readability as R
    from tests.test_night2_setup import REGION, scene
    img = scene(4.0)
    black = img.copy()
    dark = (img < 150).all(axis=2) if img.ndim == 3 else img < 150
    black[dark] = 10                                                 # everything but paper: a black part
    ex = R.check(black, REGION)["exposure"]
    assert ex["verdict"] == "ok", ex
    dim = (img * 0.25).astype(np.uint8)
    assert R.check(dim, REGION)["exposure"]["verdict"] == "too_dark"


def test_tool_frames_on_the_picture_carry_the_tool_name():
    from clcvision.tools.common import short_label
    assert short_label(SimpleNamespace(name="Paint colour (Midnight)", id="part_colour")) == "Paint colour (Midnight)"
    assert short_label(SimpleNamespace(name="", id="dm_code")) == "dm_code"
    long = short_label(SimpleNamespace(name="Data Matrix (RH arch liner, Midnight 1AW)", id="dm_code"))
    assert len(long) == 28 and long.endswith("\u2026")

