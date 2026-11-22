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
from ..model.results import InspectionResult, ToolResult
from ..model.status import ToolStatus
from .services import ServiceError

KV_AUTO_SELECT = "station.auto_select"
IDENTIFY_TOOL_ID = "_identify"
DEFAULTS: dict[str, Any] = {"enabled": False, "min_confidence": 0.6, "allow_in_production": False}
USER = "auto-select"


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


@dataclass
class Decision:
    action: str                                   # confirmed | switched | kept | refused
    text: str
    from_number: int
    program: Program | None = None                # the program that judges the part
    identification: dict[str, Any] = field(default_factory=dict)
    min_confidence: float = 0.0
    time_ms: float = 0.0

    def tool_result(self) -> ToolResult:
        ident = self.identification or {}
        best = ident.get("best") or {}
        cands = ", ".join(f"P{c['number']} {c['score']:.2f}" for c in (ident.get("candidates") or [])[:4])
        values = {"action": self.action, "from_program": self.from_number,
                  "program": self.program.number if self.program is not None else self.from_number,
                  "best_program": best.get("number"), "confidence": ident.get("confidence"),
                  "margin": ident.get("margin"), "min_confidence": self.min_confidence,
                  "decided_by": ident.get("decided_by"), "candidates": cands, "time_ms": self.time_ms}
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

    # ------------------------------------------------------------ trigger
    def decide(self, station: Any, program: Program, images: dict[str, np.ndarray], mode: str) -> Decision | None:
        """None when disabled. Otherwise the decision for this trigger (the switch itself is done by apply)."""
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
    def same_frame(old: Program, new: Program) -> bool:
        """True when the frame grabbed for old is valid for new: same camera roles, identical settings, no aims."""
        if any(c.aim is not None for c in old.cameras) or any(c.aim is not None for c in new.cameras):
            return False
        a = {c.role: (c.features, c.strobe) for c in old.cameras}
        b = {c.role: (c.features, c.strobe) for c in new.cameras}
        return set(b) <= set(a) and all(a[r] == b[r] for r in b)

    @staticmethod
    def record(result: InspectionResult, decision: Decision | None) -> InspectionResult:
        if decision is None:
            return result
        result.tools.append(decision.tool_result())
        result.timings_ms["identify"] = decision.time_ms
        return result
