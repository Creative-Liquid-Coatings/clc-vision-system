"""Every lane N4a page renders with the fake context; shell contract (nav, blocks, footer) holds."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from clcvision.web.app import create_app
from clcvision.web.fakes import build_fake_context

PAGES = {"/run": "run", "/programs": "programs", "/cameras": "cameras", "/results": "results", "/challenge": "challenge",
         "/plc": "plc", "/diagnostics": "diagnostics", "/library": "library", "/audit": "audit"}


@pytest.fixture(scope="module")
def client() -> TestClient:
    return TestClient(create_app(build_fake_context(), version="test"))


@pytest.mark.parametrize("path,key", sorted(PAGES.items()))
def test_page_renders(client: TestClient, path: str, key: str) -> None:
    r = client.get(path)
    assert r.status_code == 200
    html = r.text
    assert 'data-page="' + key + '"' in html
    assert f'src="/static/js/page-{key}.js"' in html
    assert 'aria-current="page"' in html                      # active nav item
    for label in ("Run", "Programs", "Cameras", "Results", "Challenge", "PLC / IO", "Diagnostics", "Library", "Audit"):
        assert f">{label}</a>" in html
    assert "not authenticated" in html                          # footer warning required by the brief
    assert "station-1" in html


def test_result_page_renders(client: TestClient) -> None:
    r = client.get("/results/10042")
    assert r.status_code == 200
    assert 'data-inspection-id="10042"' in r.text and "page-result.js" in r.text


def test_root_redirects_to_run(client: TestClient) -> None:
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "/run"


def test_unknown_page_is_html_404(client: TestClient) -> None:
    r = client.get("/nope", headers={"accept": "text/html"})
    assert r.status_code == 404 and "Page not found" in r.text


def test_unknown_api_is_json_404(client: TestClient) -> None:
    r = client.get("/api/nope")
    assert r.status_code == 404 and r.json()["error"] == "not_found"


@pytest.mark.parametrize("path", ["/static/css/shell.css", "/static/js/shell.js", "/static/js/ui.js", "/static/js/overlay.js"]
                         + [f"/static/js/page-{k}.js" for k in list(PAGES.values()) + ["result"]])
def test_static_assets_served(client: TestClient, path: str) -> None:
    r = client.get(path)
    assert r.status_code == 200 and len(r.content) > 200
    assert "\x60" not in r.text or path.endswith(".css")       # no template literals: keeps the code reviewable offline


def test_user_selector_reflects_cookie(client: TestClient) -> None:
    client.cookies.set("clcv_user", "q.patel%7Cquality")
    try:
        html = client.get("/run").text
        assert 'data-role="quality"' in html and 'value="q.patel"' in html
    finally:
        client.cookies.clear()
