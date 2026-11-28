"""Part map (Inspect workspace, 2026-11-25): everything found on a drawn area of a part, in one JSON document.

    from clcvision.inspect.partmap import analyze
    pm = analyze(image, region=[[x, y], ...], px_per_mm=None, options={"sensitivity": 0.5})
    pm["summary"]["text"]   # "Black part, 2 clips, 1 white label with a Data Matrix (26241A63...), 3 holes"

Schema ("partmap.json", INSPECT-BRIEF): {version 1, capture, region, px_per_mm, outline, features [{id F001, type,
subtype, polygon, center, size_px, size_mm, angle, content, confidence, details}], summary, identify, timings_ms}.

Pipeline (each detector timed; the stages run their detectors in parallel threads - OpenCV, zxing-cpp and the
Tesseract process all release the GIL):
  prepare   8-bit copies, region mask, a work copy at most 1000 px long
  stage 1   outline (GrabCut silhouette + tabs), codes (all symbologies), labels
  stage 2   text (labels' print, read when an OCR engine is present), holes and slots, clips and fasteners
            (repeated structures by self-similarity), colour regions (paint names), straight edges, surface defects
            (lane DEFECT's find_defects, when present) inside the outline minus labels and codes
Options: kinds (subset of KINDS), sensitivity 0..1 (0.5), read_text (true), paints (catalogue entries), defect_kinds.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import cv2
import numpy as np

from ..scan.types import parse_region
from ..tools.color import colour_family
from .detect import blobs, clips, codes, colors, defects, labels, outline
from .detect.base import Scene, prepare, to_bgr8

VERSION = 1
KINDS = ("codes", "labels", "text", "outline", "holes", "clips", "colors", "edges", "defects")
TYPE_ORDER = ("code", "label", "text", "clip", "tab", "fastener", "hole", "slot", "edge", "color", "scratch", "spot",
              "dent", "stain", "mark", "other")
KIND_TYPES = {"codes": {"code"}, "labels": {"label"}, "text": {"text"}, "outline": {"tab"},
              "holes": {"hole", "slot", "mark"}, "clips": {"clip", "fastener", "mark"}, "colors": {"color"},
              "edges": {"edge"}, "defects": {"scratch", "spot", "dent", "stain", "other"}}
TYPE_COLOURS = {                       # BGR, overlay artifact only (the UI draws with the theme's colours)
    "code": (40, 140, 255), "label": (245, 245, 245), "text": (200, 200, 120), "clip": (60, 220, 60),
    "tab": (200, 160, 40), "fastener": (40, 230, 230), "hole": (255, 120, 200), "slot": (255, 80, 160),
    "edge": (90, 200, 255), "color": (200, 120, 255), "scratch": (40, 40, 255), "spot": (40, 40, 255),
    "dent": (40, 40, 255), "stain": (40, 40, 255), "mark": (150, 150, 150), "other": (150, 150, 150)}
WORDS = {"code": ("code", "codes"), "label": ("label", "labels"), "text": ("text line", "text lines"),
         "clip": ("clip", "clips"), "tab": ("tab", "tabs"), "fastener": ("fastener", "fasteners"),
         "hole": ("hole", "holes"), "slot": ("slot", "slots"), "edge": ("straight edge", "straight edges"),
         "scratch": ("scratch", "scratches"), "spot": ("spot", "spots"), "dent": ("dent", "dents"),
         "stain": ("stain", "stains")}
CONFIDENT = 0.5


class PartMapError(ValueError):
    """Bad picture or region."""


def _timed(name: str, fn: Callable[[], Any], timings: dict[str, float], errors: list[str]) -> Any:
    t = time.perf_counter()
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 - one detector failing must not lose the rest of the map
        errors.append(f"{name}: {type(exc).__name__}: {exc}"[:300])
        return None
    finally:
        timings[name] = round((time.perf_counter() - t) * 1000.0, 1)


def _region_polygon(region: Any, w: int, h: int) -> tuple[tuple[int, int, int, int], list[list[float]] | None]:
    try:
        reg = parse_region(region, w, h)
    except ValueError as exc:
        raise PartMapError(str(exc)) from exc
    if reg.kind == "polygon":
        return reg.box, [[round(float(x), 2), round(float(y), 2)] for x, y in reg.points]
    if reg.kind == "rect":
        x0, y0, x1, y1 = reg.box
        return reg.box, [[x0, y0], [x1 - 1, y0], [x1 - 1, y1 - 1], [x0, y1 - 1]]
    return reg.box, None


# ------------------------------------------------------------------------------------------------ stage-1 cache
# lane SPEED3: the outline, codes and labels of a picture depend only on the picture, the area and the scale - not on
# the sensitivity, the drawing's clip sites or the other options. The Inspect page maps the same capture again
# (Identify re-runs the map with the drawing's clip sites, "Analyse" again): those runs reuse them. Deep copies in and
# out (later steps change the features), keyed by a hash of the pixels. CLCV_PARTMAP_CACHE=0 (or CACHE = False) turns
# it off; scripts/bench_partmap.py measures with it off.
CACHE = os.environ.get("CLCV_PARTMAP_CACHE", "1") != "0"
CACHE_SIZE = 6
_CACHE: OrderedDict[tuple[Any, ...], tuple[Any, ...]] = OrderedDict()
_CACHE_LOCK = threading.Lock()


def _cache_key(image: np.ndarray, box: Any, polygon: Any, px_per_mm: float | None, flags: tuple[bool, ...]) -> tuple:
    h = hashlib.blake2b(digest_size=20)
    h.update(f"{image.shape}|{image.dtype.str}".encode())
    h.update(memoryview(np.ascontiguousarray(image)).cast("B"))
    return h.hexdigest(), tuple(int(v) for v in box), json.dumps(polygon), px_per_mm, flags


def _cache_get(key: tuple) -> tuple[Any, ...] | None:
    with _CACHE_LOCK:
        got = _CACHE.get(key)
        if got is None:
            return None
        _CACHE.move_to_end(key)
    return copy.deepcopy(got)


def _cache_put(key: tuple, value: tuple[Any, ...]) -> None:
    value = copy.deepcopy(value)
    with _CACHE_LOCK:
        _CACHE[key] = value
        _CACHE.move_to_end(key)
        while len(_CACHE) > CACHE_SIZE:
            _CACHE.popitem(last=False)


def clear_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def _start_outline_jobs(pool: ThreadPoolExecutor, scene: Scene, kinds: set[str], futs: dict[str, Any],
                        timings: dict[str, float], errors: list[str]) -> None:
    """Tabs and straight edges read only the silhouette and the grey picture: they start right after the outline."""
    if "outline" in kinds and scene.part_mask is not None:
        futs["tabs"] = pool.submit(_timed, "tabs", lambda: outline.detect_tabs(scene, scene.part_mask), timings,
                                   errors)
    if "edges" in kinds:
        futs["edges"] = pool.submit(_timed, "edges", lambda: outline.detect_edges(scene), timings, errors)


def analyze(image: np.ndarray, *, region: Any = None, px_per_mm: float | None = None,
            options: dict[str, Any] | None = None, capture_id: str | None = None,
            progress: Callable[[float, str], None] | None = None) -> dict[str, Any]:
    """The part map of image (inside region: a polygon [[x, y], ...], {x, y, w, h} or None for the whole picture)."""
    t0 = time.perf_counter()
    if not isinstance(image, np.ndarray) or image.ndim not in (2, 3) or image.size == 0:
        raise PartMapError("not a picture")
    opts = dict(options or {})
    kinds = set(opts.get("kinds") or KINDS) & set(KINDS)
    if not kinds:
        kinds = set(KINDS)
    if px_per_mm is not None and not (px_per_mm > 0 and math.isfinite(px_per_mm)):
        px_per_mm = None
    h, w = image.shape[:2]
    box, polygon = _region_polygon(region, w, h)
    timings: dict[str, float] = {}
    errors: list[str] = []
    t = time.perf_counter()
    scene = prepare(image, box, polygon, px_per_mm, opts)
    timings["prepare"] = round((time.perf_counter() - t) * 1000.0, 1)
    _progress(progress, 0.1, "Looking at the part: outline, codes, labels")
    label_clips: list[dict[str, Any]] = []
    need_mask = bool(kinds & {"outline", "holes", "clips", "colors", "defects", "edges"})
    results: dict[str, list[dict[str, Any]]] = {}
    futs: dict[str, Any] = {}
    # lane SPEED3: one pool for the whole map, each detector starts as soon as what it reads is there: outline and
    # codes first; tabs and straight edges (they read only the silhouette and the grey picture) right after the
    # outline, alongside the labels; text, holes, clips, colours and surface marks once labels and codes are known.
    # A new pool per map, so the outline's GrabCut runs on a fresh thread as before (OpenCV's random generator is
    # per thread and GrabCut's k-means start uses it: a fresh thread gives the same outline every time).
    run_codes = bool(kinds & {"codes", "labels", "text", "holes", "clips", "colors", "defects"})
    run_labels = bool(kinds & {"labels", "text", "holes", "clips", "colors", "defects"})
    run_label_codes = bool(kinds & {"codes", "labels"})
    key = _cache_key(image, box, polygon, px_per_mm, (need_mask, run_codes, run_labels, run_label_codes)) \
        if CACHE else None
    hit = _cache_get(key) if key is not None else None
    with ThreadPoolExecutor(max_workers=8, thread_name_prefix="partmap") as pool:
        through = None
        outline_poly = None
        if hit is not None:                       # the same picture and area mapped before: outline, codes, labels
            t = time.perf_counter()
            scene.part_mask, through, note, outline_poly, scene.codes, scene.labels, label_clips = hit
            scene.through = through
            if note:
                scene.notes.append(note)
            timings["stage1_cached"] = round((time.perf_counter() - t) * 1000.0, 1)
            # the same timing entries as a fresh map (0 ms: taken from the cache), so the saved part map has the same
            # shape whether or not this picture was mapped before in this process
            for name, used in (("outline", need_mask), ("codes", run_codes), ("labels", run_labels),
                               ("label_codes", bool(scene.labels) and run_label_codes)):
                if used:
                    timings.setdefault(name, 0.0)
            _start_outline_jobs(pool, scene, kinds, futs, timings, errors)
        else:
            f_seg = pool.submit(_timed, "outline", lambda: outline.segment(scene), timings, errors) \
                if need_mask else None
            f_codes = pool.submit(_timed, "codes", lambda: codes.detect_codes(scene), timings, errors) \
                if run_codes else None
            seg = f_seg.result() if f_seg else None
            note = ""
            if seg is not None:
                part_mask, through, note = seg
                scene.part_mask = part_mask
                scene.through = through
                if note:
                    scene.notes.append(note)
                if part_mask is not None:
                    outline_poly = outline.outline_of(scene, part_mask)
            _start_outline_jobs(pool, scene, kinds, futs, timings, errors)
            if run_labels:                                          # labels need the silhouette
                found = _timed("labels", lambda: labels.detect_labels(scene), timings, errors) or []
                scene.labels = [f for f in found if f["type"] == "label"]
                label_clips = [f for f in found if f["type"] == "clip"]
            scene.codes = (f_codes.result() if f_codes else None) or []
            labels.label_codes(scene.labels, scene.codes)
            if scene.labels and run_label_codes:
                t = time.perf_counter()
                extra = codes.read_on_labels(scene)       # label codes the picture-wide search missed (big mosaics)
                if extra:
                    scene.codes[:] = [c for c in scene.codes
                                      if c["content"] or not any(_overlaps(c, e) for e in extra)] + extra
                    labels.label_codes(scene.labels, scene.codes)
                timings["label_codes"] = round((time.perf_counter() - t) * 1000.0, 1)
            if key is not None and not any(e.split(":")[0] in ("outline", "codes", "labels") for e in errors):
                _cache_put(key, (scene.part_mask, through, note, outline_poly, scene.codes, scene.labels, label_clips))
        _progress(progress, 0.45, "Looking for clips, holes, colours, text and surface marks")
        jobs: dict[str, Callable[[], Any]] = {}
        if "text" in kinds and scene.labels:
            jobs["text"] = lambda: labels.detect_text(scene)
            if opts.get("read_text", True):
                jobs["label_fields"] = lambda: read_label_fields(scene)
        if "holes" in kinds:
            jobs["holes"] = lambda: blobs.detect_holes(scene, through)
        if "clips" in kinds:
            jobs["clips"] = lambda: clips.detect_clips(scene)
        if "colors" in kinds:
            jobs["colors"] = lambda: colors.detect_colors(scene)
        if "defects" in kinds:
            jobs["defects"] = lambda: defects.detect_defects(scene)
        for name, fn in jobs.items():
            futs[name] = pool.submit(_timed, name, fn, timings, errors)
        for name, fut in futs.items():
            results[name] = fut.result() or []
    if label_clips:
        results["clips"] = label_clips + [c for c in results.get("clips", [])
                                          if not any(_overlaps(c, lc) for lc in label_clips)]
    resolve_labels_and_clips(scene, results)
    if scene.options.get("clip_sites"):
        apply_sites(scene, results, scene.options["clip_sites"])
    if results.get("defects"):
        results["defects"] = clear_surface(results["defects"], results, scene.options.get("clip_sites"))
        if not scene.options.get("surface_reference"):
            mark_unjudged(results["defects"])
    _progress(progress, 0.9, "Writing the part map")
    feats: list[dict[str, Any]] = []
    if "codes" in kinds:
        feats += scene.codes
    if "labels" in kinds:
        feats += scene.labels
    for name in ("text", "clips", "tabs", "holes", "edges", "colors", "defects"):
        feats += results.get(name, [])
    allowed = set().union(*(KIND_TYPES[k] for k in kinds))
    feats = [f for f in feats if f["type"] in allowed]
    feats.sort(key=lambda f: (TYPE_ORDER.index(f["type"]) if f["type"] in TYPE_ORDER else 99,
                              round(f["center"][1] / 8.0), f["center"][0]))
    for i, f in enumerate(feats, 1):
        f["id"] = f"F{i:03d}"
    pm = {"version": VERSION, "capture": capture_id, "region": polygon, "px_per_mm": px_per_mm,
          "image_size": [int(w), int(h)],
          "outline": [[round(float(x), 1), round(float(y), 1)] for x, y in outline_poly] if outline_poly is not None
          else None,
          "features": [_ordered(f) for f in feats], "summary": {}, "identify": None, "timings_ms": timings,
          "options": {"kinds": sorted(kinds), "sensitivity": scene.sensitivity,
                      "read_text": bool(opts.get("read_text", True))}}
    sites = [s for s in (opts.get("clip_sites") or []) if isinstance(s, dict) and s.get("center")]
    pm["clip_sites"] = clips.site_report(pm["features"], sites) if sites else None
    t = time.perf_counter()
    pm["summary"] = summarize(pm, scene, errors, kinds)
    if pm["clip_sites"]:
        st = [s["status"] for s in pm["clip_sites"]]
        line = "Clip sites of the drawing: " + ", ".join(
            f"{st.count(k)} {k}" for k in ("found", "missing", "hidden", "not in view") if st.count(k)) + "."
        pm["summary"]["clip_sites"] = line
        pm["summary"]["text"] = (pm["summary"].get("text") or "").rstrip() + " " + line
    timings["summary"] = round((time.perf_counter() - t) * 1000.0, 1)
    timings["total"] = round((time.perf_counter() - t0) * 1000.0, 1)
    return pm


LABEL_MIN_SHORT_PX = 60.0       # a label smaller than this cannot carry readable print (lane LABEL)


def read_label_fields(scene: Scene) -> list[dict[str, Any]]:
    """lane LABEL: every label big enough is read the way the program's label.read reads it (print + code, fields),
    so the scan and the program agree. Writes details.fields / details.label_lines / details.letter_px into the label
    features and returns nothing (the labels are already features). Print below label.read's 12 px letters is left:
    details.letter_px then says how small it is (Zoom in and read plans 18 px)."""
    from ..tools.labelread import read_label
    params = {"min_label_px": 40.0, "read_code": True, "formats": ["DataMatrix", "QRCode", "Code128"],
              "min_letter_px": 12.0, "char_height_px": 30.0, "timeout_s": 8.0, "psm": 6, "expected": [],
              "not_judged": []}
    for lab in scene.labels:
        size = lab.get("size_px") or [0, 0]
        poly = lab.get("polygon")
        if not poly or min(float(size[0]), float(size[1])) < LABEL_MIN_SHORT_PX:
            continue
        pts = np.asarray(poly, np.float64)
        pad = 0.15 * max(float(size[0]), float(size[1]))
        h, w = scene.gray.shape[:2]
        x0, y0 = int(max(0, pts[:, 0].min() - pad)), int(max(0, pts[:, 1].min() - pad))
        x1, y1 = int(min(w, pts[:, 0].max() + pad)), int(min(h, pts[:, 1].max() + pad))
        if x1 - x0 < 20 or y1 - y0 < 20:
            continue
        try:
            seen = read_label(scene.gray[y0:y1, x0:x1], params)
        except Exception as exc:  # noqa: BLE001 - a failed read leaves the label as it was
            lab.setdefault("details", {})["label_read_error"] = str(exc)[:120]
            continue
        d = lab.setdefault("details", {})
        if seen.get("letter_px") is not None:
            d["letter_px"] = round(float(seen["letter_px"]), 1)
        best = {k: v[0] for k, v in (seen.get("values") or {}).items() if v}
        lines = (seen.get("views") or [[]])[0]
        if best:
            d["fields"] = best
        if lines:
            d["label_lines"] = lines[:12]
            if not lab.get("content"):
                lab["content"] = " / ".join(lines)[:200]
    return []


def label_fields_text(fields: dict[str, str]) -> str:
    """'RH MIDNIGHT, part number PT01216409-B-002 (date 26241, serial 000039)' - the label fields in words."""
    head = " ".join(v for v in (fields.get("hand"), fields.get("colour_name")) if v)
    pn = f"part number {fields['part_number']}" if fields.get("part_number") else ""
    rec = ", ".join(f"{k} {fields[f]}" for k, f in (("date", "prod_date"), ("serial", "serial"), ("lot", "lot"))
                    if fields.get(f))
    out = ", ".join(x for x in (head, pn) if x)
    return (out + (f" ({rec})" if rec else "")).strip()


def apply_sites(scene: Scene, results: dict[str, list[dict[str, Any]]], sites: Any) -> None:
    """Drawing clip sites (projected by identify's 3D registration): each visible site takes the nearest clip or
    fastener within 1.5 x its radius, else a clip-sized plain label or unread code spot there; clips
    away from every site are only 'possible' - the drawing says where the clips are."""
    sites = [s for s in sites or [] if isinstance(s, dict) and s.get("center") and s.get("visible", True)
             and s.get("in_view", True)]
    if not sites:
        return
    clips_ = results.setdefault("clips", [])
    for s in sites:
        sid = str(s.get("id"))
        if any(c["details"].get("site") == sid for c in clips_):
            continue
        r = 1.5 * float(s.get("radius") or 40.0)
        sx, sy = float(s["center"][0]), float(s["center"][1])

        def dist(f: dict[str, Any], sx: float = sx, sy: float = sy) -> float:
            return math.hypot(f["center"][0] - sx, f["center"][1] - sy)

        free = [c for c in clips_ if c["type"] in ("clip", "fastener") and not c["details"].get("site")
                and dist(c) <= r]
        if free:
            c = min(free, key=dist)
        else:
            labs = [lab for lab in scene.labels if dist(lab) <= r and max(lab["size_px"]) <= 3.0 * r
                    and not any(k["content"] for k in scene.codes if _inside(k["center"], lab["polygon"]))]
            spots = [k for k in scene.codes if not k["content"] and dist(k) <= r and max(k["size_px"]) <= 3.0 * r]
            if not labs and not spots:
                continue
            c = min(labs + spots, key=dist)     # a silver retainer reads as an unread code, a metal clip as a label
            scene.labels[:] = [lab for lab in scene.labels if lab is not c]
            scene.codes[:] = [k for k in scene.codes if k is not c]
            c["type"] = "clip"
            c["content"] = None
            clips_.append(c)
        c["subtype"] = "site"
        c["confidence"] = max(float(c.get("confidence") or 0.0), 0.8)
        c["details"] = dict(c.get("details") or {})
        c["details"]["site"] = sid
        c["details"]["note"] = f"At clip site {sid} of the drawing."
    for c in clips_:
        if c["type"] == "clip" and c["subtype"] == "repeated" and not c["details"].get("site"):
            c["subtype"] = "possible"
            c["confidence"] = min(float(c["confidence"]), 0.35)
            c["details"]["note"] = "Looks like a clip but is not at a clip site of the drawing."


POSSIBLE_NOTE = "possible mark - not judged (teach a good-part reference to judge surfaces)"
DEFECT_TYPES = ("scratch", "spot", "dent", "stain", "other")


def mark_unjudged(found: list[dict[str, Any]]) -> None:
    """Without a taught good-part reference the surface check cannot tell a scratch from the grain, gloss or texture
    of the part (lane MAP2: 29-45 marks on every real frame of glossy, textured parts). Such marks are shown as
    possible marks, not judged, and stay out of the summary's findings (lane CAM2)."""
    for f in found:
        d = f.setdefault("details", {})
        if d.get("note"):
            d["finding"] = d["note"]
        d["judged"] = False
        d["note"] = POSSIBLE_NOTE


def _unjudged(f: dict[str, Any]) -> bool:
    return f.get("type") in DEFECT_TYPES and (f.get("details") or {}).get("judged") is False


def clear_surface(found: list[dict[str, Any]], results: dict[str, list[dict[str, Any]]],
                  sites: Any = None) -> list[dict[str, Any]]:
    """Surface marks that lie on a hole, slot, clip, fastener or tab (grown by a third), or at a drawing clip site,
    are that feature's own edges and shading, not defects: the surface check's mask is the outline minus labels and
    codes (before the search) minus these (after it, so the search runs alongside the other detectors)."""
    zones: list[np.ndarray] = []
    for name in ("holes", "clips", "tabs"):
        for f in results.get(name) or []:
            if f["type"] in ("hole", "slot", "clip", "fastener", "tab") and len(f["polygon"]) >= 3:
                p = np.asarray(f["polygon"], np.float64)
                c = p.mean(axis=0)
                zones.append((c + (p - c) * 1.35).astype(np.float32))
    discs = [(float(s["center"][0]), float(s["center"][1]), float(s.get("radius") or 40.0))
             for s in (sites or []) if isinstance(s, dict) and s.get("center")]
    out = []
    for d in found:
        x, y = d["center"]
        if any(cv2.pointPolygonTest(z, (float(x), float(y)), False) >= 0 for z in zones):
            continue
        if any(math.hypot(x - sx, y - sy) <= r for sx, sy, r in discs):
            continue
        out.append(d)
    return out


def _overlaps(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return _inside(a["center"], b["polygon"]) or _inside(b["center"], a["polygon"])


def resolve_labels_and_clips(scene: Scene, results: dict[str, list[dict[str, Any]]]) -> None:
    """A bright "label" with look-alikes is a clip (a white metal clip passes for paper); a lone bright structure
    on a label is the label. The text found on a dropped label goes with it."""
    found_clips = [c for c in results.get("clips", []) if c["type"] in ("clip", "fastener")]
    if found_clips:                   # an unread 'code' on a clip is the clip's own texture (silver retainers)
        scene.codes[:] = [c for c in scene.codes if c["content"] or not any(_overlaps(c, k) for k in found_clips)]
    # (lane MAP2: look-alike unread code spots are no longer guessed to be clips - on real PTZ frames glints paired
    # up as 'clips'; the clip finder sees retainers and towers itself, and drawing clip sites confirm them)
    clips = results.get("clips", [])
    repeated = [c for c in clips if c["details"].get("group") or c["details"].get("site")]
    dropped = [lab for lab in scene.labels if any(_overlaps(lab, c) for c in repeated)
               and not any(c["content"] for c in scene.codes if _inside(c["center"], lab["polygon"]))]
    if dropped:
        scene.labels[:] = [lab for lab in scene.labels if lab not in dropped]
        results["text"] = [t for t in results.get("text", []) if not any(_inside(t["center"], lab["polygon"])
                                                                          for lab in dropped)]
    results["clips"] = [c for c in clips if c["details"].get("group") or c["details"].get("site")
                        or not any(_overlaps(c, lab) for lab in scene.labels)]


def _ordered(f: dict[str, Any]) -> dict[str, Any]:
    keys = ("id", "type", "subtype", "polygon", "center", "size_px", "size_mm", "angle", "content", "confidence",
            "details")
    return {k: f.get(k) for k in keys}


def _progress(cb: Callable[[float, str], None] | None, fraction: float, text: str) -> None:
    if cb is not None:
        cb(fraction, text)


def _short(text: str | None, n: int = 8) -> str:
    t = str(text or "")
    return t if len(t) <= n + 3 else t[:n] + "..."


def _count(n: int, kind: str) -> str:
    one, many = WORDS.get(kind, (kind, kind + "s"))
    return f"{n} {one if n == 1 else many}"


def summarize(pm: dict[str, Any], scene: Scene | None, errors: list[str], kinds: set[str]) -> dict[str, Any]:
    feats = pm["features"]
    by: dict[str, list[dict[str, Any]]] = {}
    for f in feats:
        by.setdefault(f["type"], []).append(f)
    possible_marks = [f for f in feats if _unjudged(f)]
    counts = {k: len([f for f in v if not _unjudged(f)]) for k, v in by.items()}
    counts = {k: n for k, n in counts.items() if n}
    if possible_marks:
        counts["possible_marks"] = len(possible_marks)
    confident = {k: len([f for f in v if f["confidence"] >= CONFIDENT and not _unjudged(f)]) for k, v in by.items()}
    parts: list[str] = []
    hints: list[str] = []
    main = next((f for f in by.get("color", []) if f["details"].get("main")), None)
    colour = None
    if main is not None:
        paint = main["details"].get("paint")
        colour = {"word": main["details"].get("word"), "lab": main["details"].get("lab"),
                  "hex": main["details"].get("hex"), "paint": paint, "content": main["content"]}
        lab_ = main["details"].get("lab")
        if isinstance(lab_, (list, tuple)) and len(lab_) == 3:
            # lane LABEL: the colour FAMILY the program names the paint with (black under the warm light, not brown)
            colour["family"] = colour_family(float(lab_[0]), float(lab_[1]), float(lab_[2]))
        if paint and paint.get("taught"):
            parts.append(f"{paint['name']} part")
        else:
            parts.append(f"{str(colour.get('family') or main['details'].get('word') or 'unknown').capitalize()} part")
    else:
        parts.append("Part")
    clips = [f for f in by.get("clip", []) if f["subtype"] in ("repeated", "site")]
    if clips:
        parts.append(_count(len(clips), "clip"))
    possible = [f for f in by.get("clip", []) if f["subtype"] == "possible"]
    if possible:
        parts.append(f"{len(possible)} possible {'clip' if len(possible) == 1 else 'clips'}")
    if confident.get("tab"):
        parts.append(_count(confident["tab"], "tab"))
    read_codes = [f for f in by.get("code", []) if f["content"]]
    unread = [f for f in by.get("code", []) if not f["content"]]
    on_labels: set[str] = set()
    plain: dict[str, int] = {}
    label_fields: list[dict[str, Any]] = []
    for lab in by.get("label", []):
        if (lab.get("details") or {}).get("fields"):
            label_fields.append({"id": lab["id"], "fields": lab["details"]["fields"],
                                 "letter_px": lab["details"].get("letter_px")})
    for lab in by.get("label", []):
        paper = lab["details"].get("paper") or "paper"
        cs = [c for c in read_codes if _inside(c["center"], lab["polygon"])]
        if cs:
            on_labels.update(c["id"] for c in cs)
            parts.append(f"1 {paper} label with a {_fmt(cs[0]['subtype'])} ({_short(cs[0]['content'])})")
        else:
            plain[paper] = plain.get(paper, 0) + 1
    if plain:
        n = sum(plain.values())
        if len(plain) == 1:
            paper, k = next(iter(plain.items()))
            parts.append(f"{k} {paper} {'label' if k == 1 else 'labels'}")
        else:
            parts.append(f"{n} labels (" + ", ".join(f"{k} {p}" for p, k in sorted(plain.items(), key=lambda t: -t[1]))
                         + ")")
    for lf_ in label_fields:
        words = label_fields_text(lf_["fields"])
        if words:
            parts.append(f"label reads {words}")
    loose = [c for c in read_codes if c["id"] not in on_labels]
    for c in loose:
        parts.append(f"a {_fmt(c['subtype'])} ({_short(c['content'])})")
    if unread:
        parts.append(f"{len(unread)} code-like {'spot' if len(unread) == 1 else 'spots'} not readable here")
        hints.append("A code is visible but too small or blurred to read in this picture: use Deep inspect (PTZ "
                     "camera) or a closer picture; codes read reliably from about 4 px per module.")
    for kind in ("fastener", "hole", "slot"):
        if confident.get(kind):
            parts.append(_count(confident[kind], kind))
    if "defects" in kinds:
        if defects.available():
            judged = {k: [f for f in by.get(k, []) if not _unjudged(f)] for k in ("scratch", "spot", "dent", "stain")}
            found = [k for k, v in judged.items() if v]
            if found:
                parts.append(", ".join(_count(len(judged[k]), k) for k in found))
            elif possible_marks:
                parts.append("surface not judged")
            else:
                parts.append("no scratches found")
            if possible_marks:
                n = len(possible_marks)
                hints.append(f"{n} possible surface {'mark' if n == 1 else 'marks'} - not judged (teach a good-part "
                             "reference to judge surfaces).")
        else:
            hints.append("The surface check (scratches, spots, dents, stains) is not available in this build.")
    text_lines = by.get("text", [])
    if any(not t["content"] for t in text_lines):
        note = next((t["details"].get("note") for t in text_lines if not t["content"]), "")
        hints.append(note or "Text found, not read.")
    weak = [c for c in read_codes if (c["details"].get("module_px") or 99) < 3.0]
    if weak:
        hints.append(f"The {_fmt(weak[0]['subtype'])} read at {weak[0]['details']['module_px']:.1f} px per module: "
                     "marginal. Frame it at 4 px per module or more before making a program from it.")
    if not pm.get("px_per_mm"):
        hints.append("Sizes are in pixels: set the picture's scale (px per mm) to get millimetres.")
    part = None
    if pm.get("outline"):
        poly = np.asarray(pm["outline"], np.float32)
        (_, _), (rw, rh), _ = cv2.minAreaRect(poly)
        ppm = pm.get("px_per_mm")
        part = {"area_px": round(float(cv2.contourArea(poly)), 1), "size_px": [round(max(rw, rh), 1),
                                                                             round(min(rw, rh), 1)],
                "size_mm": [round(max(rw, rh) / ppm, 1), round(min(rw, rh) / ppm, 1)] if ppm else None,
                "shape": outline.shape_descriptor(poly)}
    part_numbers: list[str] = []
    for c in read_codes:
        for p in (c["details"].get("parsed") or {}).get("part_numbers") or []:
            if p not in part_numbers:
                part_numbers.append(p)
    texts = [t["content"] for t in text_lines if t["content"]]
    for t in texts:
        for p in codes.parse_code(t).get("part_numbers", []):
            if p not in part_numbers:
                part_numbers.append(p)
    return {"text": ", ".join(parts), "counts": counts, "confident": confident, "part_colour": colour, "part": part,
            "codes": [c["content"] for c in read_codes], "texts": texts[:40], "part_numbers": part_numbers[:20],
            "hints": hints, "notes": list(scene.notes) if scene else [], "errors": errors,
            "surface_check": defects.available(), "label_fields": label_fields,
            "clip_count": {"clips": len(clips), "possible": len(possible)}}


def _fmt(name: str | None) -> str:
    return {"DataMatrix": "Data Matrix", "QRCode": "QR code", "MicroQRCode": "Micro QR code", "Code128": "Code 128",
            "Code39": "Code 39", "Code93": "Code 93", "EAN13": "EAN-13", "EAN8": "EAN-8", "UPCA": "UPC-A",
            "UPCE": "UPC-E", "PDF417": "PDF417", "Aztec": "Aztec code"}.get(str(name or ""), str(name or "code"))


def _inside(pt: Any, poly: Any) -> bool:
    p = np.asarray(poly, np.float32)
    return p.shape[0] >= 3 and cv2.pointPolygonTest(p, (float(pt[0]), float(pt[1])), False) >= 0


# ------------------------------------------------------------------------------------------------ overlay
def render_overlay(image: np.ndarray, pm: dict[str, Any], max_side: int = 4000) -> np.ndarray:
    """The picture with the region, the outline and every feature drawn in its type colour, ids labelled."""
    canvas = to_bgr8(image).copy()
    h, w = canvas.shape[:2]
    k = min(1.0, max_side / float(max(h, w)))
    if k < 1.0:
        canvas = cv2.resize(canvas, (int(round(w * k)), int(round(h * k))), interpolation=cv2.INTER_AREA)
    canvas = (canvas.astype(np.float32) * 0.75).astype(np.uint8)
    thick = max(1, int(round(max(canvas.shape[:2]) / 900.0)))
    font = max(0.4, max(canvas.shape[:2]) / 2400.0)

    def pts(poly: Any) -> np.ndarray:
        return np.round(np.asarray(poly, np.float64) * k).astype(np.int32)

    if pm.get("region"):
        cv2.polylines(canvas, [pts(pm["region"])], True, (255, 255, 255), thick, cv2.LINE_AA)
    if pm.get("outline"):
        cv2.polylines(canvas, [pts(pm["outline"])], True, (80, 220, 255), thick + 1, cv2.LINE_AA)
    for f in pm.get("features", []):
        col = TYPE_COLOURS.get(f["type"], (180, 180, 180))
        p = pts(f["polygon"])
        if f["type"] == "color":
            cv2.polylines(canvas, [p], True, col, thick, cv2.LINE_AA)
            continue
        if len(p) == 2:
            cv2.line(canvas, tuple(p[0]), tuple(p[1]), col, thick + 1, cv2.LINE_AA)
        else:
            cv2.polylines(canvas, [p], True, col, thick + (1 if f["confidence"] >= CONFIDENT else 0), cv2.LINE_AA)
        x, y = int(p[:, 0].min()), int(p[:, 1].min()) - 3
        cv2.putText(canvas, f["id"], (x, max(10, y)), cv2.FONT_HERSHEY_SIMPLEX, font, col, thick, cv2.LINE_AA)
    return canvas
