"""Lane CAM2 item 3 (QA2 #4): a draft program made on the Inspect page opens in Studio on its own source picture (the
capture it was made from), not on the station camera's newest picture."""
from __future__ import annotations

import copy
from pathlib import Path

import cv2
import pytest
from fastapi.testclient import TestClient

from clcvision.inspect import get_captures, get_jobs
from clcvision.web.app import create_app
from clcvision.web.fakes import build_fake_context
from clcvision.web.routes.studio import SOURCE_COLLECTION, _load_program
from tests.fixtures.inspect import synth

TECH = {"Cookie": "clcv_user=Tina%7Ctechnician"}
ENG = {"Cookie": "clcv_user=Eve%7Cengineer"}
STUDIO_JS = Path(__file__).resolve().parents[1] / "clcvision" / "web" / "static" / "studio" / "studio.js"


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    ctx = build_fake_context(data_dir=tmp_path_factory.mktemp("cam2studio"))
    client = TestClient(create_app(ctx, version="test"))
    ok, buf = cv2.imencode(".png", synth.make_part(0))
    r = client.post("/api/inspect/captures/upload", headers=TECH, files={"file": ("part.png", buf.tobytes(), "image/png")},
                    data={"title": "part.png"})
    cid = r.json()["id"]
    r = client.post("/api/inspect/analyze", headers=TECH, json={"capture_id": cid, "polygon": synth.region(),
                                                                 "options": {"sensitivity": 0.5}})
    job = get_jobs(ctx).wait(r.json()["job_id"], 60)
    assert job is not None and job.state == "done"
    r = client.post("/api/inspect/make-program", headers=ENG, json={"capture_id": cid, "name": "Bracket", "verify_orientation": False})
    assert r.status_code == 200, r.text
    return client, ctx, cid, r.json()


def _copy(ctx, number, new_number, notes):
    prog = copy.deepcopy(_load_program(ctx, number, None))
    prog.number, prog.revision, prog.notes = new_number, 1, notes
    return prog


def test_draft_from_inspect_opens_on_its_capture(made):
    client, ctx, cid, out = made
    data = client.get(f"/api/studio/programs/{out['number']}", headers=ENG).json()
    image_id = data["source_image_id"]
    assert image_id and image_id == out["source_image_id"]      # copied (audited) by Make program (lane FIX2)
    meta = ctx.library.get(image_id)
    assert meta.get("collection", SOURCE_COLLECTION) == SOURCE_COLLECTION
    assert cid in (meta.get("filename") or image_id)
    assert ctx.library.load(image_id).shape[:2] == get_captures(ctx).image(cid).shape[:2]
    # copied once: the next visit finds the same library image
    again = client.get(f"/api/studio/programs/{out['number']}?rev={out['revision']}", headers=ENG).json()
    assert again["source_image_id"] == image_id
    assert len(ctx.library.list(SOURCE_COLLECTION)) == 1


def test_resources_source_capture_is_the_contract_for_the_wizard(made):
    client, ctx, _, out = made
    ok, buf = cv2.imencode(".png", synth.make_part(1))
    r = client.post("/api/inspect/captures/upload", headers=TECH, files={"file": ("p2.png", buf.tobytes(), "image/png")},
                    data={"title": "p2.png"})
    cid2 = r.json()["id"]
    wizard = _copy(ctx, out["number"], out["number"] + 50, notes="Made by the wizard")
    wizard.resources = {**(wizard.resources or {}), "source_capture": cid2}
    saved = ctx.programs.save_draft(wizard, "Eve")
    data = client.get(f"/api/studio/programs/{saved.number}", headers=ENG).json()
    # lane FIX2 (QA3-B #9): the read names the capture but does not copy; Studio asks for the copy explicitly
    assert data["source_capture_id"] == cid2 and data["source_image_id"] is None
    data = client.post(f"/api/studio/programs/{saved.number}/source-image", headers=ENG).json()
    assert cid2 in ctx.library.get(data["source_image_id"]).get("filename", data["source_image_id"])


def test_program_without_a_capture_opens_as_before(made):
    client, ctx, _, out = made
    plain = _copy(ctx, out["number"], out["number"] + 60, notes="")
    plain.resources = {}
    saved = ctx.programs.save_draft(plain, "Eve")
    assert client.get(f"/api/studio/programs/{saved.number}", headers=ENG).json()["source_image_id"] is None


def test_studio_picks_the_source_picture_first():
    js = STUDIO_JS.read_text(encoding="utf-8")
    assert "S.sourceImage = data.source_image_id" in js
    assert "const first = source || library.firstImage();" in js
