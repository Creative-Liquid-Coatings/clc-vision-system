"""One-click builder: the label's contents, the paint colour's name and the clip count (lane LABEL, 2026-11-28).

label_tool_spec   the label.read tool of the label site (print + code, fields, cross-checks with locator and paint)
label_fallback    a label.read that reads nothing on the good part becomes the old code.read (code content), with why
teach_label       runs the program on EVERY good round, teaches the expected fields from what was read (labelfields.
                  teach_expected, TEACH_FIELDS only: part number, hand, colour name - the rest is recorded), the label
                  part number of the identified drawing (part_labels), the colour name's family (colour_families,
                  from the paint measured on the good part) and names the paint colour after it ('MIDNIGHT (black)')
clip_summary      clips on the drawing / reachable by a shot / checked by a tool, in words for the Review step

Generic: nothing here knows a part; every expected value comes from the good part on the station.
"""
from __future__ import annotations

import json
from statistics import median
from typing import Any

from ..engine import execute
from ..model.program import Program, Reason, ROISpec, ToolSpec
from ..model.status import ToolStatus
from ..tools import labelfields as lf
from ..tools.color import colour_family, families_agree, name_family
from .autoprogram import code_pattern

TEACH_FIELDS = ("part_number", "hand", "colour_name")


def label_in_closeup(img: Any) -> tuple[float, float] | None:
    """Centre (px) of the largest label in a close-up, None when there is none."""
    import cv2
    import numpy as np

    from ..tools.text import find_labels
    g = img if img.ndim == 2 else cv2.cvtColor(img[..., :3], cv2.COLOR_BGR2GRAY)
    if g.dtype != np.uint8:
        return None
    regs = [r for r in find_labels(g, 40.0, 4) if r.length <= 4.5 * max(r.width, 1.0)]
    if not regs:
        return None
    r = max(regs, key=lambda r: r.length * r.width)
    return float(r.cx), float(r.cy)


def label_tool_spec(prog: Program, role: str, fixture: str | None, roi: ROISpec) -> ToolSpec:
    """The label site's label.read (expected fields empty until teach_label)."""
    return ToolSpec(
        id="label", type="label.read", camera_role=role, name="Label contents", fixture=fixture, roi=roi,
        params={"expected": [], "not_judged": list(lf.VARYING), "part_tool": "locator" if prog.tool("locator") else "",
                "colour_tool": "paint" if prog.tool("paint") else "", "part_labels": [], "colour_families": []},
        reasons=[Reason(code=1, text="Label wrong or not readable",
                        action="Check the label (right part, hand, colour) and the close-up picture.")])


def label_fallback(t: ToolSpec, r: Any, rows: dict[str, dict[str, Any]], notes: list[str]) -> None:
    """label.read failed on the good part: check the label's code instead (its content when it was decoded)."""
    v = getattr(r, "values", None) or {}
    code = v.get("code") if isinstance(v.get("code"), str) else None
    regex, why = code_pattern(code) if code else ("", "")
    lp = v.get("letter_px")
    size = f" (letters {lp:.0f} px tall in the close-up)" if isinstance(lp, (int, float)) else ""
    notes.append(f"Label text not read on the good part{size}: {getattr(r, 'message', '') or 'nothing legible'}. Only "
                 "the label's code is checked; zoom the label close-up in further (letters need 15 px or more).")
    t.type, t.name = "code.read", "Label code"
    t.params = {"expected_regex": regex or None, "search": "anywhere"}
    t.limits = {}
    if t.id in rows:
        rows[t.id]["check"] = "Label code (the print was not readable on the good part)"
        rows[t.id]["expected"] = why


def _fields(v: dict[str, Any]) -> dict[str, str]:
    try:
        f = json.loads(v.get("fields") or "{}")
    except (TypeError, ValueError):
        return {}
    return {str(k): str(x) for k, x in f.items() if x not in (None, "")} if isinstance(f, dict) else {}


