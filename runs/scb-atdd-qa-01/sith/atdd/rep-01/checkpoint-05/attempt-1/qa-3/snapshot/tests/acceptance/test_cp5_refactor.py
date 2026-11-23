"""Checkpoint 5: refactoring commands (rename, inline, extract-variable,
extract-function) and the `errors` command."""
import ast
import json
import subprocess
import sys

from _cp4_helpers import make, run, locate, end_of


def _ok_json(args, cwd):
    proc = run(args, cwd)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    data = json.loads(proc.stdout)
    assert isinstance(data, dict), data
    return data


def _changes(args, cwd):
    data = _ok_json(args, cwd)
    assert "changed_files" in data, data
    assert isinstance(data["changed_files"], dict), data
    return data


def _fails(args, cwd, message=None):
    proc = run(args, cwd)
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    out = proc.stdout.strip()
    # No partial edit output.
    assert "changed_files" not in out, out
    assert "@@" not in out, out
    if message is not None:
        assert message in proc.stdout + proc.stderr, (proc.stdout, proc.stderr)
    return proc


def _exec_output(code, tmp_path, name="run_check.py"):
    p = tmp_path / ("_exec_" + name)
    p.write_text(code, encoding="utf-8")
    proc = subprocess.run([sys.executable, str(p)], capture_output=True,
                          text=True, timeout=30, cwd=str(tmp_path))
    assert proc.returncode == 0, (code, proc.stderr)
    return proc.stdout


# ---------------------------------------------------------------------------
# rename
# ---------------------------------------------------------------------------


def test_rename_function_across_files(tmp_path):
    make(tmp_path, {
        "m.py": "def helper():\n    return 1\n\n\nx = helper()\n",
        "main.py": "from m import helper\n\nprint(helper())\n",
        "other.py": "y = 2\n",
    })
    m = tmp_path / "m.py"
    data = _changes(["rename", m, 1, locate(m, 1, "helper"),
                     "--new-name", "assist", "--project", tmp_path], tmp_path)
    assert data["changed_files"] == {
        "m.py": "def assist():\n    return 1\n\n\nx = assist()\n",
        "main.py": "from m import assist\n\nprint(assist())\n",
    }
    assert data.get("renames") == {}


def test_rename_from_usage_site(tmp_path):
    make(tmp_path, {
        "m.py": "total = 1\nprint(total)\nother = total + total\n",
    })
    m = tmp_path / "m.py"
    data = _changes(["rename", m, 2, locate(m, 2, "total"),
                     "--new-name", "amount"], tmp_path)
    assert data["changed_files"] == {
        "m.py": "amount = 1\nprint(amount)\nother = amount + amount\n",
    }
    assert data["renames"] == {}


def test_rename_respects_local_shadowing(tmp_path):
    make(tmp_path, {"m.py": (
        "count = 0\n\n\ndef f():\n    count = 5\n    return count\n\n\n"
        "print(count)\n")})
    m = tmp_path / "m.py"
    data = _changes(["rename", m, 9, locate(m, 9, "count"),
                     "--new-name", "tally"], tmp_path)
    assert data["changed_files"] == {"m.py": (
        "tally = 0\n\n\ndef f():\n    count = 5\n    return count\n\n\n"
        "print(tally)\n")}


def test_rename_unused_file_not_in_changed_files(tmp_path):
    make(tmp_path, {
        "a.py": "value = 1\nprint(value)\n",
        "b.py": "value = 2\n",
    })
    a = tmp_path / "a.py"
    data = _changes(["rename", a, 1, 0, "--new-name", "val",
                     "--project", tmp_path], tmp_path)
    assert set(data["changed_files"]) == {"a.py"}


def test_rename_diff_output(tmp_path):
    make(tmp_path, {
        "m.py": "def helper():\n    return 1\n\n\nx = helper()\n",
    })
    m = tmp_path / "m.py"
    proc = run(["rename", m, 1, 4, "--new-name", "assist", "--diff"],
               tmp_path)
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    try:
        json.loads(out)
        is_json = True
    except ValueError:
        is_json = False
    assert not is_json, out
    lines = out.splitlines()
    assert any(l.startswith("---") and "m.py" in l for l in lines), out
    assert any(l.startswith("+++") and "m.py" in l for l in lines), out
    assert any(l.startswith("@@") for l in lines), out
    assert "-def helper():" in lines, out
    assert "+def assist():" in lines, out
    assert "-x = helper()" in lines, out
    assert "+x = assist()" in lines, out
    assert " def helper():" not in lines


