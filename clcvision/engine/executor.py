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
"""
from __future__ import annotations

import copy
import heapq
import math
import time
from collections import Counter
from typing import Any

import numpy as np

from ..model.geometry import Pose2D
from ..model.program import Program, ToolSpec
from ..model.results import ToolResult
from ..model.status import ToolStatus, TotalStatus
from ..tools import base as tool_base
from ..tools.base import ToolContext
from ..tools.common import (COMMON_REASONS, R_BUDGET, R_CONFIG, R_EXCEPTION, R_FIXTURE_NOT_OK, R_NO_IMAGE)
from .contract import Execution
from .expressions import evaluate_all

_TOOL_STATUSES = (ToolStatus.OK, ToolStatus.NG, ToolStatus.ERROR)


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


def execute(program: Program, images: dict[str, np.ndarray], *, px_per_mm: dict[str, float] | None = None,
            time_budget_ms: int | None = None, reuse: dict[str, ToolResult] | None = None) -> Execution:
    """Run every tool of the program on the images (camera role -> frame); see the module rules.

    reuse (added 2026-11-22): results of THIS program's overview tools on THESE images, from the station's aim
    target search (overview_program). A tool that runs before the first aimed-role tool has the same inputs and the
    same earlier results in both runs, so its result is taken over instead of computed again (about 0.18 s a part
    for the fixture programs). Tools after the first aimed-role tool always run: they may read aimed results."""
    started = time.perf_counter()
    scales = role_scales(program, px_per_mm)
    aims = aim_specs(program)
    order, errors = plan(program)
    first_aimed = next((pos for pos, i in enumerate(order) if program.tools[i].camera_role in aims), len(order))
    duplicates = {tool_id for tool_id, n in Counter(t.id for t in program.tools).items() if n > 1}
    if duplicates or errors:
        reuse = None     # lane REVIEW2 R6: with a duplicate id or a plan error, phase 1 saw other upstream results
    by_index: dict[int, ToolResult] = {}
    by_id: dict[str, ToolResult] = {}
    timed_out = False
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
        elif reuse and pos < first_aimed and spec.id in reuse and spec.id not in duplicates:
            reused = reuse[spec.id]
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
    values = evaluate_all(program.expressions, by_id)
    timings = {r.tool_id: r.time_ms for r in results}
    timings["total"] = (time.perf_counter() - started) * 1000.0
    poses = {r.tool_id: r.pose for r in results if r.pose is not None and verdict_ok(r)}
    return Execution(total=total, tools=results, first_fail=first_fail, reason_code=reason_code,
                     timings_ms=timings, values=values, poses=poses)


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
    elif not gating:
        total = TotalStatus.NOT_EVALUATED
    else:
        total = TotalStatus.OK
    return total, first_fail, reason_code
