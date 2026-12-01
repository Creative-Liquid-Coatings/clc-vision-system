"""Program executor - implements clcvision.engine.contract (judgement rules) exactly.

Fail-closed rules (lane 08 s4, QA lane 12 s3), restated where they are enforced:
* Order: a tool runs after the tool named in its fixture; otherwise program order (Kahn's algorithm with
  the program index as tie-break). Cycles, unknown fixtures, duplicate ids, unknown tool types and
  cross-camera fixtures are configuration errors: the tool reports ERROR (reason 96).
* A tool whose fixture is not OK (or report-only with judgement OK) is NOT_EXECUTED (reason 97).
* Disabled tools report DISABLED, gating False, and never gate.
* Non-gating tools that judged OK/NG report REPORT_ONLY with values["judgement"]. ERROR and NOT_EXECUTED
  stay explicit for them, because their values are not valid (status.value_is_valid) - they still never
  affect the total.
* Any exception inside a tool becomes ERROR (reason 99) with the exception text in the message.
* Total: TIMEOUT when the budget is exceeded (remaining tools NOT_EXECUTED, reason 98); else any gating
  ERROR -> NOT_EVALUATED; else any gating NG / NOT_EXECUTED -> NG; else OK. A program without a single
  enabled gating tool cannot pass: NOT_EVALUATED (nothing was verified).
* first_fail / reason_code: first gating tool in program order that is not OK; code = index * 100 + reason.
* Aimed camera roles (CameraRole.aim, 2026-11-21): their image is taken after the aim target tool found something
  in another role's image. Their tools run after the target; when the target is not OK they are NOT_EXECUTED
  (reason 97), so a missing label makes the part NG rather than NOT_EVALUATED.
execute() keeps no state between calls (thread-safe; prepared models are cached in the tools).

Speed (lane SPEED, 2026-11-25): tools whose inputs are ready run side by side on a small thread pool (OpenCV, zxing
and the Tesseract process do their work outside the GIL). The results are the very same as one after the other:
* a tool starts only when its fixture and its aim target are done (the plan above);
* a tool that reads earlier results (READS_UPSTREAM: code.summary, color.paint, inspect.silhouette, code.find with
  exclude_tools, and any type not known to be free of it) waits for EVERY tool before it in the order and gets
  exactly the earlier results the one-after-the-other run gives it, in the same order;
* results are assembled in the plan order, so first_fail, reason_code, expressions and the totals do not change.
CLCV_ENGINE_THREADS (default 4) sets the pool size; 1 runs the tools one after the other on the calling thread.
"""
from __future__ import annotations

import copy
import heapq
import math
import os
import threading
import time
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from typing import Any

import numpy as np

from ..model.geometry import Pose2D
from ..model.program import Program, ToolSpec
from ..model.required_checks import config_errors, result_errors
from ..model.results import ToolResult
from ..model.status import ToolStatus, TotalStatus
from ..tools import base as tool_base
from ..tools.base import ToolContext
from ..tools.common import (COMMON_REASONS, R_BUDGET, R_CONFIG, R_EXCEPTION, R_FIXTURE_NOT_OK, R_NO_IMAGE)
from .contract import Execution
from .expressions import evaluate_all

_TOOL_STATUSES = (ToolStatus.OK, ToolStatus.NG, ToolStatus.ERROR)

# Tool types that never look at ToolContext.upstream (checked in the tool sources 2026-11-25): they may run as soon as
# their fixture / aim target is done, and a phase-1 result of theirs on the same image can be taken over. Any other
# type (a new tool included) counts as reading earlier results until it is added here.
UPSTREAM_FREE = frozenset({
    "code.read", "color.area", "color.id", "compare.template", "edge.position", "edge.width", "locate.blob",
    "locate.cad", "locate.pattern", "measure.circle", "presence.area", "presence.blob_count",
    "presence.pattern_count", "quality.image", "surface.scratch", "surface.spots", "surface.variation", "text.read",
})


def reads_upstream(spec: ToolSpec) -> bool:
    """True when the tool's result may depend on earlier tools' results other than its fixture's pose."""
    if spec.type == "code.find":                 # only its exclude_tools look at earlier code.find results
        return bool((spec.params or {}).get("exclude_tools"))
    return spec.type not in UPSTREAM_FREE


def _env_threads() -> int:
    try:
        return max(1, min(32, int(os.environ.get("CLCV_ENGINE_THREADS", "4"))))
    except ValueError:
        return 4


