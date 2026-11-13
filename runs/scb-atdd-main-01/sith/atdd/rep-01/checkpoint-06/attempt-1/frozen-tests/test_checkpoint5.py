"""Acceptance tests for checkpoint 5: refactorings (rename, inline,
extract-variable, extract-function) and syntax error reporting."""
import ast
import json
import subprocess
import sys

import pytest

from conftest import MARK, run_sith


def put(base, rel, text):
    p = base.joinpath(*rel.split("/"))
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def locate(src):
    assert src.count(MARK) == 1
    idx = src.index(MARK)
    before = src[:idx]
    return before.count("\n") + 1, len(before.split("\n")[-1]), src.replace(MARK, "")


def ok_json(r):
    assert r.returncode == 0, r.stderr.decode(errors="replace")
    out = r.stdout.decode("utf-8")
    assert out.endswith("\n")
    data = json.loads(out)
    assert isinstance(data, dict)
    return data


def refactor_ok(r):
    data = ok_json(r)
    assert isinstance(data.get("changed_files"), dict), data
    return data


def fails(r, *needles):
    assert r.returncode == 1, (r.stdout, r.stderr)
    # no partial edit output
    assert b"changed_files" not in r.stdout
    assert b"@@" not in r.stdout
    text = (r.stdout + r.stderr).decode(errors="replace")
    for n in needles:
        assert n in text, text


def run_py(code, tmp_path, name="_check.py"):
    p = tmp_path / name
    p.write_text(code, encoding="utf-8")
    r = subprocess.run([sys.executable, str(p)], capture_output=True, timeout=30, cwd=tmp_path)
    assert r.returncode == 0, r.stderr.decode(errors="replace")
    return r.stdout.decode()


def do_rename(base, src, new, rel="main.py", *extra):
    line, col, text = locate(src)
    path = put(base, rel, text)
    return run_sith("rename", path, line, col, "--new-name", new, "--project", base, *extra, cwd=base)


# ---------------------------------------------------------------- rename


def test_rename_local_file(tmp_path):
    src = "<|>x = 1\ny = x + 2\nprint(x, y)\n"
    data = refactor_ok(do_rename(tmp_path, src, "value"))
    assert data["changed_files"] == {"main.py": "value = 1\ny = value + 2\nprint(value, y)\n"}
    assert data.get("renames", {}) == {}


def test_rename_respects_scope(tmp_path):
    src = (
        "x = 1\n"
        "def f():\n"
        "    <|>x = 2\n"
        "    return x\n"
        "print(x)\n"
    )
    data = refactor_ok(do_rename(tmp_path, src, "inner"))
    assert data["changed_files"] == {
        "main.py": "x = 1\ndef f():\n    inner = 2\n    return inner\nprint(x)\n"
    }


def test_rename_does_not_write_files(tmp_path):
    src = "<|>x = 1\nprint(x)\n"
    refactor_ok(do_rename(tmp_path, src, "z"))
    assert (tmp_path / "main.py").read_text() == "x = 1\nprint(x)\n"


def test_rename_across_files(tmp_path):
    put(tmp_path, "lib.py", "def helper():\n    return 1\n\nhelper()\n")
    put(tmp_path, "untouched.py", "print('hi')\n")
    src = "from lib import helper\n\nprint(<|>helper())\n"
    data = refactor_ok(do_rename(tmp_path, src, "assist", "app.py"))
    assert data["changed_files"] == {
        "app.py": "from lib import assist\n\nprint(assist())\n",
        "lib.py": "def assist():\n    return 1\n\nassist()\n",
    }
    assert data["renames"] == {}


def test_rename_method_attribute(tmp_path):
    src = (
        "class A:\n"
        "    def run(self):\n"
        "        return 1\n"
        "\n"
        "a = A()\n"
        "a.r<|>un()\n"
    )
    data = refactor_ok(do_rename(tmp_path, src, "go"))
    assert data["changed_files"] == {
        "main.py": "class A:\n    def go(self):\n        return 1\n\na = A()\na.go()\n"
    }


def test_rename_module_file(tmp_path):
    put(tmp_path, "foo.py", "def f():\n    return 1\n")
    src = "import f<|>oo\nprint(foo.f())\n"
    data = refactor_ok(do_rename(tmp_path, src, "bar", "main.py"))
    assert data["renames"] == {"foo.py": "bar.py"}
    assert data["changed_files"]["main.py"] == "import bar\nprint(bar.f())\n"


