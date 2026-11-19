"""Teach building blocks: fixture chains on teach images, measurement, limit derivation, verification.

Why teach runs the real tools: the limits must come from exactly the code that judges production parts,
on images located by exactly the same fixture chain, otherwise taught limits drift from runtime values.
Teach never mutates the Program it receives; it returns a new ToolSpec plus the resource keys it changed
(each as the complete merged value, so a shallow 'resources.update(...)' by the caller is correct).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Any

import numpy as np

from ..model.geometry import Pose2D
from ..model.program import Limits, Program, ToolSpec
from ..model.results import ToolResult
from ..model.status import ToolStatus
from ..runtime.services import ServiceError
from ..tools.base import ToolContext, create
from ..tools.common import TOOL_CLASSES
from .executor import execute, role_scales


class TeachError(ServiceError):
    """Expected refusal of a teach request (the web layer answers 409 with message and action)."""


@dataclass(frozen=True)
class Sample:
    label: str                  # "ok" | "ng"
    index: int                  # 1-based within its label
    ctx: ToolContext


def number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def measurement_failure(res: ToolResult) -> str | None:
    """None when the tool measured (OK, or failed only on a limit: reasons 1..19); else why not."""
    if res.status == ToolStatus.OK:
        return None
    if res.status in (ToolStatus.NG, ToolStatus.ERROR) and res.reason is not None and 1 <= res.reason < 20:
        return None
    return res.message or res.status.name


def outside(lim: Limits, x: float) -> float:
    """Signed distance of x outside the limits (> 0 rejected, <= 0 inside)."""
    d = [b for b in ((lim.lo - x) if lim.lo is not None else None, (x - lim.hi) if lim.hi is not None else None)
         if b is not None]
    return max(d) if d else -math.inf


class TeachSession:
    """OK / NG samples with fixture poses resolved by running the tool's fixture chain."""

    def __init__(self, program: Program, spec: ToolSpec, ok_images: list[dict[str, np.ndarray]],
                 ng_images: list[dict[str, np.ndarray]]) -> None:
        self.program = program
        self.spec = spec
        self.scale = role_scales(program, None).get(spec.camera_role, 1.0)
        self.resources: dict[str, Any] = dict(program.resources)
        self.notes: list[str] = []
        self.chain = self._chain()
        self.ok = [s for s in (self._sample("ok", i, imgs) for i, imgs in enumerate(ok_images, 1)) if s]
        self.ng = [s for s in (self._sample("ng", i, imgs) for i, imgs in enumerate(ng_images, 1)) if s]

    def _chain(self) -> list[ToolSpec]:
        chain: list[ToolSpec] = []
        seen: set[str] = set()
        fixture = self.spec.fixture
        while fixture is not None:
            if fixture in seen:
                raise TeachError("teach-config", f"fixture chain of '{self.spec.id}' contains a cycle",
                                 "Fix the fixture references in the program editor.")
            seen.add(fixture)
            tool = self.program.tool(fixture)
            if tool is None:
                raise TeachError("teach-config", f"fixture '{fixture}' is not in the program",
                                 "Fix the fixture reference in the program editor.")
            chain.append(tool.model_copy(update={"enabled": True, "gating": True}))
            fixture = tool.fixture
        return list(reversed(chain))

    def _sample(self, label: str, index: int, images: dict[str, np.ndarray]) -> Sample | None:
        role = self.spec.camera_role
        image = images.get(role) if isinstance(images, dict) else None
        if image is None:
            if label == "ok":
                raise TeachError("teach-image-missing", f"OK image #{index} has no '{role}' image",
                                 "Provide one image per camera role used by the tool.")
            self.notes.append(f"NG image #{index}: no '{role}' image - skipped")
            return None
        pose, upstream = Pose2D.identity(self.scale), {}
        if self.chain:
            ex = execute(self.program.model_copy(update={"tools": self.chain, "expressions": {}}), images)
            upstream = {r.tool_id: r for r in ex.tools}
            fixture = upstream[self.spec.fixture]
            if fixture.status != ToolStatus.OK or fixture.pose is None:
                if label == "ok":
                    raise TeachError("teach-fixture-failed",
                                     f"fixture '{self.spec.fixture}' is {fixture.status.name} on OK image "
                                     f"#{index}: {fixture.message}",
                                     "Teach / fix the locating tool first, or remove this image from the OK set.")
                self.notes.append(f"NG image #{index}: rejected by fixture '{self.spec.fixture}' "
                                  f"({fixture.status.name}) - the part fails there already")
                return None
            pose = fixture.pose
        ctx = ToolContext(image=image, spec=self.spec, pose=pose, px_per_mm=self.scale, resources=self.resources,
                          upstream=upstream)
        return Sample(label, index, ctx)

    @property
    def samples(self) -> list[Sample]:
        return self.ok + self.ng

    def run(self, spec: ToolSpec, resources: dict[str, Any] | None = None) -> list[tuple[Sample, ToolResult]]:
        """The tool (as given by spec) on every sample, called directly (no REPORT_ONLY conversion)."""
        res = self.resources if resources is None else resources
        tool = create(spec)
        return [(s, tool.run(replace(s.ctx, spec=spec, resources=res))) for s in self.samples]