THREADS = _env_threads()                         # tools run side by side on this many threads (1 = one by one)
_POOL: ThreadPoolExecutor | None = None
_POOL_SIZE = 0
_POOL_LOCK = threading.Lock()


def _pool(size: int) -> ThreadPoolExecutor:
    global _POOL, _POOL_SIZE
    with _POOL_LOCK:
        if _POOL is None or _POOL_SIZE != size:
            _POOL, _POOL_SIZE = ThreadPoolExecutor(max_workers=size, thread_name_prefix="clcv-tool"), size
        return _POOL


def role_scales(program: Program, px_per_mm: dict[str, float] | None) -> dict[str, float]:
    """Camera role -> px per mm: explicit value, else 1 / nominal_mm_per_px, else 1.0 (ROI units = px)."""
    scales: dict[str, float] = {}
    for cam in program.cameras:
        if cam.nominal_mm_per_px is not None and cam.nominal_mm_per_px > 0:
            scales[cam.role] = 1.0 / cam.nominal_mm_per_px
    for role, value in (px_per_mm or {}).items():
        scales[role] = float(value)
    return scales


def aim_specs(program: Program) -> dict[str, Any]:
    """Aimed camera role -> its AimSpec (CameraRole.aim)."""
    return {c.role: c.aim for c in program.cameras if c.aim is not None}


def plan(program: Program) -> tuple[list[int], dict[int, str]]:
    """Execution order (indices) and configuration errors by tool index."""
    tools = program.tools
    aims = aim_specs(program)
    errors: dict[int, str] = {}
    counts = Counter(t.id for t in tools)
    known = set(tool_base.registered_types())
    index_of = {t.id: i for i, t in enumerate(tools) if counts[t.id] == 1}
    parent: dict[int, int] = {}
    for i, t in enumerate(tools):
        if counts[t.id] > 1:
            errors[i] = f"duplicate tool id '{t.id}'"
        elif t.type not in known:
            errors[i] = f"unknown tool type '{t.type}'"
        if t.fixture is None:
            aim = aims.get(t.camera_role)
            if aim is not None:                  # an aimed image exists only once its target was found
                j = index_of.get(aim.target_tool)
                if j is None:
                    errors.setdefault(i, f"aim target '{aim.target_tool}' of camera role '{t.camera_role}' is not "
                                         "a (unique) tool of this program")
                elif tools[j].camera_role != aim.camera_role:
                    errors.setdefault(i, f"aim target '{aim.target_tool}' is not on camera role '{aim.camera_role}'")
                else:
                    parent[i] = j
            continue
        j = index_of.get(t.fixture)
        if j is None:
            errors.setdefault(i, f"fixture '{t.fixture}' is not a (unique) tool of this program")
        elif j == i:
            errors.setdefault(i, "a tool cannot be its own fixture")
        elif tools[j].camera_role != t.camera_role:
            errors.setdefault(i, f"fixture '{t.fixture}' is on camera role '{tools[j].camera_role}'")
        else:
            parent[i] = j
    children: dict[int, list[int]] = {}
    for child, par in parent.items():
        children.setdefault(par, []).append(child)
    heap = [i for i in range(len(tools)) if i not in parent]
    heapq.heapify(heap)
    order: list[int] = []
    while heap:
        i = heapq.heappop(heap)
        order.append(i)
        for child in children.get(i, []):
            heapq.heappush(heap, child)
    placed = set(order)
    for i in range(len(tools)):
        if i not in placed:                      # member of (or behind) a fixture cycle
            errors.setdefault(i, "fixture chain contains a cycle")
            order.append(i)
    return order, errors


def verdict_ok(res: ToolResult) -> bool:
    return res.status == ToolStatus.OK or (res.status == ToolStatus.REPORT_ONLY
                                           and res.values.get("judgement") == "OK")


def _result(spec: ToolSpec, status: ToolStatus, reason: int | None, detail: str = "") -> ToolResult:
    text, action = COMMON_REASONS.get(reason, ("", "")) if reason is not None else ("", "")
    for custom in spec.reasons:
        if custom.code == reason:
            text, action = custom.text or text, custom.action or action
    message = f"{text}: {detail}" if text and detail else (text or detail)
    return ToolResult(tool_id=spec.id, status=status, reason=reason, message=message, action=action,
                      gating=spec.gating)


