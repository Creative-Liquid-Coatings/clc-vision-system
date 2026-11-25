"""Lane SPEED3 (2026-11-25): the faster part map gives the same results as before.

The oracles are the functions as they were before SPEED3 (commit 8707180), copied verbatim below and run in a copy of
their module's namespace; they are compared with the new code on synthetic pictures. The real pictures (HD Camera
frames, reference photo, liner, 15 MP mosaic) are compared by scripts/bench_partmap.py --compare / --ab.
"""
from __future__ import annotations

import copy
import json
import threading

import cv2
import numpy as np
import pytest

from clcvision.inspect import partmap
from clcvision.inspect.detect import codes as codes_mod
from clcvision.inspect.detect import defects as defects_mod
from clcvision.inspect.detect import labels as labels_mod
from clcvision.inspect.detect import outline
from clcvision.inspect.detect.base import morph_ellipse, prepare
from clcvision.tools import code as C
from clcvision.tools import text as T
from tests.fixtures.inspect import synth

OLD_LABELS = r'''
def detect_labels(scene: Scene) -> list[dict[str, Any]]:
    gray = scene.crop_gray
    x0, y0 = scene.box[0], scene.box[1]
    h, w = gray.shape[:2]
    if scene.part_mask is not None:            # the background round the part is no paper
        keep = cv2.resize(cv2.dilate(scene.part_mask, np.ones((5, 5), np.uint8)), (w, h),
                          interpolation=cv2.INTER_NEAREST)
        gray = np.where(keep > 0, gray, 0).astype(np.uint8)
    region_area = float(np.count_nonzero(scene.region_mask)) or float(h * w)
    try:
        regions = T.find_labels(gray, min_short_px=10.0, max_labels=MAX_LABELS, aspect=1.15)
    except cv2.error:
        regions = []
    part_area = float(np.count_nonzero(scene.part_mask)) / scene.f ** 2 if scene.part_mask is not None \
        else region_area
    bg_med = None
    if scene.part_mask is not None:
        outside = (cv2.resize(scene.part_mask, (w, h), interpolation=cv2.INTER_NEAREST) == 0) & (scene.region_mask > 0)
        if np.count_nonzero(outside) > 2000:
            bg_med = float(np.median(scene.crop_gray[outside]))
    regions = _not_repeated(regions, part_area)
    out: list[dict[str, Any]] = []
    for reg in regions:
        if not (0 <= reg.cx < w and 0 <= reg.cy < h) or not scene.region_mask[int(reg.cy), int(reg.cx)]:
            continue
        area = reg.length * reg.width
        if area > 0.2 * region_area or reg.width < 8:
            continue
        corners = reg.corners()
        inside = np.zeros((h, w), np.uint8)
        cv2.fillPoly(inside, [np.round(corners).astype(np.int32)], 255)
        grow = rect_polygon(reg.cx, reg.cy, reg.length + 0.5 * reg.width + 8, 1.5 * reg.width + 8, reg.angle)
        ring = np.zeros((h, w), np.uint8)
        cv2.fillPoly(ring, [np.round(grow).astype(np.int32)], 255)
        ring[inside > 0] = 0
        core = cv2.erode(inside, np.ones((3, 3), np.uint8))
        if not core.any() or not ring.any():
            continue
        paper = float(np.percentile(scene.crop_gray[core > 0], 70))
        around = float(np.median(scene.crop_gray[ring > 0]))
        contrast = paper - around
        if contrast < 20.0 or paper < 140.0:
            continue
        if bg_med is not None and abs(float(np.median(scene.crop_gray[core > 0])) - bg_med) < 20.0:
            continue                       # the background seen through a hole, not paper
        if area < 0.0015 * part_area:
            continue
        bgr = scene.crop_bgr[core > 0]
        lab = np.median(bgr_to_lab(bgr), axis=0)
        word = colour_word(lab) if scene.is_color else ("white" if paper > 170 else "light")
        img_corners = corners + np.array([x0, y0])
        cx, cy = reg.cx + x0, reg.cy + y0
        out.append(feature(scene, "label", img_corners, subtype=f"{word} label",
                           confidence=float(min(0.95, 0.55 + contrast / 250.0)),
                           details={"paper": word, "paper_lab": [round(float(v), 1) for v in lab],
                                    "contrast": round(contrast, 1),
                                    "rect": [round(cx, 2), round(cy, 2), round(reg.length, 2), round(reg.width, 2),
                                             round(reg.angle, 2)]}))
    _twins_are_clips(scene, out, part_area)
    return out
'''