def test_rename_module_from_import(tmp_path):
    put(tmp_path, "foo.py", "VALUE = 1\n")
    put(tmp_path, "other.py", "import foo\nfoo.VALUE\n")
    src = "from f<|>oo import VALUE\nprint(VALUE)\n"
    data = refactor_ok(do_rename(tmp_path, src, "baz", "main.py"))
    assert data["renames"] == {"foo.py": "baz.py"}
    assert data["changed_files"]["main.py"] == "from baz import VALUE\nprint(VALUE)\n"
    assert data["changed_files"]["other.py"] == "import baz\nbaz.VALUE\n"


def test_rename_package_directory(tmp_path):
    put(tmp_path, "pkg/__init__.py", "")
    put(tmp_path, "pkg/mod.py", "X = 1\n")
    src = "from p<|>kg.mod import X\nprint(X)\n"
    data = refactor_ok(do_rename(tmp_path, src, "newpkg", "main.py"))
    assert data["renames"] == {"pkg": "newpkg"}
    assert data["changed_files"]["main.py"] == "from newpkg.mod import X\nprint(X)\n"


def test_rename_diff_output(tmp_path):
    src = "<|>x = 1\nprint(x)\n"
    r = do_rename(tmp_path, src, "y", "main.py", "--diff")
    assert r.returncode == 0, r.stderr
    out = r.stdout.decode()
    with pytest.raises(ValueError):
        json.loads(out)
    lines = out.splitlines()
    assert any(l.startswith("---") and "main.py" in l for l in lines)
    assert any(l.startswith("+++") and "main.py" in l for l in lines)
    assert any(l.startswith("@@") for l in lines)
    assert "-x = 1" in lines and "+y = 1" in lines
    assert "-print(x)" in lines and "+print(y)" in lines


def test_rename_invalid_identifier(tmp_path):
    fails(do_rename(tmp_path, "<|>x = 1\nprint(x)\n", "1abc"))


def test_rename_keyword_is_invalid(tmp_path):
    fails(do_rename(tmp_path, "<|>x = 1\nprint(x)\n", "class"))


def test_rename_cursor_not_on_name(tmp_path):
    fails(do_rename(tmp_path, "x = <|>1\nprint(x)\n", "y"))


def test_rename_collision(tmp_path):
    src = "<|>x = 1\ny = 2\nprint(x, y)\n"
    r = do_rename(tmp_path, src, "y")
    fails(r)
    assert r.stderr.strip()


# ---------------------------------------------------------------- inline


def do_inline(base, src, *extra, rel="main.py"):
    line, col, text = locate(src)
    path = put(base, rel, text)
    return run_sith("inline", path, line, col, "--project", base, *extra, cwd=base)


def test_inline_simple(tmp_path):
    src = "<|>x = 5\ny = x + 1\nprint(y)\n"
    data = refactor_ok(do_inline(tmp_path, src))
    assert data["changed_files"] == {"main.py": "y = 5 + 1\nprint(y)\n"}


def test_inline_from_reference(tmp_path):
    src = "a = 2\nx = a\nprint(<|>x, x)\n"
    data = refactor_ok(do_inline(tmp_path, src))
    assert data["changed_files"] == {"main.py": "a = 2\nprint(a, a)\n"}


def test_inline_adds_parentheses_for_precedence(tmp_path):
    src = "a = 1\nb = 2\n<|>x = a + b\ny = x * 2\nprint(y)\n"
    data = refactor_ok(do_inline(tmp_path, src))
    new = data["changed_files"]["main.py"]
    assert new == "a = 1\nb = 2\ny = (a + b) * 2\nprint(y)\n"
    assert run_py(new, tmp_path) == "6\n"


def test_inline_subtraction_right_operand(tmp_path):
    src = "<|>x = 3 - 1\nprint(10 - x)\n"
    data = refactor_ok(do_inline(tmp_path, src))
    new = data["changed_files"]["main.py"]
    assert "x" not in new
    assert run_py(new, tmp_path) == "8\n"


def test_inline_inside_function(tmp_path):
    src = "def f(a):\n    <|>t = a * 2\n    return t + 1\n\nprint(f(3))\n"
    data = refactor_ok(do_inline(tmp_path, src))
    new = data["changed_files"]["main.py"]
    assert new == "def f(a):\n    return a * 2 + 1\n\nprint(f(3))\n"


