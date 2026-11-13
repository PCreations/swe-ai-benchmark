"""Acceptance tests for checkpoint 5: rename, inline, extract-variable,
extract-function and errors."""
import ast
import contextlib
import io
import json

import pytest

from conftest import run_sith


# --------------------------------------------------------------------------- helpers

def make_project(tmp_path, files):
    root = tmp_path / "proj"
    root.mkdir(exist_ok=True)
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return root


def locate(source, needle, occurrence=1, offset=0):
    """1-based line, 0-based col of n-th occurrence of needle (+offset)."""
    idx = -1
    for _ in range(occurrence):
        idx = source.index(needle, idx + 1)
    idx += offset
    line = source.count("\n", 0, idx) + 1
    col = idx - (source.rfind("\n", 0, idx) + 1)
    return line, col


def end_of(source, needle, occurrence=1):
    """Position just past the n-th occurrence of needle."""
    return locate(source, needle, occurrence, offset=len(needle))


def refactor(tmp_path, files, cmd, main, pos, *extra, diff=False):
    root = make_project(tmp_path, files)
    args = [cmd, root / main, pos[0], pos[1], *extra, "--project", root]
    if diff:
        args.append("--diff")
    return run_sith(args, tmp_path), root


def ok_json(res):
    assert res.returncode == 0, (res.stdout, res.stderr)
    data = json.loads(res.stdout)
    assert set(data) >= {"changed_files", "renames"}
    return data


def assert_fails(res, message=None):
    assert res.returncode == 1, (res.stdout, res.stderr)
    # no partial edit output
    assert "changed_files" not in res.stdout
    assert "+++" not in res.stdout
    if message is not None:
        assert message in (res.stdout + res.stderr)


def same_ast(a, b):
    return ast.dump(ast.parse(a)) == ast.dump(ast.parse(b))


def run_code(src):
    buf = io.StringIO()
    ns = {"__name__": "__sith_test__"}
    with contextlib.redirect_stdout(buf):
        exec(compile(src, "<test>", "exec"), ns)
    return buf.getvalue(), ns


# =========================================================================== rename

RENAME_PROJ = {
    "lib.py": "def helper():\n    return 1\n",
    "a.py": "from lib import helper\n\nhelper()\n",
    "b.py": "import lib\n\nlib.helper()\n",
    "c.py": "def helper():\n    return 2\n\n\nhelper()\n",
}


def test_rename_across_project(tmp_path):
    res, _ = refactor(tmp_path, RENAME_PROJ, "rename", "a.py",
                      locate(RENAME_PROJ["a.py"], "helper()"), "--new-name", "assist")
    data = ok_json(res)
    assert data["renames"] == {}
    assert data["changed_files"] == {
        "lib.py": "def assist():\n    return 1\n",
        "a.py": "from lib import assist\n\nassist()\n",
        "b.py": "import lib\n\nlib.assist()\n",
    }


def test_rename_from_definition_site(tmp_path):
    res, _ = refactor(tmp_path, RENAME_PROJ, "rename", "lib.py",
                      locate(RENAME_PROJ["lib.py"], "helper"), "--new-name", "assist")
    data = ok_json(res)
    assert set(data["changed_files"]) == {"lib.py", "a.py", "b.py"}
    assert "c.py" not in data["changed_files"]


def test_rename_does_not_write_unrelated_symbol(tmp_path):
    res, _ = refactor(tmp_path, RENAME_PROJ, "rename", "c.py",
                      locate(RENAME_PROJ["c.py"], "helper()"), "--new-name", "other")
    data = ok_json(res)
    assert data["changed_files"] == {
        "c.py": "def other():\n    return 2\n\n\nother()\n",
    }


def test_rename_local_variable_only_in_scope(tmp_path):
    src = (
        "def f():\n"
        "    total = 1\n"
        "    return total + 1\n"
        "\n"
        "\n"
        "def g():\n"
        "    total = 2\n"
        "    return total\n"
    )
    res, _ = refactor(tmp_path, {"main.py": src}, "rename", "main.py",
                      locate(src, "total + 1"), "--new-name", "acc")
    data = ok_json(res)
    assert data["changed_files"] == {
        "main.py": (
            "def f():\n"
            "    acc = 1\n"
            "    return acc + 1\n"
            "\n"
            "\n"
            "def g():\n"
            "    total = 2\n"
            "    return total\n"
        )
    }