def _run_tool(spec: ToolSpec, ctx: ToolContext) -> ToolResult:
    try:
        res = tool_base.create(spec).run(ctx)
    except Exception as exc:                     # fail closed: any surprise is an ERROR, never a pass
        return _result(spec, ToolStatus.ERROR, R_EXCEPTION, f"{type(exc).__name__}: {exc}")
    if not isinstance(res, ToolResult) or res.tool_id != spec.id or res.status not in _TOOL_STATUSES:
        return _result(spec, ToolStatus.ERROR, R_EXCEPTION, "tool returned an invalid result")
    if res.reason is not None and not 1 <= int(res.reason) <= 99:
        return _result(spec, ToolStatus.ERROR, R_EXCEPTION, f"tool returned reason {res.reason} outside 1..99")
    if res.status != ToolStatus.OK and res.reason is None:
        return _result(spec, ToolStatus.ERROR, R_EXCEPTION, f"tool returned {res.status.name} without a reason")
    res.gating = spec.gating
    return res


def _teach_closeups(program: Program, images: dict[str, np.ndarray]) -> Program:
    """Teaching on an aimed camera role (lane RUNTIME2, 2026-11-25): the teach session runs a cut-down copy of the
    program (the tool's fixture chain only), without the overview tool that aims the close-up. When that aim target
    is not in the program at all and the aimed close-up picture is supplied, the picture itself is the aimed shot:
    the role's tools run on it like a fixed camera's. Only a program with no tool on the aim's overview role at all
    qualifies (the cut-down copy): a full program whose aim points at a missing tool stays a configuration error, a
    program that has its aim target is not touched (the target's verdict still gates the close-up tools), and
    without the close-up picture nothing changes (no image)."""
    ids = {t.id for t in program.tools}
    roles = {t.camera_role for t in program.tools}
    lone = {c.role for c in program.cameras
            if c.aim is not None and c.aim.target_tool not in ids and c.aim.camera_role not in roles
            and images.get(c.role) is not None}
    if not lone:
        return program
    cams = [c.model_copy(update={"aim": None}) if c.role in lone else c for c in program.cameras]
    return program.model_copy(update={"cameras": cams})


