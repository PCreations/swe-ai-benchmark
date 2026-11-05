"""Acceptance tests for checkpoint 5: rename, inline, extract-variable,
extract-function, errors."""
import ast
import json
import subprocess
import sys

import pytest

from conftest import CURSOR, run_sith

C = CURSOR


# ---------------------------------------------------------------- helpers

@pytest.fixture
def root(tmp_path):
    r = tmp_path / "proj"
    r.mkdir()
    return r


def write_files(root, files):
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return root


def place(root, source, rel="main.py"):
    assert source.count(C) == 1
    idx = source.index(C)
    before = source[:idx]
    line = before.count("\n") + 1
    col = len(before.split("\n")[-1])
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source.replace(C, ""), encoding="utf-8")
    return path, line, col


def ok_json(proc):
    assert proc.returncode == 0, (proc.stdout + proc.stderr).decode("utf-8", "replace")
    out = proc.stdout.decode("utf-8")
    data = json.loads(out)
    assert out == json.dumps(data, separators=(",", ":")) + "\n"
    return data


def edit_result(proc):
    data = ok_json(proc)
    assert set(data) == {"changed_files", "renames"}, data
    assert isinstance(data["changed_files"], dict)
    assert isinstance(data["renames"], dict)
    return data


def failed(proc, message=None):
    assert proc.returncode == 1, (proc.stdout + proc.stderr).decode("utf-8", "replace")
    out = proc.stdout.decode("utf-8", "replace")
    assert "changed_files" not in out
    assert "@@" not in out
    if message is not None:
        both = out + proc.stderr.decode("utf-8", "replace")
        assert message in both, both


def same_ast(a, b):
    assert ast.dump(ast.parse(a)) == ast.dump(ast.parse(b)), (a, b)


def run_py(source):
    proc = subprocess.run([sys.executable, "-c", source], capture_output=True, timeout=30)
    assert proc.returncode == 0, proc.stderr.decode()
    return proc.stdout.decode()


def is_diff(text):
    lines = text.splitlines()
    assert any(l.startswith("--- ") for l in lines), text
    assert any(l.startswith("+++ ") for l in lines), text
    assert any(l.startswith("@@") for l in lines), text
    with pytest.raises(ValueError):
        json.loads(text)
    return lines


# ================================================================ rename

def test_rename_local_variable_same_file(root):
    src = ("def f():\n"
           "    total = 1\n"
           "    return " + C + "total + total\n")
    path, line, col = place(root, src)
    data = edit_result(run_sith("rename", path, line, col, "--new-name", "amount",
                                "--project", root))
    assert data["changed_files"] == {
        "main.py": "def f():\n    amount = 1\n    return amount + amount\n"}
    assert data["renames"] == {}


def test_rename_does_not_touch_same_spelling_other_scope(root):
    src = ("total = 0\n"
           "def f():\n"
           "    " + C + "total = 1\n"
           "    return total\n"
           "print(total)\n")
    path, line, col = place(root, src)
    data = edit_result(run_sith("rename", path, line, col, "--new-name", "inner",
                                "--project", root))
    assert data["changed_files"] == {
        "main.py": ("total = 0\n"
                    "def f():\n"
                    "    inner = 1\n"
                    "    return inner\n"
                    "print(total)\n")}


def test_rename_function_across_files(root):
    write_files(root, {
        "lib.py": "def helper():\n    return 1\n\nx = helper()\n",
        "other.py": "def helper():\n    return 2\nhelper()\n",
        "use.py": "import lib\nlib.helper()\n",
    })
    src = "from lib import helper\n\n" + C + "helper()\n"
    path, line, col = place(root, src)
    data = edit_result(run_sith("rename", path, line, col, "--new-name", "assist",
                                "--project", root))
    assert data["changed_files"] == {
        "lib.py": "def assist():\n    return 1\n\nx = assist()\n",
        "main.py": "from lib import assist\n\nassist()\n",
        "use.py": "import lib\nlib.assist()\n",
    }
    assert data["renames"] == {}
    # files on disk are not modified
    assert (root / "lib.py").read_text() == "def helper():\n    return 1\n\nx = helper()\n"


def test_rename_class_from_definition_site(root):
    src = "class " + C + "Box:\n    pass\n\nb = Box()\nprint(isinstance(b, Box))\n"
    path, line, col = place(root, src)
    data = edit_result(run_sith("rename", path, line, col, "--new-name", "Crate",
                                "--project", root))
    assert data["changed_files"] == {
        "main.py": "class Crate:\n    pass\n\nb = Crate()\nprint(isinstance(b, Crate))\n"}


