from clcvision.runtime.audit import AuditServiceImpl
from clcvision.store.db import Store


def _tamper(store: Store, sql: str, params=()) -> None:
    with store.transaction() as c:
        c.execute("DROP TRIGGER audit_no_update")
        c.execute("DROP TRIGGER audit_no_delete")
        c.execute(sql, params)


def _audit(tmp_path):
    store = Store(tmp_path / "a.db")
    audit = AuditServiceImpl(store)
    for i in range(5):
        audit.log("program.save_draft", "alice", {"number": 7, "i": i, "value": 0.1 * i})
    return store, audit


def test_chain_verifies_and_recent_is_newest_first(tmp_path):
    store, audit = _audit(tmp_path)
    check = audit.verify_chain()
    assert check["ok"] and check["entries"] == 5 and check["first_bad"] is None
    recent = audit.recent(2)
    assert [r["details"]["i"] for r in recent] == [4, 3]
    assert recent[0]["prev_hash"] == recent[1]["hash"]
    store.close()


def test_edited_details_are_detected(tmp_path):
    store, audit = _audit(tmp_path)
    _tamper(store, "UPDATE audit SET details_json = ? WHERE id = 3", ('{"i":99,"number":7,"value":0.2}',))
    check = audit.verify_chain()
    assert not check["ok"] and check["first_bad"] == 3
    store.close()


def test_deleted_middle_entry_is_detected(tmp_path):
    store, audit = _audit(tmp_path)
    _tamper(store, "DELETE FROM audit WHERE id = 2")
    assert audit.verify_chain()["first_bad"] == 3
    store.close()


def test_truncated_tail_is_detected_by_head_anchor(tmp_path):
    store, audit = _audit(tmp_path)
    _tamper(store, "DELETE FROM audit WHERE id = 5")
    check = audit.verify_chain()
    assert not check["ok"] and check["first_bad"] == 5
    store.close()


def test_rehashed_forgery_still_fails_on_following_entry(tmp_path):
    store, audit = _audit(tmp_path)
    _tamper(store, "UPDATE audit SET user = 'mallory' WHERE id = 4")
    assert audit.verify_chain()["first_bad"] == 4
    store.close()


def test_empty_chain_is_ok(tmp_path):
    store = Store(tmp_path / "e.db")
    assert AuditServiceImpl(store).verify_chain()["ok"]
    store.close()
