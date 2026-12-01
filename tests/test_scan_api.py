"""Auto-detect web API (lane S): scan library images or the live camera, images, draft program, studio apply."""
from __future__ import annotations

from dataclasses import replace
from urllib.parse import quote

import cv2
import pytest
from fastapi.testclient import TestClient

from clcvision.acquisition.synthetic import render_part_with_truth
from clcvision.model.program import Program, ToolSpec
from clcvision.web.app import create_app
from clcvision.web.fakes import build_fake_context


def code_of(r) -> str | None:
    body = r.json()
    code = body.get("code", body.get("error"))
    return code.get("code") if isinstance(code, dict) else code


def _client(ctx, role="engineer", name="e.ng"):
    client = TestClient(create_app(ctx, version="test"))
    client.cookies.set("clcv_user", quote(f"{name}|{role}", safe=""))
    return client


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    ctx = build_fake_context(data_dir=tmp_path_factory.mktemp("scan-api"))
    img, truth = render_part_with_truth(3)
    ok, buf = cv2.imencode(".png", img)
    assert ok
    image_id = ctx.library.add(buf.tobytes(), "part.png", "scan-test", "ok", "e.ng")["id"]
    client = _client(ctx)
    r = client.post("/api/scan", json={"image_ids": [image_id], "program": {
        "number": 5, "name": "x", "cameras": [{"role": "main", "nominal_mm_per_px": 0.25}], "tools": []}})
    assert r.status_code == 200, r.text
    return ctx, client, image_id, truth, r.json()


def test_scan_from_library_image(env):
    ctx, client, image_id, truth, d = env
    assert d["scan_id"].startswith("s") and d["image_size"] == {"w": 1280, "h": 960} and d["frames"] == 1
    assert d["px_per_mm"] == 4.0 and d["source"] == {"source": "library", "image_ids": [image_id]}
    kinds = [c["kind"] for c in d["candidates"]]
    assert kinds[0] == "locator" and "code" in kinds and "bright_blob" in kinds
    code = next(c for c in d["candidates"] if c["kind"] == "code")
    assert code["metrics"]["text"] == truth.label_text
    assert d["timing_ms"]["total"] < 3000
    for p in d["proposals"]:
        ToolSpec.model_validate(p["tool"])
        assert p["candidate_id"] in {c["id"] for c in d["candidates"]}
    for name in ("overlay.png", "heat.png"):
        r = client.get(f"/api/scan/{d['scan_id']}/{name}")
        assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content[:4] == b"\x89PNG"
    again = client.get(f"/api/scan/{d['scan_id']}").json()
    assert again["candidates"] == d["candidates"] and again["overlay_url"].endswith("overlay.png")


def test_scan_errors_and_roles(env):
    ctx, client, image_id, _, d = env
    assert client.get("/api/scan/s20200101-000000-abcdef").status_code == 404
    assert client.get("/api/scan/..%2Fsecrets/overlay.png").status_code == 404
    assert client.post("/api/scan", json={}).status_code == 422
    assert client.post("/api/scan", json={"image_ids": ["nope"]}).status_code == 404
    r = client.post("/api/scan", json={"image_ids": [image_id], "region": {"x": 0, "y": 0, "w": 5, "h": 5}})
    assert r.status_code == 422 and code_of(r) == "bad-scan"
    op = _client(ctx, "operator", "o.p")
    assert op.post("/api/scan", json={"image_ids": [image_id]}).status_code in (403, 409)
    assert op.get(f"/api/scan/{d['scan_id']}/overlay.png").status_code in (403, 409)
    assert op.post(f"/api/scan/{d['scan_id']}/program", json={"name": "x"}).status_code in (403, 409)


def test_scan_with_region_and_live_camera(env):
    ctx, client, image_id, _, _ = env
    r = client.post("/api/scan", json={"image_ids": [image_id], "region": {"x": 300, "y": 200, "w": 700, "h": 560},
                                       "max_candidates": 8})
    assert r.status_code == 200
    d = r.json()
    assert len(d["candidates"]) <= 8 and d["region"]["kind"] == "rect"
    r = client.post("/api/scan", json={"camera": {"role": "main", "frames": 2}})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["frames"] == 2 and data["source"]["source"] == "camera"
    captures = data["source"]["captures"]
    assert len(captures) == 2 and captures[0]["camera_serial"] == captures[1]["camera_serial"]
    assert data["timing_ms"]["request"] >= data["timing_ms"]["capture"]
    assert client.get(f"/api/scan/{data['scan_id']}").json()["source"]["captures"] == captures


