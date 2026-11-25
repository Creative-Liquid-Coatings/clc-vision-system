"""Draft program from an auto-detect scan, proven and taught on the scanned (good) frames.

build_program(): quality.image gate (image frame, the scan region) + proposed locator + selected checks (fixtured
to the locator), readable names, gating flags and reason texts with corrective actions, then prove():

1. teach what cannot run untaught (locate.pattern template, compare.template reference) - the locator first,
2. execute on every good frame: each check must be OK (no ERROR, no NG); a failing check falls back to its
   alternative (vent count -> presence, circle -> presence) or is dropped - all recorded in the report,
3. teach="all": engine.teach_tool on the good frames for every new tool (limits from the OK spread),
4. execute again on all good frames (also those not used for teaching); a tool failing now is re-taught on all
   frames once, then falls back / is dropped. The returned program judges every good frame OK.
apply_to_program() does the same for tools added to an existing (Studio) draft.

teach_tool runs the fixture chain (the locator) per image, so tools are taught in a small thread pool (OpenCV
releases the GIL); outcomes are merged one by one (dict resources by key, colour catalogue by name).
"""
from __future__ import annotations

import re
import math
import os
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import numpy as np

from ..engine import TeachError, execute, teach_tool
from ..engine.contract import TeachOutcome
from ..engine.executor import plan, role_scales
from ..model.geometry import Pose2D
from ..model.program import CameraRole, Limits, Program, Reason, ROISpec, ToolSpec
from ..model.status import ToolStatus
from ..tools.options import with_new_program_options
from .propose import propose
from .types import ScanResult

NEEDS_TEACH = {"locate.pattern", "compare.template", "surface.variation"}
KIND_ORDER = {"locator": 0, "code": 1, "label": 2, "bright_blob": 3, "slot_group": 4, "dark_blob": 5, "circle": 6,
              "colour": 7, "edge_pair": 8, "edge": 9}
MAX_VERIFY = 16
_WORKERS = max(1, min(4, (os.cpu_count() or 2)))


def quality_gate(region_box: tuple[int, int, int, int], s: float, tid: str = "image_quality") -> ToolSpec:
    x0, y0, x1, y1 = region_box
    roi = ROISpec(shape="rect", cx=round((x0 + x1) / 2.0 / s, 3), cy=round((y0 + y1) / 2.0 / s, 3),
                  w=round((x1 - x0) / s, 3), h=round((y1 - y0) / s, 3))
    act = "Check lighting, exposure and lens (cap, dirt, focus); then re-inspect."
    return ToolSpec(id=tid, type="quality.image", name="Image quality", fixture=None, roi=roi,
                    limits={"mean": Limits(lo=5.0, hi=250.0), "saturated_pct": Limits(hi=50.0, unit="%"),
                            "dark_pct": Limits(hi=60.0, unit="%")},
                    reasons=[Reason(code=1, text="Image too dark or too bright", action=act),
                             Reason(code=2, text="Image over-exposed (glare)", action=act),
                             Reason(code=3, text="Image under-exposed", action=act),
                             Reason(code=4, text="Image out of focus",
                                    action="Clean / refocus the lens; check the part sits at the right distance.")])


def _taught(program: Program, t: ToolSpec) -> bool:
    res = program.resources or {}
    if t.type == "locate.pattern":
        return t.id in (res.get("templates") or {})
    if t.type == "compare.template":
        return t.id in (res.get("references") or {})
    return True