def execute(program: Program, images: dict[str, np.ndarray], *, px_per_mm: dict[str, float] | None = None,
            time_budget_ms: int | None = None, reuse: dict[str, ToolResult] | None = None,
            closeups: dict[str, ToolResult] | None = None) -> Execution:
    """Run every tool of the program on the images (camera role -> frame); see the module rules.

    reuse (added 2026-11-22): results of THIS program's overview tools on THESE images, from the station's aim
    target search (overview_program). A tool that runs before the first aimed-role tool has the same inputs and the
    same earlier results in both runs, so its result is taken over instead of computed again (about 0.18 s a part
    for the fixture programs). After the first aimed-role tool only overview-role tools that read no earlier results
    (reads_upstream) and whose fixture chain is taken over too are taken over (lane SPEED 2026-11-25); the others
    run: they may read aimed results.

    closeups (lane SPEED3, program option closeup_overlap): results of aimed-role tools from an earlier run of THIS
    program with the same reuse on the very same close-up pictures (the station analyses a close-up while the camera
    moves on). Taken over only for a tool that reads no earlier results, whose fixture chain lies on its own aimed role
    and is taken over too, and whose aim target is taken over from reuse: its inputs are then the same in both runs."""
    started = time.perf_counter()
    program = _teach_closeups(program, images)
    scales = role_scales(program, px_per_mm)
    aims = aim_specs(program)
    order, errors = plan(program)
    first_aimed = next((pos for pos, i in enumerate(order) if program.tools[i].camera_role in aims), len(order))
    duplicates = {tool_id for tool_id, n in Counter(t.id for t in program.tools).items() if n > 1}
    if duplicates or errors:
        reuse = None     # lane REVIEW2 R6: with a duplicate id or a plan error, phase 1 saw other upstream results
    if not reuse:
        closeups = None
    by_index: dict[int, ToolResult] = {}
    by_id: dict[str, ToolResult] = {}
    timed_out = False
    if THREADS > 1 and not duplicates and len(order) > 1:
        by_index, by_id, timed_out = _execute_parallel(program, images, scales, aims, order, errors, reuse,
                                                       first_aimed, time_budget_ms, started, closeups)
        order = []                               # done: skip the one-by-one loop below
    for pos, idx in enumerate(order):
        spec = program.tools[idx]
        t0 = time.perf_counter()
        reused: ToolResult | None = None
        if time_budget_ms is not None and (t0 - started) * 1000.0 > time_budget_ms:
            timed_out = True
        if timed_out:
            res = _result(spec, ToolStatus.NOT_EXECUTED, R_BUDGET, f"budget {time_budget_ms} ms")
        elif idx in errors:
            res = _result(spec, ToolStatus.ERROR, R_CONFIG, errors[idx])
        elif not spec.enabled:
            res = _result(spec, ToolStatus.DISABLED, None)
            res.gating = False
        elif reuse and spec.id in reuse and spec.id not in duplicates and _reusable(program, idx, pos, first_aimed,
                                                                                   aims, reuse):
            reused = reuse[spec.id]
            res = copy.deepcopy(reused)
        elif closeups and spec.id in closeups and spec.id not in duplicates and _closeup_taken(
                program, idx, order, first_aimed, aims, reuse or {}, closeups):
            reused = closeups[spec.id]
            res = copy.deepcopy(reused)
        else:
            res = _evaluate(spec, images, scales, by_id, program.resources, aims)
        res.time_ms = reused.time_ms if reused is not None else (time.perf_counter() - t0) * 1000.0
        by_index[idx] = res
        if spec.id not in duplicates:            # an ERRORed fixture still makes dependents NOT_EXECUTED
            by_id[spec.id] = res
    if time_budget_ms is not None and (time.perf_counter() - started) * 1000.0 > time_budget_ms:
        timed_out = True
    results = [by_index[i] for i in range(len(program.tools))]
    total, first_fail, reason_code = _judge(results, timed_out)
    required_errors = result_errors(program, results) if total == TotalStatus.OK else config_errors(program)
    if required_errors and not timed_out:
        by_tool = {r.tool_id: r for r in results}
        for tool_id, message in required_errors.items():
            result = by_tool.get(tool_id)
            if result is None:
                result = ToolResult(tool_id=tool_id, status=ToolStatus.ERROR)
                results.append(result)
            result.status, result.gating = ToolStatus.ERROR, True
            result.reason, result.message = R_CONFIG, message
            result.action = "Restore the required check in Program Studio."
        total, first_fail, reason_code = _judge(results, False)
    values = evaluate_all(program.expressions, by_id)
    timings = {r.tool_id: r.time_ms for r in results}
    timings["total"] = (time.perf_counter() - started) * 1000.0
    poses = {r.tool_id: r.pose for r in results if r.pose is not None and verdict_ok(r)}
    return Execution(total=total, tools=results, first_fail=first_fail, reason_code=reason_code,
                     timings_ms=timings, values=values, poses=poses)


def _reusable(program: Program, idx: int, pos: int, first_aimed: int, aims: dict[str, Any],
              reuse: dict[str, ToolResult]) -> bool:
    """May this tool take over its phase-1 result (reuse)? Before the first aimed-role tool always (same inputs and
    the same earlier results in both runs). After it only an overview-role tool that reads no earlier results and
    whose fixture chain is reusable too: its inputs are the same image and the same fixture pose as in phase 1
    (lane SPEED 2026-11-25; the Midnight program re-ran 8 overview tools, about 0.15 s, after its close-ups)."""
    if pos < first_aimed:
        return True
    by_id = {t.id: i for i, t in enumerate(program.tools)}
    seen: set[int] = set()
    i: int | None = idx
    while i is not None:
        if i in seen:
            return False
        seen.add(i)
        spec = program.tools[i]
        if spec.camera_role in aims or reads_upstream(spec) or spec.id not in reuse:
            return False
        i = by_id.get(spec.fixture) if spec.fixture is not None else None
        if spec.fixture is not None and i is None:
            return False
    return True