OLD_CODES = r'''
def _whole_passes(gray: np.ndarray) -> list[tuple[Any, np.ndarray]]:
    views = [(gray, 1.0), (cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8)).apply(gray), 1.0)]
    if gray.size <= WHOLE_2X_MAX_PX:
        views.append((cv2.resize(gray, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC), 2.0))
    for view, scale in views:
        found = [b for b in zxingcpp.read_barcodes(view, formats=FORMATS, try_invert=True) if b.valid]
        if found:
            return [(b, (C._corners(b) + 0.5) / scale - 0.5) for b in found]
    return []


def detect_codes(scene: Scene) -> list[dict[str, Any]]:
    gray = scene.crop_gray
    x0, y0 = scene.box[0], scene.box[1]
    # a big mosaic is searched at about SEARCH_MAX_PX (15 MP: 2.6 s -> ~1 s); codes on labels are read again from
    # full-resolution label crops (read_on_labels), small loose codes need the full picture's detail anyway
    k = min(1.0, (SEARCH_MAX_PX / float(gray.size)) ** 0.5)
    view = gray if k >= 1.0 else cv2.resize(gray, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
    # the candidate search and the whole-area passes run side by side (zxing-cpp releases the GIL): the whole-area
    # result is used only when no candidate decodes, so the wall time is the slower of the two, not their sum
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="codes") as pool:
        f_whole = pool.submit(_whole_passes, view)
        decoded, how = C.search_codes(view, FORMATS, max_candidates=16, allow_3x=True)
        if not decoded:
            decoded = f_whole.result()
            how = "whole area" if decoded else ""
        else:
            f_whole.cancel()
    if k < 1.0:
        decoded = [(b, (corners + 0.5) / k - 0.5) for b, corners in decoded]
    rmask = scene.region_mask
    out: list[dict[str, Any]] = []
    for b, corners in decoded:
        cx, cy = corners.mean(axis=0)
        if not rmask[int(np.clip(cy, 0, rmask.shape[0] - 1)), int(np.clip(cx, 0, rmask.shape[1] - 1))]:
            continue
        fmt = C._format_name(b.format)
        module = C.module_size(b, corners, gray)
        parsed = parse_code(b.text)
        details = {"format": fmt, "module_px": round(float(module), 2) if module else None, "decode_pass": how,
                   "parsed": parsed, "symbol_version": str((b.extra or {}).get("Version", "")) if isinstance(
                       getattr(b, "extra", None), dict) else ""}
        if module and module < 3.0:
            details["note"] = (f"Read at {module:.1f} px per module: marginal. For a reliable read frame the code at "
                               "4 px per module or more.")
        out.append(feature(scene, "code", corners + np.array([x0, y0]), subtype=fmt, content=b.text,
                           confidence=0.99 if not module or module >= 3.0 else 0.85, details=details))
    out += _unread(scene, gray, decoded)
    return out


def read_on_labels(scene: Scene) -> list[dict[str, Any]]:
    """Codes on labels that the picture-wide search missed, read from full-resolution crops of each label (lane
    PTZREAL: the label code of a 15 MP scour mosaic read from a crop, not from the whole mosaic)."""
    gray = scene.crop_gray
    x0, y0 = scene.box[0], scene.box[1]
    H, W = gray.shape
    out: list[dict[str, Any]] = []
    for lab in scene.labels[:6]:
        poly = np.asarray(lab["polygon"], np.float64)
        if poly.shape[0] < 3 or any(c["content"] and _inside_poly(c["center"], poly) for c in scene.codes):
            continue
        lo, hi = poly.min(axis=0), poly.max(axis=0)
        pad = 0.15 * (hi - lo)
        bx0, by0 = (int(max(0, v)) for v in lo - pad - (x0, y0))
        bx1, by1 = (int(min(m, v)) for v, m in zip(hi + pad - (x0, y0), (W, H), strict=True))
        if bx1 - bx0 < 16 or by1 - by0 < 16:
            continue
        for b, corners in _whole_passes(gray[by0:by1, bx0:bx1]):
            corners = corners + (bx0, by0)
            fmt = C._format_name(b.format)
            module = C.module_size(b, corners, gray)
            out.append(feature(scene, "code", corners + np.array([x0, y0]), subtype=fmt, content=b.text,
                               confidence=0.99 if not module or module >= 3.0 else 0.85,
                               details={"format": fmt, "module_px": round(float(module), 2) if module else None,
                                        "decode_pass": "label crop", "parsed": parse_code(b.text)}))
    return out
'''

