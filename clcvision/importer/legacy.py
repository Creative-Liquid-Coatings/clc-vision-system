"""Import an export of the legacy CLC Vision app (tools/export_legacy.py output) - read-only, idempotent.

What is imported
* Images -> library collections "legacy-good", "legacy-bad", "legacy-unknown" and one collection per evidence
  folder ("legacy-clip-evidence", ...). The legacy verdict, note, recipe, part number and camera are kept in
  meta["legacy"]. Library labels stay EMPTY on purpose: the legacy GOOD/BAD sets differ by camera, focus and
  white balance as much as by the part (research lane 07 section 2), so they are not ground truth. An engineer
  labels images explicitly before they enter a regression set.
* The active legacy recipe -> one DRAFT program skeleton (number 101) that names the same checks
  (clip_1, clip_2, approved_color) with placeholder ROIs. Nothing is approved or activated: the legacy recipe
  itself was "approved_by: new-part-form" (an automatic approval), which the new workflow does not allow.
* An import report (JSON + Markdown) listing every legacy recipe and how it was handled.
"""
from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path
from typing import Any

from ..model.program import CameraRole, ChallengePartSpec, Limits, Program, Reason, ROISpec, ToolSpec

_CAPTURE_ID = re.compile(r"([0-9a-f]{32})", re.I)
VERDICT_COLLECTIONS = {"good": "legacy-good", "bad": "legacy-bad", "unknown": "legacy-unknown"}
LEGACY_PROGRAM_NUMBER = 101


