"""Aimed-shot cycle harness (lane SPEED3, 2026-11-25).

1. --sim: the station's own aimed path (StationServiceImpl + AimShooter) on the PTZ simulator configured like the real
   HD Camera (clcvision.ptz.sim.real_like: echo read-back, tilt unit 0.88, dark long zooms, the command-to-motion delay
   given with --latency: 0.75 s as specified, 0.1 s as the camera starts through the station's own picture path). A
   No.012-like program: an overview at zoom 2000, a label close-up with a 3-step focus bracket (span 50, step 50,
   overshoot 300) and a sticker close-up with one focus step, both at zoom 12000, in one tour. Arms switch the program
   options (off / quick / all); triggers come back to back ("b2b": the next trigger right after the result, as in the
   live A/B) or after a part change ("gap": --gap seconds). Real time; CLCV_BENCH_CODE runs another checkout.

     python scripts/bench_aim.py --sim --latency 0.1 --arms off,quick,all --triggers 6 --out sim.json

2. --regress: the closeup_overlap path on stored station pictures (phase 1, each close-up but the last analysed on its
   own while "the camera moves on", the final run taking those results over) against a bench_engine base run.

     python scripts/bench_aim.py --regress --data <lane-speed data> --compare <base0.json> --programs 10,12
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CODE = Path(os.environ.get("CLCV_BENCH_CODE") or ROOT)
if str(CODE) not in sys.path:
    sys.path.insert(0, str(CODE))

from clcvision import engine
from clcvision.acquisition.base import AppliedSettings, Frame, FrameStatus
from clcvision.model.camera import Binding, BindingState
from clcvision.model.geometry import Pose2D
from clcvision.model.program import AimSpec, CameraRole, Program
from clcvision.model.results import ToolResult
from clcvision.model.status import ToolStatus
from clcvision.ptz.geometry import RAD
from clcvision.testing.programs import roi_rect, tool
from clcvision.tools import base as tool_base

SERIAL = "PTZSIM-01"
W, H = 1280, 720
HOME_PT = (-10, -15, 2000)         # on the read-back echo grid (5/3 deg)
LABEL_DEG = (-17.4, -16.3)         # the simulator's label (its 2-D code side)
STICKER_DEG = (-6.0, -11.0)        # a clip on the liner, the second close-up
ZOOM = 12000
ALL = ("quick_focus", "focus_with_move", "home_ahead", "closeup_overlap")
ARMS = {"off": (), "quick": ("quick_focus",), "all": ALL, "all_but_quick": ALL[1:]}


# ------------------------------------------------------------------ a stand-in aim target (the overview finder)
class _Spot:
    """Reports a fixed overview position, as code.find reports the label it found (bench only)."""

    def __init__(self, spec: Any) -> None:
        self.spec = spec

    def run(self, ctx: Any) -> ToolResult:
        p = self.spec.params
        return ToolResult(tool_id=self.spec.id, status=ToolStatus.OK, values={"x": p["x"], "y": p["y"]},
                          pose=Pose2D(float(p["x"]), float(p["y"]), 0.0, ctx.px_per_mm))


if "bench.spot" not in tool_base.registered_types():
    tool_base.register("bench.spot")(_Spot)


class SimFleet:
    """One simulated PTZ camera on role main, with the calls the station makes."""

    def __init__(self, handle: Any) -> None:
        self.h = handle
        self.b = Binding("station-1", "main", SERIAL, BindingState.VERIFIED, updated_at="2026-11-25T00:00:00+00:00")
        self.writes = 0

    def binding(self, station: str, role: str) -> Binding | None:
        return self.b if role == "main" else None

    def bindings(self) -> list[Binding]:
        return [self.b]

    def cameras(self) -> list[dict[str, Any]]:
        return [{"identity": {"serial": SERIAL, "production_allowed": True}, "reachable": True}]

    def apply_profile(self, station: str, role: str, profile: Any) -> AppliedSettings:
        self.writes += 1
        return self.h.apply_profile(profile)

    def grab(self, station: str, role: str, timeout_ms: int = 1000) -> Frame:
        f = self.h.grab(timeout_ms)
        return Frame(f.image, f.frame_id, f.timestamp_ns, f.camera_serial, FrameStatus.OK, settings_hash="h",
                     meta=f.meta)

    def controls(self, serial: str) -> dict[str, Any]:
        return self.h.controls()


def sim_program(optics: Any, cam: Any, options: tuple[str, ...]) -> Program:
    """No.012-like: overview tools, two aim targets, label close-up (3-step bracket) + sticker close-up (1 step)."""
    v = cam.view()
    lx, ly, _ = v.to_pixels(*LABEL_DEG)
    sx, sy, _ = v.to_pixels(*STICKER_DEG)
    f0 = optics.f(HOME_PT[2])
    focus = round(optics.sharp_focus(ZOOM) / 50.0) * 50      # learned at build time, to the bracket step
    common: dict[str, Any] = {"zoom": ZOOM, "focus": focus, "focus_step": 50, "pan_px_per_deg": f0 * RAD,
                              "tilt_px_per_deg": -f0 * RAD * optics.tilt_unit, "features": {}, "average": 1,
                              "focus_overshoot": 300, "settle_ms": 100, "max_settle_ms": 8000}
    home = {"Pan": HOME_PT[0], "Tilt": HOME_PT[1], "Zoom": HOME_PT[2], "FocusAuto": "Off",
            "Focus": round(optics.sharp_focus(HOME_PT[2]))}
    whole = roi_rect((W - 1) / 2.0, (H - 1) / 2.0, W, H)
    tools = [
        tool("image_quality", "quality.image", whole),
        tool("dm_find", "bench.spot", whole, params={"x": float(lx), "y": float(ly)}),
        tool("sticker_find", "bench.spot", whole, params={"x": float(sx), "y": float(sy)}),
        tool("dm_code", "code.read", whole, camera_role="label",
             params={"search": "anywhere", "formats": ["DataMatrix"]}, gating=False),
        tool("label_quality", "quality.image", whole, camera_role="label", gating=False),
        tool("sticker_quality", "quality.image", whole, camera_role="sticker", gating=False),
    ]
    res: dict[str, Any] = {"regression": {"ok": [], "ng": []}}
    if options:
        res["options"] = {k: True for k in options}
    return Program(number=912, name="No.012-like (simulator)", max_cycle_ms=60000,
                   cameras=[CameraRole(role="main", features=home),
                            CameraRole(role="label", aim=AimSpec(target_tool="dm_find", focus_span=50, **common)),
                            CameraRole(role="sticker", aim=AimSpec(target_tool="sticker_find", focus_span=0, **common))],
                   tools=tools, resources=res)


def run_arm(arm: str, latency: float, triggers: int, gap: float, seed: int = 7) -> dict[str, Any]:
    from clcvision.config import Settings
    from clcvision.ptz.sim import PtzSimDriver, real_like, shared_scene
    from clcvision.runtime.audit import AuditServiceImpl
    from clcvision.runtime.programs import ProgramServiceImpl
    from clcvision.runtime.station import StationServiceImpl
    from clcvision.store.db import Store
    from tests.test_runtime_fakes import Clock, FakeLibrary

    optics, motion = real_like(W, H, latency=latency)
    drv = PtzSimDriver(scene=shared_scene(seed), width=W, height=H, time_scale=1.0, optics=optics, motion=motion)
    handle = drv.open(SERIAL)
    cam = drv.camera(SERIAL)
    fleet = SimFleet(handle)
    handle.apply_profile(SimpleNamespace(features={"Pan": HOME_PT[0], "Tilt": HOME_PT[1], "Zoom": HOME_PT[2],
                                                    "FocusAuto": "Off",
                                                    "Focus": round(optics.sharp_focus(HOME_PT[2]))}))
    time.sleep(latency + 3.0)
    prog = sim_program(optics, cam, ARMS[arm])
    tmp = Path(tempfile.mkdtemp(prefix="bench_aim_"))
    clock = Clock()
    settings = Settings(data_dir=tmp / "data", modbus_port=0)
    store = Store.for_settings(settings)
    audit = AuditServiceImpl(store, clock=clock)
    programs = ProgramServiceImpl(store, audit, FakeLibrary({}), engine, clock=clock)
    draft = programs.save_draft(prog, "bench")
    station = StationServiceImpl(settings, fleet, programs, store, audit, engine, FakeLibrary({}), clock=clock)
    rows = []
    try:
        station.set_mode("test", "bench")
        station.set_trial(draft.number, draft.revision, "bench")
        for i in range(triggers):
            t0 = time.perf_counter()
            res = station.trigger(user="bench")
            wall = (time.perf_counter() - t0) * 1000.0
            shots = {r: s.to_dict() for r, s in station._aim.last.items()}
            rows.append({"i": i, "wall_ms": round(wall, 1), "total": int(res.total),
                         "timings": {k: round(float(v), 1) for k, v in res.timings_ms.items()},
                         "tools": {t.tool_id: [int(t.status), t.message[:80]] for t in res.tools},
                         "shots": {r: {k: s.get(k) for k in ("total_ms", "settle_ms", "bracket", "focus", "sharpness",
                                                             "quick", "focus_moved", "error", "move_retries")}
                                   for r, s in shots.items()}})
            print(f"  {arm:>14} lat={latency} gap={gap} #{i}: wall {wall:7.0f} ms  " + "  ".join(
                f"{k}={v:.0f}" for k, v in res.timings_ms.items() if k in (
                    "home", "aim_search", "aim_label", "aim_sticker", "aim", "process", "evidence", "cycle")),
                flush=True)
            if gap and i + 1 < triggers:
                time.sleep(gap)
    finally:
        station.close()
        store.close()
        handle.close()
    return {"arm": arm, "latency": latency, "gap": gap, "rows": rows}


def summary(run: dict[str, Any]) -> dict[str, Any]:
    rows = run["rows"][1:]                        # the first trigger writes the settings and learns the focus
    out: dict[str, Any] = {"n": len(rows)}

    def med(get: Any) -> float | None:
        vals = [x for x in (get(r) for r in rows) if x is not None]
        return round(statistics.median(vals), 1) if vals else None
    out["wall_ms"] = med(lambda r: r["wall_ms"])
    for k in ("home", "settings", "grab", "aim_search", "aim_label", "aim_label_settle", "aim_sticker",
              "aim_sticker_settle", "aim", "process", "evidence", "cycle"):
        out[k] = med(lambda r, k=k: r["timings"].get(k, 0.0))
    for role in ("label", "sticker"):
        out[f"{role}_steps"] = med(lambda r, role=role: len((r["shots"].get(role) or {}).get("bracket") or []))
        out[f"{role}_sharp"] = med(lambda r, role=role: (r["shots"].get(role) or {}).get("sharpness"))
    out["totals"] = sorted({r["total"] for r in rows})
    out["errors"] = [s.get("error") for r in rows for s in r["shots"].values() if s.get("error")]
    return out


def main_sim(args: argparse.Namespace) -> int:
    out: list[dict[str, Any]] = []
    for rep in range(args.repeat):
        for arm in args.arms.split(","):
            for gap in ([0.0] if args.gap is None else [0.0, args.gap]):
                r = run_arm(arm, args.latency, args.triggers, gap)
                r["rep"] = rep
                r["summary"] = summary(r)
                print(f"SUMMARY rep{rep} {arm} lat={args.latency} gap={gap}: {json.dumps(r['summary'])}", flush=True)
                out.append(r)
                if args.out:
                    args.out.write_text(json.dumps(out, indent=1), encoding="utf-8")
    return 0


# ------------------------------------------------------------------ stored pictures: closeup_overlap is identical
def main_regress(args: argparse.Namespace) -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import bench_engine as be

    from clcvision.runtime.aim import aimed_roles, overview_program, target_ok

    wanted = {int(x) for x in args.programs.split(",") if x.strip()} or None
    cases = be.cases_from_data(args.data, wanted)
    base = json.loads(args.compare.read_text(encoding="utf-8")) if args.compare else {}
    problems: list[str] = []
    times: dict[int, list[tuple[float, float]]] = {}
    taken_total = 0
    checked = 0
    for case in cases:
        prog: Program = case["program"]
        aims = aimed_roles(prog)
        if not aims:
            continue
        images = {r: be.read_image(p) for r, p in case["images"].items()}
        role_of = {t.id: t.camera_role for t in prog.tools}
        snap_ref = None
        for rep in range(args.repeat + 1):
            first = engine.execute(overview_program(prog), {r: v for r, v in images.items() if r not in aims},
                                   px_per_mm=None, time_budget_ms=None)
            found = {r.tool_id: r for r in first.tools}
            shot = [role for role, aim in aims.items()
                    if found.get(aim.target_tool) is not None and target_ok(found[aim.target_tool]) and role in images]
            closeups: dict[str, ToolResult] = {}
            for k, role in enumerate(shot[:-1]):        # analysed while the camera moves on to the next close-up
                so_far = {r: v for r, v in images.items() if r not in aims or r in shot[:k + 1]}
                ex = engine.execute(prog, so_far, px_per_mm=None, time_budget_ms=None, reuse=found)
                closeups.update({r.tool_id: r for r in ex.tools if role_of.get(r.tool_id) == role})
            t0 = time.perf_counter()
            plain = engine.execute(prog, images, px_per_mm=None, time_budget_ms=None, reuse=found)
            t1 = time.perf_counter()
            over = engine.execute(prog, images, px_per_mm=None, time_budget_ms=None, reuse=found,
                                  **({"closeups": closeups} if closeups else {}))
            t2 = time.perf_counter()
            s_over, s_plain = be.snapshot(over), be.snapshot(plain)
            for d in be.diff(s_plain, s_over):
                problems.append(f"{case['name']}: overlap vs plain: {d}")
            if snap_ref is None:
                snap_ref = s_over
                taken = [tid for tid, r in closeups.items()
                         if any(t.tool_id == tid and t.time_ms == r.time_ms for t in over.tools)]
                taken_total += len(taken)
                if case["name"] in base:
                    checked += 1
                    for d in be.diff(base[case["name"]]["snapshot"], s_over):
                        problems.append(f"{case['name']}: vs base: {d}")
                print(f"{case['name']:>8} P{prog.number:<3} shot {shot} taken over {taken} total={s_over['total']}",
                      flush=True)
            else:
                times.setdefault(prog.number, []).append(((t1 - t0) * 1000.0, (t2 - t1) * 1000.0))
    for p, v in sorted(times.items()):
        print(f"P{p}: phase 2 without / with the early close-ups (median ms): "
              f"{statistics.median(x[0] for x in v):.1f} / {statistics.median(x[1] for x in v):.1f} (n={len(v)})")
    print(f"tools taken over: {taken_total}; sets compared with the base run: {checked}")
    print(f"REGRESSION: {len(problems)} differences")
    for p in problems[:40]:
        print("  ", p)
    return 1 if problems else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sim", action="store_true")
    ap.add_argument("--regress", action="store_true")
    ap.add_argument("--latency", type=float, default=0.75)
    ap.add_argument("--arms", default="off,quick,all")
    ap.add_argument("--triggers", type=int, default=6)
    ap.add_argument("--gap", type=float, default=None, help="also run with this part-change time between triggers")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--data", type=Path)
    ap.add_argument("--compare", type=Path)
    ap.add_argument("--programs", default="10,12")
    args = ap.parse_args(argv)
    if args.regress:
        return main_regress(args)
    return main_sim(args)


if __name__ == "__main__":
    raise SystemExit(main())
