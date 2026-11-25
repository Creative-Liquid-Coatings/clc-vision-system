"""No other vendor's name in anything the station can show (Casey 2026-11-25: "make it look like Keyence but have it be
ours"). Static files and templates are checked in tests/test_keyence_qa.py; this test checks every string the Python
code can put in front of a user (messages, warnings, reasons, labels) - docstrings and comments are not shown."""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "clcvision"
NAMES = ("keyence",)


def _docstring_nodes(tree: ast.AST) -> set[int]:
    out: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                out.add(id(first.value))
    return out


def test_no_vendor_name_in_any_string_the_code_can_show():
    hits = []
    for path in sorted(ROOT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docs = _docstring_nodes(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
                low = node.value.lower()
                if any(n in low for n in NAMES):
                    hits.append(f"{path.relative_to(ROOT.parent)}:{node.lineno}: {node.value[:80]!r}")
    assert not hits, "vendor name in user-visible strings:\n" + "\n".join(hits)


def test_help_content_has_no_vendor_name():
    hits = [str(p.relative_to(ROOT.parent)) for p in (ROOT / "help").rglob("*")
            if p.is_file() and p.suffix in (".md", ".json") and "keyence" in p.read_text(encoding="utf-8").lower()]
    assert not hits, hits
