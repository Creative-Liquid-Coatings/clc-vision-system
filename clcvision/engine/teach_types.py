"""Per-tool-type teach procedures (lane N2 brief).

* locate.pattern: template = the ROI of the first OK image (ref = ROI centre); score limit
  max(0.5, min(OK scores) - 0.1); warns when a second, distinct match would also pass (ambiguous ROI).
* locate.blob: ref_angle_deg = axial mean of the OK principal axes; area limits by the numeric rule.
* presence.*, edge.*, measure.circle, quality.image: numeric rule (teach_core.teach_limits).
* color.id: adds / updates catalogue colour params.expected from the trimmed L*a*b* mean of OK images.
* color.area: reference L*a*b* from OK images (when not set), then area limits.
* code.read: learns the format(s) and a regular expression from the decoded OK texts.
* compare.template: mean / std reference from OK images (warns below 5: HALCON / Keyence want many more).
"""
from __future__ import annotations

import math
import re
from typing import Any

import numpy as np

from ..model.program import Limits
from ..model.status import ToolStatus
from ..tools.code import CodeRead
from ..tools.color import ColorArea, ColorId, roi_lab_pixels
from ..tools.colorimetry import ciede2000, trimmed_lab_mean
from ..tools.common import (FrameImage, canonical_shape, local_frame, parse_params, region_from_polygon,
                            roi_polygon, sample_canonical)
from ..tools.compare import encode_reference
from ..tools.locate import BlobLocate, PatternLocate
from ..tools.matching import PatternModel
from ..tools.resources import png_b64_encode
from .contract import TeachOutcome
from .teach_core import (TeachError, TeachSession, build_report, measurement_failure, merged_entry, teach_limits,
                         verify)


def teach_generic(session: TeachSession) -> TeachOutcome:
    spec, values = teach_limits(session, session.spec)
    return TeachOutcome(spec=spec, resources={}, report=build_report(session, spec, verify(session, spec), values))


def _roi_region(sample, spec):
    img = FrameImage(sample.ctx.image)
    return img, region_from_polygon(roi_polygon(spec.roi, sample.ctx.pose), img.shape)


def teach_pattern(session: TeachSession) -> TeachOutcome:
    spec = session.spec
    params = parse_params(spec.params, PatternLocate.PARAMS)
    first = session.ok[0]
    img, region = _roi_region(first, spec)
    template = img.gray_u8(region.box)
    frame = local_frame(spec.roi)
    centre = first.ctx.pose.apply([[frame.cx, frame.cy]])[0]
    ref = (float(centre[0] - region.box[0]), float(centre[1] - region.box[1]))
    mask = None if bool((region.mask > 0).all()) else region.mask
    try:
        model = PatternModel(template, mask, ref, params["angle_range_deg"], params["pyramid_levels"])
    except ValueError as exc:
        raise TeachError("teach-template", f"the ROI cannot serve as a pattern: {exc}",
                         "Draw the ROI around a feature-rich, unique area of the part.") from exc
    entry: dict[str, Any] = {"png_b64": png_b64_encode(template), "ref_x": ref[0], "ref_y": ref[1],
                             "px_per_mm": float(first.ctx.px_per_mm)}
    if mask is not None:
        entry["mask_png_b64"] = png_b64_encode(mask)
    templates = merged_entry(session.program, "templates", spec.id, entry)
    resources = {**session.resources, "templates": templates}
    scores: dict[str, list[float]] = {"ok": [], "ng": []}
    for sample, res in session.run(spec, resources):
        problem = measurement_failure(res)
        if problem is not None:
            if sample.label == "ok":
                raise TeachError("teach-measure-failed", f"pattern not found on OK image #{sample.index}: {problem}",
                                 "Check that every OK image shows the part inside the search area.")
            continue
        scores[sample.label].append(float(res.values["score"]))
    lo = round(max(0.5, min(scores["ok"]) - 0.1), 4)
    new_spec = spec.model_copy(update={"limits": {**spec.limits, "score": Limits(lo=lo)}})
    verification = verify(session, new_spec, resources)
    box = (0, 0, img.width, img.height)
    matches = model.find(img.gray(box), max_matches=2)
    second = matches[1].score if len(matches) > 1 else None
    warnings = []
    if second is not None and second >= lo:
        warnings.append(f"Pattern is ambiguous: a second match scores {second:.2f} (limit {lo:.2f}); "
                        "choose a more distinctive ROI or search_area = roi.")
    values = {"score": {"ok": scores["ok"], "ng": scores["ng"], "lo": lo,
                        "margin": (lo - max(scores["ng"])) if scores["ng"] else None}}
    report = build_report(session, new_spec, verification, values, warnings, min_ok=1,
                          template_px=[int(template.shape[1]), int(template.shape[0])], second_best_score=second)
    return TeachOutcome(spec=new_spec, resources={"templates": templates}, report=report)