def test_rename_module_file(tmp_path):
    make(tmp_path, {
        "utils.py": "def f():\n    return 1\n",
        "main.py": "import utils\n\nprint(utils.f())\n",
    })
    main = tmp_path / "main.py"
    data = _changes(["rename", main, 1, locate(main, 1, "utils"),
                     "--new-name", "tools", "--project", tmp_path], tmp_path)
    assert data["renames"] == {"utils.py": "tools.py"}
    assert data["changed_files"]["main.py"] == \
        "import tools\n\nprint(tools.f())\n"


def test_rename_package_directory(tmp_path):
    make(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/mod.py": "X = 1\n",
        "main.py": "from pkg import mod\n\nprint(mod.X)\n",
    })
    main = tmp_path / "main.py"
    data = _changes(["rename", main, 1, locate(main, 1, "pkg"),
                     "--new-name", "lib", "--project", tmp_path], tmp_path)
    assert data["renames"] == {"pkg": "lib"}
    assert data["changed_files"]["main.py"] == \
        "from lib import mod\n\nprint(mod.X)\n"


def test_rename_invalid_identifier(tmp_path):
    make(tmp_path, {"m.py": "value = 1\nprint(value)\n"})
    m = tmp_path / "m.py"
    _fails(["rename", m, 1, 0, "--new-name", "1bad"], tmp_path)
    _fails(["rename", m, 1, 0, "--new-name", "has-dash"], tmp_path)


def test_rename_cursor_not_on_name(tmp_path):
    make(tmp_path, {"m.py": "value = 12345\nprint(value)\n"})
    m = tmp_path / "m.py"
    _fails(["rename", m, 1, locate(m, 1, "12345", offset=1),
            "--new-name", "other"], tmp_path)


def test_rename_collision(tmp_path):
    make(tmp_path, {"m.py": "a = 1\nb = 2\nprint(a + b)\n"})
    m = tmp_path / "m.py"
    proc = _fails(["rename", m, 1, 0, "--new-name", "b"], tmp_path)
    assert (proc.stdout + proc.stderr).strip(), "expected a message"


# ---------------------------------------------------------------------------
# inline
# ---------------------------------------------------------------------------


def test_inline_simple_literal(tmp_path):
    make(tmp_path, {"m.py": "x = 5\nprint(x)\n"})
    m = tmp_path / "m.py"
    data = _changes(["inline", m, 1, 0], tmp_path)
    assert data["changed_files"] == {"m.py": "print(5)\n"}


def test_inline_from_reference_site(tmp_path):
    make(tmp_path, {"m.py": "x = 5\nprint(x)\n"})
    m = tmp_path / "m.py"
    data = _changes(["inline", m, 2, 6], tmp_path)
    assert data["changed_files"] == {"m.py": "print(5)\n"}


def test_inline_adds_parentheses_for_precedence(tmp_path):
    make(tmp_path, {"m.py": "a = 2\nb = 3\nx = a + b\ny = x * 4\nprint(y)\n"})
    m = tmp_path / "m.py"
    data = _changes(["inline", m, 3, 0], tmp_path)
    new = data["changed_files"]["m.py"]
    assert "x =" not in new, new
    assert "(a + b) * 4" in new, new
    assert _exec_output(new, tmp_path) == "20\n"


def test_inline_multiple_references(tmp_path):
    make(tmp_path, {"m.py": (
        "def f(a, b):\n    s = a - b\n    return -s, s ** 2, s\n\n\n"
        "print(f(5, 2))\n")})
    m = tmp_path / "m.py"
    data = _changes(["inline", m, 2, 4], tmp_path)
    new = data["changed_files"]["m.py"]
    tree = ast.parse(new)
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    assert "s" not in names, new
    assert _exec_output(new, tmp_path) == "(-3, 9, 3)\n"