OLD_DEFECTS = r'''
def detect_defects(scene: Scene) -> list[dict[str, Any]]:
    if find_defects is None:            # partmap.summarize says so in its hints
        return []
    if scene.polygon and scene.part_mask is None:
        # QA2: with an area drawn but no outline found, marks were counted on the sheet behind the part
        scene.notes.append("Surface marks are looked for only on the part: its outline was not found in the drawn "
                           "area - draw the area closer round the part.")
        return []
    crop = scene.crop_bgr
    h, w = crop.shape[:2]
    part = cv2.resize(scene.part_or_region(), (w, h), interpolation=cv2.INTER_NEAREST)
    excl = cv2.resize(scene.exclusion_work(grow=0.35), (w, h), interpolation=cv2.INTER_NEAREST)
    mask = ((part > 0) & (excl == 0) & (scene.region_mask > 0)).astype(np.uint8) * 255
    # real pictures of glossy parts: glints (and the halo round them) read as spots, and the outline's own shading as
    # scratches - keep the search off saturated pixels and a band along the outline (1 % of the part's size)
    glint = cv2.dilate((cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) >= 245).astype(np.uint8), np.ones((13, 13), np.uint8))
    mask[glint > 0] = 0
    band = int(np.clip(0.01 * max(h, w), 2, 12))
    mask = cv2.erode(mask, np.ones((2 * band + 1, 2 * band + 1), np.uint8))
    kinds = tuple(k for k in (scene.options.get("defect_kinds") or KINDS) if k in KINDS) or KINDS
    ys, xs = np.nonzero(mask)
    if xs.size < 400:
        return []
    bx0, by0, bx1, by1 = int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1
    sub, sub_mask = crop[by0:by1, bx0:bx1], mask[by0:by1, bx0:bx1]
    k = min(1.0, (MAX_PIXELS / float(sub.shape[0] * sub.shape[1])) ** 0.5)
    if k < 1.0:
        size = (max(8, int(round(sub.shape[1] * k))), max(8, int(round(sub.shape[0] * k))))
        sub = cv2.resize(sub, size, interpolation=cv2.INTER_AREA)
        sub_mask = cv2.resize(sub_mask, size, interpolation=cv2.INTER_NEAREST)
    ppm = scene.px_per_mm * k if scene.px_per_mm else None
    found = find_defects(sub, sub_mask, px_per_mm=ppm, sensitivity=scene.sensitivity, kinds=kinds)
    out = []
    off = np.array(scene.box[:2], np.float64) + np.array([bx0, by0], np.float64)
    lab_l = None
    for d in found or []:
        kind = str(d.get("type") or "other")
        if kind not in KINDS:
            kind = "other"
        if kind == "stain":
            if lab_l is None:              # on a dark part a colour difference of a few dE is sensor noise, not a stain
                lab_l = float(np.median(cv2.cvtColor(crop, cv2.COLOR_BGR2LAB)[..., 0][mask > 0])) * 100.0 / 255.0 \
                    if mask.any() else 50.0
            if lab_l < 30.0 and abs(float(d.get("contrast") or 0.0)) < MIN_DARK_STAIN_DE:
                continue
        poly = np.asarray(d.get("polygon") or [], np.float64).reshape(-1, 2)
        if poly.shape[0] < 2:
            x, y, bw, bh = (float(v) for v in d.get("bbox") or (0, 0, 1, 1))
            poly = np.array([[x, y], [x + bw, y], [x + bw, y + bh], [x, y + bh]], np.float64)
        poly = (poly + 0.5) / k - 0.5
        size = (float(d.get("length_px") or 0.0) / k, float(d.get("width_px") or 0.0) / k)
        details = {key: d.get(key) for key in ("length_mm", "contrast") if key in d}
        details.update({key: round(float(d[key]) / k, 1) for key in ("length_px", "width_px") if d.get(key) is not None})
        if d.get("area_px") is not None:
            details["area_px"] = round(float(d["area_px"]) / (k * k), 1)
        if k < 1.0:
            details["searched_at"] = round(k, 3)
        out.append(feature(scene, kind, poly + off, subtype=kind, confidence=float(d.get("score") or 0.5),
                           size=size if size[0] > 0 else None, details=details))
    return out
'''


