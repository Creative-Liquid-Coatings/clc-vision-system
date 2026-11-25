"""Lane FIX2: PLC test panel messages (QA3-B #17) and PTZ texts / panorama size (QA3-B #6, #10)."""
from __future__ import annotations

import pytest

from clcvision.plc.service import PlcServiceImpl
from clcvision.ptz.model import around_view, default_model
from clcvision.ptz.panorama import plan_panorama
from clcvision.ptz.service import job_name
from clcvision.runtime.services import ServiceError
from tests.test_runtime_fakes import Rig, wait_for

RANGES = {"pan": {"min": -170.0, "max": 170.0, "step": 0.1, "default": 0.0},
          "tilt": {"min": -90.0, "max": 90.0, "step": 0.1, "default": 0.0},
          "zoom": {"min": 0.0, "max": 16384.0, "step": 1.0, "default": 0.0}}


@pytest.fixture()
def svc(tmp_path):
    rig = Rig(tmp_path, mode="test")
    s = PlcServiceImpl(rig.settings, rig.station, rig.programs)
    s.start()
    yield rig, s
    s.stop()
    rig.close()


# ------------------------------------------------------------------ 7. PLC test panel
def test_challenge_without_a_part_number_says_what_to_enter(svc):
    _, s = svc
    s.virtual_plc("start")
    with pytest.raises(ServiceError) as err:
        s.virtual_plc("challenge")
    assert err.value.message == "Enter the challenge part number (for example CH-101)."
    assert "None" not in err.value.message
    with pytest.raises(ServiceError) as err:
        s.virtual_plc("challenge", part="abc")
    assert err.value.message == '"abc" is not a challenge part number.' and "CH-101" in err.value.action
    out = s.virtual_plc("challenge", part="CH-101")
    assert out["message"] == "Challenge requested for CH-101."


def test_every_panel_action_answers_with_a_message(svc):
    _, s = svc
    assert "running" in s.virtual_plc("start")["message"]
    assert wait_for(lambda: s.snapshot()["plc_heartbeat_ok"])
    out = s.virtual_plc("load", number=7)
    assert out["message"].startswith("No.007 rev") and "loaded" in out["message"]
    assert wait_for(lambda: s.snapshot()["input"]["TriggerReady"])
    out = s.virtual_plc("trigger", part_seq=11)
    assert out["message"].startswith("Part 11 triggered")
    assert s.virtual_plc("inhibit")["message"].startswith("Triggers inhibited")
    assert s.virtual_plc("release_inhibit")["message"] == "Triggers enabled."
    assert s.virtual_plc("stop")["message"].startswith("PLC test panel stopped")


def test_a_failed_load_and_a_refused_trigger_are_said_in_words(svc):
    rig, s = svc
    s.virtual_plc("start")
    assert wait_for(lambda: s.snapshot()["plc_heartbeat_ok"])
    out = s.virtual_plc("load", number=999)                  # no such program on the station
    assert out["message"].startswith("No.999 was not loaded"), out["message"]
    s.virtual_plc("inhibit")
    out = s.virtual_plc("trigger", part_seq=5)
    assert out["message"].startswith("Part 5 was not inspected"), out["message"]


# ------------------------------------------------------------------ 8. PTZ
def test_running_job_names_are_words():
    assert job_name("ptz-calibrate") == "A calibration"
    assert job_name("ptz-panorama") == "A panorama"
    assert job_name("scour") == "A deep inspection"
    assert job_name("auto-build").startswith("A program build")
    assert job_name("ptz-new-thing") == "Another camera job (new thing)"
    for kind in ("ptz-calibrate", "ptz-panorama", "scour", "zoom-read", "auto-build"):
        assert kind not in job_name(kind) and job_name(kind)[0].isupper()          # words, never the raw kind


@pytest.mark.parametrize("zoom", [0.0, 4000.0, 12000.0])
@pytest.mark.parametrize("pose", [{"pan": 0.0, "tilt": 0.0}, {"pan": 40.0, "tilt": 20.0}])
def test_around_the_current_view_is_three_by_three(zoom, pose):
    m = default_model("PTZSIM-01", RANGES, 1280, 720, name="PTZ simulator")
    pr, tr = around_view(m, {**pose, "zoom": zoom}, zoom)
    assert len(plan_panorama(m, zoom, pr, tr)) == 9


def test_the_panorama_route_plans_at_the_zoom_it_measured_and_says_how_many():
    import inspect

    from clcvision.web.routes import ptz as route
    src = inspect.getsource(route.ptz_panorama)
    assert "zoom=zoom" in src and '"pictures": pictures' in src and "overlap=body.overlap" in src
