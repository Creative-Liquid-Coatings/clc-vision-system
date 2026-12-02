import pytest

from clcvision.model.program import ToolSpec, format_signature
from clcvision.model.required_checks import result_errors
from clcvision.model.results import ToolResult
from clcvision.model.status import ToolStatus
from clcvision.runtime.audit import AuditServiceImpl
from clcvision.runtime.programs import ProgramServiceImpl
from clcvision.runtime.services import ServiceError
from clcvision.store.db import KV_ACTIVE_PROGRAM, KV_LAST_ACTIVATION, Store
from tests.test_runtime_fakes import NG_LEVEL, OK_LEVEL, FakeEngine, FakeLibrary, image, make_program


@pytest.fixture()
def svc(tmp_path):
    store = Store(tmp_path / "p.db")
    audit = AuditServiceImpl(store)
    lib = FakeLibrary({"ok1": image(OK_LEVEL), "ng1": image(NG_LEVEL), "ok_bad": image(NG_LEVEL)})
    yield ProgramServiceImpl(store, audit, lib, FakeEngine()), store, audit
    store.close()


def test_create_and_update_draft_keeps_author(svc):
    programs, store, _ = svc
    p = programs.save_draft(make_program(), "alice")
    assert (p.revision, p.state, p.author) == (1, "draft", "alice")
    edited = p.model_copy(update={"name": "Fascia 7 LH"})
    q = programs.save_draft(edited, "bob")
    assert (q.revision, q.author, q.name) == (1, "alice", "Fascia 7 LH")
    meta = store.program_meta(7, 1)
    assert meta["editors"] == ["alice", "bob"]
    assert meta["sha256"] == q.content_sha256() and meta["signature"] == q.plc_signature()


def test_approve_requires_verified(svc):
    programs, _, _ = svc
    programs.save_draft(make_program(), "alice")
    with pytest.raises(ServiceError) as e:
        programs.approve(7, 1, "quinn")
    assert e.value.code == "not-verified"


def test_verify_refuses_empty_regression_set(svc):
    programs, _, _ = svc
    programs.save_draft(make_program(regression={"ok": ["ok1"], "ng": []}), "alice")
    with pytest.raises(ServiceError) as e:
        programs.verify(7, 1, "alice")
    assert e.value.code == "no-regression-set"
    assert e.value.action == "Add OK and NG images in Program Studio > Regression"


def test_verify_failure_keeps_draft_and_reports_per_image(svc):
    programs, _, _ = svc
    programs.save_draft(make_program(regression={"ok": ["ok1", "ok_bad", "nope"], "ng": ["ng1"]}), "alice")
    out = programs.verify(7, 1, "alice")
    assert not out["ok"] and out["state"] == "draft" and out["passed"] == 2 and out["failed"] == 2
    bad = next(i for i in out["images"] if i["image"] == "ok_bad")
    assert bad["actual"] == "NG" and bad["first_fail"] == "clip" and bad["message"] == "clip missing"
    missing = next(i for i in out["images"] if i["image"] == "nope")
    assert missing["actual"] == "NOT_EVALUATED" and "could not be loaded" in missing["message"]


def test_full_lifecycle_and_separation_of_duties(svc):
    programs, store, audit = svc
    programs.save_draft(make_program(), "alice")
    programs.save_draft(programs.get(7, 1), "bob")             # bob edits alice's draft
    out = programs.verify(7, 1, "alice")
    assert out["ok"] and out["state"] == "verified" and out["signature_hex"].startswith("16#")
    for user in ("alice", "BOB "):
        with pytest.raises(ServiceError) as e:
            programs.approve(7, 1, user)
        assert e.value.code == "same-user"
    approved = programs.approve(7, 1, "quinn")
    assert approved.state == "approved" and approved.approved_by == "quinn"
    with pytest.raises(ServiceError):
        programs.activate(7, 99, "quinn")
    active = programs.activate(7, 1, "quinn")
    assert active.state == "active" and store.kv_get(KV_ACTIVE_PROGRAM) == 7
    assert store.kv_get(KV_LAST_ACTIVATION)["revision"] == 1
    assert programs.get(7).state == "active"
    events = [e["event"] for e in audit.recent(20)]
    assert {"program.create", "program.verify", "program.approve", "program.activate"} <= set(events)
    assert audit.verify_chain()["ok"]


def _activate(programs, author="alice", approver="quinn"):
    programs.verify(7, programs.revisions(7)[-1].revision, author)
    rev = programs.revisions(7)[-1].revision
    programs.approve(7, rev, approver)
    return programs.activate(7, rev, approver)


