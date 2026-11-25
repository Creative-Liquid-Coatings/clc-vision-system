"""Built-in help (lane HELP, 2026-11-25): /help page, help API, and the small hooks in the shell, Studio and Cameras."""
from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from clcvision.help import load_help
from clcvision.web.app import create_app
from clcvision.web.fakes import build_fake_context

WEB = Path(__file__).resolve().parents[1] / "clcvision" / "web"
STATIC = WEB / "static"
ROLES = ["operator", "technician", "engineer", "quality", "admin"]


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    return create_app(build_fake_context(data_dir=tmp_path_factory.mktemp("help")), version="test")


def client_as(app, role: str) -> TestClient:
    c = TestClient(app)
    c.cookies.set("clcv_user", quote("h.help|" + role, safe=""))
    return c


@pytest.mark.parametrize("role", ROLES)
def test_help_page_opens_for_every_role_without_the_run_mode_lock(app, role):
    r = client_as(app, role).get("/help")
    assert r.status_code == 200
    assert 'data-page="help"' in r.text and 'id="help-root"' in r.text
    assert 'data-locked="run-mode"' not in r.text           # operators can read help


def test_shell_has_help_button_css_and_script_on_every_page(app):
    c = client_as(app, "engineer")
    for path in ("/run", "/programs", "/cameras", "/inspect", "/help", "/programs/117/studio"):
        html = c.get(path).text
        assert 'id="tb-help"' in html, path
        assert '/static/css/help.css' in html and '/static/js/help.js' in html, path
        assert html.index('id="tb-help"') < html.index('id="tb-theme"'), path
        assert html.index("/static/js/shell.js") < html.index("/static/js/help.js"), path


def test_index_api_has_topics_pages_tours_and_etag(app):
    c = client_as(app, "operator")
    r = c.get("/api/help/index")
    assert r.status_code == 200
    data = r.json()
    ids = {t["id"] for t in data["topics"]}
    assert {"page.run", "tool.code.read", "camera.settings", "glossary"} <= ids
    assert data["pages"]["run"] == "page.run" and data["pages"]["cameras"] == "page.cameras"
    assert {t["id"] for t in data["tours"]} >= {"run", "add-camera", "new-part", "studio-first", "inspect-ptz"}
    code = next(t for t in data["topics"] if t["id"] == "tool.code.read")
    assert any(e["name"] == "formats" and e["tip"] for e in code["entries"]) and "<h3" in code["html"]
    etag = r.headers["etag"]
    again = c.get("/api/help/index", headers={"If-None-Match": etag})
    assert again.status_code == 304 and again.headers["etag"] == etag


def test_topic_and_tours_api(app):
    c = client_as(app, "operator")
    t = c.get("/api/help/topics/tool.presence.area").json()
    assert t["title"] == "Area (presence)" and t["text"] and t["html"]
    assert c.get("/api/help/topics/nope.nothing").status_code == 404
    tours = {t["id"]: t for t in c.get("/api/help/tours").json()["tours"]}
    assert len(tours) == len(load_help().tours)
    assert tours["run"]["available"] and tours["inspect-ptz"]["available"]
    # pages of lanes not merged on this branch: listed, but not offered
    assert tours["reports"]["available"] == any(getattr(r, "path", "") == "/reports" for r in c.app.routes)
    assert tours["auto-program"]["available"] == (STATIC / "js" / "auto-program.js").is_file()


def test_studio_and_cameras_hooks_stay_small():
    tools = (STATIC / "studio" / "tools.js").read_text(encoding="utf-8")
    assert 'import { withHelp } from "/static/js/help.js"' in tools
    assert 'withHelp(paramField(t, p, dis), "tool." + t.type, p.name)' in tools
    live = (STATIC / "js" / "page-cameras-live.js").read_text(encoding="utf-8")
    assert 'import { withHelp } from "/static/js/help.js"' in live
    assert 'withHelp(controlRow(n, ctl[n]), "camera.settings", n)' in live
    hook_lines = lambda text: [ln for ln in text.splitlines() if re.search(r"withHelp|help\.js", ln)]  # noqa: E731
    assert len(hook_lines(tools)) == 2 and len(hook_lines(live)) == 2          # one import + one call each


def test_help_js_contract():
    js = (STATIC / "js" / "help.js").read_text(encoding="utf-8")
    for name in ("export function helpIcon", "export function withHelp", "export async function openHelp",
                 "export function searchHelp", '"F1"', "clcv_tourcheck", "clcv_tour", "clcv_snapshot", "offer_for"):
        assert name in js, name
    tour = (STATIC / "js" / "tour.js").read_text(encoding="utf-8")
    for name in ("export function startTour", "export async function tourCheck", "export function helpState",
                 "Skip tour", "Back", "Next", "localStorage"):
        assert name in tour, name
    css = (STATIC / "css" / "help.css").read_text(encoding="utf-8")
    assert '.hq::before { content: "?"; }' in css            # the label text itself never changes
