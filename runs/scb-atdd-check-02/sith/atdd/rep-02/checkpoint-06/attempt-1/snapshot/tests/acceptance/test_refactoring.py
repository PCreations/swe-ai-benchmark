"""Acceptance tests for checkpoint 5: refactorings (rename, inline,
extract-variable, extract-function) and syntax error reporting."""

import ast
import json
import subprocess
import sys

from conftest import locate, run_sith


def make_project(root, files):
    for rel, src in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(src, encoding="utf-8")
    return root


def run_ok(*args):
    proc = run_sith(*args)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert isinstance(data, dict)
    return data


def assert_fails(proc, message=None):
    assert proc.returncode == 1, (proc.returncode, proc.stdout, proc.stderr)
    # The failure must come from the command itself, not from an unknown
    # subcommand / argument parsing error.
    assert "invalid choice" not in proc.stderr
    assert "unrecognized arguments" not in proc.stderr
    # No partial edit output.
    assert "changed_files" not in proc.stdout
    assert "+++" not in proc.stdout
    if message is not None:
        assert message in proc.stdout + proc.stderr


def run_program(tmp_path, source, name="prog_check.py"):
    """Execute ``source`` as a standalone script and return its stdout."""
    path = tmp_path.parent / (tmp_path.name + "_" + name)
    path.write_text(source, encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(path)], capture_output=True, text=True, timeout=60
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


# ===================================================================== rename


def rename(root, rel, needle, new_name, occurrence=-1, offset=0, extra=()):
    path = root / rel
    line, col = locate(path.read_text(encoding="utf-8"), needle, occurrence, offset)
    return run_sith(
        "rename", path, line, col, "--new-name", new_name, "--project", root, *extra
    )


def test_rename_local_variable_single_file(tmp_path):
    src = "x = 1\nprint(x)\n\ndef g():\n    return x + 1\n"
    make_project(tmp_path, {"main.py": src})
    proc = rename(tmp_path, "main.py", "print(x)", "count", offset=6)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["changed_files"] == {
        "main.py": "count = 1\nprint(count)\n\ndef g():\n    return count + 1\n"
    }
    assert data["renames"] == {}


def test_rename_respects_shadowing(tmp_path):
    src = (
        "value = 1\n"
        "def f():\n"
        "    value = 2\n"
        "    return value\n"
        "print(value)\n"
    )
    make_project(tmp_path, {"main.py": src})
    proc = rename(tmp_path, "main.py", "return value", "inner", offset=7)
    data = json.loads(proc.stdout)
    assert proc.returncode == 0, proc.stderr
    assert data["changed_files"] == {
        "main.py": (
            "value = 1\n"
            "def f():\n"
            "    inner = 2\n"
            "    return inner\n"
            "print(value)\n"
        )
    }


def test_rename_across_project_only_changed_files(tmp_path):
    make_project(tmp_path, {
        "a.py": "def helper():\n    return 1\n\nhelper()\n",
        "b.py": "from a import helper\n\nhelper()\n",
        "c.py": "def helper():\n    return 2\n\nhelper()\n",
        "pkg/__init__.py": "",
        "pkg/d.py": "import a\n\na.helper()\n",
    })
    proc = rename(tmp_path, "b.py", "helper", "assist", occurrence=-1)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["changed_files"] == {
        "a.py": "def assist():\n    return 1\n\nassist()\n",
        "b.py": "from a import assist\n\nassist()\n",
        "pkg/d.py": "import a\n\na.assist()\n",
    }
    assert data["renames"] == {}


def test_rename_method_attribute(tmp_path):
    src = (
        "class A:\n"
        "    def run(self):\n"
        "        return 1\n"
        "\n"
        "a = A()\n"
        "a.run()\n"
    )
    make_project(tmp_path, {"main.py": src})
    proc = rename(tmp_path, "main.py", "a.run", "execute", offset=2)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["changed_files"] == {"main.py": src.replace("run", "execute")}


