"""Why did this part fail? One plain-English headline plus the evidence behind it, for any stored result.

For every failing check: the measured value, its limit, and the range good parts measured on this program (from the
baselines), a zoomed crop of the region (the web layer serves it from the evidence image, see crops.py) and, for
colour checks, the expected and the measured colour as swatches. Checks that could not run because their fixture
failed are summarised instead of listed (one root cause, not ten symptoms).

Ported from the original station's failure_explanation; the wording rules are the same: say what was measured, what
was needed and what good parts normally measure, in that order, and never claim more than the record shows.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

import cv2
import numpy as np

from ..model.program import Limits, Program, ToolSpec
from ..model.results import InspectionResult, ToolResult
from ..model.status import ToolStatus, TotalStatus, value_is_valid
from .baselines import limits_text, tool_limits, value_unit
from .crops import region_mean_bgr
from .stats import finite, fmt

ImageLoader = Callable[[str], "np.ndarray | None"]
CropUrl = Callable[[str, str], str]

COLOUR_TYPES = ("color.id", "color.area")
STATION_TOOL = "_station"
IDENTIFY_TOOL = "_identify"


# ---------------------------------------------------------------- colour swatches
def _hex(rgb: tuple[float, float, float]) -> str:
    return "#" + "".join(f"{round(min(max(float(c), 0.0), 255.0)):02x}" for c in rgb)


def lab_to_hex(lab: list[float] | tuple[float, ...]) -> str:
    """CIE L*a*b* (OpenCV float convention, D65, L 0-100) to an sRGB hex swatch."""
    px = np.array([[[float(lab[0]), float(lab[1]), float(lab[2])]]], np.float32)
    b, g, r = cv2.cvtColor(px, cv2.COLOR_Lab2BGR)[0, 0]
    return _hex((r * 255.0, g * 255.0, b * 255.0))


def bgr_to_lab(bgr: tuple[float, float, float]) -> list[float]:
    px = np.array([[[bgr[0] / 255.0, bgr[1] / 255.0, bgr[2] / 255.0]]], np.float32)
    lab = cv2.cvtColor(px, cv2.COLOR_BGR2Lab)[0, 0]
    return [round(float(v), 2) for v in lab]


def _lab_of(entry: Any) -> list[float] | None:
    if isinstance(entry, dict):
        entry = [entry.get("L"), entry.get("a"), entry.get("b")]
    if isinstance(entry, (list, tuple)) and len(entry) == 3:
        vals = [finite(v) for v in entry]
        if all(v is not None for v in vals):
            return [float(v) for v in vals]  # type: ignore[arg-type]
    return None


def expected_colour(spec: ToolSpec, program: Program | None, values: dict[str, Any]) -> dict[str, Any] | None:
    """The colour the check wanted: color.id's expected catalogue entry, color.area's reference, or a single-entry
    colour table in the program resources."""
    resources = program.resources if program is not None else {}
    colours = resources.get("colors") if isinstance(resources, dict) else None
    params = spec.params or {}
    if spec.type == "color.area":
        lab = _lab_of(params.get("reference"))
        return {"name": "reference", "lab": lab, "hex": lab_to_hex(lab)} if lab else None
    wanted = params.get("expected")
    if isinstance(colours, list):
        for c in colours:
            if isinstance(c, dict) and wanted and str(c.get("name")) == str(wanted):
                lab = _lab_of(c)
                return {"name": str(wanted), "lab": lab, "hex": lab_to_hex(lab) if lab else None}
    if isinstance(colours, dict):
        name = wanted if wanted in colours else (next(iter(colours)) if len(colours) == 1 else None)
        lab = _lab_of(colours.get(name)) if name is not None else None
        if lab:
            return {"name": str(name), "lab": lab, "hex": lab_to_hex(lab)}
    if wanted:
        return {"name": str(wanted), "lab": None, "hex": None}
    return None


def colour_detail(tr: ToolResult, spec: ToolSpec | None, program: Program | None, result: InspectionResult,
                  load_image: ImageLoader | None) -> dict[str, Any] | None:
    """Expected vs measured colour swatches for a colour check (None for other checks)."""
    if spec is None:
        return None
    vals = tr.values or {}
    is_colour = spec.type.startswith("color") or any(k in vals for k in ("de", "delta_e", "colour", "color_code"))
    if not is_colour:
        return None
    measured: dict[str, Any] = {"name": vals.get("colour") or vals.get("color_code"), "lab": None, "hex": None}
    lab = _lab_of([vals.get("L"), vals.get("a"), vals.get("b")])
    if lab:
        measured.update(lab=[round(v, 2) for v in lab], hex=lab_to_hex(lab), source="tool")
    elif load_image is not None:
        img = load_image(spec.camera_role)
        bgr = region_mean_bgr(img, result, program, spec.id) if img is not None else None
        if bgr is not None:
            measured.update(lab=bgr_to_lab(bgr), hex=_hex((bgr[2], bgr[1], bgr[0])), source="evidence")
    if measured["name"] is not None:
        measured["name"] = str(measured["name"])
    de = finite(vals.get("de", vals.get("delta_e")))
    limit = None
    for name in ("de", "delta_e"):
        lim = tool_limits(spec).get(name)
        if lim is not None and lim.hi is not None:
            limit = lim.hi
    if limit is None:
        limit = finite((spec.params or {}).get("max_de"))
    return {"expected": expected_colour(spec, program, vals), "measured": measured, "delta_e": de,
            "delta_e_limit": limit}


# ---------------------------------------------------------------- checks of one tool
def _status(tr: ToolResult) -> ToolStatus:
    try:
        return ToolStatus(int(tr.status))
    except ValueError:
        return ToolStatus.ERROR


def tool_checks(tr: ToolResult, spec: ToolSpec | None, good: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Every limited value of a tool: measured, limits, pass/fail, side, good-part range, one sentence."""
    if spec is None or not value_is_valid(_status(tr)):
        return []
    out = []
    for name, lim in tool_limits(spec).items():
        v = finite((tr.values or {}).get(name))
        if v is None:
            continue
        unit = value_unit(spec, name, lim)
        passed = Limits(lo=lim.lo, hi=lim.hi).check(v)
        side = None if passed else ("below" if lim.lo is not None and v < lim.lo else "above")
        base = good.get(f"{spec.id}.{name}") or {}
        rng = base.get("good_range")
        text = f"Measured {fmt(v, unit)}; needs {limits_text(lim.lo, lim.hi, unit)}"
        if rng:
            text += f"; good parts measure {fmt(rng[0])} to {fmt(rng[1], unit)} ({(base.get('ok') or {}).get('count', 0)} on record)"
        out.append({"name": name, "value": v, "lo": lim.lo, "hi": lim.hi, "unit": unit, "passed": passed,
                    "side": side, "good_range": rng, "good_count": (base.get("ok") or {}).get("count", 0),
                    "text": text + "."})
    out.sort(key=lambda c: c["passed"])
    return out


