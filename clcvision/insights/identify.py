"""Automatic program identification: which active program does the part in this image belong to?

Every candidate program's locator (its first pose-providing tool without a fixture - the tool the rest of the
program hangs on) runs on the image; the candidates are ranked by locator score, and the answer carries a confidence
built from how well the best locator matched (score above its own limit) and how far it is ahead of the runner-up
(margin). Ported from the original station's resolve-presented-part / auto-select: it chose a recipe only when the
match was both confident and clearly ahead, and otherwise kept the current recipe; the same rule holds here.

Speed: locators only (no inspection tools), all candidates in parallel on a small thread pool (OpenCV releases the
GIL), probe programs cached per program content hash, pattern models cached by the locate tool's own LRU. Coarse to
fine: every locator first runs on a reduced copy of the image (the locate tool resamples its template to the reduced
scale itself); only the best few are then re-scored at full resolution on a window around where the coarse pass found
the part, and only full-resolution scores decide. (Measured on 82 real images: reduced-resolution scores alone
inflate wrong matches - 7 confident wrong answers at 640 px against 0 at full resolution; the fine pass removes them
at a fraction of the full-resolution cost.) An optional stop score ends the coarse search early when one candidate is
unmistakable (the ranking is then partial and says so).

Colour variants share one shape, so their locators tie. Only then, and only for the tied candidates, the program's
colour check (color.id with an expected colour, or color.area with a reference) runs on the located part as a
tie-breaker; if exactly one tied candidate passes its colour check it wins.
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import cv2
import numpy as np

from ..model.program import Program, ToolSpec
from ..model.status import ToolStatus
from .baselines import tool_class, tool_limits
from .crops import role_scale

STAGE_RANK = {"fine": 2, "full": 2, "coarse": 1}

SCORED_TYPES = frozenset({"locate.pattern"})   # locators whose score ranks candidates finely
MARGIN_FULL = 0.10        # a lead of 0.10 in locator score (NCC) counts as a clear separation
SCORE_FLOOR = 0.5         # absolute locator score that counts for nothing ...
SCORE_FULL = 0.9          # ... and the score that counts fully (absolute, not relative to each program's limit:
                          # a wrong program's weak locator passing just above its own low limit is not evidence)
COLOUR_DECIDED = 0.9      # a colour tie-break is good evidence, but never quite as good as a clear locator lead
DEFAULT_LIMIT = 0.6
WEAK_SCORE_NORM = 0.5     # pass/fail-only locators (blob, code) can never be more than half confident on score
PROBE_CACHE = 64
DEFAULT_WORKERS = 4
DEFAULT_MAX_SIDE = 640    # coarse pass on a reduced image (longest side, px; px per mm scaled by the same factor)
VERIFY_TOP = 3            # candidates re-scored at full resolution
FINE_MARGIN_PX = 48       # full-resolution search window: the locator's ROI diagonal plus this margin each side


def pick_locator(program: Program) -> ToolSpec | None:
    """The tool the program hangs on: enabled, no fixture, provides a pose; preferring the one most tools use."""
    used: dict[str, int] = {}
    for t in program.tools:
        if t.fixture:
            used[t.fixture] = used.get(t.fixture, 0) + 1
    best: tuple[int, int, ToolSpec] | None = None
    for i, t in enumerate(program.tools):
        cls = tool_class(t)
        if not t.enabled or t.fixture or cls is None or not getattr(cls, "PROVIDES_POSE", False):
            continue
        key = (used.get(t.id, 0), -i)
        if best is None or key > best[:2]:
            best = (key[0], key[1], t)
    return best[2] if best else None


def pick_colour(program: Program, locator: ToolSpec) -> ToolSpec | None:
    """A colour check usable as a tie-breaker: same camera, on the locator's pose (or unfixtured), with a target."""
    for t in program.tools:
        if not t.enabled or t.camera_role != locator.camera_role or t.fixture not in (None, locator.id):
            continue
        p = t.params or {}
        if (t.type == "color.id" and p.get("expected")) or (t.type == "color.area" and p.get("reference")):
            return t
    return None