def test_rename_diff_output(tmp_path):
    src = "x = 1\nprint(x)\n"
    make_project(tmp_path, {"main.py": src})
    proc = rename(tmp_path, "main.py", "x", "y", occurrence=0, extra=("--diff",))
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    # Plain text, not JSON.
    try:
        json.loads(out)
        is_json = True
    except ValueError:
        is_json = False
    assert not is_json
    lines = out.splitlines()
    assert any(l.startswith("---") and "main.py" in l for l in lines)
    assert any(l.startswith("+++") and "main.py" in l for l in lines)
    assert any(l.startswith("@@") for l in lines)
    assert "-x = 1" in lines
    assert "+y = 1" in lines
    assert "-print(x)" in lines
    assert "+print(y)" in lines


def test_rename_module_file(tmp_path):
    make_project(tmp_path, {
        "utils.py": "def helper():\n    return 1\n",
        "main.py": "import utils\n\nutils.helper()\n",
        "other.py": "from utils import helper\n\nhelper()\n",
    })
    proc = rename(tmp_path, "main.py", "utils", "tools", occurrence=0)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["renames"] == {"utils.py": "tools.py"}
    changed = data["changed_files"]
    assert changed["main.py"] == "import tools\n\ntools.helper()\n"
    assert changed["other.py"] == "from tools import helper\n\nhelper()\n"


def test_rename_package_directory(tmp_path):
    make_project(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/mod.py": "def f():\n    return 1\n",
        "main.py": "from pkg.mod import f\nimport pkg\n\nf()\n",
    })
    proc = rename(tmp_path, "main.py", "pkg", "lib", occurrence=0)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["renames"] == {"pkg": "lib"}
    assert data["changed_files"]["main.py"] == (
        "from lib.mod import f\nimport lib\n\nf()\n"
    )


def test_rename_invalid_identifier(tmp_path):
    make_project(tmp_path, {"main.py": "x = 1\nprint(x)\n"})
    assert_fails(rename(tmp_path, "main.py", "x", "1abc", occurrence=0))
    assert_fails(rename(tmp_path, "main.py", "x", "foo-bar", occurrence=0))


def test_rename_cursor_not_on_name(tmp_path):
    make_project(tmp_path, {"main.py": "x = 12345\nprint(x)\n"})
    assert_fails(rename(tmp_path, "main.py", "12345", "y", offset=2))


def test_rename_collision(tmp_path):
    make_project(tmp_path, {"main.py": "x = 1\ny = 2\nprint(x, y)\n"})
    proc = rename(tmp_path, "main.py", "x", "y", occurrence=0)
    assert_fails(proc)
    assert (proc.stdout + proc.stderr).strip()


# ===================================================================== inline


def inline(root, rel, needle, occurrence=-1, offset=0, extra=()):
    path = root / rel
    line, col = locate(path.read_text(encoding="utf-8"), needle, occurrence, offset)
    return run_sith("inline", path, line, col, "--project", root, *extra)


def test_inline_simple(tmp_path):
    src = "x = 5\nprint(x + 1)\n"
    make_project(tmp_path, {"main.py": src})
    proc = inline(tmp_path, "main.py", "x", occurrence=0)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["changed_files"] == {"main.py": "print(5 + 1)\n"}


def test_inline_adds_parentheses_for_precedence(tmp_path):
    src = "a = 1\nb = 2\nx = a + b\ny = x * 2\nprint(y)\n"
    make_project(tmp_path, {"main.py": src})
    proc = inline(tmp_path, "main.py", "x = ", occurrence=0)
    assert proc.returncode == 0, proc.stderr
    new = json.loads(proc.stdout)["changed_files"]["main.py"]
    assert new == "a = 1\nb = 2\ny = (a + b) * 2\nprint(y)\n"
    assert run_program(tmp_path, new) == run_program(tmp_path, src) == "6\n"


def test_inline_subtraction_right_operand_multiple_refs(tmp_path):
    src = "a = 10\nb = 3\nx = a - b\nc = 100 - x\nprint(c, x)\n"
    make_project(tmp_path, {"main.py": src})
    proc = inline(tmp_path, "main.py", "x = ", occurrence=0)
    assert proc.returncode == 0, proc.stderr
    new = json.loads(proc.stdout)["changed_files"]["main.py"]
    tree = ast.parse(new)
    # Definition removed; no remaining reference to x.
    assert not any(isinstance(n, ast.Name) and n.id == "x" for n in ast.walk(tree))
    assert run_program(tmp_path, new) == run_program(tmp_path, src) == "93 7\n"


