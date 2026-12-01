"""Optional automatic program selection on trigger (station setting, OFF by default).

When enabled, every trigger first identifies the part in the overview image (insights/identify.py: the active
programs' locators only) and, if another program matches with at least the minimum confidence, that program judges
the part and becomes the station's selected program. The decision - confirmed, switched, kept (not confident) or
refused - is recorded in the result as a non-gating report-only pseudo tool "_identify" (never changes OK/NG by itself)
plus a timings_ms["identify"] entry, and every switch is an audited program selection (station.program_select by user
"auto-select").

Safety rules (from the original station's auto-select: never guess, keep the current recipe when unsure):
* Production mode refuses it unless "allow_in_production" was set explicitly (quality role, audited): in production
  the PLC normally selects the program, and a station that silently changes program changes what the PLC is told.
* Only programs with an active approved revision are candidates; a switch goes through load_program (approval state,
  signature integrity, gating checks) and the normal readiness reasons, so nothing unapproved ever judges a part.
* Challenge parts and setup trials never auto-select.
* Camera settings follow the judging program: the frame is reused only when the new program uses the same camera
  roles with identical settings and no aimed shots; otherwise the new program's settings are written and the part is
  grabbed again.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from ..model.program import Program
from ..model.required_checks import config_errors
from ..model.results import InspectionResult, ToolResult
from ..model.status import ToolStatus
from .services import ServiceError

KV_AUTO_SELECT = "station.auto_select"
IDENTIFY_TOOL_ID = "_identify"
DEFAULTS: dict[str, Any] = {"enabled": False, "min_confidence": 0.6, "allow_in_production": False}
USER = "auto-select"

# Test set (night of 2026-11-23): in Test mode the station can tell apart a chosen set of programs on trial (drafts
# allowed, e.g. the white and the black arch liner) and judge each part with the one that recognises it. Results stay
# TEST results; every switch is an audited trial start by user "auto-identify". Production never uses the test set.
KV_TEST_SET = "station.test_set"
TEST_SET_USER = "auto-identify"
TEST_SET_MAX = 9
TEST_SET_DEFAULTS: dict[str, Any] = {"enabled": False, "programs": [], "min_confidence": 0.6}


def normalise(raw: Any) -> dict[str, Any]:
    out = dict(DEFAULTS)
    if isinstance(raw, dict):
        out.update({k: raw[k] for k in DEFAULTS if k in raw})
    out["enabled"] = bool(out["enabled"])
    out["allow_in_production"] = bool(out["allow_in_production"])
    try:
        out["min_confidence"] = float(out["min_confidence"])
    except (TypeError, ValueError):
        out["min_confidence"] = DEFAULTS["min_confidence"]
    return out



def normalise_test_set(raw: Any) -> dict[str, Any]:
    """{"enabled": bool, "programs": [{"number", "revision"}, ...] (distinct numbers), "min_confidence": float}."""
    out: dict[str, Any] = {"enabled": False, "programs": [], "min_confidence": TEST_SET_DEFAULTS["min_confidence"]}
    if not isinstance(raw, dict):
        return out
    out["enabled"] = bool(raw.get("enabled", False))
    try:
        out["min_confidence"] = float(raw.get("min_confidence", out["min_confidence"]))
    except (TypeError, ValueError):
        pass
    seen: set[int] = set()
    for e in raw.get("programs") or []:
        try:
            number, revision = int(e["number"]), int(e["revision"])
        except (KeyError, TypeError, ValueError):
            continue
        if number not in seen:
            seen.add(number)
            out["programs"].append({"number": number, "revision": revision})
    return out


@dataclass
class Decision:
    action: str                                   # confirmed | switched | kept | refused
    text: str
    from_number: int
    program: Program | None = None                # the program that judges the part
    identification: dict[str, Any] = field(default_factory=dict)
    min_confidence: float = 0.0
    time_ms: float = 0.0
    kind: str = "auto_select"                     # auto_select (approved programs) | test_set (Test mode)
    revision: int | None = None                   # test_set: the revision to put on trial

    def tool_result(self) -> ToolResult:
        ident = self.identification or {}
        best = ident.get("best") or {}
        cands = ", ".join(f"P{c['number']} {c['score']:.2f}" for c in (ident.get("candidates") or [])[:4])
        values = {"action": self.action, "from_program": self.from_number,
                  "program": self.program.number if self.program is not None else self.from_number,
                  "best_program": best.get("number"), "confidence": ident.get("confidence"),
                  "margin": ident.get("margin"), "min_confidence": self.min_confidence,
                  "decided_by": ident.get("decided_by"), "candidates": cands, "time_ms": self.time_ms,
                  "kind": self.kind}
        return ToolResult(tool_id=IDENTIFY_TOOL_ID, status=ToolStatus.REPORT_ONLY, gating=False,
                          values=values, message=self.text, time_ms=self.time_ms)


class AutoSelect:
    """Settings in the station KV store; identification through one shared Identifier (cached probes)."""

    def __init__(self, store: Any, audit: Any, programs: Any, identifier: Any = None) -> None:
        self._store, self._audit, self._programs = store, audit, programs
        if identifier is None:
            from ..insights.identify import Identifier
            identifier = Identifier()
        self.identifier = identifier

    # ------------------------------------------------------------ settings
    def settings(self) -> dict[str, Any]:
        return normalise(self._store.kv_get(KV_AUTO_SELECT))

    def update(self, patch: dict[str, Any], user: str, *, mode: str, may_allow_production: bool) -> dict[str, Any]:
        """Change the setting. Roles are checked by the web layer; this enforces the production rule."""
        unknown = sorted(set(patch) - set(DEFAULTS))
        if unknown:
            raise ServiceError("auto-select-invalid", f"Unknown setting(s): {', '.join(unknown)}.",
                               "Use enabled, min_confidence and allow_in_production.")
        new = normalise({**self.settings(), **patch})
        if not 0.0 < new["min_confidence"] <= 1.0:
            raise ServiceError("auto-select-invalid", "min_confidence must be above 0 and at most 1.",
                               "0.6 is a sensible start; raise it if parts look alike.")
        old = self.settings()
        if new["allow_in_production"] and not old["allow_in_production"] and not may_allow_production:
            raise ServiceError("auto-select-production", "Only the quality role can allow automatic program "
                               "selection in Production mode.", "Ask quality to review and allow it.")
        if new["enabled"] and mode == "production" and not new["allow_in_production"]:
            raise ServiceError("auto-select-production", "Automatic program selection is refused in Production "
                               "mode unless it is explicitly allowed for production.",
                               "Use it in Test mode, or have quality allow it for production first.")
        if new != old:
            with self._store.transaction():
                self._store.kv_set(KV_AUTO_SELECT, new)
                self._audit.log("station.auto_select", user, {"from": old, "to": new})
        return new

    # ------------------------------------------------------------ candidates
    def candidates(self) -> list[Program]:
        out = []
        for p in self._programs.list():
            try:
                active = self._programs.get(p.number)
            except ServiceError:
                continue
            if active is not None and active.state == "active":
                out.append(active)
        return out

    # ------------------------------------------------------------ test set (Test mode)
    def test_set(self) -> dict[str, Any]:
        return normalise_test_set(self._store.kv_get(KV_TEST_SET))

    def update_test_set(self, patch: dict[str, Any], user: str, *, mode: str) -> dict[str, Any]:
        """Change the test set. Roles are checked by the web layer; this checks the programs and the mode."""
        unknown = sorted(set(patch) - set(TEST_SET_DEFAULTS))
        if unknown:
            raise ServiceError("test-set-invalid", f"Unknown setting(s): {', '.join(unknown)}.",
                               "Use enabled, programs and min_confidence.")
        new = normalise_test_set({**self.test_set(), **patch})
        if not 0.0 < new["min_confidence"] <= 1.0:
            raise ServiceError("test-set-invalid", "min_confidence must be above 0 and at most 1.",
                               "0.6 is a sensible start; raise it if the parts look alike.")
        if len(new["programs"]) > TEST_SET_MAX:
            raise ServiceError("test-set-invalid", f"At most {TEST_SET_MAX} programs in the test set.",
                               "Keep only the parts that run on this station today.")
        for e in new["programs"]:
            try:
                prog = self._programs.get(e["number"], e["revision"])
            except ServiceError as exc:
                raise ServiceError("test-set-invalid", f"Program {e['number']} rev {e['revision']} does not exist.",
                                   "Pick the programs from the list.") from exc
            errors = config_errors(prog)
            if errors:
                raise ServiceError("required-checks", " ".join(errors.values()), "Complete the recipe in Studio.")
            if not any(t.enabled and t.gating for t in prog.tools):
                raise ServiceError("test-set-invalid", f"Program {prog.number} rev {prog.revision} has no enabled "
                                   "gating checks.", "Finish the program in the Studio first.")
        if new["enabled"]:
            if mode == "production":
                raise ServiceError("test-set-production", "Telling parts apart among test programs works in Test "
                                   "mode only.", "Switch to Test mode; in Production the PLC selects the program.")
            if len(new["programs"]) < 2:
                raise ServiceError("test-set-invalid", "Pick at least two programs to tell apart.",
                                   "For example the white and the black arch liner.")
        old = self.test_set()
        if new != old:
            with self._store.transaction():
                self._store.kv_set(KV_TEST_SET, new)
                self._audit.log("station.test_set", user, {"from": old, "to": new})
        return new

    def _decide_test_set(self, program: Program, images: dict[str, np.ndarray], ts: dict[str, Any]) -> Decision:
        started = time.perf_counter()
        cands: list[Program] = []
        revisions: dict[int, int] = {}
        for e in ts["programs"]:
            try:
                prog = self._programs.get(e["number"], e["revision"])
            except ServiceError:
                continue
            cands.append(prog)
            revisions[prog.number] = prog.revision
        # Only a part the test set gives to one of its programs is judged; anything else is NOT EVALUATED (lane REVIEW
        # R2): "keeping" the current program let the program of the PREVIOUS part judge this one.
        d = Decision("unrecognised", "", program.number, program, {}, ts["min_confidence"], kind="test_set")
        if len(cands) < 2:
            d.text = "Test set: fewer than two of its programs exist: the part is not judged."
        else:
            ident = self.identifier.identify(images, cands, prefer=program.number)
            d.identification = ident
            best = ident.get("best")
            conf = float(ident.get("confidence") or 0.0)
            if best is None:
                d.text = f"Test set: {ident.get('text')} Part not recognised: not judged."
            elif conf < ts["min_confidence"]:
                d.text = (f"Test set: best match program {best['number']} with confidence {conf:.2f}, below the "
                          f"minimum {ts['min_confidence']:.2f}: part not recognised, not judged.")
            elif int(best["number"]) == program.number:
                # by number: a revision an engineer put on trial by hand stays on trial (lane REVIEW R7)
                d.action = "confirmed"
                d.text = f"Test set: program {program.number} recognised the part (confidence {conf:.2f})."
            else:
                d.action = "switched"
                d.program = None
                d.revision = revisions[int(best["number"])]
                d.text = (f"Test set: switched from program {program.number} to program {best['number']} "
                          f"({best.get('name')}), confidence {conf:.2f}.")
        d.time_ms = round((time.perf_counter() - started) * 1000.0, 1)
        return d

    # ------------------------------------------------------------ trigger
    def decide(self, station: Any, program: Program, images: dict[str, np.ndarray], mode: str) -> Decision | None:
        """None when disabled. Otherwise the decision for this trigger (the switch itself is done by apply)."""
        ts = self.test_set()
        if ts["enabled"] and len(ts["programs"]) >= 2 and mode != "production":
            return self._decide_test_set(program, images, ts)
        s = self.settings()
        if not s["enabled"]:
            return None
        started = time.perf_counter()
        if mode == "production" and not s["allow_in_production"]:
            return Decision("refused", f"Automatic program selection is not allowed in Production mode; program "
                            f"{program.number} judged the part.", program.number, program, {}, s["min_confidence"])
        if station.trial():
            return Decision("refused", "A setup trial revision is selected: automatic program selection is paused.",
                            program.number, program, {}, s["min_confidence"])
        ident = self.identifier.identify(images, self.candidates(), prefer=program.number)
        d = Decision("kept", "", program.number, program, ident, s["min_confidence"])
        best = ident.get("best")
        if best is None:
            d.text = f"{ident.get('text')} Program {program.number} judged the part."
        elif int(best["number"]) == program.number:
            d.action = "confirmed"
            d.text = f"Program {program.number} confirmed (confidence {ident['confidence']:.2f})."
        elif ident["confidence"] < s["min_confidence"]:
            d.text = (f"Best match program {best['number']} with confidence {ident['confidence']:.2f}, below the "
                      f"minimum {s['min_confidence']:.2f}: program {program.number} judged the part.")
        else:
            d.action = "switched"
            d.program = None
            d.text = (f"Switched from program {program.number} to program {best['number']} ({best.get('name')}), "
                      f"confidence {ident['confidence']:.2f}.")
        d.time_ms = round((time.perf_counter() - started) * 1000.0, 1)
        return d

    def apply(self, station: Any, decision: Decision, purpose: str) -> Program | None:
        """Select the decided program through the station's normal checks; on any refusal the decision becomes
        "kept" and the current program judges. Returns the new program or None."""
        if decision.action != "switched":
            return None
        number = int((decision.identification.get("best") or {})["number"])
        if decision.kind == "test_set":
            try:
                station.set_trial(number, int(decision.revision), TEST_SET_USER)
                new, prog_reasons = station._resolve_program()
                blocking = station._reasons(new, prog_reasons, purpose) if new is not None else ["not found"]
            except ServiceError as exc:
                blocking, new = [exc.message], None
            if new is None or blocking or new.number != number:
                why = "; ".join(getattr(b, "text", str(b)) for b in blocking) or "not loaded"
                decision.action = "unrecognised"
                decision.text = (f"Test set: program {number} recognised the part but could not be put on trial "
                                 f"({why}): the part is not judged.")
                return None
            decision.program = new
            return new
        try:
            new = station.load_program(number, user=USER)
            blocking = station._reasons(new, [], purpose)
        except ServiceError as exc:
            blocking, new = [exc.message], None
        if new is None or blocking:
            why = "; ".join(getattr(b, "text", str(b)) for b in blocking)
            decision.action = "kept"
            decision.text = (f"Program {number} matched but cannot judge the part ({why}): program "
                             f"{decision.from_number} judged it.")
            return None
        decision.program = new
        return new

    @staticmethod
    def same_frame(old: Program, new: Program, *, before_aim: bool = False) -> bool:
        """Reuse only images captured under identical overview camera roles and settings."""
        if not before_aim and any(c.aim is not None for c in (*old.cameras, *new.cameras)):
            return False
        a = {c.role: (c.features, c.strobe, c.imaging_class) for c in old.cameras if c.aim is None}
        b = {c.role: (c.features, c.strobe, c.imaging_class) for c in new.cameras if c.aim is None}
        return set(b) <= set(a) and all(a[r] == b[r] for r in b)

    @staticmethod
    def record(result: InspectionResult, decision: Decision | None) -> InspectionResult:
        if decision is None:
            return result
        result.tools.append(decision.tool_result())
        result.timings_ms["identify"] = decision.time_ms
        return result
