"""Identify a part from its part map: which program (part) is this?

Part library: one entry per program (latest revision) with what the program says about its part - expected code
patterns (code.read / code.summary), label words (text.read), paint (color.paint / color.id / the name), clip
count, part numbers - plus a reference description of the part (outline shape, main colour, feature counts, codes):
from the part map the program was made from (resources["part_ref"], written by autoprogram) or, for older
programs, from their first OK regression picture (analysed once and cached under <data_dir>/inspect/partlib/).

identify(pm, library) -> ranked candidates with the evidence for and against in plain words. Evidence combines as
independent clues: score = (1 - prod(1 - p_for)) * prod(1 - p_against). Below UNKNOWN_BELOW, or with nothing for
it at all, the part is reported as unknown.
"""
from __future__ import annotations

import difflib
import json
import math
import os
import re
from pathlib import Path
from typing import Any

import numpy as np

from ..model.program import Program
from ..tools.paint import default_catalogue
from .detect.base import colour_word

UNKNOWN_BELOW = 0.35
HAND_MARGIN = 0.1          # a mirror pair closer than this in score: the hand is not told
OUTLINE_ONLY = "the hand cannot be told from the outline alone"     # mirror twins have mirror outlines
CAD_3D_MIN_FIT = 0.6       # coarse silhouette overlap a drawing needs before the 3D registration is run
PART_REF_KEY = "part_ref"
REF_KINDS = ["outline", "colors", "codes", "labels", "clips", "holes", "text"]


# ------------------------------------------------------------------------------------------------ descriptors
def part_reference(pm: dict[str, Any]) -> dict[str, Any]:
    """The compact description of a part map that identification compares (stored in programs as part_ref)."""
    s = pm.get("summary") or {}
    counts = s.get("confident") or {}
    colour = s.get("part_colour") or None
    part = s.get("part") or {}
    clips = [f for f in pm.get("features", []) if f["type"] == "clip" and f["subtype"] == "repeated"]
    return {"version": 1, "capture": pm.get("capture"), "codes": list(s.get("codes") or []),
            "code_formats": sorted({f["subtype"] for f in pm.get("features", []) if f["type"] == "code"
                                    and f["content"]}),
            "part_numbers": list(s.get("part_numbers") or []), "texts": list(s.get("texts") or [])[:20],
            "colour": {k: colour.get(k) for k in ("word", "lab", "paint")} if colour else None,
            "shape": part.get("shape"), "size_px": part.get("size_px"), "px_per_mm": pm.get("px_per_mm"),
            "counts": {k: int(counts.get(k, 0)) for k in ("label", "hole", "slot", "tab", "fastener")}
            | {"clip": len(clips)}}


def _paint_word(name: str) -> str | None:
    """Plain colour word of a catalogue paint name (from its nominal swatch), or from colour words in the name."""
    low = name.lower()
    for e in default_catalogue():
        if e.name.lower() == low or (e.code and e.code.lower() == low):
            if e.refs:
                return colour_word(e.refs[0])
    for word in ("black", "white", "grey", "gray", "silver", "red", "blue", "green", "yellow", "orange", "brown"):
        if word in low:
            return "grey" if word in ("gray", "silver") else word
    return None


def program_entry(program: Program, reference: dict[str, Any] | None = None) -> dict[str, Any]:
    """What a program says about its part."""
    code_patterns, text_words, paints, clip_count = [], [], [], None
    for t in program.tools:
        if not t.enabled:
            continue
        p = t.params or {}
        if t.type in ("code.read", "code.summary") and p.get("expected_regex"):
            code_patterns.append(str(p["expected_regex"]))
        if t.type == "text.read":
            for key in ("expected_regex", "expected"):
                if p.get(key):
                    text_words += [w for w in re.findall(r"[A-Za-z]{4,}", str(p[key]))]
        if t.type in ("color.paint", "color.id") and p.get("expected"):
            paints.append(str(p["expected"]))
        if t.type == "presence.pattern_count" and "count" in (t.limits or {}):
            lim = t.limits["count"]
            if lim.lo is not None and lim.lo == lim.hi and ("clip" in t.id.lower() or "clip" in t.name.lower()):
                clip_count = int(lim.lo)
    if clip_count is None:
        n = len([t for t in program.tools if t.enabled and t.type.startswith("presence.")
                 and re.match(r"^clip", t.id, re.IGNORECASE)])
        clip_count = n or None
    ref = program.resources.get(PART_REF_KEY) if isinstance(program.resources.get(PART_REF_KEY), dict) else None
    cad = program.resources.get("cad") if isinstance(program.resources.get("cad"), dict) else {}
    cad_parts = [str(p) for p in (cad.get("part_numbers") or [])]
    words = {w for w in (_paint_word(p) for p in paints) if w}
    name_word = _paint_word(program.name)
    return {"kind": "program", "number": program.number, "revision": program.revision, "name": program.name,
            "state": program.state, "part_numbers": list(program.part_numbers), "code_patterns": code_patterns,
            "text_words": sorted(set(w.upper() for w in text_words)), "paints": paints,
            "colour_words": sorted(words | ({name_word} if name_word else set())), "clip_count": clip_count,
            "cad_parts": cad_parts, "reference": ref or reference}