def test_inline_diff(tmp_path):
    src = "<|>x = 5\nprint(x)\n"
    r = do_inline(tmp_path, src, "--diff")
    assert r.returncode == 0, r.stderr
    lines = r.stdout.decode().splitlines()
    assert any(l.startswith("@@") for l in lines)
    assert "-x = 5" in lines and "-print(x)" in lines and "+print(5)" in lines


def test_inline_function_rejected(tmp_path):
    src = "def <|>f():\n    return 1\n\nprint(f())\n"
    fails(do_inline(tmp_path, src), "cannot inline a function/class definition")


def test_inline_class_rejected(tmp_path):
    src = "class <|>C:\n    pass\n\nprint(C())\n"
    fails(do_inline(tmp_path, src), "cannot inline a function/class definition")


def test_inline_unused_rejected(tmp_path):
    src = "<|>x = 5\nprint(1)\n"
    fails(do_inline(tmp_path, src), "name has no references to inline")


def test_inline_cursor_not_on_name(tmp_path):
    src = "x = <|>5\nprint(x)\n"
    fails(do_inline(tmp_path, src))


# ---------------------------------------------------------------- extract-variable


def do_extract(cmd, base, text, start, end, name, *extra, rel="main.py"):
    path = put(base, rel, text)
    return run_sith(cmd, path, start[0], start[1], "--until", "%d:%d" % end,
                    "--name", name, "--project", base, *extra, cwd=base)


EV_SRC = "def f(a, b):\n    return a * (b + 1)\n\nprint(f(2, 3))\n"


def test_extract_variable_basic(tmp_path):
    # "(b + 1)" spans line 2 columns 15..22
    data = refactor_ok(do_extract("extract-variable", tmp_path, EV_SRC, (2, 15), (2, 22), "inc"))
    new = data["changed_files"]["main.py"]
    assert new == "def f(a, b):\n    inc = (b + 1)\n    return a * inc\n\nprint(f(2, 3))\n" or \
        new == "def f(a, b):\n    inc = b + 1\n    return a * inc\n\nprint(f(2, 3))\n"
    assert run_py(new, tmp_path) == "8\n"


def test_extract_variable_module_level(tmp_path):
    text = "total = len('abc') + 4\nprint(total)\n"
    # "len('abc')" is line 1 columns 8..18
    data = refactor_ok(do_extract("extract-variable", tmp_path, text, (1, 8), (1, 18), "n"))
    new = data["changed_files"]["main.py"]
    assert new == "n = len('abc')\ntotal = n + 4\nprint(total)\n"


def test_extract_variable_partial_expression(tmp_path):
    text = "x = max(1, 2) + 3\n"
    # "max(1" columns 4..9
    r = do_extract("extract-variable", tmp_path, text, (1, 4), (1, 9), "m")
    fails(r, "selection is not a complete expression")


def test_extract_variable_invalid_name(tmp_path):
    r = do_extract("extract-variable", tmp_path, EV_SRC, (2, 15), (2, 22), "not-valid")
    fails(r)


def test_extract_variable_diff(tmp_path):
    r = do_extract("extract-variable", tmp_path, EV_SRC, (2, 15), (2, 22), "inc", "--diff")
    assert r.returncode == 0, r.stderr
    lines = r.stdout.decode().splitlines()
    assert any(l.startswith("@@") for l in lines)
    assert "-    return a * (b + 1)" in lines
    assert "+    return a * inc" in lines


# ---------------------------------------------------------------- extract-function


EF_SRC = (
    "def compute(a, b):\n"      # 1
    "    s = a + b\n"           # 2
    "    d = a - b\n"           # 3
    "    p = s * d\n"           # 4
    "    return p + a\n"        # 5
    "\n"                        # 6
    "print(compute(5, 2))\n"    # 7
)


def top_func(tree, name):
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError("no top-level function %s" % name)


def test_extract_function_single_return(tmp_path):
    data = refactor_ok(do_extract("extract-function", tmp_path, EF_SRC, (2, 0), (4, 13), "helper"))
    new = data["changed_files"]["main.py"]
    tree = ast.parse(new)
    names = [n.name for n in tree.body if isinstance(n, ast.FunctionDef)]
    assert names == ["helper", "compute"]
    h = top_func(tree, "helper")
    assert [a.arg for a in h.args.args] == ["a", "b"]
    ret = h.body[-1]
    assert isinstance(ret, ast.Return) and isinstance(ret.value, ast.Name) and ret.value.id == "p"
    assert "p = helper(a, b)" in new
    assert run_py(new, tmp_path) == "26\n"


