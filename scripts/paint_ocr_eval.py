"""Offline evaluation of color.paint and text.read on the original station's real captures (lane PAINT-OCR).

Run from the worktree root:  python scripts/paint_ocr_eval.py [--assets <neo-assets folder>]
Read-only: it opens sample images and writes nothing. Prints a plain-text report (see LANE-REPORT.md).

Spots: each capture's JSON holds the original's measured paint regions (advanced_inspection_json.color.regions_pct).
They stand in for the fixtured spots a new-station program would carry, so both stations measure the same pixels.
"""
from __future__ import annotations

import argparse
import glob
import json
import math
import os
import sys
import time
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from clcvision.model.geometry import Pose2D  # noqa: E402
from clcvision.model.program import ROISpec, ToolSpec  # noqa: E402
from clcvision.tools.base import ToolContext, create  # noqa: E402
from clcvision.tools.paint import catalogue_json, default_catalogue, linear_bgr, teach_entry  # noqa: E402

HALF_DOME = "2026-11-09_21-30-44_IMAGE-C517FB34F8_REC"
REF_BOX = (1600, 200, 1800, 400)      # wood drawer beside the part: matt and never clipped in these captures
LABEL_IMAGE = r"C:\Users\W4-E9\.openclaw\workspace\research\machine-vision\p2c\shots\black-label-z14000.png"


def captures(root: str) -> list[dict]:
    out = []
    for jf in sorted(glob.glob(os.path.join(root, "samples", "*", "*", "*.json"))):
        with open(jf, encoding="utf-8") as fh:
            row = json.load(fh)
        adv = row.get("advanced_inspection_json")
        adv = json.loads(adv) if isinstance(adv, str) else (adv or {})
        colour = (adv or {}).get("color") or {}
        regions = colour.get("regions_pct") or []
        if not regions:
            continue
        out.append({"recipe": Path(jf).parts[-3], "verdict": Path(jf).parts[-2], "id": Path(jf).stem[:8],
                    "image": jf[:-5] + ".jpg", "recorded": colour.get("observed_code") or colour.get("code"),
                    "regions": regions, "orig_conf": colour.get("catalog_confidence")})
    return out


def spots_px(regions: list, w: int, h: int) -> tuple[list[float], float]:
    flat, radii = [], []
    for poly in regions:
        p = np.asarray(poly, np.float64) * [w / 100.0, h / 100.0]
        flat += [float(p[:, 0].mean()), float(p[:, 1].mean())]
        area = abs(float(cv2.contourArea(p.astype(np.float32))))
        radii.append(max(3.0, math.sqrt(area / math.pi)))
    return flat, float(np.median(radii))


def run(image: np.ndarray, flat: list[float], radius: float, catalogue: dict, **params) -> tuple[object, float]:
    xs, ys = flat[0::2], flat[1::2]
    pad = radius + 4
    roi = ROISpec(shape="rect", cx=(min(xs) + max(xs)) / 2, cy=(min(ys) + max(ys)) / 2,
                  w=max(xs) - min(xs) + 2 * pad, h=max(ys) - min(ys) + 2 * pad)
    spec = ToolSpec(id="paint", type="color.paint", fixture=None, roi=roi,
                    params={"spots": flat, "spot_radius_mm": radius, "check": "report", "min_spots": 1, **params})
    ctx = ToolContext(image=image, spec=spec, pose=Pose2D.identity(1.0), px_per_mm=1.0,
                      resources={"paints": catalogue})
    t = time.perf_counter()
    res = create(spec).run(ctx)
    return res, (time.perf_counter() - t) * 1000.0


def spot_lab(image: np.ndarray, flat: list[float], radius: float) -> np.ndarray:
    res, _ = run(image, flat, radius, catalogue_json(default_catalogue()))
    return np.array([res.values["L"], res.values["a"], res.values["b"]], np.float64)


