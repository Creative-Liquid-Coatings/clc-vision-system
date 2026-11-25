"""Offline speed + regression harness for the inspection engine (lane SPEED, 2026-11-25).

Runs stored programs on stored pictures through the real engine (clcvision.engine.execute) and writes, per
picture set, every tool's status / reason / message / values / pose / overlays plus per-tool timings. A second run
with --compare checks that nothing a tool reports changed (floats within 1e-6 relative) and prints the times.

Data folder layout (a read-only COPY of a station data folder, never the live one):
  <data>/clcvision.db          programs (the manifest's revision, else the latest revision of the number)
  <data>/manifest.json         [{"id", "program", "revision", "images": {role: file name}}]
  <data>/evidence/<file>.png   the pictures
Extra program/picture sets (synthetic 4K setup programs) can be given with --set <program.json>=<role>:<png>,...

  python scripts/bench_engine.py --data <dir> --out base.json                       # record
  python scripts/bench_engine.py --data <dir> --out new.json --compare base.json    # check + timings
  python scripts/bench_engine.py --data <dir> --profile prof.txt --programs 12      # cProfile, top functions
"""
from __future__ import annotations

import argparse
import cProfile
import io
import json
import math
import os
import pstats
import sqlite3
import statistics
import sys
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
CODE = Path(os.environ.get("CLCV_BENCH_CODE") or ROOT)     # another checkout's code (before/after runs)
if str(CODE) not in sys.path:
    sys.path.insert(0, str(CODE))

from clcvision import engine  # noqa: E402
from clcvision.model.program import Program  # noqa: E402

REL_TOL = 1e-6
TIMING_KEYS = frozenset({"ocr_ms", "ms"})     # tool values that are wall-clock times, not measurements


def drop_timings(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: drop_timings(v) for k, v in value.items() if k not in TIMING_KEYS}
    if isinstance(value, list):
        return [drop_timings(v) for v in value]
    return value


def load_programs(db: Path) -> dict[tuple[int, int], Program]:
    con = sqlite3.connect(str(db))
    try:
        rows = con.execute("SELECT number, revision, json FROM programs").fetchall()
    finally:
        con.close()
    return {(int(n), int(r)): Program.model_validate_json(js) for n, r, js in rows}


def read_image(path: Path) -> np.ndarray:
    img = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    if img is None:
        raise FileNotFoundError(path)
    return img


def cases_from_data(data: Path, programs_filter: set[int] | None) -> list[dict[str, Any]]:
    manifest = json.loads((data / "manifest.json").read_text(encoding="utf-8"))
    progs = load_programs(data / "clcvision.db")
    out = []
    for m in manifest:
        if programs_filter and int(m["program"]) not in programs_filter:
            continue
        key = (int(m["program"]), int(m.get("revision") or 1))
        prog = progs.get(key) or max((p for k, p in progs.items() if k[0] == key[0]), key=lambda p: p.revision)
        out.append({"name": f"r{m['id']}", "program": prog,
                    "images": {role: data / "evidence" / f for role, f in m["images"].items()}})
    return out


def cases_from_sets(specs: list[str]) -> list[dict[str, Any]]:
    out = []
    for spec in specs:
        prog_path, _, imgs = spec.partition("=")
        prog = Program.model_validate_json(Path(prog_path).read_text(encoding="utf-8"))
        images = {}
        for part in imgs.split(","):
            role, _, p = part.partition(":")
            images[role] = Path(p)
        out.append({"name": f"{Path(prog_path).stem}:{'+'.join(Path(p).stem for p in images.values())}",
                    "program": prog, "images": images})
    return out


def jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    if isinstance(value, np.ndarray):
        return jsonable(value.tolist())
    if isinstance(value, np.floating):
        return float(value)
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.bool_):
        return bool(value)
    if isinstance(value, float) and not math.isfinite(value):
        return repr(value)
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if hasattr(value, "model_dump"):
        return jsonable(value.model_dump())
    if hasattr(value, "__dict__"):
        return jsonable(vars(value))
    return repr(value)