def test_rename_diff_output(tmp_path):
    res, _ = refactor(tmp_path, RENAME_PROJ, "rename", "a.py",
                      locate(RENAME_PROJ["a.py"], "helper()"), "--new-name", "assist",
                      diff=True)
    assert res.returncode == 0, res.stderr
    out = res.stdout
    with pytest.raises(ValueError):
        json.loads(out)
    assert "---" in out and "+++" in out and "@@" in out
    assert "-from lib import helper" in out
    assert "+from lib import assist" in out
    assert "-lib.helper()" in out
    assert "+lib.assist()" in out
    assert "+def assist():" in out
    assert "c.py" not in out


def test_rename_invalid_identifier(tmp_path):
    res, _ = refactor(tmp_path, RENAME_PROJ, "rename", "a.py",
                      locate(RENAME_PROJ["a.py"], "helper()"), "--new-name", "1bad")
    assert_fails(res)


def test_rename_invalid_identifier_with_dash(tmp_path):
    res, _ = refactor(tmp_path, RENAME_PROJ, "rename", "a.py",
                      locate(RENAME_PROJ["a.py"], "helper()"), "--new-name", "bad-name",
                      diff=True)
    assert_fails(res)


def test_rename_cursor_not_on_name(tmp_path):
    src = "x = 1\n\n\ny = x + 2\n"
    res, _ = refactor(tmp_path, {"main.py": src}, "rename", "main.py",
                      locate(src, "2"), "--new-name", "z")
    assert_fails(res)


def test_rename_collision_exits_1(tmp_path):
    src = "x = 1\ny = 2\nprint(x + y)\n"
    res, root = refactor(tmp_path, {"main.py": src}, "rename", "main.py",
                         locate(src, "x"), "--new-name", "y")
    assert_fails(res)
    assert (res.stdout + res.stderr).strip() != ""
    assert (root / "main.py").read_text(encoding="utf-8") == src


def test_rename_module_file(tmp_path):
    files = {
        "foo.py": "def f():\n    return 1\n",
        "main.py": "import foo\n\nprint(foo.f())\n",
    }
    res, _ = refactor(tmp_path, files, "rename", "main.py",
                      locate(files["main.py"], "foo"), "--new-name", "bar")
    data = ok_json(res)
    assert data["renames"] == {"foo.py": "bar.py"}
    assert data["changed_files"]["main.py"] == "import bar\n\nprint(bar.f())\n"


def test_rename_module_from_import_statement(tmp_path):
    files = {
        "foo.py": "def f():\n    return 1\n",
        "main.py": "from foo import f\n\nprint(f())\n",
        "other.py": "import foo\n",
    }
    res, _ = refactor(tmp_path, files, "rename", "main.py",
                      locate(files["main.py"], "foo"), "--new-name", "bar")
    data = ok_json(res)
    assert data["renames"] == {"foo.py": "bar.py"}
    assert data["changed_files"]["main.py"] == "from bar import f\n\nprint(f())\n"
    assert data["changed_files"]["other.py"] == "import bar\n"


def test_rename_package_directory(tmp_path):
    files = {
        "pkg/__init__.py": "",
        "pkg/mod.py": "VALUE = 1\n",
        "main.py": "from pkg.mod import VALUE\nimport pkg\n\nprint(VALUE)\n",
    }
    res, _ = refactor(tmp_path, files, "rename", "main.py",
                      locate(files["main.py"], "pkg"), "--new-name", "newpkg")
    data = ok_json(res)
    assert data["renames"] == {"pkg": "newpkg"}
    assert data["changed_files"]["main.py"] == (
        "from newpkg.mod import VALUE\nimport newpkg\n\nprint(VALUE)\n"
    )


# =========================================================================== inline

def test_inline_simple(tmp_path):
    src = "def f(a, b):\n    x = a + b\n    return x * 2\n"
    res, _ = refactor(tmp_path, {"main.py": src}, "inline", "main.py", locate(src, "x"))
    data = ok_json(res)
    out = data["changed_files"]["main.py"]
    assert "x" not in out.replace("def f", "")
    assert same_ast(out, "def f(a, b):\n    return (a + b) * 2\n")
    assert "(a + b) * 2" in out


def test_inline_from_reference_multiple_uses(tmp_path):
    src = "x = 3\ny = x + 1\nz = x * x\nprint(y, z)\n"
    res, _ = refactor(tmp_path, {"main.py": src}, "inline", "main.py", locate(src, "x + 1"))
    data = ok_json(res)
    out = data["changed_files"]["main.py"]
    assert same_ast(out, "y = 3 + 1\nz = 3 * 3\nprint(y, z)\n")
    assert run_code(out)[0] == "4 9\n"


