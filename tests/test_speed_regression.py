"""Lane SPEED (2026-11-25): the speed-ups never change a judgement.

Tools run side by side (engine.executor), the independent pieces of a tool side by side (tools.parallel: pattern
angles / candidates, code crops / passes) and the independent defect steps side by side (inspect.defects). Every
test here runs the same input one after the other (THREADS = 1, the old behaviour) and side by side and requires
identical results: status, reason, message, values (floats within 1e-6 relative), poses and overlays.

The stored-picture regression (>= 50 picture sets from a station's data folder, see scripts/bench_engine.py) runs
when CLCV_SPEED_DATA names a folder with manifest.json, clcvision.db, evidence/ and base.json (a run of the old
code); it is skipped otherwise (customer pictures are not part of the repository).
"""
from __future__ import annotations

import base64
import json
import os
import sys
import threading
import time
from pathlib import Path

import cv2
import numpy as np
import pytest

from clcvision import engine
from clcvision.engine import executor, teach_tool
from clcvision.inspect import defects
from clcvision.model.program import CameraRole, Program
from clcvision.model.status import ToolStatus, TotalStatus
from clcvision.testing.programs import program, roi_rect, tool, with_outcome
from clcvision.testing.synth import code_image, make_part_image, paste
from clcvision.tools import parallel
from tests.fixtures.defects import surfaces as S

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import bench_engine  # noqa: E402

PX = 4.0


def _modes(monkeypatch, seq: bool) -> None:
    monkeypatch.setattr(executor, "THREADS", 1 if seq else 4)
    monkeypatch.setattr(parallel, "THREADS", 1 if seq else 4)
    monkeypatch.setattr(defects, "_THREADS", 1 if seq else 4)


def _both(monkeypatch, prog: Program, images: dict[str, np.ndarray], **kw):
    _modes(monkeypatch, True)
    one = engine.execute(prog, images, **kw)
    _modes(monkeypatch, False)
    side = engine.execute(prog, images, **kw)
    return one, side


def _same(one, side) -> None:
    a, b = bench_engine.snapshot(one), bench_engine.snapshot(side)
    assert bench_engine.diff(a, b) == []
    assert [r.tool_id for r in one.tools] == [r.tool_id for r in side.tools]


@pytest.fixture(scope="module")
def part_program() -> Program:
    """A taught locator with fixtured tools, code tools (one reading earlier results) and a summary."""
    prog = program(
        tool("loc", "locate.pattern", roi_rect(80, 60, 70, 50)),
        tool("quality", "quality.image", roi_rect(320, 240, 600, 440)),
        tool("area", "presence.area", roi_rect(60, 40, 40, 30), fixture="loc"),
        tool("area2", "presence.area", roi_rect(100, 70, 30, 20), fixture="loc"),
        tool("code", "code.read", roi_rect(320, 240, 640, 480), params={"search": "anywhere"}),
        tool("find", "code.find", roi_rect(320, 240, 640, 480)),
        tool("find2", "code.find", roi_rect(320, 240, 640, 480), params={"exclude_tools": ["find"]}),
        tool("codes", "code.summary", roi_rect(320, 240, 640, 480)),
    )
    return with_outcome(prog, teach_tool(prog, "loc", [{"main": _part(seed=1)}]))


def _part(seed: int = 0, **kw) -> np.ndarray:
    img = make_part_image(640, 480, px_per_mm=PX, seed=seed, **kw).image
    label = np.full((90, 110), 235, np.uint8)
    label = paste(label, code_image(f"SPEED-{seed:04d}", "DataMatrix", 3), 15, 10)
    if img.ndim == 3:
        label = cv2.cvtColor(label, cv2.COLOR_GRAY2BGR)
    return paste(img, label, 470, 330)


@pytest.mark.parametrize("seed,kw", [(3, {}), (4, {"center": (330, 236), "angle_deg": 4.0}),
                                     (5, {"present": False}), (6, {"center": (300, 250), "angle_deg": -6.0})])
def test_side_by_side_tools_give_the_same_results(monkeypatch, part_program, seed, kw):
    one, side = _both(monkeypatch, part_program, {"main": _part(seed=seed, **kw)})
    _same(one, side)


def test_a_tool_reading_earlier_results_sees_exactly_the_earlier_results(monkeypatch, part_program):
    seen: dict[str, list[str]] = {}
    real = engine.executor._evaluate

    def spy(spec, images, scales, done, resources, aims):
        seen[spec.id] = list(done)
        return real(spec, images, scales, done, resources, aims)

    monkeypatch.setattr(engine.executor, "_evaluate", spy)
    _modes(monkeypatch, False)
    engine.execute(part_program, {"main": _part(seed=3)})
    ids = [t.id for t in part_program.tools]
    for reader in ("find2", "codes"):            # every tool before it, in program order
        assert seen[reader] == ids[:ids.index(reader)]


def test_independent_tools_really_overlap(monkeypatch):
    """Two slow independent tools take about one tool's time, not two (and the result order stays)."""
    real = engine.executor._evaluate
    lock = threading.Lock()
    active, peak = [0], [0]

    def slow(spec, images, scales, done, resources, aims):
        with lock:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        try:
            time.sleep(0.15)
            return real(spec, images, scales, done, resources, aims)
        finally:
            with lock:
                active[0] -= 1

    monkeypatch.setattr(engine.executor, "_evaluate", slow)
    _modes(monkeypatch, False)
    prog = program(tool("q1", "quality.image", roi_rect(100, 100, 100, 100)),
                   tool("q2", "quality.image", roi_rect(300, 200, 100, 100)))
    t0 = time.perf_counter()
    ex = engine.execute(prog, {"main": _part(seed=2)})
    assert peak[0] == 2 and (time.perf_counter() - t0) < 0.28
    assert [r.tool_id for r in ex.tools] == ["q1", "q2"]