def test_inline_diff_output(tmp_path):
    make(tmp_path, {"m.py": "x = 5\nprint(x)\n"})
    m = tmp_path / "m.py"
    proc = run(["inline", m, 1, 0, "--diff"], tmp_path)
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.splitlines()
    assert any(l.startswith("@@") for l in lines), proc.stdout
    assert "-x = 5" in lines
    assert "-print(x)" in lines
    assert "+print(5)" in lines


def test_inline_function_rejected(tmp_path):
    make(tmp_path, {"m.py": "def g():\n    return 1\n\n\nprint(g())\n"})
    m = tmp_path / "m.py"
    _fails(["inline", m, 1, 4], tmp_path,
           "cannot inline a function/class definition")


def test_inline_class_rejected(tmp_path):
    make(tmp_path, {"m.py": "class C:\n    pass\n\n\nprint(C())\n"})
    m = tmp_path / "m.py"
    _fails(["inline", m, 1, 6], tmp_path,
           "cannot inline a function/class definition")


def test_inline_unused_rejected(tmp_path):
    make(tmp_path, {"m.py": "x = 5\ny = 1\nprint(y)\n"})
    m = tmp_path / "m.py"
    _fails(["inline", m, 1, 0], tmp_path, "name has no references to inline")


# ---------------------------------------------------------------------------
# extract-variable
# ---------------------------------------------------------------------------


def test_extract_variable_basic(tmp_path):
    make(tmp_path, {"m.py": (
        "def f(price, qty, tax):\n    total = price * qty + tax\n"
        "    return total\n")})
    m = tmp_path / "m.py"
    start = locate(m, 2, "price")
    end = locate(m, 2, "qty") + 3  # followed by a space
    data = _changes(["extract-variable", m, 2, start, "--until",
                     "2:%d" % end, "--name", "subtotal"], tmp_path)
    assert data["changed_files"] == {"m.py": (
        "def f(price, qty, tax):\n    subtotal = price * qty\n"
        "    total = subtotal + tax\n    return total\n")}


def test_extract_variable_module_level_call_argument(tmp_path):
    make(tmp_path, {"m.py": "a = 1\nb = 2\nprint(max(a + b , 0))\n"})
    m = tmp_path / "m.py"
    start = locate(m, 3, "a + b")
    end = start + len("a + b")
    data = _changes(["extract-variable", m, 3, start, "--until",
                     "3:%d" % end, "--name", "s"], tmp_path)
    new = data["changed_files"]["m.py"]
    assert new.startswith("a = 1\nb = 2\ns = a + b\nprint(max(s"), new
    assert _exec_output(new, tmp_path) == "3\n"


def test_extract_variable_partial_expression(tmp_path):
    make(tmp_path, {"m.py": "x = compute(alpha, beta)\n"})
    m = tmp_path / "m.py"
    start = locate(m, 1, "compute")
    end = locate(m, 1, "alpha") + len("alpha")
    _fails(["extract-variable", m, 1, start, "--until", "1:%d" % end,
            "--name", "v"], tmp_path, "selection is not a complete expression")


def test_extract_variable_invalid_name(tmp_path):
    make(tmp_path, {"m.py": "x = 1 + 2 \n"})
    m = tmp_path / "m.py"
    _fails(["extract-variable", m, 1, 4, "--until", "1:9", "--name", "9v"],
           tmp_path)


def test_extract_variable_diff(tmp_path):
    make(tmp_path, {"m.py": "x = 1 + 2 \n"})
    m = tmp_path / "m.py"
    proc = run(["extract-variable", m, 1, 4, "--until", "1:9", "--name",
                "v", "--diff"], tmp_path)
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.splitlines()
    assert any(l.startswith("@@") for l in lines), proc.stdout
    assert "+v = 1 + 2" in lines, proc.stdout


# ---------------------------------------------------------------------------
# extract-function
# ---------------------------------------------------------------------------


def _funcs(tree):
    return {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}