def teach_blob(session: TeachSession) -> TeachOutcome:
    spec = session.spec
    params = parse_params(spec.params, BlobLocate.PARAMS)
    ref = 0.0
    if params["orientation"] == "moments":
        probe = spec.model_copy(update={"params": {**spec.params, "ref_angle_deg": 0.0}, "limits": {}})
        axes = []
        for sample, res in session.run(probe):
            if sample.label != "ok":
                continue
            if res.status != ToolStatus.OK:
                raise TeachError("teach-measure-failed", f"blob not located on OK image #{sample.index}: {res.message}",
                                 "Check threshold and ROI on this image.")
            axes.append(math.radians(float(res.values["axis_deg"])))
        ref = 0.5 * math.degrees(math.atan2(float(np.mean(np.sin(2 * np.array(axes)))),
                                            float(np.mean(np.cos(2 * np.array(axes))))))
    taught = spec.model_copy(update={"params": {**spec.params, "ref_angle_deg": round(ref, 4)}})
    new_spec, values = teach_limits(session, taught)
    report = build_report(session, new_spec, verify(session, new_spec), values, ref_angle_deg=round(ref, 4))
    return TeachOutcome(spec=new_spec, resources={}, report=report)


def _ok_lab(session: TeachSession, trim_pct: float) -> np.ndarray:
    labs = []
    for sample in session.ok:
        img, region = _roi_region(sample, session.spec)
        if not img.color:
            raise TeachError("teach-colour-mono", "colour teach needs colour (BGR8) images",
                             "Use a colour camera / colour images for this tool.")
        labs.append(trimmed_lab_mean(roi_lab_pixels(img, region.box, region.mask), trim_pct))
    return np.array(labs, np.float64)


def teach_color_id(session: TeachSession) -> TeachOutcome:
    spec = session.spec
    params = parse_params(spec.params, ColorId.PARAMS)
    name = params["expected"]
    if not name:
        raise TeachError("teach-colour-name", "set the tool's 'expected' colour name before teaching",
                         "Enter the colour name (e.g. the paint code) in the tool parameters.")
    labs = _ok_lab(session, params["trim_pct"])
    mean = labs.mean(axis=0)
    spread = float(ciede2000(labs, mean[None, :]).max())
    entry = {"name": name, "L": round(float(mean[0]), 4), "a": round(float(mean[1]), 4),
             "b": round(float(mean[2]), 4), "n_images": int(len(labs)), "spread_de": round(spread, 4)}
    colours = [dict(c) for c in (session.program.resources.get("colors") or []) if isinstance(c, dict)]
    index = next((i for i, c in enumerate(colours) if c.get("name") == name), None)
    if index is None:
        colours.append(entry)
    else:
        colours[index] = entry
    resources = {**session.resources, "colors": colours}
    warnings = []
    for other in colours:
        if other.get("name") == name:
            continue
        try:
            d = float(ciede2000(mean, np.array([other["L"], other["a"], other["b"]], np.float64)))
        except (KeyError, TypeError, ValueError):
            continue
        if d < params["max_de"] + params["min_margin"]:
            warnings.append(f"'{other['name']}' is only {d:.2f} dE00 from '{name}': identification may reject "
                            "parts as ambiguous (camera Lab cannot separate them reliably).")
    if spread > params["max_de"] / 2:
        warnings.append(f"OK images spread {spread:.2f} dE00 - check lighting stability and the ROI.")
    report = build_report(session, spec, verify(session, spec, resources),
                          {"lab": [round(float(v), 4) for v in mean], "spread_de": spread}, warnings,
                          min_ok=3, colour=entry)
    return TeachOutcome(spec=spec, resources={"colors": colours}, report=report)


def teach_color_area(session: TeachSession) -> TeachOutcome:
    spec = session.spec
    params = parse_params(spec.params, ColorArea.PARAMS)
    if params["reference"] is None and not params["paint_code"]:
        mean = _ok_lab(session, 5.0).mean(axis=0)
        spec = spec.model_copy(update={"params": {**spec.params, "reference": [round(float(v), 4) for v in mean]}})
    new_spec, values = teach_limits(session, spec)
    return TeachOutcome(spec=new_spec, resources={},
                        report=build_report(session, new_spec, verify(session, new_spec), values))


_CLASSES = ((str.isdigit, r"\d"), (lambda c: c.isascii() and c.isupper(), "[A-Z]"),
            (lambda c: c.isascii() and c.islower(), "[a-z]"))


