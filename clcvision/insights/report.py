"""One program, everything an engineer or an AI assistant needs before changing it: the value baselines, where the
cycle time goes, the red flags as findings, and concrete suggested limit changes with their effect on the record.

Ported from the original station's recipe_report (/api/ai/recipe-report). It only reads; applying a suggestion is a
normal Studio edit (draft, verify, approve, activate), so every change still passes the approval workflow.
"""
from __future__ import annotations

from typing import Any

from ..model.program import Program
from ..model.results import InspectionResult
from .baselines import check_baselines, cycle_phases
from .identify import pick_colour, pick_locator
from .stats import fmt

CHANGE_FRACTION = 0.02     # a suggestion closer than 2 % of the good-part spread to the current limit is no change


def _rounded(v: float | None) -> float | None:
    return None if v is None else float(f"{v:.5g}")


def suggested_changes(checks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for c in checks:
        ok = c.get("ok") or {}
        spread = (ok.get("p95", 0) - ok.get("p05", 0)) if ok else 0
        for side, s in (c.get("suggestion") or {}).items():
            if not s.get("available") or s.get("suggested") is None:
                continue
            cur, new = s.get("current"), s["suggested"]
            if cur is not None and abs(new - cur) <= max(CHANGE_FRACTION * spread, 1e-9):
                continue
            if cur is None:
                direction = "add"
            elif side == "lo":
                direction = "loosen" if new < cur else "tighten"
            else:
                direction = "loosen" if new > cur else "tighten"
            unit = c.get("unit") or ""
            label = "low" if side == "lo" else "high"
            why = s.get("basis", "")
            effect = (f"On the record: {s.get('ok_rejected_by_suggestion', 0)} good part(s) would fail, "
                      f"{s.get('ng_missed_by_suggestion', 0)} known reject(s) on this side would pass.")
            out.append({"tool_id": c["tool_id"], "tool_name": c["tool_name"], "value": c["name"], "side": side,
                        "change": direction, "current": _rounded(cur), "suggested": _rounded(new), "unit": unit,
                        "margin_to_ok": _rounded(s.get("margin_to_ok")), "margin_to_ng": _rounded(s.get("margin_to_ng")),
                        "text": f"{c['tool_name']} - {c['name']}: {direction} the {label} limit from {fmt(cur, unit)} "
                                f"to {fmt(new, unit)}. {why} {effect}".strip(),
                        "effect": {"ok_rejected": s.get("ok_rejected_by_suggestion", 0),
                                   "ng_missed": s.get("ng_missed_by_suggestion", 0)}})
    return out


def identification_readiness(program: Program) -> dict[str, Any]:
    loc = pick_locator(program)
    if loc is None:
        return {"locator": None, "colour_tiebreak": None,
                "text": "No locator: this program cannot be identified automatically (add a pattern locator)."}
    colour = pick_colour(program, loc)
    weak = loc.type != "locate.pattern"
    text = (f"Identified by locator '{loc.name or loc.id}' ({loc.type})"
            + ("; a pass/fail locator cannot rank programs finely - a pattern locator identifies better" if weak else "")
            + (f"; colour check '{colour.name or colour.id}' breaks ties between colour variants" if colour else "")
            + ".")
    return {"locator": {"id": loc.id, "type": loc.type}, "colour_tiebreak": colour.id if colour else None,
            "weak": weak, "text": text}


def program_report(program: Program, results: list[InspectionResult]) -> dict[str, Any]:
    base = check_baselines(results, program)
    timing = cycle_phases(results)
    findings: list[dict[str, Any]] = []
    counts = base["counts"]
    if counts["results"] == 0:
        findings.append({"severity": "info", "check": None,
                         "text": "No results on record for this program yet: run good and known-bad parts (Test mode "
                                 "is fine) before judging its limits."})
    for c in base["checks"]:
        for f in c["flags"]:
            findings.append({"severity": f["severity"], "check": c["key"], "text": f"{c['tool_name']} - {c['name']}: "
                             f"{f['text']}", "ids": f.get("ids", [])})
    for note in timing["notes"]:
        findings.append({"severity": "info", "check": None, "text": note})
    if len(counts.get("revisions", [])) > 1:
        findings.append({"severity": "info", "check": None,
                         "text": f"The record mixes revisions {counts['revisions']}: values from older revisions are "
                                 "judged against the current limits here."})
    order = {"bad": 0, "warn": 1, "info": 2}
    findings.sort(key=lambda f: order.get(f["severity"], 3))
    changes = suggested_changes(base["checks"])
    return {
        "program": base["program"], "counts": counts, "checks": base["checks"], "timing": timing,
        "findings": findings, "suggested_changes": changes, "identification": identification_readiness(program),
        "how_to_apply": ("Suggestions are not applied automatically. Open the program in the Studio, change the "
                         "limit, run the regression set, save the draft, then verify, approve (quality) and activate."),
    }