def test_extract_function_single_return(tmp_path):
    make(tmp_path, {"m.py": (
        "def main():\n"
        "    a = 1\n"
        "    b = 2\n"
        "    c = a + b\n"
        "    d = c * 2\n"
        "    print(d)\n"
        "\n"
        "\n"
        "main()\n")})
    m = tmp_path / "m.py"
    data = _changes(["extract-function", m, 4, 4, "--until",
                     "5:%d" % end_of(m, 5), "--name", "compute"], tmp_path)
    new = data["changed_files"]["m.py"]
    tree = ast.parse(new)
    funcs = _funcs(tree)
    assert list(funcs) == ["compute", "main"], new
    assert tree.body.index(funcs["compute"]) < tree.body.index(funcs["main"])
    # ordered by first appearance: `c = a + b` reads a first
    assert [a.arg for a in funcs["compute"].args.args] == ["a", "b"], new
    ret = funcs["compute"].body[-1]
    assert isinstance(ret, ast.Return) and isinstance(ret.value, ast.Name)
    assert ret.value.id == "d", new
    assert new.startswith("def compute(a, b):\n"), new
    assert "    d = compute(a, b)\n" in new, new
    assert _exec_output(new, tmp_path) == "6\n"


def test_extract_function_multiple_returns(tmp_path):
    make(tmp_path, {"m.py": (
        "def main(a, b):\n"
        "    c = a + b\n"
        "    e = a - b\n"
        "    print(c, e)\n"
        "\n"
        "\n"
        "main(5, 3)\n")})
    m = tmp_path / "m.py"
    data = _changes(["extract-function", m, 2, 4, "--until",
                     "3:%d" % end_of(m, 3), "--name", "both"], tmp_path)
    new = data["changed_files"]["m.py"]
    tree = ast.parse(new)
    funcs = _funcs(tree)
    assert [a.arg for a in funcs["both"].args.args] == ["a", "b"], new
    ret = funcs["both"].body[-1]
    assert isinstance(ret, ast.Return) and isinstance(ret.value, ast.Tuple)
    assert [e.id for e in ret.value.elts] == ["c", "e"], new
    call = funcs["main"].body[0]
    assert isinstance(call, ast.Assign), new
    tgt = call.targets[0]
    assert isinstance(tgt, ast.Tuple)
    assert [e.id for e in tgt.elts] == ["c", "e"], new
    assert _exec_output(new, tmp_path) == "8 2\n"


def test_extract_function_module_level(tmp_path):
    make(tmp_path, {"m.py": (
        "x = 10\n"
        "y = x * 2\n"
        "z = y + 1\n"
        "print(z)\n")})
    m = tmp_path / "m.py"
    data = _changes(["extract-function", m, 2, 0, "--until",
                     "3:%d" % end_of(m, 3), "--name", "calc"], tmp_path)
    new = data["changed_files"]["m.py"]
    tree = ast.parse(new)
    funcs = _funcs(tree)
    assert [a.arg for a in funcs["calc"].args.args] == ["x"], new
    idx = tree.body.index(funcs["calc"])
    assert idx == 1, new  # right after `x = 10`, before the call site
    ret = funcs["calc"].body[-1]
    assert isinstance(ret, ast.Return) and ret.value.id == "z", new
    assert new.startswith("x = 10\n"), new
    assert "z = calc(x)\n" in new, new
    assert _exec_output(new, tmp_path) == "21\n"


def test_extract_function_partial_statement(tmp_path):
    make(tmp_path, {"m.py": (
        "def main():\n"
        "    a = 1\n"
        "    b = a + 2\n"
        "    print(b)\n")})
    m = tmp_path / "m.py"
    _fails(["extract-function", m, 3, 8, "--until", "3:%d" % end_of(m, 3),
            "--name", "part"], tmp_path)


def test_extract_function_invalid_name(tmp_path):
    make(tmp_path, {"m.py": "def main():\n    a = 1\n    print(a)\n"})
    m = tmp_path / "m.py"
    _fails(["extract-function", m, 2, 4, "--until", "2:%d" % end_of(m, 2),
            "--name", "not valid"], tmp_path)


