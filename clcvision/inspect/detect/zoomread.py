"""Smart zoom ("Zoom in and read", lane MAP2, 2026-11-25): how much closer a code or label must be to read, where
to aim a PTZ camera for it, and merging the close-up's reading back into the part map.

Reading needs about TARGET_PX pixels per code module or per letter stroke (a letter is ~7 strokes tall, so ~28 px
letters - Tesseract's sweet spot; ~4 px per module reads 2-D codes reliably). A PTZ camera gets there by zooming:
the zoom whose focal length is 'factor' x today's (PtzModel.zoom_for_ppd), capped so that the feature still fits in
the middle of the picture. A fixed camera cannot: the answer says how much closer, or which lens.
"""
from __future__ import annotations

from typing import Any

TARGET_PX = 4.0             # px per module / letter stroke for a reliable read
STROKES_PER_LETTER = 7.0
MODULES_GUESS = 20.0        # an unread 2-D code: assume ~20 modules across (a small Data Matrix / QR)
FIT_SHARE = 0.5             # after zooming the feature should span at most half the picture width
READABLE_KINDS = ("code", "label", "text")


def feature_need(pm: dict[str, Any], f: dict[str, Any]) -> dict[str, Any]:
    """{"kind", "now_px", "target_px", "factor", "readable_now", "why"} for a code, label or text feature."""
    d = f.get("details") or {}
    size = [float(v) for v in (f.get("size_px") or [0.0, 0.0])]
    short = max(1.0, min(size)) if size else 1.0
    if f["type"] == "code":
        if d.get("module_px"):
            now = float(d["module_px"])
            why = f"{now:.1f} px per module"
        else:
            now = short / MODULES_GUESS
            why = f"about {now:.1f} px per module (a {short:.0f} px code, ~{MODULES_GUESS:.0f} modules across)"
        kind = "code"
    else:
        chars = [float((t.get("details") or {}).get("char_px") or 0.0) for t in pm.get("features", [])
                 if t["type"] == "text" and _inside(t["center"], f.get("polygon") or [])]
        if f["type"] == "text":
            chars = [float(d.get("char_px") or 0.0)]
        chars = [c for c in chars if c > 0]
        char = max(chars) if chars else 0.12 * short
        now = char / STROKES_PER_LETTER
        why = f"letters about {char:.0f} px tall ({now:.1f} px per stroke)"
        kind = "text"
    factor = TARGET_PX / max(now, 1e-3)
    read = bool(f.get("content"))
    return {"kind": kind, "now_px": round(now, 2), "target_px": TARGET_PX, "factor": round(max(1.0, factor), 2),
            "readable_now": read or factor <= 1.0, "why": why}


def plan_ptz_zoom(model: Any, zoom_now: float | None, factor: float, feature_px: float,
                  frame_w: int) -> dict[str, Any]:
    """The zoom for 'factor' x magnification, capped by the zoom range and by the feature fitting the picture."""
    f0 = float(model.f(zoom_now))
    fit = FIT_SHARE * frame_w / max(1.0, feature_px)
    want = max(1.0, min(factor * 1.15, fit))           # 15 % margin over the minimum
    zoom = float(model.zoom_for_ppd(model.ppd(zoom_now) * want))
    lo, hi = model.zrange()
    zoom = min(max(zoom, lo), hi)
    got = float(model.f(zoom)) / f0
    if got < want * 0.95:
        limited = "zoom range"                          # the lens cannot zoom that far
    elif want < factor:
        limited = "fit"                                 # more zoom would push the feature out of the picture
    else:
        limited = None
    return {"zoom": round(zoom, 1), "factor": round(got, 2), "wanted": round(factor, 2),
            "enough": got >= factor * 0.95, "limited_by": limited}


