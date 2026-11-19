"""Demo content: a taught, verified, approved and active program on the synthetic part camera.

Runs only when program 1 does not exist (idempotent). Everything it creates is labelled DEMO:

* Library collections demo-ok / demo-ng / demo-other / demo-colours, rendered by acquisition.synthetic
  (a painted bracket at 4 px/mm with two clips, a plugged hole, a Data Matrix label and a colour panel).
* Program 1 "DEMO Bracket - Forest Green": image-quality gate, pattern locator (position/rotation limits catch an
  unseated part), clip 1, clip 2, hole plug, paint colour (CIEDE2000 against a 9-colour catalogue), label code and a
  paint-surface compare. Limits come from Teach on OK and NG images, exactly as an engineer would do it in Program
  Studio; then the regression set is verified.
* Approval: the program is approved by the seed's "demo-quality" user, which is not the author ("demo-engineer").
  The audit log says plainly that this is demo content, not a production approval.
* Station mode "simulation": the synthetic camera may run, and every result is a TEST result (never production).
"""
from __future__ import annotations

import logging
import re
from typing import Any

import cv2
import numpy as np

from .acquisition import synthetic as synth
from .model.program import CameraRole, ChallengePartSpec, Limits, Program, Reason, ROISpec, ToolSpec
from .runtime.services import AppContext, ServiceError

log = logging.getLogger("clcvision.seed")

DEMO_NUMBER = 1
ENGINEER = "demo-engineer"
QUALITY = "demo-quality"
SEED_USER = "jarvis (demo seed)"
REF_SEED = 48                       # rendered closest to the nominal pose (0.1 deg): its template defines the part frame
OK_SEEDS = [REF_SEED] + list(range(101, 112))
TEACH_OK = OK_SEEDS[:8]
NG_PLAN = [("missing_clip", 201), ("missing_clip", 202), ("missing_clip", 203), ("missing_clip", 204), ("wrong_colour", 211),
           ("wrong_colour", 212), ("wrong_colour", 213), ("bare_hole", 221), ("bare_hole", 222), ("no_label", 231),
           ("no_label", 232), ("shifted", 241), ("scratch", 251), ("scratch", 252)]
# Locator score limit. Teach proposes (lowest OK score - 0.1) = about 0.78, but a part whose label is missing scores
# about 0.65 because the label is inside the template; the operator would then read "part not found" instead of
# "label missing". 0.45 still rejects a white part (0.25, wrong position) while the position/rotation window
# (+-15 mm, +-6 deg) guards against a false match. Decision recorded in the revision note.
LOCATOR_MIN_SCORE = 0.45
LABEL_REGEX = "^" + re.escape(synth.LABEL_PREFIX) + r"\|\d+$"     # part number | serial, e.g. PT01356769|48
OTHER_PLAN = [("blurred", 261), ("blurred", 262)]
COLOUR_SEEDS = (301, 302, 303)


def _png(img: np.ndarray) -> bytes:
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise RuntimeError("PNG encode failed")
    return buf.tobytes()