def test_extract_function_multiple_returns(tmp_path):
    data = refactor_ok(do_extract("extract-function", tmp_path, EF_SRC, (2, 0), (3, 13), "parts"))
    new = data["changed_files"]["main.py"]
    tree = ast.parse(new)
    h = top_func(tree, "parts")
    assert [a.arg for a in h.args.args] == ["a", "b"]
    ret = h.body[-1]
    assert isinstance(ret, ast.Return) and isinstance(ret.value, ast.Tuple)
    assert [e.id for e in ret.value.elts] == ["s", "d"]
    assert "s, d = parts(a, b)" in new
    assert run_py(new, tmp_path) == "26\n"


def test_extract_function_param_order_first_appearance(tmp_path):
    text = (
        "def g(x, y, z):\n"
        "    w = z + y * x\n"
        "    return w\n"
        "\n"
        "print(g(1, 2, 3))\n"
    )
    data = refactor_ok(do_extract("extract-function", tmp_path, text, (2, 0), (2, 17), "calc"))
    new = data["changed_files"]["main.py"]
    h = top_func(ast.parse(new), "calc")
    assert [a.arg for a in h.args.args] == ["z", "y", "x"]
    assert run_py(new, tmp_path) == "5\n"


def test_extract_function_module_level(tmp_path):
    text = (
        "base = 10\n"           # 1
        "total = base * 2\n"    # 2
        "print(total)\n"        # 3
    )
    data = refactor_ok(do_extract("extract-function", tmp_path, text, (2, 0), (2, 16), "double"))
    new = data["changed_files"]["main.py"]
    tree = ast.parse(new)
    h = top_func(tree, "double")
    assert [a.arg for a in h.args.args] == ["base"]
    # inserted immediately before the first selected line (after "base = 10")
    assert tree.body.index(h) == 1
    assert isinstance(tree.body[0], ast.Assign)
    assert "total = double(base)" in new
    assert run_py(new, tmp_path) == "20\n"


def test_extract_function_partial_statement(tmp_path):
    r = do_extract("extract-function", tmp_path, EF_SRC, (2, 8), (2, 13), "helper")
    fails(r)


def test_extract_function_invalid_name(tmp_path):
    r = do_extract("extract-function", tmp_path, EF_SRC, (2, 0), (4, 13), "9lives")
    fails(r)


def test_extract_function_diff(tmp_path):
    r = do_extract("extract-function", tmp_path, EF_SRC, (2, 0), (4, 13), "helper", "--diff")
    assert r.returncode == 0, r.stderr
    out = r.stdout.decode()
    with pytest.raises(ValueError):
        json.loads(out)
    lines = out.splitlines()
    assert any(l.startswith("@@") for l in lines)
    assert any(l.startswith("+def helper(a, b):") for l in lines)
    assert "-    s = a + b" in lines


# ---------------------------------------------------------------- errors


def errors(tmp_path, text):
    p = put(tmp_path, "e.py", text)
    data = ok_json(run_sith("errors", p, cwd=tmp_path))
    assert isinstance(data.get("errors"), list)
    for e in data["errors"]:
        assert {"line", "column", "until_line", "until_column", "message"} <= set(e), e
        for k in ("line", "column", "until_line", "until_column"):
            assert isinstance(e[k], int)
        assert isinstance(e["message"], str) and e["message"]
        assert (e["until_line"], e["until_column"]) >= (e["line"], e["column"])
    return data["errors"]


def test_errors_none(tmp_path):
    p = put(tmp_path, "ok.py", "x = 1\n")
    r = run_sith("errors", p, cwd=tmp_path)
    assert r.returncode == 0
    assert json.loads(r.stdout) == {"errors": []}


def test_errors_reports_syntax_error(tmp_path):
    errs = errors(tmp_path, "x = 1\ndef f(:\n    pass\n")
    assert len(errs) >= 1
    assert errs[0]["line"] == 2


def test_errors_bad_indent(tmp_path):
    errs = errors(tmp_path, "a = 1\nb = 2\n    c = 3\n")
    assert len(errs) >= 1
    assert errs[0]["line"] == 3


def test_errors_missing_file(tmp_path):
    r = run_sith("errors", tmp_path / "missing.py", cwd=tmp_path)
    assert r.returncode == 1
    assert r.stderr.strip()
