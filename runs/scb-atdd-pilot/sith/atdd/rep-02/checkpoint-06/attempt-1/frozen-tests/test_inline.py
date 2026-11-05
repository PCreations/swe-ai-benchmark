"""Checkpoint 5: `inline` subcommand."""
import json

import pytest

from cp5_helpers import apply_diff, rf, run_code, split_diff  # noqa: F401


def test_inline_simple_value(rf):
    data = rf.ok(rf.inline("main.py", "<|>x = 5\nprint(x)\n"))
    assert data["changed_files"] == {"main.py": "print(5)\n"}
    assert data.get("renames", {}) == {}


def test_inline_from_reference_site(rf):
    data = rf.ok(rf.inline("main.py", "x = 5\nprint(<|>x)\n"))
    assert data["changed_files"] == {"main.py": "print(5)\n"}


def test_inline_multiple_references(rf):
    src = "a = 2\n<|>x = a + 1\nprint(x)\nprint(x * 0)\n"
    data = rf.ok(rf.inline("main.py", src))
    new = data["changed_files"]["main.py"]
    assert "x" not in new
    assert new.startswith("a = 2\n")
    assert run_code(new) == "3\n2\n"


def test_inline_does_not_modify_disk(rf):
    rf.ok(rf.inline("main.py", "<|>x = 5\nprint(x)\n"))
    assert rf.read("main.py") == "x = 5\nprint(x)\n"


def test_inline_adds_parentheses_for_precedence(rf):
    data = rf.ok(rf.inline("main.py", "<|>x = 1 + 2\ny = x * 3\nprint(y)\n"))
    new = data["changed_files"]["main.py"]
    assert new == "y = (1 + 2) * 3\nprint(y)\n"
    assert run_code(new) == "9\n"


@pytest.mark.parametrize(
    "expr,use,expected",
    [
        ("a + b", "c - x", "-4\n"),
        ("a - b", "c - x", "2\n"),
        ("a * b", "x ** 2", "36\n"),
        ("-a", "x ** 2", "4\n"),
        ("a if c else b", "x + 1", "3\n"),
        ("not a", "x + 1", "1\n"),
        ("a or b", "x and 0", "0\n"),
        ("lambda: a", "x()", "2\n"),
        ("a + b", "x.bit_length()", "3\n"),
        ("a, b", "len(x)", "2\n"),
    ],
)
def test_inline_preserves_semantics(rf, expr, use, expected):
    src = "a = 2\nb = 3\nc = 1\n<|>x = %s\nprint(%s)\n" % (expr, use)
    data = rf.ok(rf.inline("main.py", src))
    new = data["changed_files"]["main.py"]
    assert "x =" not in new
    assert run_code(new) == expected


def test_inline_atom_needs_no_parentheses(rf):
    data = rf.ok(rf.inline("main.py", "<|>x = foo\ny = x * 3\n"))
    assert data["changed_files"]["main.py"] == "y = foo * 3\n"


def test_inline_inside_function(rf):
    src = (
        "def f(a):\n"
        "    <|>t = a * 2\n"
        "    return t + 1\n"
        "print(f(4))\n"
    )
    data = rf.ok(rf.inline("main.py", src))
    new = data["changed_files"]["main.py"]
    assert "t =" not in new and "t +" not in new
    assert new.startswith("def f(a):\n    return ")
    assert run_code(new) == "9\n"


def test_inline_diff_output(rf):
    res = rf.inline("main.py", "<|>x = 5\nprint(x)\n", "--diff")
    assert res.returncode == 0, res.stderr
    with pytest.raises(ValueError):
        json.loads(res.stdout)
    assert "-x = 5" in res.stdout and "-print(x)" in res.stdout and "+print(5)" in res.stdout
    files = split_diff(res.stdout)
    assert len(files) == 1
    (header, body), = files.items()
    assert "main.py" in header
    assert apply_diff("x = 5\nprint(x)\n", body) == "print(5)\n"


def test_inline_function_definition_rejected(rf):
    src = "def <|>f():\n    return 1\nprint(f())\n"
    rf.fails(rf.inline("main.py", src), "cannot inline a function/class definition")


def test_inline_class_definition_rejected(rf):
    src = "class K:\n    pass\nprint(<|>K())\n"
    rf.fails(rf.inline("main.py", src), "cannot inline a function/class definition")


def test_inline_unused_name_rejected(rf):
    rf.fails(rf.inline("main.py", "<|>x = 5\ny = 2\n"), "name has no references to inline")


def test_inline_cursor_not_on_name(rf):
    rf.fails(rf.inline("main.py", "x = 5\nprint(x)<|>\n"))