def _render_collections(lib: Any) -> dict[str, Any]:
    """Write the demo images into library collections; returns ids and per-image truth."""
    out: dict[str, Any] = {"ok": [], "ng": [], "other": [], "colours": {}, "truth": {}}

    def put(coll: str, name: str, img: np.ndarray, meta: dict[str, Any]) -> str:
        path = lib.root / coll / f"{name}.png"
        if not path.exists():
            path.write_bytes(_png(img))
        lib.write_meta(coll, {path.name: meta})
        from .library.service import image_id
        return image_id(coll, path.name)

    lib.ensure_collection("demo-ok", "DEMO - good parts (synthetic)", "synthetic",
                          "Rendered good parts with normal placement variation. Labelled OK.")
    lib.ensure_collection("demo-ng", "DEMO - defective parts (synthetic)", "synthetic",
                          "Rendered defects: missing clip, wrong colour, bare hole, no label, unseated part, scratch. Labelled NG.")
    lib.ensure_collection("demo-other", "DEMO - image-quality failures", "synthetic",
                          "Blurred images: the image-quality gate must answer NOT EVALUATED, never OK or a guess.")
    lib.ensure_collection("demo-colours", "DEMO - paint colour references", "synthetic",
                          "One part per catalogue colour, used to teach the colour catalogue.")
    for seed in OK_SEEDS:
        img, t = synth.render_part_with_truth(seed)
        iid = put("demo-ok", f"ok_seed{seed:03d}", img, {"label": "ok", "source": "synthetic", "seed": seed,
                                                        "note": "good part", "truth": t.to_dict()})
        out["ok"].append(iid)
        out["truth"][iid] = t
    for defect, seed in NG_PLAN:
        img, t = synth.render_part_with_truth(seed, defect=defect)
        note = defect.replace("_", " ")
        if defect == "missing_clip":
            note = f"{str(t.missing_clip).replace('_', ' ')} missing"
        iid = put("demo-ng", f"ng_{defect}_seed{seed:03d}", img, {"label": "ng", "source": "synthetic", "seed": seed,
                                                                  "defect": defect, "note": note, "truth": t.to_dict()})
        out["ng"].append(iid)
        out["truth"][iid] = t
    for defect, seed in OTHER_PLAN:
        img, t = synth.render_part_with_truth(seed, defect=defect)
        iid = put("demo-other", f"{defect}_seed{seed:03d}", img, {"label": "", "source": "synthetic", "seed": seed,
                                                                  "defect": defect, "note": "expect NOT EVALUATED",
                                                                  "truth": t.to_dict()})
        out["other"].append(iid)
    for colour in synth.COLOURS:
        ids = []
        for seed in (REF_SEED,) + COLOUR_SEEDS:
            img, t = synth.render_part_with_truth(seed, colour=colour)
            ids.append(put("demo-colours", f"{colour}_seed{seed:03d}", img,
                           {"label": "", "source": "synthetic", "seed": seed, "colour": colour, "note": colour}))
        out["colours"][colour] = ids
    return out


def _tool(id_: str, type_: str, name: str, roi: ROISpec, *, fixture: str | None = "locator", params=None,
          limits=None, reasons=None, cp_char: str | None = None, gating: bool = True) -> ToolSpec:
    return ToolSpec(id=id_, type=type_, name=name, fixture=fixture, roi=roi, params=params or {},
                    limits=limits or {}, reasons=reasons or [], cp_char=cp_char, gating=gating)


def _reasons(text: str, action: str, codes=(1, 2, 3)) -> list[Reason]:
    return [Reason(code=c, text=text, action=action) for c in codes]