def test_live_scan_rejects_camera_switch(env, monkeypatch):
    ctx, client, _, _, _ = env
    grab = ctx.fleet.grab
    frame = grab(ctx.settings.station_id, "main")
    frames = iter([frame, replace(frame, camera_serial="different-camera")])
    monkeypatch.setattr(ctx.fleet, "grab", lambda *args: next(frames))
    result = client.post("/api/scan", json={"camera": {"role": "main", "frames": 2}})
    assert result.status_code == 409 and code_of(result) == "camera-changed"


def test_scan_to_draft_program(env):
    ctx, client, _, _, d = env
    sel = [c["id"] for c in d["candidates"] if c["kind"] in ("code", "label", "bright_blob")][:6]
    r = client.post(f"/api/scan/{d['scan_id']}/program", json={"name": "Auto-detect test", "number": 777,
                                                                 "part_numbers": ["PN-1"], "selected": sel})
    assert r.status_code == 200, r.text
    body = r.json()
    prog = Program.model_validate(body["program"]["program"])
    assert prog.number == 777 and prog.revision == 1 and prog.state == "draft" and prog.part_numbers == ["PN-1"]
    types = [t.type for t in prog.tools]
    assert types[:2] == ["quality.image", "locate.pattern"] and "code.read" in types
    assert body["report"]["all_ok"] is True
    assert any(p.number == 777 for p in ctx.programs.list())
    again = client.post(f"/api/scan/{d['scan_id']}/program", json={"name": "dup", "number": 777})
    assert again.status_code == 409 and code_of(again) == "number-in-use"


def test_scan_apply_to_studio_draft(env):
    ctx, client, _, _, d = env
    base = {"number": 778, "name": "studio draft", "cameras": [{"role": "main", "nominal_mm_per_px": 0.25}],
            "tools": [{"id": "clip_1", "type": "presence.area", "name": "mine", "fixture": None,
                       "roi": {"shape": "rect", "cx": 10, "cy": 10, "w": 5, "h": 5}}]}
    sel = [c["id"] for c in d["candidates"] if c["kind"] == "bright_blob"][:2]
    r = client.post(f"/api/scan/{d['scan_id']}/apply", json={"program": base, "selected": sel})
    assert r.status_code == 200, r.text
    out = r.json()
    prog = Program.model_validate(out["program"])
    ids = [t.id for t in prog.tools]
    assert len(ids) == len(set(ids)) and ids[0] == "clip_1" and prog.tool("clip_1").name == "mine"
    added = out["report"]["added"]
    assert added[0] == "locator" and len(added) == 3 and "templates" in prog.resources
    assert all(prog.tool(i).fixture == "locator" for i in added[1:])
    assert client.post(f"/api/scan/{d['scan_id']}/apply", json={"program": base, "selected": []}).status_code == 422


def test_rebuild_an_existing_number_as_a_new_revision(env):
    ctx, client, image_id, truth, d = env
    picked = [p["candidate_id"] for p in d["proposals"] if p.get("select")][:6]
    body = {"number": 41, "name": "rebuild", "selected": picked}
    first = client.post(f"/api/scan/{d['scan_id']}/program", json=body)
    assert first.status_code == 200, first.text
    again = client.post(f"/api/scan/{d['scan_id']}/program", json=body)
    assert again.status_code >= 400 and code_of(again) == "number-in-use"
    second = client.post(f"/api/scan/{d['scan_id']}/program", json={**body, "new_revision": True})
    assert second.status_code == 200, second.text
    prog = lambda r: r.json()["program"].get("program") or r.json()["program"]
    assert prog(second)["number"] == 41
    assert prog(second)["revision"] == prog(first)["revision"]        # the latest revision is a draft: replaced