def test_the_time_budget_still_stops_later_tools(monkeypatch):
    real = engine.executor._evaluate

    def slow(spec, images, scales, done, resources, aims):
        time.sleep(0.05)
        return real(spec, images, scales, done, resources, aims)

    monkeypatch.setattr(engine.executor, "_evaluate", slow)
    _modes(monkeypatch, False)
    prog = program(tool("q1", "quality.image", roi_rect(100, 100, 100, 100)),
                   tool("codes", "code.summary", roi_rect(300, 200, 100, 100)))
    ex = engine.execute(prog, {"main": _part(seed=2)}, time_budget_ms=10)
    assert ex.total == TotalStatus.TIMEOUT
    assert ex.tools[1].status == ToolStatus.NOT_EXECUTED          # the reader waited for q1: over budget


def _clips_program() -> tuple[Program, np.ndarray]:
    from tests.test_tools_pattern_count import SPOTS, scene
    master = scene(SPOTS)
    x, y = SPOTS[0][:2]
    templ = master[y - 20:y + 20, x - 26:x + 26]
    png = base64.b64encode(cv2.imencode(".png", templ)[1].tobytes()).decode()
    res = {"templates": {"clip_model": {"png_b64": png, "ref_x": 25.5, "ref_y": 19.5, "px_per_mm": 1.0}}}
    model = tool("clip_model", "locate.pattern", roi_rect(x - 0.5, y - 0.5, 52, 40))
    whole = roi_rect(399.5, 299.5, 800, 600)
    tools = [model,
             tool("clips", "presence.pattern_count", whole, params={"model": "clip_model", "angle_range_deg": 20}),
             tool("clips2", "presence.pattern_count", roi_rect(250.0, 200.0, 500.0, 400.0),
                  params={"model": "clip_model"})]
    return Program(number=7, name="clips", tools=tools, resources=res, cameras=[CameraRole(role="main")]), master


def test_pattern_search_pieces_side_by_side_give_the_same_matches(monkeypatch):
    prog, master = _clips_program()
    from tests.test_tools_pattern_count import SPOTS, scene
    for img in (master, scene(SPOTS[:2], seed=9), scene([(300, 300, 12.0), (500, 200, -15.0)], seed=11)):
        one, side = _both(monkeypatch, prog, {"main": img})
        _same(one, side)


def test_template_cache_is_shared_and_read_only():
    from clcvision.tools import locate
    prog, _ = _clips_program()
    a = locate.template_resource(prog.resources, "clip_model")
    b = locate.template_resource(prog.resources, "clip_model")
    assert a is b and not a.template.flags.writeable


def test_parallel_map_keeps_order_and_runs_nested_maps_inline(monkeypatch):
    monkeypatch.setattr(parallel, "THREADS", 4)
    names: list[str] = []

    def inner(x):
        names.append(threading.current_thread().name)
        return x * 2

    out = parallel.pmap(lambda x: sum(parallel.pmap(inner, range(x))), range(12))
    assert out == [sum(2 * i for i in range(x)) for x in range(12)]
    with pytest.raises(ZeroDivisionError):
        parallel.pmap(lambda x: 1 / x, [3, 2, 0, 1])


@pytest.mark.parametrize("seed,color", [(0, False), (1, True), (2, False), (3, True)])
def test_defect_steps_side_by_side_find_the_same_defects(monkeypatch, seed, color):
    scene = S.random_scene(seed, 960, 720, color=color)
    for sens in (0.3, 0.8):
        _modes(monkeypatch, True)
        one = defects.find_defects(scene.image, scene.mask, sensitivity=sens)
        _modes(monkeypatch, False)
        side = defects.find_defects(scene.image, scene.mask, sensitivity=sens)
        assert bench_engine.diff(one, side) == []


def test_defect_kinds_subset_still_works(monkeypatch):
    _modes(monkeypatch, False)
    seen = 0
    for seed in (1, 2):
        surface = S.make_surface(960, 720, seed=seed, color=True)
        S.stain(surface, 400, 300, 45, (30.0, -12.0, -25.0))
        S.scratch(surface, 600, 500, 20.0, 160, 2, 25.0)
        image = S.quantize(surface)
        full = defects.find_defects(image)
        stains = defects.find_defects(image, kinds=["stain"])
        assert all(d["type"] == "stain" for d in stains)
        assert [d for d in full if d["type"] == "stain"] == stains    # stains do not depend on the other kinds
        seen += len(stains)
    assert seen > 0


DATA = os.environ.get("CLCV_SPEED_DATA")


@pytest.mark.skipif(not DATA, reason="set CLCV_SPEED_DATA to a station data copy with base.json (lane SPEED)")
def test_stored_pictures_give_the_recorded_results():
    data = Path(DATA or ".")
    base = json.loads((data / "base.json").read_text(encoding="utf-8"))
    cases = [c for c in bench_engine.cases_from_data(data, None) if c["name"] in base]
    assert len(cases) >= 50
    new = bench_engine.run(cases, repeat=1, profile=None, warm=False)
    problems = [f"{n}: {d}" for n, rec in new.items() for d in bench_engine.diff(base[n]["snapshot"], rec["snapshot"])]
    assert problems == []