def demo_program(ref_pose: Any) -> Program:
    k = synth.PX_PER_MM
    w_mm, h_mm = 1280 / k, 960 / k
    cx_img, cy_img = 639.5 / k, 479.5 / k            # pixel-centred image centre in image-frame mm
    ref_x, ref_y = ref_pose.x / k, ref_pose.y / k     # part origin of the reference image in image-frame mm
    seat = "Push the part fully into the nest and re-trigger; if it will not seat, check the nest for debris."
    tools = [
        _tool("image_quality", "quality.image", "Image quality gate", ROISpec(shape="rect", cx=cx_img, cy=cy_img,
              w=w_mm - 20, h=h_mm - 20), fixture=None,
              reasons=_reasons("Image too dark, too bright or out of focus - part NOT evaluated",
                               "Check the light and the lens (clean, focus lock); re-trigger. Call the technician if it repeats.",
                               codes=(1, 2, 3, 4))),
        _tool("locator", "locate.pattern", "Part locator", ROISpec(shape="rect", cx=ref_x, cy=ref_y, w=128, h=88),
              fixture=None, params={"angle_range_deg": 15.0, "search_area": "image"},
              reasons=[Reason(code=1, text="Part not found or wrong part", action="Check that the right part is in the nest and the camera view is clear."),
                       Reason(code=2, text="Part not seated (X position)", action=seat),
                       Reason(code=3, text="Part not seated (Y position)", action=seat),
                       Reason(code=4, text="Part rotated in the nest", action=seat)]),
        _tool("clip_1", "presence.area", "Clip 1 present", ROISpec(shape="rect", cx=40, cy=-24, w=12, h=6),
              params={"mode": "bright", "threshold": 128.0}, cp_char="CP-10 clip 1",
              reasons=_reasons("Clip 1 missing", "Install clip 1 and re-inspect; if it will not stay in, put the part in the red bin.")),
        _tool("clip_2", "presence.area", "Clip 2 present", ROISpec(shape="rect", cx=40, cy=24, w=12, h=6),
              params={"mode": "bright", "threshold": 128.0}, cp_char="CP-11 clip 2",
              reasons=_reasons("Clip 2 missing", "Install clip 2 and re-inspect; if it will not stay in, put the part in the red bin.")),
        _tool("hole_plug", "presence.area", "Hole plug fitted", ROISpec(shape="circle", cx=-34, cy=24, r=4.5),
              params={"mode": "bright", "threshold": 60.0}, cp_char="CP-12 plug",
              reasons=_reasons("Hole plug missing (bare hole)", "Fit the plug and re-inspect; check the plug supply at the station.")),
        _tool("paint_colour", "color.id", "Paint colour = Forest Green", ROISpec(shape="rect", cx=4, cy=0, w=22, h=22),
              params={"expected": "forest_green", "max_de": 6.0, "min_margin": 1.0, "trim_pct": 5.0}, cp_char="CP-20 colour"),
        _tool("label_code", "code.read", "Label Data Matrix", ROISpec(shape="rect", cx=-34, cy=-10, w=30, h=30),
              params={"formats": ["DataMatrix"], "expected_regex": LABEL_REGEX},
              cp_char="CP-30 label",
              reasons=_reasons("Label missing or unreadable", "Apply a new label from the printer and re-inspect.", codes=(1, 2, 3, 4, 5))),
        _tool("surface", "compare.template", "Paint surface (colour panel)", ROISpec(shape="rect", cx=4, cy=0, w=26, h=26),
              cp_char="CP-21 appearance"),
    ]
    return Program(
        number=DEMO_NUMBER, name="DEMO Bracket - Forest Green (synthetic camera)", part_numbers=["PT01356769"],
        cameras=[CameraRole(role="main", imaging_class="synthetic 1280x960 @ 4 px/mm", nominal_mm_per_px=1.0 / k)],
        tools=tools, max_cycle_ms=1500,
        challenge_parts=[
            ChallengePartSpec(id="CH-101", description="Red rabbit A: clip 1 removed", storage="Red-rabbit rack, slot A",
                              expected_total=2, expected_checks={"clip_1": 2}),
            ChallengePartSpec(id="CH-102", description="Red rabbit B: wrong paint colour", storage="Red-rabbit rack, slot B",
                              expected_total=2, expected_checks={"paint_colour": 2}),
            ChallengePartSpec(id="CH-103", description="Red rabbit C: hole plug missing", storage="Red-rabbit rack, slot C",
                              expected_total=2, expected_checks={"hole_plug": 2}),
        ],
        resources={"regression": {"ok": [], "ng": []}},
        author=ENGINEER,
        notes=("DEMO program on the synthetic part camera, created by the overnight seed. Taught from rendered OK/NG "
               "images and verified on its regression set. Not a production program."))


def _apply(program: Program, outcome: Any) -> Program:
    tools = [outcome.spec if t.id == outcome.spec.id else t for t in program.tools]
    res = dict(program.resources)
    res.update(outcome.resources or {})
    return program.model_copy(update={"tools": tools, "resources": res})


