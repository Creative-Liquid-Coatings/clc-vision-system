"""Insights web API and pages against the fake context (and a real station for the auto-select setting)."""
from __future__ import annotations

import dataclasses
from pathlib import Path
from urllib.parse import quote

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from clcvision.runtime.services import ServiceError
from clcvision.web.app import create_app
from clcvision.web.routes._common import refusal_status
from clcvision.web.fakes import build_fake_context
from tests.test_runtime_fakes import Rig

LAST_ID = 10042          # newest seeded result (NG, clip 1 missing)
STATIC = Path(__file__).resolve().parents[1] / "clcvision" / "web" / "static" / "js"


@pytest.fixture()
def ctx():
    return build_fake_context()


@pytest.fixture()
def client(ctx) -> TestClient:
    return TestClient(create_app(ctx, version="test"))


def as_user(client: TestClient, name: str, role: str) -> TestClient:
    client.cookies.set("clcv_user", quote(f"{name}|{role}", safe=""))
    return client


def forbidden(r) -> None:
    assert r.status_code == 403 and r.json()["error"] == "forbidden", r.text


def refused(r, code: str) -> dict:
    # TIDYA: 403 role / 422 input / 404 missing / 409 state (routes/_common.refusal_status)
    assert r.status_code == refusal_status(ServiceError(code, "")), r.text
    body = r.json()
    assert body["error"] == code and body["message"]
    return body


# ---------------------------------------------------------------- why it failed
def test_latest_ng_explained_with_crops_and_links(client):
    r = client.get("/api/insights/failure")
    assert r.status_code == 200
    d = r.json()
    assert d["id"] == LAST_ID and d["total_name"] == "NG"
    assert d["headline"].startswith("Rejected because Clip 1 seated measured 140 px but needs 1800 to 4200 px")
    assert "(good parts" in d["headline"]
    clip = d["failing"][0]
    assert clip["tool_id"] == "clip1" and clip["checks"][0]["good_range"] is not None
    assert d["links"]["result"] == f"/results/{LAST_ID}" and d["links"]["why"] == f"/why/{LAST_ID}"
    img = client.get(clip["crop_url"])
    assert img.status_code == 200 and img.headers["content-type"] == "image/jpeg"
    crop = cv2.imdecode(np.frombuffer(img.content, np.uint8), cv2.IMREAD_COLOR)
    assert max(crop.shape[:2]) == 360
    assert client.get(clip["crop_url"]).content == img.content          # cached, identical


def test_why_for_any_result_id_and_errors(client):
    assert client.get(f"/api/insights/failure?id={LAST_ID - 1}").status_code == 200
    ok_id = next(i for i in range(10001, LAST_ID) if client.get(f"/api/results/{i}").json()["total_name"] == "OK")
    d = client.get(f"/api/insights/failure?id={ok_id}").json()
    assert d["headline"].startswith("Part OK") and d["failing"] == []
    assert client.get("/api/insights/failure?id=999").status_code == 404
    refused(client.get("/api/insights/failure?id=abc"), "bad-id")
    assert client.get(f"/api/insights/failure/{LAST_ID}/crop/nosuch.jpg").status_code == 404


def test_colour_failure_has_swatches(client):
    for i in range(LAST_ID, 10000, -1):
        d = client.get(f"/api/insights/failure?id={i}").json()
        colour = [f for f in d["failing"] if f.get("colour")]
        if colour:
            c = colour[0]["colour"]
            assert c["expected"]["hex"].startswith("#") and c["measured"]["hex"].startswith("#")
            return
    pytest.fail("the fake history has no colour failure")