def snapshot(ex: Any) -> dict[str, Any]:
    """Everything a tool reports that a judgement or an operator can see (no timings)."""
    tools = []
    for r in ex.tools:
        tools.append({"id": r.tool_id, "status": int(r.status), "reason": r.reason, "message": r.message,
                      "action": r.action, "gating": r.gating, "values": drop_timings(jsonable(r.values)),
                      "pose": jsonable(r.pose), "overlays": jsonable(list(r.overlays or []))})
    return {"total": int(ex.total), "first_fail": ex.first_fail, "reason_code": ex.reason_code,
            "values": jsonable(ex.values), "poses": jsonable(ex.poses), "tools": tools}


def diff(a: Any, b: Any, path: str = "") -> list[str]:
    if isinstance(a, dict) and isinstance(b, dict):
        out = []
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                out.append(f"{path}/{k}: only in {'new' if k in b else 'base'}")
            else:
                out.extend(diff(a[k], b[k], f"{path}/{k}"))
        return out
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return [f"{path}: length {len(a)} -> {len(b)}"]
        out = []
        for i, (x, y) in enumerate(zip(a, b)):
            out.extend(diff(x, y, f"{path}[{i}]"))
        return out
    if (isinstance(a, float) or isinstance(b, float)) and not isinstance(a, bool) and not isinstance(b, bool):
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            if a == b or abs(a - b) <= REL_TOL * max(abs(a), abs(b), 1e-12):
                return []
        return [f"{path}: {a!r} -> {b!r}"]
    return [] if a == b else [f"{path}: {a!r} -> {b!r}"]


MODES = ("seq", "par")


def set_mode(mode: str) -> None:
    """seq: tools and their pieces one after the other (the old behaviour); par: the default thread pools."""
    from clcvision.engine import executor
    from clcvision.tools import parallel
    executor.THREADS = 1 if mode == "seq" else executor._env_threads()
    parallel.THREADS = 1 if mode == "seq" else parallel._env_threads()


def run_ab(cases: list[dict[str, Any]], repeat: int) -> dict[str, Any]:
    """Interleaved A/B on the same machine state: per picture set seq, par, seq, par ...; results must match."""
    out: dict[str, Any] = {}
    cache: dict[Path, np.ndarray] = {}
    for case in cases:
        images = {r: cache.setdefault(p, read_image(p)) if p not in cache else cache[p]
                  for r, p in case["images"].items()}
        prog: Program = case["program"]
        times: dict[str, list[float]] = {m: [] for m in MODES}
        tool_times: dict[str, dict[str, list[float]]] = {m: {} for m in MODES}
        snap = None
        for i in range(repeat + 1):
            for mode in MODES:
                set_mode(mode)
                t0 = time.perf_counter()
                ex = execute(prog, images)
                dt = (time.perf_counter() - t0) * 1000.0
                s = snapshot(ex)
                if snap is None:
                    snap = s
                elif diff(snap, s):
                    raise SystemExit(f"{case['name']}: {mode} run {i} differs: {diff(snap, s)[:5]}")
                if i > 0:
                    times[mode].append(dt)
                    for k, v in ex.timings_ms.items():
                        tool_times[mode].setdefault(k, []).append(v)
        set_mode("par")
        rec = {"program": prog.number, "snapshot": snap, "types": {t.id: t.type for t in prog.tools},
               "ms_by_mode": {m: statistics.median(v) for m, v in times.items()},
               "tool_ms_by_mode": {m: {k: statistics.median(v) for k, v in tt.items()} for m, tt in tool_times.items()}}
        rec["ms"], rec["tool_ms"] = rec["ms_by_mode"]["par"], rec["tool_ms_by_mode"]["par"]
        out[case["name"]] = rec
        print(f"{case['name']:>44} P{prog.number:<4} seq {rec['ms_by_mode']['seq']:8.1f}  par {rec['ms']:8.1f} ms",
              flush=True)
    return out


