"""QA2 (2026-11-25): Studio palette / teach UI fixes - the defect tools have their own icons, and the teach dialog
without OK pictures offers a way to the Images list instead of a dead end."""
from __future__ import annotations

import re
from pathlib import Path

STUDIO = Path(__file__).resolve().parents[1] / "clcvision" / "web" / "static" / "studio"


def test_each_surface_tool_has_its_own_icon():
    src = (STUDIO / "icons.js").read_text(encoding="utf-8")
    shapes = dict(re.findall(r'^  (\w+): (\[\[.*\]\]),$', src, flags=re.M))
    keys = {t: re.search(r'if \(t === "' + re.escape(t) + r'"\) return "(\w+)"', src) for t in
            ("surface.scratch", "surface.spots", "surface.variation", "inspect.silhouette")}
    assert all(keys.values()), keys
    names = {t: m.group(1) for t, m in keys.items()}
    assert len(set(names.values())) == 4 and "defect" not in names.values()
    for name in names.values():
        assert name in shapes, name
    assert len({shapes[n] for n in names.values()} | {shapes["defect"]}) == 5   # five different pictures


def test_teach_without_ok_pictures_leads_to_the_images_list():
    src = (STUDIO / "dialogs.js").read_text(encoding="utf-8")
    i = src.index("if (!okIds.length) {")
    block = src[i:i + 900]
    assert "Open the Images list" in block and 'data-tab="library"' in block


def test_report_view_shows_whole_numbers_without_decimals():
    src = (STUDIO / "dialogs.js").read_text(encoding="utf-8")
    i = src.index("function scalar(v)")
    assert "Number.isInteger(v) ? String(v)" in src[i:i + 400]