# ---------------------------------------------------------------- baselines, timing, report
def test_baselines_cycle_times_and_program_report(client):
    b = client.get("/api/insights/baselines?program=117").json()
    keys = {c["key"] for c in b["checks"]}
    assert {"clip1.area_px", "edge.position_mm", "color.delta_e"} <= keys
    clip = next(c for c in b["checks"] if c["key"] == "clip1.area_px")
    assert clip["ok"]["count"] > 10 and clip["histogram"]["edges"] and "lo" in clip["suggestion"]
    assert "_limit" not in b
    assert client.get("/api/insights/baselines?program=4242").status_code == 404
    t = client.get("/api/insights/cycle-times?program=117").json()
    assert t["program"] == 117 and isinstance(t["phases"], list)
    rep = client.get("/api/ai/program-report?number=117").json()
    assert rep["program"]["number"] == 117 and rep["checks"] and "how_to_apply" in rep
    assert isinstance(rep["findings"], list) and isinstance(rep["suggested_changes"], list)
    # TIDYA (QA2 #8): the fake's demo locator is now a real tool type (locate.pattern), so it is identified
    assert (rep["identification"]["locator"] or {}).get("type") == "locate.pattern"
    assert client.get("/api/ai/program-report?number=4242").status_code == 404


# ---------------------------------------------------------------- identify
def test_identify_inputs_and_sources(client):
    refused(client.post("/api/identify", json={}), "identify-input")
    refused(client.post("/api/identify", json={"image_id": "lg117-0001", "result_id": 1}), "identify-input")
    refused(client.post("/api/identify", json={"image_id": "lg117-0001", "programs": "117"}), "identify-input")
    refused(client.post("/api/identify", json={"image_id": "lg117-0001", "stop_score": 2}), "identify-input")
    r = client.post("/api/identify", json={"image_id": "lg117-0001"})
    assert r.status_code == 200 and r.json()["source"] == {"image_id": "lg117-0001"}
    d = client.post("/api/identify", json={"result_id": "latest"}).json()
    assert d["source"]["result_id"] == LAST_ID and d["best"] is None and d["confident"] is False
    forbidden(client.post("/api/identify", json={"image_id": "lg117-0001", "include_drafts": True}))
    assert as_user(client, "eve", "engineer").post(
        "/api/identify", json={"image_id": "lg117-0001", "include_drafts": True}).status_code == 200


def test_identify_settings_on_a_station_without_it(client):
    assert client.get("/api/identify/settings").json()["available"] is False
    forbidden(client.post("/api/identify/settings", json={"enabled": True}))
    refused(as_user(client, "eve", "engineer").post("/api/identify/settings", json={"enabled": True}),
            "auto-select-unavailable")


@pytest.mark.parametrize("mode", ["test", "run"])
def test_identify_settings_roles_and_production_rule(ctx, tmp_path, mode):
    rig = Rig(tmp_path, mode=mode, parts=False)
    try:
        c = TestClient(create_app(dataclasses.replace(ctx, station=rig.station, programs=rig.programs), version="t"))
        s = c.get("/api/identify/settings").json()
        assert s["available"] and s["enabled"] is False and s["min_confidence"] == 0.6
        forbidden(c.post("/api/identify/settings", json={"enabled": True}))
        as_user(c, "eve", "engineer")
        if mode == "test":
            r = c.post("/api/identify/settings", json={"enabled": True, "min_confidence": 0.7})
            assert r.status_code == 200 and r.json()["enabled"] and r.json()["min_confidence"] == 0.7
            refused(c.post("/api/identify/settings", json={"min_confidence": 5}), "auto-select-invalid")
        else:
            refused(c.post("/api/identify/settings", json={"enabled": True}), "auto-select-production")
            refused(c.post("/api/identify/settings", json={"allow_in_production": True}), "auto-select-production")
            as_user(c, "quinn", "quality")
            r = c.post("/api/identify/settings", json={"allow_in_production": True, "enabled": True})
            assert r.status_code == 200 and r.json()["allow_in_production"] and r.json()["enabled"]
    finally:
        rig.close()


# ---------------------------------------------------------------- pages and links
def test_pages_render_and_are_linked(client):
    for url, script in (("/why", "page-why.js"), (f"/why/{LAST_ID}", "page-why.js"),
                        ("/insights?program=117", "page-insights.js"), ("/insights", "page-insights.js")):
        r = client.get(url)
        assert r.status_code == 200 and script in r.text, url
    page = client.get(f"/why/{LAST_ID}").text
    assert f'data-inspection-id="{LAST_ID}"' in page and 'href="/insights"' in page
    assert 'data-program="117"' in client.get("/insights?program=117").text
    for name in ("page-run.js", "page-results.js", "page-result.js"):
        assert '"/why/"' in (STATIC / name).read_text(encoding="utf-8"), name