def test_extract_function_diff(tmp_path):
    make(tmp_path, {"m.py": "x = 10\ny = x * 2\nprint(y)\n"})
    m = tmp_path / "m.py"
    proc = run(["extract-function", m, 2, 0, "--until",
                "2:%d" % end_of(m, 2), "--name", "calc", "--diff"], tmp_path)
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.splitlines()
    assert any(l.startswith("@@") for l in lines), proc.stdout
    assert "+def calc(x):" in lines, proc.stdout
    assert "-y = x * 2" in lines, proc.stdout


# ---------------------------------------------------------------------------
# errors
# ---------------------------------------------------------------------------

ERR_FIELDS = {"line", "column", "until_line", "until_column", "message"}


def test_errors_clean_file(tmp_path):
    make(tmp_path, {"m.py": "x = 1\nprint(x)\n"})
    proc = run(["errors", tmp_path / "m.py"], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {"errors": []}


def test_errors_reports_syntax_error(tmp_path):
    make(tmp_path, {"m.py": "x = 1\ndef f(:\n    pass\n"})
    data = _ok_json(["errors", tmp_path / "m.py"], tmp_path)
    errs = data["errors"]
    assert len(errs) >= 1, data
    for e in errs:
        assert set(e) == ERR_FIELDS, e
        assert isinstance(e["message"], str) and e["message"]
        assert (e["until_line"], e["until_column"]) >= \
            (e["line"], e["column"]), e
    assert errs[0]["line"] == 2, data


def test_errors_missing_file(tmp_path):
    proc = run(["errors", tmp_path / "nope.py"], tmp_path)
    assert proc.returncode == 1


# ---------------------------------------------------------------------------
# Additional implementation-phase tests
# ---------------------------------------------------------------------------


def test_rename_collision_with_used_builtin(tmp_path):
    make(tmp_path, {"m.py": "def f():\n    a = 1\n    print(a)\n"})
    m = tmp_path / "m.py"
    _fails(["rename", m, 2, 4, "--new-name", "print"], tmp_path)


def test_inline_precedence_variants(tmp_path):
    make(tmp_path, {"m.py": (
        "a = 5\nb = 2\nx = a - b\n"
        "print(10 - x, x.bit_length(), [x, x], -x)\n")})
    m = tmp_path / "m.py"
    new = _changes(["inline", m, 3, 0], tmp_path)["changed_files"]["m.py"]
    assert "10 - (a - b)" in new, new
    assert "(a - b).bit_length()" in new, new
    assert "-(a - b)" in new, new
    assert _exec_output(new, tmp_path) == "7 2 [3, 3] -3\n"


def test_extract_function_from_method(tmp_path):
    make(tmp_path, {"m.py": (
        "class C:\n"
        "    k = 1\n"
        "\n"
        "    def m(self, a):\n"
        "        b = a * 2\n"
        "        c = b + self.k\n"
        "        return c\n"
        "\n"
        "\n"
        "print(C().m(3))\n")})
    m = tmp_path / "m.py"
    new = _changes(["extract-function", m, 5, 8, "--until", "6:999",
                    "--name", "helper"], tmp_path)["changed_files"]["m.py"]
    tree = ast.parse(new)
    funcs = _funcs(tree)
    assert [a.arg for a in funcs["helper"].args.args] == ["a", "self"], new
    assert _exec_output(new, tmp_path) == "7\n"


def test_extract_function_loop_carried_variable(tmp_path):
    make(tmp_path, {"m.py": (
        "def f(n):\n"
        "    total = 0\n"
        "    for i in range(n):\n"
        "        total = total + i\n"
        "    return total\n"
        "\n"
        "\n"
        "print(f(4))\n")})
    m = tmp_path / "m.py"
    new = _changes(["extract-function", m, 4, 8, "--until",
                    "4:%d" % end_of(m, 4), "--name", "acc"],
                   tmp_path)["changed_files"]["m.py"]
    assert "total = acc(total, i)" in new, new
    assert _exec_output(new, tmp_path) == "6\n"


def test_errors_unclosed_paren(tmp_path):
    make(tmp_path, {"m.py": "x = (1,\ny = 2\n"})
    errs = _ok_json(["errors", tmp_path / "m.py"], tmp_path)["errors"]
    assert len(errs) == 1 and errs[0]["line"] == 1, errs
    assert errs[0]["column"] == 4, errs