def fixed_advice(need: dict[str, Any], meta: dict[str, Any] | None = None) -> str:
    k = float(need["factor"])
    what = "module" if need["kind"] == "code" else "letter stroke"
    lens = (meta or {}).get("lens_mm") or ((meta or {}).get("extra") or {}).get("lens_mm")
    lens_txt = (f"a {float(lens) * k:.0f} mm lens instead of {float(lens):.0f} mm" if lens else
                f"a lens with {k:.1f}x the focal length (e.g. 8 mm -> {8 * k:.0f} mm, 12 mm -> {12 * k:.0f} mm)")
    return (f"Too small to read: {need['why']}; reading needs about {need['target_px']:.0f} px per {what}. "
            f"This camera cannot zoom: bring it about {k:.1f}x closer (half the distance gives 2x), or use {lens_txt}.")


def reading_of(pm2: dict[str, Any]) -> dict[str, Any]:
    """What the close-up's part map read: codes (content, format, module px) and label text."""
    codes = [{"content": f["content"], "format": (f.get("details") or {}).get("format"),
              "module_px": (f.get("details") or {}).get("module_px")} for f in pm2.get("features", [])
             if f["type"] == "code" and f.get("content")]
    texts = [f["content"] for f in pm2.get("features", []) if f["type"] == "text" and f.get("content")]
    parts = list((pm2.get("summary") or {}).get("part_numbers") or [])
    return {"codes": codes, "texts": texts, "part_numbers": parts,
            "read": bool(codes or texts), "text": " / ".join([c["content"] for c in codes] + texts)[:300]}


def merge_reading(pm: dict[str, Any], fid: str, reading: dict[str, Any], info: dict[str, Any]) -> dict[str, Any]:
    """Write the close-up's reading into feature fid of the part map (content, details.zoom_read) and the summary."""
    f = next((x for x in pm.get("features", []) if x.get("id") == fid), None)
    if f is None:
        raise KeyError(fid)
    d = f.setdefault("details", {})
    d["zoom_read"] = {**info, "reading": reading}
    if reading.get("read"):
        if f["type"] == "code" and reading["codes"]:
            f["content"] = reading["codes"][0]["content"]
            f["subtype"] = reading["codes"][0].get("format") or f.get("subtype")
            d["format"] = reading["codes"][0].get("format")
            d["module_px_zoomed"] = reading["codes"][0].get("module_px")
        elif reading.get("text"):
            f["content"] = reading["text"]
            d["text"] = reading["text"]
        f["confidence"] = max(float(f.get("confidence") or 0.0), 0.9)
        d["note"] = f"Read from a close-up (capture {info.get('capture_id')}, {info.get('factor', 0):.1f}x closer)."
    s = pm.setdefault("summary", {})
    if reading.get("codes"):
        s["codes"] = sorted(set(list(s.get("codes") or []) + [c["content"] for c in reading["codes"]]))
    if reading.get("texts"):
        s["texts"] = list(dict.fromkeys(list(s.get("texts") or []) + reading["texts"]))
    if reading.get("part_numbers"):
        s["part_numbers"] = sorted(set(list(s.get("part_numbers") or []) + reading["part_numbers"]))
    line = (f"Zoomed in on {fid}: read {reading['text']!r}." if reading.get("read")
            else f"Zoomed in on {fid}: still not readable.")
    s["zoom_reads"] = list(s.get("zoom_reads") or []) + [line]
    return pm


def _inside(pt: Any, poly: Any) -> bool:
    if not poly or len(poly) < 3:
        return False
    x, y = float(pt[0]), float(pt[1])
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / ((y2 - y1) or 1e-12):
            inside = not inside
    return inside


def crop_box(center: tuple[float, float], feature_px: float, factor: float, size: tuple[int, int]) -> list[list[float]]:
    """The area of the close-up to analyse: the feature grown 1.8x round the picture centre where it now sits."""
    w, h = size
    half = max(40.0, 0.9 * feature_px * factor)
    cx, cy = center
    x0, y0 = max(0.0, cx - half), max(0.0, cy - half)
    x1, y1 = min(w - 1.0, cx + half), min(h - 1.0, cy + half)
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]

