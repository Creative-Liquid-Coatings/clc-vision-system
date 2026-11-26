"""CAD registration benchmark and regression check (lane SPEED2).

Runs clcvision.cad.register on stored pictures of the rear quarter fascia (fixtures + the reference photo), plus the
two callers that dominate user-visible time (inspect.autoroute.identify and inspect.drawing.cad3d.compare_cad), and
writes poses / overlaps / timings as JSON. --compare <json> checks every pose and score against a saved run.

  python scripts/bench_cad.py --out base.json [--repeat 3] [--profile prof.txt] [--only register|identify|compare]
  python scripts/bench_cad.py --out new.json --compare base.json
"""
from __future__ import annotations

import argparse
import cProfile
import io
import json
import math
import os
import pstats
import sys
import time
from pathlib import Path

ROOT = Path(os.environ.get("CLCV_BENCH_CODE") or Path(__file__).resolve().parents[1])
sys.path.insert(0, str(ROOT))

import cv2

LANE = Path(r"C:\Users\W4-E9\.openclaw\workspace\research\machine-vision\keyence-2026-11-25")
FASCIA = LANE / "drawings" / "neo-quarter-fascia"
FIX = ROOT / "tests" / "fixtures" / "cad"


def _pose(p):
    return {"rvec": [float(v) for v in p.rvec], "tvec": [float(v) for v in p.tvec], "f": float(p.f)}


def pictures():
    out = {}
    for name in ("rh_good", "lh_good"):
        img = cv2.imread(str(FIX / f"{name}.jpg"))
        if img is not None:
            out[name] = img
    ref = cv2.imread(str(FASCIA / "reference_view" / "reference.jpg"))
    if ref is not None:
        out["reference"] = ref
        if ref.shape[1] != 1920:
            out["reference_1080p"] = cv2.resize(ref, (1920, 1080), interpolation=cv2.INTER_CUBIC)
    return out


def run(only: str, repeat: int) -> dict:
    from clcvision.cad.model import CadLibrary
    from clcvision.cad.register import RegistrationError, register, segment_part
    lib = CadLibrary(str(FASCIA / "cad_part_models"))
    rh, lh = lib.get("PT01356769"), lib.get("PT01356768")
    res: dict = {"register": {}, "identify": {}, "compare": {}, "timings": {}}
    pics = pictures()
    for name, img in pics.items():
        h, w = img.shape[:2]
        if only in ("all", "register"):
            # the teach-time box: the whole picture minus a margin (as the tests' box round the part)
            box = (int(0.05 * w), int(0.05 * h), int(0.95 * w), int(0.95 * h))
            seg = segment_part(img, box)
            for model in (rh, lh):
                key = f"{name}/{model.part_number}"
                times = []
                for _ in range(repeat):
                    t = time.perf_counter()
                    try:
                        reg = register(img, model, box, mask=seg)
                        out = {"pose": _pose(reg.pose), "iou": reg.iou, "edge_fit_px": reg.edge_fit_px,
                               "hypotheses": reg.info.get("hypotheses")}
                    except RegistrationError as exc:
                        out = {"error": str(exc)}
                    times.append((time.perf_counter() - t) * 1000.0)
                res["register"][key] = out
                res["timings"]["register/" + key] = times
        if only in ("all", "identify") and name.startswith("reference"):
            from clcvision.inspect import autoroute
            times = []
            for _ in range(repeat):
                t = time.perf_counter()
                try:
                    ident = autoroute.identify(img, lib)
                except autoroute.AutoRouteError as exc:   # lane CADFIX: no drawn area and not sure -> it asks
                    ident = {"needs_area": True, "message": str(exc)}
                times.append((time.perf_counter() - t) * 1000.0)
            ident.pop("timings_ms", None)
            res["identify"][name] = ident
            res["timings"]["identify/" + name] = times
        if only in ("all", "compare") and name.startswith("reference"):
            from clcvision.inspect.drawing.cad3d import compare_cad
            times = []
            for _ in range(repeat):
                t = time.perf_counter()
                rep = compare_cad(img, rh, twin=lh)
                times.append((time.perf_counter() - t) * 1000.0)
            res["compare"][name] = {k: v for k, v in rep.items() if k not in ("timings", "timings_ms")}
            res["timings"]["compare/" + name] = times
            res["timings"]["compare_inner/" + name] = rep.get("timings") or rep.get("timings_ms")
    return res


def _diff(a, b, path, out, tol):
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k in ("ms", "timings", "timings_ms", "timing_ms") or str(k).endswith("_ms"):
                continue                       # run times, not results
            if k not in a or k not in b:
                out.append(f"{path}/{k}: only in {'new' if k in a else 'base'}")
                continue
            _diff(a[k], b[k], f"{path}/{k}", out, tol)
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            out.append(f"{path}: length {len(a)} != {len(b)}")
            return
        for i, (x, y) in enumerate(zip(a, b)):
            _diff(x, y, f"{path}[{i}]", out, tol)
    elif isinstance(a, float) or isinstance(b, float):
        try:
            fa, fb = float(a), float(b)
        except (TypeError, ValueError):
            out.append(f"{path}: {a!r} != {b!r}")
            return
        if not (math.isnan(fa) and math.isnan(fb)) and abs(fa - fb) > tol * max(1.0, abs(fa), abs(fb)):
            out.append(f"{path}: {a!r} != {b!r}")
    elif a != b:
        out.append(f"{path}: {str(a)[:120]!r} != {str(b)[:120]!r}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--only", default="all")
    ap.add_argument("--profile")
    ap.add_argument("--compare")
    ap.add_argument("--tol", type=float, default=1e-9)
    a = ap.parse_args()
    if a.profile:
        pr = cProfile.Profile()
        pr.enable()
        res = run(a.only, a.repeat)
        pr.disable()
        s = io.StringIO()
        pstats.Stats(pr, stream=s).sort_stats("cumulative").print_stats(60)
        Path(a.profile).write_text(s.getvalue(), encoding="utf-8")
    else:
        res = run(a.only, a.repeat)
    Path(a.out).write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    for k, v in res["timings"].items():
        if isinstance(v, list):
            print(f"{k}: median {sorted(v)[len(v) // 2]:.0f} ms  {[round(x) for x in v]}")
        else:
            print(f"{k}: {v}")
    if a.compare:
        base = json.loads(Path(a.compare).read_text(encoding="utf-8"))
        diffs: list[str] = []
        for part in ("register", "identify", "compare"):
            if res[part] or base.get(part):
                _diff(json.loads(json.dumps(res[part], default=str)), base.get(part, {}), part, diffs, a.tol)
        print(f"DIFFERENCES: {len(diffs)}")
        for d in diffs[:40]:
            print("  " + d)
        return 1 if diffs else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