def _run(prog: Program, sets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for s in sets:
        try:
            ex = execute(prog, s)
        except Exception as exc:  # noqa: BLE001 - one bad round must not stop the build
            out.append({"error": str(exc)})
            continue
        by = {r.tool_id: r for r in ex.tools}
        out.append({"label": by.get("label"), "paint": by.get("paint")})
    return out


def teach_label(prog: Program, sets: list[dict[str, Any]], rows: dict[str, dict[str, Any]], notes: list[str],
                part_number: str, hand: str) -> dict[str, Any] | None:
    """Teach label.read's expected fields from every good round (see the module text); None without a label.read."""
    t = prog.tool("label")
    if t is None or t.type != "label.read" or not t.enabled:
        return None
    runs = _run(prog, sets)
    reads, texts, letters, codes, paints, ms = [], [], [], [], [], []
    for x in runs:
        r = x.get("label")
        if r is None:
            continue
        v = r.values or {}
        reads.append(_fields(v))
        texts.append(str(v.get("text") or ""))
        if isinstance(v.get("letter_px"), (int, float)):
            letters.append(float(v["letter_px"]))
        if isinstance(v.get("ocr_ms"), (int, float)):
            ms.append(float(v["ocr_ms"]))
        if v.get("code"):
            codes.append(str(v["code"]))
        p = x.get("paint")
        pv = (p.values or {}) if p is not None else {}
        if all(isinstance(pv.get(k), (int, float)) for k in ("L", "a", "b")):
            paints.append((float(pv["L"]), float(pv["a"]), float(pv["b"])))
    expected, tnotes = lf.teach_expected(reads, lf.VARYING)
    judged = {k: v for k, v in expected.items() if k in TEACH_FIELDS}
    for n in tnotes:
        if n["judged"] and n["field"] not in TEACH_FIELDS:
            n["judged"] = False
            n["why"] = "the same on every good round; recorded (an engineer may add it to the expected fields)"
    fam = colour_family(*[median(c) for c in zip(*paints, strict=True)]) if paints else None
    families: list[str] = []
    name = judged.get("colour_name")
    if name and fam:
        said = name_family(name)
        if said is None or families_agree(said, fam):
            families = [f"{name}={said or fam}"]
        else:
            t.params["colour_tool"] = ""
            notes.append(f"The label says {name} ({said}) but the paint measures {fam}: the label colour cross-check is "
                         "off - check the part and its label before saving.")
    if judged.get("hand") and hand and not lf.same(judged["hand"], hand):
        notes.append(f"The label says {judged['hand']} but the part was identified as {part_number} {hand}: check the "
                     "part and its label before saving.")
    t.params["expected"] = lf.expected_list(judged)
    t.params["part_labels"] = [f"{part_number}={judged['part_number']}"] if judged.get("part_number") else []
    t.params["colour_families"] = families
    paint = prog.tool("paint")
    if paint is not None and fam:
        cname = f"{name} ({fam})" if name else fam.capitalize()
        for c in prog.resources.get("colors") or []:
            if c.get("name") == paint.params.get("expected"):
                c["name"] = cname
        paint.params["expected"] = cname
        paint.name = f"Paint colour: {cname}"
        if "paint" in rows:
            rows["paint"]["check"] = f"Colour {cname} as taught (dE00 {paint.params.get('max_de', 8)})"
    # verify on every round; a taught field that still fails a good round is left out (it is read unreliably here)
    dropped_fields: list[str] = []
    for _ in range(2):
        bad = []
        for x in _run(prog, sets):
            r = x.get("label")
            if r is not None and r.status != ToolStatus.OK and _fields(r.values or {}):
                bad.append(r)          # a round that read nothing at all is a picture problem, not a wrong field
        if not bad:
            break
        for r in bad:
            try:
                checks = json.loads((r.values or {}).get("checks") or "[]")
            except (TypeError, ValueError):
                checks = []
            for c in checks:
                if c.get("ok") is False and c["field"] in judged and c.get("read"):
                    judged.pop(c["field"])
                    dropped_fields.append(c["field"])
        t.params["expected"] = lf.expected_list(judged)
        if not judged:
            break
    if dropped_fields:
        notes.append("Label fields left out (they did not read the same on every good round): "
                     + ", ".join(sorted(set(dropped_fields))) + ".")
    row = rows.get("label")
    if row is not None:
        row["check"] = ("Label contents: " + (", ".join(lf.FIELD_NAMES.get(k, k) for k in judged) or "no field")
                        + " must match; date / lot / serial read and recorded")
        row["expected"] = "; ".join(t.params["expected"]) or "nothing judged (no field read the same on every round)"
    if not judged:
        notes.append("Label: no field read the same on every good round - the label is read and recorded but nothing "
                     "on it is judged. Check the close-up (sharp? whole label in view?) and teach again.")
    else:
        notes.append("Label checked: " + ", ".join(f"{lf.FIELD_NAMES.get(k, k)} {v}" for k, v in judged.items())
                     + f" (taught on {len(reads)} good round{'s' if len(reads) != 1 else ''}; date, lot and serial are "
                       "recorded, not judged).")
    return {"rounds": len(reads), "expected": judged, "fields": tnotes, "reads": reads, "texts": texts[:6],
            "codes": sorted(set(codes)), "letter_px": round(median(letters), 1) if letters else None,
            "ocr_ms": round(median(ms)) if ms else None, "colour_family": fam, "colour_families": families,
            "part_labels": t.params["part_labels"], "dropped_fields": sorted(set(dropped_fields)),
            "rule": lf.OCR_RULE}


def clip_summary(sites: list[dict[str, Any]], prog: Program) -> dict[str, Any]:
    """Clips on the drawing, clips a shot can reach (visible and in the picture), clips with a check tool."""
    clips = [s for s in sites if s.get("kind") == "clip"]
    reach = [s for s in clips if s.get("visible", True) and s.get("enabled", True)]
    checked = [s for s in clips if prog.tool(s["id"]) is not None and prog.tool(s["id"]).enabled]
    off = [f"{s.get('name', s['id'])}: {s.get('why_off') or 'switched off'}" for s in clips if s not in reach]
    text = (f"Clips: {len(clips)} on the drawing, {len(reach)} reachable, {len(checked)} checked"
            + (f" ({'; '.join(off)})" if off else "") + ".")
    return {"drawing": len(clips), "reachable": len(reach), "checked": len(checked),
            "ids": [s["id"] for s in checked], "left_out": off, "text": text}
