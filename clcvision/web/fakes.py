"""Deterministic in-memory AppContext for the web UI, its tests and demos (no camera, PLC or database needed).

    python -m clcvision.web.fakes        # serves http://127.0.0.1:8781 for visual checks (Ctrl+C to stop)

Everything comes from fixed seeds: the same programs, results (every TotalStatus), cameras (every binding state),
PLC snapshot and handshake timeline, challenge catalogue/records, audit hash chain and library images on every
run. Timestamps are relative to construction time so the screens look current. Evidence PNGs are written lazily
to a private temp folder (the result contract stores evidence as file paths); it is removed with the context.
The fakes enforce the same refusals as the real services (fail closed): author cannot approve, software trigger
only in test mode, PLC trigger only when ready, illegal binding transitions are refused.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import random
import shutil
import tempfile
import threading
import time
import weakref
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from ..acquisition.base import AppliedSettings, Frame, FrameStatus
from ..config import Settings
from ..model.camera import (Binding, BindingState, CameraIdentity, CameraInfo, CameraProfile, DriverInfo,
                            HealthSample, IdentityStrength)
from ..model.geometry import Pose2D, RectROI
from ..model.program import (CameraRole, ChallengePartSpec, Limits, Program, Reason, ROISpec, ToolSpec,
                             format_signature)
from ..model.results import InspectionResult, Overlay, ToolResult
from ..model.status import ToolStatus, TotalStatus
from ..runtime.services import AppContext, ServiceError

STATION = "station-1"
W, H = 640, 480
PX_PER_MM = 4.0
PART_W, PART_H = 120.0, 60.0
CLIPS = {"clip1": (-35.0, -18.0), "clip2": (35.0, -18.0)}
PAINT_OK, PAINT_WRONG = (38, 34, 152), (132, 74, 40)          # BGR: R7E ruby red vs. a blue part
LABEL_TEXT = "R7E-117-LH"
CHALLENGE_DEFECTS = {"CH-100": None, "CH-101": "clip1_missing", "CH-102": "wrong_color", "CH-103": "edge_short"}


def _iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).isoformat(timespec="milliseconds")


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def scenario(seq: int) -> str | None:
    """Which defect part number 'seq' carries; most parts are good."""
    for mod, rem, defect in ((11, 4, "clip1_missing"), (17, 9, "wrong_color"), (23, 13, "dark"), (29, 20, "edge_short")):
        if seq % mod == rem:
            return defect
    return None


def part_pose(seq: int) -> Pose2D:
    r = random.Random(seq)
    return Pose2D(320 + r.uniform(-14, 14), 238 + r.uniform(-10, 10), math.radians(r.uniform(-2.5, 2.5)), PX_PER_MM)


def _fill(img: np.ndarray, poly: np.ndarray, colour: tuple[int, int, int]) -> None:
    cv2.fillPoly(img, [np.round(poly * 16).astype(np.int32).reshape(-1, 1, 2)], colour, cv2.LINE_AA, 4)


def render(seq: int, role: str, defect: str | None) -> np.ndarray:
    """Synthetic painted-plastic part: 'main' sees the part with two clips, 'side' sees the paint and the label."""
    rng = np.random.default_rng(seq * 31 + (0 if role == "main" else 1))
    ramp = np.linspace(84, 110, W, dtype=np.float32)[None, :, None]
    img = np.clip(ramp + rng.normal(0, 2.0, (H, W, 1)), 0, 255).astype(np.uint8).repeat(3, axis=2)
    if role == "main":
        pose = part_pose(seq)
        short = defect == "edge_short"
        _fill(img, RectROI(-1.5 if short else 0.0, 0.0, PART_W - (3.0 if short else 0.0), PART_H).polygon_px(pose), (70, 64, 60))
        for name, (cx, cy) in CLIPS.items():
            if not (defect == "clip1_missing" and name == "clip1"):
                _fill(img, RectROI(cx, cy, 12.0, 7.0).polygon_px(pose), (205, 208, 210))
        for hx in (-48.0, 48.0):
            c = pose.apply([[hx, 14.0]])[0]
            cv2.circle(img, (int(c[0]), int(c[1])), 15, (38, 38, 38), -1, cv2.LINE_AA)
        if defect == "dark":
            img = (img.astype(np.float32) * 0.28).astype(np.uint8)
    else:
        cv2.rectangle(img, (110, 80), (530, 400), PAINT_WRONG if defect == "wrong_color" else PAINT_OK, -1)
        cv2.rectangle(img, (350, 300), (510, 372), (236, 236, 236), -1)
        cv2.putText(img, LABEL_TEXT, (390, 330), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (20, 20, 20), 1, cv2.LINE_AA)
        bits = np.random.default_rng(117).integers(0, 2, (12, 12))
        for (y, x), b in np.ndenumerate(bits):
            if b or x == 0 or y == 11:
                cv2.rectangle(img, (358 + 2 * x, 342 + 2 * y), (359 + 2 * x, 343 + 2 * y), (15, 15, 15), -1)
    return img


def _rect_px(pose: Pose2D, cx: float, cy: float, w: float, h: float) -> list[list[float]]:
    return np.round(RectROI(cx, cy, w, h).polygon_px(pose), 2).tolist()


def inspect(program: Program, seq: int, defect: str | None, *, cut_after: str | None = None) -> list[ToolResult]:
    """Analytic stand-in for the engine: tool results + overlays that match what render() drew.

    cut_after simulates a time-budget overrun (remaining tools NOT_EXECUTED, as the engine contract says)."""
    r = random.Random(seq * 13)
    pose = part_pose(seq)
    out: list[ToolResult] = []
    located = defect != "dark"
    cut = False
    for spec in program.tools:
        t0 = round(r.uniform(2.0, 9.0) + (16.0 if spec.type in ("locate.pattern", "code.read") else 0.0), 2)
        if cut or (spec.fixture == "locator" and not located):
            msg = "Not run: time budget exceeded" if cut else "Not run: fixture 'locator' did not pass"
            out.append(ToolResult(spec.id, ToolStatus.NOT_EXECUTED, message=msg, gating=spec.gating))
        elif spec.id == "locator":
            if not located:
                out.append(ToolResult("locator", ToolStatus.ERROR, reason=2, gating=True, time_ms=t0,
                                      message="Image too dark to locate the part (mean 29, minimum 60)."))
            else:
                score = round(0.9 + r.uniform(0.0, 0.08), 3)
                outline = _rect_px(pose, 0, 0, PART_W, PART_H)
                out.append(ToolResult("locator", ToolStatus.OK, {"score": score, "x_px": round(pose.x, 2), "y_px": round(pose.y, 2),
                                      "angle_deg": round(math.degrees(pose.theta), 3)}, time_ms=t0, pose=pose,
                                      overlays=[Overlay("polygon", outline, f"part {score:.2f}", "ok"),
                                                Overlay("point", [[round(pose.x, 2), round(pose.y, 2)]], "", "info")]))
        elif spec.id in CLIPS:
            missing = defect == "clip1_missing" and spec.id == "clip1"
            area = 140.0 if missing else float(round(2650 + r.uniform(-140, 140)))
            ok = spec.limits["area_px"].check(area)
            cx, cy = CLIPS[spec.id]
            out.append(ToolResult(spec.id, ToolStatus.OK if ok else ToolStatus.NG, {"area_px": area},
                                  reason=None if ok else 1, time_ms=t0,
                                  overlays=[Overlay("polygon", _rect_px(pose, cx, cy, 18, 12),
                                                    f"{spec.name} {area:.0f}", "ok" if ok else "ng")]))
        elif spec.id == "edge":
            pos = 57.02 if defect == "edge_short" else round(60.0 + r.uniform(-0.12, 0.12), 3)
            ok = spec.limits["position_mm"].check(pos)
            line = np.round(pose.apply([[pos, -24.0], [pos, 24.0]]), 2).tolist()
            out.append(ToolResult("edge", ToolStatus.OK if ok else ToolStatus.NG, {"position_mm": pos},
                                  reason=None if ok else 1, time_ms=t0,
                                  overlays=[Overlay("line", line, f"edge {pos:.2f} mm", "ok" if ok else "ng")]))
        elif spec.id == "color":
            de = 14.2 if defect == "wrong_color" else round(0.4 + r.uniform(0.0, 0.9), 2)
            ok = spec.limits["delta_e"].check(de)
            out.append(ToolResult("color", ToolStatus.OK if ok else ToolStatus.NG,
                                  {"delta_e": de, "color_code": "R7E" if ok else "?"}, reason=None if ok else 1,
                                  time_ms=t0, gating=True,
                                  overlays=[Overlay("circle", [[250.0, 190.0], [70.0]], f"dE {de:.1f}", "ok" if ok else "ng")]))
        elif spec.id == "label":
            out.append(ToolResult("label", ToolStatus.OK, {"text": LABEL_TEXT, "grade": "B"}, time_ms=t0,
                                  overlays=[Overlay("polygon", [[350, 300], [510, 300], [510, 372], [350, 372]], LABEL_TEXT, "ok")]))
        elif spec.id == "brightness":
            mean = 29.0 if defect == "dark" else round(97 + r.uniform(-3, 3), 1)
            judged = "OK" if spec.limits["mean"].check(mean) else "NG"
            out.append(ToolResult("brightness", ToolStatus.REPORT_ONLY, {"mean": mean, "judgement": judged}, gating=False,
                                  time_ms=round(t0 / 4, 2),
                                  overlays=[Overlay("polygon", [[16, 16], [623, 16], [623, 463], [16, 463]], f"mean {mean:.0f}",
                                                    "info" if judged == "OK" else "warn")]))
        if cut_after == spec.id:
            cut = True
    return out


def judge(program: Program, tools: list[ToolResult]) -> tuple[TotalStatus, str | None, int | None]:
    """Total, first fail and reason code exactly as engine/contract.py defines them."""
    gating = [t for t in tools if t.gating and t.status not in (ToolStatus.DISABLED, ToolStatus.REPORT_ONLY)]
    if any(t.status == ToolStatus.ERROR for t in gating):
        total = TotalStatus.NOT_EVALUATED
    elif any(t.status in (ToolStatus.NG, ToolStatus.NOT_EXECUTED) for t in gating):
        total = TotalStatus.NG
    else:
        total = TotalStatus.OK
    order = [s.id for s in program.tools]
    first = next((t for t in sorted(gating, key=lambda t: order.index(t.tool_id)) if t.status != ToolStatus.OK), None)
    if first is None:
        return total, None, None
    return total, first.tool_id, (order.index(first.tool_id) + 1) * 100 + (first.reason or 0)


# ------------------------------------------------------------------ programs
def demo_program(number: int = 117, revision: int = 12, **update: Any) -> Program:
    """Program 117: DTNA rocker LH long, two cameras, seven tools (locator, clips, edge, colour, label, brightness)."""
    tools = [
        # TIDYA (QA2 #8): real engine tool types, so Studio on the fake station (real engine) does not say "unknown tool
        # type"; the colour tool keeps its demo type (its delta_e value feeds the insights / reports demos)
        ToolSpec(id="locator", type="locate.pattern", name="Part locator", fixture=None,
                 roi=ROISpec(cx=80, cy=60, w=150, h=110), limits={"score": Limits(lo=0.7)},
                 reasons=[Reason(code=1, text="Part not found", action="Check that the part is seated in the nest."),
                          Reason(code=2, text="Image too dark to locate the part",
                                 action="Check the light controller power and the PLC light-enable output; clean the window.")]),
        ToolSpec(id="clip1", type="presence.area", name="Clip 1 seated", roi=ROISpec(cx=-35, cy=-18, w=18, h=12),
                 limits={"area_px": Limits(lo=1800, hi=4200, unit="px")}, cp_char="CP-117-03",
                 reasons=[Reason(code=1, text="Clip 1 missing", action="Install clip 1 (rework station 2) and re-inspect; check the clip feeder.")]),
        ToolSpec(id="clip2", type="presence.area", name="Clip 2 seated", roi=ROISpec(cx=35, cy=-18, w=18, h=12),
                 limits={"area_px": Limits(lo=1800, hi=4200, unit="px")}, cp_char="CP-117-04",
                 reasons=[Reason(code=1, text="Clip 2 missing", action="Install clip 2 (rework station 2) and re-inspect.")]),
        ToolSpec(id="edge", type="edge.position", name="Trim edge", roi=ROISpec(cx=60, cy=0, w=10, h=48),
                 limits={"position_mm": Limits(lo=59.5, hi=60.5, unit="mm")}, cp_char="CP-117-07",
                 reasons=[Reason(code=1, text="Trim edge out of tolerance", action="Quarantine the part; check the trim die; call Quality.")]),
        ToolSpec(id="color", type="color.delta_e", name="Paint colour R7E", camera_role="side", fixture=None,
                 roi=ROISpec(shape="circle", cx=62.5, cy=47.5, r=17.5), limits={"delta_e": Limits(hi=2.5, unit="dE")},
                 cp_char="CP-117-01", reasons=[Reason(code=1, text="Wrong colour", action="Check the paint lot against the work order; call Quality.")]),
        ToolSpec(id="label", type="code.read", name="Part label", camera_role="side", fixture=None,
                 roi=ROISpec(cx=107.5, cy=84, w=40, h=18), cp_char="CP-117-09",
                 reasons=[Reason(code=1, text="Label unreadable", action="Check the label printer; re-label the part.")]),
        ToolSpec(id="brightness", type="quality.image", name="Image brightness", fixture=None, gating=False,
                 roi=ROISpec(cx=80, cy=60, w=152, h=112), limits={"mean": Limits(lo=60, hi=190, unit="DN")}),
    ]
    p = Program(number=number, revision=revision, name="DTNA rocker LH long", part_numbers=["A18-71234-000", "A18-71234-001"],
                cameras=[CameraRole(role="main", imaging_class="IC-5MP-25mm-600", nominal_mm_per_px=0.25,
                                    features={"ExposureTime": 2500.0, "Gain": 0.0, "PixelFormat": "BayerRG8", "TriggerMode": "On"},
                                    strobe={"channel": 1, "duration_us": 2000}),
                         CameraRole(role="side", imaging_class="IC-5MP-16mm-450", nominal_mm_per_px=0.25,
                                    features={"ExposureTime": 1800.0, "Gain": 1.5, "PixelFormat": "BayerRG8", "TriggerMode": "On"})],
                tools=tools, expressions={"clips_ok": "clip1.ok and clip2.ok"},
                challenge_parts=[ChallengePartSpec(id="CH-100", description="Golden master (good part)", storage="Red-rabbit cabinet A, shelf 1", expected_total=1),
                                 ChallengePartSpec(id="CH-101", description="Clip 1 missing", storage="Red-rabbit cabinet A, shelf 2", expected_total=2, expected_checks={"clip1": 2}),
                                 ChallengePartSpec(id="CH-102", description="Wrong colour (blue)", storage="Red-rabbit cabinet A, shelf 3", expected_total=2, expected_checks={"color": 2}),
                                 ChallengePartSpec(id="CH-103", description="Trim edge 3 mm short", storage="Red-rabbit cabinet B, shelf 1", expected_total=2, expected_checks={"edge": 2})],
                max_cycle_ms=1500, resources={"colors": {"R7E": [38.2, 52.1, 31.0]}},
                state="active", author="e.jones", approved_by="q.patel", notes="Launch program, PPAP lot 3.")
    return p.model_copy(update=update) if update else p


class FakeAudit:
    """SHA-256 hash chain: every entry hashes its content plus the previous hash, so any edit breaks the chain."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._entries: list[dict[str, Any]] = []

    @staticmethod
    def _hash(entry: dict[str, Any]) -> str:
        body = {k: v for k, v in entry.items() if k != "hash"}
        return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode("utf-8")).hexdigest()

    def append(self, at: dt.datetime, event: str, user: str, details: dict[str, Any] | None = None) -> None:
        with self._lock:
            entry = {"id": len(self._entries) + 1, "at": _iso(at), "event": event, "user": user,
                     "details": details or {}, "prev": self._entries[-1]["hash"] if self._entries else "0" * 64}
            entry["hash"] = self._hash(entry)
            self._entries.append(entry)

    def log(self, event: str, user: str, details: dict[str, Any] | None = None) -> None:
        self.append(_now(), event, user, details)

    def recent(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(e) for e in reversed(self._entries[-limit:])]

    def verify_chain(self) -> dict[str, Any]:
        with self._lock:
            prev = "0" * 64
            for e in self._entries:
                if e["prev"] != prev or self._hash(e) != e["hash"]:
                    return {"ok": False, "entries": len(self._entries), "first_bad": e["id"]}
                prev = e["hash"]
            return {"ok": True, "entries": len(self._entries), "first_bad": None, "head": prev[:16]}