def shift(image: np.ndarray, gains_bgr: tuple[float, float, float]) -> np.ndarray:
    """Per-channel gains in linear light (brightness: all equal; colour temperature: blue vs red)."""
    lin = linear_bgr(image) * np.asarray(gains_bgr, np.float32)
    srgb = np.where(lin <= 0.0031308, 12.92 * lin, 1.055 * np.power(np.clip(lin, 0, 1), 1 / 2.4) - 0.055)
    return np.clip(srgb * 255.0 + 0.5, 0, 255).astype(np.uint8)


def ref_lab(image: np.ndarray) -> list[float]:
    from clcvision.tools.paint import linear_to_lab
    x0, y0, x1, y1 = REF_BOX
    px = image[y0:y1, x0:x1].reshape(-1, 3)
    return [float(v) for v in linear_to_lab(np.median(linear_bgr(px), axis=0)[None, :])[0]]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--assets", default=r"C:\Users\W4-E9\code\neo-assets")
    args = ap.parse_args()
    caps = captures(args.assets)
    images = {c["id"]: cv2.imread(c["image"]) for c in caps}
    geo = {c["id"]: spots_px(c["regions"], images[c["id"]].shape[1], images[c["id"]].shape[0]) for c in caps}
    labs = {c["id"]: spot_lab(images[c["id"]], *geo[c["id"]]) for c in caps}
    hd_good = [c for c in caps if c["recipe"] == HALF_DOME and c["verdict"] == "good"]
    nominal = default_catalogue()

    def taught(exclude: str | None = None):
        entries, _ = teach_entry(nominal, "Half Dome", np.stack([labs[c["id"]] for c in hd_good if c["id"] != exclude]),
                                 "A9E")
        return catalogue_json(entries)

    print("== 1. Half Dome good captures, leave-one-out (taught from the other good captures) ==")
    hits, times = 0, []
    for c in hd_good:
        res, ms = run(images[c["id"]], *geo[c["id"]], taught(c["id"]))
        times.append(ms)
        v = res.values
        hits += v.get("paint") == "Half Dome"
        print(f"  {c['id']} L*a*b* {labs[c['id']].round(1).tolist()} -> {v.get('paint')} de {v.get('de', 0):.1f} "
              f"margin {v.get('margin') or 0:.1f} conf {v.get('confidence') or 0:.2f}  (original: {c['recorded']} "
              f"conf {c['orig_conf']})")
    print(f"  Half Dome identified: {hits}/{len(hd_good)}; tool time median {np.median(times):.1f} ms, "
          f"max {max(times):.1f} ms")

    print("== 2. Nominal catalogue only (nothing taught on this camera) ==")
    nom = catalogue_json(nominal)
    calls: dict[str, int] = {}
    for c in hd_good:
        v = run(images[c["id"]], *geo[c["id"]], nom)[0].values
        calls[str(v.get("paint"))] = calls.get(str(v.get("paint")), 0) + 1
    print(f"  Half Dome good captures -> {calls}")

    full = taught()
    hd_entry = next(e for e in full["entries"] if e["name"] == "Half Dome")
    print(f"== 3. All captures with recorded spots; Half Dome taught from all {len(hd_good)} good captures "
          f"(tolerance {hd_entry['tolerance']:.1f} dE00 - wide: RH, LH and one over-exposed capture) ==")
    for c in caps:
        if c in hd_good:
            continue
        v = run(images[c["id"]], *geo[c["id"]], full)[0].values
        print(f"  {c['recipe'][:24]:24s} {c['verdict']:4s} {c['id']} recorded {c['recorded']!s:5s} -> "
              f"{v.get('paint')!s:13s} de {v.get('de') or 0:5.1f} conf {v.get('confidence') or 0:.2f} "
              f"Lab {labs[c['id']].round(1).tolist()}")

    fg = next(c for c in caps if c["recipe"].startswith("Fender_LH_Forest_Green"))
    lh = [c for c in hd_good if labs[c["id"]][0] < 45]
    both, rep = teach_entry([type(e)(**e.__dict__) for e in nominal], "Half Dome", np.stack([labs[c["id"]] for c in lh]),
                            "A9E")
    both, rep = teach_entry(both, "Forest Green", labs[fg["id"]][None, :], "5AW")
    print("== 3b. Forest Green taught from its one capture, Half Dome from the two LH captures ==")
    for w in rep["warnings"]:
        print("  teach warning:", w)
    for c in lh + [fg]:
        v = run(images[c["id"]], *geo[c["id"]], catalogue_json(both))[0].values
        print(f"  {c['id']} recorded {c['recorded']} -> {v.get('paint')} (nearest dE00 {v.get('de') or 0:.1f}, "
              f"margin {v.get('margin') or 0:.1f}, conf {v.get('confidence') or 0:.2f})")

    print("== 4. Synthetic lighting shifts (Half Dome taught from the 11 standard RH captures, tight tolerance) ==")
    std = [c for c in hd_good if 50 < labs[c["id"]][0] < 65]
    side = REF_BOX
    white_roi = [(side[0] + side[2]) / 2, (side[1] + side[3]) / 2, side[2] - side[0], side[3] - side[1]]
    white = [round(float(v), 3) for v in np.median(np.array([ref_lab(images[c["id"]]) for c in std]), axis=0)]
    plain_cat, plain_rep = teach_entry(nominal, "Half Dome", np.stack([labs[c["id"]] for c in std]), "A9E")
    corrected = []
    for c in std:
        v = run(images[c["id"]], *geo[c["id"]], catalogue_json(nominal), white_roi=white_roi, white_lab=white)[0].values
        corrected.append([v["L"], v["a"], v["b"]])
    ref_cat, ref_rep = teach_entry(nominal, "Half Dome", np.array(corrected), "A9E")
    print(f"  taught tolerance: plain {plain_rep['tolerance']:.1f} dE00, with reference patch "
          f"{ref_rep['tolerance']:.1f} dE00 (reference patch: matt wood drawer {REF_BOX}, L*a*b* {white})")
    shifts = {"none": (1, 1, 1), "brightness -20%": (0.8, 0.8, 0.8), "brightness +20%": (1.2, 1.2, 1.2),
              "cooler (blue +15%, red -13%)": (1.15, 1.0, 0.87), "warmer (blue -13%, red +15%)": (0.87, 1.0, 1.15)}
    for label, gains in shifts.items():
        rows = {"plain": [0, []], "ref": [0, []]}
        for c in std:
            img = shift(images[c["id"]], gains)
            flat, radius = geo[c["id"]]
            for mode, cat, extra in (("plain", plain_cat, {}),
                                     ("ref", ref_cat, {"white_roi": white_roi, "white_lab": white})):
                v = run(img, flat, radius, catalogue_json(cat), **extra)[0].values
                rows[mode][0] += v.get("paint") == "Half Dome"
                rows[mode][1].append(v.get("de") if v.get("de") is not None else float("nan"))
        print(f"  {label:30s} plain {rows['plain'][0]}/{len(std)} (median dE00 {np.nanmedian(rows['plain'][1]):.1f}, "
              f"max {np.nanmax(rows['plain'][1]):.1f})   with reference patch {rows['ref'][0]}/{len(std)} "
              f"(median {np.nanmedian(rows['ref'][1]):.1f}, max {np.nanmax(rows['ref'][1]):.1f})")

    print("== 5. text.read on the black arch panel label close-up ==")
    if os.path.isfile(LABEL_IMAGE):
        img = cv2.imread(LABEL_IMAGE)
        spec = ToolSpec(id="t", type="text.read", fixture=None,
                        roi=ROISpec(shape="rect", cx=959.5, cy=539.5, w=1920, h=1080),
                        params={"search": "labels", "charset": "dates", "pattern": "date_time"})
        for _ in range(3):
            t = time.perf_counter()
            res = create(spec).run(ToolContext(image=img, spec=spec, pose=Pose2D.identity(1.0), px_per_mm=1.0))
            ms = (time.perf_counter() - t) * 1000.0
            print(f"  {res.status.name} latest {res.values.get('latest')!r} complete {res.values.get('latest_complete')}"
                  f" texts {res.values.get('texts')!r} - {ms:.0f} ms (OCR call {res.values.get('ocr_ms', 0):.0f} ms)")


if __name__ == "__main__":
    main()