def _load(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _capture_index(api: Path) -> dict[str, dict[str, Any]]:
    """capture_id -> merged legacy metadata from captures.json, programs.json and the reviews export."""
    idx: dict[str, dict[str, Any]] = {}

    def put(cid: str | None, **kw: Any) -> None:
        if not cid:
            return
        entry = idx.setdefault(cid, {})
        for k, v in kw.items():
            if v not in (None, "", [], {}) and k not in entry:
                entry[k] = v

    caps = _load(api / "captures.json") or []
    for c in caps if isinstance(caps, list) else []:
        review = c.get("review") or {}
        put(c.get("capture_id"), verdict=c.get("classification"), captured_at=c.get("captured_at_utc"),
            recipe=c.get("recipe_key"), part_number=c.get("part_number"), camera=c.get("camera"),
            station=c.get("station_id"), defect_category=review.get("defect_category"), note=review.get("note"))
    progs = _load(api / "programs.json") or {}
    for c in progs.get("captures", []) if isinstance(progs, dict) else []:
        put(c.get("capture_id"), verdict=c.get("classification"), captured_at=c.get("captured_at_utc"),
            recipe=c.get("recipe_key"), part_number=c.get("part_number"))
    reviews = _load(api / "reviews_default.json") or {}
    refs = (reviews.get("references") or {}) if isinstance(reviews, dict) else {}
    for role in ("known_good", "known_bad"):
        for r in refs.get(role, []) or []:
            put(r.get("capture_id"), reference_role=role, verdict=r.get("verdict"), note=r.get("note"),
                defect_category=r.get("defect_category"), recipe=r.get("recipe_key"), part_number=r.get("part_number"))
    for r in (reviews.get("recent_reviews") or []) if isinstance(reviews, dict) else []:
        put(r.get("capture_id"), verdict=r.get("verdict"), note=r.get("note"), defect_category=r.get("defect_category"),
            recipe=r.get("recipe_key"), part_number=r.get("part_number"))
    return idx


def _camera_from_name(name: str) -> str:
    n = name.lower()
    if "hd-camera" in n:
        return "HD Camera (USB PTZ, ValueHD)"
    if "integrated-ir" in n:
        return "Integrated IR webcam"
    return ""


def import_images(export_dir: Path, library: Any) -> dict[str, Any]:
    images = export_dir / "images"
    api = export_dir / "api"
    meta_idx = _capture_index(api)
    report: dict[str, Any] = {"collections": {}, "matched_metadata": 0}
    if not images.exists():
        return report
    for src in sorted(p for p in images.iterdir() if p.is_dir()):
        if src.name in VERDICT_COLLECTIONS:
            coll, verdict = VERDICT_COLLECTIONS[src.name], src.name
            label = {"good": "Legacy captures - old system said GOOD", "bad": "Legacy captures - old system said BAD",
                     "unknown": "Legacy captures - unclassified"}[verdict]
            desc = ("Imported read-only from the legacy app. Verdicts are the old system's, not ground truth: "
                    "label images OK/NG yourself before using them for teaching or regression.")
        else:
            verdict = None
            coll = "legacy-" + src.name.strip("_").replace("_", "-")
            label = "Legacy " + src.name.strip("_").replace("_", " ")
            desc = "Close-up evidence crops saved by the legacy app (read-only import)."
        dest = library.ensure_collection(coll, label, "legacy", desc)
        metas: dict[str, dict[str, Any]] = {}
        copied = skipped = 0
        for f in sorted(src.rglob("*")):
            if not f.is_file() or f.suffix.lower() not in {".png", ".jpg", ".jpeg", ".bmp"}:
                continue
            name = f.name if f.parent == src else f"{f.parent.name}_{f.name}"
            target = dest / name
            if target.exists() and target.stat().st_size == f.stat().st_size:
                skipped += 1
            else:
                shutil.copy2(f, target)
                copied += 1
            m = _CAPTURE_ID.search(f.stem)
            legacy = {"verdict": verdict, "file": str(f.relative_to(export_dir)), "camera": _camera_from_name(f.name)}
            if m and m.group(1).lower() in meta_idx:
                legacy.update(meta_idx[m.group(1).lower()])
                legacy["capture_id"] = m.group(1).lower()
                report["matched_metadata"] += 1
            elif m:
                legacy["capture_id"] = m.group(1).lower()
            metas[name] = {"source": "legacy-import", "legacy": legacy}
        library.write_meta(coll, metas)
        report["collections"][coll] = {"copied": copied, "already_present": skipped, "total": copied + skipped}
    return report


def legacy_program(recipe: dict[str, Any]) -> Program:
    """Draft skeleton for the active legacy recipe. ROIs are placeholders in image px (no calibration)."""
    checks = recipe.get("required_visual_checks") or []
    pn = recipe.get("linked_part_number") or ""
    w = int(recipe.get("live_resolution_width") or 1920)
    h = int(recipe.get("live_resolution_height") or 1080)
    tools: list[ToolSpec] = [
        ToolSpec(id="image_quality", type="quality.image", name="Image quality gate", fixture=None,
                 roi=ROISpec(shape="rect", cx=w / 2, cy=h / 2, w=w * 0.9, h=h * 0.9),
                 reasons=[Reason(code=1, text="Image too dark, bright or blurred - part not evaluated",
                                 action="Check lighting and focus; re-teach Image quality after fixing the station.")]),
        ToolSpec(id="locator", type="locate.pattern", name="Part locator", fixture=None,
                 roi=ROISpec(shape="rect", cx=w / 2, cy=h / 2, w=w * 0.45, h=h * 0.55),
                 params={"angle_range_deg": 15},
                 limits={"score": Limits(lo=0.6)},
                 reasons=[Reason(code=1, text="Part not found or wrong part",
                                 action="Check the part is seated in the nest; if correct, re-teach the locator.")]),
    ]
    if "clip_1" in checks or "clip_2" in checks:
        for i, (dx, dy) in enumerate(((-0.06, 0.18), (0.06, 0.18)), start=1):
            cid = f"clip_{i}"
            if cid not in checks:
                continue
            tools.append(ToolSpec(
                id=cid, type="presence.area", name=f"Clip {i} present (silver U-retainer)", fixture="locator",
                roi=ROISpec(shape="rect", cx=dx * w, cy=dy * h, w=0.03 * w, h=0.05 * h),
                params={"mode": "bright", "threshold": 170}, limits={"area_pct": Limits(lo=20.0, unit="%")},
                reasons=[Reason(code=1, text=f"Clip {i} missing", action="Install the clip and re-inspect; quarantine the part if the clip cannot be installed.")],
                cp_char=f"CLIP-{i}"))
    if "approved_color" in checks:
        tools.append(ToolSpec(
            id="approved_color", type="color.id", name="Paint colour = Forest Green", fixture="locator",
            roi=ROISpec(shape="rect", cx=0.0, cy=-0.05 * h, w=0.05 * w, h=0.05 * h),
            params={"expected": "forest_green", "max_de": 6.0, "min_margin": 1.0},
            reasons=[Reason(code=1, text="Wrong or unknown paint colour", action="Segregate the part; check the paint batch / colour change.")],
            cp_char="COLOUR"))
    notes = ("Imported from legacy recipe '%s' (legacy program %s, %s). Legacy approval was automatic "
             "('approved_by: %s') and is NOT carried over. ROIs are placeholders: open Program Studio, pick a "
             "legacy image, place each ROI, Teach, add OK/NG regression images, Verify, then ask Quality to approve. "
             "Legacy notes: %s" % (recipe.get("name"), recipe.get("program_number"), recipe.get("lifecycle_status"),
                                   recipe.get("approved_by"), (recipe.get("part_configs") or [{}])[0].get("notes", "")))
    return Program(
        number=LEGACY_PROGRAM_NUMBER, revision=1, name=f"{recipe.get('name')} (imported)", part_numbers=[pn] if pn else [],
        cameras=[CameraRole(role="main", imaging_class="legacy-webcam-%dx%d" % (w, h))],
        tools=tools, max_cycle_ms=3000,
        challenge_parts=[ChallengePartSpec(id="RR-101-CLIP", description="Red rabbit: part with clip 1 removed",
                                           expected_total=2, expected_checks={"clip_1": 2})] if "clip_1" in checks else [],
        resources={"regression": {"ok": [], "ng": []}, "legacy_recipe_key": recipe.get("recipe_key")},
        author="legacy-import", notes=notes)


def import_recipes(export_dir: Path) -> tuple[list[Program], list[dict[str, Any]]]:
    rec = _load(export_dir / "api" / "recipes.json") or {}
    versions = rec.get("versions") or []
    active_name = rec.get("active_recipe_name")
    rows, programs = [], []
    for v in versions:
        name = v.get("name", "")
        if name == active_name:
            action = f"imported as draft program {LEGACY_PROGRAM_NUMBER}"
            programs.append(legacy_program(v))
        elif name.startswith("AUTO-"):
            action = "not imported (auto-discovered visual-identity recipe, no part number)"
        else:
            action = "not imported (superseded by the active recipe for the same drawing)"
        rows.append({"name": name, "part_number": v.get("linked_part_number"), "version": v.get("version"),
                     "checks": v.get("required_visual_checks"), "approved_by": v.get("approved_by"),
                     "status": v.get("lifecycle_status"), "action": action})
    return programs, rows


def import_legacy(export_dir: Path, library: Any, programs_service: Any = None, audit: Any = None,
                  user: str = "legacy-import") -> dict[str, Any]:
    export_dir = Path(export_dir)
    report: dict[str, Any] = {"export_dir": str(export_dir), "imported_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    report["images"] = import_images(export_dir, library)
    progs, rows = import_recipes(export_dir)
    report["recipes"] = rows
    saved = []
    if programs_service is not None:
        existing = {p.number for p in programs_service.list()}
        for p in progs:
            if p.number in existing:
                saved.append({"number": p.number, "action": "already present - left unchanged"})
                continue
            q = programs_service.save_draft(p, user)
            saved.append({"number": q.number, "revision": q.revision, "action": "saved as draft"})
    report["programs"] = saved
    out = export_dir / "import-report.json"
    out.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    if audit is not None:
        audit.log("legacy.import", user, {"images": report["images"].get("collections", {}), "programs": saved})
    return report