def summarise_ab(new: dict[str, Any]) -> str:
    by: dict[Any, list[tuple[float, float]]] = {}
    for name, rec in new.items():
        key = rec["program"] if name.startswith("r") else name.split(":")[0]
        by.setdefault(key, []).append((rec["ms_by_mode"]["seq"], rec["ms_by_mode"]["par"]))
    lines = ["program                n    seq_med   par_med   (engine ms per picture set, interleaved A/B)"]
    for p, v in sorted(by.items(), key=lambda kv: str(kv[0]).zfill(4)):
        lines.append(f"{str(p):<20} {len(v):3d} {statistics.median(x[0] for x in v):10.1f} "
                     f"{statistics.median(x[1] for x in v):9.1f}")
    return "\n".join(lines)


STATION = False      # --station: aimed programs run as the station runs them (phase 1 + phase 2 with reuse)


def execute(prog: Program, images: dict[str, np.ndarray]) -> Any:
    if STATION:
        from clcvision.runtime.aim import aimed_roles, overview_program
        aims = aimed_roles(prog)
        if aims:
            t0 = time.perf_counter()
            first = engine.execute(overview_program(prog), {r: v for r, v in images.items() if r not in aims},
                                   px_per_mm=None, time_budget_ms=None)
            t1 = time.perf_counter()
            ex = engine.execute(prog, images, px_per_mm=None, time_budget_ms=None,
                                reuse={r.tool_id: r for r in first.tools})
            ex.timings_ms["phase1"] = (t1 - t0) * 1000.0
            ex.timings_ms["phase2"] = (time.perf_counter() - t1) * 1000.0
            return ex
    return engine.execute(prog, images, px_per_mm=None, time_budget_ms=None)


def run(cases: list[dict[str, Any]], repeat: int, profile: cProfile.Profile | None,
        warm: bool = True) -> dict[str, Any]:
    out: dict[str, Any] = {}
    cache: dict[Path, np.ndarray] = {}
    for case in cases:
        images = {}
        for role, p in case["images"].items():
            if p not in cache:
                cache[p] = read_image(p)
            images[role] = cache[p]
        prog: Program = case["program"]
        times: list[float] = []
        tool_times: dict[str, list[float]] = {}
        snap = None
        first = 1 if warm else 0                 # the first run warms the tools' prepared-model caches
        for i in range(repeat + first):
            t0 = time.perf_counter()
            if profile is not None and i >= first:
                profile.enable()
            ex = execute(prog, images)
            if profile is not None and i >= first:
                profile.disable()
            dt = (time.perf_counter() - t0) * 1000.0
            s = snapshot(ex)
            if snap is None:
                snap = s
            else:
                d = diff(snap, s)
                if d:
                    raise SystemExit(f"{case['name']}: run {i} differs from run 0 (not deterministic): {d[:5]}")
            if i >= first:
                times.append(dt)
                for k, v in ex.timings_ms.items():
                    tool_times.setdefault(k, []).append(v)
        shape = {r: list(v.shape) for r, v in images.items()}
        out[case["name"]] = {"program": prog.number, "shape": shape, "snapshot": snap,
                             "ms": statistics.median(times),
                             "tool_ms": {k: statistics.median(v) for k, v in tool_times.items()},
                             "types": {t.id: t.type for t in prog.tools}}
        print(f"{case['name']:>44} P{prog.number:<4} {statistics.median(times):8.1f} ms  total={snap['total']}",
              flush=True)
    return out