def test_rename_diff_output(root):
    src = "value = 1\nprint(" + C + "value)\n"
    path, line, col = place(root, src)
    proc = run_sith("rename", path, line, col, "--new-name", "number", "--diff",
                    "--project", root)
    assert proc.returncode == 0, proc.stderr.decode()
    lines = is_diff(proc.stdout.decode())
    assert "-value = 1" in lines
    assert "+number = 1" in lines
    assert "-print(value)" in lines
    assert "+print(number)" in lines
    assert any(l.startswith("---") and "main.py" in l for l in lines)


def test_rename_module_file(root):
    write_files(root, {
        "helper.py": "def run():\n    return 1\n",
        "user.py": "from helper import run\nrun()\n",
    })
    src = "import " + C + "helper\nhelper.run()\n"
    path, line, col = place(root, src)
    data = edit_result(run_sith("rename", path, line, col, "--new-name", "tools",
                                "--project", root))
    assert data["renames"] == {"helper.py": "tools.py"}
    assert data["changed_files"] == {
        "main.py": "import tools\ntools.run()\n",
        "user.py": "from tools import run\nrun()\n",
    }


def test_rename_package_directory(root):
    write_files(root, {
        "pkg/__init__.py": "def go():\n    return 1\n",
        "pkg/mod.py": "X = 1\n",
    })
    src = "import " + C + "pkg\npkg.go()\n"
    path, line, col = place(root, src)
    data = edit_result(run_sith("rename", path, line, col, "--new-name", "newpkg",
                                "--project", root))
    assert data["renames"] == {"pkg": "newpkg"}
    assert data["changed_files"] == {"main.py": "import newpkg\nnewpkg.go()\n"}


def test_rename_invalid_identifier(root):
    src = "value = 1\nprint(" + C + "value)\n"
    path, line, col = place(root, src)
    failed(run_sith("rename", path, line, col, "--new-name", "1bad", "--project", root))
    failed(run_sith("rename", path, line, col, "--new-name", "has-dash", "--project", root))


def test_rename_cursor_not_on_name(root):
    src = "value = 1\n" + C + "\nprint(value)\n"
    path, line, col = place(root, src)
    failed(run_sith("rename", path, line, col, "--new-name", "other", "--project", root))


def test_rename_collision(root):
    src = ("def f():\n"
           "    " + C + "a = 1\n"
           "    b = 2\n"
           "    return a + b\n")
    path, line, col = place(root, src)
    proc = run_sith("rename", path, line, col, "--new-name", "b", "--project", root)
    failed(proc)
    assert (proc.stdout + proc.stderr).strip(), "expected a descriptive message"


# ================================================================ inline

def inline(root, src, *extra):
    path, line, col = place(root, src)
    return run_sith("inline", path, line, col, *extra, "--project", root)


def test_inline_simple(root):
    data = edit_result(inline(root, C + "x = 5\nprint(x)\n"))
    assert data["changed_files"] == {"main.py": "print(5)\n"}


def test_inline_from_usage_multiple_refs(root):
    data = edit_result(inline(root, "x = 2\ny = " + C + "x + x\n"))
    assert data["changed_files"] == {"main.py": "y = 2 + 2\n"}


def test_inline_parenthesizes_for_precedence(root):
    data = edit_result(inline(root, "a = 1\nb = 2\n" + C + "x = a + b\ny = x * 3\n"))
    out = data["changed_files"]["main.py"]
    same_ast(out, "a = 1\nb = 2\ny = (a + b) * 3\n")
    assert "x" not in out


def test_inline_parenthesizes_right_operand(root):
    data = edit_result(inline(root, "a = 1\nb = 2\nc = 9\n" + C + "x = a - b\ny = c - x\n"))
    out = data["changed_files"]["main.py"]
    same_ast(out, "a = 1\nb = 2\nc = 9\ny = c - (a - b)\n")


def test_inline_inside_function(root):
    src = ("def f(a):\n"
           "    " + C + "t = a + 1\n"
           "    return t * 2\n")
    data = edit_result(inline(root, src))
    out = data["changed_files"]["main.py"]
    same_ast(out, "def f(a):\n    return (a + 1) * 2\n")


def test_inline_function_rejected(root):
    proc = inline(root, "def " + C + "f():\n    return 1\nf()\n")
    failed(proc, "cannot inline a function/class definition")


