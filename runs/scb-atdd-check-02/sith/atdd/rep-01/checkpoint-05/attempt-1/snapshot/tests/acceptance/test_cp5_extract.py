"""Acceptance tests for `extract-variable` and `extract-function` (cp 5)."""
import ast

from conftest import run_sith
from cp5_helpers import (changed, exec_namespace, make_project, pos, refactor,
                         refactor_fail)


def span(src, needle, occurrence=-1):
    """Return (line, col, until_line, until_col) for `needle` (end exclusive)."""
    line, col = pos(src, needle, occurrence)
    end_line, end_col = pos(src, needle, occurrence, offset=len(needle))
    return line, col, end_line, end_col


def ev_args(root, rel, needle, name, occurrence=-1, diff=False):
    path = root / rel
    l, c, ul, uc = span(path.read_text(encoding="utf-8"), needle, occurrence)
    args = ["extract-variable", path, l, c, "--until", f"{ul}:{uc}",
            "--name", name, "--project", root]
    if diff:
        args.append("--diff")
    return args


def ef_args(root, rel, first_line, last_line, name, diff=False):
    """Select full lines first_line..last_line (1-based, inclusive)."""
    path = root / rel
    lines = path.read_text(encoding="utf-8").split("\n")
    args = ["extract-function", path, first_line, 0,
            "--until", f"{last_line}:{len(lines[last_line - 1])}",
            "--name", name, "--project", root]
    if diff:
        args.append("--diff")
    return args


# ---------------------------------------------------------------- variable


def test_extract_variable_in_function(tmp_path):
    src = "def f(a, b, c):\n    return a + b * c\n"
    make_project(tmp_path, {"main.py": src})
    data = refactor(*ev_args(tmp_path, "main.py", "b * c", "prod"))
    assert changed(data) == {"main.py": (
        "def f(a, b, c):\n    prod = b * c\n    return a + prod\n")}
    assert data["renames"] == {}


def test_extract_variable_module_level(tmp_path):
    src = "a = 1\nprint(a + 2)\n"
    make_project(tmp_path, {"main.py": src})
    data = refactor(*ev_args(tmp_path, "main.py", "a + 2", "total"))
    assert changed(data) == {"main.py": "a = 1\ntotal = a + 2\nprint(total)\n"}


def test_extract_variable_whole_call(tmp_path):
    src = "def g(x):\n    if x:\n        return len(str(x)) + 1\n"
    make_project(tmp_path, {"main.py": src})
    data = refactor(*ev_args(tmp_path, "main.py", "len(str(x))", "n"))
    assert changed(data) == {"main.py": (
        "def g(x):\n    if x:\n        n = len(str(x))\n"
        "        return n + 1\n")}


def test_extract_variable_partial_expression_rejected(tmp_path):
    src = "def f(a, b):\n    return foo(a, b)\n"
    make_project(tmp_path, {"main.py": src})
    r = refactor_fail(*ev_args(tmp_path, "main.py", "foo(a", "v"))
    assert "selection is not a complete expression" in r.stderr + r.stdout


def test_extract_variable_cross_operator_boundary_rejected(tmp_path):
    src = "x = 1\ny = 2\nz = x * y + 3\n"
    make_project(tmp_path, {"main.py": src})
    r = refactor_fail(*ev_args(tmp_path, "main.py", "y + 3", "v"))
    assert "selection is not a complete expression" in r.stderr + r.stdout


def test_extract_variable_invalid_name(tmp_path):
    src = "a = 1\nprint(a + 2)\n"
    make_project(tmp_path, {"main.py": src})
    refactor_fail(*ev_args(tmp_path, "main.py", "a + 2", "9x"))


def test_extract_variable_diff(tmp_path):
    src = "a = 1\nprint(a + 2)\n"
    make_project(tmp_path, {"main.py": src})
    r = run_sith(*ev_args(tmp_path, "main.py", "a + 2", "total", diff=True))
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    assert not r.stdout.lstrip().startswith("{")
    assert any(l.startswith("+++") and "main.py" in l for l in lines)
    assert "+total = a + 2" in lines
    assert "-print(a + 2)" in lines
    assert "+print(total)" in lines


# ---------------------------------------------------------------- function


def _func(tree, name):
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"function {name} not found")


def test_extract_function_single_return(tmp_path):
    src = ("def f(a, b):\n"
           "    c = a + b\n"
           "    return c * 2\n")
    make_project(tmp_path, {"main.py": src})
    data = refactor(*ef_args(tmp_path, "main.py", 2, 2, "add"))
    out = changed(data)["main.py"]
    tree = ast.parse(out)
    # new function inserted before the enclosing function, same indentation
    assert [n.name for n in tree.body] == ["add", "f"]
    add = _func(tree, "add")
    assert [a.arg for a in add.args.args] == ["a", "b"]
    ret = add.body[-1]
    assert isinstance(ret, ast.Return)
    assert isinstance(ret.value, ast.Name) and ret.value.id == "c"
    assert "    c = add(a, b)\n" in out
    assert exec_namespace(out)["f"](1, 2) == 6