class Probe:
    """What identification runs for one program revision (built once per content hash)."""

    def __init__(self, program: Program) -> None:
        self.number, self.revision, self.name = program.number, program.revision, program.name
        self.locator = pick_locator(program)
        self.colour = pick_colour(program, self.locator) if self.locator is not None else None
        self.role = self.locator.camera_role if self.locator is not None else None
        self.limit = DEFAULT_LIMIT
        self.weak = True
        self.locate_program: Program | None = None
        self.colour_program: Program | None = None
        if self.locator is None:
            return
        cams = [c.model_copy(update={"aim": None}) if getattr(c, "aim", None) is not None else c
                for c in program.cameras if c.role == self.role]
        self.locate_program = program.model_copy(update={"tools": [self.locator], "cameras": cams})
        if self.colour is not None:
            self.colour_program = program.model_copy(update={"tools": [self.locator, self.colour], "cameras": cams})
        self.weak = self.locator.type not in SCORED_TYPES
        self.px_per_mm = role_scale(program, self.role)
        self.extent_px = _extent_px(self.locator, self.px_per_mm)
        self.search_roi = (self.locator.params or {}).get("search_area") == "roi"
        self.full_frame = (self.locator.type == "locate.pattern"
                           and (self.locator.params or {}).get("method") == "keypoints")
        lim = tool_limits(self.locator).get("score")
        if lim is not None and lim.lo is not None:
            self.limit = float(lim.lo)


def _extent_px(spec: ToolSpec, px_per_mm: float) -> float | None:
    """Diagonal of the locator's ROI in image px (any rotation of the template fits in a window this wide)."""
    from ..model.geometry import Pose2D
    from ..tools.common import ToolFailure, roi_polygon
    try:
        poly = roi_polygon(spec.roi, Pose2D.identity(px_per_mm))
    except (ToolFailure, ValueError, TypeError):
        return None
    span = poly.max(axis=0) - poly.min(axis=0)
    return float(np.hypot(span[0], span[1]))


def _run(program: Program, image: np.ndarray, role: str, px_per_mm: float) -> list[Any]:
    from ..engine.executor import execute
    return execute(program, {role: image}, px_per_mm={role: px_per_mm}).tools


def reduce(image: np.ndarray, max_side: int | None) -> tuple[np.ndarray, float]:
    """Image scaled so its longest side is at most max_side (never enlarged) and the factor applied."""
    h, w = image.shape[:2]
    if not max_side or max(h, w) <= max_side:
        return image, 1.0
    f = max_side / float(max(h, w))
    return cv2.resize(image, (max(1, round(w * f)), max(1, round(h * f))), interpolation=cv2.INTER_AREA), f


def _image_for(image: np.ndarray | dict[str, np.ndarray], role: str | None) -> np.ndarray | None:
    if isinstance(image, dict):
        if role in image:
            return image[role]
        return next(iter(image.values())) if len(image) == 1 else None
    return image


def _clamp(v: float) -> float:
    return max(0.0, min(1.0, v))