def summarise(base: dict[str, Any] | None, new: dict[str, Any]) -> str:
    lines = []
    by_prog: dict[Any, list[tuple[float, float | None]]] = {}
    by_type: dict[str, list[tuple[float, float | None]]] = {}
    for name, rec in new.items():
        b = base.get(name) if base else None
        key = rec["program"] if name.startswith("r") else name.split(":")[0]
        by_prog.setdefault(key, []).append((rec["ms"], b["ms"] if b else None))
        for tid, ms in rec["tool_ms"].items():
            if tid == "total":
                continue
            by_type.setdefault(rec["types"].get(tid, "?"), []).append(
                (ms, b["tool_ms"].get(tid) if b else None))
    lines.append("program                n   base_med   new_med   (engine ms per picture set, median)")
    for p, v in sorted(by_prog.items(), key=lambda kv: str(kv[0]).zfill(4)):
        nb = [x[1] for x in v if x[1] is not None]
        lines.append(f"{str(p):<20} {len(v):3d} {statistics.median(nb) if nb else float('nan'):10.1f} "
                     f"{statistics.median(x[0] for x in v):9.1f}")
    lines.append("tool type                    n  base_sum_ms  new_sum_ms")
    for t, v in sorted(by_type.items(), key=lambda kv: -sum(x[0] for x in kv[1])):
        nb = sum(x[1] for x in v if x[1] is not None)
        lines.append(f"{t:<26} {len(v):4d} {nb:12.1f} {sum(x[0] for x in v):11.1f}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", type=Path)
    ap.add_argument("--set", action="append", default=[], help="program.json=role:png[,role:png]")
    ap.add_argument("--programs", default="", help="comma-separated program numbers (data folder only)")
    ap.add_argument("--limit", type=int, default=0, help="at most this many picture sets per program")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--cold", action="store_true", help="time the first run too (no warm-up run)")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--compare", type=Path)
    ap.add_argument("--profile", type=Path, help="write cProfile top functions (cumulative and own time) here")
    ap.add_argument("--threads", type=int, default=None, help="cv2.setNumThreads before the runs")
    ap.add_argument("--ab", action="store_true", help="interleaved seq/par runs per picture set (fair under load)")
    ap.add_argument("--station", action="store_true", help="aimed programs: phase 1 + phase 2 with reuse")
    ap.add_argument("--fast-locator", action="store_true",
                    help="switch the program option fast_locator on for every program (lane SPEED2)")
    args = ap.parse_args(argv)
    if args.threads is not None:
        cv2.setNumThreads(args.threads)
    global STATION
    STATION = args.station
    wanted = {int(x) for x in args.programs.split(",") if x.strip()} or None
    cases = (cases_from_data(args.data, wanted) if args.data else []) + cases_from_sets(args.set)
    if args.fast_locator:
        for c in cases:
            res = dict(c["program"].resources)
            res["options"] = {**(res.get("options") or {}), "fast_locator": True}
            c["program"] = c["program"].model_copy(update={"resources": res})
    if args.limit:
        seen: dict[int, int] = {}
        kept = []
        for c in cases:
            seen[c["program"].number] = seen.get(c["program"].number, 0) + 1
            if seen[c["program"].number] <= args.limit:
                kept.append(c)
        cases = kept
    prof = cProfile.Profile() if args.profile else None
    t0 = time.perf_counter()
    new = run_ab(cases, args.repeat) if args.ab else run(cases, args.repeat, prof, warm=not args.cold)
    print(f"{len(new)} picture sets in {time.perf_counter() - t0:.1f} s (cv2 threads {cv2.getNumThreads()})")
    if args.ab:
        print(summarise_ab(new))
    if prof is not None:
        buf = io.StringIO()
        st = pstats.Stats(prof, stream=buf)
        st.sort_stats("cumulative").print_stats(70)
        st.sort_stats("tottime").print_stats(70)
        args.profile.write_text(buf.getvalue(), encoding="utf-8")
    if args.out:
        args.out.write_text(json.dumps(new, indent=1), encoding="utf-8")
    base = json.loads(args.compare.read_text(encoding="utf-8")) if args.compare else None
    print(summarise(base, new))
    if base is not None:
        problems = []
        for name, rec in new.items():
            if name not in base:
                problems.append(f"{name}: not in the base run")
                continue
            for d in diff(base[name]["snapshot"], rec["snapshot"]):
                problems.append(f"{name}: {d}")
        print(f"REGRESSION: {len(problems)} differences in {len(new)} picture sets")
        for p in problems[:40]:
            print("  ", p)
        return 1 if problems else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
