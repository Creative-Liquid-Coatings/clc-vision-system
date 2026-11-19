"""Expression evaluator: allow-list, Nil propagation, never eval."""
import pytest

from clcvision.engine.expressions import (ExpressionError, check_expression, compile_expression, evaluate)

VALUES = {("a", "x"): 2.0, ("a", "y"): 4.0, ("b", "z"): None, ("a", "status"): 1, ("c", "name"): "red"}


def ev(text):
    return evaluate(compile_expression(text), lambda tool, name: VALUES.get((tool, name)))


@pytest.mark.parametrize("text,expected", [
    ("a.x + a.y * 2", 10.0), ("(a.x + a.y) / 2", 3.0), ("-a.x", -2.0), ("abs(-a.y)", 4.0),
    ("min(a.x, a.y, 3)", 2.0), ("max(a.x, a.y)", 4.0), ("round(a.y / 3, 2)", 1.33), ("round(2.6)", 3),
    ("a.x < a.y <= 4", True), ("a.x == 2 and not a.y > 5", True), ("a.x > 3 or a.y == 4", True),
    ("a.status == 1", True), ("1 / 0", None), ("a.x / (a.y - 4)", None),
])
def test_evaluates(text, expected):
    assert ev(text) == expected


@pytest.mark.parametrize("text", ["b.z + 1", "a.x + b.z", "max(a.x, b.z)", "b.z > 1", "a.x > 1 and b.z",
                                  "b.z or 1", "not b.z", "missing.v * 0", "c.name + 1", "a.x < b.z < 3"])
def test_nil_propagates(text):
    assert ev(text) is None


@pytest.mark.parametrize("text", [
    "__import__('os')", "a.x.y", "x", "a.x ** 2", "a.x // 2", "a.x % 2", "'s'", "[1]", "a.x if 1 else 2",
    "lambda: 1", "abs(x=1)", "pow(2, 2)", "a.x()", "True", "a.x @ a.y", "{1: 2}", "a.x in (1, 2)", "",
    "abs(*a)", "round(1, 2, 3)", "a[0]", "(yield)",
])
def test_rejects_everything_outside_the_allow_list(text):
    with pytest.raises(ExpressionError):
        compile_expression(text)


def test_check_expression_reports_unknown_tools():
    assert check_expression("a.x + b.y", {"a", "b"}) == []
    assert check_expression("a.x + q.y", {"a"}) == ["unknown tool 'q'"]
    assert check_expression("a.x +", {"a"})[0].startswith("syntax error")
    assert compile_expression("a.x + b.y").references == (("a", "x"), ("b", "y"))