class FakePrograms:
    def __init__(self, t0: dt.datetime, audit: FakeAudit) -> None:
        self._lock = threading.RLock()
        self._audit = audit
        p117 = demo_program(approved_at=_iso(t0 - dt.timedelta(days=3)))
        self._revs: dict[int, dict[int, Program]] = {
            117: {11: demo_program(revision=11, state="retired", max_cycle_ms=1600, approved_at=_iso(t0 - dt.timedelta(days=20))),
                  12: p117,
                  13: demo_program(revision=13, state="draft", approved_by=None, revision_note="Clip 2 ROI widened 2 mm")},
            118: {3: demo_program(118, 3, name="DTNA rocker RH long", state="verified", approved_by=None)},
            205: {2: demo_program(205, 2, name="Fender clip & colour", author="m.chen", state="approved",
                                  approved_at=_iso(t0 - dt.timedelta(days=9)))},
            301: {4: demo_program(301, 4, name="Grille surround (retired)", state="retired", author="m.chen")},
        }
        self._active: tuple[int, int] | None = (117, 12)

    def active(self) -> Program | None:
        with self._lock:
            return self._revs[self._active[0]][self._active[1]] if self._active else None

    def list(self) -> list[Program]:
        with self._lock:
            return [revs[max(revs)] for _, revs in sorted(self._revs.items())]

    def revisions(self, number: int) -> list[Program]:
        with self._lock:
            if number not in self._revs:
                raise KeyError(number)
            return [self._revs[number][r] for r in sorted(self._revs[number])]

    def get(self, number: int, revision: int | None = None) -> Program:
        with self._lock:
            revs = self._revs.get(number)
            if not revs:
                raise KeyError(f"program {number}")
            if revision is None:
                revision = self._active[1] if self._active and self._active[0] == number else max(revs)
            if revision not in revs:
                raise KeyError(f"program {number} r{revision}")
            return revs[revision]

    def save_draft(self, program: Program, user: str, *, new_revision: bool = False) -> Program:
        with self._lock:
            revs = self._revs.setdefault(program.number, {})
            current = revs.get(program.revision)
            rev = program.revision if current is not None and current.state == "draft" and not new_revision                 else max(revs, default=0) + 1
            saved = program.model_copy(update={"revision": rev, "state": "draft", "author": user, "approved_by": None, "approved_at": None})
            revs[rev] = saved
            self._audit.log("program.save_draft", user, {"number": saved.number, "revision": rev})
            return saved

    def verify(self, number: int, revision: int, user: str) -> dict[str, Any]:
        with self._lock:
            p = self.get(number, revision)
            if p.state == "draft":
                self._revs[number][revision] = p.model_copy(update={"state": "verified"})
            self._audit.log("program.verify", user, {"number": number, "revision": revision, "images": 24})
            return {"ok": True, "images": 24, "agreement": 1.0, "false_accepts": 0, "false_rejects": 0}

    def approve(self, number: int, revision: int, user: str) -> Program:
        with self._lock:
            p = self.get(number, revision)
            if p.author.lower() == user.lower():
                raise ServiceError("own_program", "The author of a revision cannot approve it.", "Ask another quality approver.")
            if p.state != "verified":
                raise ServiceError("not_verified", f"Revision {revision} is '{p.state}'; only verified revisions can be approved.",
                                   "Run Verify in Program Studio first.")
            approved = p.model_copy(update={"state": "approved", "approved_by": user, "approved_at": _iso(_now())})
            self._revs[number][revision] = approved
            self._audit.log("program.approve", user, {"number": number, "revision": revision, "signature": format_signature(p.plc_signature())})
            return approved

    def activate(self, number: int, revision: int, user: str) -> Program:
        with self._lock:
            p = self.get(number, revision)
            if p.state not in ("approved", "active"):
                raise ServiceError("not_approved", f"Revision {revision} is '{p.state}'; only approved revisions can run.",
                                   "Approve the revision (quality) or activate an approved one.")
            if self._active and self._active != (number, revision):
                old = self._revs[self._active[0]][self._active[1]]
                self._revs[old.number][old.revision] = old.model_copy(update={"state": "approved"})
            active = p.model_copy(update={"state": "active"})
            self._revs[number][revision] = active
            self._active = (number, revision)
            self._audit.log("program.activate", user, {"number": number, "revision": revision, "signature": format_signature(p.plc_signature())})
            return active

    def diff(self, number: int, rev_a: int, rev_b: int) -> dict[str, Any]:
        a, b = self.get(number, rev_a), self.get(number, rev_b)
        ta, tb = {t.id: t for t in a.tools}, {t.id: t for t in b.tools}
        return {"added": sorted(set(tb) - set(ta)), "removed": sorted(set(ta) - set(tb)),
                "changed": sorted(k for k in set(ta) & set(tb) if ta[k] != tb[k]),
                "fields": sorted(k for k in ("name", "max_cycle_ms", "cameras", "expressions") if getattr(a, k) != getattr(b, k))}


