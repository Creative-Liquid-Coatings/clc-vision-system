"""Read-only quality signals from comparable inspections, never a release decision."""
from __future__ import annotations

import math
from typing import Any

from ..model.status import ToolStatus, TotalStatus

BATCH_FIELDS = ("job", "lot", "cell", "cavity", "shift")
CONTEXT_KEY = "station.quality_context"
NOTES_KEY = "station.quality_alert_notes"


def same_cohort(a: Any, b: Any) -> bool:
    return (a.program_number, a.program_revision, a.program_signature, a.is_test, a.context) == (
        b.program_number, b.program_revision, b.program_signature, b.is_test, b.context)


def alerts(rows: list[Any], program: Any) -> list[dict[str, Any]]:
    """Newest first. Require three consecutive comparable results; invalid measurements break a streak."""
    if not rows or program is None or not rows[0].program_number:
        return []
    cohort = []
    for row in rows:
        if not same_cohort(row, rows[0]):
            break
        cohort.append(row)
    if len(cohort) < 3:
        return []

    def alert(kind: str, name: str, key: str, streak: list[Any], action: str) -> dict[str, Any]:
        return {"id": f"{kind}:{key}:{streak[-1].inspection_id}", "kind": kind, "check": name,
                "count": len(streak), "inspection_id": streak[0].inspection_id, "action": action}

    out = []
    current = cohort[0]
    if current.total == TotalStatus.NG and current.first_fail:
        streak = []
        for row in cohort:
            if (row.total, row.first_fail, row.reason_code) != (current.total, current.first_fail, current.reason_code):
                break
            streak.append(row)
        if len(streak) >= 3:
            failure = next((t for t in current.tools if t.tool_id == current.first_fail), None)
            spec = program.tool(current.first_fail)
            action = failure.action if failure else ""
            out.append(alert("repeat", (spec.name or spec.id) if spec else current.first_fail,
                             current.first_fail, streak, action or
                             "Review the failure images and check the fixture and the affected feature."))
    for tool in program.tools:
        if not tool.gating or not tool.enabled:
            continue
        for key, limit in tool.limits.items():
            lo, hi = limit.lo, limit.hi
            if lo is None or hi is None or not (math.isfinite(lo) and math.isfinite(hi) and lo < hi):
                continue
            for side, bound in (("low", lo), ("high", hi)):
                streak = []
                for row in cohort:
                    if row.total != TotalStatus.OK:
                        break
                    check = next((t for t in row.tools if t.tool_id == tool.id), None)
                    value = check.values.get(key) if check and check.status == ToolStatus.OK else None
                    if isinstance(value, bool) or not isinstance(value, (int, float)) or not lo <= value <= hi:
                        break
                    if abs(value - bound) > 0.1 * (hi - lo):
                        break
                    streak.append(row)
                if len(streak) >= 3:
                    out.append(alert("near-limit", f"{tool.name or tool.id}: {key} ({side})",
                                     f"{tool.id}:{key}:{side}", streak,
                                     "Review the trend and verify lighting, setup and the measurement reference."))
    return out
