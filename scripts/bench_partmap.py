"""Part-map speed bench and regression check (lane SPEED3, 2026-11-25).

Runs clcvision.inspect.partmap.analyze() on stored real pictures (the lane MAP2 cases with their drawn areas, the
reference photo without an area, the 15 MP scour mosaic) and saves, per case, the median time and the part map.
--compare checks a run against a saved one with the part-map rules of lane SPEED3:
  same features (type, subtype, content), centres within 2 px, sizes within 3 % (or 1 px for tiny sizes),
  same summary counts and text, same outline within 2 px (symmetric distance between the two outlines).

    python scripts/bench_partmap.py --runs 3 --out after.json [--compare before.json]
    python scripts/bench_partmap.py --code <other checkout> --out before.json     # old code (sys.path first)
    python scripts/bench_partmap.py --only-compare before.json after.json
    python scripts/bench_partmap.py --ab <other checkout> --runs 3 --out ab.json   # interleaved A/B, then compare
    python scripts/bench_partmap.py --profile --case clip-tower-1                   # cProfile of one case

Tesseract is excluded (options read_text False) unless --read-text. Pictures are not part of the repository: the
case list comes from --cases-file (a cases.py with CASES = [{name, file, region}, ...]) and --mosaic (a picture with
<name>-polygon.json next to it); missing files are skipped.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
import os
import statistics
import sys
import time

LANE = r"C:\Users\W4-E9\.openclaw\workspace\research\machine-vision\keyence-2026-11-25"
DEF_CASES = os.path.join(LANE, "lane-map2", "cases.py")
DEF_MOSAIC = os.path.join(LANE, "lane-ptzreal", "out", "mosaic.png")
DEF_REFERENCE = os.path.join(LANE, "drawings", "neo-quarter-fascia", "reference_view", "reference.jpg")


def load_cases(cases_file: str, mosaic: str, reference: str) -> list[dict]:
    out: list[dict] = []
    if cases_file and os.path.exists(cases_file):
        spec = importlib.util.spec_from_file_location("_pm_cases", cases_file)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
        for c in mod.CASES:
            out.append({"name": c["name"], "file": c["file"], "region": c["region"], "px_per_mm": None})
    if reference and os.path.exists(reference):
        out.append({"name": "reference-whole", "file": reference, "region": None, "px_per_mm": None})
    if mosaic and os.path.exists(mosaic):
        poly_file = os.path.splitext(mosaic)[0] + "-polygon.json"
        poly = None
        if os.path.exists(poly_file):
            with open(poly_file, encoding="utf-8") as fh:
                poly = json.load(fh)
            if isinstance(poly, dict):
                poly = poly.get("polygon") or poly.get("mosaic_polygon")
        out.append({"name": "mosaic", "file": mosaic, "region": poly, "px_per_mm": 7.98})
    return [c for c in out if os.path.exists(c["file"])]


def slim(pm: dict) -> dict:
    """What the regression compares (plus the timings, which compare ignores)."""
    return {"features": [{k: f.get(k) for k in ("id", "type", "subtype", "content", "center", "size_px", "angle",
                                                 "confidence", "polygon", "details")} for f in pm["features"]],
            "outline": pm.get("outline"), "summary": pm.get("summary"), "clip_sites": pm.get("clip_sites"),
            "timings_ms": pm.get("timings_ms")}


def run(args: argparse.Namespace) -> dict:
    root = os.path.abspath(args.code) if args.code else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sys.path.insert(0, root)
    import cv2

    from clcvision.inspect import partmap
    if hasattr(partmap, "CACHE"):               # the stage-1 cache (lane SPEED3) would make runs 2..N repeats
        partmap.CACHE = bool(args.cache)
    cases = load_cases(args.cases_file, args.mosaic, args.reference)
    if args.case:
        cases = [c for c in cases if c["name"] in args.case]
    opts = {"read_text": bool(args.read_text)}
    result = {"code": os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(partmap.__file__)))),
              "runs": args.runs, "read_text": bool(args.read_text), "cases": {}}
    images = {c["name"]: cv2.imread(c["file"], cv2.IMREAD_UNCHANGED) for c in cases}
    if cases:                                   # warm-up: imports, zxing / OpenCV first-call costs
        c = cases[0]
        partmap.analyze(images[c["name"]], region=c["region"], px_per_mm=c["px_per_mm"], options=dict(opts))
    if args.serve:                              # one analyze per case name read from stdin, one JSON line back
        for line in sys.stdin:
            name = line.strip()
            c = next((c for c in cases if c["name"] == name), None)
            if c is None:
                print(json.dumps({"name": name, "error": "unknown case"}), flush=True)
                continue
            t, cpu = time.perf_counter(), time.process_time()
            pm = partmap.analyze(images[name], region=c["region"], px_per_mm=c["px_per_mm"], options=dict(opts))
            ms = (time.perf_counter() - t) * 1000.0
            cpu = (time.process_time() - cpu) * 1000.0
            print(json.dumps({"name": name, "ms": round(ms, 1), "cpu_ms": round(cpu, 1), "size": [int(images[name].shape[1]),
                                                                         int(images[name].shape[0])],
                              "pm": slim(pm)}), flush=True)
        return result
    if args.profile:
        import cProfile
        import io
        import pstats
        for c in cases:
            pr = cProfile.Profile()
            pr.enable()
            partmap.analyze(images[c["name"]], region=c["region"], px_per_mm=c["px_per_mm"], options=dict(opts))
            pr.disable()
            s = io.StringIO()
            pstats.Stats(pr, stream=s).sort_stats(args.sort).print_stats(args.top)
            print("=" * 30, c["name"])
            print(s.getvalue())
        return result
    for c in cases:
        img = images[c["name"]]
        if hasattr(partmap, "clear_cache"):
            partmap.clear_cache()               # with --cache: run 1 maps the picture, runs 2..N are repeats
        times, cpus, pm = [], [], None
        for _ in range(args.runs):
            t, cpu = time.perf_counter(), time.process_time()
            pm = partmap.analyze(img, region=c["region"], px_per_mm=c["px_per_mm"], options=dict(opts))
            times.append((time.perf_counter() - t) * 1000.0)
            cpus.append((time.process_time() - cpu) * 1000.0)
        med = statistics.median(times)
        result["cases"][c["name"]] = {"ms": round(med, 1), "all_ms": [round(t, 1) for t in times],
                                      "cpu_ms": round(statistics.median(cpus), 1),
                                      "size": [int(img.shape[1]), int(img.shape[0])], "pm": slim(pm)}
        print(f"{c['name']:16s} {med:8.1f} ms  {[round(t) for t in times]}  cpu {statistics.median(cpus):7.0f} ms  "
              f"{pm['summary']['text'][:80]}", flush=True)
    return result


def ab(args: argparse.Namespace) -> tuple[dict, dict]:
    """Interleaved A/B: two serving processes (the other checkout = before, this one = after) take turns on the same
    case, alternating which goes first, so both see the same load."""
    import subprocess
    here = os.path.abspath(__file__)
    common = ["--cases-file", args.cases_file, "--mosaic", args.mosaic, "--reference", args.reference]
    if args.read_text:
        common.append("--read-text")
    for c in args.case or []:
        common += ["--case", c]
    procs = {"before": subprocess.Popen([sys.executable, here, "--serve", "--code", os.path.abspath(args.ab)] + common,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True),
             "after": subprocess.Popen([sys.executable, here, "--serve"] + common, stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, text=True)}
    names = [c["name"] for c in load_cases(args.cases_file, args.mosaic, args.reference)
             if not args.case or c["name"] in args.case]
    out = {k: {"code": args.ab if k == "before" else "this", "runs": args.runs, "read_text": bool(args.read_text),
               "cases": {}} for k in procs}
    try:
        for name in names:
            got: dict[str, list[dict]] = {"before": [], "after": []}
            for r in range(args.runs):
                for k in (("before", "after") if r % 2 == 0 else ("after", "before")):
                    procs[k].stdin.write(name + "\n")
                    procs[k].stdin.flush()
                    got[k].append(json.loads(procs[k].stdout.readline()))
            for k in procs:
                times = [g["ms"] for g in got[k]]
                out[k]["cases"][name] = {"ms": round(statistics.median(times), 1), "all_ms": times,
                                         "cpu_ms": round(statistics.median([g["cpu_ms"] for g in got[k]]), 1),
                                         "size": got[k][-1]["size"], "pm": got[k][-1]["pm"]}
            cb, ca = out["before"]["cases"][name], out["after"]["cases"][name]
            print(f"{name:16s} before {cb['ms']:8.1f} ms {[round(t) for t in cb['all_ms']]} cpu {cb['cpu_ms']:6.0f}   "
                  f"after {ca['ms']:8.1f} ms {[round(t) for t in ca['all_ms']]} cpu {ca['cpu_ms']:6.0f}", flush=True)
    finally:
        for p in procs.values():
            p.stdin.close()
            p.wait(timeout=60)
    return out["before"], out["after"]


# ------------------------------------------------------------------------------------------------ compare
def _rel(a: float, b: float, tol: float, floor: float = 1.0) -> bool:
    return abs(a - b) <= max(floor, tol * max(abs(a), abs(b)))


def _dense(poly: list) -> list[tuple[float, float]]:
    pts = [(float(x), float(y)) for x, y in poly]
    out = []
    for i, p in enumerate(pts):
        q = pts[(i + 1) % len(pts)]
        n = max(1, math.ceil(math.hypot(q[0] - p[0], q[1] - p[1])))
        out += [(p[0] + (q[0] - p[0]) * t / n, p[1] + (q[1] - p[1]) * t / n) for t in range(n)]
    return out


def outline_distance(a: list | None, b: list | None) -> float:
    """Symmetric (Hausdorff) distance in px between two closed outlines (every px along one to the other's line)."""
    if a is None or b is None:
        return 0.0 if a is None and b is None else float("inf")
    import cv2
    import numpy as np
    A = np.asarray(a, np.float32).reshape(-1, 1, 2)
    B = np.asarray(b, np.float32).reshape(-1, 1, 2)
    da = max(abs(cv2.pointPolygonTest(B, p, True)) for p in _dense(a))
    db = max(abs(cv2.pointPolygonTest(A, p, True)) for p in _dense(b))
    return float(max(da, db))


def compare_pm(a: dict, b: dict, centre_px: float = 2.0, size_rel: float = 0.03, outline_px: float = 2.0) -> list[str]:
    """Differences between two slim part maps (a = before, b = after); empty when they agree."""
    diffs: list[str] = []
    fa, fb = list(a["features"]), list(b["features"])
    used: set[int] = set()
    for f in fa:
        best, bd = None, None
        for j, g in enumerate(fb):
            if j in used or g["type"] != f["type"] or g["subtype"] != f["subtype"] or g["content"] != f["content"]:
                continue
            d = math.hypot(g["center"][0] - f["center"][0], g["center"][1] - f["center"][1])
            if bd is None or d < bd:
                best, bd = j, d
        if best is None or bd > centre_px:
            diffs.append(f"missing after: {f['id']} {f['type']}/{f['subtype']} {f['content']!r} at {f['center']}"
                         + (f" (nearest same kind {bd:.2f} px away)" if bd is not None else ""))
            continue
        used.add(best)
        g = fb[best]
        if not all(_rel(x, y, size_rel) for x, y in zip(f["size_px"], g["size_px"], strict=True)):
            diffs.append(f"size: {f['id']} {f['type']} {f['size_px']} -> {g['size_px']}")
    for j, g in enumerate(fb):
        if j not in used:
            diffs.append(f"extra after: {g['id']} {g['type']}/{g['subtype']} {g['content']!r} at {g['center']}")
    sa, sb = a.get("summary") or {}, b.get("summary") or {}
    for key in ("counts", "confident", "text", "codes", "texts", "part_numbers", "hints", "notes", "errors"):
        if sa.get(key) != sb.get(key):
            diffs.append(f"summary.{key}: {sa.get(key)!r} -> {sb.get(key)!r}")
    if (sa.get("part_colour") or {}).get("content") != (sb.get("part_colour") or {}).get("content"):
        diffs.append("summary.part_colour changed")
    pa, pb = sa.get("part"), sb.get("part")
    if (pa is None) != (pb is None):
        diffs.append("summary.part presence changed")
    elif pa and not (_rel(pa["area_px"], pb["area_px"], size_rel) and all(
            _rel(x, y, size_rel) for x, y in zip(pa["size_px"], pb["size_px"], strict=True))):
        diffs.append(f"summary.part size {pa['size_px']} {pa['area_px']} -> {pb['size_px']} {pb['area_px']}")
    d = outline_distance(a.get("outline"), b.get("outline"))
    if d > outline_px:
        diffs.append(f"outline differs by {d:.2f} px")
    if a.get("clip_sites") != b.get("clip_sites"):
        diffs.append("clip_sites differ")
    return diffs


def _exact(a: dict, b: dict) -> bool:
    return json.dumps({k: v for k, v in a.items() if k != "timings_ms"}, sort_keys=True) == \
        json.dumps({k: v for k, v in b.items() if k != "timings_ms"}, sort_keys=True)


def compare(before: dict, after: dict) -> tuple[int, int, list[str]]:
    lines, n_sets, n_diff = [], 0, 0
    for name, ca in before["cases"].items():
        cb = after["cases"].get(name)
        if cb is None:
            lines.append(f"{name}: not in the after run")
            continue
        n_sets += 1
        diffs = compare_pm(ca["pm"], cb["pm"])
        n_diff += len(diffs)
        cpu = f" (cpu {ca['cpu_ms']:.0f} -> {cb['cpu_ms']:.0f} ms)" if "cpu_ms" in ca and "cpu_ms" in cb else ""
        lines.append(f"{name}: {ca['ms']:.0f} -> {cb['ms']:.0f} ms{cpu}, {len(diffs)} differences"
                     + (" (part map bit-identical)" if _exact(ca["pm"], cb["pm"]) else ""))
        lines += ["    " + d for d in diffs]
    return n_sets, n_diff, lines


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--code", help="checkout to import clcvision from (default: this one)")
    ap.add_argument("--cases-file", default=os.environ.get("CLCV_PARTMAP_CASES", DEF_CASES))
    ap.add_argument("--mosaic", default=DEF_MOSAIC)
    ap.add_argument("--reference", default=DEF_REFERENCE)
    ap.add_argument("--case", action="append", help="only this case (repeatable)")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--read-text", action="store_true", help="include Tesseract (excluded by default)")
    ap.add_argument("--cache", action="store_true", help="keep the stage-1 cache on (runs 2..N are repeats)")
    ap.add_argument("--out", help="save the run (JSON)")
    ap.add_argument("--compare", help="saved run to compare with (before)")
    ap.add_argument("--only-compare", nargs=2, metavar=("BEFORE", "AFTER"), help="compare two saved runs")
    ap.add_argument("--ab", metavar="BEFORE_CODE", help="interleaved A/B against another checkout (before)")
    ap.add_argument("--serve", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--profile", action="store_true")
    ap.add_argument("--sort", default="cumulative")
    ap.add_argument("--top", type=int, default=40)
    args = ap.parse_args()
    if args.only_compare:
        with open(args.only_compare[0], encoding="utf-8") as fh:
            before = json.load(fh)
        with open(args.only_compare[1], encoding="utf-8") as fh:
            after = json.load(fh)
    elif args.ab:
        before, after = ab(args)
        if args.out:
            with open(args.out, "w", encoding="utf-8") as fh:
                json.dump({"before": before, "after": after}, fh, indent=1)
    else:
        after = json.loads(json.dumps(run(args)))
        if args.out:
            with open(args.out, "w", encoding="utf-8") as fh:
                json.dump(after, fh, indent=1)
        if not args.compare:
            return 0
        with open(args.compare, encoding="utf-8") as fh:
            before = json.load(fh)
    n_sets, n_diff, lines = compare(before, after)
    print("\n".join(lines))
    print(f"SETS: {n_sets}  DIFFERENCES: {n_diff}")
    return 1 if n_diff else 0


if __name__ == "__main__":
    sys.exit(main())