class Identifier:
    """Thread-safe; one per station. identify() is a pure read: it stores nothing and changes nothing."""

    def __init__(self, workers: int = DEFAULT_WORKERS, max_side: int | None = DEFAULT_MAX_SIDE,
                 verify_top: int = VERIFY_TOP) -> None:
        self._workers = max(1, int(workers))
        self.max_side = max_side
        self.verify_top = max(1, int(verify_top))
        self._pool: ThreadPoolExecutor | None = None
        self._probes: OrderedDict[tuple[int, int, str], Probe] = OrderedDict()
        self._lock = threading.Lock()

    # ------------------------------------------------------------ cache
    def probe(self, program: Program) -> Probe:
        key = (program.number, program.revision, program.content_sha256())
        with self._lock:
            hit = self._probes.get(key)
            if hit is not None:
                self._probes.move_to_end(key)
                return hit
        made = Probe(program)
        with self._lock:
            self._probes[key] = made
            while len(self._probes) > PROBE_CACHE:
                self._probes.popitem(last=False)
        return made

    def _executor(self) -> ThreadPoolExecutor:
        with self._lock:
            if self._pool is None:
                self._pool = ThreadPoolExecutor(max_workers=self._workers, thread_name_prefix="identify")
            return self._pool

    # ------------------------------------------------------------ one candidate
    def _locate(self, probe: Probe, image: np.ndarray, factor: float = 1.0) -> dict[str, Any]:
        started = time.perf_counter()
        cand: dict[str, Any] = {"number": probe.number, "revision": probe.revision, "name": probe.name,
                                "locator_id": probe.locator.id if probe.locator else None,
                                "locator_type": probe.locator.type if probe.locator else None,
                                "role": probe.role, "limit": probe.limit, "weak": probe.weak,
                                "score": 0.0, "passed": False, "status": None, "message": "", "pose": None}
        try:
            tr = _run(probe.locate_program, image, probe.role, probe.px_per_mm * factor)[0]  # type: ignore[arg-type]
        except Exception as exc:  # noqa: BLE001 - one broken program must not stop identification
            cand.update(status="ERROR", message=f"locator could not run: {exc}")
        else:
            status = ToolStatus(int(tr.status))
            pose = tr.pose.to_dict() if tr.pose is not None else None
            if pose is not None:      # back to full-image pixels
                pose.update(x=pose["x"] / factor, y=pose["y"] / factor, px_per_mm=pose["px_per_mm"] / factor)
            cand.update(status=status.name, message=tr.message or "", passed=status == ToolStatus.OK, pose=pose)
            score = (tr.values or {}).get("score")
            if not probe.weak and isinstance(score, (int, float)) and not isinstance(score, bool):
                cand["score"] = round(float(score), 4)
            else:
                cand["score"] = 1.0 if cand["passed"] else 0.0
        cand["time_ms"] = round((time.perf_counter() - started) * 1000.0, 1)
        return cand

    def _fine(self, probe: Probe, image: np.ndarray, coarse: dict[str, Any]) -> dict[str, Any]:
        """Full-resolution score of one candidate, searched only around where the coarse pass found the part."""
        pose = coarse.get("pose")
        if pose is None or probe.search_roi or probe.extent_px is None:
            cand = self._locate(probe, image, 1.0)
        else:
            h, w = image.shape[:2]
            half = probe.extent_px / 2.0 + FINE_MARGIN_PX
            x0, y0 = max(0, int(pose["x"] - half)), max(0, int(pose["y"] - half))
            x1, y1 = min(w, int(pose["x"] + half) + 1), min(h, int(pose["y"] + half) + 1)
            cand = self._locate(probe, image[y0:y1, x0:x1], 1.0)
            if cand["pose"] is not None:
                cand["pose"].update(x=cand["pose"]["x"] + x0, y=cand["pose"]["y"] + y0)
        cand["stage"] = "fine"
        cand["coarse_score"] = coarse.get("score")
        cand["time_ms"] = round(cand["time_ms"] + coarse.get("time_ms", 0.0), 1)
        return cand

    def _map(self, fn: Any, jobs: list[tuple[Any, ...]]) -> list[dict[str, Any]]:
        if len(jobs) <= 1 or self._workers == 1:
            return [fn(*j) for j in jobs]
        return list(self._executor().map(lambda j: fn(*j), jobs))

    def _colour(self, probe: Probe, image: np.ndarray, factor: float = 1.0) -> dict[str, Any]:
        tools = _run(probe.colour_program, image, probe.role, probe.px_per_mm * factor)  # type: ignore[arg-type]
        tr = next((t for t in tools if t.tool_id == probe.colour.id), None)  # type: ignore[union-attr]
        if tr is None:
            return {"tool_id": probe.colour.id, "passed": False, "status": "NOT_RUN"}  # type: ignore[union-attr]
        vals = tr.values or {}
        return {"tool_id": tr.tool_id, "passed": int(tr.status) == int(ToolStatus.OK),
                "status": ToolStatus(int(tr.status)).name, "found": vals.get("colour"),
                "de": vals.get("de")}

    # ------------------------------------------------------------ ranking
    def identify(self, image: np.ndarray | dict[str, np.ndarray], programs: list[Program], *,
                 stop_score: float | None = None, prefer: int | None = None) -> dict[str, Any]:
        """Rank programs by how well their locator finds the part in image (one array, or camera role -> array).

        prefer: program number evaluated first (the active one) - with stop_score it is the early-exit candidate."""
        started = time.perf_counter()
        probes: list[Probe] = []
        skipped: list[dict[str, Any]] = []
        for p in programs:
            pr = self.probe(p)
            if pr.locator is None:
                skipped.append({"number": p.number, "revision": p.revision, "name": p.name,
                                "reason": "no locator (no tool without a fixture that finds the part)"})
            elif _image_for(image, pr.role) is None:
                skipped.append({"number": p.number, "revision": p.revision, "name": p.name,
                                "reason": f"no image for camera role '{pr.role}'"})
            else:
                probes.append(pr)
        probes.sort(key=lambda pr: (pr.number != prefer, pr.number))
        reduced: dict[tuple[str | None, bool], tuple[np.ndarray, float]] = {}
        for pr in probes:                       # one reduced copy per camera role, shared by every candidate
            key = (pr.role, pr.full_frame)
            if key not in reduced:
                frame = _image_for(image, pr.role)
                reduced[key] = (frame, 1.0) if pr.full_frame else reduce(frame, self.max_side)
        cands: list[dict[str, Any]] = []
        early = False
        if len(probes) <= 1 or self._workers == 1:
            for pr in probes:
                c = self._locate(pr, *reduced[pr.role, pr.full_frame])
                cands.append(c)
                if stop_score is not None and c["passed"] and c["score"] >= stop_score and len(cands) < len(probes):
                    early = True
                    break
        else:
            pool = self._executor()
            futures = {pool.submit(self._locate, pr, *reduced[pr.role, pr.full_frame]): pr for pr in probes}
            for fut in as_completed(futures):
                c = fut.result()
                cands.append(c)
                if stop_score is not None and c["passed"] and c["score"] >= stop_score:
                    pending = [f for f in futures if not f.done()]
                    if pending:
                        cancelled = [f.cancel() for f in pending]   # cancel every pending one, then look
                        early = any(cancelled)
                        cands.extend(f.result() for f in pending if not f.cancelled())
                    break
        by_number = {pr.number: pr for pr in probes}
        for c in cands:
            pr = by_number[c["number"]]
            c["stage"] = "full" if reduced[pr.role, pr.full_frame][1] == 1.0 else "coarse"
        cands.sort(key=lambda c: (c["passed"], c["score"]), reverse=True)
        verify = [c for c in cands if c["stage"] == "coarse"][:self.verify_top]
        if verify:
            fine = self._map(self._fine, [(by_number[c["number"]], _image_for(image, c["role"]), c) for c in verify])
            done = {c["number"] for c in fine}
            cands = fine + [c for c in cands if c["number"] not in done]
        cands.sort(key=lambda c: (STAGE_RANK[c["stage"]], c["passed"], c["score"]), reverse=True)
        out = self._decide(cands, probes, reduced)
        out.update(skipped=skipped, evaluated=len(cands), programs=len(programs), early_exit=early,
                   time_ms=round((time.perf_counter() - started) * 1000.0, 1))
        return out

    def _decide(self, cands: list[dict[str, Any]], probes: list[Probe],
                reduced: dict[tuple[str | None, bool], tuple[np.ndarray, float]]) -> dict[str, Any]:
        result: dict[str, Any] = {"best": None, "confidence": 0.0, "margin": None, "decided_by": None,
                                  "candidates": cands, "text": ""}
        if not cands or not cands[0]["passed"]:
            result["text"] = ("No program's locator found the part in this image." if cands
                              else "No program can be identified (none has a usable locator).")
            return result
        best = cands[0]
        runner = cands[1] if len(cands) > 1 else None
        margin = best["score"] - (runner["score"] if runner else best["limit"])
        decided_by = "locator"
        tied = [c for c in cands if c["passed"] and best["score"] - c["score"] < MARGIN_FULL]
        if runner is not None and len(tied) > 1:
            by_number = {p.number: p for p in probes}
            for c in tied:
                pr = by_number.get(c["number"])
                if pr is not None and pr.colour_program is not None:
                    try:
                        c["colour"] = self._colour(pr, *reduced[pr.role, pr.full_frame])
                    except Exception as exc:  # noqa: BLE001
                        c["colour"] = {"passed": False, "status": "ERROR", "message": str(exc)}
            winners = [c for c in tied if (c.get("colour") or {}).get("passed")]
            if len(winners) == 1:
                best = winners[0]
                cands.remove(best)
                cands.insert(0, best)
                runner = cands[1]
                margin = max(margin, MARGIN_FULL)
                decided_by = "colour"
        # both are needed: a strong match that is not ahead of the runner-up, or a clear lead with a weak match,
        # is not an identification (tuned on 82 real images, docs/INSIGHTS-AND-AI.md)
        s_norm = WEAK_SCORE_NORM if best["weak"] else _clamp(
            (best["score"] - SCORE_FLOOR) / (SCORE_FULL - SCORE_FLOOR))
        m_norm = COLOUR_DECIDED if decided_by == "colour" else _clamp(margin / MARGIN_FULL)
        confidence = round(s_norm * m_norm, 3)
        result.update(best={"number": best["number"], "revision": best["revision"], "name": best["name"]},
                      confidence=confidence, margin=round(margin, 4), decided_by=decided_by)
        label = f"program {best['number']} ({best['name']})"
        if runner is None:
            result["text"] = f"Matched {label}, score {best['score']:.2f}; no other program to compare with."
        elif decided_by == "colour":
            result["text"] = (f"Locators tied; {label} is the only one whose colour check passed "
                              f"(score {best['score']:.2f}).")
        elif m_norm < 0.3:
            result["text"] = (f"Ambiguous: {label} scores {best['score']:.2f} and program {runner['number']} "
                              f"scores {runner['score']:.2f}.")
        else:
            result["text"] = (f"Matched {label}, score {best['score']:.2f}, {margin:.2f} ahead of program "
                              f"{runner['number']}.")
        return result
