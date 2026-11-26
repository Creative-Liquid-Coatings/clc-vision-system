"""Program lifecycle: draft -> verified -> approved -> active (lane 08 sections 2.1.9 and 2.4.4).

Rules enforced here (fail closed):
* Approved content never changes. Saving over a verified/approved/active revision creates revision + 1 as a draft
  authored by the saving user; a draft is updated in place and keeps its author.
* verify runs the program's regression set (Program.resources["regression"] = {"ok": [...], "ng": [...]}). Every
  OK image must give TotalStatus.OK and every NG image TotalStatus.NG (a NOT_EVALUATED is not a detection).
* approve needs state "verified" and an approver who neither authored nor edited the revision (separation of
  duties). The approved content hash is stored; activation and station loads compare against it (fault 3003).
* activate needs "approved"; one active revision per number (also enforced by a partial unique index).
* sha256 and the PLC signature are always computed from the content (QA lane 13 section 3.6), never trusted input.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

from ..model.program import APPROVAL_FIELDS, Program, format_signature
from ..model.status import TotalStatus
from ..store.db import KV_ACTIVE_PROGRAM, KV_LAST_ACTIVATION, Store, iso, utc_now
from .services import AuditService, ServiceError

MAX_PROGRAM_NUMBER = 999      # lane 10 ProgramNumberReq range 0-999


def _user(user: str) -> str:
    name = (user or "").strip()
    if not name:
        raise ServiceError("user-required", "A user name is required for program changes.",
                           "Log in (top-right user menu) and try again.")
    return name


def _same_person(a: str | None, b: str | None) -> bool:
    return bool(a) and bool(b) and a.strip().casefold() == b.strip().casefold()


def program_summary(p: Program) -> dict[str, Any]:
    sig = p.plc_signature()
    return {"number": p.number, "revision": p.revision, "name": p.name, "state": p.state,
            "sha256": p.content_sha256(), "signature": sig, "signature_hex": format_signature(sig)}


class ProgramServiceImpl:
    """ProgramService Protocol implementation. engine: object with execute(); library: ImageLibrary."""

    def __init__(self, store: Store, audit: AuditService, library: Any = None, engine: Any = None, *,
                 clock: Callable[[], datetime] | None = None) -> None:
        self._store = store
        self._audit = audit
        self._library = library
        self._engine = engine
        self._clock = clock or utc_now
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ queries
    def list(self) -> list[Program]:
        return self._store.program_latest_all()

    def revisions(self, number: int) -> list[Program]:
        return self._store.program_revisions(int(number))

    def get(self, number: int, revision: int | None = None) -> Program:
        """revision None -> the active revision, else the latest; an explicit revision must exist."""
        number = int(number)
        if revision is None:
            prog = self._store.program_active(number) or self._store.program_latest(number)
        else:
            prog = self._store.program_get(number, int(revision))
        if prog is None:
            rev = "" if revision is None else f" rev {revision}"
            raise ServiceError("not-found", f"Program No.{int(number):03d}{rev} does not exist.",
                               "Check the program number on the Programs page.")
        return prog

    def active(self, number: int) -> Program | None:
        """The active revision of number, or None (no exception: used by the station on every status)."""
        return self._store.program_active(int(number))

    def integrity(self, number: int, revision: int) -> dict[str, Any]:
        """Content hash now vs the stored and the approved hash (fault 3003 when they differ)."""
        prog = self._store.program_get(int(number), int(revision))
        meta = self._store.program_meta(int(number), int(revision))
        if prog is None or meta is None:
            return {"ok": False, "reason": "missing"}
        actual = prog.content_sha256()
        approved = meta.get("approved_sha256")
        needs_approval = prog.state in ("approved", "active")
        ok = actual == meta["sha256"] and (not needs_approval or actual == approved)
        return {"ok": ok, "sha256": actual, "stored_sha256": meta["sha256"], "approved_sha256": approved,
                "reason": "" if ok else "content does not match the approved hash"}

    # ------------------------------------------------------------------ edits
    def save_draft(self, program: Program, user: str, *, new_revision: bool = False) -> Program:
        """Save a draft. new_revision=True (lane TUNE "Set limits from good results") always creates latest + 1 as a
        new draft authored by the saving user, also when the latest revision is itself a draft: the revision it was
        based on stays untouched. Approval rules are unchanged (verify + approve by someone else)."""
        user = _user(user)
        number = int(program.number)
        if not 0 <= number <= MAX_PROGRAM_NUMBER:
            raise ServiceError("invalid-number", f"No.{number} is outside No.000-No.{MAX_PROGRAM_NUMBER}.",
                               "Use a program number the PLC can request (0-999).")
        ids = [t.id for t in program.tools]
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        if dupes:
            raise ServiceError("duplicate-tool-id", f"Tool ids must be unique; repeated: {', '.join(dupes)}.",
                               "Rename the repeated tools in Program Studio.")
        clear = {"state": "draft", "approved_by": None, "approved_at": None}
        with self._lock, self._store.transaction():
            revs = self._store.program_revisions(number)
            latest = revs[-1] if revs else None
            target = next((p for p in revs if p.revision == program.revision), None)
            if latest is not None and latest.state == "retired":
                raise ServiceError("program-retired", f"No.{number:03d} is retired: it cannot be changed.",
                                   "Bring it back on the Programs page (More > Bring back) first, or copy it to a "
                                   "new number.")
            if latest is None:
                new = program.model_copy(update={**clear, "revision": 1, "author": user}, deep=True)
                editors, event = [user], "program.create"
            elif new_revision:
                new = program.model_copy(update={**clear, "revision": latest.revision + 1, "author": user},
                                         deep=True)
                editors, event = [user], "program.new_revision"
            elif target is not None and target.state == "draft":
                meta = self._store.program_meta(number, target.revision) or {}
                editors = list(dict.fromkeys([*meta.get("editors", []), user]))
                new = program.model_copy(update={**clear, "author": target.author or user}, deep=True)
                event = "program.save_draft"
            else:
                if latest.state == "draft":
                    raise ServiceError(
                        "draft-exists", f"Program No.{number:03d} already has draft revision {latest.revision}.",
                        f"Open revision {latest.revision} in Program Studio and edit that draft instead.")
                new = program.model_copy(update={**clear, "revision": latest.revision + 1, "author": user},
                                         deep=True)
                editors, event = [user], "program.new_revision"
            self._store.program_save(new, approved_sha256=None, editors=editors)
            self._audit.log(event, user, {**program_summary(new), "based_on": program.revision})
        return new

    # ------------------------------------------------------------------ verification
    def verify(self, number: int, revision: int, user: str) -> dict[str, Any]:
        user = _user(user)
        if self._engine is None or self._library is None:
            raise ServiceError("engine-unavailable", "Verification needs the inspection engine and image library.",
                               "Restart the runtime with the engine enabled, or call engineering.")
        program = self.get(number, revision)
        reg = program.resources.get("regression") or {}
        ok_set, ng_set = list(reg.get("ok") or []), list(reg.get("ng") or [])
        if not ok_set or not ng_set:
            raise ServiceError(
                "no-regression-set",
                f"Program No.{int(number):03d} rev {revision} needs at least one OK and one NG regression image "
                f"(has {len(ok_set)} OK, {len(ng_set)} NG).",
                "Add OK and NG images in Program Studio > Regression")
        items = [self._regress_one(program, e, TotalStatus.OK) for e in ok_set] + \
                [self._regress_one(program, e, TotalStatus.NG) for e in ng_set]
        passed = sum(1 for i in items if i["pass"])
        ok = passed == len(items)
        slow = [i for i in items if i.get("time_ms", 0.0) > program.max_cycle_ms]
        warnings = [f"{len(slow)} image(s) took longer than max_cycle_ms={program.max_cycle_ms}"] if slow else []
        with self._lock, self._store.transaction():
            current = self.get(number, revision)
            if current.content_sha256() != program.content_sha256():
                raise ServiceError("changed", "The program changed while it was being verified.",
                                   "Run Verify again.")
            state = current.state
            if ok and state == "draft":
                state = "verified"
            elif not ok and state == "verified":
                state = "draft"          # a failing re-run withdraws the verification (fail closed)
            if state != current.state:
                self._store.program_save(current.model_copy(update={"state": state}))
            summary = {**program_summary(current), "state": state, "ok": ok, "passed": passed,
                       "failed": len(items) - passed}
            self._audit.log("program.verify", user, {**summary, "images": [
                {"image": i["image"], "expected": i["expected"], "actual": i["actual"]} for i in items]})
        return {**summary, "images": items, "warnings": warnings, "verified_by": user, "ts": iso(self._clock())}

    def _regress_one(self, program: Program, entry: Any, expected: TotalStatus) -> dict[str, Any]:
        roles = [c.role for c in program.cameras]
        aimed = {c.role for c in program.cameras if c.aim is not None}   # no aimed image when the target is NG
        item: dict[str, Any] = {"image": entry, "expected": expected.name, "actual": TotalStatus.NOT_EVALUATED.name,
                                "pass": False, "first_fail": None, "reason_code": None, "time_ms": 0.0,
                                "message": ""}
        if isinstance(entry, dict):
            mapping = {str(k): str(v) for k, v in entry.items()}
        elif len(roles) == 1:
            mapping = {roles[0]: str(entry)}
        else:
            item["message"] = "multi-camera programs need {role: image id} regression entries"
            return item
        missing = [r for r in roles if r not in mapping and r not in aimed]
        if missing:
            item["message"] = f"no image for camera role(s) {', '.join(missing)}"
            return item
        try:
            images = {role: self._library.load(mapping[role]) for role in roles if role in mapping}
        except Exception as exc:  # noqa: BLE001 - reported per image, never a pass
            item["message"] = f"image could not be loaded: {exc}"
            return item
        t0 = time.perf_counter()
        try:
            ex = self._engine.execute(program, images, px_per_mm=None, time_budget_ms=None)
        except Exception as exc:  # noqa: BLE001
            item["message"] = f"engine error: {type(exc).__name__}: {exc}"
            item["time_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
            return item
        item["time_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
        item["actual"] = TotalStatus(ex.total).name
        item["pass"] = TotalStatus(ex.total) == expected
        item["first_fail"] = ex.first_fail
        item["reason_code"] = ex.reason_code
        fail_tool = next((t for t in ex.tools if t.tool_id == ex.first_fail), None)
        item["message"] = fail_tool.message if fail_tool is not None else ""
        return item

    # ------------------------------------------------------------------ approval / activation
    def approve(self, number: int, revision: int, user: str) -> Program:
        user = _user(user)
        with self._lock, self._store.transaction():
            prog = self.get(number, revision)
            meta = self._store.program_meta(prog.number, prog.revision) or {}
            if prog.state != "verified":
                raise ServiceError("not-verified",
                                   f"Program No.{int(number):03d} rev {revision} is {prog.state}; only a verified "
                                   "revision can be approved.", "Run Verify (regression) in Program Studio first.")
            editors = [prog.author, *meta.get("editors", [])]
            if any(_same_person(user, e) for e in editors):
                raise ServiceError("same-user",
                                   f"{user} authored or edited program {number} rev {revision} and cannot approve "
                                   "it (separation of duties).",
                                   "Ask a different engineer or a quality approver to approve it.")
            sha = prog.content_sha256()
            if sha != meta.get("sha256"):
                raise ServiceError("signature-mismatch", "Stored program content does not match its hash.",
                                   "Restore the revision from backup and investigate the change log.")
            approved = prog.model_copy(update={"state": "approved", "approved_by": user,
                                               "approved_at": iso(self._clock())})
            self._store.program_save(approved, approved_sha256=sha)
            self._audit.log("program.approve", user, program_summary(approved))
        return approved

    def activate(self, number: int, revision: int, user: str) -> Program:
        user = _user(user)
        with self._lock, self._store.transaction():
            prog = self.get(number, revision)
            if prog.state == "retired":
                raise ServiceError("program-retired",
                                   f"Program No.{int(number):03d} is retired: it cannot be activated.",
                                   "Bring it back on the Programs page (More > Bring back) first.")
            if prog.state not in ("approved", "active"):
                raise ServiceError("not-approved", f"Program No.{int(number):03d} rev {revision} is {prog.state}; "
                                   "only an approved revision can be activated.", "Ask quality to approve it first.")
            check = self.integrity(prog.number, prog.revision)
            if not check["ok"]:
                raise ServiceError("signature-mismatch",
                                   f"Program No.{int(number):03d} rev {revision}: {check['reason']}.",
                                   "Restore the approved revision from backup; investigate the change log.")
            previous = self._store.program_active(prog.number)
            if previous is not None and previous.revision != prog.revision:
                self._store.program_save(previous.model_copy(update={"state": "approved"}))
            active = prog.model_copy(update={"state": "active"})
            self._store.program_save(active)
            now = iso(self._clock())
            self._store.kv_set(KV_ACTIVE_PROGRAM, prog.number)
            self._store.kv_set(KV_LAST_ACTIVATION, {"ts": now, "number": prog.number, "revision": prog.revision,
                                                    "user": user})
            self._audit.log("program.activate", user, {**program_summary(active),
                                                       "previous_revision": previous.revision if previous else None})
        return active

    # ------------------------------------------------------------------ copy / retire (lane OPSFIX, QA4-B m4)
    KV_RETIRED = "programs.retired"      # number -> {by, ts, states: {revision: state before retiring}}
    KV_TRIAL = "station.trial_program"   # the station's trial (runtime/station.py KV_TRIAL)

    def retired(self) -> dict[int, dict[str, Any]]:
        """Retired programs: number -> who retired it, when, and the revision states to bring back."""
        raw = self._store.kv_get(self.KV_RETIRED) or {}
        return {int(k): dict(v) for k, v in dict(raw).items()}

    def is_retired(self, number: int) -> bool:
        latest = self._store.program_latest(int(number))
        return latest is not None and latest.state == "retired"

    def copy_to(self, number: int, revision: int, new_number: int, user: str, name: str | None = None) -> Program:
        """Copy one revision to a free program number as a new DRAFT rev 1 authored by user. Approval is never
        copied (state draft, no approver); the copy's notes say where it came from. Audited (program.copy)."""
        user = _user(user)
        new_number = int(new_number)
        if not 1 <= new_number <= MAX_PROGRAM_NUMBER:
            raise ServiceError("invalid-number", f"No.{new_number:03d} is outside No.001-No.{MAX_PROGRAM_NUMBER}.",
                               "Pick a free number the PLC can request (1-999).")
        with self._lock, self._store.transaction():
            src = self.get(number, revision)
            if self._store.program_revisions(new_number):
                taken = self._store.program_latest(new_number)
                raise ServiceError("number-taken", f"No.{new_number:03d} is already used"
                                   + (f" by \"{taken.name}\"" if taken else "") + ".",
                                   "Pick a free number (the Programs page lists the used ones).")
            new_name = (name or "").strip() or f"{src.name} (copy)"
            if len(new_name) > 120:
                raise ServiceError("name-too-long", "The program name is longer than 120 characters.", "Shorten it.")
            when = iso(self._clock())[:10]
            origin = f"Copied from No.{src.number:03d} rev {src.revision} (\"{src.name}\") by {user} on {when}."
            notes = origin + (f"\n{src.notes}" if src.notes else "")
            copy = src.model_copy(update={"number": new_number, "revision": 1, "name": new_name, "state": "draft",
                                          "approved_by": None, "approved_at": None, "author": user,
                                          "notes": notes, "revision_note": origin}, deep=True)
            self._store.program_save(copy, approved_sha256=None, editors=[user])
            self._audit.log("program.copy", user, {**program_summary(copy), "from_number": src.number,
                                                   "from_revision": src.revision, "from_name": src.name,
                                                   "from_state": src.state})
        return copy

    def _in_use(self, number: int) -> str | None:
        if self._store.kv_get(KV_ACTIVE_PROGRAM) == int(number):
            return (f"No.{int(number):03d} is the station's active program: activate another program first, then "
                    "retire this one.")
        trial = self._store.kv_get(self.KV_TRIAL)
        if isinstance(trial, dict) and int(trial.get("number", -1)) == int(number):
            return f"No.{int(number):03d} is on trial on the station: end the trial on the Run screen first."
        return None

    def retire(self, number: int, user: str, why: str = "") -> Program:
        """Put a program away: every revision becomes "retired" (hidden from the keypad, trial and activate lists,
        never loadable or activatable), kept on disk with its results and audit trail. Refused while it is the
        station's active program or on trial. Audited (program.retire)."""
        user = _user(user)
        number = int(number)
        with self._lock, self._store.transaction():
            revs = self._store.program_revisions(number)
            if not revs:
                raise ServiceError("not-found", f"No.{number:03d} does not exist.",
                                   "Check the program number on the Programs page.")
            if revs[-1].state == "retired":
                raise ServiceError("already-retired", f"No.{number:03d} is already retired.",
                                   "Use Bring back to use it again.")
            busy = self._in_use(number)
            if busy:
                raise ServiceError("program-in-use", busy, "")
            states = {str(p.revision): p.state for p in revs}
            for p in revs:
                if p.state != "retired":
                    self._store.program_save(p.model_copy(update={"state": "retired"}))
            reg = dict(self._store.kv_get(self.KV_RETIRED) or {})
            reg[str(number)] = {"by": user, "ts": iso(self._clock()), "why": why.strip(), "states": states}
            self._store.kv_set(self.KV_RETIRED, reg)
            latest = self._store.program_get(number, revs[-1].revision)
            self._audit.log("program.retire", user, {**program_summary(latest), "revisions": len(revs),
                                                     "states_before": states, "why": why.strip()})
        return latest

    def bring_back(self, number: int, user: str) -> Program:
        """Undo retire: each revision gets its state back; an active revision comes back as approved (activate it
        again on purpose). Audited (program.bring_back)."""
        user = _user(user)
        number = int(number)
        with self._lock, self._store.transaction():
            revs = self._store.program_revisions(number)
            if not revs:
                raise ServiceError("not-found", f"No.{number:03d} does not exist.",
                                   "Check the program number on the Programs page.")
            if revs[-1].state != "retired":
                raise ServiceError("not-retired", f"No.{number:03d} is not retired.", "")
            reg = dict(self._store.kv_get(self.KV_RETIRED) or {})
            states = dict((reg.get(str(number)) or {}).get("states") or {})
            restored: dict[str, str] = {}
            for p in revs:
                before = states.get(str(p.revision), "draft" if p.approved_by is None else "approved")
                if before in ("active", "retired"):
                    before = "approved" if p.approved_by else "draft"
                meta = self._store.program_meta(p.number, p.revision) or {}
                if before == "approved" and meta.get("approved_sha256") != p.content_sha256():
                    before = "draft"                 # content no longer matches its approval: fail closed
                restored[str(p.revision)] = before
                self._store.program_save(p.model_copy(update={"state": before}))
            reg.pop(str(number), None)
            self._store.kv_set(self.KV_RETIRED, reg)
            latest = self._store.program_get(number, revs[-1].revision)
            self._audit.log("program.bring_back", user, {**program_summary(latest), "states": restored})
        return latest

    # ------------------------------------------------------------------ diff
    def diff(self, number: int, rev_a: int, rev_b: int) -> dict[str, Any]:
        a, b = self.get(number, rev_a), self.get(number, rev_b)
        da = a.model_dump(mode="json", exclude=APPROVAL_FIELDS)
        db = b.model_dump(mode="json", exclude=APPROVAL_FIELDS)
        tools_a = {t["id"]: t for t in da.pop("tools")}
        tools_b = {t["id"]: t for t in db.pop("tools")}
        changed = []
        for tid in (t for t in tools_b if t in tools_a):
            changes = _diff_values(tools_a[tid], tools_b[tid], "")
            if changes:
                changed.append({"id": tid, "paths": [c["path"] for c in changes], "changes": changes})
        common_a = [t for t in tools_a if t in tools_b]
        common_b = [t for t in tools_b if t in tools_a]
        return {
            "number": int(number), "rev_a": a.revision, "rev_b": b.revision,
            "sha256_a": a.content_sha256(), "sha256_b": b.content_sha256(),
            "signature_a": format_signature(a.plc_signature()), "signature_b": format_signature(b.plc_signature()),
            "identical": a.content_sha256() == b.content_sha256(),
            "fields": _diff_values(da, db, ""),
            "tools": {"added": [t for t in tools_b if t not in tools_a],
                      "removed": [t for t in tools_a if t not in tools_b],
                      "changed": changed,
                      # tool order defines PLC check indices (CheckStatus, FailMask, ReasonCode)
                      "order_changed": common_a != common_b},
            "states": {"a": a.state, "b": b.state},
        }