# ------------------------------------------------------------------ cameras
def _cam(serial: str, model: str, ip: str, user_id: str = "", **kw: Any) -> CameraIdentity:
    mac = "00:30:53:%02X:%02X:%02X" % (int(serial[-6:-4]), int(serial[-4:-2]), int(serial[-2:]))
    return CameraIdentity(serial=serial, vendor="Basler", model=model, driver_id="pylon", mac=mac, firmware="V3.2.1",
                          user_id=user_id or None, ip=ip, interface="Ethernet 2", **kw)


class _Handle:
    def __init__(self, fleet: "FakeFleet", identity: CameraIdentity, role: str) -> None:
        self.identity, self._fleet, self._role = identity, fleet, role

    def apply_profile(self, profile: CameraProfile) -> AppliedSettings:
        return self._fleet.apply_profile(STATION, self._role, profile)

    def grab(self, timeout_ms: int = 1000) -> Frame:
        return self._fleet.snapshot(self.identity.serial)

    def close(self) -> None:
        return None


class FakeFleet:
    """Nine cameras (strong GigE, one wrong subnet, one missing, one webcam) and bindings in every state."""

    BASELINE = {"focus_tenengrad": 412.0, "tile_mean": 97.0, "fiducial_dx_px": 0.0, "mm_per_px": 0.25}

    def __init__(self, t0: dt.datetime, audit: FakeAudit) -> None:
        self._lock = threading.RLock()
        self._audit, self._t0, self._frame = audit, t0, 0
        cams = [(_cam("40123456", "a2A1920-51gcPRO", "192.168.10.11", "ST1-MAIN"), True, "ok"),
                (_cam("40123457", "a2A1920-51gcPRO", "192.168.10.12", "ST1-SIDE"), True, "ok"),
                (_cam("23011234", "acA2440-20gm", "192.168.10.13", "ST1-TOP"), True, "ok"),
                (_cam("22004567", "acA1300-60gc", "192.168.10.14", "ST1-AUX"), True, "ok"),
                (_cam("40123460", "a2A1920-51gcPRO", "192.168.10.15"), True, "ok"),
                (_cam("21009876", "acA1920-40gc", "192.168.10.17", "ST1-REAR"), False, "not-detected"),
                (_cam("40129999", "acA1920-40gc", "192.168.10.16"), True, "ok"),
                (_cam("40120001", "a2A1920-51gcPRO", "169.254.3.7"), True, "wrong-subnet"),
                (CameraIdentity("uvc-5f2a9c71", "Microsoft", "LifeCam HD-3000", "uvc", interface=r"USB\VID_045E&PID_0779",
                                strength=IdentityStrength.WEAK, production_allowed=False), True, "weak-identity")]
        self._cams: dict[str, CameraInfo] = {c.serial: CameraInfo(c, reachable, status) for c, reachable, status in cams}
        at = _iso(t0 - dt.timedelta(days=2))
        self._bindings: dict[str, Binding] = {b.role: b for b in (
            Binding(STATION, "main", "40123456", BindingState.VERIFIED, at, "Challenge parts passed; verified by q.patel"),
            Binding(STATION, "side", "40123457", BindingState.VERIFIED, at, "Challenge parts passed; verified by q.patel"),
            Binding(STATION, "top", "23011234", BindingState.CALIBRATED, at, "Scale calibration 0.2502 mm/px"),
            Binding(STATION, "aux", "22004567", BindingState.CHALLENGED, at, "Challenge parts passed; awaiting sign-off"),
            Binding(STATION, "front", "40123460", BindingState.PENDING, _iso(t0 - dt.timedelta(hours=3)), "New camera bound"),
            Binding(STATION, "rear", "21009876", BindingState.FAULT, _iso(t0 - dt.timedelta(minutes=47)),
                    "Camera not detected (fault 2001)"))}

    def drivers(self) -> list[DriverInfo]:
        return [DriverInfo("pylon", "Basler pylon (GigE / USB3 Vision)", True, True, "26.10", "pypylon 26.10; GigE filter driver active"),
                DriverInfo("gentl", "GenICam GenTL (harvesters)", True, True, "1.4.3", "Producer ProducerGEV.cti found"),
                DriverInfo("uvc", "USB webcam (UVC)", True, True, "OpenCV 5.1", "Development only: weak identity, never passes production", production=False),
                DriverInfo("replay", "Image replay (library)", True, True, "1.0", "Runs programs on stored images; results flagged replay", production=False),
                DriverInfo("spinnaker", "Teledyne FLIR Spinnaker", False, False, "", "Not installed: install the Spinnaker SDK to use FLIR cameras")]

    def discover(self) -> list[CameraInfo]:
        with self._lock:
            return list(self._cams.values())

    def cameras(self) -> list[dict[str, Any]]:
        with self._lock:
            health = {s.binding_key.split("/", 1)[1]: s for s in self.health(STATION)}
            out = []
            for info in self._cams.values():
                b = next((b for b in self._bindings.values() if b.serial == info.identity.serial), None)
                ident = {k: (v.value if isinstance(v, IdentityStrength) else v) for k, v in vars(info.identity).items()}
                h = health.get(b.role) if b else None
                out.append({"identity": ident, "reachable": info.reachable, "status": info.status,
                            "binding": {"role": b.role, "state": b.state.value, "reason": b.reason} if b else None,
                            "health": {"metrics": h.metrics, "warnings": h.warnings, "faults": h.faults, "timestamp": h.timestamp} if h else None,
                            "baseline": dict(self.BASELINE) if b else None})
            return out

    def bindings(self) -> list[Binding]:
        with self._lock:
            return list(self._bindings.values())

    def binding(self, station: str, role: str) -> Binding | None:
        with self._lock:
            return self._bindings.get(role) if station == STATION else None

    def _camera(self, serial: str) -> CameraInfo:
        info = self._cams.get(serial)
        if info is None:
            raise ServiceError("unknown_camera", f"Camera {serial} has not been discovered.", "Press Discover and pick a listed serial.")
        return info

    def bind(self, station: str, role: str, serial: str, user: str) -> Binding:
        with self._lock:
            self._camera(serial)
            other = next((b for b in self._bindings.values() if b.serial == serial and b.role != role), None)
            if other:
                raise ServiceError("camera_in_use", f"Camera {serial} is bound to role '{other.role}'.", "Unbind it there first or pick another camera.")
            if role in self._bindings:
                raise ServiceError("role_bound", f"Role '{role}' is already bound to {self._bindings[role].serial}.",
                                   "Use Accept replacement to swap the camera of an existing role.")
            b = Binding(station, role, serial, BindingState.PENDING, _iso(_now()), f"Bound by {user}")
            self._bindings[role] = b
            self._audit.log("camera.bind", user, {"role": role, "serial": serial})
            return b

    def unbind(self, station: str, role: str, user: str, reason: str = "") -> None:
        with self._lock:
            b = self._bindings.pop(role, None) if station == STATION else None
            if b is not None:
                self._audit.log("fleet.unbind", user, {"key": f"{station}/{role}", "serial": b.serial, "reason": reason})

    def accept_replacement(self, station: str, role: str, serial: str, user: str) -> Binding:
        with self._lock:
            old = self._bindings.get(role)
            if old is None:
                raise ServiceError("not_bound", f"Role '{role}' has no camera to replace.", "Bind a camera to the role instead.")
            info = self._camera(serial)
            if serial == old.serial:
                raise ServiceError("same_camera", "That is the camera already bound.", "Pick the new camera's serial.")
            if not info.identity.production_allowed:
                raise ServiceError("weak_identity", "A webcam cannot replace a production camera.", "Use a GigE/USB3 Vision camera with a serial.")
            b = Binding(station, role, serial, BindingState.PENDING, _iso(_now()), f"Replacement for {old.serial} accepted by {user}")
            self._bindings[role] = b
            self._audit.log("camera.replace", user, {"role": role, "old": old.serial, "new": serial})
            return b

    ALLOWED = {BindingState.PENDING: {BindingState.CALIBRATED, BindingState.FAULT},
               BindingState.CALIBRATED: {BindingState.CHALLENGED, BindingState.PENDING, BindingState.FAULT},
               BindingState.CHALLENGED: {BindingState.VERIFIED, BindingState.PENDING, BindingState.FAULT},
               BindingState.VERIFIED: {BindingState.PENDING, BindingState.FAULT}, BindingState.FAULT: {BindingState.PENDING}}

    def set_binding_state(self, station: str, role: str, state: BindingState, reason: str, user: str) -> Binding:
        with self._lock:
            b = self._bindings.get(role)
            if b is None:
                raise ServiceError("not_bound", f"Role '{role}' is not bound.", "Bind a camera first.")
            if state not in self.ALLOWED[b.state]:
                raise ServiceError("bad_transition", f"{b.state.value} -> {state.value} is not allowed.",
                                   "Follow PENDING > CALIBRATED > CHALLENGED > VERIFIED; a FAULT goes back to PENDING.")
            nb = Binding(station, role, b.serial, state, _iso(_now()), reason)
            self._bindings[role] = nb
            self._audit.log("camera.state", user, {"role": role, "from": b.state.value, "to": state.value, "reason": reason})
            return nb

    def open(self, station: str, role: str) -> _Handle:
        b = self.binding(station, role)
        if b is None:
            raise ServiceError("not_bound", f"No camera bound to '{role}'.", "Bind one on the Cameras page.")
        return _Handle(self, self._camera(b.serial).identity, role)

    def grab(self, station: str, role: str, timeout_ms: int = 1000) -> Frame:
        return self.open(station, role).grab(timeout_ms)

    def snapshot(self, serial: str) -> Frame:
        with self._lock:
            info = self._camera(serial)
            if not info.reachable:
                raise ServiceError("camera_unreachable", f"Camera {serial} does not answer.", "Check the cable, PoE port and camera LED (fault 2001).")
            self._frame += 1
            role = next((b.role for b in self._bindings.values() if b.serial == serial), "main")
            status = FrameStatus.OK if info.identity.production_allowed else FrameStatus.NON_PRODUCTION
            return Frame(render(4600 + self._frame, "side" if role == "side" else "main", None), self._frame, time.time_ns(), serial, status,
                         hashlib.sha256(serial.encode()).hexdigest()[:16])

    def preview(self, serial: str) -> Frame:
        """Live-view frame. Like the real fleet's fallback for drivers without a stream: a snapshot. (QA pass
        2026-11-25: the fake had no preview, so the Set-up-a-new-part camera step showed "Internal error" every 2 s.)"""
        return self.snapshot(serial)

    def apply_profile(self, station: str, role: str, profile: CameraProfile) -> AppliedSettings:
        with self._lock:
            b = self._bindings.get(role)
            if b is None:
                raise ServiceError("not_bound", f"No camera bound to '{role}'.", "Bind one on the Cameras page.")
            if not self._camera(b.serial).reachable:
                raise ServiceError("camera_unreachable", f"Camera {b.serial} does not answer.", "Check cable and power (fault 2001).")
            read = dict(profile.features)
            if role == "top" and "ExposureTime" in read:     # this sensor model rounds exposure to its 4 us raster
                read["ExposureTime"] = float(read["ExposureTime"]) - 4.0
            mism = {k: (v, read.get(k)) for k, v in profile.features.items() if read.get(k) != v}
            sha = CameraProfile(role, profile.imaging_class, read, profile.strobe).settings_sha256()
            return AppliedSettings(dict(profile.features), read, mism, sha)

    def health(self, station: str) -> list[HealthSample]:
        ts = _iso(self._t0 - dt.timedelta(minutes=5))
        out = []
        for i, b in enumerate(self._bindings.values()):
            m = {"focus_tenengrad": 412.0 - 3 * i, "tile_mean": 97.0 + 0.4 * i, "fiducial_dx_px": round(0.1 * i, 2), "mm_per_px": 0.25, "frame_drops": 0}
            warn, fault = [], []
            if b.role == "side":
                m["focus_tenengrad"] = 362.0
                warn.append("Focus 12 % below baseline: clean the lens and check the focus lock.")
            if b.state == BindingState.FAULT:
                m = {}
                fault.append("No frames for 47 min (fault 2001): check cable, PoE port and camera LED.")
            out.append(HealthSample(f"{station}/{b.role}", ts, m, warn, fault))
        return out

    def close_all(self) -> None:
        return None