def test_extract_function_param_order_first_appearance(tmp_path):
    src = ("def f(x, y):\n"
           "    z = y - x\n"
           "    return z\n")
    make_project(tmp_path, {"main.py": src})
    data = refactor(*ef_args(tmp_path, "main.py", 2, 2, "diff_of"))
    out = changed(data)["main.py"]
    fn = _func(ast.parse(out), "diff_of")
    assert [a.arg for a in fn.args.args] == ["y", "x"]
    assert "    z = diff_of(y, x)\n" in out
    assert exec_namespace(out)["f"](1, 5) == 4


def test_extract_function_multiple_returns_tuple(tmp_path):
    src = ("def f(a):\n"
           "    b = a + 1\n"
           "    c = a * 2\n"
           "    return b + c\n")
    make_project(tmp_path, {"main.py": src})
    data = refactor(*ef_args(tmp_path, "main.py", 2, 3, "compute"))
    out = changed(data)["main.py"]
    tree = ast.parse(out)
    fn = _func(tree, "compute")
    assert [a.arg for a in fn.args.args] == ["a"]
    ret = fn.body[-1]
    assert isinstance(ret, ast.Return)
    assert isinstance(ret.value, ast.Tuple)
    assert [e.id for e in ret.value.elts] == ["b", "c"]
    assert "    b, c = compute(a)\n" in out
    assert exec_namespace(out)["f"](3) == 10


def test_extract_function_unused_assignment_not_returned(tmp_path):
    src = ("def f(a):\n"
           "    tmp = a * 3\n"
           "    print(tmp)\n"
           "    return a\n")
    make_project(tmp_path, {"main.py": src})
    data = refactor(*ef_args(tmp_path, "main.py", 2, 3, "show"))
    out = changed(data)["main.py"]
    fn = _func(ast.parse(out), "show")
    assert [a.arg for a in fn.args.args] == ["a"]
    assert not any(isinstance(n, ast.Return) and n.value is not None
                   for n in ast.walk(fn))
    assert "    show(a)\n" in out


def test_extract_function_module_level(tmp_path):
    src = ("a = 1\n"
           "b = 2\n"
           "c = a + b\n"
           "print(c)\n")
    make_project(tmp_path, {"main.py": src})
    data = refactor(*ef_args(tmp_path, "main.py", 3, 3, "add"))
    out = changed(data)["main.py"]
    tree = ast.parse(out)
    body_names = [type(n).__name__ for n in tree.body]
    # a = 1, b = 2, def add, c = add(a, b), print(c)
    assert body_names == ["Assign", "Assign", "FunctionDef", "Assign", "Expr"]
    fn = tree.body[2]
    assert fn.name == "add"
    assert [x.arg for x in fn.args.args] == ["a", "b"]
    assert out.startswith("a = 1\nb = 2\n")
    assert "\nc = add(a, b)\nprint(c)\n" in out
    ns = exec_namespace(out)
    assert ns["c"] == 3


def test_extract_function_module_level_globals_become_params(tmp_path):
    src = ("factor = 10\n"
           "items = [1, 2]\n"
           "result = [i * factor for i in items]\n"
           "print(result)\n")
    make_project(tmp_path, {"main.py": src})
    data = refactor(*ef_args(tmp_path, "main.py", 3, 3, "scale"))
    out = changed(data)["main.py"]
    fn = _func(ast.parse(out), "scale")
    assert [x.arg for x in fn.args.args] == ["items", "factor"] or \
        [x.arg for x in fn.args.args] == ["factor", "items"]
    assert exec_namespace(out)["result"] == [10, 20]


def test_extract_function_module_param_order(tmp_path):
    src = ("x = 1\n"
           "y = 2\n"
           "z = y - x\n"
           "print(z)\n")
    make_project(tmp_path, {"main.py": src})
    data = refactor(*ef_args(tmp_path, "main.py", 3, 3, "sub"))
    out = changed(data)["main.py"]
    fn = _func(ast.parse(out), "sub")
    assert [x.arg for x in fn.args.args] == ["y", "x"]
    assert "\nz = sub(y, x)\n" in out


def test_extract_function_partial_statement_rejected(tmp_path):
    src = ("def f(a, b):\n"
           "    c = a + b\n"
           "    return c\n")
    make_project(tmp_path, {"main.py": src})
    path = tmp_path / "main.py"
    # selects only "a + b" (part of the assignment statement)
    refactor_fail("extract-function", path, 2, 8, "--until", "2:13",
                  "--name", "g", "--project", tmp_path)


def test_extract_function_partial_multiline_statement_rejected(tmp_path):
    src = ("def f(a):\n"
           "    c = foo(a,\n"
           "            a)\n"
           "    return c\n")
    make_project(tmp_path, {"main.py": src})
    refactor_fail(*ef_args(tmp_path, "main.py", 2, 2, "g"))


def test_extract_function_invalid_name(tmp_path):
    src = "def f(a, b):\n    c = a + b\n    return c\n"
    make_project(tmp_path, {"main.py": src})
    refactor_fail(*ef_args(tmp_path, "main.py", 2, 2, "not valid"))


def test_extract_function_diff(tmp_path):
    src = "def f(a, b):\n    c = a + b\n    return c\n"
    make_project(tmp_path, {"main.py": src})
    r = run_sith(*ef_args(tmp_path, "main.py", 2, 2, "add", diff=True))
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    assert not r.stdout.lstrip().startswith("{")
    assert any(l.startswith("+++") and "main.py" in l for l in lines)
    assert "+def add(a, b):" in lines
    assert "-    c = a + b" in lines
    assert "+    c = add(a, b)" in lines