def test_inline_from_reference_position(tmp_path):
    src = "x = 5\nprint(x + 1)\n"
    make_project(tmp_path, {"main.py": src})
    proc = inline(tmp_path, "main.py", "print(x", offset=6)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["changed_files"] == {"main.py": "print(5 + 1)\n"}


def test_inline_diff_output(tmp_path):
    src = "x = 5\nprint(x + 1)\n"
    make_project(tmp_path, {"main.py": src})
    proc = inline(tmp_path, "main.py", "x", occurrence=0, extra=("--diff",))
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.splitlines()
    assert any(l.startswith("---") for l in lines)
    assert any(l.startswith("+++") for l in lines)
    assert "-x = 5" in lines
    assert "-print(x + 1)" in lines
    assert "+print(5 + 1)" in lines


def test_inline_function_definition_fails(tmp_path):
    src = "def f():\n    return 1\n\nprint(f())\n"
    make_project(tmp_path, {"main.py": src})
    assert_fails(
        inline(tmp_path, "main.py", "f", occurrence=0),
        "cannot inline a function/class definition",
    )


def test_inline_class_definition_fails(tmp_path):
    src = "class C:\n    pass\n\nprint(C())\n"
    make_project(tmp_path, {"main.py": src})
    assert_fails(
        inline(tmp_path, "main.py", "C", occurrence=0),
        "cannot inline a function/class definition",
    )


def test_inline_unused_name_fails(tmp_path):
    src = "x = 5\nprint(1)\n"
    make_project(tmp_path, {"main.py": src})
    assert_fails(
        inline(tmp_path, "main.py", "x", occurrence=0),
        "name has no references to inline",
    )


# =========================================================== extract-variable


def extract(cmd, root, rel, start, until, name, extra=()):
    path = root / rel
    return run_sith(
        cmd, path, start[0], start[1], "--until", f"{until[0]}:{until[1]}",
        "--name", name, "--project", root, *extra,
    )


def test_extract_variable_basic(tmp_path):
    src = "def foo(n):\n    return n\n\ny = foo(1) * 2\nprint(y)\n"
    make_project(tmp_path, {"main.py": src})
    # Select ``foo(1)`` on line 4 (cols 4..10).
    proc = extract("extract-variable", tmp_path, "main.py", (4, 4), (4, 10), "base")
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["changed_files"] == {
        "main.py": (
            "def foo(n):\n    return n\n\nbase = foo(1)\ny = base * 2\nprint(y)\n"
        )
    }


def test_extract_variable_indented(tmp_path):
    src = (
        "def compute(a, b):\n"
        "    result = max(a + b , 0) * 2\n"
        "    return result\n"
    )
    make_project(tmp_path, {"main.py": src})
    # Select ``a + b`` on line 2 (cols 17..22).
    proc = extract("extract-variable", tmp_path, "main.py", (2, 17), (2, 22), "total")
    assert proc.returncode == 0, proc.stderr
    new = json.loads(proc.stdout)["changed_files"]["main.py"]
    assert new == (
        "def compute(a, b):\n"
        "    total = a + b\n"
        "    result = max(total , 0) * 2\n"
        "    return result\n"
    )


def test_extract_variable_partial_expression_fails(tmp_path):
    src = "def foo(n):\n    return n\n\ny = foo(1) * 2\n"
    make_project(tmp_path, {"main.py": src})
    # ``foo(1`` -- cuts the call in half.
    proc = extract("extract-variable", tmp_path, "main.py", (4, 4), (4, 8), "v")
    assert_fails(proc, "selection is not a complete expression")


def test_extract_variable_invalid_name(tmp_path):
    src = "def foo(n):\n    return n\n\ny = foo(1) * 2\n"
    make_project(tmp_path, {"main.py": src})
    proc = extract("extract-variable", tmp_path, "main.py", (4, 4), (4, 10), "9x")
    assert_fails(proc)


