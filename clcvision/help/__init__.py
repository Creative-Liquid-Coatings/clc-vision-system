"""Built-in help (lane HELP, 2026-11-25): one place for every explanation the station shows.

Content lives in clcvision/help/content/ as small Markdown files (one topic each) plus tours.json:

    ---
    id: tool.presence.area           unique topic id (tool.<type>, page.<key>, camera.settings, feature.<x>, glossary)
    title: Area (presence)
    kind: tool                        page | tool | camera | feature | glossary
    tip: One sentence shown in tooltips and search results.
    keywords: presence, missing       extra search words (optional)
    page: run                         page key (body data-page) whose F1 opens this topic (optional)
    match: ^/programs/[0-9]+/studio   path regex that wins over the page key (optional)
    path: /run                        where the page or feature lives (optional)
    ---
    Intro paragraph.

    ## Parameters
    ### mode
    tip: Which pixels count.          every '### name' that starts with a 'tip:' line is an entry: a parameter,
    More text...                      a camera setting or a glossary term; its tip is the "?" tooltip

Topic kinds and the entry names they must cover are checked by tests/test_help_*.py against the tool registry, the
camera drivers, the menu and the tours, so a new tool, setting or page cannot ship without help.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .markdown import render_markdown, slug, strip_markdown

CONTENT_DIR = Path(__file__).resolve().parent / "content"
KINDS = ("page", "tool", "camera", "feature", "glossary")
ENTRY_SECTIONS = ("parameters", "settings", "terms", "controls", "options", "fields", "steps", "buttons", "values")
TIP_MAX = 240


class HelpContentError(ValueError):
    """A content file cannot be read (bad front matter, duplicate id ...)."""


@dataclass
class Entry:
    name: str
    tip: str
    body: str          # Markdown after the tip line
    section: str       # the '##' heading it sits under
    anchor: str

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "tip": self.tip, "section": self.section, "anchor": self.anchor,
                "has_body": bool(self.body.strip())}


@dataclass
class Topic:
    id: str
    title: str
    kind: str
    tip: str
    source: str
    keywords: list[str] = field(default_factory=list)
    page: str | None = None
    match: str | None = None
    path: str | None = None
    order: int = 100
    sections: list[str] = field(default_factory=list)
    entries: dict[str, Entry] = field(default_factory=dict)
    markdown: str = ""
    html: str = ""
    text: str = ""

    def to_dict(self, *, html: bool = True, text: bool = True) -> dict[str, Any]:
        out = {"id": self.id, "title": self.title, "kind": self.kind, "tip": self.tip, "keywords": self.keywords,
               "page": self.page, "match": self.match, "path": self.path, "order": self.order,
               "sections": self.sections, "entries": [e.to_dict() for e in self.entries.values()]}
        if text:
            out["text"] = self.text
        if html:
            out["html"] = self.html
        return out


@dataclass
class HelpBundle:
    topics: dict[str, Topic]
    tours: list[dict[str, Any]]
    anchors: list[dict[str, Any]]
    etag: str

    def topic(self, topic_id: str) -> Topic | None:
        return self.topics.get(topic_id)

    def page_topics(self) -> dict[str, str]:
        """page key -> topic id (the F1 topic of each page)."""
        return {t.page: t.id for t in self.topics.values() if t.page}

    def to_index(self) -> dict[str, Any]:
        topics = sorted(self.topics.values(), key=lambda t: (KINDS.index(t.kind) if t.kind in KINDS else 9, t.order, t.title))
        return {"version": self.etag, "kinds": list(KINDS), "topics": [t.to_dict(text=False) for t in topics],   # the client derives search text from html
                "pages": self.page_topics(), "tours": self.tours, "anchors": self.anchors}


# ------------------------------------------------------------------------------------------------ parsing
_FRONT = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n?", re.S)


def parse_topic(text: str, source: str = "") -> Topic:
    m = _FRONT.match(text)
    if not m:
        raise HelpContentError(f"{source}: the file must start with a '---' front matter block")
    meta: dict[str, str] = {}
    for line in m.group(1).splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, sep, value = line.partition(":")
        if not sep:
            raise HelpContentError(f"{source}: front matter line without ':': {line!r}")
        meta[key.strip().lower()] = value.strip()
    for need in ("id", "title", "kind", "tip"):
        if not meta.get(need):
            raise HelpContentError(f"{source}: front matter needs '{need}'")
    if meta["kind"] not in KINDS:
        raise HelpContentError(f"{source}: kind must be one of {KINDS}, got {meta['kind']!r}")
    body = text[m.end():].replace("\r\n", "\n")
    topic = Topic(id=meta["id"], title=meta["title"], kind=meta["kind"], tip=meta["tip"], source=source,
                  keywords=[k.strip() for k in meta.get("keywords", "").split(",") if k.strip()],
                  page=meta.get("page") or None, match=meta.get("match") or None, path=meta.get("path") or None,
                  order=int(meta.get("order", "100") or 100), markdown=body)
    _entries(topic)
    topic.html = render_markdown(body, entry_names=set(topic.entries))
    topic.text = " ".join([topic.title, topic.tip, " ".join(topic.keywords), strip_markdown(body)])
    return topic


def _entries(topic: Topic) -> None:
    section = ""
    current: Entry | None = None
    lines: list[str] = []

    def close() -> None:
        nonlocal current, lines
        if current is not None:
            current.body = "\n".join(lines).strip()
            if current.name in topic.entries:
                raise HelpContentError(f"{topic.source}: entry '{current.name}' is listed twice")
            topic.entries[current.name] = current
        current, lines = None, []

    pending: str | None = None
    for raw in topic.markdown.split("\n"):
        line = raw.rstrip()
        if line.startswith("## "):
            close()
            pending = None
            section = line[3:].strip()
            topic.sections.append(section)
            continue
        if line.startswith("### "):
            close()
            pending = line[4:].strip()
            continue
        if pending is not None:
            if not line.strip():
                continue
            if line.lower().startswith("tip:"):
                current = Entry(name=pending, tip=line[4:].strip(), body="", section=section, anchor="e-" + slug(pending))
                pending = None
                continue
            pending = None          # a plain sub-heading without a tip: not an entry
        if current is not None:
            lines.append(line)
    close()


def _load_dir(content_dir: Path) -> HelpBundle:
    topics: dict[str, Topic] = {}
    digest = hashlib.sha1()
    for path in sorted(content_dir.rglob("*.md")):
        raw = path.read_bytes()
        digest.update(path.relative_to(content_dir).as_posix().encode() + b"\0" + raw)
        topic = parse_topic(raw.decode("utf-8"), source=path.relative_to(content_dir).as_posix())
        if topic.id in topics:
            raise HelpContentError(f"topic id {topic.id!r} is used by {topics[topic.id].source} and {topic.source}")
        topics[topic.id] = topic
    tours: list[dict[str, Any]] = []
    anchors: list[dict[str, Any]] = []
    for name, target in (("tours.json", tours), ("anchors.json", anchors)):
        path = content_dir / name
        if path.is_file():
            raw = path.read_bytes()
            digest.update(name.encode() + b"\0" + raw)
            data = json.loads(raw.decode("utf-8"))
            target.extend(data.get(name.removesuffix(".json"), []))
    return HelpBundle(topics=topics, tours=tours, anchors=anchors, etag=digest.hexdigest()[:16])


_cache: dict[str, Any] = {}
_lock = threading.Lock()


def _signature(content_dir: Path) -> tuple:
    return tuple((p.as_posix(), p.stat().st_mtime_ns, p.stat().st_size)
                 for p in sorted(content_dir.rglob("*")) if p.is_file())


def load_help(content_dir: Path | None = None) -> HelpBundle:
    """The help content (cached; re-read when a file changes, so content edits need no restart)."""
    folder = Path(content_dir) if content_dir else CONTENT_DIR
    sig = _signature(folder)
    key = folder.as_posix()
    with _lock:
        hit = _cache.get(key)
        if hit and hit[0] == sig:
            return hit[1]
        bundle = _load_dir(folder)
        _cache[key] = (sig, bundle)
        return bundle


# ------------------------------------------------------------------------------------------------ checks
_HELP_LINK = re.compile(r"\]\(help:([A-Za-z0-9_.\-]+)(?:#[^)]*)?\)")


def problems(bundle: HelpBundle) -> list[str]:
    """Content mistakes a test should fail on: long tips, dangling help: links, tours that point nowhere."""
    out: list[str] = []
    for t in bundle.topics.values():
        if len(t.tip) > TIP_MAX:
            out.append(f"{t.id}: tip longer than {TIP_MAX} characters")
        for e in t.entries.values():
            if not e.tip:
                out.append(f"{t.id}: entry '{e.name}' has an empty tip")
            elif len(e.tip) > TIP_MAX:
                out.append(f"{t.id}: entry '{e.name}' tip longer than {TIP_MAX} characters")
        for target in _HELP_LINK.findall(t.markdown):
            if target not in bundle.topics:
                out.append(f"{t.id}: link to unknown topic help:{target}")
    ids: set[str] = set()
    for tour in bundle.tours:
        tid = tour.get("id")
        if not tid or tid in ids:
            out.append(f"tour id missing or duplicated: {tid!r}")
        ids.add(tid)
        for need in ("title", "role", "path", "page", "steps"):
            if not tour.get(need):
                out.append(f"tour {tid}: needs '{need}'")
        if tour.get("topic") and tour["topic"] not in bundle.topics:
            out.append(f"tour {tid}: unknown topic {tour['topic']}")
        for i, step in enumerate(tour.get("steps") or [], start=1):
            if not step.get("selector") or not step.get("title") or not step.get("text"):
                out.append(f"tour {tid} step {i}: needs selector, title and text")
            if len(step.get("text", "")) > 320:
                out.append(f"tour {tid} step {i}: text longer than 320 characters (keep tour steps short)")
            if step.get("topic") and step["topic"] not in bundle.topics:
                out.append(f"tour {tid} step {i}: unknown topic {step['topic']}")
    for a in bundle.anchors:
        if a.get("topic", "").split("#")[0] not in bundle.topics:
            out.append(f"anchor {a.get('selector')}: unknown topic {a.get('topic')}")
    return out


__all__ = ["CONTENT_DIR", "Entry", "HelpBundle", "HelpContentError", "Topic", "load_help", "parse_topic", "problems"]
