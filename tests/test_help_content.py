"""Built-in help completeness (lane HELP, 2026-11-25).

A new tool, tool parameter, camera setting, menu page or tour cannot ship without help: these tests enumerate the
tool registry, the camera drivers' setting lists, the menu in shell.html and the help content, and fail on any gap.
Add the missing text to clcvision/help/content/ (see clcvision/help/__init__.py for the file format).
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from clcvision.help import HelpContentError, load_help, parse_topic, problems
from clcvision.help.markdown import render_markdown
from clcvision.tools import base as tool_base
from clcvision.tools import registered_types

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "clcvision" / "web"


@pytest.fixture(scope="module")
def bundle():
    return load_help()


def test_content_has_no_problems(bundle):
    assert problems(bundle) == []


def test_every_registered_tool_type_has_a_topic_with_every_parameter(bundle):
    # Only the station's own tools: other tests register throw-away fakes (e.g. 'Scripted') in the same global registry.
    types = [t for t in registered_types()
             if getattr(tool_base._REGISTRY[t], "__module__", "").startswith("clcvision.")]
    assert len(types) >= 20, "tool registry looks empty"
    missing: list[str] = []
    for t in types:
        factory = tool_base._REGISTRY[t]
        if not hasattr(factory, "describe"):
            missing.append(f"tool.{t}: {factory!r} has no describe() - the help test cannot see its parameters")
            continue
        spec = factory.describe()
        topic = bundle.topic(f"tool.{t}")
        if topic is None:
            missing.append(f"tool.{t}: no help topic (add clcvision/help/content/tools/{t}.md)")
            continue
        documented = {name for name, e in topic.entries.items() if e.section.lower() == "parameters"}
        params = {p["name"] for p in spec["params"]}
        for name in sorted(params - documented):
            missing.append(f"tool.{t}: parameter '{name}' has no '### {name}' + 'tip:' entry under '## Parameters'")
        for name in sorted(documented - params):
            missing.append(f"tool.{t}: help describes '{name}', which is not a parameter of the tool any more")
        for section in ("When to use it", "Common problems"):
            if section not in topic.sections:
                missing.append(f"tool.{t}: needs a '## {section}' section")
        if topic.kind != "tool":
            missing.append(f"tool.{t}: kind must be 'tool'")
    assert not missing, "\n".join(missing)


def _camera_setting_names() -> set[str]:
    """Every setting name a camera driver can show on the Cameras page (live view)."""
    from clcvision.acquisition import dshow, genicam_profile, uvc
    names: set[str] = set(genicam_profile.CONTROL_FEATURES)
    names |= set(getattr(genicam_profile, "_AUTO_OF", {}).values())
    names |= set(uvc.PROPS)
    for attr in ("VIDEO_PROC_AMP", "CAMERA_CONTROL", "AUTO_FEATURE"):
        table = getattr(dshow, attr, {})
        names |= set(table.values() if isinstance(table, dict) else table)
    js = (WEB / "static" / "js" / "page-cameras-live.js").read_text(encoding="utf-8")
    m = re.search(r"const LABEL\s*=\s*\{(.*?)\};", js, re.S)
    if m:
        names |= set(re.findall(r"(\w+)\s*:", m.group(1)))
    names.add("VideoMode")
    return {n for n in names if isinstance(n, str) and n}


def test_every_camera_setting_has_help(bundle):
    names = _camera_setting_names()
    assert {"ExposureTime", "Gain", "PixelFormat", "GevSCPSPacketSize", "TriggerMode", "Focus"} <= names
    topic = bundle.topic("camera.settings")
    assert topic is not None
    missing = sorted(n for n in names if n not in topic.entries)
    assert not missing, f"camera settings without help in content/camera/settings.md: {missing}"


def _menu_pages() -> list[str]:
    shell = (WEB / "templates" / "shell.html").read_text(encoding="utf-8")
    nav = shell[shell.index('<nav class="nav"'):]
    nav = nav[: nav.index("</nav>")]
    return re.findall(r'\("(\w+)", "/[^"]*", "', nav)


def test_every_menu_page_has_a_topic(bundle):
    pages = _menu_pages()
    assert len(pages) >= 12 and "run" in pages and "cameras" in pages
    have = bundle.page_topics()
    missing = [p for p in pages if p not in have]
    assert not missing, f"menu pages without a help topic ('page: <key>' in content/pages/*.md): {missing}"


def test_pages_coming_from_other_lanes_and_virtual_pages_have_topics(bundle):
    have = bundle.page_topics()
    for key in ("reports", "studio", "result", "why", "help"):
        assert key in have, key
    for tid in ("feature.auto-program", "feature.ptz-panel", "feature.device-picker", "feature.station-default",
                "feature.statistics", "feature.ng-hold", "feature.surface-teach", "feature.roles", "feature.modes",
                "feature.judgement", "feature.program-settings", "feature.live-view", "glossary"):
        assert bundle.topic(tid) is not None, tid


def test_every_rendered_page_key_has_a_topic(bundle):
    """Every page="..." a route renders (not only the menu) opens a real topic on F1."""
    keys: set[str] = set()
    for py in (WEB / "routes").glob("*.py"):
        keys |= set(re.findall(r'page="(\w+)"', py.read_text(encoding="utf-8")))
    have = bundle.page_topics()
    # Studio, the result record and the why page reuse a menu page key; help.js picks their topic by path ('match').
    missing = sorted(k for k in keys if k not in have)
    assert not missing, f"page keys without a help topic: {missing}"


def test_glossary_covers_the_words_casey_asked_for(bundle):
    g = bundle.topic("glossary")
    for term in ("OK / NG", "Fixture", "Region (ROI / window)", "px/mm", "Trigger", "Test mode", "Production mode",
                 "Challenge part", "PTZ", "GigE Vision", "Cp / Cpk"):
        assert term in g.entries, term
    assert g.entries["Cp / Cpk"].anchor == "e-cp-cpk"


def test_tips_are_short_sentences(bundle):
    for t in bundle.topics.values():
        assert t.tip.strip().endswith((".", ")", "?")), f"{t.id}: tip should be a sentence"
        for e in t.entries.values():
            assert len(e.tip) >= 12, f"{t.id} / {e.name}: tip too short"


def test_parse_topic_rejects_bad_files():
    with pytest.raises(HelpContentError):
        parse_topic("no front matter", "x.md")
    with pytest.raises(HelpContentError):
        parse_topic("---\nid: a\ntitle: A\nkind: nonsense\ntip: t.\n---\nbody", "x.md")
    with pytest.raises(HelpContentError):
        parse_topic("---\nid: a\ntitle: A\nkind: tool\ntip: t.\n---\n## Parameters\n### x\ntip: one\n### x\ntip: two\n", "x.md")


def test_parse_topic_entries_and_html():
    t = parse_topic("---\nid: tool.demo\ntitle: Demo\nkind: tool\ntip: Demo tool.\nkeywords: a, b\n---\nIntro **bold**.\n\n"
                    "## Parameters\n### threshold\ntip: The split.\n- Typical: 128.\n\n### Plain heading\nNo tip here.\n", "demo.md")
    assert list(t.entries) == ["threshold"]
    e = t.entries["threshold"]
    assert e.tip == "The split." and "Typical" in e.body and e.anchor == "e-threshold"
    assert '<h3 class="hp-entry" id="e-threshold"' in t.html and '<p class="hp-tip">The split.</p>' in t.html
    assert "<strong>bold</strong>" in t.html and t.keywords == ["a", "b"]


def test_markdown_is_escaped_and_links_are_limited():
    html = render_markdown("<script>alert(1)</script> [x](javascript:alert(1)) [y](https://example.com) "
                           "[run](/run) [t](help:tool.code.read#e-formats) [[F1]] `a<b`")
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert "javascript:" not in html.replace("javascript:alert(1)", "") or 'href="javascript' not in html
    assert 'href="javascript' not in html and 'href="https' not in html
    assert '<a href="/run">run</a>' in html
    assert 'data-help-topic="tool.code.read"' in html and 'data-help-anchor="e-formats"' in html
    assert "<kbd>F1</kbd>" in html and "<code>a&lt;b</code>" in html


def test_markdown_lists_and_tables():
    html = render_markdown("- one\n- two\n\n1. first\n2. second\n\n| a | b |\n|---|---|\n| 1 | 2 |\n")
    assert "<ul><li>one</li><li>two</li></ul>" in html
    assert "<ol><li>first</li><li>second</li></ol>" in html
    assert "<th>a</th>" in html and "<td>2</td>" in html


def test_bundle_reloads_when_a_file_changes(tmp_path):
    (tmp_path / "a.md").write_text("---\nid: page.a\ntitle: A\nkind: page\ntip: A page.\npage: a\n---\nx\n", encoding="utf-8")
    b1 = load_help(tmp_path)
    assert b1.page_topics() == {"a": "page.a"}
    (tmp_path / "b.md").write_text("---\nid: page.b\ntitle: B\nkind: page\ntip: B page.\npage: b\n---\ny\n", encoding="utf-8")
    b2 = load_help(tmp_path)
    assert b2.etag != b1.etag and set(b2.page_topics()) == {"a", "b"}


def test_duplicate_topic_ids_are_refused(tmp_path):
    for name in ("a.md", "b.md"):
        (tmp_path / name).write_text("---\nid: page.a\ntitle: A\nkind: page\ntip: A.\n---\nx\n", encoding="utf-8")
    with pytest.raises(HelpContentError):
        load_help(tmp_path)
