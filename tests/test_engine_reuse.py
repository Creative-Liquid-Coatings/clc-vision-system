"""The station's aim target search (phase 1) runs the program's overview tools; the final execution takes over the
results of the tools that run before the first aimed-role tool instead of computing them again (2026-11-22 night:
about 0.18 s a part on the fixture programs)."""
import numpy as np

from clcvision import engine
from clcvision.model.program import CameraRole, Program
from clcvision.runtime.aim import overview_program
from clcvision.testing.synth import code_image
from clcvision.tools import base as tool_base
from tests.test_runtime_aim import HOME, OV_H, OV_W, WHOLE, aim_spec, tool


def _program() -> Program:
    find = tool("find", "code.find", WHOLE)
    read = tool("code", "code.read", WHOLE, camera_role="code", params={"search": "anywhere", "formats": ["DataMatrix"]})
    after = tool("after", "code.find", WHOLE, params={"kinds": "labels"})
    return Program(number=77, name="reuse", max_cycle_ms=30000,
                   cameras=[CameraRole(role="main", features=dict(HOME)), CameraRole(role="code", aim=aim_spec())],
                   tools=[find, read, after], resources={"regression": {"ok": [], "ng": []}})


def _images() -> dict[str, np.ndarray]:
    main = np.full((OV_H, OV_W), 70, np.uint8)
    code = code_image("REUSE-0001", "DataMatrix", 3)
    h, w = code.shape
    main[40:40 + h + 20, 60:60 + w + 40] = 225                     # a printed label for code.find
    main[50:50 + h, 70:70 + w] = code
    return {"main": main, "code": np.full((OV_H, OV_W), 128, np.uint8)}


def test_tools_before_the_first_aimed_tool_take_over_the_aim_search_results(monkeypatch):
    prog, images = _program(), _images()
    full = engine.execute(prog, images)
    phase1 = engine.execute(overview_program(prog), {"main": images["main"]})
    made: list[str] = []
    real = tool_base.create
    monkeypatch.setattr(tool_base, "create", lambda spec: made.append(spec.id) or real(spec))
    again = engine.execute(prog, images, reuse={r.tool_id: r for r in phase1.tools})
    assert made == ["code", "after"]                              # "find" was taken over, the rest ran
    by_full, by_again = {r.tool_id: r for r in full.tools}, {r.tool_id: r for r in again.tools}
    for tid in ("find", "code", "after"):
        assert by_again[tid].status == by_full[tid].status and by_again[tid].values == by_full[tid].values
    assert again.total == full.total


def test_without_reuse_every_tool_runs(monkeypatch):
    prog, images = _program(), _images()
    made: list[str] = []
    real = tool_base.create
    monkeypatch.setattr(tool_base, "create", lambda spec: made.append(spec.id) or real(spec))
    engine.execute(prog, images)
    assert made == ["find", "code", "after"]