def test_editing_active_creates_new_revision_and_activation_swaps(svc):
    programs, _, _ = svc
    programs.save_draft(make_program(), "alice")
    _activate(programs)
    edited = programs.get(7).model_copy(update={"max_cycle_ms": 900})
    rev2 = programs.save_draft(edited, "carol")
    assert (rev2.revision, rev2.state, rev2.author) == (2, "draft", "carol")
    assert programs.get(7, 1).state == "active"
    with pytest.raises(ServiceError) as e:
        programs.save_draft(programs.get(7, 1), "dave")        # a draft already exists
    assert e.value.code == "draft-exists"
    _activate(programs, author="carol", approver="quinn")
    assert programs.get(7, 2).state == "active" and programs.get(7, 1).state == "approved"
    assert [p.revision for p in programs.list()] == [2]


def test_tampered_approved_content_cannot_be_activated(svc):
    programs, store, _ = svc
    programs.save_draft(make_program(), "alice")
    programs.verify(7, 1, "alice")
    programs.approve(7, 1, "quinn")
    p = programs.get(7, 1)
    store.program_save(p.model_copy(update={"max_cycle_ms": 1}))    # edit outside the approval process
    assert not programs.integrity(7, 1)["ok"]
    with pytest.raises(ServiceError) as e:
        programs.activate(7, 1, "quinn")
    assert e.value.code == "signature-mismatch"


def test_diff_reports_tool_changes(svc):
    programs, _, _ = svc
    programs.save_draft(make_program(), "alice")
    _activate(programs)
    p = programs.get(7)
    tools = [t.model_copy(deep=True) for t in p.tools]
    tools[1].roi.cx = 12.5
    tools[1].params["threshold"] = 90
    tools.insert(0, ToolSpec(id="color", type="color.id", fixture=None))
    programs.save_draft(p.model_copy(update={"tools": tools, "max_cycle_ms": 1200}), "carol")
    d = programs.diff(7, 1, 2)
    assert d["tools"]["added"] == ["color"] and d["tools"]["removed"] == []
    changed = {c["id"]: c["paths"] for c in d["tools"]["changed"]}
    assert set(changed["clip"]) == {"roi.cx", "params.threshold"}
    assert any(f["path"] == "max_cycle_ms" for f in d["fields"])
    assert not d["identical"] and d["signature_a"] == format_signature(programs.get(7, 1).plc_signature())
    assert programs.diff(7, 1, 1)["identical"]


def test_invalid_program_rejected(svc):
    programs, _, _ = svc
    with pytest.raises(ServiceError) as e:
        programs.save_draft(make_program(number=1000), "alice")
    assert e.value.code == "invalid-number"
    p = make_program()
    p = p.model_copy(update={"tools": [*p.tools, p.tools[0]]})
    with pytest.raises(ServiceError) as e:
        programs.save_draft(p, "alice")
    assert e.value.code == "duplicate-tool-id"
    with pytest.raises(ServiceError) as e:
        programs.save_draft(make_program(), " ")
    assert e.value.code == "user-required"


def required_clip_plan(p):
    p.resources["required_checks"] = {
        "clip": {"type": "presence.area", "camera_role": "main", "fixture": "locator",
                 "minimums": {"area_pct": 27.5}}
    }
    from clcvision.model.program import Limits
    p.tool("clip").limits = {"area_pct": Limits(lo=27.5)}
    return p


@pytest.mark.parametrize("change", ["delete", "report", "disable", "weaken", "remove-plan"])
def test_required_clips_cannot_be_removed_or_weakened_on_save(svc, change):
    programs, _, _ = svc
    p = programs.save_draft(required_clip_plan(make_program()), "alice")
    if change == "delete":
        p.tools = [t for t in p.tools if t.id != "clip"]
    elif change == "report":
        p.tool("clip").gating = False
    elif change == "disable":
        p.tool("clip").enabled = False
    elif change == "weaken":
        p.tool("clip").limits["area_pct"].lo = 20.0
    else:
        del p.resources["required_checks"]
    with pytest.raises(ServiceError, match="required check|required-check|Required check"):
        programs.save_draft(p, "alice", new_revision=True)
    assert programs.get(7, 1).tool("clip").gating


def test_required_image_quality_is_protected_without_demanding_an_ng_part(svc):
    programs, _, _ = svc
    p = required_clip_plan(make_program(regression={"ok": ["ok1"], "ng": ["ng1"]}))
    p.tools.append(ToolSpec(id="image_quality", type="quality.image", fixture=None))
    p.resources["required_checks"]["image_quality"] = {
        "type": "quality.image", "camera_role": "main", "fixture": None,
        "minimums": {}, "isolated_ng_required": False,
    }
    original = programs._engine.execute

    def with_quality(*args, **kwargs):
        result = original(*args, **kwargs)
        result.tools.append(ToolResult("image_quality", ToolStatus.OK))
        return result

    programs._engine.execute = with_quality
    programs.save_draft(p, "alice")
    report = programs.verify(7, 1, "alice")
    assert report["ok"] and not report["missing_required_rejects"]
    p.tools = [t for t in p.tools if t.id != "image_quality"]
    with pytest.raises(ServiceError, match="Required check"):
        programs.save_draft(p, "alice")