def test_inline_parenthesizes_for_precedence(tmp_path):
    src = "a = 1\nb = 2\nc = 3\nx = a - b\nr = c - x\nprint(r)\n"
    res, _ = refactor(tmp_path, {"main.py": src}, "inline", "main.py", locate(src, "x ="))
    data = ok_json(res)
    out = data["changed_files"]["main.py"]
    assert same_ast(out, "a = 1\nb = 2\nc = 3\nr = c - (a - b)\nprint(r)\n")
    assert run_code(out)[0] == "4\n"


def test_inline_unary_and_power_precedence(tmp_path):
    src = "n = 2\nx = -n\nprint(x ** 2)\n"
    res, _ = refactor(tmp_path, {"main.py": src}, "inline", "main.py", locate(src, "x ="))
    data = ok_json(res)
    out = data["changed_files"]["main.py"]
    assert same_ast(out, "n = 2\nprint((-n) ** 2)\n")
    assert run_code(out)[0] == "4\n"


def test_inline_diff(tmp_path):
    src = "x = 5\nprint(x)\n"
    res, _ = refactor(tmp_path, {"main.py": src}, "inline", "main.py", locate(src, "x"),
                      diff=True)
    assert res.returncode == 0, res.stderr
    assert "-x = 5" in res.stdout
    assert "-print(x)" in res.stdout
    assert "+print(5)" in res.stdout
    with pytest.raises(ValueError):
        json.loads(res.stdout)


def test_inline_function_rejected(tmp_path):
    src = "def f():\n    return 1\n\n\nprint(f())\n"
    res, _ = refactor(tmp_path, {"main.py": src}, "inline", "main.py", locate(src, "f()"))
    assert_fails(res, "cannot inline a function/class definition")


def test_inline_class_rejected(tmp_path):
    src = "class K:\n    pass\n\n\nk = K()\n"
    res, _ = refactor(tmp_path, {"main.py": src}, "inline", "main.py", locate(src, "K"))
    assert_fails(res, "cannot inline a function/class definition")


def test_inline_unused_rejected(tmp_path):
    src = "x = 1\ny = 2\nprint(y)\n"
    res, _ = refactor(tmp_path, {"main.py": src}, "inline", "main.py", locate(src, "x"))
    assert_fails(res, "name has no references to inline")


def test_inline_cursor_not_on_name(tmp_path):
    src = "x = 1\nprint(x)\n"
    res, _ = refactor(tmp_path, {"main.py": src}, "inline", "main.py", locate(src, "1"))
    assert_fails(res)


# =========================================================================== extract-variable

EV_SRC = (
    "def compute(v):\n"
    "    return v * 3\n"
    "\n"
    "\n"
    "def main(x):\n"
    "    print(compute(x) + 1)\n"
)


def test_extract_variable_basic(tmp_path):
    start = locate(EV_SRC, "compute(x)")
    end = end_of(EV_SRC, "compute(x)")
    res, _ = refactor(tmp_path, {"main.py": EV_SRC}, "extract-variable", "main.py", start,
                      "--until", "%d:%d" % end, "--name", "val")
    data = ok_json(res)
    out = data["changed_files"]["main.py"]
    assert out == (
        "def compute(v):\n"
        "    return v * 3\n"
        "\n"
        "\n"
        "def main(x):\n"
        "    val = compute(x)\n"
        "    print(val + 1)\n"
    )


def test_extract_variable_module_level(tmp_path):
    src = "a = 2\nb = 5\nresult = (a + b) * 3\nprint(result)\n"
    start = locate(src, "a + b")
    end = end_of(src, "a + b")
    res, _ = refactor(tmp_path, {"main.py": src}, "extract-variable", "main.py", start,
                      "--until", "%d:%d" % end, "--name", "total")
    data = ok_json(res)
    out = data["changed_files"]["main.py"]
    lines = out.splitlines()
    assert lines[2] == "total = a + b"
    assert same_ast(out, "a = 2\nb = 5\ntotal = a + b\nresult = total * 3\nprint(result)\n")
    assert run_code(out)[0] == "21\n"