def test_inline_class_rejected(root):
    proc = inline(root, "class " + C + "K:\n    pass\nK()\n")
    failed(proc, "cannot inline a function/class definition")


def test_inline_unused(root):
    proc = inline(root, C + "x = 5\ny = 1\n")
    failed(proc, "name has no references to inline")


def test_inline_diff(root):
    proc = inline(root, C + "x = 5\nprint(x)\n", "--diff")
    assert proc.returncode == 0, proc.stderr.decode()
    lines = is_diff(proc.stdout.decode())
    assert "-x = 5" in lines
    assert "-print(x)" in lines
    assert "+print(5)" in lines


# ================================================================ extract-variable

def extract_var(root, src, start, until, name, *extra):
    path = root / "main.py"
    path.write_text(src, encoding="utf-8")
    return run_sith("extract-variable", path, start[0], start[1],
                    "--until", "%d:%d" % until, "--name", name, *extra,
                    "--project", root)


def test_extract_variable_module_level(root):
    src = "result = max(1 + 2, 0)\n"
    data = edit_result(extract_var(root, src, (1, 13), (1, 18), "s"))
    assert data["changed_files"] == {"main.py": "s = 1 + 2\nresult = max(s, 0)\n"}


def test_extract_variable_indented(root):
    src = ("def f(a, b):\n"
           "    x = 1\n"
           "    return (a * b) + x\n")
    #                  col 12..17 is "a * b"
    data = edit_result(extract_var(root, src, (3, 12), (3, 17), "prod"))
    out = data["changed_files"]["main.py"]
    assert out.splitlines()[2] == "    prod = a * b"
    same_ast(out, "def f(a, b):\n    x = 1\n    prod = a * b\n    return prod + x\n")


def test_extract_variable_partial_selection(root):
    src = "result = max(1, 2)\n"
    proc = extract_var(root, src, (1, 9), (1, 14), "v")  # "max(1"
    failed(proc, "selection is not a complete expression")


def test_extract_variable_invalid_name(root):
    src = "result = max(1 + 2, 0)\n"
    failed(extract_var(root, src, (1, 13), (1, 18), "not valid"))


def test_extract_variable_diff(root):
    src = "result = max(1 + 2, 0)\n"
    proc = extract_var(root, src, (1, 13), (1, 18), "s", "--diff")
    assert proc.returncode == 0, proc.stderr.decode()
    lines = is_diff(proc.stdout.decode())
    assert "+s = 1 + 2" in lines
    assert "+result = max(s, 0)" in lines
    assert "-result = max(1 + 2, 0)" in lines


# ================================================================ extract-function

def extract_fn(root, src, start, until, name, *extra):
    path = root / "main.py"
    path.write_text(src, encoding="utf-8")
    return run_sith("extract-function", path, start[0], start[1],
                    "--until", "%d:%d" % until, "--name", name, *extra,
                    "--project", root)


def find_func(tree, name):
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError("function %s not found" % name)


FN_SRC = ("def main():\n"          # 1
          "    a = 1\n"            # 2
          "    b = 2\n"            # 3
          "    c = a + b\n"        # 4
          "    d = c * 2\n"        # 5
          "    print(d)\n"         # 6
          "\n"
          "main()\n")


def test_extract_function_params_and_single_return(root):
    data = edit_result(extract_fn(root, FN_SRC, (4, 4), (5, 13), "calc"))
    out = data["changed_files"]["main.py"]
    tree = ast.parse(out)
    fn = find_func(tree, "calc")
    assert [a.arg for a in fn.args.args] == ["a", "b"]
    assert fn.col_offset == 0
    ret = fn.body[-1]
    assert isinstance(ret, ast.Return)
    assert isinstance(ret.value, ast.Name) and ret.value.id == "d"
    # inserted before the enclosing function
    main = find_func(tree, "main")
    assert fn.lineno < main.lineno
    # call site
    calls = [n for n in ast.walk(main) if isinstance(n, ast.Assign)
             and isinstance(n.value, ast.Call)
             and getattr(n.value.func, "id", None) == "calc"]
    assert len(calls) == 1
    assign = calls[0]
    assert [t.id for t in assign.targets] == ["d"]
    assert [a.id for a in assign.value.args] == ["a", "b"]
    assert run_py(out) == "6\n"


