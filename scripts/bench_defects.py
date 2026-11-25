"""Speed + regression harness for clcvision.inspect.defects.find_defects (lane SPEED, 2026-11-25).

Runs find_defects on pictures (default parameters, several sensitivities) and records every defect dict and the
per-step timings; --compare checks the defect lists are identical (floats within 1e-6 relative).

  python scripts/bench_defects.py --pictures <dir or png> ... --out base.json
  python scripts/bench_defects.py --pictures <dir> --synthetic --out new.json --compare base.json
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "scripts"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from clcvision.inspect import defects  # noqa: E402
from bench_engine import diff  # noqa: E402

SENSITIVITIES = (0.3, 0.5, 0.8)


def synthetic_cases() -> list[tuple[str, np.ndarray, np.ndarray | None]]:
    """The DEFECT lane's random synthetic scenes (tests/fixtures/defects/surfaces.py): 960x720 and 1920x1080."""
    from tests.fixtures.defects import surfaces as S
    out = []
    for seed in range(8):
        w, h = (1920, 1080) if seed % 2 else (960, 720)
        scene = S.random_scene(seed, w, h, color=seed % 3 == 0)
        out.append((f"synthetic:{seed}:{w}x{h}", scene.image, scene.mask))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pictures", nargs="*", type=Path, default=[])
    ap.add_argument("--synthetic", action="store_true")
    ap.add_argument("--repeat", type=int, default=2)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--compare", type=Path)
    args = ap.parse_args(argv)
    cases: list[tuple[str, np.ndarray, np.ndarray | None]] = []
    for p in args.pictures:
        for f in (sorted(p.glob("*.png")) + sorted(p.glob("*.jpg")) if p.is_dir() else [p]):
            img = cv2.imread(str(f), cv2.IMREAD_UNCHANGED)
            if img is not None:
                cases.append((f.name, img, None))
    if args.synthetic:
        cases += synthetic_cases()
    out: dict[str, Any] = {}
    for name, img, mask in cases:
        for sens in SENSITIVITIES:
            times, steps, found = [], {}, None
            for i in range(args.repeat + 1):
                tm: dict[str, float] = {}
                t0 = time.perf_counter()
                res = defects.find_defects(img, mask, sensitivity=sens, timings=tm)
                dt = (time.perf_counter() - t0) * 1000.0
                if found is None:
                    found = res
                elif diff(found, res):
                    raise SystemExit(f"{name}: not deterministic")
                if i > 0:
                    times.append(dt)
                    for k, v in tm.items():
                        steps.setdefault(k, []).append(v)
            key = f"{name}@{sens}"
            out[key] = {"ms": statistics.median(times), "steps": {k: statistics.median(v) for k, v in steps.items()},
                        "defects": found, "shape": list(img.shape)}
            print(f"{key:>48} {out[key]['ms']:8.1f} ms  {len(found)} defects  "
                  + " ".join(f"{k}={v:.0f}" for k, v in out[key]["steps"].items()), flush=True)
    if args.out:
        args.out.write_text(json.dumps(out, indent=1), encoding="utf-8")
    if args.compare:
        base = json.loads(args.compare.read_text(encoding="utf-8"))
        problems = []
        for key, rec in out.items():
            if key not in base:
                problems.append(f"{key}: not in base")
                continue
            problems += [f"{key}: {d}" for d in diff(base[key]["defects"], rec["defects"])]
        b_ms = [base[k]["ms"] for k in out if k in base]
        print(f"median ms base {statistics.median(b_ms):.1f} new {statistics.median(r['ms'] for r in out.values()):.1f}")
        print(f"REGRESSION: {len(problems)} differences in {len(out)} runs")
        for p in problems[:30]:
            print("  ", p)
        return 1 if problems else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