def merge_resources(base: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """Merge teach outcomes taught from the same base: dicts per key, named lists (colour catalogue) by name."""
    out = dict(base or {})
    for key, val in (new or {}).items():
        old = out.get(key)
        if isinstance(old, dict) and isinstance(val, dict):
            out[key] = {**old, **val}
        elif isinstance(old, list) and isinstance(val, list) and all(isinstance(v, dict) and "name" in v
                                                                    for v in old + val):
            merged = {v["name"]: v for v in old}
            merged.update({v["name"]: v for v in val})
            out[key] = list(merged.values())
        else:
            out[key] = val
    return out


def _run(program: Program, imgs: list[dict[str, np.ndarray]], poses: list | None = None) -> dict[str, dict[str, Any]]:
    """Execute on every image; per-tool OK counts. poses (optional list) receives each run's poses."""
    def one(img):
        return execute(program, img)

    if len(imgs) > 1 and _WORKERS > 1:
        with ThreadPoolExecutor(max_workers=2) as pool:          # OpenCV threads internally already
            runs = list(pool.map(one, imgs))
    else:
        runs = [one(i) for i in imgs]
    if poses is not None:
        poses[:] = [dict(ex.poses) for ex in runs]
    out: dict[str, dict[str, Any]] = {}
    for ex in runs:
        for r in ex.tools:
            d = out.setdefault(r.tool_id, {"ok": 0, "n": 0, "statuses": [], "time_ms": 0.0, "message": ""})
            d["n"] += 1
            d["ok"] += int(r.status == ToolStatus.OK)
            d["statuses"].append(r.status.name)
            d["time_ms"] += r.time_ms / len(imgs)
            if r.status != ToolStatus.OK and r.message:
                d["message"] = r.message
            d["values"] = {k: (round(v, 4) if isinstance(v, float) else v) for k, v in (r.values or {}).items()
                           if isinstance(v, (int, float, str)) or v is None}
    return out


def static_pose(poses: list[dict], fixture: str, tol_px: float = 0.75, tol_deg: float = 0.15):
    """Median pose of a fixture over the frames when it did not move (a static multi-frame scan), else None."""
    ps = [p.get(fixture) for p in poses]
    if not ps or any(p is None for p in ps):
        return None
    xs, ys, ts = (np.array([getattr(p, k) for p in ps], float) for k in ("x", "y", "theta"))
    if max(np.ptp(xs), np.ptp(ys)) > 2 * tol_px or np.degrees(np.ptp(ts)) > 2 * tol_deg:
        return None
    return Pose2D(float(np.median(xs)), float(np.median(ys)), float(np.median(ts)), float(ps[0].scale))


def to_image_frame(roi: ROISpec, pose: Pose2D, s: float) -> ROISpec:
    """ROI in a fixture frame -> the same pixels as an image-frame ROI (mm = px / s)."""
    c, sn, k = math.cos(pose.theta), math.sin(pose.theta), pose.scale

    def fwd(x: float, y: float) -> tuple[float, float]:
        return (k * (c * x - sn * y) + pose.x) / s, (k * (sn * x + c * y) + pose.y) / s

    f = k / s
    if roi.shape == "polygon":
        return ROISpec(shape="polygon", points=[fwd(x, y) for x, y in roi.points])
    cx, cy = fwd(roi.cx, roi.cy)
    if roi.shape == "circle":
        return ROISpec(shape="circle", cx=cx, cy=cy, r=roi.r * f)
    return ROISpec(shape="rect", cx=cx, cy=cy, w=roi.w * f, h=roi.h * f,
                   angle_deg=roi.angle_deg + math.degrees(pose.theta))


def _teach_many(program: Program, tids: list[str], imgs: list[dict[str, np.ndarray]],
                report: dict[str, Any], static: dict[str, Pose2D] | None = None) -> Program:
    """engine.teach_tool for several tools of the same program, outcomes merged in order. A tool fixtured to a
    locator that did not move over the frames (static) is taught on a one-tool copy of the program with the ROI
    placed by that pose: same pixels, same teach rules, without re-running the locator per tool and frame."""
    static = static or {}
    s = _scale(program, next(iter(imgs[0])) if imgs else "main")

    def one(tid: str):
        try:
            t = program.tool(tid)
            pose = static.get(t.fixture) if t is not None and t.fixture else None
            if pose is None:
                return tid, teach_tool(program, tid, imgs), None
            temp = program.model_copy(deep=True)
            tt = temp.tool(tid)
            tt.roi, tt.fixture = to_image_frame(t.roi, pose, s), None
            temp.tools = [tt]
            out = teach_tool(temp, tid, imgs)
            spec = out.spec.model_copy(deep=True)
            spec.roi, spec.fixture = t.roi.model_copy(deep=True), t.fixture
            return tid, TeachOutcome(spec=spec, resources=out.resources, report=out.report), None
        except TeachError as exc:
            return tid, None, str(exc)
        except Exception as exc:      # noqa: BLE001 - a tool that cannot be taught is dropped, not fatal
            return tid, None, f"{type(exc).__name__}: {exc}"

    if not tids:
        return program
    if len(tids) > 1 and _WORKERS > 1:
        with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
            results = list(pool.map(one, tids))
    else:
        results = [one(t) for t in tids]
    prog = program.model_copy(deep=True)
    for tid, outcome, err in results:
        entry = report["tools"].setdefault(tid, {})
        if outcome is None:
            entry["teach_error"] = err
            continue
        prog.tools = [outcome.spec if t.id == tid else t for t in prog.tools]
        prog.resources = merge_resources(prog.resources or {}, outcome.resources or {})
        entry["taught"] = True
        warn = (outcome.report or {}).get("warnings")
        if warn:
            entry["teach_warnings"] = [str(w) for w in list(warn)[:5]]
    return prog


def _unfixture(program: Program, fixture: str, origin: tuple[float, float], s: float) -> Program:
    """Re-express tools fixtured to a dropped locator in the image frame (theta 0 frame -> shift only)."""
    prog = program.model_copy(deep=True)
    dx, dy = origin[0] / s, origin[1] / s
    for t in prog.tools:
        if t.fixture != fixture:
            continue
        t.fixture = None
        r = t.roi
        if r.shape == "polygon":
            r.points = [(round(x + dx, 3), round(y + dy, 3)) for x, y in r.points]
        else:
            r.cx, r.cy = round(r.cx + dx, 3), round(r.cy + dy, 3)
    return prog


def _scale(program: Program, role: str) -> float:
    return float(role_scales(program, None).get(role, 1.0))


def _failing(runs: dict, mine) -> list[str]:
    return [tid for tid, v in runs.items() if mine(tid) and v["ok"] < v["n"]]


def _why(v: dict) -> str:
    st = ", ".join(sorted(set(v["statuses"])))
    return f"{v['ok']}/{v['n']} OK ({st}{': ' + v['message'] if v.get('message') else ''})"


def _replace_or_drop(program: Program, bad: list[str], runs: dict, alternatives: dict, report: dict) -> Program:
    prog = program.model_copy(deep=True)
    for tid in bad:
        t = prog.tool(tid)
        if t is None:
            continue
        alt = alternatives.pop(tid, None)
        if alt:
            prog.tools = [ToolSpec.model_validate(alt) if x.id == tid else x for x in prog.tools]
            report["replaced"].append({"id": tid, "why": _why(runs[tid]), "by": alt["type"]})
            continue
        if t.type.startswith("locate."):
            report.setdefault("warnings", []).append(f"locator {tid}: {_why(runs[tid])}")
            continue                                               # never drop a locator silently
        prog.tools = [x for x in prog.tools if x.id != tid]
        report["dropped"].append({"id": tid, "name": t.name, "why": _why(runs[tid])})
    return prog


def prove(program: Program, frames: list[np.ndarray], *, role: str = "main", teach: str | bool = "all",
          max_frames: int = 5, alternatives: dict[str, dict] | None = None,
          locator_origin: tuple[float, float] | None = None, only: set[str] | None = None) -> tuple[Program, dict]:
    """Teach + verify on good frames (module doc). teach: "all" | "required" (only what cannot run untaught) |
    "none". only: tool ids this call may change (others, e.g. a Studio draft's own tools, are left alone)."""
    t0 = time.perf_counter()
    mode = "all" if teach is True else "none" if teach is False else str(teach)
    verify_imgs = [{role: f} for f in frames[:MAX_VERIFY]]
    teach_imgs = verify_imgs[:max(1, max_frames)]
    report: dict[str, Any] = {"frames": len(verify_imgs), "teach_frames": len(teach_imgs), "teach": mode,
                              "tools": {}, "dropped": [], "replaced": []}
    alternatives = dict(alternatives or {})
    mine = (lambda tid: True) if only is None else (lambda tid: tid in only)
    s = _scale(program, role)
    if mode != "none":                                              # 1. what cannot run untaught
        for t in list(program.tools):
            if mine(t.id) and t.type in NEEDS_TEACH and not _taught(program, t):
                program = _teach_many(program, [t.id], teach_imgs, report)
                if not _taught(program, program.tool(t.id)) and t.type.startswith("locate."):
                    report["dropped"].append({"id": t.id, "name": t.name, "why": "locator could not be taught: " +
                                              str(report["tools"].get(t.id, {}).get("teach_error", ""))})
                    program = _unfixture(program, t.id, locator_origin or (0.0, 0.0), s)
                    program.tools = [x for x in program.tools if x.id != t.id]
    poses: list[dict] = []
    runs = _run(program, teach_imgs, poses)                         # 2. every check OK as proposed?
    static = {t.id: p for t in program.tools if t.type.startswith("locate.")
              for p in [static_pose(poses, t.id)] if p is not None}
    report["static_fixtures"] = sorted(static)
    report["pre_teach"] = {k: {"ok": v["ok"], "n": v["n"]} for k, v in runs.items() if mine(k)}
    bad = _failing(runs, mine)
    if bad:
        program = _replace_or_drop(program, bad, runs, alternatives, report)
        runs = _run(program, teach_imgs)
        program = _replace_or_drop(program, _failing(runs, mine), runs, alternatives, report)
    if mode != "all":
        runs = _run(program, verify_imgs)
        program = _replace_or_drop(program, _failing(runs, mine), runs, alternatives, report)
        if report["dropped"] or report["replaced"]:
            runs = _run(program, verify_imgs)
    if mode == "all":                                               # 3. teach on the good frames
        tids = [t.id for t in program.tools if mine(t.id) and not t.type.startswith("locate.")]
        program = _teach_hardened(program, tids, teach_imgs, report, static)
        runs = _run(program, verify_imgs)                           # 4. verify on all good frames
        bad = _failing(runs, mine)
        if bad and len(verify_imgs) > len(teach_imgs):
            program = _teach_hardened(program, bad, verify_imgs, report, static)
            for tid in bad:
                report["tools"].setdefault(tid, {})["retaught_on_all_frames"] = True
            runs = _run(program, verify_imgs)
            bad = _failing(runs, mine)
        if bad:
            program = _replace_or_drop(program, bad, runs, alternatives, report)
            replaced = [r["id"] for r in report["replaced"] if r["id"] in bad]
            if replaced:
                program = _teach_hardened(program, replaced, verify_imgs, report, static)
            runs = _run(program, verify_imgs)
            program = _replace_or_drop(program, _failing(runs, mine), runs, {}, report)
            runs = _run(program, verify_imgs)
    if mode == "all":
        program = _relax_quality(program, runs, mine)
    for tid, v in runs.items():
        e = report["tools"].setdefault(tid, {})
        e.update({"ok": v["ok"], "n": v["n"], "statuses": sorted(set(v["statuses"])), "time_ms": round(v["time_ms"], 2),
                  "values": v.get("values", {})})
    report["tools"] = {k: v for k, v in report["tools"].items() if program.tool(k) is not None or k in
                       {d["id"] for d in report["dropped"]}}
    report["all_ok"] = all(v["ok"] == v["n"] for k, v in runs.items() if mine(k))
    report["cycle_ms"] = round(sum(v["time_ms"] for v in runs.values()), 1)
    report["prove_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    return program, report


PRESENCE_LO_RATIO = 0.6
"""Presence checks taught on good pictures only keep at least 60 % of their taught area (see _harden_presence)."""


def _teach_hardened(program: Program, tids: list[str], imgs: list[dict[str, np.ndarray]], report: dict,
                    static: dict | None = None) -> Program:
    return _harden_presence(_teach_many(program, tids, imgs, report, static), tids)


def _harden_presence(program: Program, tids) -> Program:
    """Presence checks taught on good pictures only become one-sided with a wide floor.

    A missing clip or a blocked hole removes most of the counted area; lighting and exposure drift move it by a few
    per cent. Two-sided limits taught from a handful of near-identical frames rejected good parts on the station
    when the picture got 1.5 % brighter (2026-11-19: 5 false rejects in a row, clips 'too big', holes 'too small').
    So: area_pct lo = min(taught lo, PRESENCE_LO_RATIO x taught centre), no upper limit. Real NG pictures taught in
    Studio (class separation) can tighten it again."""
    want = set(tids)
    prog = program.model_copy(deep=True)
    for t in prog.tools:
        if t.id not in want or t.type != "presence.area":
            continue
        lim = t.limits.get("area_pct")
        if lim is None or lim.lo is None:
            continue
        centre = (lim.lo + lim.hi) / 2.0 if lim.hi is not None else lim.lo
        # a vent / grille checked by area ("vent_2_slots_8"): one blocked slot of N removes only 1/N of the area,
        # so its floor is half a slot below the taught centre - a wide floor would let a blocked slot escape
        m = re.search(r"_slots_(\d+)$", t.id)
        ratio = (1.0 - 0.5 / max(1, int(m.group(1)))) if m else PRESENCE_LO_RATIO
        t.limits = {**t.limits, "area_pct": Limits(lo=round(min(lim.lo, ratio * centre), 3), hi=None, unit=lim.unit)}
    return prog


def _relax_quality(program: Program, runs: dict, mine) -> Program:
    """A taught quality gate watches the camera (lights, lens cap, focus), not the part: the focus measure falls
    when a label is missing, so keep only gross changes outside the limits (fail-closed ERROR otherwise)."""
    prog = program.model_copy(deep=True)
    for t in prog.tools:
        if t.type == "locate.pattern" and mine(t.id) and t.limits.get("score") is not None:
            # the locator must still find a part with a missing clip / label so the specific check names the
            # defect (a missing label costs a whole-part template ~0.3 NCC); the scan measured the template unique
            # (self-NCC), so the catalogue default 0.6 keeps look-alikes out
            old = t.limits["score"]
            if old.lo is not None:
                t.limits = {**t.limits, "score": Limits(lo=round(max(0.5, min(old.lo, 0.6)), 3), hi=old.hi)}
            continue
        if t.type != "quality.image" or not mine(t.id) or t.id not in runs:
            continue
        v = runs[t.id].get("values", {})
        lim = dict(t.limits)
        if isinstance(v.get("focus"), (int, float)):
            lo = 0.35 * float(v["focus"])
            old = lim.get("focus")
            lim["focus"] = Limits(lo=round(min(lo, old.lo) if old and old.lo is not None else lo, 3))
        if isinstance(v.get("mean"), (int, float)):
            m = float(v["mean"])
            old = lim.get("mean")
            lo, hi = (old.lo, old.hi) if old else (None, None)
            lim["mean"] = Limits(lo=round(max(5.0, min(lo if lo is not None else m, m - 25.0)), 3),
                                 hi=round(min(250.0, max(hi if hi is not None else m, m + 25.0)), 3))
        for key, extra in (("saturated_pct", 5.0), ("dark_pct", 10.0)):
            if isinstance(v.get(key), (int, float)):
                old = lim.get(key)
                hi = float(v[key]) + extra
                lim[key] = Limits(hi=round(max(hi, old.hi if old and old.hi is not None else hi), 3), unit="%")
        t.limits = lim
    return prog


def choose(proposals: list[dict], selected: list[str] | None) -> list[dict]:
    """Selected proposals (default: the scan's own selection); the locator joins when a check needs it."""
    if selected is None:
        chosen = [p for p in proposals if p.get("select")]
    else:
        want = set(selected)
        chosen = [p for p in proposals if p["candidate_id"] in want]
    fixtures = {p["tool"].get("fixture") for p in chosen}
    loc = next((p for p in proposals if p["kind"] == "locator"), None)
    if loc is not None and loc["tool"]["id"] in fixtures and loc not in chosen:
        chosen.insert(0, loc)
    return sorted(chosen, key=lambda p: KIND_ORDER.get(p["kind"], 50))


def _origin(chosen: list[dict]) -> tuple[float, float] | None:
    loc = next((p for p in chosen if p["kind"] == "locator"), None)
    return (loc["roi_px"]["cx"], loc["roi_px"]["cy"]) if loc else None


def build_program(scan: ScanResult, frames: list[np.ndarray], *, number: int, name: str,
                  part_numbers: list[str] | tuple[str, ...] = (), selected: list[str] | None = None,
                  role: str = "main", px_per_mm: float | None = None, teach: str | bool = "all", max_frames: int = 5,
                  author: str = "", proposals: list[dict] | None = None) -> tuple[Program, dict]:
    """Complete draft Program (quality gate + locator + selected checks), proven / taught on frames."""
    s = float(px_per_mm) if px_per_mm else 1.0
    props = proposals if proposals is not None else propose(scan, px_per_mm=s)
    chosen = choose(props, selected)
    tools = [quality_gate(scan.region.box, s)]
    resources: dict[str, Any] = {}
    alts: dict[str, dict] = {}
    for p in chosen:
        spec = ToolSpec.model_validate(p["tool"])
        spec.camera_role = role
        tools.append(spec)
        resources = merge_resources(resources, p.get("resources") or {})
        if p.get("alt"):
            alts[spec.id] = {**p["alt"], "camera_role": role}
    cam = CameraRole(role=role, nominal_mm_per_px=None if abs(s - 1.0) < 1e-9 else round(1.0 / s, 6))
    program = Program(number=int(number), name=name, part_numbers=list(part_numbers), cameras=[cam], tools=tools,
                      resources=with_new_program_options(resources), author=author,
                      notes=f"Auto-detect draft: {len(chosen)} proposal(s) from a {scan.frames}-frame scan.")
    program, report = prove(program, frames or [scan.base], role=role, teach=teach, max_frames=max_frames,
                            alternatives=alts, locator_origin=_origin(chosen))
    _, errors = plan(program)
    report["config_errors"] = {program.tools[i].id: e for i, e in errors.items()}
    return program, report


def apply_to_program(program: Program, scan: ScanResult, frames: list[np.ndarray], selected: list[str] | None, *,
                     role: str = "main", teach: str | bool = "required", max_frames: int = 5) -> tuple[Program, dict]:
    """Add the selected proposals to an existing draft: ids made unique, the program's own locator reused when it
    finds the part on the scanned image (else the proposed locator joins), then prove / teach the new tools."""
    s = _scale(program, role)
    frame, fixture = None, None
    locators = [t for t in program.tools if t.type.startswith("locate.") and t.enabled and t.camera_role == role]
    if locators and frames:
        ex = execute(program, {role: frames[0]})
        for t in locators:
            pose = ex.poses.get(t.id)
            res = next((r for r in ex.tools if r.tool_id == t.id), None)
            if pose is not None and res is not None and res.status == ToolStatus.OK:
                frame, fixture = pose, t.id
                break
    props = propose(scan, px_per_mm=s, frame=frame, fixture_id=fixture, include_locator=fixture is None)
    chosen = choose(props, selected)
    existing = {t.id for t in program.tools}
    prog = program.model_copy(deep=True)
    rename: dict[str, str] = {}
    added: list[ToolSpec] = []
    alts: dict[str, dict] = {}
    resources = dict(prog.resources or {})
    for p in chosen:
        spec = ToolSpec.model_validate(p["tool"])
        spec.camera_role = role
        base, k, new = spec.id, 2, spec.id
        while new in existing:
            new = f"{base}_{k}"
            k += 1
        rename[spec.id] = new
        spec.id = new
        existing.add(new)
        added.append(spec)
        if p.get("alt"):
            alts[new] = {**p["alt"], "id": new, "camera_role": role}
        resources = merge_resources(resources, p.get("resources") or {})
    for spec in added:
        if spec.fixture in rename:
            spec.fixture = rename[spec.fixture]
    for a in alts.values():
        if a.get("fixture") in rename:
            a["fixture"] = rename[a["fixture"]]
    prog.tools = list(prog.tools) + added
    prog.resources = resources
    new_ids = {t.id for t in added}
    prog, report = prove(prog, frames or [scan.base], role=role, teach=teach, max_frames=max_frames,
                         alternatives=alts, locator_origin=_origin(chosen), only=new_ids)
    report["added"] = [t.id for t in prog.tools if t.id in new_ids]
    report["fixture"] = fixture or (rename.get("locator") if _origin(chosen) else None)
    return prog, report
