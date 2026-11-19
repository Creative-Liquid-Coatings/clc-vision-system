"""Nil-propagating expression evaluator for program calculations (lane 08 s2.1.4).

Why not eval: expressions come from program files that quality approves; they must never execute code.
The text is parsed with 'ast' once and checked against an allow-list:

* numbers (int / float literals; no strings, no booleans);
* + - * / and unary - / +;  comparisons < <= > >= == != (chained allowed);  and / or / not;
* calls abs(x), min(a, ...), max(a, ...), round(x[, n]);
* references 'tool_id.value_name' and 'tool_id.status' (tool ids must be identifiers).

Nil (None) propagates like Aurora's conditional mode: any Nil operand makes the result Nil, including in
and / or (no short-circuit around a missing value) - an unknown value can never turn into OK by accident.
Division by zero, non-finite results and text values are Nil. 'status' is the ToolStatus code (1 = OK);
other values are Nil unless the tool's values are valid (OK, NG or REPORT_ONLY).
"""
from __future__ import annotations

import ast
import math
import operator
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Callable

from ..model.results import ToolResult
from ..model.status import value_is_valid

MAX_LENGTH = 2000


class ExpressionError(ValueError):
    """The expression text is not allowed (syntax or a construct outside the allow-list)."""


def _div(a: float, b: float) -> float | None:
    return None if b == 0 else a / b


_BINOPS: dict[type, Callable[[Any, Any], Any]] = {ast.Add: operator.add, ast.Sub: operator.sub,
                                                   ast.Mult: operator.mul, ast.Div: _div}
_CMPOPS: dict[type, Callable[[Any, Any], bool]] = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt,
                                                    ast.GtE: operator.ge, ast.Eq: operator.eq, ast.NotEq: operator.ne}
_ARITY = {"abs": (1, 1), "round": (1, 2), "min": (1, 64), "max": (1, 64)}


@dataclass(frozen=True)
class Expression:
    text: str
    tree: ast.Expression
    references: tuple[tuple[str, str], ...]     # (tool_id, value name or "status")


@lru_cache(maxsize=1024)
def compile_expression(text: str) -> Expression:
    """Parse and validate once (cached); raises ExpressionError."""
    if not isinstance(text, str) or not text.strip():
        raise ExpressionError("empty expression")
    if len(text) > MAX_LENGTH:
        raise ExpressionError(f"expression longer than {MAX_LENGTH} characters")
    try:
        tree = ast.parse(text.strip(), mode="eval")
    except SyntaxError as exc:
        raise ExpressionError(f"syntax error: {exc.msg}") from exc
    refs: list[tuple[str, str]] = []
    _check(tree.body, refs)
    return Expression(text, tree, tuple(refs))


def _check(node: ast.AST, refs: list[tuple[str, str]]) -> None:
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise ExpressionError(f"only numeric constants are allowed, got {node.value!r}")
    elif isinstance(node, ast.Attribute):
        if not isinstance(node.value, ast.Name):
            raise ExpressionError("references must look like tool_id.value_name")
        refs.append((node.value.id, node.attr))
    elif isinstance(node, ast.BinOp):
        if type(node.op) not in _BINOPS:
            raise ExpressionError(f"operator {type(node.op).__name__} is not allowed")
        _check(node.left, refs)
        _check(node.right, refs)
    elif isinstance(node, ast.UnaryOp):
        if not isinstance(node.op, (ast.USub, ast.UAdd, ast.Not)):
            raise ExpressionError(f"operator {type(node.op).__name__} is not allowed")
        _check(node.operand, refs)
    elif isinstance(node, ast.BoolOp):
        for value in node.values:
            _check(value, refs)
    elif isinstance(node, ast.Compare):
        if any(type(op) not in _CMPOPS for op in node.ops):
            raise ExpressionError("only < <= > >= == != comparisons are allowed")
        _check(node.left, refs)
        for comp in node.comparators:
            _check(comp, refs)
    elif isinstance(node, ast.Call):
        name = node.func.id if isinstance(node.func, ast.Name) else None
        if name not in _ARITY or node.keywords:
            raise ExpressionError("only abs(), min(), max() and round() can be called")
        lo, hi = _ARITY[name]
        if not lo <= len(node.args) <= hi:
            raise ExpressionError(f"{name}() takes {lo}..{hi} arguments")
        for arg in node.args:
            if isinstance(arg, ast.Starred):
                raise ExpressionError("argument unpacking is not allowed")
            _check(arg, refs)
    else:
        raise ExpressionError(f"'{type(node).__name__}' is not allowed in expressions")


def _number(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and math.isfinite(value):
        return value
    return None                                   # Nil: missing, text or non-finite


def _eval(node: ast.AST, lookup: Callable[[str, str], Any]) -> Any:
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Attribute):
        return _number(lookup(node.value.id, node.attr))
    if isinstance(node, ast.BinOp):
        a, b = _eval(node.left, lookup), _eval(node.right, lookup)
        return None if a is None or b is None else _number(_BINOPS[type(node.op)](a, b))
    if isinstance(node, ast.UnaryOp):
        v = _eval(node.operand, lookup)
        if v is None:
            return None
        return (not v) if isinstance(node.op, ast.Not) else (-v if isinstance(node.op, ast.USub) else +v)
    if isinstance(node, ast.BoolOp):
        values = [_eval(v, lookup) for v in node.values]
        if any(v is None for v in values):
            return None
        return all(values) if isinstance(node.op, ast.And) else any(values)
    if isinstance(node, ast.Compare):
        operands = [_eval(node.left, lookup)] + [_eval(c, lookup) for c in node.comparators]
        if any(v is None for v in operands):
            return None
        return all(_CMPOPS[type(op)](operands[i], operands[i + 1]) for i, op in enumerate(node.ops))
    if isinstance(node, ast.Call):
        args = [_eval(a, lookup) for a in node.args]
        if any(v is None for v in args):
            return None
        name = node.func.id
        if name == "abs":
            return abs(args[0])
        if name == "round":
            return round(args[0], int(args[1])) if len(args) == 2 else round(args[0])
        return min(args) if name == "min" else max(args)
    raise ExpressionError(f"'{type(node).__name__}' is not allowed")


def evaluate(expression: Expression, lookup: Callable[[str, str], Any]) -> Any:
    """Value of a compiled expression; lookup(tool_id, name) returns the raw value or None (Nil)."""
    return _eval(expression.tree.body, lookup)


def result_lookup(results: dict[str, ToolResult]) -> Callable[[str, str], Any]:
    def lookup(tool_id: str, name: str) -> Any:
        res = results.get(tool_id)
        if res is None:
            return None
        if name == "status":
            return int(res.status)
        return res.values.get(name) if value_is_valid(res.status) else None
    return lookup


def evaluate_all(expressions: dict[str, str], results: dict[str, ToolResult]) -> dict[str, Any]:
    """Every program expression; an invalid one evaluates to Nil (validate on save with check_expression)."""
    lookup = result_lookup(results)
    out: dict[str, Any] = {}
    for name, text in expressions.items():
        try:
            out[name] = evaluate(compile_expression(text), lookup)
        except (ExpressionError, TypeError, ValueError, OverflowError):
            out[name] = None
    return out


def check_expression(text: str, tool_ids: set[str] | None = None) -> list[str]:
    """Problems with an expression for the editor ([] = fine): syntax, allow-list, unknown tool ids."""
    try:
        expr = compile_expression(text)
    except ExpressionError as exc:
        return [str(exc)]
    if tool_ids is None:
        return []
    return [f"unknown tool '{tool}'" for tool, _ in expr.references if tool not in tool_ids]