_LIST_KEYS = ("id", "role")   # lists of dicts keyed by these fields are diffed per element (tools, cameras, parts)


def _diff_values(a: Any, b: Any, path: str) -> list[dict[str, Any]]:
    """Field-level differences between two JSON values as [{path, a, b}] with dotted paths."""
    if isinstance(a, dict) and isinstance(b, dict):
        out: list[dict[str, Any]] = []
        for key in sorted(set(a) | set(b), key=str):
            sub = f"{path}.{key}" if path else str(key)
            if key not in a:
                out.append({"path": sub, "a": None, "b": b[key], "change": "added"})
            elif key not in b:
                out.append({"path": sub, "a": a[key], "b": None, "change": "removed"})
            else:
                out.extend(_diff_values(a[key], b[key], sub))
        return out
    if isinstance(a, list) and isinstance(b, list) and a != b:
        key = _list_key(a, b)
        if key is not None:
            ia = {str(x[key]): x for x in a}
            ib = {str(x[key]): x for x in b}
            out = []
            for k in [*ia, *(k for k in ib if k not in ia)]:
                sub = f"{path}[{k}]"
                if k not in ib:
                    out.append({"path": sub, "a": ia[k], "b": None, "change": "removed"})
                elif k not in ia:
                    out.append({"path": sub, "a": None, "b": ib[k], "change": "added"})
                else:
                    out.extend(_diff_values(ia[k], ib[k], sub))
            return out
        if len(a) == len(b):
            out = []
            for i, (x, y) in enumerate(zip(a, b)):
                out.extend(_diff_values(x, y, f"{path}[{i}]"))
            return out
    if a != b:
        return [{"path": path, "a": a, "b": b, "change": "changed"}]
    return []


def _list_key(a: list, b: list) -> str | None:
    items = [*a, *b]
    if not items or not all(isinstance(x, dict) for x in items):
        return None
    for key in _LIST_KEYS:
        if all(key in x for x in items):
            ka, kb = [str(x[key]) for x in a], [str(x[key]) for x in b]
            if len(set(ka)) == len(ka) and len(set(kb)) == len(kb):
                return key
    return None