def _spec(program: Program, tool_id: str) -> ToolSpec:
    return next(t for t in program.tools if t.id == tool_id)


def _with_spec(program: Program, spec: ToolSpec) -> Program:
    return program.model_copy(update={"tools": [spec if t.id == spec.id else t for t in program.tools]})


def seed_demo(ctx: AppContext) -> dict[str, Any]:
    from .acquisition.registry import dev_cameras_enabled
    if not dev_cameras_enabled():       # a real station never gets demo content
        return {"status": "skipped", "reason": "demo content needs CLCV_DEV_CAMERAS=1 (development instances only)"}
    if any(p.number == DEMO_NUMBER for p in ctx.programs.list()):
        return {"status": "present", "program": DEMO_NUMBER}
    lib, eng = ctx.library, ctx.engine
    imgs = _render_collections(lib)
    load = lambda iid: {"main": lib.load(iid)}  # noqa: E731
    ok_teach = [load(i) for i in imgs["ok"][: len(TEACH_OK)]]
    ng_all = [load(i) for i in imgs["ng"]]
    blurred = [load(i) for i in imgs["other"]]

    def ng_for(pred) -> list[dict[str, np.ndarray]]:
        """NG images relevant to one check (an engineer picks these in Studio)."""
        return [load(i) for i in imgs["ng"] if pred(imgs["truth"][i])]
    program = demo_program(imgs["truth"][imgs["ok"][0]].pose)
    reports: dict[str, Any] = {}

    # 1-2. image gate and locator first: every other ROI hangs off the locator's pose
    # Image gate: every sharp image (good or defective part) must pass; blurred images are its NG class.
    out = eng.teach_tool(program, "image_quality", ok_teach + ng_all, blurred)
    program, reports["image_quality"] = _apply(program, out), out.report
    out = eng.teach_tool(program, "locator", ok_teach, None)
    program, reports["locator"] = _apply(program, out), out.report
    taught = _spec(program, "locator").limits.get("score")
    _taught_score = {"lo": taught.lo if taught else None}
    # Unseated part = NG: position / rotation window around the taught pose (+-15 mm, +-6 deg)
    loc = _spec(program, "locator")
    lim = dict(loc.limits)
    lim["score"] = Limits(lo=LOCATOR_MIN_SCORE)
    lim.update({"x_px": Limits(lo=639.5 - 60, hi=639.5 + 60, unit="px"), "y_px": Limits(lo=479.5 - 60, hi=479.5 + 60, unit="px"),
                "angle_deg": Limits(lo=-6.0, hi=6.0, unit="deg")})
    program = _with_spec(program, loc.model_copy(update={"limits": lim}))
    # The image gate judges sharpness; brightness may legitimately vary with paint colour, so keep it wide.
    q = _spec(program, "image_quality")
    qlim = dict(q.limits)
    qlim["mean"] = Limits(lo=8.0, hi=230.0)
    qlim.pop("dark_pct", None)               # the nest is dark by design
    qlim["saturated_pct"] = Limits(hi=5.0, unit="%")
    program = _with_spec(program, q.model_copy(update={"limits": qlim}))

    # 3. presence checks, label and surface
    relevant = {
        "clip_1": lambda t: t.defect == "missing_clip" and t.missing_clip == "clip_1",
        "clip_2": lambda t: t.defect == "missing_clip" and t.missing_clip == "clip_2",
        "hole_plug": lambda t: t.defect == "bare_hole",
        "label_code": lambda t: t.defect == "no_label",
        "surface": lambda t: t.defect == "scratch",
    }
    for tid, pred in relevant.items():
        out = eng.teach_tool(program, tid, ok_teach, ng_for(pred) or None)
        program, reports[tid] = _apply(program, out), out.report
    lab = _spec(program, "label_code")              # keep the part-number pattern, not one serial
    program = _with_spec(program, lab.model_copy(update={"params": {**lab.params, "expected_regex": LABEL_REGEX}}))

    # 4. colour catalogue: one reference part per paint, rendered at the reference pose. The panel position is
    #    known there, so the catalogue does not depend on the locator (which is taught on the dark-green part and
    #    rightly refuses white parts). The production check keeps its locator-relative ROI.
    base = _spec(program, "paint_colour")
    ref_pose = imgs["truth"][imgs["ok"][0]].pose
    k = synth.PX_PER_MM
    pcx = ref_pose.x / k + 4.0 * np.cos(ref_pose.theta)
    pcy = ref_pose.y / k + 4.0 * np.sin(ref_pose.theta)
    probe = base.model_copy(update={"fixture": None, "roi": ROISpec(shape="rect", cx=pcx, cy=pcy, w=22, h=22,
                                                                     angle_deg=float(np.degrees(ref_pose.theta)))})
    colours: list[Any] = []
    for colour in synth.COLOURS:
        spec = probe.model_copy(update={"params": {**probe.params, "expected": colour}})
        trial = _with_spec(program, spec).model_copy(update={"resources": {**program.resources, "colors": colours}})
        out = eng.teach_tool(trial, "paint_colour", [load(imgs["colours"][colour][0])], None)
        colours = list((out.resources or {}).get("colors") or colours)
        reports[f"paint_colour:{colour}"] = out.report
    program = _with_spec(program, base).model_copy(update={"resources": {**program.resources, "colors": colours}})
    program = program.model_copy(update={"revision_note": (
        "Taught by the demo seed. Locator score limit set to %.2f instead of the taught %.2f so a missing label is "
        "reported by the label check, not as 'part not found'; position and rotation limits guard against false "
        "matches." % (LOCATOR_MIN_SCORE, float(_taught_score.get("lo") or 0.0)))})

    program = program.model_copy(update={"resources": {**program.resources,
                                                       "regression": {"ok": imgs["ok"], "ng": imgs["ng"]}}})
    saved = ctx.programs.save_draft(program, ENGINEER)
    summary: dict[str, Any] = {"program": saved.number, "revision": saved.revision, "teach": _short(reports)}
    try:
        ver = ctx.programs.verify(saved.number, saved.revision, ENGINEER)
    except ServiceError as e:
        summary.update(status="verify-refused", error=e.to_dict())
        return summary
    summary["verify"] = _short_verify(ver)
    if not ver.get("ok", ver.get("passed")):
        summary["status"] = "verify-failed"
        return summary
    ctx.programs.approve(saved.number, saved.revision, QUALITY)
    ctx.programs.activate(saved.number, saved.revision, ENGINEER)
    ctx.audit.log("demo.seed", SEED_USER, {
        "program": saved.number, "revision": saved.revision,
        "note": ("DEMO content: program taught and verified on synthetic images; approved by the seed's demo-quality "
                 "user only so the demo runs end to end. Not a production approval.")})
    try:
        ctx.station.set_mode("simulation", SEED_USER)
    except ServiceError as e:
        summary["mode_error"] = e.to_dict()
    summary["status"] = "created"
    return summary


def _short(reports: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for k, r in reports.items():
        if isinstance(r, dict):
            out[k] = {kk: r[kk] for kk in ("warnings", "limits", "margin", "separation", "ok_values", "ng_values")
                      if kk in r}
            if not out[k]:
                out[k] = {kk: (v if len(str(v)) < 300 else str(v)[:300]) for kk, v in list(r.items())[:6]}
    return out


def _short_verify(ver: dict[str, Any]) -> dict[str, Any]:
    items = ver.get("images") or ver.get("items") or []
    bad = [i for i in items if not i.get("pass")]
    return {"ok": ver.get("ok", ver.get("passed")), "passed": len(items) - len(bad), "total": len(items),
            "failures": bad[:10], "warnings": ver.get("warnings")}
