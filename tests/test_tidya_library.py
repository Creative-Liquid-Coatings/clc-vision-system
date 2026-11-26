"""Lane TIDYA: Library delete, refusal statuses, why-link labels, status last_result_id, technician Drawings menu.

Library delete (QA3-A #7): engineer and above, refused while a program uses the picture (the programs are named), refused
for read-only collections, the file is kept in the library's _deleted folder, its thumbnail goes, the audit trail
records library.delete. Refusals (QA3-B #21): 403 role, 422 input, 404 missing, 409 state conflict only.
"""
from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from clcvision.library.service import ImageLibraryImpl
from clcvision.runtime.services import ServiceError
from clcvision.web.app import create_app
from clcvision.web.fakes import build_fake_context
from clcvision.web.routes._common import refusal_status, refuse
from clcvision.web.routes._views import station_view

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "clcvision" / "web" / "static" / "js"


def _hdr(role: str, name: str = "Ann") -> dict[str, str]:
    return {"Cookie": f"clcv_user={name}%7C{role}"}


class _Audit:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, dict]] = []

    def log(self, event: str, user: str, details: dict | None = None) -> None:
        self.rows.append((event, user, dict(details or {})))


@pytest.fixture()
def real_lib(tmp_path: Path):
    """A fake station whose library is the real file-based ImageLibraryImpl."""
    ctx = build_fake_context(data_dir=tmp_path / "data")
    audit = _Audit()
    lib = ImageLibraryImpl(tmp_path / "library", audit=audit)
    ctx.library = lib
    ok, buf = cv2.imencode(".png", np.full((40, 60, 3), 128, np.uint8))
    up = lib.ensure_collection("uploads", "Uploads", "upload")
    (up / "wrong.png").write_bytes(buf.tobytes())
    (up / "keep.png").write_bytes(buf.tobytes())
    legacy = lib.ensure_collection("legacy-117", "Legacy 117", "legacy")
    (legacy / "old.png").write_bytes(buf.tobytes())
    lib._scan(force=True)
    ids = {m["filename"]: m["id"] for m in lib.list()}
    return ctx, lib, audit, ids, tmp_path


def test_engineer_deletes_a_wrong_upload_kept_in_deleted_folder_and_audited(real_lib):
    ctx, lib, audit, ids, tmp = real_lib
    c = TestClient(create_app(ctx, version="t"))
    iid = ids["wrong.png"]
    assert c.get(f"/api/library/images/{iid}/thumb.jpg", headers=_hdr("engineer")).status_code == 200
    r = c.delete(f"/api/library/images/{iid}", headers=_hdr("engineer", "Eve"))
    assert r.status_code == 200, r.text
    assert r.json()["filename"] == "wrong.png"
    assert not (tmp / "library" / "uploads" / "wrong.png").exists()
    kept = tmp / "library" / "_deleted" / "uploads" / "wrong.png"
    assert kept.exists()
    meta = json.loads((kept.parent / "_meta.json").read_text(encoding="utf-8"))
    assert meta["wrong.png"]["deleted_by"] == "Eve"
    assert [e for e in audit.rows if e[0] == "library.delete"][0][1] == "Eve"
    # gone from the list, the meta, the thumbnail and the picture route; the _deleted folder is not a collection
    names = [m["filename"] for m in lib.list()]
    assert "wrong.png" not in names and "keep.png" in names
    assert all(col["id"] != "_deleted" for col in lib.collections())
    assert c.get(f"/api/library/images/{iid}/thumb.jpg", headers=_hdr("engineer")).status_code == 404
    assert c.get(f"/api/library/images/{iid}/meta", headers=_hdr("engineer")).status_code == 404
    assert c.delete(f"/api/library/images/{iid}", headers=_hdr("engineer")).status_code == 404


@pytest.mark.parametrize("role", ["operator", "technician"])   # quality ranks above engineer here
def test_delete_needs_an_engineer_403(real_lib, role):
    ctx, lib, audit, ids, tmp = real_lib
    c = TestClient(create_app(ctx, version="t"))
    r = c.delete(f"/api/library/images/{ids['wrong.png']}", headers=_hdr(role))
    assert r.status_code == 403 and r.json()["error"] == "forbidden"
    assert (tmp / "library" / "uploads" / "wrong.png").exists()


def test_read_only_collection_is_refused_403(real_lib):
    ctx, lib, audit, ids, tmp = real_lib
    c = TestClient(create_app(ctx, version="t"))
    r = c.delete(f"/api/library/images/{ids['old.png']}", headers=_hdr("admin"))
    assert r.status_code == 403 and r.json()["error"] == "read-only"
    assert "read-only" in r.json()["message"] and r.json()["action"]
    assert (tmp / "library" / "legacy-117" / "old.png").exists()


