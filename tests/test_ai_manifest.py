"""The AI interface: GET /api/ai/manifest lists real endpoints only, writes stay behind roles, and the program report
answers what an assistant needs before proposing a change."""
from __future__ import annotations

import re
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from clcvision.insights.manifest import ENDPOINTS, manifest
from clcvision.web.app import create_app
from clcvision.web.fakes import build_fake_context

ROLES = ("operator", "technician", "engineer", "quality", "admin")


@pytest.fixture()
def app():
    return create_app(build_fake_context(), version="test")


@pytest.fixture()
def client(app) -> TestClient:
    return TestClient(app)


def _pattern(path: str) -> re.Pattern[str]:
    return re.compile("^" + re.sub(r"\{[^}]+\}", "[^/]+", path) + "$")


def test_manifest_is_served_and_complete(client):
    m = client.get("/api/ai/manifest").json()
    assert m == manifest()
    assert m["conventions"]["auth"] and m["workflows"]
    groups = {e["group"] for e in m["endpoints"]}
    assert {"look", "test", "results", "insights", "setup", "station"} <= groups
    for e in m["endpoints"]:
        assert e["method"] in ("GET", "POST") and e["purpose"] and e["effect"] in ("read", "write")
        assert e["role"] in ROLES
        for name in re.findall(r"\{([^}]+)\}", e["path"]):
            assert name in (e.get("params") or {}), f"{e['path']}: path parameter {name} undocumented"


def test_every_manifest_endpoint_is_a_real_route(app):
    # the OpenAPI document lists every API route with its methods (routers are nested, app.routes is not flat)
    routes = [(m.upper(), p) for p, ops in app.openapi()["paths"].items() for m in ops]
    assert len(routes) > 50
    missing = []
    for e in ENDPOINTS:
        if not any(m == e["method"] and _pattern(e["path"]).match(_concrete(p)) for m, p in routes):
            missing.append(f"{e['method']} {e['path']}")
    assert not missing, missing


def _concrete(route_path: str) -> str:
    """App route '/api/results/{inspection_id}' -> '/api/results/x' so manifest placeholders of any name match."""
    return re.sub(r"\{[^}]+\}", "x", route_path)


def test_the_needed_capabilities_are_listed():
    listed = {(e["method"], e["path"]) for e in ENDPOINTS}
    for need in [("GET", "/api/cameras/live/{serial}.jpg"), ("POST", "/api/studio/run"),
                 ("POST", "/api/station/trigger"), ("GET", "/api/results"), ("GET", "/api/insights/failure"),
                 ("POST", "/api/scan"), ("POST", "/api/studio/teach"), ("POST", "/api/identify"),
                 ("GET", "/api/ai/program-report"), ("GET", "/api/insights/baselines")]:
        assert need in listed, need


def test_writes_need_more_than_an_operator():
    for e in ENDPOINTS:
        if e["effect"] == "write":
            assert e["role"] != "operator", e["path"]


@pytest.mark.parametrize("e", [e for e in ENDPOINTS if e["effect"] == "write" and "{" not in e["path"]],
                         ids=lambda e: e["path"])
def test_write_endpoints_refuse_an_operator(client, e):
    client.cookies.set("clcv_user", quote("olga|operator", safe=""))
    r = client.request(e["method"], e["path"], json={})
    assert r.status_code >= 400, f"{e['path']} accepted an operator write"


def test_read_endpoints_answer_an_operator(client):
    client.cookies.set("clcv_user", quote("olga|operator", safe=""))
    for path in ("/api/ai/manifest", "/api/insights/failure", "/api/insights/baselines?program=117",
                 "/api/insights/cycle-times", "/api/ai/program-report?number=117", "/api/identify/settings"):
        assert client.get(path).status_code == 200, path


def test_program_report_shape(client):
    rep = client.get("/api/ai/program-report?number=117").json()
    assert set(rep) >= {"program", "counts", "checks", "timing", "findings", "suggested_changes", "identification",
                        "how_to_apply"}
    for f in rep["findings"]:
        assert f["severity"] in ("bad", "warn", "info") and f["text"]
    order = [f["severity"] for f in rep["findings"]]
    assert order == sorted(order, key=["bad", "warn", "info"].index)
    for s in rep["suggested_changes"]:
        assert s["change"] in ("loosen", "tighten", "add") and s["text"] and "ok_rejected" in s["effect"]