# ------------------------------------------------------------------------------------------------ library
def _ref_cache_dir(data_dir: Path) -> Path:
    d = Path(data_dir) / "inspect" / "partlib"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _regression_image_id(program: Program) -> str | None:
    reg = program.resources.get("regression")
    if not isinstance(reg, dict):
        return None
    for item in reg.get("ok") or []:
        if isinstance(item, str):
            return item
        if isinstance(item, dict):
            for key in ("id", "image_id", "image"):
                if isinstance(item.get(key), str):
                    return item[key]
    return None


def build_library(ctx: Any, *, analyse_missing: bool = True, budget_s: float = 6.0) -> list[dict[str, Any]]:
    """Library entries for the station's programs (latest revision each). Programs without a stored part_ref get
    one from their first OK regression picture (cached; analysed within budget_s per call)."""
    import time

    from .partmap import analyze

    entries = []
    try:
        programs = ctx.programs.list()
    except Exception:  # noqa: BLE001
        programs = []
    try:    # OPSFIX: a retired program is never offered as the part's program
        retired = set(ctx.programs.retired())
    except Exception:  # noqa: BLE001
        retired = set()
    latest: dict[int, Program] = {}
    for p in programs:
        if p.number in retired:
            continue
        if p.number not in latest or p.revision > latest[p.number].revision:
            latest[p.number] = p
    t0 = time.monotonic()
    data_dir = Path(getattr(ctx.settings, "data_dir", ".") or ".")
    for number in sorted(latest):
        prog = latest[number]
        ref = None
        if not isinstance(prog.resources.get(PART_REF_KEY), dict):
            image_id = _regression_image_id(prog)
            if image_id:
                cache = _ref_cache_dir(data_dir) / f"p{number}-r{prog.revision}-{re.sub(r'[^A-Za-z0-9_.-]', '_', image_id)[:60]}.json"
                if cache.exists():
                    try:
                        ref = json.loads(cache.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        ref = None
                elif analyse_missing and time.monotonic() - t0 < budget_s:
                    try:
                        img = ctx.library.load(image_id)
                        ref = part_reference(analyze(img, options={"kinds": REF_KINDS, "read_text": False}))
                        cache.write_text(json.dumps(ref), encoding="utf-8")
                    except Exception:  # noqa: BLE001 - a missing reference picture only weakens identification
                        ref = None
        entries.append(program_entry(prog, ref))
    lib = cad_library(ctx)
    # lane HAND: a program covers only its own drawing - its twin's drawing (kept in the program for the hand check)
    # stays in the list, so the other hand is named as a drawing instead of being a program's bad score
    covered = {p for e in entries for p in own_parts(e)}
    entries += cad_entries(lib, covered)
    return entries


# ------------------------------------------------------------------------------------------------ drawings (CAD)
def cad_library(ctx: Any = None, folder: Any = None) -> Any:
    """The station's CAD library (clcvision.cad): <data_dir>/cad_models, else the default; None when empty."""
    try:
        from ..cad.model import CadLibrary
    except ImportError:  # pragma: no cover
        return None
    candidates = []
    if folder:
        candidates.append(Path(folder))
    elif os.environ.get("CLCV_CAD_DIR"):            # the same override the Drawings page uses
        candidates.append(Path(os.environ["CLCV_CAD_DIR"]))
    if ctx is not None and getattr(ctx, "settings", None) is not None:
        candidates.append(Path(getattr(ctx.settings, "data_dir", ".") or ".") / "cad_models")
    for c in candidates:
        lib = CadLibrary(c)
        if lib.part_numbers():
            return lib
    if folder or ctx is not None:
        return None
    lib = CadLibrary()
    return lib if lib.part_numbers() else None


def cad_entries(lib: Any, covered: set[str] | None = None) -> list[dict[str, Any]]:
    """One library entry per drawing no program covers yet (part number, hand, clip sites, mounting holes)."""
    out = []
    for pn in lib.part_numbers() if lib is not None else []:
        if covered and pn in covered:
            continue
        try:
            model = lib.get(pn)
        except Exception:  # noqa: BLE001 - a broken drawing is skipped, not fatal
            continue
        out.append({"kind": "cad", "number": None, "revision": None, "state": "drawing",
                    "name": f"Drawing {pn}" + (f" ({model.hand})" if model.hand else ""), "part_numbers": [pn],
                    "code_patterns": [], "text_words": [], "paints": [], "colour_words": [],
                    "clip_count": len(model.sites) or None, "hole_count": len(model.holes), "cad_parts": [pn],
                    "hand": model.hand, "reference": None})
    return out


def _outline_mask(pm: dict[str, Any], side: int = 480) -> tuple[np.ndarray, tuple[int, int]] | None:
    import cv2
    if not pm.get("outline"):
        return None
    w, h = pm.get("image_size") or [1920, 1080]
    k = side / float(max(w, h))
    size = (max(8, int(round(w * k))), max(8, int(round(h * k))))
    m = np.zeros(size[::-1], np.uint8)
    cv2.fillPoly(m, [np.round(np.asarray(pm["outline"], np.float64) * k).astype(np.int32)], 255)
    return m, size


def cad_fits(pm: dict[str, Any], lib: Any, parts: list[str]) -> dict[str, float]:
    """Silhouette overlap (0-1) of the part map's outline with each drawing seen from its best direction (the
    coarse view search of clcvision.cad.register: 360 directions, turned in the image plane, NOT mirrored - so the
    left- and right-hand drawings of a mirrored pair score differently)."""
    out: dict[str, float] = {}
    got = _outline_mask(pm)
    if got is None or lib is None:
        return out
    mask, size = got
    from ..cad.register import hypotheses
    for pn in parts:
        try:
            hyps = hypotheses(lib.get(pn), mask, 0.615 * size[0], size, keep=1)
        except Exception:  # noqa: BLE001
            continue
        if hyps:
            out[pn] = round(float(hyps[0]["coarse_iou"]), 4)
    return out


# ------------------------------------------------------------------------------------------------ matching
def _norm(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(s).upper())


def _shape_similarity(a: dict[str, Any] | None, b: dict[str, Any] | None) -> float | None:
    if not a or not b or not a.get("hu") or not b.get("hu"):
        return None
    d = sum(abs(x - y) for x, y in zip(a["hu"][:4], b["hu"][:4], strict=False))
    ar = abs(math.log(max(1e-6, a.get("aspect", 1.0)) / max(1e-6, b.get("aspect", 1.0))))
    sol = abs(a.get("solidity", 1.0) - b.get("solidity", 1.0))
    return float(math.exp(-(d / 1.2 + ar / 0.25 + sol / 0.1)))


def _fuzzy_in(word: str, texts: list[str]) -> float:
    best = 0.0
    for t in texts:
        for tok in re.findall(r"[A-Za-z0-9!|]{3,}", t.upper()):
            best = max(best, difflib.SequenceMatcher(None, word.upper(), tok).ratio())
    return best


def _lab_de(a: Any, b: Any) -> float | None:
    if a is None or b is None:
        return None
    return float(np.linalg.norm(np.asarray(a, np.float64) - np.asarray(b, np.float64)))


def score_entry(pm: dict[str, Any], entry: dict[str, Any]) -> tuple[float, list[str], list[str]]:
    s = pm.get("summary") or {}
    codes = [c for c in s.get("codes") or [] if c]
    texts = list(s.get("texts") or []) + [f["content"] for f in pm.get("features", []) if f["type"] == "label"
                                          and f.get("content")]
    pos: list[tuple[float, str]] = []
    neg: list[tuple[float, str]] = []
    n = entry.get("number")
    who = f"program {n}" if n is not None else str(entry.get("name", "the reference"))
    # codes
    pats = entry.get("code_patterns") or []
    if codes and pats:
        hit = None
        for c in codes:
            for p in pats:
                try:
                    if re.fullmatch(p, c):
                        hit = (c, p)
                except re.error:
                    continue
        if hit:
            pos.append((0.75, f"The code {hit[0]} matches the code {who} expects ({hit[1]})."))
        else:
            neg.append((0.6, f"The code {codes[0]} does not match what {who} expects."))
    ref = entry.get("reference") or {}
    if codes and ref.get("codes") and not pats:
        same = [c for c in codes if c in ref["codes"]]
        if same:
            pos.append((0.6, f"The code {same[0]} is the one on {who}'s reference part."))
    # part numbers
    hay_raw = [str(x) for x in codes + texts + list(s.get("part_numbers") or [])]
    hay = [_norm(x) for x in hay_raw]
    for pn in entry.get("part_numbers") or []:
        key = _norm(pn)
        if len(key) >= 4 and any(key in h for h in hay):
            pos.append((0.6, f"Part number {pn} of {who} is on the part."))
            break
    # the hand printed on the label ("RH MIDNIGHT ...")
    if entry.get("hand"):
        from .detect.cadfit import hand_word
        said = hand_word(" ".join(hay_raw))
        if said == str(entry["hand"]).upper():
            pos.append((0.5, f"The label says {said}."))
        elif said:
            neg.append((0.6, f"The label says {said}; {who} is {entry['hand']}."))
    # label words
    for word in entry.get("text_words") or []:
        r = _fuzzy_in(word, texts)
        if r >= 0.8:
            pos.append((0.35 * r, f"The label says {word} ({who} reads it)."))
            break
        if texts and r < 0.5 and len(texts) >= 2:
            neg.append((0.15, f"The label text has no {word} ({who} expects it)."))
    # colour
    colour = s.get("part_colour") or {}
    word = colour.get("word")
    words = set(entry.get("colour_words") or [])
    if ref.get("colour") and ref["colour"].get("word"):
        words.add(ref["colour"]["word"])
    if word and words:
        if word in words:
            pos.append((0.3, f"The part is {word}, like {who} ({', '.join(entry.get('paints') or sorted(words))})."))
        else:
            neg.append((0.45, f"The part looks {word}; {who} is for a {'/'.join(sorted(words))} part."))
    de = _lab_de(colour.get("lab"), (ref.get("colour") or {}).get("lab"))
    if de is not None and de < 8.0:
        pos.append((0.2, f"Its colour is within {de:.0f} dE of {who}'s reference picture."))
    # outline
    sim = _shape_similarity((s.get("part") or {}).get("shape"), ref.get("shape"))
    if sim is not None:
        if sim >= 0.5:
            pos.append((0.45 * sim, f"The outline matches {who}'s reference (shape similarity {sim:.2f})."))
        elif sim < 0.15:
            neg.append((0.3, f"The outline differs from {who}'s reference (shape similarity {sim:.2f})."))
    # drawings
    fits = pm.get("_cad_fits") or {}
    mine = [fits[p] for p in entry.get("cad_parts") or [] if p in fits]
    reg = pm.get("_cad_reg") or {}
    # lane HAND: a program is for its own part (No.102 keeps both twins' drawings for the hand check, so matching on
    # every drawing made it fit whichever hand was decided)
    regc = [reg["candidates"][p] for p in own_parts(entry) if p in (reg.get("candidates") or {})]
    if regc:                                  # 3D registration (lane MAP2): overlap, holes, clip sides, label
        c = max(regc, key=lambda c: (c["hand_score"], c["iou"]))
        if c["iou"] >= 0.8:
            pos.append((min(0.55, 0.2 + 2.0 * (c["iou"] - 0.8)),
                        f"The drawing {c['part_number']} lines up with the outline in 3D (overlap {c['iou']:.2f}, "
                        f"edges within {c['edge_fit_px'] or 0:.1f} px)."))
        elif c["iou"] < 0.6:
            neg.append((0.4, f"The drawing {c['part_number']} does not line up in 3D (overlap {c['iou']:.2f})."))
        if reg.get("decided"):
            if reg.get("best") == c["part_number"]:
                pos.append((0.6, f"Hand {c['hand']}: " + " ".join(c["evidence"])))
            else:
                neg.append((0.75, f"Not {c['hand']}: " + " ".join(c["against"] or ["the other hand fits better."])))
        elif c["holes_seen"]:
            pos.append((0.1, f"{c['holes_seen']} of {len(c['holes'])} mounting holes at their drawing positions."))
        mine = []                             # the 3D result replaces the coarse 2D silhouette fit
    if mine:
        own = max(mine)
        cps = entry.get("cad_parts") or []
        # the other hand's drawing (mirror twin): its outline is this part's outline seen from the other side, so an
        # outline-only difference between the two never decides or penalises the hand (lead decision, RUNTIME2)
        twins = {t for p in cps for t in (pm.get("_cad_twins") or {}).get(p, [])} - set(cps)
        twin_fit = max((fits[t] for t in twins if t in fits), default=None)
        iou = max(own, twin_fit) if twin_fit is not None else own
        others = [v for p, v in fits.items() if p not in cps and p not in twins]
        if iou >= 0.7:
            pos.append((min(0.6, 0.15 + 1.2 * (iou - 0.6)),
                        f"The outline fits drawing {', '.join(cps)} (silhouette overlap {iou:.2f}).")
                       if iou == own else
                       (min(0.6, 0.15 + 1.2 * (iou - 0.6)),
                        f"The outline fits drawing {', '.join(cps)} or its other-hand twin (silhouette overlap "
                        f"{own:.2f}, the twin {twin_fit:.2f})."))
        elif iou < 0.55:
            neg.append((0.35, f"The outline does not fit drawing {', '.join(cps)} "
                              f"(silhouette overlap {iou:.2f})."))
        if twin_fit is not None and abs(twin_fit - own) > 0.03:
            lean = "the other hand's drawing" if twin_fit > own else f"drawing {', '.join(cps)}"
            note = (f"The outline leans to {lean} ({max(own, twin_fit):.2f} against {min(own, twin_fit):.2f}), but "
                    f"{OUTLINE_ONLY}: mirror twins have mirror outlines.")
            pos.append((0.0, note))
        if others and max(others) > iou + 0.03:
            neg.append((0.3, f"Another drawing fits the outline better ({max(others):.2f} against {iou:.2f})."))
    if entry.get("hole_count"):
        holes = (s.get("confident") or {}).get("hole", 0)
        if holes and abs(holes - entry["hole_count"]) <= 1:
            pos.append((0.15, f"{holes} holes found; the drawing has {entry['hole_count']} mounting holes."))
    # counts
    clips = len([f for f in pm.get("features", []) if f["type"] == "clip" and f["subtype"] in ("repeated", "site")])
    want = entry.get("clip_count")
    if want is None and ref.get("counts"):
        want = ref["counts"].get("clip") or None
    if want:
        if clips == want:
            pos.append((0.25, f"{clips} clips, as {who} has."))
        elif clips:
            neg.append((0.1, f"{clips} clips found; {who} has {want}."))
    if ref.get("counts") and ref["counts"].get("hole"):
        holes = (s.get("confident") or {}).get("hole", 0)
        if holes == ref["counts"]["hole"]:
            pos.append((0.1, f"{holes} holes, as on {who}'s reference."))
    p_for = 1.0 - math.prod(1.0 - p for p, _ in pos) if pos else 0.0
    p_against = math.prod(1.0 - p for p, _ in neg)
    return round(p_for * p_against, 4), [t for _, t in pos], [t for _, t in neg]


def identify(pm: dict[str, Any], library: list[dict[str, Any]], top: int = 5, cad: Any = None,
             image: np.ndarray | None = None, focal: float | None = None,
             progress: Any = None) -> dict[str, Any]:
    """Rank the library for the part map. With the picture ('image') and drawings, the best-fitting drawing pair is
    also lined up in 3D (detect/cadfit.register_hands): pose, mounting holes, clip sites and the hand."""
    ranked = []
    parts = sorted({p for e in library for p in e.get("cad_parts") or []})
    fits = cad_fits(pm, cad, parts) if cad is not None and parts else {}
    pmx = dict(pm)
    pmx["_cad_fits"] = fits
    pmx["_cad_twins"] = {p: _pair_of(p, library)[1:] for p in parts}
    reg = None
    # lane HAND: with a drawn area the 3D check cuts the part out itself (the part map's outline of a too-wide area
    # was the drawer cabinet, and its 2D fit then kept the 3D check from running at all)
    if image is not None and parts and ((fits and max(fits.values()) >= CAD_3D_MIN_FIT) or pm.get("region")):
        from .detect.cadfit import register_hands
        top_part = max(fits, key=lambda k: fits[k]) if fits else parts[0]
        pair = _pair_of(top_part, library)
        reg = register_hands(image, pm, cad, pair, focal=focal, progress=progress)
        pmx["_cad_reg"] = reg
        if reg and reg.get("part_colour"):      # the part's own pixels, not the area's (the cabinet looked brown)
            pmx["summary"] = {**(pmx.get("summary") or {}), "part_colour": reg["part_colour"]}
    for entry in library:
        entry = _with_hand(entry, cad)
        score, why, against = score_entry(pmx, entry)
        ranked.append({"number": entry.get("number"), "revision": entry.get("revision"), "name": entry.get("name"),
                       "kind": entry.get("kind", "program"), "part_numbers": entry.get("part_numbers") or [],
                       "hand": entry.get("hand"), "state": entry.get("state"), "score": score, "evidence": why,
                       "against": against})
    ranked.sort(key=lambda c: (-c["score"], c["number"] if c["number"] is not None else 1 << 30))
    unknown_hand = False
    best = ranked[0] if ranked else None
    unknown = best is None or best["score"] < UNKNOWN_BELOW or not best["evidence"]
    if best is None:
        message = "No programs to compare with yet."
    elif unknown:
        message = (f"Unknown part: nothing in the library matches well enough (best: {best['name']!r} at "
                   f"{best['score']:.2f}; needs {UNKNOWN_BELOW:.2f}).")
    else:
        second = ranked[1]["score"] if len(ranked) > 1 else 0.0
        sure = "clearly" if best["score"] - second >= 0.2 else "probably"
        what = f"program {best['number']} - {best['name']}" if best["number"] is not None else best["name"]
        message = f"This is {sure} {what} (score {best['score']:.2f})."
        twin = next((c for c in ranked[1:4] if best.get("hand") and c.get("hand") and c["hand"] != best["hand"]
                     and c.get("kind") == best.get("kind")), None)
        close = twin is not None and best["score"] - twin["score"] < HAND_MARGIN
        undecided_3d = twin is not None and reg is not None and reg.get("ok") and not reg.get("decided") \
            and not any("The label" in e for e in best["evidence"])
        if twin is not None and (close or undecided_3d) and not (reg or {}).get("decided"):
            unknown_hand = True             # QA2: 0.42 against 0.41 was shown as "probably RH"
            message = (f"{best['name']} or {twin['name']}: the hand cannot be told from this picture "
                       f"(scores {best['score']:.2f} and {twin['score']:.2f}). Read the RH / LH or part number on "
                       "the label (Zoom in and read), or show the clip side to the camera.")
    out = {"candidates": ranked[:top], "unknown": unknown, "threshold": UNKNOWN_BELOW, "message": message,
           "hand_undecided": unknown_hand,
           "library_size": len(library), "cad_fits": fits, "cad_registration": None, "clip_sites": None}
    if reg:
        out["cad_registration"] = {k: v for k, v in reg.items() if k != "candidates"}
        out["cad_registration"]["candidates"] = reg.get("candidates") or {}
        if reg.get("best"):            # positions are the same for both hands (mirror pose); visibility is the best's
            out["clip_sites"] = reg["candidates"][reg["best"]]["sites"]
        if reg.get("message") and not unknown_hand:
            out["message"] += " " + reg["message"]
    return out


def own_parts(entry: dict[str, Any]) -> list[str]:
    """The drawings an entry is FOR: a program's own part numbers among its CAD drawings (its twin's drawing is
    there only for the hand check), else its first drawing; a drawing entry is its own."""
    cps = [str(p) for p in entry.get("cad_parts") or []]
    pns = {str(p) for p in entry.get("part_numbers") or []}
    return [p for p in cps if p in pns] or cps[:1]


def _with_hand(entry: dict[str, Any], cad: Any) -> dict[str, Any]:
    """A program entry gets the hand of its own drawing (lane HAND: No.102 had none, so 'RH' read on the label and
    the 3D hand never counted for it)."""
    if entry.get("hand") or cad is None:
        return entry
    for pn in own_parts(entry):
        try:
            hand = cad.get(pn).hand
        except Exception:  # noqa: BLE001 - a drawing that cannot be read gives no hand
            continue
        if hand:
            return {**entry, "hand": hand}
    return entry


def _pair_of(part: str, library: list[dict[str, Any]]) -> list[str]:
    """The drawing and its other-hand twin (same entry, or an entry whose part number differs in the last digit)."""
    pair = {part}
    for e in library:
        cps = e.get("cad_parts") or []
        if part in cps:
            pair.update(cps)
    allp = sorted({p for e in library for p in e.get("cad_parts") or []})
    for p in allp:
        if p != part and len(p) == len(part) and p[:-1] == part[:-1]:
            pair.add(p)
    return [part] + sorted(pair - {part})[:1]