def test_extract_function_multiple_returns(root):
    src = ("def main():\n"          # 1
           "    a = 1\n"            # 2
           "    c = a + 1\n"        # 3
           "    d = a * 5\n"        # 4
           "    print(c, d)\n"      # 5
           "\n"
           "main()\n")
    data = edit_result(extract_fn(root, src, (3, 4), (4, 13), "pair"))
    out = data["changed_files"]["main.py"]
    tree = ast.parse(out)
    fn = find_func(tree, "pair")
    assert [a.arg for a in fn.args.args] == ["a"]
    ret = fn.body[-1]
    assert isinstance(ret, ast.Return) and isinstance(ret.value, ast.Tuple)
    assert [e.id for e in ret.value.elts] == ["c", "d"]
    main = find_func(tree, "main")
    assigns = [n for n in ast.walk(main) if isinstance(n, ast.Assign)
               and isinstance(n.value, ast.Call)
               and getattr(n.value.func, "id", None) == "pair"]
    assert len(assigns) == 1
    target = assigns[0].targets[0]
    assert isinstance(target, ast.Tuple)
    assert [e.id for e in target.elts] == ["c", "d"]
    assert run_py(out) == "2 5\n"


def test_extract_function_param_order_first_appearance(root):
    src = ("def main():\n"          # 1
           "    x = 1\n"            # 2
           "    y = 2\n"            # 3
           "    z = 3\n"            # 4
           "    print(z, x, y)\n"   # 5
           "\n"
           "main()\n")
    data = edit_result(extract_fn(root, src, (5, 4), (5, 18), "show"))
    out = data["changed_files"]["main.py"]
    fn = find_func(ast.parse(out), "show")
    assert [a.arg for a in fn.args.args] == ["z", "x", "y"]
    assert run_py(out) == "3 1 2\n"


def test_extract_function_module_level(root):
    src = ("x = 10\n"         # 1
           "y = x + 1\n"      # 2
           "z = y * 2\n"      # 3
           "print(z)\n")      # 4
    data = edit_result(extract_fn(root, src, (2, 0), (3, 9), "compute"))
    out = data["changed_files"]["main.py"]
    tree = ast.parse(out)
    fn = find_func(tree, "compute")
    # x is a module-level name defined outside the selection -> parameter
    assert [a.arg for a in fn.args.args] == ["x"]
    assert isinstance(fn.body[-1], ast.Return)
    assert fn.body[-1].value.id == "z"
    # inserted after "x = 10" and before the call
    top = tree.body
    assert isinstance(top[0], ast.Assign) and top[0].targets[0].id == "x"
    assert top[1] is fn
    assert run_py(out) == "22\n"


def test_extract_function_partial_statement(root):
    failed(extract_fn(root, FN_SRC, (4, 8), (4, 13), "calc"))


def test_extract_function_invalid_name(root):
    failed(extract_fn(root, FN_SRC, (4, 4), (5, 13), "class"))


def test_extract_function_diff(root):
    proc = extract_fn(root, FN_SRC, (4, 4), (5, 13), "calc", "--diff")
    assert proc.returncode == 0, proc.stderr.decode()
    lines = is_diff(proc.stdout.decode())
    assert any(l.startswith("+def calc(a, b):") for l in lines)
    assert "-    c = a + b" in lines


# ================================================================ errors

def errors(root, src):
    path = root / "main.py"
    path.write_text(src, encoding="utf-8")
    data = ok_json(run_sith("errors", path))
    assert list(data) == ["errors"]
    assert isinstance(data["errors"], list)
    return data["errors"]


def test_errors_clean_file(root):
    path = root / "main.py"
    path.write_text("x = 1\n", encoding="utf-8")
    proc = run_sith("errors", path)
    assert proc.returncode == 0
    assert proc.stdout.decode() == '{"errors":[]}\n'


def test_errors_reports_syntax_error(root):
    errs = errors(root, "x = 1\ndef f(:\n    pass\n")
    assert len(errs) >= 1
    e = errs[0]
    assert set(e) == {"line", "column", "until_line", "until_column", "message"}
    for k in ("line", "column", "until_line", "until_column"):
        assert isinstance(e[k], int) and not isinstance(e[k], bool)
    assert isinstance(e["message"], str) and e["message"]
    assert e["line"] == 2
    assert (e["until_line"], e["until_column"]) >= (e["line"], e["column"])


def test_errors_unclosed_paren_line(root):
    errs = errors(root, "a = 1\nb = 2\nc = (1 +\n")
    assert len(errs) >= 1
    assert any(e["line"] in (3, 4) for e in errs)


def test_errors_missing_file(root):
    proc = run_sith("errors", root / "nope.py")
    assert proc.returncode == 1
