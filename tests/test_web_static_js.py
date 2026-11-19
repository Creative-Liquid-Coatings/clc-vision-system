"""Static checks of lane N4a's browser modules (no JS engine in the venv).

Catches the breakages that would blank a plant screen: a named import the target module does not export, a missing
module file, or unbalanced brackets from an editing slip. Strings and comments are skipped when counting brackets.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

JS = Path(__file__).resolve().parents[1] / "clcvision" / "web" / "static" / "js"
MINE = ["shell.js", "ui.js", "overlay.js"] + sorted(p.name for p in JS.glob("page-*.js"))
IMPORT = re.compile(r'import\s*\{([^}]*)\}\s*from\s*"(/static/js/[^"]+)"')
EXPORT_DECL = re.compile(r"export\s+(?:async\s+)?(?:function|const|let|class)\s+([A-Za-z_$][\w$]*)")
EXPORT_LIST = re.compile(r"export\s*\{([^}]*)\}")


def exports_of(path: Path) -> set[str]:
    text = path.read_text(encoding="utf-8")
    names = set(EXPORT_DECL.findall(text))
    for group in EXPORT_LIST.findall(text):
        names.update(part.split(" as ")[-1].strip() for part in group.split(",") if part.strip())
    return names


def code_only(text: str) -> str:
    """Remove comments and string literals (single, double quoted) so brackets inside them are not counted."""
    out, i, n = [], 0, len(text)
    while i < n:
        ch = text[i]
        if text.startswith("//", i):
            i = text.find("\n", i) if text.find("\n", i) != -1 else n
        elif text.startswith("/*", i):
            i = text.find("*/", i + 2) + 2
        elif ch in ("'", '"'):
            j = i + 1
            while j < n and text[j] != ch:
                j += 2 if text[j] == "\\" else 1
            i = j + 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def test_all_page_modules_present() -> None:
    expected = {"run", "programs", "cameras", "results", "result", "challenge", "plc", "diagnostics", "library", "audit"}
    assert {p.stem.removeprefix("page-") for p in JS.glob("page-*.js")} >= expected


@pytest.mark.parametrize("name", MINE)
def test_imports_resolve_to_exports(name: str) -> None:
    text = (JS / name).read_text(encoding="utf-8")
    for names, target in IMPORT.findall(text):
        path = JS / target.removeprefix("/static/js/")
        assert path.is_file(), f"{name} imports missing module {target}"
        exported = exports_of(path)
        wanted = {part.split(" as ")[0].strip() for part in names.split(",") if part.strip()}
        assert wanted <= exported, f"{name}: {sorted(wanted - exported)} not exported by {target}"


@pytest.mark.parametrize("name", MINE)
def test_brackets_balance(name: str) -> None:
    code = code_only((JS / name).read_text(encoding="utf-8"))
    stack: list[str] = []
    pairs = {")": "(", "]": "[", "}": "{"}
    for ch in code:
        if ch in "([{":
            stack.append(ch)
        elif ch in pairs:
            assert stack and stack[-1] == pairs[ch], f"{name}: unbalanced '{ch}'"
            stack.pop()
    assert not stack, f"{name}: unclosed {stack[-3:]}"
