"""Lane REVIEW2 findings (night of 2026-11-22), merged by Jarvis.
Lane REVIEW2 (2026-11-22 night): failing tests for engine reuse (d5924ed) and code.find exclude_tools (d354302).
Run from the repo root:  python -m pytest -o addopts="" -q -p no:cacheprovider <this file>   (no OCR needed)"""
from __future__ import annotations

import numpy as np

from clcvision import engine
from clcvision.model.program import CameraRole, Program
from clcvision.model.status import ToolStatus
from clcvision.runtime.aim import overview_program
from clcvision.testing.synth import code_image
from tests.test_runtime_aim import HOME, OV_H, OV_W, WHOLE, aim_spec, make_station, tool  # noqa: F401 (fixture)
from tests.test_tools_code import S, _dark_clutter, _label, _place, _sticker, _whole


# ---------------------------------------------------------------------------------------------- R6 (LOW)
def test_a_reused_result_was_computed_with_the_same_upstream_results_as_a_fresh_one():
    """engine.execute(reuse=...) takes over a tool's phase-1 result when the tool runs before the first aimed tool,
    assuming phase 1 (overview_program) gave it the same upstream. Not when a tool id is used twice, once on the
    overview role and once on an aimed role: in the full program both copies are 'duplicate tool id' errors and are
    left out of ctx.upstream, in the overview program the overview copy is unique and runs. A tool that reads
    upstream (code.find exclude_tools) then gets a different answer: ERROR fresh (the exclusion cannot be applied),
    computed with the exclusion in phase 1, and the reused one reaches the final verdict."""
    find = tool("find", "code.find", WHOLE)
    dup_main = tool("dup", "code.find", WHOLE, params={"kinds": "labels"}).model_copy(update={"gating": False})
    st = tool("st", "code.find", WHOLE, params={"kinds": "labels", "exclude_tools": ["dup"]})
    read = tool("code", "code.read", WHOLE, camera_role="code", params={"search": "anywhere", "formats": ["DataMatrix"]})
    dup_aimed = tool("dup", "code.find", WHOLE, camera_role="code").model_copy(update={"gating": False})
    prog = Program(number=78, name="reuse-dup", max_cycle_ms=30000,
                   cameras=[CameraRole(role="main", features=dict(HOME)), CameraRole(role="code", aim=aim_spec())],
                   tools=[find, dup_main, st, read, dup_aimed], resources={"regression": {"ok": [], "ng": []}})
    main = np.full((OV_H, OV_W), 70, np.uint8)
    code = code_image("REUSE-0002", "DataMatrix", 3)
    h, w = code.shape
    main[40:40 + h + 20, 60:60 + w + 40] = 225
    main[50:50 + h, 70:70 + w] = code
    images = {"main": main, "code": np.full((OV_H, OV_W), 128, np.uint8)}

    fresh = {r.tool_id: r for r in engine.execute(prog, images).tools}
    phase1 = engine.execute(overview_program(prog), {"main": main})
    again = {r.tool_id: r for r in engine.execute(prog, images, reuse={r.tool_id: r for r in phase1.tools}).tools}
    assert fresh["st"].status == ToolStatus.ERROR, ("precondition", fresh["st"].status, fresh["st"].message)
    assert again["st"].status == fresh["st"].status, (again["st"].status, again["st"].message)


# ---------------------------------------------------------------------------------------------- R3 (MEDIUM)
def test_an_exclusion_of_a_disabled_finder_is_a_configuration_error_not_silently_ignored():
    """d354302 (F8) made exclude_tools naming a tool without a result an ERROR. A DISABLED tool has a result (status
    DISABLED, no values), so _chosen_boxes hits KeyError and 'continue's: nothing is excluded and the sticker search
    may land on the Data Matrix label again, the failure F8 was about. Same for an excluded tool that is ERROR or
    NOT_EXECUTED. Expected: ERROR (NOT_EVALUATED) for DISABLED / ERROR / NOT_EXECUTED; NG (found nothing) may keep
    excluding nothing."""
    img = _place(_place(_dark_clutter(23), _label("26241A63034581AW000039", scale=1), 600, 760), _sticker(),
                 1140, 410, 70.0)
    dm = tool("dm", "code.find", _whole(img), params={"kinds": "labels", "min_area_mm2": 5500 / S ** 2})
    dm = dm.model_copy(update={"enabled": False})                  # e.g. switched off while trying something
    st = tool("st", "code.find", _whole(img), params={"kinds": "labels", "exclude_tools": ["dm"]})
    ex = engine.execute(Program(number=1, name="disabled-exclusion", tools=[dm, st]), {"main": img},
                        px_per_mm={"main": S})
    res = {t.tool_id: t for t in ex.tools}
    assert res["dm"].status == ToolStatus.DISABLED
    assert res["st"].status == ToolStatus.ERROR, (res["st"].status, res["st"].values.get("count"), res["st"].message)


def test_the_station_hands_the_aim_search_results_to_the_final_run(make_station):
    """Lead: the station wiring of d5924ed (no test before): phase 1 runs the overview program without reuse, the final
    run of the same program gets phase 1's results."""
    from types import SimpleNamespace

    from clcvision.model.status import TotalStatus
    from tests.test_runtime_aim import ptz_program, world
    rig = make_station(world(), ptz_program())
    calls = []

    def spy(program, images, **kw):
        calls.append((program, kw.get("reuse")))
        return engine.execute(program, images, **kw)

    rig.station._engine = SimpleNamespace(execute=spy)
    assert rig.station.trigger(user="alice").total == TotalStatus.OK
    assert len(calls) == 2 and calls[0][1] is None
    final_program, reuse = calls[-1]
    assert reuse is not None and "find" in reuse and final_program.number == ptz_program().number