def test_extract_variable_diff(tmp_path):
    src = "def foo(n):\n    return n\n\ny = foo(1) * 2\n"
    make_project(tmp_path, {"main.py": src})
    proc = extract(
        "extract-variable", tmp_path, "main.py", (4, 4), (4, 10), "base",
        extra=("--diff",),
    )
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.splitlines()
    assert any(l.startswith("---") for l in lines)
    assert any(l.startswith("+++") for l in lines)
    assert "-y = foo(1) * 2" in lines
    assert "+base = foo(1)" in lines
    assert "+y = base * 2" in lines


# =========================================================== extract-function


def func_defs(tree):
    return [n for n in tree.body if isinstance(n, ast.FunctionDef)]


def test_extract_function_module_level_params_and_return(tmp_path):
    src = "a = 1\nb = 2\nc = a + b\nd = c * 2\nprint(d)\n"
    make_project(tmp_path, {"main.py": src})
    proc = extract("extract-function", tmp_path, "main.py", (3, 0), (4, 9), "calc")
    assert proc.returncode == 0, proc.stderr
    new = json.loads(proc.stdout)["changed_files"]["main.py"]
    tree = ast.parse(new)
    lines = new.splitlines()
    # Original first two lines are untouched, the function comes right after.
    assert lines[:2] == ["a = 1", "b = 2"]
    assert isinstance(tree.body[2], ast.FunctionDef)
    fn = tree.body[2]
    assert fn.name == "calc"
    assert [a.arg for a in fn.args.args] == ["a", "b"]
    last = fn.body[-1]
    assert isinstance(last, ast.Return)
    assert isinstance(last.value, ast.Name) and last.value.id == "d"
    # The call site assigns the result to d.
    call_stmt = tree.body[3]
    assert isinstance(call_stmt, ast.Assign)
    assert [t.id for t in call_stmt.targets] == ["d"]
    assert isinstance(call_stmt.value, ast.Call)
    assert call_stmt.value.func.id == "calc"
    assert [x.id for x in call_stmt.value.args] == ["a", "b"]
    assert run_program(tmp_path, new) == "6\n"


def test_extract_function_multiple_return_values(tmp_path):
    src = "a = 1\nb = 2\nc = a + b\nd = c * 2\nprint(c, d)\n"
    make_project(tmp_path, {"main.py": src})
    proc = extract("extract-function", tmp_path, "main.py", (3, 0), (4, 9), "calc")
    assert proc.returncode == 0, proc.stderr
    new = json.loads(proc.stdout)["changed_files"]["main.py"]
    tree = ast.parse(new)
    fn = [f for f in func_defs(tree) if f.name == "calc"][0]
    ret = fn.body[-1]
    assert isinstance(ret, ast.Return) and isinstance(ret.value, ast.Tuple)
    assert [e.id for e in ret.value.elts] == ["c", "d"]
    assign = [
        n for n in tree.body
        if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call)
        and getattr(n.value.func, "id", None) == "calc"
    ]
    assert len(assign) == 1
    target = assign[0].targets[0]
    assert isinstance(target, ast.Tuple)
    assert [e.id for e in target.elts] == ["c", "d"]
    assert run_program(tmp_path, new) == "3 6\n"


def test_extract_function_inside_function(tmp_path):
    src = (
        "import os\n"
        "\n"
        "def main():\n"
        "    x = 10\n"
        "    y = 20\n"
        "    total = y + x\n"
        "    doubled = total * 2\n"
        "    return doubled\n"
        "\n"
        "print(main())\n"
    )
    make_project(tmp_path, {"main.py": src})
    proc = extract("extract-function", tmp_path, "main.py", (6, 0), (7, 23), "calc")
    assert proc.returncode == 0, proc.stderr
    new = json.loads(proc.stdout)["changed_files"]["main.py"]
    tree = ast.parse(new)
    names = [f.name for f in func_defs(tree)]
    # Inserted immediately before the enclosing function, at top level.
    assert names == ["calc", "main"]
    assert isinstance(tree.body[0], ast.Import)
    calc = func_defs(tree)[0]
    # Parameters ordered by first appearance in the selection (y before x).
    assert [a.arg for a in calc.args.args] == ["y", "x"]
    ret = calc.body[-1]
    assert isinstance(ret, ast.Return)
    assert isinstance(ret.value, ast.Name) and ret.value.id == "doubled"
    main = func_defs(tree)[1]
    call_assign = main.body[2]
    assert isinstance(call_assign, ast.Assign)
    assert call_assign.targets[0].id == "doubled"
    assert call_assign.value.func.id == "calc"
    assert [x.id for x in call_assign.value.args] == ["y", "x"]
    assert run_program(tmp_path, new) == "60\n"