def test_required_label_can_pin_additional_parameters_but_cannot_be_bypassed(svc):
    programs, _, _ = svc
    draft = make_program()
    draft.tools.append(ToolSpec(id="label", type="code.read", fixture=None, params={"formats": ["DataMatrix"]}))
    draft.resources["required_checks"] = {
        "label": {"type": "code.read", "camera_role": "main", "fixture": None, "minimums": {},
                  "fixed_params": {"formats": ["DataMatrix"]}},
    }
    saved = programs.save_draft(draft, "alice")
    rule = saved.resources["required_checks"]["label"]
    rule["fixed_params"]["expected_regex"] = saved.tool("label").params["expected_regex"] = r"9AW\d{6}"
    saved = programs.save_draft(saved, "alice")
    payload = ToolResult("label", ToolStatus.OK, {"format": "DataMatrix", "text": "9AW000004"})
    assert not result_errors(saved, [payload])
    for values in ({}, {"format": "QR", "text": "9AW000004"}, {"format": "DataMatrix", "text": "2AW000004"}):
        assert "label" in result_errors(saved, [ToolResult("label", ToolStatus.OK, values)])

    for key, value in (("presence", "if_present"), ("formats", ["QRCode"]), ("expected_regex", ".*")):
        tampered = saved.model_copy(deep=True)
        tampered.tool("label").params[key] = value
        with pytest.raises(ServiceError, match="Required check|Required label"):
            programs.save_draft(tampered, "alice")
    del saved.resources["required_checks"]["label"]["fixed_params"]["expected_regex"]
    with pytest.raises(ServiceError, match="cannot be removed or weakened"):
        programs.save_draft(saved, "alice")


def test_verification_requires_a_rejection_from_the_required_clip(svc, monkeypatch):
    programs, _, _ = svc
    programs.save_draft(required_clip_plan(make_program()), "alice")
    execute = programs._engine.execute

    def wrong_reject(*args, **kwargs):
        result = execute(*args, **kwargs)
        if result.first_fail == "clip":
            result.first_fail = "locator"
        return result

    with monkeypatch.context() as m:
        m.setattr(programs._engine, "execute", wrong_reject)
        report = programs.verify(7, 1, "alice")
        assert not report["ok"] and report["missing_required_rejects"] == ["clip"]
    assert programs.verify(7, 1, "alice")["ok"]


def test_release_report_is_revision_bound_and_checks_actual_evidence(svc, monkeypatch):
    programs, _, _ = svc
    programs.save_draft(make_program(), "alice")
    assert not programs.release_readiness(7, 1, "quinn")["approval_ready"]
    programs.verify(7, 1, "alice")
    review = programs.release_readiness(7, 1, "quinn")
    assert review["approval_ready"] and review["report"]["ok_samples"] == 1
    assert not programs.release_readiness(7, 1, "alice")["approval_ready"]
    decode = programs._library.load
    monkeypatch.setattr(programs._library, "load", lambda key: image(NG_LEVEL) if key == "ok1" else decode(key))
    with pytest.raises(ServiceError, match="missing or changed"):
        programs.approve(7, 1, "quinn")
    assert not programs.verify(7, 1, "alice")["ok"]
    assert programs.get(7, 1).state == "draft"


def test_approval_refuses_stale_review_token_and_keeps_activation_separate(svc):
    programs, _, _ = svc
    programs.save_draft(make_program(), "alice")
    programs.verify(7, 1, "alice")
    review = programs.release_readiness(7, 1, "quinn")
    with pytest.raises(ServiceError) as exc:
        programs.approve(7, 1, "quinn", expected_review="0" * 64)
    assert exc.value.code == "review-changed"
    programs.approve(7, 1, "quinn", expected_review=review["review_token"])
    assert programs.active(7) is None
    proposed = programs.save_draft(programs.get(7, 1), "alice")
    assert proposed.revision == 2
    assert programs.release_readiness(7, 2, "quinn")["report"] is None


def test_legacy_verified_revision_needs_a_fresh_replay_but_is_not_changed_on_view(svc):
    programs, store, _ = svc
    draft = programs.save_draft(make_program(), "alice")
    store.program_save(draft.model_copy(update={"state": "verified"}))
    assert "No saved replay" in programs.release_readiness(7, 1, "quinn")["blockers"][0]
    assert programs.get(7, 1).state == "verified"
    with pytest.raises(ServiceError) as exc:
        programs.approve(7, 1, "quinn")
    assert exc.value.code == "release-evidence"