def test_picture_used_by_a_program_is_refused_with_the_program_named(real_lib):
    ctx, lib, audit, ids, tmp = real_lib
    c = TestClient(create_app(ctx, version="t"))
    iid = ids["keep.png"]
    num = sorted(int(p.number) for p in ctx.programs.list())[0]
    prog = ctx.programs.get(num)
    res = dict(prog.resources or {})
    res["regression"] = {"ok": [iid], "ng": []}
    ctx.programs.save_draft(prog.model_copy(update={"resources": res, "revision": prog.revision}), "Eve") \
        if hasattr(ctx.programs, "save_draft") else None
    users = [p for p in ctx.programs.revisions(num) if iid in json.dumps(p.model_dump(mode="json"))]
    if not users:
        pytest.skip("this fake program store cannot take a resources edit")
    r = c.delete(f"/api/library/images/{iid}", headers=_hdr("engineer"))
    assert r.status_code == 409 and r.json()["error"] == "picture-in-use", r.text
    assert f"No.{num:03d}" in r.json()["message"] and "test pictures" in r.json()["message"]
    assert (tmp / "library" / "uploads" / "keep.png").exists()


def test_capture_copy_counts_as_the_programs_source_picture(tmp_path):
    from clcvision.web.routes.library import programs_using
    ctx = build_fake_context(data_dir=tmp_path)
    num = sorted(int(p.number) for p in ctx.programs.list())[0]
    prog = ctx.programs.get(num)
    cid = "c20261125-101010-abcd"
    prog2 = prog.model_copy(update={"notes": f"Made from the Inspect part map of capture {cid}."})
    ctx.programs.revisions = lambda n: [prog2] if n == num else []          # type: ignore[assignment]
    lines = programs_using(ctx, {"id": "aaaaaaaaaaaa", "filename": f"{cid}.png", "capture_id": cid})
    assert lines and lines[0].startswith(f"No.{num:03d}") and "source picture" in lines[0]
    assert programs_using(ctx, {"id": "bbbbbbbbbbbb", "filename": "other.png"}) == []


def test_fake_library_delete_and_ui_button():
    ctx = build_fake_context()
    c = TestClient(create_app(ctx, version="t"))
    items = c.get("/api/library/images?limit=500", headers=_hdr("engineer")).json()["items"]
    legacy = [i for i in items if i["collection"].startswith("legacy")]
    if legacy:
        assert c.delete(f"/api/library/images/{legacy[0]['id']}", headers=_hdr("engineer")).status_code == 403
    js = (JS / "page-library.js").read_text(encoding="utf-8")
    assert 'api("DELETE", "/api/library/images/"' in js and "confirmBox(" in js and 'needRole("engineer")' in js
    assert "required: true" not in js.split("const files = el(")[1].split(");")[0]


@pytest.mark.parametrize("code,status", [
    ("forbidden", 403), ("self-approval", 403), ("read-only", 403),
    ("not-found", 404), ("unknown-image", 404), ("unknown_camera", 404),
    ("bad-move", 422), ("invalid-number", 422), ("missing_name", 422), ("too_long", 422), ("confirm", 422),
    ("too_large", 413),
    ("busy", 409), ("trigger_mode", 409), ("picture-in-use", 409), ("number-in-use", 409), ("stale", 409),
])
def test_refusal_status_by_kind(code, status):
    assert refusal_status(ServiceError(code, "x")) == status


def test_refuse_sets_an_explicit_status_and_the_app_uses_it():
    assert refusal_status(refuse("x-y", "m", "a", status=404)) == 404
    ctx = build_fake_context()
    c = TestClient(create_app(ctx, version="t"))
    r = c.post("/api/station/trigger", headers=_hdr("operator"), json={})
    assert r.status_code == 403 and r.json()["error"] == "forbidden"     # a role refusal, not a 409


def test_why_links_fit_the_result():
    common = (JS / "common.js").read_text(encoding="utf-8")
    assert 'CHALLENGE_PASS: "What was found"' in common and "export function whyLabel" in common
    for page in ("page-run.js", "page-result.js", "page-results.js"):
        src = (JS / page).read_text(encoding="utf-8")
        assert "whyLabel(" in src and '"Why it failed")' not in src, page


def test_status_last_result_id_falls_back_to_the_last_result():
    v = station_view({"mode": "test", "last_result": {"inspection_id": 41, "total": "OK", "cycle_ms": 12.0}})
    assert v["last_result_id"] == 41
    v = station_view({"mode": "test", "last_result_id": 7, "last_result": {"inspection_id": 41}})
    assert v["last_result_id"] == 7


def test_technician_sees_drawings_menu_operator_does_not():
    c = TestClient(create_app(build_fake_context(), version="t"))
    assert 'href="/drawings"' in c.get("/run", headers=_hdr("technician")).text
    assert 'href="/drawings"' not in c.get("/run", headers=_hdr("operator")).text


def test_health_log_dicts_become_words():
    js = (JS / "page-health.js").read_text(encoding="utf-8")
    assert "export function plainLogMessage" in js and "plainLogMessage(e.message)" in js