def _closeup_taken(program: Program, idx: int, order: list[int], first_aimed: int, aims: dict[str, Any],
                   reuse: dict[str, ToolResult], closeups: dict[str, ToolResult]) -> bool:
    """May this aimed-role tool take over its result from an earlier run on the same close-up (closeups)? Only when it
    and its whole fixture chain are on its aimed role, read no earlier results and are in closeups, and the aim target
    is taken over from reuse (so its verdict, which gates the tool, is the same object in both runs)."""
    tools = program.tools
    role = tools[idx].camera_role
    if role not in aims:
        return False
    by_id = {t.id: i for i, t in enumerate(tools)}
    seen: set[int] = set()
    i: int | None = idx
    while i is not None:
        if i in seen:
            return False
        seen.add(i)
        spec = tools[i]
        if spec.camera_role != role or reads_upstream(spec) or spec.id not in closeups:
            return False
        if spec.fixture is None:
            break
        i = by_id.get(spec.fixture)
        if i is None:
            return False
    target = by_id.get(aims[role].target_tool)
    if target is None or tools[target].id not in reuse:
        return False
    pos = next((p for p, j in enumerate(order) if j == target), None)
    return pos is not None and _reusable(program, target, pos, first_aimed, aims, reuse)


def _dependencies(program: Program, order: list[int], aims: dict[str, Any]) -> dict[int, set[int]]:
    """Plan position -> the positions that must be done before it starts (fixture, aim target; every earlier
    position for a tool that reads earlier results)."""
    pos_of = {idx: pos for pos, idx in enumerate(order)}
    index_of = {t.id: i for i, t in enumerate(program.tools)}
    deps: dict[int, set[int]] = {}
    for pos, idx in enumerate(order):
        spec = program.tools[idx]
        if reads_upstream(spec):
            deps[pos] = set(range(pos))
            continue
        need: set[int] = set()
        for name in (spec.fixture, aims[spec.camera_role].target_tool if spec.camera_role in aims else None):
            j = index_of.get(name) if name is not None else None
            if j is not None and pos_of.get(j, pos) < pos:
                need.add(pos_of[j])
        deps[pos] = need
    return deps


def _execute_parallel(program: Program, images: dict[str, np.ndarray], scales: dict[str, float],
                      aims: dict[str, Any], order: list[int], errors: dict[int, str],
                      reuse: dict[str, ToolResult] | None, first_aimed: int, time_budget_ms: int | None,
                      started: float, closeups: dict[str, ToolResult] | None = None
                      ) -> tuple[dict[int, ToolResult], dict[str, ToolResult], bool]:
    """The one-by-one loop of execute() with independent tools on the pool; same results (module notes)."""
    tools = program.tools
    deps = _dependencies(program, order, aims)
    done: dict[int, ToolResult] = {}             # plan position -> result
    start_at: dict[int, float] = {}
    end_at: dict[int, float] = {}
    reused_ms: dict[int, float] = {}
    pending: list[int] = []
    for pos, idx in enumerate(order):
        spec = tools[idx]
        if idx in errors:
            done[pos] = _result(spec, ToolStatus.ERROR, R_CONFIG, errors[idx])
        elif not spec.enabled:
            done[pos] = _result(spec, ToolStatus.DISABLED, None)
            done[pos].gating = False
        elif reuse and spec.id in reuse and _reusable(program, idx, pos, first_aimed, aims, reuse):
            done[pos] = copy.deepcopy(reuse[spec.id])
            reused_ms[pos] = reuse[spec.id].time_ms
        elif closeups and spec.id in closeups and _closeup_taken(program, idx, order, first_aimed, aims, reuse or {},
                                                                 closeups):
            done[pos] = copy.deepcopy(closeups[spec.id])
            reused_ms[pos] = closeups[spec.id].time_ms
        else:
            pending.append(pos)

    def earlier(pos: int) -> dict[str, ToolResult]:
        # the results a one-by-one run has when it reaches pos, in its order (only the finished ones of them)
        return {tools[order[p]].id: done[p] for p in range(pos) if p in done}

    def work(pos: int, upstream: dict[str, ToolResult]) -> tuple[ToolResult, float, float]:
        t0 = time.perf_counter()
        res = _evaluate(tools[order[pos]], images, scales, upstream, program.resources, aims)
        return res, t0, time.perf_counter()

    pool = _pool(THREADS)
    running: dict[Future, int] = {}
    stopped = False
    while True:
        if not stopped:
            for pos in list(pending):
                if not deps[pos] <= done.keys():
                    continue
                if time_budget_ms is not None and (time.perf_counter() - started) * 1000.0 > time_budget_ms:
                    stopped = True               # over budget: what has not started is NOT_EXECUTED
                    break
                pending.remove(pos)
                running[pool.submit(work, pos, earlier(pos))] = pos
        if not running:
            break
        finished, _ = wait(list(running), return_when=FIRST_COMPLETED)
        for fut in finished:
            pos = running.pop(fut)
            done[pos], start_at[pos], end_at[pos] = fut.result()

    by_index: dict[int, ToolResult] = {}
    by_id: dict[str, ToolResult] = {}
    timed_out = False
    reached = started                            # when a one-by-one run would have reached the next position
    for pos, idx in enumerate(order):
        spec = tools[idx]
        t_start = start_at.get(pos, reached)
        if time_budget_ms is not None and (t_start - started) * 1000.0 > time_budget_ms:
            timed_out = True
        if timed_out or pos not in done:
            timed_out = True
            res = _result(spec, ToolStatus.NOT_EXECUTED, R_BUDGET, f"budget {time_budget_ms} ms")
            res.time_ms = 0.0
        else:
            res = done[pos]
            res.time_ms = reused_ms[pos] if pos in reused_ms else (
                (end_at[pos] - start_at[pos]) * 1000.0 if pos in start_at else 0.0)
        reached = max(reached, end_at.get(pos, reached))
        by_index[idx] = res
        by_id[spec.id] = res
    return by_index, by_id, timed_out