def test_extract_variable_diff(tmp_path):
    start = locate(EV_SRC, "compute(x)")
    end = end_of(EV_SRC, "compute(x)")
    res, _ = refactor(tmp_path, {"main.py": EV_SRC}, "extract-variable", "main.py", start,
                      "--until", "%d:%d" % end, "--name", "val", diff=True)
    assert res.returncode == 0, res.stderr
    assert "+    val = compute(x)" in res.stdout
    assert "+    print(val + 1)" in res.stdout
    assert "-    print(compute(x) + 1)" in res.stdout


def test_extract_variable_partial_expression(tmp_path):
    start = locate(EV_SRC, "compute(x)")
    end = end_of(EV_SRC, "compute(x")
    res, _ = refactor(tmp_path, {"main.py": EV_SRC}, "extract-variable", "main.py", start,
                      "--until", "%d:%d" % end, "--name", "val")
    assert_fails(res, "selection is not a complete expression")


def test_extract_variable_crossing_boundary(tmp_path):
    start = locate(EV_SRC, "x) + 1")
    end = end_of(EV_SRC, "x) + 1")
    res, _ = refactor(tmp_path, {"main.py": EV_SRC}, "extract-variable", "main.py", start,
                      "--until", "%d:%d" % end, "--name", "val")
    assert_fails(res, "selection is not a complete expression")


def test_extract_variable_invalid_name(tmp_path):
    start = locate(EV_SRC, "compute(x)")
    end = end_of(EV_SRC, "compute(x)")
    res, _ = refactor(tmp_path, {"main.py": EV_SRC}, "extract-variable", "main.py", start,
                      "--until", "%d:%d" % end, "--name", "9val")
    assert_fails(res)


# =========================================================================== extract-function

EF_SRC = (
    "import os\n"
    "\n"
    "\n"
    "def main():\n"
    "    a = 1\n"
    "    b = 2\n"
    "    c = a + b\n"
    "    d = c * 2\n"
    "    print(c, d)\n"
)


def _func_defs(tree):
    return [n for n in tree.body if isinstance(n, ast.FunctionDef)]


def test_extract_function_params_and_tuple_return(tmp_path):
    start = locate(EF_SRC, "c = a + b")
    end = end_of(EF_SRC, "d = c * 2")
    res, _ = refactor(tmp_path, {"main.py": EF_SRC}, "extract-function", "main.py", start,
                      "--until", "%d:%d" % end, "--name", "calc")
    data = ok_json(res)
    out = data["changed_files"]["main.py"]
    tree = ast.parse(out)
    defs = _func_defs(tree)
    assert [d.name for d in defs] == ["calc", "main"]
    calc = defs[0]
    assert [a.arg for a in calc.args.args] == ["a", "b"]
    assert calc.col_offset == 0
    ret = calc.body[-1]
    assert isinstance(ret, ast.Return)
    assert ast.unparse(ret.value) in ("(c, d)", "c, d")
    main_stmts = [ast.unparse(s) for s in defs[1].body]
    assert main_stmts == ["a = 1", "b = 2", "c, d = calc(a, b)", "print(c, d)"]
    # inserted after the import, before main
    assert out.index("import os") < out.index("def calc") < out.index("def main")
    stdout, ns = run_code(out)
    assert stdout == ""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        ns["main"]()
    assert buf.getvalue() == "3 6\n"


def test_extract_function_single_return(tmp_path):
    src = (
        "def main():\n"
        "    a = 4\n"
        "    b = a * 2\n"
        "    tmp = b + 1\n"
        "    print(b)\n"
    )
    start = locate(src, "b = a * 2")
    end = end_of(src, "tmp = b + 1")
    res, _ = refactor(tmp_path, {"main.py": src}, "extract-function", "main.py", start,
                      "--until", "%d:%d" % end, "--name", "work")
    data = ok_json(res)
    out = data["changed_files"]["main.py"]
    defs = _func_defs(ast.parse(out))
    assert [d.name for d in defs] == ["work", "main"]
    work = defs[0]
    assert [a.arg for a in work.args.args] == ["a"]
    assert ast.unparse(work.body[-1]) == "return b"
    assert [ast.unparse(s) for s in defs[1].body] == ["a = 4", "b = work(a)", "print(b)"]


def test_extract_function_param_order_first_appearance(tmp_path):
    src = (
        "def main(p, q, r):\n"
        "    s = r + q\n"
        "    t = s * p\n"
        "    return t\n"
    )
    start = locate(src, "s = r + q")
    end = end_of(src, "t = s * p")
    res, _ = refactor(tmp_path, {"main.py": src}, "extract-function", "main.py", start,
                      "--until", "%d:%d" % end, "--name", "inner")
    data = ok_json(res)
    out = data["changed_files"]["main.py"]
    defs = _func_defs(ast.parse(out))
    inner = [d for d in defs if d.name == "inner"][0]
    assert [a.arg for a in inner.args.args] == ["r", "q", "p"]
    _, ns = run_code(out)
    assert ns["main"](2, 3, 4) == 14


