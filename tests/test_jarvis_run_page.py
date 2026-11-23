"""Run page after Casey's 2026-11-22 demo: the trigger on top, a live 'Inspecting...' state, fresh scripts (Jarvis)."""
from pathlib import Path

from fastapi.testclient import TestClient

from clcvision.web.app import create_app
from clcvision.web.fakes import build_fake_context

WEB = Path(__file__).resolve().parents[1] / "clcvision" / "web"


def test_the_trigger_and_the_last_verdict_are_at_the_top_of_the_run_page() -> None:
    js = (WEB / "static" / "js" / "page-run.js").read_text(encoding="utf-8")
    assert "mount(root, runBar(st, r, busy)," in js          # the first thing on the page
    assert "controlsCard" not in js                            # the old card at the bottom is gone
    assert 'trig.id = "btn-trigger";' in js                    # F5 still finds the trigger
    assert 'root.classList.toggle("is-busy", busy);' in js and "Inspecting the part... " in js
    assert "if (running || (status && status.busy)) { e.preventDefault(); return; }" in js
    css = (WEB / "static" / "css" / "shell.css").read_text(encoding="utf-8")
    bar = css[css.index(".run-bar {"):][:220]
    assert "position: sticky" in bar and "top: var(--top-h)" in bar


def test_the_run_page_renders_and_scripts_are_always_revalidated(tmp_path: Path) -> None:
    client = TestClient(create_app(build_fake_context(data_dir=tmp_path), version="test"))
    page = client.get("/run")
    assert page.status_code == 200
    assert "/static/js/page-run.js" in page.text and 'class="page-head"' not in page.text
    script = client.get("/static/js/page-run.js")
    assert script.status_code == 200 and script.headers["cache-control"] == "no-cache"