# ------------------------------------------------------------------ library
class FakeLibrary:
    def write_meta(self, collection: str, metas: dict[str, dict[str, Any]]) -> None:
        """Extra metadata for pictures of a collection (the real library keeps it next to the files)."""
        with self._lock:
            self.__dict__.setdefault("_meta", {}).setdefault(collection, {}).update(dict(metas or {}))

    def __init__(self, t0: dt.datetime) -> None:
        self._lock = threading.RLock()
        self._cols = {"legacy-117": ("Legacy import: program 117 launch set", "legacy"), "challenge": ("Challenge parts (red rabbits)", "challenge"),
                      "evidence": ("Captured NG evidence", "evidence"), "uploads": ("Uploads", "upload")}
        self._items: dict[str, dict[str, Any]] = {}
        self._render: dict[str, tuple[int, str, str | None]] = {}
        self._arrays: dict[str, np.ndarray] = {}
        at = t0 - dt.timedelta(days=4)
        for i in range(24):
            seq = 3000 + i
            defect = ("clip1_missing", "wrong_color", "edge_short", None)[i % 4] if i % 3 == 0 else None
            role = "side" if defect == "wrong_color" else "main"
            self._put(f"lg117-{i + 1:04d}", "legacy-117", f"cap_{seq}.png", "ng" if defect else ("ok" if i < 20 else ""),
                      _iso(at + dt.timedelta(minutes=7 * i)), "import", (seq, role, defect))
        for part, defect in CHALLENGE_DEFECTS.items():
            self._put(f"ch-{part.lower()}", "challenge", f"{part}.png", "ng" if defect else "ok", _iso(at), "q.patel",
                      (3100 + int(part[-3:]), "side" if defect == "wrong_color" else "main", defect))
        for i, defect in enumerate(("clip1_missing", "dark", "edge_short")):
            self._put(f"ev-{i + 1:04d}", "evidence", f"ng_{4400 + i}.png", "ng", _iso(t0 - dt.timedelta(hours=5 - i)), "station", (4400 + i, "main", defect))

    def _put(self, iid: str, col: str, filename: str, label: str, at: str, user: str, params: tuple[int, str, str | None]) -> None:
        self._items[iid] = {"id": iid, "collection": col, "filename": filename, "width": W, "height": H, "label": label,
                            "added_at": at, "added_by": user, "path": "", "role": params[1], "notes": params[2] or ""}
        self._render[iid] = params

    def defect_of(self, image_id: str) -> tuple[int, str, str | None]:
        with self._lock:
            if image_id not in self._render:
                self.get(image_id)
                return (5000 + len(image_id), "main", None)
            return self._render[image_id]

    def collections(self) -> list[dict[str, Any]]:
        with self._lock:
            return [{"id": c, "label": label, "kind": kind, "count": sum(1 for i in self._items.values() if i["collection"] == c)}
                    for c, (label, kind) in self._cols.items()]

    def list(self, collection: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(i) for i in self._items.values() if collection in (None, i["collection"])][:limit]

    def get(self, image_id: str) -> dict[str, Any]:
        with self._lock:
            if image_id not in self._items:
                raise KeyError(image_id)
            return dict(self._items[image_id])

    def load(self, image_id: str) -> np.ndarray:
        with self._lock:
            self.get(image_id)
            if image_id not in self._arrays:
                seq, role, defect = self._render[image_id]
                self._arrays[image_id] = render(seq, role, defect)
            return self._arrays[image_id]

    def add(self, data: bytes, filename: str, collection: str, label: str = "", user: str = "") -> dict[str, Any]:
        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_UNCHANGED) if data else None
        if img is None:
            raise ServiceError("bad_image", f"{filename} is not a readable image.", "Upload PNG, BMP, TIFF or JPEG files.")
        if label not in ("ok", "ng", ""):
            raise ServiceError("bad_label", f"Unknown label '{label}'.", "Use ok, ng or no label.")
        with self._lock:
            self._cols.setdefault(collection, (collection, "upload"))
            iid = f"up-{len(self._items) + 1:04d}"
            self._items[iid] = {"id": iid, "collection": collection, "filename": filename, "width": int(img.shape[1]),
                                "height": int(img.shape[0]), "label": label, "added_at": _iso(_now()), "added_by": user,
                                "path": "", "role": "main", "notes": ""}
            self._arrays[iid] = img
            return dict(self._items[iid])

    def set_label(self, image_id: str, label: str, user: str) -> dict[str, Any]:
        if label not in ("ok", "ng", ""):
            raise ServiceError("bad_label", f"Unknown label '{label}'.", "Use ok, ng or no label.")
        with self._lock:
            self.get(image_id)
            self._items[image_id]["label"] = label
            return dict(self._items[image_id])

    def delete(self, image_id: str, user: str) -> dict[str, Any]:
        """Same contract as library.service.ImageLibraryImpl.delete (read-only kinds refused)."""
        with self._lock:
            item = self.get(image_id)
            label, kind = self._cols.get(item["collection"], (item["collection"], "upload"))
            if kind in ("legacy", "evidence", "challenge"):
                raise ServiceError("read-only", f"'{label}' is a read-only collection: its pictures cannot be deleted.",
                                   "Leave the picture as it is; clear its label if it should not be used.")
            self._items.pop(image_id)
            self._arrays.pop(image_id, None)
            self._render.pop(image_id, None)
            return {"id": image_id, "collection": item["collection"], "filename": item["filename"], "kept_at": ""}


