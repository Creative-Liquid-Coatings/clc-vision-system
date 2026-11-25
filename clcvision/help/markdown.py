"""A small, safe Markdown subset for the help texts (no third-party package; everything is escaped first).

Supported: ## / ### / #### headings, paragraphs, '-' and '1.' lists, pipe tables, **bold**, *italic*, `code`,
[[key]] keyboard keys and links [text](target) where target is a station path ('/run'), an anchor ('#e-mode') or a
help topic ('help:tool.code.read' or 'help:glossary#e-ok-ng'). External links are not rendered as links.
"""
from __future__ import annotations

import html
import re

_SLUG = re.compile(r"[^a-z0-9_]+")
_INLINE_CODE = re.compile(r"`([^`]+)`")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_ITALIC = re.compile(r"(?<![*\w])\*(?!\s)(.+?)(?<!\s)\*(?![*\w])")
_KBD = re.compile(r"\[\[([^\]]{1,24})\]\]")
_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_ORDERED = re.compile(r"^\d+[.)]\s+")


def slug(text: str) -> str:
    return _SLUG.sub("-", text.strip().lower()).strip("-") or "x"


def _link(m: re.Match) -> str:
    label, target = m.group(1), html.unescape(m.group(2))
    if target.startswith("help:"):
        topic, _, anchor = target[5:].partition("#")
        href = "/help?topic=" + topic + ("#" + anchor if anchor else "")
        return (f'<a href="{html.escape(href)}" data-help-topic="{html.escape(topic)}"'
                f'{" data-help-anchor=" + chr(34) + html.escape(anchor) + chr(34) if anchor else ""}>{label}</a>')
    if target.startswith("/") and not target.startswith("//") or target.startswith("#"):
        return f'<a href="{html.escape(target)}">{label}</a>'
    return label        # external or unknown: plain text (the station may have no internet)


def inline(text: str) -> str:
    """Escape, then apply the inline marks. Code spans are protected from the other marks."""
    out = html.escape(text, quote=True)
    codes: list[str] = []

    def keep(m: re.Match) -> str:
        codes.append(f"<code>{m.group(1)}</code>")
        return f"\x00{len(codes) - 1}\x00"

    out = _INLINE_CODE.sub(keep, out)
    out = _KBD.sub(lambda m: f"<kbd>{m.group(1)}</kbd>", out)
    out = _LINK.sub(_link, out)
    out = _BOLD.sub(r"<strong>\1</strong>", out)
    out = _ITALIC.sub(r"<em>\1</em>", out)
    return re.sub(r"\x00(\d+)\x00", lambda m: codes[int(m.group(1))], out)


def _table(rows: list[str]) -> str:
    cells = [[c.strip() for c in r.strip().strip("|").split("|")] for r in rows]
    if len(cells) >= 2 and all(re.fullmatch(r":?-{2,}:?", c) for c in cells[1]):
        head, body = cells[0], cells[2:]
    else:
        head, body = None, cells
    parts = ['<table class="hp-table">']
    if head:
        parts.append("<thead><tr>" + "".join(f"<th>{inline(c)}</th>" for c in head) + "</tr></thead>")
    parts.append("<tbody>" + "".join("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in r) + "</tr>" for r in body)
                 + "</tbody></table>")
    return "".join(parts)


def render_markdown(text: str, entry_names: set[str] | None = None) -> str:
    entry_names = entry_names or set()
    lines = text.replace("\r\n", "\n").split("\n")
    out: list[str] = []
    para: list[str] = []
    items: list[str] = []
    list_tag = ""
    table: list[str] = []
    expect_tip = False

    def flush() -> None:
        nonlocal para, items, list_tag, table
        if para:
            out.append("<p>" + inline(" ".join(para)) + "</p>")
            para = []
        if items:
            out.append(f"<{list_tag}>" + "".join(f"<li>{inline(i)}</li>" for i in items) + f"</{list_tag}>")
            items, list_tag = [], ""
        if table:
            out.append(_table(table))
            table = []

    for raw in lines:
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped:
            flush()
            continue
        if expect_tip and stripped.lower().startswith("tip:"):
            flush()
            out.append('<p class="hp-tip">' + inline(stripped[4:].strip()) + "</p>")
            expect_tip = False
            continue
        expect_tip = False
        if line.startswith("#### "):
            flush()
            out.append(f"<h4>{inline(line[5:].strip())}</h4>")
        elif line.startswith("### "):
            flush()
            name = line[4:].strip()
            if name in entry_names:
                out.append(f'<h3 class="hp-entry" id="e-{slug(name)}" data-entry="{html.escape(name)}">{inline(name)}</h3>')
                expect_tip = True
            else:
                out.append(f'<h3 id="s-{slug(name)}">{inline(name)}</h3>')
        elif line.startswith("## "):
            flush()
            out.append(f'<h2 id="s-{slug(line[3:])}">{inline(line[3:].strip())}</h2>')
        elif stripped.startswith("|"):
            if para or items:
                flush()
            table.append(stripped)
        elif stripped.startswith(("- ", "* ")):
            if para or table or list_tag == "ol":
                flush()
            list_tag = "ul"
            items.append(stripped[2:].strip())
        elif _ORDERED.match(stripped):
            if para or table or list_tag == "ul":
                flush()
            list_tag = "ol"
            items.append(_ORDERED.sub("", stripped, count=1))
        elif items and line.startswith(("  ", "\t")):
            items[-1] += " " + stripped          # continuation of a list item
        else:
            if items or table:
                flush()
            para.append(stripped)
    flush()
    return "\n".join(out)


def strip_markdown(text: str) -> str:
    """Plain words for the search index."""
    t = re.sub(r"^#{2,4}\s+", "", text, flags=re.M)
    t = re.sub(r"^tip:\s*", "", t, flags=re.M | re.I)
    t = _LINK.sub(r"\1", t)
    t = _KBD.sub(r"\1", t)
    t = t.replace("**", "").replace("`", "").replace("|", " ")
    t = re.sub(r"(?m)^\s*[-*]\s+", "", t)
    return re.sub(r"\s+", " ", t).strip()
