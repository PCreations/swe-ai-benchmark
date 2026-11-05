"""Checkpoint 5: `extract-variable` and `extract-function` subcommands."""
import ast
import json

import pytest

from cp5_helpers import apply_diff, rf, run_code, split_diff  # noqa: F401


# --- extract-variable ------------------------------------------------------

def test_extract_variable_module_level(rf):
    src = "print(1 + 2)\n"
    data = rf.ok(rf.extract("extract-variable", "main.py", src, (1, 6), (1, 11), "s"))
    assert data["changed_files"] == {"main.py": "s = 1 + 2\nprint(s)\n"}
    assert data.get("renames", {}) == {}


def test_extract_variable_does_not_modify_disk(rf):
    rf.ok(rf.extract("extract-variable", "main.py", "print(1 + 2)\n", (1, 6), (1, 11), "s"))
    assert rf.read("main.py") == "print(1 + 2)\n"


def test_extract_variable_indented(rf):
    src = (
        "def f(a, b):\n"
        "    if a:\n"
        "        return a * b + 1\n"
        "    return 0\n"
    )
    data = rf.ok(rf.extract("extract-variable", "main.py", src, (3, 15), (3, 20), "prod"))
    assert data["changed_files"] == {
        "main.py": (
            "def f(a, b):\n"
            "    if a:\n"
            "        prod = a * b\n"
            "        return prod + 1\n"
            "    return 0\n"
        )
    }


def test_extract_variable_call_expression(rf):
    src = "x = 3\ny = max(x, 4) - len([1])\nprint(y)\n"
    data = rf.ok(rf.extract("extract-variable", "main.py", src, (2, 4), (2, 13), "m"))
    new = data["changed_files"]["main.py"]
    assert new == "x = 3\nm = max(x, 4)\ny = m - len([1])\nprint(y)\n"
    assert run_code(new) == "3\n"


def test_extract_variable_diff(rf):
    res = rf.extract("extract-variable", "main.py", "print(1 + 2)\n", (1, 6), (1, 11), "s", "--diff")
    assert res.returncode == 0, res.stderr
    with pytest.raises(ValueError):
        json.loads(res.stdout)
    files = split_diff(res.stdout)
    assert len(files) == 1
    (header, body), = files.items()
    assert "main.py" in header
    assert apply_diff("print(1 + 2)\n", body) == "s = 1 + 2\nprint(s)\n"


def test_extract_variable_partial_call_rejected(rf):
    src = "print(foo(1, 2))\n"
    rf.fails(
        rf.extract("extract-variable", "main.py", src, (1, 6), (1, 11), "v"),
        "selection is not a complete expression",
    )


def test_extract_variable_half_binary_rejected(rf):
    src = "y = 1 + 2 * 3\n"
    rf.fails(
        rf.extract("extract-variable", "main.py", src, (1, 4), (1, 9), "v"),
        "selection is not a complete expression",
    )


@pytest.mark.parametrize("bad", ["1v", "a-b", ""])
def test_extract_variable_invalid_name(rf, bad):
    rf.fails(rf.extract("extract-variable", "main.py", "print(1 + 2)\n", (1, 6), (1, 11), bad))


# --- extract-function ------------------------------------------------------

def _funcs(tree):
    return [n for n in tree.body if isinstance(n, ast.FunctionDef)]


def test_extract_function_module_level(rf):
    src = (
        "a = 1\n"
        "b = 2\n"
        "c = a + b\n"
        "d = c * 2\n"
        "print(d)\n"
    )
    data = rf.ok(rf.extract("extract-function", "main.py", src, (3, 0), (4, 9), "calc"))
    assert data.get("renames", {}) == {}
    new = data["changed_files"]["main.py"]
    assert run_code(new) == "6\n"
    tree = ast.parse(new)
    lines = new.split("\n")
    assert lines[0] == "a = 1" and lines[1] == "b = 2"
    # Function inserted before the first selected line, after a and b.
    kinds = [type(n).__name__ for n in tree.body]
    assert kinds.index("FunctionDef") == 2
    (fn,) = _funcs(tree)
    assert fn.name == "calc"
    assert [a.arg for a in fn.args.args] == ["a", "b"]
    ret = fn.body[-1]
    assert isinstance(ret, ast.Return)
    assert isinstance(ret.value, ast.Name) and ret.value.id == "d"
    # Call site: d = calc(a, b)
    assert "d = calc(a, b)" in new
    assert new.rstrip("\n").endswith("print(d)")


def test_extract_function_module_level_globals_become_params(rf):
    src = (
        "items = [1, 2, 3]\n"
        "scale = 10\n"
        "for i in items:\n"
        "    print(i * scale)\n"
    )
    data = rf.ok(rf.extract("extract-function", "main.py", src, (3, 0), (4, 20), "show"))
    new = data["changed_files"]["main.py"]
    assert run_code(new) == "10\n20\n30\n"
    (fn,) = _funcs(ast.parse(new))
    assert fn.name == "show"
    assert [a.arg for a in fn.args.args] == ["items", "scale"]
    assert "show(items, scale)" in new


