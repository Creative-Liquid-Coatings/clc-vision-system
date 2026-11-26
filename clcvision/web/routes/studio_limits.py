"""Set limits from good results - any program (lane TUNE, 2026-11-25).

GET  /programs/{number}/limits?rev=R          the page (Studio > "Set limits from good results"; Run screen > Statistics);
                                              operators and technicians see the lock screen
GET  /api/limits/{number}/{revision}/results?limit=20&flag=test   engineer+: the candidate results of this program
                                              revision (newest first), each with its verdict, the checks that were not
                                              OK and - when it looks unlike the others (e.g. an out-of-focus close-up)
                                              - the reason; such results start unticked ("suspect")
POST /api/limits/propose {number, revision, result_ids}   engineer+: proposed limits from the results the user marks
                                              as good parts (inspect/auto_limits.py rules): per value n, min / mean /
                                              max, sigma, old vs new limits, margin to the nearest good value,
                                              unstable checks with reason + suggestion; and which stored results of
                                              this revision would change verdict with the new limits
POST /api/limits/save    {number, revision, result_ids, accept?, note?}   engineer+, audited: the proposal is computed
                                              again on the server (never taken from the browser) and saved as a NEW
                                              DRAFT revision (never approved; verify + approve stay as they are)
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from ...inspect import auto_limits as al
from ...model.program import Program
from ...model.status import TotalStatus
from ...runtime.services import ServiceError
from ..deps import get_ctx, render
from ._common import clean_text, not_found, require_at_least

router = APIRouter()

MAX_RESULTS = 200          # results looked at per request (candidates and the verdict preview)
SCAN = 500                 # newest results of the program read to find those of the revision


class ProposeBody(BaseModel):
    number: int = Field(ge=0, le=9999)
    revision: int = Field(ge=0)
    result_ids: list[int] = Field(min_length=1, max_length=MAX_RESULTS)


class SaveBody(ProposeBody):
    accept: list[str] | None = None        # "tool_id/value" keys to apply; None = every proposed change
    note: str = Field(default="", max_length=200)


def _program(ctx: Any, number: int, revision: int) -> Program:
    try:
        return ctx.programs.get(int(number), int(revision))
    except ServiceError:
        raise
    except Exception as exc:  # noqa: BLE001 - the stand-in service raises KeyError
        raise not_found(f"Program No.{int(number):03d} rev {int(revision)} does not exist.") from exc


def _of_revision(ctx: Any, number: int, revision: int, flag: str | None, limit: int) -> list[Any]:
    filters: dict[str, Any] = {"program": int(number), "program_number": int(number), "revision": int(revision),
                               "challenge": False}
    if flag in ("test", "production"):
        filters["is_test"] = flag == "test"
    rows = ctx.station.results(limit=SCAN, offset=0, filters=filters)
    return [r for r in rows if int(r.program_revision) == int(revision)][:limit]


def _by_ids(ctx: Any, number: int, revision: int, ids: list[int]) -> list[Any]:
    out = []
    for rid in dict.fromkeys(int(i) for i in ids):
        try:
            r = ctx.station.result(rid)
        except (KeyError, LookupError) as exc:
            raise not_found(f"Result #{rid} does not exist (or was archived).") from exc
        if int(r.program_number) != int(number) or int(r.program_revision) != int(revision):
            raise ServiceError("wrong-result", f"Result #{rid} is of No.{int(r.program_number):03d} rev "
                               f"{int(r.program_revision)}, not of No.{int(number):03d} rev {int(revision)}.",
                               "Pick results of this program revision only.")
        out.append(r)
    return out


def _not_ok(r: Any, prog: Program) -> list[dict[str, Any]]:
    names = {t.id: t.name or t.id for t in prog.tools}
    out = []
    for t in r.tools:
        if t.status.name in ("OK", "DISABLED", "REPORT_ONLY"):
            continue
        spec = prog.tool(t.tool_id)
        val = None
        for k in (spec.limits if spec is not None else {}):
            v = (t.values or {}).get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                val = {"value": k, "x": round(float(v), 3)}
                break
        out.append({"tool_id": t.tool_id, "name": names.get(t.tool_id, t.tool_id), "status": t.status.name,
                    "message": (t.message or "")[:160], **({"measured": val} if val else {})})
    return out


def _summary(r: Any) -> dict[str, Any]:
    total = TotalStatus(int(r.total))
    return {"id": int(r.inspection_id), "started_at": r.started_at, "total": total.name, "is_test": bool(r.is_test),
            "first_fail": r.first_fail, "source": r.source}


def proposal(ctx: Any, number: int, revision: int, ids: list[int]) -> dict[str, Any]:
    """The proposal for these good results, plus the verdict preview over the stored results of the revision."""
    prog = _program(ctx, number, revision)
    good = _by_ids(ctx, number, revision, ids)
    prop = al.propose_program(prog, [al.tool_samples(r) for r in good])
    new, changes = al.apply(prog, prop["checks"])
    stored = {int(r.inspection_id): r for r in _of_revision(ctx, number, revision, None, MAX_RESULTS)}
    for r in good:
        stored.setdefault(int(r.inspection_id), r)
    flips = []
    for rid, r in sorted(stored.items(), reverse=True):
        j = al.rejudge(r, prog, new)
        if j["old"] != j["new"]:
            flips.append({**_summary(r), "old": j["old"], "new": j["new"], "tools": j["tools"],
                          "marked_good": rid in {int(x.inspection_id) for x in good}})
    good_ng = [int(r.inspection_id) for r in good if al.rejudge(r, prog, new)["new"] != "OK"]
    return {"program": {"number": prog.number, "revision": prog.revision, "name": prog.name, "state": prog.state},
            "rules": prop["rules"], "used": [int(r.inspection_id) for r in good], "checks": prop["checks"],
            "changes": changes, "flips": flips, "preview_of": len(stored),
            "good_still_not_ok": good_ng, "unstable": sorted({c["tool_id"] for c in prop["checks"] if c["unstable"]})}


# ------------------------------------------------------------------------------------------------ page
@router.get("/programs/{number:int}/limits", response_class=HTMLResponse)
def limits_page(number: int, request: Request) -> HTMLResponse:
    return render(request, "limits.html", page="programs", title=f"Set limits - No.{number:03d}", number=number)


# ------------------------------------------------------------------------------------------------ API
@router.get("/api/limits/{number}/{revision}/results")
def limits_results(number: int, revision: int, request: Request, limit: int = Query(20, ge=1, le=MAX_RESULTS),
                   flag: str | None = Query("test")) -> dict[str, Any]:
    require_at_least(request, "engineer")
    ctx = get_ctx(request)
    prog = _program(ctx, number, revision)
    if flag not in (None, "", "test", "production", "all"):
        raise ServiceError("bad_filter", f"Unknown flag '{flag}'.", "Use test, production or all.")
    rows = _of_revision(ctx, number, revision, flag if flag in ("test", "production") else None, limit)
    sus = al.suspects([(int(r.inspection_id), al.tool_samples(r)) for r in rows], prog)
    items = [{**_summary(r), "not_ok": _not_ok(r, prog), "suspect": sus.get(int(r.inspection_id)) or [],
              "good": not sus.get(int(r.inspection_id))} for r in rows]
    return {"program": {"number": prog.number, "revision": prog.revision, "name": prog.name, "state": prog.state,
                        "checks": sum(1 for t in prog.tools if t.limits)},
            "items": items, "limit": limit, "flag": flag or "all", "rules": al.RULES_VERSION}


@router.post("/api/limits/propose")
def limits_propose(body: ProposeBody, request: Request) -> dict[str, Any]:
    require_at_least(request, "engineer")
    return proposal(get_ctx(request), body.number, body.revision, body.result_ids)


@router.post("/api/limits/save")
def limits_save(body: SaveBody, request: Request) -> dict[str, Any]:
    user = require_at_least(request, "engineer")
    ctx = get_ctx(request)
    note = clean_text(body.note, "note", max_len=200)
    prog = _program(ctx, body.number, body.revision)
    good = _by_ids(ctx, body.number, body.revision, body.result_ids)
    prop = al.propose_program(prog, [al.tool_samples(r) for r in good])
    new, changes = al.apply(prog, prop["checks"], set(body.accept) if body.accept is not None else None)
    if not changes:
        raise ServiceError("nothing-to-change", "No limit would change.",
                           "Tick at least one proposed limit, or pick other good results.")
    from .studio import program_problems
    ids = [int(r.inspection_id) for r in good]
    span = f"#{min(ids)}-#{max(ids)}" if len(ids) > 1 else f"#{ids[0]}"
    text = (f"Limits from {len(ids)} good results ({span}) of rev {prog.revision}, rules {prop['rules']}: "
            f"{len(changes)} limit{'s' if len(changes) != 1 else ''} changed" + (f". {note}" if note else "."))
    new = new.model_copy(update={"revision_note": text[:300]})
    errors, _ = program_problems(new)
    if errors:
        raise ServiceError("program-invalid", "; ".join(errors), "Check the program in Program Studio.")
    saved = ctx.programs.save_draft(new, user["name"], new_revision=True)
    num, rev = int(saved.number), int(saved.revision)
    unstable = sorted({c["tool_id"] for c in prop["checks"] if c["unstable"]})
    audit = getattr(ctx, "audit", None)
    if audit is not None:
        audit.log("program.limits_from_results", user["name"],
                  {"number": num, "revision": rev, "based_on": prog.revision, "results": ids, "rules": prop["rules"],
                   "changes": changes, "unstable": unstable, "note": note})
    return {"number": num, "revision": rev, "state": "draft", "based_on": prog.revision, "changes": changes,
            "unstable": unstable, "url": f"/programs/{num}/studio?rev={rev}", "note": text}