def test_extract_function_no_return_when_unused_after(tmp_path):
    src = (
        "def main(items):\n"
        "    n = len(items)\n"
        "    print(n)\n"
        "    return 0\n"
        "\n"
        "main([1, 2])\n"
    )
    make_project(tmp_path, {"main.py": src})
    proc = extract("extract-function", tmp_path, "main.py", (2, 0), (3, 12), "show")
    assert proc.returncode == 0, proc.stderr
    new = json.loads(proc.stdout)["changed_files"]["main.py"]
    tree = ast.parse(new)
    show = [f for f in func_defs(tree) if f.name == "show"][0]
    assert [a.arg for a in show.args.args] == ["items"]
    assert not any(
        isinstance(n, ast.Return) and n.value is not None for n in ast.walk(show)
    )
    assert run_program(tmp_path, new) == "2\n"


def test_extract_function_partial_statement_fails(tmp_path):
    src = "a = 1\nb = 2\nc = a + b\nd = c * 2\nprint(d)\n"
    make_project(tmp_path, {"main.py": src})
    proc = extract("extract-function", tmp_path, "main.py", (3, 4), (4, 9), "calc")
    assert_fails(proc)


def test_extract_function_invalid_name(tmp_path):
    src = "a = 1\nb = 2\nc = a + b\nd = c * 2\nprint(d)\n"
    make_project(tmp_path, {"main.py": src})
    proc = extract("extract-function", tmp_path, "main.py", (3, 0), (4, 9), "bad name")
    assert_fails(proc)


def test_extract_function_diff_is_plain_text(tmp_path):
    src = "a = 1\nb = 2\nc = a + b\nd = c * 2\nprint(d)\n"
    make_project(tmp_path, {"main.py": src})
    proc = extract(
        "extract-function", tmp_path, "main.py", (3, 0), (4, 9), "calc",
        extra=("--diff",),
    )
    assert proc.returncode == 0, proc.stderr
    assert not proc.stdout.lstrip().startswith("{")
    lines = proc.stdout.splitlines()
    assert any(l.startswith("---") for l in lines)
    assert any(l.startswith("+++") for l in lines)
    assert any(l.startswith("+def calc(a, b):") for l in lines)


# ===================================================================== errors


def test_errors_none(tmp_path):
    path = make_project(tmp_path, {"ok.py": "x = 1\nprint(x)\n"}) / "ok.py"
    proc = run_sith("errors", path)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {"errors": []}


def test_errors_reports_syntax_error(tmp_path):
    src = "x = 1\ny = 2\ndef f(:\n    pass\n"
    path = make_project(tmp_path, {"bad.py": src}) / "bad.py"
    proc = run_sith("errors", path)
    assert proc.returncode == 0, proc.stderr
    errors = json.loads(proc.stdout)["errors"]
    assert len(errors) >= 1
    err = errors[0]
    assert set(err) >= {"line", "column", "until_line", "until_column", "message"}
    assert err["line"] == 3
    for key in ("line", "column", "until_line", "until_column"):
        assert isinstance(err[key], int)
    assert isinstance(err["message"], str) and err["message"]
    assert (err["until_line"], err["until_column"]) >= (err["line"], err["column"])


def test_errors_unclosed_bracket(tmp_path):
    src = "print('hi')\nvalues = [1, 2\n"
    path = make_project(tmp_path, {"bad.py": src}) / "bad.py"
    proc = run_sith("errors", path)
    assert proc.returncode == 0, proc.stderr
    errors = json.loads(proc.stdout)["errors"]
    assert errors
    assert errors[0]["line"] == 2
    assert errors[0]["message"]


def test_errors_missing_file(tmp_path):
    proc = run_sith("errors", tmp_path / "nope.py")
    assert proc.returncode == 1
    assert "invalid choice" not in proc.stderr