def _runs(text: str) -> list[tuple[str, str]]:
    """Text split into runs of one character class (digit / upper / lower) or single literal characters."""
    runs: list[tuple[str, str]] = []
    for ch in text:
        cls = next((pattern for test, pattern in _CLASSES if test(ch)), None)
        if cls is not None and runs and runs[-1][0] == cls:
            runs[-1] = (cls, runs[-1][1] + ch)
        else:
            runs.append((cls if cls is not None else "literal", ch))
    return runs


def learn_regex(texts: list[str]) -> str:
    """A regular expression that accepts the OK texts and their structural siblings.

    Runs identical in at least 3 samples stay literal (e.g. a part-number prefix); otherwise digits /
    letters generalise to their class with the observed lengths; punctuation always stays literal."""
    groups: dict[tuple[str, ...], list[list[tuple[str, str]]]] = {}
    for text in texts:
        runs = _runs(text)
        groups.setdefault(tuple(c for c, _ in runs), []).append(runs)
    if len(groups) > 5:
        lengths = [len(t) for t in texts]
        return r"[ -~]{%d,%d}" % (min(lengths), max(lengths))
    patterns = []
    for key, members in groups.items():
        parts = []
        for j, cls in enumerate(key):
            values = [m[j][1] for m in members]
            if cls == "literal" or (len(members) >= 3 and len(set(values)) == 1):
                parts.append(re.escape(values[0]) if cls != "literal" or len(set(values)) == 1
                             else "[" + "".join(sorted({re.escape(v) for v in values})) + "]")
            else:
                lo, hi = min(map(len, values)), max(map(len, values))
                parts.append(cls + ("{%d}" % lo if lo == hi else "{%d,%d}" % (lo, hi)))
        patterns.append("".join(parts))
    patterns = sorted(set(patterns))
    return patterns[0] if len(patterns) == 1 else "(?:" + "|".join(patterns) + ")"


def teach_code(session: TeachSession) -> TeachOutcome:
    spec = session.spec
    probe = spec.model_copy(update={"params": {**spec.params, "expected_regex": None}})
    texts, formats, modules = [], set(), []
    for sample, res in session.run(probe):
        if sample.label != "ok":
            continue
        if res.status != ToolStatus.OK:
            raise TeachError("teach-code-unread", f"OK image #{sample.index}: {res.message}",
                             "Check focus, lighting and the ROI - the code must read on every OK part.")
        texts.append(str(res.values["text"]))
        formats.add(str(res.values["format"]))
        if res.values.get("module_px") is not None:
            modules.append(float(res.values["module_px"]))
    regex = learn_regex(texts)
    new_spec = spec.model_copy(update={"params": {**spec.params, "formats": sorted(formats), "expected_regex": regex}})
    warnings = []
    if modules and min(modules) < 4.0:
        warnings.append(f"Module size {min(modules):.1f} px is below 4 px - reading margin is low "
                        "(move the camera closer or use a larger code).")
    if len(texts) < 3:
        warnings.append("The text pattern was generalised from fewer than 3 codes - review expected_regex.")
    parse_params(new_spec.params, CodeRead.PARAMS)
    report = build_report(session, new_spec, verify(session, new_spec), {"module_px": modules}, warnings,
                          min_ok=1, texts=texts, regex=regex)
    return TeachOutcome(spec=new_spec, resources={}, report=report)


def teach_compare(session: TeachSession) -> TeachOutcome:
    spec = session.spec
    shape = canonical_shape(local_frame(spec.roi), session.scale)
    patches = []
    for sample in session.ok:
        img, _region = _roi_region(sample, spec)
        patches.append(sample_canonical(img, spec.roi, sample.ctx.pose, shape=shape).gray.astype(np.float64))
    stack = np.stack(patches)
    mean = stack.mean(axis=0)
    std = stack.std(axis=0, ddof=1) if len(patches) > 1 else np.zeros_like(mean)
    references = merged_entry(session.program, "references", spec.id,
                              encode_reference(mean, std, len(patches), session.scale))
    resources = {**session.resources, "references": references}
    limits = dict(spec.limits)
    limits.setdefault("defect_area_px", Limits(hi=0.0, unit="px"))
    new_spec = spec.model_copy(update={"limits": limits})
    warnings = []
    if len(patches) < 5:
        warnings.append(f"Reference built from {len(patches)} good picture(s); use at least 5, ideally 20-30, so the "
                        "reference captures the normal variation between good parts.")
    report = build_report(session, new_spec, verify(session, new_spec, resources), {}, warnings, min_ok=1,
                          grid=[int(shape[1]), int(shape[0])],
                          note="OK verification is in-sample (the OK images built the reference).")
    return TeachOutcome(spec=new_spec, resources={"references": references}, report=report)