# ---------------------------------------------------------------- the report
def _name(spec: ToolSpec | None, tr: ToolResult) -> str:
    if tr.tool_id == STATION_TOOL:
        return "Station"
    return (spec.name or spec.id) if spec is not None else tr.tool_id


def _lead_phrase(item: dict[str, Any]) -> str:
    failing = [c for c in item["checks"] if not c["passed"]]
    colour = item.get("colour") or {}
    if failing:
        c = failing[0]
        text = f"{item['name']} measured {fmt(c['value'], c['unit'])} but needs {limits_text(c['lo'], c['hi'], c['unit'])}"
        if c["good_range"]:
            text += f" (good parts {fmt(c['good_range'][0])} to {fmt(c['good_range'][1], c['unit'])})"
        return text
    exp, got = (colour.get("expected") or {}).get("name"), (colour.get("measured") or {}).get("name")
    if exp and got and exp != got:
        return f"{item['name']} found colour {got} where {exp} was expected"
    msg = (item.get("message") or "").strip().rstrip(".")
    return f"{item['name']}: {msg}" if msg else f"{item['name']} failed"


def _sentence(text: str) -> str:
    text = text.strip()
    return text if text.endswith((".", "!", "?")) else text + "."


def headline(result: InspectionResult, program: Program | None, failing: list[dict[str, Any]],
             skipped: list[dict[str, Any]], judged: int) -> str:
    total = TotalStatus(int(result.total))
    if total == TotalStatus.OK:
        return f"Part OK: all {judged} checks passed."
    if total == TotalStatus.TIMEOUT:
        cycle = finite((result.timings_ms or {}).get("cycle"))
        limit = program.max_cycle_ms if program is not None else None
        extra = f" ({fmt(cycle)} ms, the maximum is {limit} ms)" if cycle is not None and limit else ""
        return _sentence(f"Not judged: the inspection ran over its maximum cycle time{extra}; the part counts as NG")
    if total == TotalStatus.ABORTED:
        return "Aborted by the PLC or an operator before a result; the part counts as NG."
    if total == TotalStatus.CHALLENGE_PASS:
        return "Challenge part detected correctly."
    if total == TotalStatus.CHALLENGE_FAIL:
        return "Challenge part NOT detected as expected: the station needs attention before production continues."
    if total == TotalStatus.TEST:
        return "Test result: not a production judgement."
    if total == TotalStatus.NONE:
        return "No judgement was recorded for this trigger."
    if not failing:
        return "Rejected, but no failing check is on record (the evidence may be incomplete)."
    lead = failing[0]
    if total == TotalStatus.NOT_EVALUATED:
        if lead["tool_id"] == STATION_TOOL:
            return _sentence(f"Not judged: {(lead.get('message') or 'the station could not inspect').rstrip('.')}")
        return _sentence(f"Not judged: {lead['name']} could not evaluate the image"
                         + (f" ({lead['message'].rstrip('.')})" if lead.get("message") else ""))
    text = "Rejected because " + _lead_phrase(lead)
    others = len(failing) - 1
    if others:
        text += f", and {others} other check{'s' if others != 1 else ''} failed"
    if skipped:
        text += (f"; {len(skipped)} check{'s' if len(skipped) != 1 else ''} could not run because "
                 f"{lead['name']} did not find the part" if lead.get("provides_pose") else
                 f"; {len(skipped)} check{'s' if len(skipped) != 1 else ''} could not run")
    return _sentence(text)


