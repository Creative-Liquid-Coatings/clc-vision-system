"""Teach color.paint from OK images (added 2026-11-21, lane PAINT-OCR).

Why its own module: teach_types.py is shared by every lane; keeping the paint procedure here keeps the merge to a
one-line registration in teach.py.

Procedure: the tool's own measurement (same spots, glare rejection and light correction as at run time) runs on
every OK image; each image gives one L*a*b* (median over its spots). With a white reference patch and no taught
white colour yet, the patch's median colour over the OK images becomes params.white_lab first, so later parts are
corrected back to the teach-time light. The entry named by params.expected (name or paint code) is then taught
(paint.teach_entry: refs, tolerance from the spread) into the catalogue copy in resources["paints"]; a missing
catalogue starts from the original station's nine nominal paints. Bare plastic is taught the same way with a tool
whose expected names a catalogue entry of kind "substrate".
"""
from __future__ import annotations

import numpy as np

from ..tools.common import FrameImage, parse_params, region_from_polygon, roi_polygon
from ..tools.paint import (
    ColorPaint,
    catalogue_json,
    default_catalogue,
    measure,
    parse_catalogue,
    teach_entry,
    white_patch,
)
from .contract import TeachOutcome
from .teach_core import TeachError, TeachSession, build_report, verify


def teach_color_paint(session: TeachSession) -> TeachOutcome:
    spec = session.spec
    params = parse_params(spec.params, ColorPaint.PARAMS)
    wanted = (params["expected"] or "").strip()
    if not wanted:
        raise TeachError("teach-paint-name", "set the tool's 'expected' paint (name or paint code) before teaching",
                         "Enter the paint name, e.g. Half Dome or A9E, in the tool parameters.")
    raw = session.program.resources.get("paints")
    try:
        entries = parse_catalogue(raw) if raw else default_catalogue()
    except ValueError as exc:
        raise TeachError("teach-paint-catalogue", f"the program's paint catalogue is invalid: {exc}",
                         "Fix or replace resources.paints (copy the station catalogue in again).") from exc
    target = next((e for e in entries if e.matches(wanted)), None)
    name, code, kind = (target.name, target.code, target.kind) if target else (wanted, "", "paint")
    white_lab = params["white_lab"]
    samples = []
    for sample in session.ok:
        img = FrameImage(sample.ctx.image)
        if not img.color:
            raise TeachError("teach-colour-mono", "paint teach needs colour (BGR8) images",
                             "Use a colour camera / colour images for this tool.")
        samples.append((sample, img, region_from_polygon(roi_polygon(spec.roi, sample.ctx.pose), img.shape)))
    taught_white = None
    if params["white_roi"] is not None and white_lab is None:
        whites = []
        for sample, img, _region in samples:
            patch = white_patch(sample.ctx, img, params)
            px = patch[0][patch[0].max(axis=1) < params["glare_level"]] if patch is not None else np.zeros((0, 3))
            if px.shape[0] < 20:
                raise TeachError("teach-paint-white", f"OK image #{sample.index}: the white reference patch is "
                                 "overexposed or empty", "Lower the exposure or move white_roi onto a matt patch.")
            m = measure(sample.ctx, img, _region, params, None, None)
            whites.append(m.white_lab_measured)
        white_lab = [round(float(v), 3) for v in np.median(np.stack(whites), axis=0)]
        taught_white = white_lab
    labs, failures = [], []
    for sample, img, region in samples:
        m = measure(sample.ctx, img, region, params, None, white_lab)
        if m.lab is None:
            failures.append(f"OK image #{sample.index}: no spot with enough usable pixels ({m.glare_pct:.0f} % glare)")
            continue
        labs.append(m.lab)
    if failures:
        raise TeachError("teach-measure-failed", "; ".join(failures), "Move the spots onto clear paint or reduce glare.")
    entries, entry_report = teach_entry(entries, name, np.stack(labs), code, kind,
                                        source=f"taught by tool '{spec.id}' from {len(labs)} OK image(s)",
                                        min_margin=params["min_margin"])
    catalogue = catalogue_json(entries)
    new_params = dict(spec.params)
    if taught_white is not None:
        new_params["white_lab"] = taught_white
    new_spec = spec.model_copy(update={"params": new_params})
    resources = {**session.resources, "paints": catalogue}
    warnings = list(entry_report["warnings"])
    untaught = [e.name for e in entries if e.kind == "paint" and not e.taught]
    if untaught:
        warnings.append("Not yet taught on this camera (nominal swatch only, identification may be unreliable): "
                        + ", ".join(untaught))
    report = build_report(session, new_spec, verify(session, new_spec, resources),
                          {"lab": entry_report["lab_mean"], "spread_de": entry_report["spread_de"]}, warnings,
                          min_ok=3, paint=entry_report, white_lab=white_lab)
    return TeachOutcome(spec=new_spec, resources={"paints": catalogue}, report=report)