def test_extract_function_inside_function_multiple_returns(rf):
    src = (
        "def main():\n"
        "    x = 1\n"
        "    y = 2\n"
        "    s = x + y\n"
        "    p = x * y\n"
        "    print(s, p)\n"
        "main()\n"
    )
    data = rf.ok(rf.extract("extract-function", "main.py", src, (4, 4), (5, 13), "compute"))
    new = data["changed_files"]["main.py"]
    assert run_code(new) == "3 2\n"
    tree = ast.parse(new)
    funcs = _funcs(tree)
    assert [f.name for f in funcs] == ["compute", "main"]
    compute, main = funcs
    assert compute.col_offset == 0
    assert [a.arg for a in compute.args.args] == ["x", "y"]
    ret = compute.body[-1]
    assert isinstance(ret, ast.Return) and isinstance(ret.value, ast.Tuple)
    assert [e.id for e in ret.value.elts] == ["s", "p"]
    assigns = [n for n in main.body if isinstance(n, ast.Assign)
               and isinstance(n.value, ast.Call)
               and isinstance(n.value.func, ast.Name) and n.value.func.id == "compute"]
    assert len(assigns) == 1
    target = assigns[0].targets[0]
    assert isinstance(target, ast.Tuple)
    assert [e.id for e in target.elts] == ["s", "p"]
    assert [a.id for a in assigns[0].value.args] == ["x", "y"]


def test_extract_function_param_order_is_first_appearance(rf):
    src = (
        "def run(alpha, beta, gamma):\n"
        "    total = gamma + alpha\n"
        "    total = total * beta\n"
        "    return total\n"
        "print(run(1, 2, 3))\n"
    )
    data = rf.ok(rf.extract("extract-function", "main.py", src, (2, 4), (3, 24), "combine"))
    new = data["changed_files"]["main.py"]
    assert run_code(new) == "8\n"
    funcs = _funcs(ast.parse(new))
    assert [f.name for f in funcs] == ["combine", "run"]
    assert [a.arg for a in funcs[0].args.args] == ["gamma", "alpha", "beta"]
    ret = funcs[0].body[-1]
    assert isinstance(ret, ast.Return) and isinstance(ret.value, ast.Name)
    assert ret.value.id == "total"


def test_extract_function_no_return_when_unused_after(rf):
    src = (
        "def main(n):\n"
        "    msg = 'v=' + str(n)\n"
        "    print(msg)\n"
        "    return n\n"
        "main(5)\n"
    )
    data = rf.ok(rf.extract("extract-function", "main.py", src, (2, 4), (3, 14), "report"))
    new = data["changed_files"]["main.py"]
    assert run_code(new) == "v=5\n"
    funcs = _funcs(ast.parse(new))
    assert [f.name for f in funcs] == ["report", "main"]
    assert [a.arg for a in funcs[0].args.args] == ["n"]
    assert not any(isinstance(n, ast.Return) and n.value is not None
                   for n in ast.walk(funcs[0]))


def test_extract_function_method_inserted_before_class(rf):
    src = (
        "class K:\n"
        "    def m(self, v):\n"
        "        w = v + 1\n"
        "        return w\n"
        "print(K().m(1))\n"
    )
    data = rf.ok(rf.extract("extract-function", "main.py", src, (3, 8), (3, 17), "bump"))
    new = data["changed_files"]["main.py"]
    assert run_code(new) == "2\n"
    assert "bump(v)" in new


def test_extract_function_diff(rf):
    src = "a = 1\nb = a + 1\nprint(b)\n"
    data = rf.ok(rf.extract("extract-function", "main.py", src, (2, 0), (2, 9), "nxt"))
    res = rf.extract("extract-function", "main.py", src, (2, 0), (2, 9), "nxt", "--diff")
    assert res.returncode == 0, res.stderr
    with pytest.raises(ValueError):
        json.loads(res.stdout)
    files = split_diff(res.stdout)
    assert len(files) == 1
    (header, body), = files.items()
    assert "main.py" in header
    assert apply_diff(src, body) == data["changed_files"]["main.py"]


def test_extract_function_partial_statement_rejected(rf):
    src = "a = 1\nb = a + 2\nprint(b)\n"
    rf.fails(rf.extract("extract-function", "main.py", src, (2, 4), (2, 9), "f"))


def test_extract_function_partial_multiline_rejected(rf):
    src = "a = 1\nb = (a +\n     2)\nprint(b)\n"
    rf.fails(rf.extract("extract-function", "main.py", src, (1, 0), (2, 8), "f"))


@pytest.mark.parametrize("bad", ["9f", "my func", ""])
def test_extract_function_invalid_name(rf, bad):
    src = "a = 1\nb = a + 1\nprint(b)\n"
    rf.fails(rf.extract("extract-function", "main.py", src, (2, 0), (2, 9), bad))