def _evaluate(spec: ToolSpec, images: dict[str, np.ndarray], scales: dict[str, float],
              done: dict[str, ToolResult], resources: dict[str, Any], aims: dict[str, Any] | None = None) -> ToolResult:
    scale = scales.get(spec.camera_role, 1.0)
    if not (math.isfinite(scale) and scale > 0):
        return _result(spec, ToolStatus.ERROR, R_CONFIG, f"px_per_mm for role '{spec.camera_role}' is {scale}")
    aim = (aims or {}).get(spec.camera_role)
    if aim is not None:
        target = done.get(aim.target_tool)
        if target is None:
            return _result(spec, ToolStatus.ERROR, R_CONFIG, f"aim target '{aim.target_tool}' has no result")
        if not verdict_ok(target):
            return _result(spec, ToolStatus.NOT_EXECUTED, R_FIXTURE_NOT_OK,
                           f"aim target '{aim.target_tool}' is {target.status.name}: no aimed image")
    image = images.get(spec.camera_role)
    if image is None:
        return _result(spec, ToolStatus.ERROR, R_NO_IMAGE, f"no image for camera role '{spec.camera_role}'")
    if spec.fixture is None:
        pose = Pose2D.identity(scale)
    else:
        fixture = done.get(spec.fixture)
        if fixture is None:
            return _result(spec, ToolStatus.ERROR, R_CONFIG, f"fixture '{spec.fixture}' has no result")
        if not verdict_ok(fixture):
            return _result(spec, ToolStatus.NOT_EXECUTED, R_FIXTURE_NOT_OK,
                           f"fixture '{spec.fixture}' is {fixture.status.name}")
        if fixture.pose is None:
            return _result(spec, ToolStatus.ERROR, R_CONFIG, f"fixture '{spec.fixture}' provides no pose")
        pose = fixture.pose
    ctx = ToolContext(image=image, spec=spec, pose=pose, px_per_mm=scale, resources=resources,
                      upstream=dict(done))
    res = _run_tool(spec, ctx)
    if not spec.gating and res.status in (ToolStatus.OK, ToolStatus.NG):
        res.values["judgement"] = res.status.name
        res.status = ToolStatus.REPORT_ONLY
    return res


def _judge(results: list[ToolResult], timed_out: bool) -> tuple[TotalStatus, str | None, int | None]:
    gating = [(i, r) for i, r in enumerate(results) if r.gating and r.status != ToolStatus.DISABLED]
    first = next(((i, r) for i, r in gating if r.status != ToolStatus.OK), None)
    first_fail = first[1].tool_id if first else None
    reason_code = (first[0] + 1) * 100 + int(first[1].reason or 0) if first else None
    statuses = {r.status for _, r in gating}
    if timed_out:
        total = TotalStatus.TIMEOUT
    elif ToolStatus.ERROR in statuses:
        total = TotalStatus.NOT_EVALUATED
    elif ToolStatus.NG in statuses or ToolStatus.NOT_EXECUTED in statuses:
        total = TotalStatus.NG
    elif not gating or statuses != {ToolStatus.OK}:
        total = TotalStatus.NOT_EVALUATED
    else:
        total = TotalStatus.OK
    return total, first_fail, reason_code