def _oracle(module, source: str, name: str):
    ns = dict(vars(module))
    exec(compile(source, f"<before SPEED3: {module.__name__}>", "exec"), ns)  # noqa: S102 - the old code, verbatim
    return ns[name]


def _js(v) -> str:
    return json.dumps(v, sort_keys=True, default=repr)


def _scene(img: np.ndarray, region, *, with_mask: bool = True, px_per_mm=None):
    box, poly = partmap._region_polygon(region, img.shape[1], img.shape[0])
    sc = prepare(img, box, poly, px_per_mm, {"read_text": False})
    if with_mask:                       # the outline on a fresh thread, as analyze() runs it
        got: dict = {}
        th = threading.Thread(target=lambda: got.update(seg=outline.segment(sc)))
        th.start()
        th.join()
        sc.part_mask, sc.through, _ = got["seg"]
    return sc


def _unreadable(img: np.ndarray) -> np.ndarray:
    """The label's code smeared: a square busy spot that does not decode (an unread code)."""
    out = img.copy()
    lx, ly, lw, lh = synth.LABEL
    x0, y0, x1, y1 = lx + lw - 140, ly + 20, lx + lw - 10, ly + lh - 20
    patch = out[y0:y1, x0:x1]
    rng = np.random.default_rng(3)
    blocks = (rng.random(((y1 - y0) // 6 + 1, (x1 - x0) // 6 + 1)) > 0.5).astype(np.uint8) * 200 + 20
    blocks = cv2.resize(blocks, None, fx=6, fy=6, interpolation=cv2.INTER_NEAREST)[:y1 - y0, :x1 - x0]
    patch[:] = cv2.GaussianBlur(blocks, (0, 0), 1.2)[..., None]
    return out


@pytest.fixture(scope="module")
def pics():
    stain = synth.make_part(4, part_grey=70)
    cv2.circle(stain, (700, 700), 30, (60, 95, 120), -1, cv2.LINE_AA)
    return [
        (synth.make_part(0), synth.region()),
        (synth.make_part(3, fmt="DataMatrix", shift=(30, -20)), synth.region(shift=(30, -20))),
        (_unreadable(synth.make_part(1, code="")), synth.region()),
        (stain, synth.region()),
        (synth.make_part(2), None),
    ]


# ------------------------------------------------------------------------------------------------ helpers
@pytest.mark.parametrize("k", [41, 51, 65, 91, 121])
def test_morph_ellipse_matches_opencv(k):
    rng = np.random.default_rng(k)
    binary = cv2.morphologyEx(((rng.random((300, 420)) > 0.35) * 255).astype(np.uint8), cv2.MORPH_CLOSE,
                              np.ones((9, 9), np.uint8))
    grey = cv2.GaussianBlur(rng.integers(0, 256, (260, 330), dtype=np.uint8), (0, 0), 3)
    short = binary[:k // 2]                                     # fewer rows than the element
    se = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    for img in (binary, grey, short):
        for op in (cv2.MORPH_OPEN, cv2.MORPH_CLOSE, cv2.MORPH_ERODE, cv2.MORPH_DILATE):
            assert np.array_equal(morph_ellipse(img, k, op), cv2.morphologyEx(img, op, se)), (k, op, img.shape)


def test_morph_ellipse_small_or_odd_input_falls_back():
    img = (np.random.default_rng(0).random((80, 90)) * 255).astype(np.uint8)
    for k in (3, 15, 39):
        se = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
        assert np.array_equal(morph_ellipse(img, k, cv2.MORPH_OPEN), cv2.morphologyEx(img, cv2.MORPH_OPEN, se))
    f = img.astype(np.float32)
    se = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (61, 61))
    assert np.array_equal(morph_ellipse(f, 61, cv2.MORPH_OPEN), cv2.morphologyEx(f, cv2.MORPH_OPEN, se))


def test_median_u8_matches_numpy():
    rng = np.random.default_rng(1)
    for n_on in (1, 2, 3, 1000, 1001, 50_000):
        g = rng.integers(0, 256, (300, 400), dtype=np.uint8)
        g[:100] = 200                                            # many equal values
        m = np.zeros(g.shape, np.uint8)
        m.flat[rng.choice(g.size, n_on, replace=False)] = 255
        assert labels_mod.median_u8(g, m) == float(np.median(g[m > 0])), n_on


def test_find_labels_matches_tools_text(pics):
    crossed = np.full((700, 900), 40, np.uint8)                 # crossing bars: the band search splits the blob
    cv2.rectangle(crossed, (100, 300), (800, 380), 230, -1)
    cv2.rectangle(crossed, (420, 60), (500, 650), 230, -1)
    rot = cv2.boxPoints(((300, 150), (260, 70), 25.0)).astype(np.int32)
    cv2.fillPoly(crossed, [rot], 220)
    greys = [cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) for img, _ in pics] + [crossed]
    for g in greys:
        for kw in ({}, {"min_short_px": 10.0, "max_labels": labels_mod.MAX_LABELS, "aspect": 1.15}):
            assert labels_mod.find_labels(g, **kw) == T.find_labels(g, **kw)


def test_code_candidates_once_and_search_match_tools_code(pics):
    for img, _ in pics:
        g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        blobs = C.code_blobs(g, 24)
        assert blobs[:16] == C.code_blobs(g, 16)
        mine, how = codes_mod._search(g, [(kind, crop) for kind, _, crop in blobs[:16]], True)
        ref, ref_how = C.search_codes(g, codes_mod.FORMATS, max_candidates=16, allow_3x=True)
        assert how == ref_how and [b.text for b, _ in mine] == [b.text for b, _ in ref]
        assert all(np.array_equal(a, b) for (_, a), (_, b) in zip(mine, ref, strict=True))


# ------------------------------------------------------------------------------------------------ detectors
def test_detect_codes_matches_before(pics):
    old = _oracle(codes_mod, OLD_CODES, "detect_codes")
    for img, region in pics:
        sc = _scene(img, region, with_mask=False)
        assert _js(codes_mod.detect_codes(sc)) == _js(old(sc))


def test_detect_codes_on_a_reduced_view_matches_before():
    big = cv2.resize(synth.make_part(0), None, fx=2.0, fy=2.0, interpolation=cv2.INTER_LINEAR)   # 8.3 MP
    sc = _scene(big, None, with_mask=False)
    assert sc.crop_gray.size > codes_mod.SEARCH_MAX_PX
    got = codes_mod.detect_codes(sc)
    assert _js(got) == _js(_oracle(codes_mod, OLD_CODES, "detect_codes")(sc))
    assert any(c["content"] for c in got)


def test_read_on_labels_matches_before(pics):
    old = _oracle(codes_mod, OLD_CODES, "read_on_labels")
    n = 0
    for img, region in pics:
        sc = _scene(img, region)
        sc.labels = [f for f in labels_mod.detect_labels(sc) if f["type"] == "label"]
        sc.codes = []                                          # every label crop is read
        n += len(sc.labels)
        assert _js(codes_mod.read_on_labels(sc)) == _js(old(sc))
    assert n >= 4


def test_detect_labels_matches_before(pics):
    old = _oracle(labels_mod, OLD_LABELS, "detect_labels")
    for img, region in pics:
        for with_mask in (True, False):
            sc = _scene(img, region, with_mask=with_mask)
            assert _js(labels_mod.detect_labels(sc)) == _js(old(sc)), (region, with_mask)


@pytest.mark.skipif(defects_mod.find_defects is None, reason="find_defects not present")
def test_detect_defects_matches_before(pics):
    old = _oracle(defects_mod, OLD_DEFECTS, "detect_defects")
    for img, region in pics:
        sc = _scene(img, region, px_per_mm=4.0)
        sc.codes = codes_mod.detect_codes(sc)
        sc.labels = [f for f in labels_mod.detect_labels(sc) if f["type"] == "label"]
        a, b = defects_mod.detect_defects(copy.copy(sc)), old(copy.copy(sc))
        assert _js(a) == _js(b)


# ------------------------------------------------------------------------------------------------ the whole map
def _no_timings(pm: dict) -> str:
    return _js({k: v for k, v in pm.items() if k != "timings_ms"})


def test_analyze_is_repeatable_from_any_thread(monkeypatch):
    monkeypatch.setattr(partmap, "CACHE", False)
    img, region = synth.make_part(0), synth.region()
    first = partmap.analyze(img, region=region, options={"read_text": False})
    got: dict = {}

    def other():                       # a thread whose OpenCV random generator was used before
        data = np.random.default_rng(0).random((500, 3)).astype(np.float32)
        cv2.kmeans(data, 4, None, (cv2.TERM_CRITERIA_MAX_ITER, 5, 0), 2, cv2.KMEANS_PP_CENTERS)
        got["pm"] = partmap.analyze(img, region=region, options={"read_text": False})

    th = threading.Thread(target=other)
    th.start()
    th.join()
    assert _no_timings(first) == _no_timings(got["pm"])


def test_stage1_cache_gives_the_same_map(monkeypatch):
    img, region = synth.make_part(1), synth.region()
    monkeypatch.setattr(partmap, "CACHE", False)
    sites = [{"id": f"C{i}", "center": list(c), "radius": 30.0} for i, c in enumerate(synth.CLIPS[:2])]
    plain = partmap.analyze(img, region=region, options={"read_text": False})
    with_sites = partmap.analyze(img, region=region, options={"read_text": False, "clip_sites": sites,
                                                               "sensitivity": 0.7})
    monkeypatch.setattr(partmap, "CACHE", True)
    partmap.clear_cache()
    a = partmap.analyze(img, region=region, options={"read_text": False})
    assert "stage1_cached" not in a["timings_ms"]
    a["features"][0]["content"] = "changed by the caller"        # callers may change their map
    a["features"][0]["details"]["x"] = 1
    b = partmap.analyze(img, region=region, options={"read_text": False})
    c = partmap.analyze(img, region=region, options={"read_text": False, "clip_sites": sites, "sensitivity": 0.7})
    assert "stage1_cached" in b["timings_ms"] and "stage1_cached" in c["timings_ms"]
    assert _no_timings(b) == _no_timings(plain)
    assert _no_timings(c) == _no_timings(with_sites)
    other = img.copy()
    other[500, 900] ^= 1                                        # another picture: no reuse
    assert "stage1_cached" not in partmap.analyze(other, region=region, options={"read_text": False})["timings_ms"]
    partmap.clear_cache()
