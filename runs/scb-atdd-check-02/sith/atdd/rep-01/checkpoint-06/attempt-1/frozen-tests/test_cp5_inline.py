"""Acceptance tests for the `inline` subcommand (checkpoint 5)."""
import ast

from conftest import run_sith
from cp5_helpers import (changed, exec_namespace, make_project, pos, refactor,
                         refactor_fail)


def inline_args(root, rel, needle, occurrence=-1, offset=0, diff=False):
    path = root / rel
    line, col = pos(path.read_text(encoding="utf-8"), needle, occurrence,
                    offset)
    args = ["inline", path, line, col, "--project", root]
    if diff:
        args.append("--diff")
    return args


def test_inline_simple_literal(tmp_path):
    make_project(tmp_path, {"main.py": "x = 5\nprint(x)\ny = x\n"})
    data = refactor(*inline_args(tmp_path, "main.py", "x = 5"))
    assert changed(data) == {"main.py": "print(5)\ny = 5\n"}
    assert data["renames"] == {}


def test_inline_from_reference_site(tmp_path):
    make_project(tmp_path, {"main.py": "x = 5\nprint(x)\n"})
    data = refactor(*inline_args(tmp_path, "main.py", "x)"))
    assert changed(data) == {"main.py": "print(5)\n"}


def test_inline_inside_function(tmp_path):
    src = "def f(a):\n    b = a + 1\n    return b\n"
    make_project(tmp_path, {"main.py": src})
    data = refactor(*inline_args(tmp_path, "main.py", "b = ", offset=0))
    out = changed(data)["main.py"]
    assert "b" not in out.replace("def ", "")
    tree = ast.parse(out)
    func = tree.body[0]
    assert len(func.body) == 1
    assert exec_namespace(out)["f"](3) == 4


def test_inline_adds_parentheses_for_precedence(tmp_path):
    src = "a = 2\nb = 3\nx = a + b\ny = x * 4\n"
    make_project(tmp_path, {"main.py": src})
    data = refactor(*inline_args(tmp_path, "main.py", "x = a", offset=0))
    out = changed(data)["main.py"]
    assert out == "a = 2\nb = 3\ny = (a + b) * 4\n"
    assert exec_namespace(out)["y"] == 20


def test_inline_parentheses_unary_and_power(tmp_path):
    src = "a = 2\nx = -a\ny = x ** 2\n"
    make_project(tmp_path, {"main.py": src})
    data = refactor(*inline_args(tmp_path, "main.py", "x = -a", offset=0))
    out = changed(data)["main.py"]
    assert exec_namespace(out)["y"] == 4
    assert "x" not in out


def test_inline_parentheses_attribute_access(tmp_path):
    src = "a = 1\nb = 2\nx = a + b\ny = x.bit_length()\n"
    make_project(tmp_path, {"main.py": src})
    data = refactor(*inline_args(tmp_path, "main.py", "x = a", offset=0))
    out = changed(data)["main.py"]
    assert exec_namespace(out)["y"] == 2
    assert "(a + b).bit_length()" in out


def test_inline_preserves_semantics_without_needed_parens(tmp_path):
    src = "a = 2\nb = 3\nx = a * b\ny = x + 1\n"
    make_project(tmp_path, {"main.py": src})
    data = refactor(*inline_args(tmp_path, "main.py", "x = a", offset=0))
    out = changed(data)["main.py"]
    assert out in ("a = 2\nb = 3\ny = a * b + 1\n",
                   "a = 2\nb = 3\ny = (a * b) + 1\n")


def test_inline_function_definition_rejected(tmp_path):
    make_project(tmp_path, {"main.py": "def foo():\n    pass\n\nfoo()\n"})
    r = refactor_fail(*inline_args(tmp_path, "main.py", "foo()"))
    assert "cannot inline a function/class definition" in r.stderr + r.stdout


def test_inline_class_definition_rejected(tmp_path):
    make_project(tmp_path, {"main.py": "class K:\n    pass\n\nK()\n"})
    r = refactor_fail(*inline_args(tmp_path, "main.py", "K()"))
    assert "cannot inline a function/class definition" in r.stderr + r.stdout


def test_inline_unused_name_rejected(tmp_path):
    make_project(tmp_path, {"main.py": "x = 5\ny = 1\n"})
    r = refactor_fail(*inline_args(tmp_path, "main.py", "x = 5", offset=0))
    assert "name has no references to inline" in r.stderr + r.stdout


def test_inline_cursor_not_on_name(tmp_path):
    make_project(tmp_path, {"main.py": "x = 5\nprint(x)\n"})
    refactor_fail(*inline_args(tmp_path, "main.py", "5"))


def test_inline_diff_output(tmp_path):
    make_project(tmp_path, {"main.py": "x = 5\nprint(x)\n"})
    r = run_sith(*inline_args(tmp_path, "main.py", "x = 5", diff=True))
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    assert not r.stdout.lstrip().startswith("{")
    assert any(l.startswith("---") and "main.py" in l for l in lines)
    assert any(l.startswith("+++") and "main.py" in l for l in lines)
    assert "-x = 5" in lines
    assert "-print(x)" in lines
    assert "+print(5)" in lines
