"""Hash-chained audit trail (lane 08 section 2.4.4; 21 CFR 11.10(e) used as the checklist).

Every entry stores hash = sha256(prev_hash + canonical JSON of {ts, user, event, details}). Editing, inserting or
deleting any row breaks the chain at that row; truncating the newest rows is caught by the head anchor that the
store keeps in kv ("audit.head") in the same transaction. This is tamper *evidence*, not secrecy: the point is
that a changed record can never pass verification silently.
"""
from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable
from datetime import datetime
from typing import Any

from ..store.codec import canonical_json, to_jsonable
from ..store.db import GENESIS_HASH, KV_AUDIT_HEAD, Store, iso, utc_now

log = logging.getLogger(__name__)


def entry_hash(prev_hash: str, ts: str, user: str, event: str, details: Any) -> str:
    """The chain link. details must already be JSON-ready (see to_jsonable)."""
    body = canonical_json({"ts": ts, "user": user, "event": event, "details": details})
    return hashlib.sha256((prev_hash + body).encode("utf-8")).hexdigest()


class AuditServiceImpl:
    """AuditService Protocol implementation on top of Store."""

    def __init__(self, store: Store, *, clock: Callable[[], datetime] | None = None) -> None:
        self._store = store
        self._clock = clock or utc_now

    def log(self, event: str, user: str, details: dict[str, Any] | None = None) -> None:
        """Append one entry. Raises if the database write fails: an unrecorded change must not look recorded."""
        ts = iso(self._clock())
        user = (user or "system").strip() or "system"
        payload = to_jsonable(details or {})
        self._store.audit_append(ts, user, event, canonical_json(payload),
                                 lambda prev: entry_hash(prev, ts, user, event, payload))

    def recent(self, limit: int = 100) -> list[dict[str, Any]]:
        """Newest first: {id, ts, user, event, details, prev_hash, hash}."""
        out = []
        for row in self._store.audit_recent(limit):
            row["details"] = json.loads(row.pop("details_json"))
            out.append(row)
        return out

    def verify_chain(self) -> dict[str, Any]:
        """Recompute the whole chain. first_bad is the id of the first entry that does not verify."""
        expected_prev = GENESIS_HASH
        entries = 0
        last: dict[str, Any] | None = None
        for row in self._store.audit_iter():
            entries += 1
            try:
                details = json.loads(row["details_json"])
                good = row["prev_hash"] == expected_prev and row["hash"] == entry_hash(
                    row["prev_hash"], row["ts"], row["user"], row["event"], details)
            except (ValueError, TypeError):
                good = False
            if not good:
                return {"ok": False, "entries": entries, "first_bad": int(row["id"]),
                        "detail": f"entry {row['id']} does not match the hash chain"}
            expected_prev = row["hash"]
            last = row
        head = self._store.kv_get(KV_AUDIT_HEAD)
        if last is None:
            if head:
                return {"ok": False, "entries": 0, "first_bad": int(head.get("id", 0)) or None,
                        "detail": "audit entries are missing (head anchor points to a deleted entry)"}
            return {"ok": True, "entries": 0, "first_bad": None, "detail": "empty audit trail"}
        if not head or int(head.get("id", -1)) != int(last["id"]) or head.get("hash") != last["hash"]:
            first_missing = int(last["id"]) + 1 if head and int(head.get("id", 0)) > int(last["id"]) \
                else int(last["id"])
            return {"ok": False, "entries": entries, "first_bad": first_missing,
                    "detail": "the newest audit entries were removed or the head anchor was altered"}
        return {"ok": True, "entries": entries, "first_bad": None, "detail": "chain verified"}