def test_extract_function_module_level(tmp_path):
    src = (
        "base = 10\n"
        "x = base + 1\n"
        "y = x * 2\n"
        "print(y)\n"
    )
    start = locate(src, "x = base")
    end = end_of(src, "y = x * 2")
    res, _ = refactor(tmp_path, {"main.py": src}, "extract-function", "main.py", start,
                      "--until", "%d:%d" % end, "--name", "compute")
    data = ok_json(res)
    out = data["changed_files"]["main.py"]
    tree = ast.parse(out)
    kinds = [type(s).__name__ for s in tree.body]
    assert kinds[0] == "Assign" and ast.unparse(tree.body[0]) == "base = 10"
    assert kinds[1] == "FunctionDef"
    fn = tree.body[1]
    assert fn.name == "compute"
    assert [a.arg for a in fn.args.args] == ["base"]
    assert ast.unparse(fn.body[-1]) == "return y"
    assert [ast.unparse(s) for s in tree.body[2:]] == ["y = compute(base)", "print(y)"]
    assert run_code(out)[0] == "22\n"


def test_extract_function_diff(tmp_path):
    start = locate(EF_SRC, "c = a + b")
    end = end_of(EF_SRC, "d = c * 2")
    res, _ = refactor(tmp_path, {"main.py": EF_SRC}, "extract-function", "main.py", start,
                      "--until", "%d:%d" % end, "--name", "calc", diff=True)
    assert res.returncode == 0, res.stderr
    out = res.stdout
    assert "+def calc(a, b):" in out
    assert "-    c = a + b" in out
    assert "+    c, d = calc(a, b)" in out
    with pytest.raises(ValueError):
        json.loads(out)


def test_extract_function_partial_statement(tmp_path):
    start = locate(EF_SRC, "a + b")
    end = end_of(EF_SRC, "a + b")
    res, _ = refactor(tmp_path, {"main.py": EF_SRC}, "extract-function", "main.py", start,
                      "--until", "%d:%d" % end, "--name", "calc")
    assert_fails(res)


def test_extract_function_invalid_name(tmp_path):
    start = locate(EF_SRC, "c = a + b")
    end = end_of(EF_SRC, "d = c * 2")
    res, _ = refactor(tmp_path, {"main.py": EF_SRC}, "extract-function", "main.py", start,
                      "--until", "%d:%d" % end, "--name", "not valid")
    assert_fails(res)


# =========================================================================== errors

def run_errors(tmp_path, src):
    p = tmp_path / "main.py"
    p.write_text(src, encoding="utf-8")
    return run_sith(["errors", p], tmp_path)


def test_errors_clean_file(tmp_path):
    res = run_errors(tmp_path, "def f(x):\n    return x\n")
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout) == {"errors": []}


def test_errors_reports_syntax_error(tmp_path):
    res = run_errors(tmp_path, "x = 1\ndef f(:\n    pass\n")
    assert res.returncode == 0, res.stderr
    errs = json.loads(res.stdout)["errors"]
    assert len(errs) >= 1
    e = errs[0]
    assert set(e) == {"line", "column", "until_line", "until_column", "message"}
    assert e["line"] == 2
    assert isinstance(e["column"], int) and e["column"] >= 0
    assert (e["until_line"], e["until_column"]) >= (e["line"], e["column"])
    assert isinstance(e["message"], str) and e["message"]


def test_errors_unclosed_paren_line(tmp_path):
    res = run_errors(tmp_path, "a = 1\nb = 2\nprint(a +\n")
    assert res.returncode == 0, res.stderr
    errs = json.loads(res.stdout)["errors"]
    assert errs
    assert errs[0]["line"] == 3


def test_errors_bad_indentation(tmp_path):
    res = run_errors(tmp_path, "def f():\nreturn 1\n")
    assert res.returncode == 0, res.stderr
    errs = json.loads(res.stdout)["errors"]
    assert errs
    assert errs[0]["line"] == 2


def test_errors_missing_file(tmp_path):
    res = run_sith(["errors", tmp_path / "nope.py"], tmp_path)
    assert res.returncode == 1
