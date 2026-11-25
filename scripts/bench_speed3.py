"""Lane SPEED3 bench: Identify (automatic program wizard) and the 3D drawing compare on the real fascia pictures.

    python scripts/bench_speed3.py run --code <tree> --out new.json [--pics quick|all] [--runs 3] [--no-start]
    python scripts/bench_speed3.py diff base.json new.json

run: for every picture, autoroute.identify, then compare_cad against the RH drawing with the LH twin; the tree under
test is imported from --code (default: this checkout), so an exported older commit can be measured the same way.
New code: the compare starts from the poses its own Identify found (start_poses), unless --no-start. Before each
timed call the per-picture result caches (register._RESULTS, auto_cad._SHADES) are emptied; the per-model caches
(view templates, mirror axis) are kept warm, as in the running station after its first identify. The first,
untimed call per tree warms them. diff: part number / hand / side of Identify and verdict / hand / side of the
compare must be equal; the compare's outline deviations (max, mean) within 0.2 mm.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from pathlib import Path

B = Path(r"C:\Users\W4-E9\.openclaw\workspace\research\machine-vision\keyence-2026-11-25")
HERE = Path(__file__).resolve().parents[1]
LIB = B / "drawings" / "neo-quarter-fascia" / "cad_part_models"
RH, LH = "PT01356769", "PT01356768"


def pictures(which: str) -> list[dict]:
    sys.path.insert(0, str(B / "lane-map2"))
    from cases import CASES  # noqa: PLC0415 - lane folder module with the drawn areas
    regions = {c["file"]: c["region"] for c in CASES}
    ref = str(B / "drawings" / "neo-quarter-fascia" / "reference_view" / "reference.jpg")
    out = [{"name": "reference", "file": ref, "region": None},
           {"name": "reference+area", "file": ref, "region": regions.get(ref)},
           {"name": "ptzreal-best", "file": str(B / "lane-ptzreal" / "out" / "best-frame.png"), "region": None}]
    if which == "quick":
        return out
    out.append({"name": "ptzreal-mosaic-15MP", "file": str(B / "lane-ptzreal" / "out" / "mosaic.png"), "region": None})
    for f in sorted((B / "lane-hw" / "frames").glob("part-wide*.png")):
        out.append({"name": "hw-" + f.stem[:28], "file": str(f), "region": None})
    for c in CASES:
        if c["file"] != ref:
            out.append({"name": "map2-" + c["name"], "file": c["file"], "region": c["region"]})
    for f in sorted((B / "lane-map" / "real").glob("*/*.png")):
        if str(f) not in regions:
            out.append({"name": "real-" + f.parent.name + "-" + f.stem[-10:], "file": str(f), "region": None})
    for f in ("rh_good.jpg", "lh_good.jpg"):
        out.append({"name": "fixture-" + f, "file": str(HERE / "tests" / "fixtures" / "cad" / f), "region": None})
    return out


def clear_caches() -> None:
    from clcvision.cad import register as reg_mod
    if hasattr(reg_mod, "_RESULTS"):
        reg_mod._RESULTS.clear()
    try:
        from clcvision.inspect import auto_cad
        if hasattr(auto_cad, "_SHADES"):
            auto_cad._SHADES.clear()
    except ImportError:
        pass


def run(args: argparse.Namespace) -> None:
    code = Path(args.code or HERE)
    sys.path.insert(0, str(code))
    import cv2
    from clcvision.cad.model import CadLibrary
    from clcvision.inspect import autoroute
    from clcvision.inspect.drawing import cad3d
    import inspect as pyinspect
    new = "start_poses" in pyinspect.signature(cad3d.compare_cad).parameters
    lib = CadLibrary(LIB)
    rh, lh = lib.get(RH), lib.get(LH)
    res: dict = {"code": str(code), "new": new, "pictures": {}}
    load = _load()
    res["cpu_load_start"] = load
    warmed = False
    for pic in pictures(args.pics):
        img = cv2.imread(pic["file"])
        if img is None:
            continue
        if not warmed:     # model load, view templates, mirror axis: once per process (the station keeps them)
            try:
                autoroute.identify(img, lib)
            except Exception:  # noqa: BLE001
                pass
            warmed = True
        row: dict = {"size": [img.shape[1], img.shape[0]]}
        times, ident = [], None
        for _ in range(args.runs):
            clear_caches()
            t = time.perf_counter()
            try:
                ident = autoroute.identify(img, lib, region=pic["region"])
                err = None
            except Exception as exc:  # noqa: BLE001
                ident, err = None, f"{type(exc).__name__}: {exc}"
            times.append((time.perf_counter() - t) * 1000.0)
        row["identify_ms"] = [round(x) for x in times]
        if ident is None:
            row["identify"] = {"error": err}
        else:
            row["identify"] = {k: ident.get(k) for k in ("part_number", "hand", "side", "decided_by", "confident",
                                                         "iou", "pose", "timings_ms")}
            row["identify"]["alternatives"] = [{k: a.get(k) for k in ("part_number", "iou", "structure", "side")}
                                               for a in ident.get("alternatives") or []]
        starts = None
        if new and ident is not None and not args.no_start:
            starts = {a["part_number"]: {"pose": a["pose"], "source": "the pose Identify found"}
                      for a in ident.get("alternatives") or [] if a.get("pose")}
        times = []
        rep = None
        for _ in range(args.runs):
            clear_caches()
            t = time.perf_counter()
            try:
                kw = {"start_poses": starts} if new else {}
                rep = cad3d.compare_cad(img, rh, twin=lh, region=pic["region"], **kw)
                err = None
            except Exception as exc:  # noqa: BLE001
                rep, err = None, f"{type(exc).__name__}: {exc}"
            times.append((time.perf_counter() - t) * 1000.0)
        row["compare_ms"] = [round(x) for x in times]
        if rep is None:
            row["compare"] = {"error": err}
        else:
            row["compare"] = {"verdict": rep["verdict"], "hand": rep["hand"]["found"], "side": rep["hand"].get("side"),
                              "hand_pn": rep["hand"].get("part_number"), "wrong_hand": rep["hand"].get("wrong_hand"),
                              "confident": rep["hand"].get("confident"), "iou": rep["transform"]["iou"],
                              "max_dev": rep["outline"]["max_dev"], "mean_dev": rep["outline"]["mean_dev"],
                              "segments_out": rep["outline"]["segments_out"],
                              "silhouette": rep.get("silhouette"),
                              "features": [[f.get("name"), f.get("status")] for f in rep.get("features") or []],
                              "start": rep["transform"].get("start"), "timings_ms": rep.get("timings_ms"),
                              "pose": rep["transform"]["pose"]}
        res["pictures"][pic["name"]] = row
        print(pic["name"], "identify", row["identify_ms"], {k: row["identify"].get(k) for k in
                                                            ("part_number", "hand", "side", "error")},
              "| compare", row["compare_ms"], {k: row["compare"].get(k) for k in
                                               ("verdict", "hand", "side", "max_dev", "mean_dev", "error")}, flush=True)
    res["cpu_load_end"] = _load()
    Path(args.out).write_text(json.dumps(res, indent=1), encoding="utf-8")


def run_inspect(args: argparse.Namespace) -> None:
    """The Inspect page: part map -> Identify (3D registration of the part map outline, detect/cadfit) -> Drawing
    tab compare with that part map (new code: starts from Identify's poses)."""
    code = Path(args.code or HERE)
    sys.path.insert(0, str(code))
    import cv2
    from clcvision.cad.model import CadLibrary
    from clcvision.inspect.detect.cadfit import register_hands
    from clcvision.inspect.drawing import cad3d
    from clcvision.inspect.partmap import analyze
    lib = CadLibrary(LIB)
    rh, lh = lib.get(RH), lib.get(LH)
    res: dict = {"code": str(code), "cpu_load_start": _load(), "pictures": {}}
    warmed = False
    for pic in pictures(args.pics):
        img = cv2.imread(pic["file"])
        if img is None:
            continue
        pm = analyze(img, region=pic["region"])
        if not pm.get("outline"):
            continue
        if not warmed:
            register_hands(img, pm, lib, [RH, LH])
            warmed = True
        row: dict = {}
        ts, reg = [], None
        for _ in range(args.runs):
            clear_caches()
            t = time.perf_counter()
            reg = register_hands(img, pm, lib, [RH, LH])
            ts.append((time.perf_counter() - t) * 1000.0)
        row["identify_ms"] = [round(x) for x in ts]
        cands = (reg or {}).get("candidates") or {}
        row["identify"] = {"ok": (reg or {}).get("ok"), "best": (reg or {}).get("best"),
                           "candidates": {pn: {k: c.get(k) for k in ("hand", "iou", "hand_score", "pose")}
                                          for pn, c in cands.items()}, "timings_ms": (reg or {}).get("timings_ms")}
        pm2 = dict(pm)
        pm2["identify"] = {"cad_registration": reg}
        ts, rep, err = [], None, None
        for _ in range(args.runs):
            clear_caches()
            t = time.perf_counter()
            try:
                rep = cad3d.compare_cad(img, rh, twin=lh, region=pic["region"], partmap=pm2)
                err = None
            except Exception as exc:  # noqa: BLE001
                rep, err = None, f"{type(exc).__name__}: {exc}"
            ts.append((time.perf_counter() - t) * 1000.0)
        row["compare_ms"] = [round(x) for x in ts]
        row["compare"] = {"error": err} if rep is None else {
            "verdict": rep["verdict"], "hand": rep["hand"]["found"], "side": rep["hand"].get("side"),
            "confident": rep["hand"].get("confident"), "iou": rep["transform"]["iou"],
            "max_dev": rep["outline"]["max_dev"], "mean_dev": rep["outline"]["mean_dev"],
            "part_source": rep["part"]["source"], "start": rep["transform"].get("start"),
            "timings_ms": rep.get("timings_ms"), "pose": rep["transform"]["pose"]}
        res["pictures"][pic["name"]] = row
        print(pic["name"], "identify(3D)", row["identify_ms"], row["identify"]["best"],
              {pn: (c["hand"], c["iou"]) for pn, c in row["identify"]["candidates"].items()},
              "| compare", row["compare_ms"], {k: row["compare"].get(k) for k in
                                               ("verdict", "hand", "side", "max_dev", "mean_dev", "part_source",
                                                "start", "error")}, flush=True)
    res["cpu_load_end"] = _load()
    Path(args.out).write_text(json.dumps(res, indent=1), encoding="utf-8")


def _load() -> float | None:
    try:
        import subprocess
        out = subprocess.run(["powershell", "-NoProfile", "-Command",
                              "(Get-CimInstance Win32_Processor | Measure-Object -Property LoadPercentage "
                              "-Average).Average"], capture_output=True, text=True, timeout=30)
        return float(out.stdout.strip())
    except Exception:  # noqa: BLE001
        return None


def diff(args: argparse.Namespace) -> None:
    a = json.loads(Path(args.a).read_text(encoding="utf-8"))
    b = json.loads(Path(args.b).read_text(encoding="utf-8"))
    bad = 0
    rows = []
    for name, ra in a["pictures"].items():
        rb = b["pictures"].get(name)
        if rb is None:
            continue
        ia, ib = ra["identify"], rb["identify"]
        same_i = all(ia.get(k) == ib.get(k) for k in ("part_number", "hand", "side")) and \
            bool(ia.get("error")) == bool(ib.get("error"))
        ca, cb = ra["compare"], rb["compare"]
        same_c = all(ca.get(k) == cb.get(k) for k in ("verdict", "hand", "side")) and \
            bool(ca.get("error")) == bool(cb.get("error"))
        dmax = dmean = None
        if not ca.get("error") and not cb.get("error"):
            dmax = round(abs(ca["max_dev"] - cb["max_dev"]), 3)
            dmean = round(abs(ca["mean_dev"] - cb["mean_dev"]), 3)
            same_c = same_c and dmax <= 0.2 and dmean <= 0.2
        bad += (not same_i) + (not same_c)
        med = lambda v: round(statistics.median(v)) if v else None  # noqa: E731
        rows.append(f"{name:34s} identify {'SAME' if same_i else 'DIFF'} {med(ra['identify_ms'])} -> "
                    f"{med(rb['identify_ms'])} ms ({ia.get('part_number') or ia.get('error', '')[:40]} {ia.get('hand')} "
                    f"{ia.get('side')} | {ib.get('part_number') or ib.get('error', '')[:40]} {ib.get('hand')} "
                    f"{ib.get('side')}) ; compare {'SAME' if same_c else 'DIFF'} {med(ra['compare_ms'])} -> "
                    f"{med(rb['compare_ms'])} ms ({ca.get('verdict') or ca.get('error', '')[:40]} {ca.get('hand')} "
                    f"{ca.get('side')} | {cb.get('verdict') or cb.get('error', '')[:40]} {cb.get('hand')} "
                    f"{cb.get('side')}) dmax {dmax} dmean {dmean}")
    print("\n".join(rows))
    print(f"loads: a {a.get('cpu_load_start')}..{a.get('cpu_load_end')} %, b {b.get('cpu_load_start')}.."
          f"{b.get('cpu_load_end')} %")
    print("differences:", bad)


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--code")
    r.add_argument("--out", required=True)
    r.add_argument("--pics", default="all")
    r.add_argument("--runs", type=int, default=1)
    r.add_argument("--no-start", action="store_true")
    i = sub.add_parser("inspect")
    i.add_argument("--code")
    i.add_argument("--out", required=True)
    i.add_argument("--pics", default="quick")
    i.add_argument("--runs", type=int, default=1)
    d = sub.add_parser("diff")
    d.add_argument("a")
    d.add_argument("b")
    args = ap.parse_args()
    os.environ.setdefault("PYTHONHASHSEED", "0")
    {"run": run, "inspect": run_inspect, "diff": diff}[args.cmd](args)


if __name__ == "__main__":
    main()