# ------------------------------------------------------------------ station
class FakeStation:
    """Station state machine stand-in: readiness conditions, modes, triggers, results with lazily written evidence."""

    def __init__(self, programs: FakePrograms, fleet: FakeFleet, library: FakeLibrary, audit: FakeAudit,
                 evidence_dir: Path, t0: dt.datetime) -> None:
        self._lock = threading.RLock()
        self.programs, self.fleet, self.library, self.audit = programs, fleet, library, audit
        self.challenges: FakeChallenges | None = None
        self.plc: FakePlc | None = None
        self._dir, self._t0 = evidence_dir, t0
        self._results: list[InspectionResult] = []
        self._pending: dict[int, dict[str, Any]] = {}
        self._challenge_info: dict[int, tuple[str, list[dict[str, Any]]]] = {}
        self._mode, self._next_id, self._seq = "production", 10001, 4511
        self._counters = {"total": 1834, "ok": 1801, "ng": 29, "not_evaluated": 2, "timeout": 1, "aborted": 1,
                          "test": 0, "challenge": 0, "missed_triggers": 0}
        # like the real station: Test-mode results have their own counters (status "test_counters"); the trigger
        # counter of the top bar and the Run screen adds both (QA pass 2026-11-25: it stood still in Test mode here)
        self._test_counters = {"total": 0, "ok": 0, "ng": 0, "not_evaluated": 0, "timeout": 0, "aborted": 0}
        self._since = _iso(t0 - dt.timedelta(hours=5, minutes=12))
        self._faults: list[dict[str, Any]] = []
        self._listeners: list[Callable[..., None]] = []

    @property
    def mode(self) -> str:
        return self._mode

    # -- helpers
    def make(self, program: Program, seq: int, at: dt.datetime, *, defect: str | None, kind: str | None = None,
             source: str = "trigger", test: bool = False, challenge: ChallengePartSpec | None = None,
             images: dict[str, str] | None = None) -> InspectionResult:
        cut = {"timeout": "edge", "aborted": "locator"}.get(kind or "")
        tools = [] if kind == "none" else inspect(program, seq, defect, cut_after=cut)
        total, first, code = judge(program, tools) if tools else (TotalStatus.NONE, None, None)
        total = {"timeout": TotalStatus.TIMEOUT, "aborted": TotalStatus.ABORTED, "test": TotalStatus.TEST}.get(kind or "", total)
        timings = {t.tool_id: t.time_ms for t in tools}
        timings["acquire"] = 55.0 + (seq % 7) * 4.0
        timings["total"] = round(sum(timings.values()) + 12.0 + (1400.0 if kind == "timeout" else 0.0), 1)
        with self._lock:
            rid = self._next_id
            self._next_id += 1
            if challenge is not None:
                status_of = {t.tool_id: int(t.status) for t in tools}
                actual = TotalStatus.OK if total == TotalStatus.OK else TotalStatus.NG
                mism = [{"check": "total", "expected": TotalStatus(challenge.expected_total).name, "actual": actual.name}] \
                    if int(actual) != challenge.expected_total else []
                mism += [{"check": tid, "expected": ToolStatus(exp).name, "actual": ToolStatus(status_of.get(tid, 0)).name}
                         for tid, exp in challenge.expected_checks.items() if status_of.get(tid) != exp]
                total = TotalStatus.CHALLENGE_FAIL if mism else TotalStatus.CHALLENGE_PASS
                self._challenge_info[rid] = (actual.name, mism)
            roles = [c.role for c in program.cameras]
            self._pending[rid] = {role: (images or {}).get(role) or (seq, role, defect) for role in roles}
            serials = {role: b.serial for role in roles if (b := self.fleet.binding(STATION, role)) is not None}
            hashes = {c.role: CameraProfile(c.role, c.imaging_class, c.features, c.strobe).settings_sha256()[:16] for c in program.cameras}
            r = InspectionResult(rid, seq, program.number, program.revision, program.plc_signature(), 0, total, tools, first, code,
                                 serials, hashes, timings, _iso(at), _iso(at + dt.timedelta(milliseconds=timings["total"])),
                                 is_test=test or kind == "test", challenge_part=challenge.id if challenge else None,
                                 evidence={role: str(self._dir / f"{rid}_{role}.png") for role in roles}, source=source)
            self._results.append(r)
            return r

    def challenge_info(self, rid: int) -> tuple[str, list[dict[str, Any]]]:
        with self._lock:
            return self._challenge_info.get(rid, ("NONE", []))

    def raise_fault(self, code: int, text: str, action: str) -> None:
        with self._lock:
            if all(f["code"] != code for f in self._faults):
                self._faults.append({"code": code, "text": text, "action": action, "at": _iso(_now())})

    def clear_faults(self) -> list[dict[str, Any]]:
        """Fault Reset: clear latched faults whose cause is gone (heartbeat back, etc.); return the ones that stay."""
        with self._lock:
            hb_ok = self.plc is not None and self.plc.heartbeat_ok()
            self._faults = [f for f in self._faults if f["code"] == 1001 and not hb_ok]
            return list(self._faults)

    def seed_history(self) -> None:
        prog = self.programs.get(117, 12)
        specials = {5: "timeout", 9: "test", 12: "aborted", 17: "none", 21: "test"}
        n = 36
        for i in range(n):
            seq = 4476 + i
            kind = specials.get(i)
            defect = "clip1_missing" if i == n - 1 else scenario(seq)
            self.make(prog, seq, self._t0 - dt.timedelta(seconds=47 * (n - i)), defect=defect, kind=kind,
                      source="manual" if kind == "none" else "trigger")
        self._seq = 4476 + n

    def _conditions(self, prog: Program | None) -> list[dict[str, Any]]:
        bad = []
        for c in (prog.cameras if prog else []):
            b = self.fleet.binding(STATION, c.role)
            if b is None or b.state != BindingState.VERIFIED:
                bad.append(f"{c.role} is {b.state.value if b else 'not bound'}")
        sim = self._mode == "test"
        plc_ok = self.plc is not None and self.plc.heartbeat_ok()
        enabled = self.plc is not None and self.plc.trigger_enable
        required, why = self.challenges.required() if self.challenges else (False, "")
        chain = self.audit.verify_chain()
        rows = [
            ("program", "Approved program active", prog is not None, "No program is active.", "Open Programs and activate an approved program."),
            ("cameras", "Required cameras bound and VERIFIED", not bad, "Camera not verified: " + "; ".join(bad),
             "Cameras page: finish calibration and challenge, then verify the binding."),
            ("plc", "PLC connected, heartbeat alive", plc_ok or sim, "PLC heartbeat lost (fault 1001).",
             "Check the PLC mode and cables, then Fault Reset (PLC / IO page)."),
            ("trigger_enable", "PLC TriggerEnable set", enabled or sim, "TriggerEnable is off (line inhibit).",
             "The PLC must set TriggerEnable: check the line permissive on the PLC / IO page."),
            ("challenge", "Challenge parts passed (IATF 16949 10.2.4)", not required, why, "Run the challenge parts on the Challenge page."),
            ("faults", "No active fault", not self._faults, "Active fault: " + "; ".join(f"{f['code']} {f['text']}" for f in self._faults),
             self._faults[0]["action"] if self._faults else ""),
            ("storage", "Evidence storage writable", True, "", ""),
            ("audit", "Audit chain intact", bool(chain["ok"]), f"Audit chain broken at entry {chain.get('first_bad')}.",
             "Call Quality: the audit log was changed outside the application."),
        ]
        return [{"id": i, "label": label, "ok": bool(ok), "reason": "" if ok else reason, "action": "" if ok else action}
                for i, label, ok, reason, action in rows]

    # -- StationService
    def status(self) -> dict[str, Any]:
        with self._lock:
            prog = self.programs.active()
            conds = self._conditions(prog)
            reasons = [{"code": c["id"], "text": c["reason"], "action": c["action"]} for c in conds if not c["ok"]]
            prod = [r for r in reversed(self._results[-200:]) if not r.is_test and r.challenge_part is None]
            times = sorted(r.timings_ms["total"] for r in prod)
            pick = (lambda q: times[max(0, math.ceil(q * len(times)) - 1)]) if times else (lambda q: None)
            sig = prog.plc_signature() if prog else None
            return {"station_id": STATION, "state": "FAULT" if self._faults else ("READY" if not reasons else "NOT_READY"),
                    "mode": self._mode, "ready": not reasons, "online": self._mode == "production" and self.plc is not None and self.plc.heartbeat_ok(),
                    "active_program": {"number": prog.number, "revision": prog.revision, "name": prog.name, "signature": sig,
                                       "signature_hex": format_signature(sig)} if prog else None,
                    "not_ready": reasons, "conditions": conds, "counters": {**self._counters, "since": self._since},
                    "test_counters": {**self._test_counters, "since": self._since,
                                      "yield_pct": round(100.0 * self._test_counters["ok"] / self._test_counters["total"], 2)
                                      if self._test_counters["total"] else None},
                    "cycle_ms": {"n": len(times), "last": prod[0].timings_ms["total"] if prod else None, "p50": pick(0.5),
                                 "p95": pick(0.95), "max": times[-1] if times else None},
                    "faults": [dict(f) for f in self._faults], "part_seq": self._seq,
                    "last_result_id": self._results[-1].inspection_id if self._results else None}

    def set_mode(self, mode: str, user: str) -> dict[str, Any]:
        mode = {"run": "production", "setup": "test", "simulation": "test"}.get(mode, mode)
        if mode not in ("production", "test"):
            raise ServiceError("bad_mode", f"Unknown mode '{mode}'.", "Use production or test.")
        with self._lock:
            old, self._mode = self._mode, mode
        self.audit.log("station.mode", user, {"from": old, "to": mode})
        self._notify("status", None)
        return self.status()

    def trigger(self, *, source: str = "software", part_seq: int | None = None, test: bool = False,
                challenge_part: str | None = None) -> InspectionResult:
        with self._lock:
            prog = self.programs.active()
            if prog is None:
                raise ServiceError("no_program", "No program is active.", "Open Programs and activate an approved program.")
            if source == "software" and self._mode == "production":
                raise ServiceError("trigger_mode", "Software trigger is refused in Production mode.", "Switch to Test mode.")
            if source == "plc":
                blocking = [c for c in self._conditions(prog) if not c["ok"]]
                if blocking:
                    raise ServiceError("not_ready", "Station not ready: " + "; ".join(c["reason"] for c in blocking), blocking[0]["action"])
            spec = next((c for c in prog.challenge_parts if c.id == challenge_part), None) if challenge_part else None
            if challenge_part and spec is None:
                raise ServiceError("unknown_part", f"{challenge_part} is not in the catalogue of program {prog.number}.", "Pick a listed part.")
            self._seq = part_seq if part_seq else self._seq + 1
            seq = self._seq
        defect = CHALLENGE_DEFECTS.get(spec.id) if spec else scenario(seq)
        is_test = test or (source == "software")
        r = self.make(prog, seq, _now(), defect=defect, kind="test" if (test and source == "plc") else None,
                      source=source, test=is_test, challenge=spec)
        self._count(r)
        self._notify("result", r)
        return r

    def run_challenge_image(self, prog: Program, spec: ChallengePartSpec, image_id: str) -> InspectionResult:
        seq, role, defect = self.library.defect_of(image_id)
        r = self.make(prog, seq, _now(), defect=defect, source="challenge", challenge=spec, images={role: image_id})
        self._count(r)
        self._notify("result", r)
        return r

    def run_on_images(self, program_number: int, images: dict[str, str], *, revision: int | None = None,
                      source: str = "replay") -> InspectionResult:
        prog = self.programs.get(program_number, revision)
        unknown = sorted(set(images) - {c.role for c in prog.cameras})
        if unknown or not images:
            raise ServiceError("bad_roles", f"Program {prog.number} has no camera role(s) {unknown or '(none given)'}.",
                               "Give one library image per camera role of the program.")
        seq, _, defect = self.library.defect_of(next(iter(images.values())))
        r = self.make(prog, seq, _now(), defect=defect, source=source, test=True, images=images)
        self._count(r)
        self._notify("result", r)
        return r

    def _count(self, r: InspectionResult) -> None:
        with self._lock:
            if r.challenge_part is not None:
                self._counters["challenge"] += 1
            elif r.is_test:
                self._counters["test"] += 1
                self._test_counters["total"] += 1
                key = r.total.name.lower()
                if key in self._test_counters:
                    self._test_counters[key] += 1
            else:
                self._counters["total"] += 1
                key = r.total.name.lower()
                if key in self._counters:
                    self._counters[key] += 1

    def _notify(self, kind: str, payload: Any) -> None:
        for fn in list(self._listeners):
            try:
                fn(payload) if kind == "result" else fn({"type": kind})
            except Exception:  # noqa: BLE001 - one broken listener must not stop the station
                pass

    def results(self, limit: int = 100, offset: int = 0, filters: dict[str, Any] | None = None) -> list[InspectionResult]:
        f = filters or {}

        def when(value: str) -> dt.datetime:
            t = dt.datetime.fromisoformat(value)
            return t if t.tzinfo else t.astimezone()

        def keep(r: InspectionResult) -> bool:
            checks = [("total", lambda v: int(r.total) in ([int(x) for x in v] if isinstance(v, (list, tuple, set)) else [int(v)])),
                      ("program", lambda v: r.program_number == v), ("program_number", lambda v: r.program_number == v),
                      ("source", lambda v: r.source == v), ("is_test", lambda v: bool(r.is_test) == bool(v)),
                      ("challenge", lambda v: (r.challenge_part is not None) == bool(v)), ("first_fail", lambda v: r.first_fail == v),
                      ("since", lambda v: when(r.started_at) >= when(v)), ("until", lambda v: when(r.started_at) <= when(v))]
            return all(test(f[k]) for k, test in checks if k in f)

        with self._lock:
            rows = [r for r in reversed(self._results) if keep(r)]
        return rows[offset:offset + limit]

    def count_results(self, filters: dict[str, Any] | None = None) -> int:
        return len(self.results(limit=10 ** 9, offset=0, filters=filters))

    def stats_cleared(self, program: int) -> dict[str, Any] | None:
        mark = self.__dict__.get("_stats_marks", {}).get(int(program))
        return dict(mark) if mark else None

    def clear_stats(self, program: int, user: str) -> dict[str, Any]:
        with self._lock:
            ids = [r.inspection_id for r in self._results if r.program_number == int(program)]
        mark = {"after_id": max(ids) if ids else 0, "by": user,
                "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
        self.__dict__.setdefault("_stats_marks", {})[int(program)] = mark
        return dict(mark)

    def result(self, inspection_id: int) -> InspectionResult:
        with self._lock:
            r = next((x for x in self._results if x.inspection_id == inspection_id), None)
            if r is None:
                raise KeyError(inspection_id)
            pending = self._pending.pop(inspection_id, None)
            if pending:
                self._dir.mkdir(parents=True, exist_ok=True)
                for role, src in pending.items():
                    img = self.library.load(src) if isinstance(src, str) else render(*src)
                    ok, buf = cv2.imencode(".png", img)
                    if ok:
                        buf.tofile(r.evidence[role])
            return r

    def reset_counters(self, user: str) -> dict[str, Any]:
        with self._lock:
            self._counters = {k: 0 for k in self._counters}
            self._test_counters = {k: 0 for k in self._test_counters}
            self._since = _iso(_now())
        self.audit.log("station.reset_counters", user)
        return self.status()

    def add_listener(self, fn: Callable[..., None]) -> None:
        with self._lock:
            self._listeners.append(fn)

    def remove_listener(self, fn: Callable[..., None]) -> None:
        with self._lock:
            if fn in self._listeners:
                self._listeners.remove(fn)


# ------------------------------------------------------------------ challenge parts
class FakeChallenges:
    INTERVAL = dt.timedelta(hours=8)

    def __init__(self, station: FakeStation, programs: FakePrograms, audit: FakeAudit) -> None:
        self._lock = threading.RLock()
        self.station, self.programs, self.audit = station, programs, audit
        self._records: list[dict[str, Any]] = []
        self._why: str | None = None
        self._passed: set[str] = set()
        self._last_pass: tuple[dt.datetime, str] | None = None
        self._window: tuple[int, int] | None = None

    def seed(self, t0: dt.datetime) -> None:
        prog = self.programs.get(117, 12)
        parts = {c.id: c for c in prog.challenge_parts}
        plan = [("CH-102", t0 - dt.timedelta(hours=26), None), ("CH-102", t0 - dt.timedelta(hours=25, minutes=20), "wrong_color")]
        plan += [(cid, t0 - dt.timedelta(hours=2, minutes=10 - i), CHALLENGE_DEFECTS[cid]) for i, cid in enumerate(parts)]
        for cid, at, defect in plan:
            r = self.station.make(prog, 3100 + int(cid[-3:]), at, defect=defect, source="challenge", challenge=parts[cid])
            self._record(prog, parts[cid], "j.smith", r, at)

    def required(self) -> tuple[bool, str]:
        with self._lock:
            prog = self.programs.active()
            if prog is None:
                return False, ""
            if self._window != (prog.number, prog.revision):
                return True, f"Program changed to {prog.number} r{prog.revision}: challenge parts must pass before production."
            if self._why:
                return True, self._why
            if self._last_pass and _now() > self._last_pass[0] + self.INTERVAL:
                return True, f"The {int(self.INTERVAL.total_seconds() // 3600)} h challenge interval has elapsed."
            return False, ""

    def request(self, why: str) -> None:
        with self._lock:
            self._why, self._passed = why, set()

    def _record(self, prog: Program, spec: ChallengePartSpec, user: str, r: InspectionResult, at: dt.datetime) -> dict[str, Any]:
        actual, mism = self.station.challenge_info(r.inspection_id)
        passed = r.total == TotalStatus.CHALLENGE_PASS
        with self._lock:
            rec = {"id": len(self._records) + 1, "part_id": spec.id, "description": spec.description, "program_number": prog.number,
                   "program_revision": prog.revision, "signature_hex": format_signature(prog.plc_signature()), "user": user,
                   "at": _iso(at), "passed": passed, "expected": TotalStatus(spec.expected_total).name, "actual": actual,
                   "mismatches": mism, "inspection_id": r.inspection_id}
            self._records.append(rec)
            if passed:
                due = self.required()[0]
                self._passed = (self._passed | {spec.id}) if due else set()   # passes count only inside a due window
                # QA3-B #20: like runtime/challenge.py _check_window, a full pass is stamped only while a challenge is
                # due; re-running one good part afterwards does not restart the 8 h window
                if due and self._passed >= {c.id for c in prog.challenge_parts}:
                    self._why, self._last_pass, self._window = None, (at, user), (prog.number, prog.revision)
                    self._passed = set()
            else:
                self._why, self._passed = f"Challenge part {spec.id} failed at {at.astimezone().strftime('%H:%M')}.", set()
        if not passed:
            self.station.raise_fault(6002, "Challenge part failed",
                                     "Reaction plan: contain all parts since the last passed challenge; call Quality and Engineering; do not run.")
        self.audit.append(at, "challenge.pass" if passed else "challenge.fail", user, {"part": spec.id, "inspection_id": r.inspection_id})
        return rec

    def status(self) -> dict[str, Any]:
        required, why = self.required()
        prog = self.programs.active()
        with self._lock:
            due = self._last_pass[0] + self.INTERVAL if self._last_pass else None
            soon = due is not None and due - _now() < dt.timedelta(minutes=30)
            return {"required": required, "why": why, "state": "NO_PROGRAM" if prog is None else ("REQUIRED" if required else ("DUE_SOON" if soon else "PASSED")),
                    "last_pass_at": _iso(self._last_pass[0]) if self._last_pass else None, "last_pass_by": self._last_pass[1] if self._last_pass else None,
                    "due_at": _iso(due) if due else None, "interval_h": 8, "clause": "IATF 16949 10.2.4",
                    "program": {"number": prog.number, "revision": prog.revision} if prog else None,
                    "parts": [{"id": c.id, "description": c.description, "passed": c.id in self._passed} for c in (prog.challenge_parts if prog else [])],
                    "reaction_plan": "On a failed challenge: contain all parts since the last passed challenge, call Quality and Engineering, do not run."}

    def catalogue(self, program_number: int) -> list[dict[str, Any]]:
        prog = self.programs.get(program_number)
        with self._lock:
            out = []
            for c in prog.challenge_parts:
                last = next((r for r in reversed(self._records) if r["part_id"] == c.id and r["program_number"] == prog.number), None)
                out.append({"id": c.id, "description": c.description, "storage": c.storage, "expected_total": c.expected_total,
                            "expected_total_name": TotalStatus(c.expected_total).name,
                            "expected_checks": [{"tool_id": t, "name": (prog.tool(t).name if prog.tool(t) else t), "expected": ToolStatus(s).name}
                                                for t, s in c.expected_checks.items()],
                            "passed_in_window": c.id in self._passed, "last_run_at": last["at"] if last else None,
                            "last_result": ("PASS" if last["passed"] else "FAIL") if last else None, "library_image": f"ch-{c.id.lower()}"})
            return out

    def run(self, part_id: str, user: str, image_id: str | None = None) -> dict[str, Any]:
        prog = self.programs.active()
        if prog is None:
            raise ServiceError("no_program", "No program is active.", "Activate a program first.")
        spec = next((c for c in prog.challenge_parts if c.id == part_id), None)
        if spec is None:
            raise ServiceError("unknown_part", f"{part_id} is not in the catalogue of program {prog.number}.", "Pick a part from the catalogue.")
        r = self.station.run_challenge_image(prog, spec, image_id) if image_id else \
            self.station.trigger(source="challenge", challenge_part=part_id)
        rec = self._record(prog, spec, user, r, _now())
        return {"record": rec, "passed": rec["passed"], "inspection_id": r.inspection_id, "status": self.status()}

    def records(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in reversed(self._records[-limit:])]


# ------------------------------------------------------------------ PLC
FAULTS = [
    (1001, "Fault", "PLC heartbeat lost", "PLC in Program mode, connection closed, cable or switch", "Check PLC mode, the vision module status in Studio 5000 and the cables; then Fault Reset", "Hold station; reject parts in process"),
    (1002, "Fault", "Vision application not responding", "Inspection process hung or restarting", "Wait 30 s for the auto-restart; if it persists restart the service from Diagnostics and call controls", "Hold; reject in process"),
    (1003, "Fault", "Interface version mismatch", "AOI/UDT and vision software from different releases", "Load the matching AOI/UDT (version on Diagnostics) or roll back the vision software", "Hold"),
    (1201, "Fault", "Inspection result timeout", "Cycle exceeded MaxCycle", "See Diagnostics > timing; check part presentation and lighting; raise MaxCycle only with engineering approval", "Reject part"),
    (1202, "Fault", "Result does not match part", "PartSeq echo mismatch (stale or out-of-order result)", "Fault Reset; if repeated, check that the PLC writes PartSeq before the trigger", "Reject; hold after 2"),
    (1203, "Fault", "Result buffer overflow", "PLC not acknowledging fast enough", "Check ResultAck logic and PLC scan time; clear with Reset", "Reject parts with missing results"),
    (2001, "Fault", "Camera not connected", "Cable, power or PoE, IP conflict", "Check the camera LED, the cable at camera and PC port, the PoE switch port; Diagnostics > Camera check", "Hold"),
    (2002, "Fault", "Camera settings not applied", "Camera rejected exposure/gain", "Re-load the program; if it persists replace the camera (procedure M-03)", "Hold"),
    (2003, "Fault", "Camera serial differs from manifest", "Camera replaced or swapped", "If replaced on purpose: Cameras > Accept replacement, then run the verification wizard", "Hold until challenge passes"),
    (2004, "Fault", "No image after trigger", "Trigger wiring, trigger mode, cable", "Check the trigger LED at the camera and the photo-eye; PLC / IO > trigger line", "Reject; hold after 3"),
    (2101, "Warn", "Missed trigger", "Trigger while busy: parts too close, photo-eye bounce", "Check part spacing and photo-eye alignment; see MissedTriggerCount", "Reject part"),
    (2201, "Fault", "Image too dark / too bright", "Light off, PLC light enable off, lens cap, dirty window", "Check the light controller power and enable output; clean the window; compare with the reference image", "Hold"),
    (2202, "Warn", "Focus check low", "Lens bumped or dirty", "Clean the lens; check the focus lock against the settings sheet", "Continue; hold if Fault"),
    (3001, "Fault", "Program number not found", "Wrong number from the PLC or HMI", "Check the requested number against the program list (Programs page)", "Hold"),
    (3002, "Fault", "Program not approved", "Draft or unapproved revision", "Ask engineering to approve, or select the approved revision", "Hold"),
    (3003, "Fault", "Program signature mismatch", "Program file changed outside the approval process", "Restore the approved revision from backup; investigate the change log", "Hold"),
    (4001, "Warn", "Inspection slow", "Cycle near MaxCycle", "Check CPU load and image size; inform engineering", "Continue"),
    (5001, "Warn", "Disk space low", "Evidence storage", "Run archive/cleanup; check the retention policy", "Continue"),
    (5002, "Fault", "Disk full", "Evidence storage", "Free space now: archive evidence or replace the disk (no evidence = no pass)", "Hold"),
    (6001, "Status", "Challenge part required", "Restart, program change, interval due", "Load the challenge parts from red-rabbit storage and run Challenge", "Production blocked"),
    (6002, "Fault", "Challenge part failed", "Inspection cannot detect the defect", "Reaction plan: contain parts since the last pass; call Quality and Engineering; do not run", "Hold, MES alert"),
    (6004, "Warn", "Output forcing active", "Maintenance forcing", "Release the forces on the PLC / IO page", "Production blocked"),
]
NOT_READY_BITS = {"mode": 1, "trigger_enable": 2, "program": 3, "cameras": 4, "challenge": 7, "faults": 9, "plc": 10, "storage": 12}


class FakePlc:
    """Virtual PLC driving the station through the v1.0 handshake (strict lock-step), with a transition trace."""

    def __init__(self, station: FakeStation, programs: FakePrograms, challenges: FakeChallenges, audit: FakeAudit) -> None:
        self._lock = threading.RLock()
        self.station, self.programs, self.challenges, self.audit = station, programs, challenges, audit
        self.running = self.heartbeat = self.trigger_enable = True
        self.test_mode = self.challenge_mode = self.result_valid = self.result_ok = self.result_ng = self.toggle = False
        self.part_seq, self.program_req = 4511, 117
        self._start = time.monotonic()
        self._hb_stopped: float | None = None
        self.timeline: deque[dict[str, Any]] = deque(maxlen=500)
        self._last: InspectionResult | None = None

    def heartbeat_ok(self) -> bool:
        return self.running and self.heartbeat      # lock-free on purpose: called under the station lock

    def _ms(self) -> float:
        return round((time.monotonic() - self._start) * 1000.0, 1)

    def _edge(self, t: float, signal: str, value: int, direction: str) -> None:
        self.timeline.append({"t_ms": round(t, 1), "signal": signal, "value": value, "dir": direction})

    def _cycle(self, r: InspectionResult) -> None:
        t, total = self._ms(), r.timings_ms.get("total", 100.0)
        for dt_ms, sig, val, d in ((0, "Trigger", 1, "out"), (3, "TriggerAck", 1, "in"), (4, "Busy", 1, "in"),
                                   (r.timings_ms.get("acquire", 60.0), "ExposureComplete", 1, "in"), (total, "Busy", 0, "in"),
                                   (total + 1, "ResultValid", 1, "in"), (total + 1, "ResultOK" if r.total == TotalStatus.OK else "ResultNG", 1, "in"),
                                   (total + 12, "Trigger", 0, "out"), (total + 13, "TriggerAck", 0, "in"), (total + 14, "ExposureComplete", 0, "in")):
            self._edge(t - total - 14 + dt_ms, sig, val, d)
        self._last, self.result_valid, self.toggle = r, True, not self.toggle
        self.result_ok, self.result_ng = r.total == TotalStatus.OK and not r.is_test, r.total != TotalStatus.OK or r.is_test

    def snapshot(self) -> dict[str, Any]:
        st = self.station.status()
        with self._lock:
            now, ok = time.monotonic(), self.heartbeat_ok()
            hb = int((now - self._start) / 0.2) if ok else int(((self._hb_stopped or now) - self._start) / 0.2)
            required = any(c["id"] == "challenge" and not c["ok"] for c in st["conditions"])
            mask = sum(1 << NOT_READY_BITS[c["id"]] for c in st["conditions"] if not c["ok"] and c["id"] in NOT_READY_BITS)
            prog, last, fault = st["active_program"] or {}, self._last, st["faults"][0] if st["faults"] else None
            bits_in = [("SystemReady", 0, True), ("Online", 1, st["online"]), ("TriggerReady", 2, st["ready"] and not self.result_valid),
                       ("TriggerAck", 3, False), ("ExposureComplete", 4, False), ("Busy", 5, False), ("ResultValid", 6, self.result_valid),
                       ("ResultToggle", 7, self.toggle), ("ResultOK", 8, self.result_valid and self.result_ok),
                       ("ResultNG", 9, self.result_valid and self.result_ng), ("MissedTrigger", 11, False), ("Fault", 19, fault is not None),
                       ("TestModeActive", 21, self.test_mode), ("ChallengeModeActive", 22, self.challenge_mode),
                       ("ChallengeRequired", 23, required), ("ChallengePassed", 24, not required), ("ConfigLocked", 26, st["mode"] == "production"),
                       ("PLCHeartbeatOK", 27, ok), ("StorageOK", 29, True), ("ResultIsTest", 30, bool(last and (last.is_test or last.challenge_part)))]
            words_in = [("NotReadyReasons", 1, mask, [c["reason"] for c in st["conditions"] if not c["ok"]]),
                        ("VisionStatePackML", 3, 11 if fault else (6 if st["ready"] else 4), None), ("HeartbeatEcho", 4, hb, None),
                        ("VisionHeartbeat", 5, int((now - self._start) / 0.1), None), ("ActiveProgramNumber", 6, prog.get("number", 0), None),
                        ("ActiveProgramRevision", 7, prog.get("revision", 0), None),
                        ("ActiveProgramSignature", 8, prog.get("signature") or 0, prog.get("signature_hex")),
                        ("FaultCode", 10, fault["code"] if fault else 0, fault["text"] if fault else None),
                        ("Res.PartSeqEcho", 18, last.part_seq if last else 0, None), ("Res.InspectionID", 19, last.inspection_id if last else 0, None),
                        ("Res.TotalStatusCode", 23, int(last.total) if last else 0, last.total.name if last else None),
                        ("Res.ReasonCode", 27, last.reason_code or 0 if last else 0, None),
                        ("Res.CycleTime_ms", 28, int(last.timings_ms.get("total", 0)) if last else 0, None),
                        ("TotalCount", 75, st["counters"]["total"], None), ("OKCount", 76, st["counters"]["ok"], None),
                        ("NGCount", 77, st["counters"]["ng"], None), ("InterfaceVersion", 99, 0x0100, "16#0100")]
            bits_out = [("TriggerEnable", 0, self.trigger_enable), ("Trigger", 1, False), ("ResultAck", 2, False), ("BufferResultsEnable", 3, False),
                        ("FaultReset", 6, False), ("SetOffline", 8, not self.running), ("TestMode", 9, self.test_mode), ("ChallengeMode", 10, self.challenge_mode)]
            words_out = [("PLC_Heartbeat", 1, hb, None), ("ProgramNumberReq", 2, self.program_req, None), ("VariantNumber", 3, 0, None),
                         ("PartSeq", 4, self.part_seq, None), ("ChallengePartID", 10, 0, None), ("InterfaceVersionExpected", 31, 0x0100, "16#0100")]
            return {
                "connection": {"state": "connected" if self.running else "stopped", "transport": "virtual (in-process)", "rpi_ms": 10,
                               "last_packet_age_ms": 4 if self.running else None, "owner": "virtual PLC"},
                "owner": "virtual PLC",
                "heartbeat": {"plc_ok": ok, "plc_counter": hb, "plc_age_ms": round(((now - self._start) % 0.2) * 1000) if ok else round((now - (self._hb_stopped or now)) * 1000),
                              "vision_age_ms": round(((now - self._start) % 0.1) * 1000), "stale_after_ms": 1000},
                "inputs": {"bits": [{"name": n, "dint": 0, "bit": b, "value": bool(v)} for n, b, v in bits_in],
                           "words": [{"name": n, "dint": d, "value": v, "decoded": x} for n, d, v, x in words_in]},
                "outputs": {"bits": [{"name": n, "dint": 0, "bit": b, "value": bool(v)} for n, b, v in bits_out],
                            "words": [{"name": n, "dint": d, "value": v, "decoded": x} for n, d, v, x in words_out]},
                "timeline": list(self.timeline), "now_ms": self._ms(),
                # QA3: page-plc.js reads virtual_plc.running (the real runtime's key); without it the panel stayed "Stopped"
                "virtual_plc": {"running": self.running, "heartbeat": self.heartbeat},
                "fault": fault, "virtual": {"running": self.running, "heartbeat": self.heartbeat, "trigger_enable": self.trigger_enable,
                                            "test_mode": self.test_mode, "result_valid": self.result_valid, "part_seq": self.part_seq,
                                            "program_req": self.program_req}}

    def virtual_plc(self, action: str, **kw: Any) -> dict[str, Any]:
        user = str(kw.pop("user", "") or "plc")
        with self._lock:
            msg = self._apply(action, user, kw)
            self.audit.log("plc.virtual", user, {"action": action, **kw})
        return {"ok": True, "action": action, "message": msg, "snapshot": self.snapshot()}

    def _apply(self, action: str, user: str, kw: dict[str, Any]) -> str:
        t = self._ms()
        if action in ("start", "heartbeat_on"):
            self.running = self.running or action == "start"
            self.heartbeat, self._hb_stopped = True, None
            return "PLC running, heartbeat alive. Press Fault Reset to clear fault 1001."
        if action in ("stop", "heartbeat_off"):
            self.running = self.running and action != "stop"
            self.heartbeat, self._hb_stopped = False, time.monotonic()
            self.station.raise_fault(1001, "PLC heartbeat lost", FAULTS[0][4])
            return "Heartbeat stopped: the station holds with fault 1001."
        if action == "load_program":
            number = int(kw.get("number") or 0)
            try:
                prog = self.programs.get(number)
            except KeyError:
                raise ServiceError("program_not_found", f"Program {number} does not exist (fault 3001).", FAULTS[13][4]) from None
            self.programs.activate(number, prog.revision, user)
            self.program_req = number
            self.challenges.request(f"Program changed to {number} r{prog.revision}.")
            return f"Program {number} r{prog.revision} loaded; challenge parts required."
        if action == "trigger":
            if not self.running:
                raise ServiceError("plc_stopped", "The virtual PLC is stopped.", "Press Start.")
            if self.result_valid:
                raise ServiceError("result_not_acked", "The previous result is not acknowledged (strict lock-step).", "Press Ack (ResultAck) first.")
            seq = int(kw.get("part_seq") or kw.get("part_number") or 0)
            self.part_seq = seq if seq > 0 else self.part_seq + 1
            r = self.station.trigger(source="plc", part_seq=self.part_seq, test=self.test_mode)
            self._cycle(r)
            return f"Part {self.part_seq}: {r.total.name} (inspection {r.inspection_id})."
        if action == "ack":
            if not self.result_valid:
                raise ServiceError("nothing_to_ack", "No result is waiting for acknowledgement.", "Trigger a part first.")
            for dt_ms, sig, val, d in ((0, "ResultAck", 1, "out"), (2, "ResultValid", 0, "in"), (2, "ResultOK" if self.result_ok else "ResultNG", 0, "in"), (12, "ResultAck", 0, "out")):
                self._edge(t + dt_ms, sig, val, d)
            self.result_valid = False
            return "Result acknowledged."
        if action == "reset":
            self.running = self.heartbeat = self.trigger_enable = True
            self.test_mode = self.challenge_mode = self.result_valid = False
            self._hb_stopped = None
            self.timeline.clear()
            return "Virtual PLC reset to its power-up state."
        if action == "fault_reset":
            remaining = self.station.clear_faults()
            return "Faults cleared." if not remaining else "Still active: " + ", ".join(str(f["code"]) for f in remaining)
        if action == "request_challenge":
            self.challenges.request("Challenge requested by the PLC (ChallengeMode).")
            return "Challenge parts required."
        if action in ("inhibit", "test_mode"):
            on = kw.get("on", True) not in (False, 0, "0", "false")
            if action == "inhibit":
                self.trigger_enable = not on
                return "TriggerEnable off (inhibit)." if on else "TriggerEnable on."
            self.test_mode = on
            return "Test mode on: results are flagged test." if on else "Test mode off."
        raise ServiceError("unknown_action", f"Unknown virtual PLC action '{action}'.", "Use the panel buttons.")

    def fault_table(self) -> list[dict[str, Any]]:
        return [{"code": c, "severity": s, "text": t, "cause": ca, "action": a, "plc_action": p} for c, s, t, ca, a, p in FAULTS]

    def tag_export(self) -> dict[str, str]:
        snap = self.snapshot()

        def udt(name: str, asm: dict[str, Any], size: int) -> str:
            members = "\n".join(f'    <Member Name="{w["name"].replace(".", "_")}" DataType="DINT" Dimension="0" Radix="Decimal"/><!-- DINT {w["dint"]} -->'
                                for w in asm["words"])
            return (f'<?xml version="1.0" encoding="UTF-8"?>\n<RSLogix5000Content SchemaRevision="1.0" TargetName="{name}" TargetType="DataType">\n'
                    f'  <DataType Name="{name}" Family="NoFamily" Class="User"><!-- {size} DINT -->\n  <Members>\n'
                    f'    <Member Name="Status" DataType="DINT" Dimension="0" Radix="Binary"/>\n{members}\n  </Members>\n  </DataType>\n</RSLogix5000Content>\n')

        tags = ["name,direction,dint,bit,description"]
        tags += [f'{b["name"]},{d},{b["dint"]},{b["bit"]},' for d, k in (("in", "inputs"), ("out", "outputs")) for b in snap[k]["bits"]]
        tags += [f'{w["name"]},{d},{w["dint"]},,' for d, k in (("in", "inputs"), ("out", "outputs")) for w in snap[k]["words"]]
        modbus = ["register,name,type,access"] + [f'{30001 + 2 * w["dint"]},{w["name"]},DINT (2 registers; low word first),read'
                                                    for w in snap["inputs"]["words"]]
        return {"UDT_CLCVis_In.L5X": udt("UDT_CLCVis_In", snap["inputs"], 100), "UDT_CLCVis_Out.L5X": udt("UDT_CLCVis_Out", snap["outputs"], 32),
                "CLCVision_tags.csv": "\n".join(tags) + "\n", "CLCVision_modbus_map.csv": "\n".join(modbus) + "\n"}


# ------------------------------------------------------------------ assembly
def _real_engine() -> Any:
    """The real inspection engine for Program Studio on the fake app: its tool palette (tool types), Run and Teach.
    Without it the Studio add-tool palette was empty there (lane DEFECT, 2026-11-25). The fake station keeps its own
    analytic engine for triggers, so the fake app's results and seeded history are unchanged."""
    try:
        from .. import engine
    except Exception:  # noqa: BLE001 - a fake app without the engine still serves every other page
        return None
    return engine


def build_fake_context(data_dir: Path | None = None) -> AppContext:
    """A complete AppContext. Without data_dir a private temp folder is used and removed with the context."""
    t0 = _now().replace(microsecond=0)
    folder = Path(data_dir) if data_dir is not None else Path(tempfile.mkdtemp(prefix="clcv-fake-"))
    audit = FakeAudit()
    seed_events = [("program.approve", "q.patel", {"number": 117, "revision": 12}), ("program.activate", "e.jones", {"number": 117, "revision": 12}),
                   ("camera.state", "t.nguyen", {"role": "main", "to": "VERIFIED"}), ("station.mode", "t.nguyen", {"from": "test", "to": "production"}),
                   ("user.switch", "j.smith", {"role": "operator"})]
    for i, (event, user, details) in enumerate(seed_events):
        audit.append(t0 - dt.timedelta(days=3, hours=-i), event, user, details)
    programs, fleet, library = FakePrograms(t0, audit), FakeFleet(t0, audit), FakeLibrary(t0)
    station = FakeStation(programs, fleet, library, audit, folder / "evidence", t0)
    challenges = FakeChallenges(station, programs, audit)
    station.challenges = challenges
    challenges.seed(t0)
    station.clear_faults()                    # the seeded historical challenge failure was handled yesterday
    station.plc = FakePlc(station, programs, challenges, audit)
    station.seed_history()
    ctx = AppContext(fleet=fleet, programs=programs, station=station, challenges=challenges, plc=station.plc, audit=audit,
                     library=library, settings=Settings(data_dir=folder, station_id=STATION, port=8781),
                     engine=_real_engine())
    if data_dir is None:
        weakref.finalize(ctx, shutil.rmtree, str(folder), True)
    return ctx


def main() -> None:
    """Serve the fake context on 127.0.0.1:8781 (visual checks; never the production ports 8765/8780)."""
    import logging

    from .app import create_app, serve
    logging.basicConfig(level=logging.INFO)
    serve(create_app(build_fake_context(), version="fake"), host="127.0.0.1", port=8781)


if __name__ == "__main__":
    main()