def failure_report(result: InspectionResult, program: Program | None, baselines: dict[str, Any] | None = None, *,
                   load_image: ImageLoader | None = None, crop_url: CropUrl | None = None) -> dict[str, Any]:
    """Headline + failing checks + skipped checks + passed checks for one result.

    program is the revision the result was judged with (None if it no longer exists: values are still shown, limits
    come from the stored tool values only). baselines (check_baselines) supplies the good-part ranges; load_image(role)
    returns the evidence image for colour swatches; crop_url(tool_id, role) builds the crop link."""
    good = {c["key"]: c for c in (baselines or {}).get("checks", [])}
    specs = {t.id: t for t in program.tools} if program is not None else {}
    failing: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    passed: list[dict[str, Any]] = []
    identify = None
    first = result.first_fail
    ordered = sorted(result.tools, key=lambda t: (t.tool_id != first, 0))  # the station's first failure leads
    for tr in ordered:
        if tr.tool_id == IDENTIFY_TOOL:
            identify = dict(tr.values or {})
            continue
        spec = specs.get(tr.tool_id)
        status = _status(tr)
        item: dict[str, Any] = {
            "tool_id": tr.tool_id, "name": _name(spec, tr), "type": spec.type if spec else None,
            "camera_role": spec.camera_role if spec else None, "status": int(status), "status_name": status.name,
            "gating": bool(tr.gating), "message": tr.message, "action": tr.action, "reason": tr.reason,
            "provides_pose": tr.pose is not None or bool(spec and spec.type.startswith("locate")),
        }
        if status == ToolStatus.NOT_EXECUTED:
            if tr.gating:
                skipped.append(item)
            continue
        if status == ToolStatus.DISABLED:
            continue
        item["checks"] = tool_checks(tr, spec, good)
        failed = tr.gating and status in (ToolStatus.NG, ToolStatus.ERROR)
        if failed:
            item["colour"] = colour_detail(tr, spec, program, result, load_image)
            item["crop_url"] = None
            role = spec.camera_role if spec else None
            if crop_url is not None and role and role in (result.evidence or {}):
                item["crop_url"] = crop_url(tr.tool_id, role)
            if tr.tool_id == STATION_TOOL:
                item["details"] = (tr.values or {}).get("reasons") or []
            failing.append(item)
        else:
            passed.append({k: item[k] for k in ("tool_id", "name", "type", "status", "status_name", "gating")}
                          | {"checks": item["checks"]})
    judged = len(failing) + len([p for p in passed if p["gating"]])
    total = TotalStatus(int(result.total))
    text = headline(result, program, failing, skipped, judged)
    return {
        "id": result.inspection_id, "part_seq": result.part_seq,
        "program_number": result.program_number, "program_revision": result.program_revision,
        "program_name": program.name if program is not None else None,
        "total": int(total), "total_name": total.name, "is_test": result.is_test, "source": result.source,
        "started_at": result.started_at, "reason_code": result.reason_code,
        "headline": text,
        "summary": (f"{len(failing)} of {judged} checks failed" if failing else f"{judged} checks passed")
                   + (f", {len(skipped)} not run" if skipped else "") + ".",
        "failing": failing, "skipped": skipped, "passed": passed,
        "identification": identify,
        "history": (baselines or {}).get("counts"),
        "evidence_roles": sorted((result.evidence or {}).keys()),
    }