def teach_limits(session: TeachSession, spec: ToolSpec, resources: dict[str, Any] | None = None,
                 names: set[str] | None = None) -> tuple[ToolSpec, dict[str, Any]]:
    """Limits = OK mean +/- max(4 sigma, rel x |mean|, floor) for each teachable value of the tool.

    Class separation (Keyence-style auto threshold): when NG samples lie clearly outside the statistical limit on
    one side only, that side moves to the midpoint between the nearest OK and NG values - but never tighter than the
    statistical limit, so OK parts never lose margin. Presence tools (presence.*) then become one-sided: having
    more of the feature than the taught parts is not a defect, so the opposite limit is removed.
    """
    cls = TOOL_CLASSES[spec.type]
    taught = [v for v in cls.VALUES if v.teach and (names is None or v.name in names)]
    measured: dict[str, dict[str, list[tuple[int, float]]]] = {v.name: {"ok": [], "ng": []} for v in taught}
    for sample, res in session.run(spec, resources):
        problem = measurement_failure(res)
        if problem is not None:
            if sample.label == "ok":
                raise TeachError("teach-measure-failed",
                                 f"'{spec.id}' cannot measure OK image #{sample.index}: {problem}",
                                 "Check the ROI and parameters on this image, or remove it from the OK set.")
            session.notes.append(f"NG image #{sample.index}: not measurable ({problem}) - rejected anyway")
            continue
        for v in taught:
            x = number(res.values.get(v.name))
            if x is None and sample.label == "ok":
                raise TeachError("teach-measure-failed", f"'{spec.id}' reports no {v.name} on OK image #{sample.index}",
                                 "Check the ROI and parameters on this image.")
            if x is not None:
                measured[v.name][sample.label].append((sample.index, x))
    limits = dict(spec.limits)
    report: dict[str, Any] = {}
    for v in taught:
        ok = np.array([x for _, x in measured[v.name]["ok"]], np.float64)
        mean = float(ok.mean())
        std = float(ok.std(ddof=1)) if ok.size > 1 else 0.0
        half = max(4.0 * std, v.rel * abs(mean), v.floor)
        lo = round(mean - half, 6) if v.teach in ("both", "lo") else None
        hi = round(mean + half, 6) if v.teach in ("both", "hi") else None
        ng = measured[v.name]["ng"]
        rule = "statistical (mean +/- max(4 sigma, %g %% of mean, floor))" % (100 * v.rel)
        below = [x for _, x in ng if lo is not None and x < lo]
        above = [x for _, x in ng if hi is not None and x > hi]
        one_sided = spec.type.startswith("presence.")
        if below and not above:
            lo = round(min(lo, (float(ok.min()) + max(below)) / 2.0), 6)
            rule = "midpoint between OK and NG (NG below)"
            if one_sided:
                hi = None
        elif above and not below:
            hi = round(max(hi, (float(ok.max()) + min(above)) / 2.0), 6)
            rule = "midpoint between OK and NG (NG above)"
            if one_sided:
                lo = None
        lim = Limits(lo=lo, hi=hi, unit=v.unit)
        limits[v.name] = lim
        dist = [outside(lim, x) for _, x in ng]
        report[v.name] = {"unit": v.unit, "ok": [x for _, x in measured[v.name]["ok"]], "ng": [x for _, x in ng],
                          "mean": mean, "std": std, "half_width": half, "lo": lim.lo, "hi": lim.hi,
                          "margin": min(dist) if dist else None, "ng_inside": sum(1 for d in dist if d <= 0),
                          "rule": rule}
    return spec.model_copy(update={"limits": limits}), report


def verify(session: TeachSession, spec: ToolSpec, resources: dict[str, Any] | None = None) -> dict[str, Any]:
    """Re-run with the taught spec: OK must pass, NG should fail; anything else becomes a warning."""
    ok_status: list[str] = []
    ng_status: list[str] = []
    measured: dict[str, list[dict[str, Any]]] = {"ok": [], "ng": []}
    warnings: list[str] = []
    for sample, res in session.run(spec, resources):
        (ok_status if sample.label == "ok" else ng_status).append(res.status.name)
        measured[sample.label].append({"image": sample.index, "status": res.status.name, "values": dict(res.values),
                                       "message": res.message})
        if sample.label == "ok" and res.status != ToolStatus.OK:
            warnings.append(f"OK image #{sample.index} fails after teach: {res.message}")
        if sample.label == "ng" and res.status == ToolStatus.OK:
            warnings.append(f"NG image #{sample.index} passes after teach - this tool cannot separate it "
                            "(add another check or adjust the ROI / parameters)")
    return {"results": {"ok": ok_status, "ng": ng_status}, "ok_pass": ok_status.count("OK"),
            "ng_reject": len(ng_status) - ng_status.count("OK"), "measured": measured, "warnings": warnings}


def build_report(session: TeachSession, spec: ToolSpec, verification: dict[str, Any],
                 values: dict[str, Any] | None = None, warnings: list[str] | None = None,
                 min_ok: int = 3, **extra: Any) -> dict[str, Any]:
    all_warnings = list(warnings or [])
    if len(session.ok) < min_ok:
        all_warnings.append(f"Only {len(session.ok)} OK image(s): limits rest on the floor / 15 % rule rather "
                            f"than the measured spread - teach with at least {max(min_ok, 5)} OK parts.")
    all_warnings += verification["warnings"]
    report = {"tool_id": spec.id, "type": spec.type, "n_ok": len(session.ok), "n_ng": len(session.ng),
              "notes": list(session.notes), "values": values or {},
              "limits": {k: v.model_dump() for k, v in spec.limits.items()}}
    report.update({k: v for k, v in verification.items() if k != "warnings"})
    report.update(extra)
    report["warnings"] = all_warnings
    return report


def merged_entry(program: Program, key: str, tool_id: str, entry: dict[str, Any]) -> dict[str, Any]:
    """Complete copy of resources[key] (a dict by tool id) with this tool's entry replaced."""
    current = program.resources.get(key)
    merged = dict(current) if isinstance(current, dict) else {}
    merged[tool_id] = entry
    return merged
