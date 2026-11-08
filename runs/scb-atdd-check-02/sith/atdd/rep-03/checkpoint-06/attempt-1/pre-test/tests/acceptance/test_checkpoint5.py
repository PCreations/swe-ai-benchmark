"""Acceptance tests for checkpoint 5: rename, inline, extract-variable,
extract-function, errors."""
import ast
import json

import pytest

from conftest import run_sith
from test_project import write_tree


@pytest.fixture
def root(tmp_path):
    r = tmp_path / "proj"
    r.mkdir()
    return r


def col_of(text, line, needle):
    return text.split("\n")[line - 1].index(needle)


def run(root, cmd, files, target, *args):
    write_tree(root, files)
    return run_sith(cmd, root.joinpath(*target.split("/")), *args,
                    "--project", root, cwd=root.parent)


def ok_json(r):
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    assert set(data.keys()) == {"changed_files", "renames"}, data
    return data


def failed(r, msg=None):
    assert r.returncode == 1, (r.returncode, r.stdout, r.stderr)
    assert "changed_files" not in r.stdout
    assert "@@" not in r.stdout
    if msg is not None:
        assert msg in (r.stdout + r.stderr)


def norm(code):
    """Canonical form of code (ignores formatting/blank lines)."""
    return ast.unparse(ast.parse(code))


def exec_out(code):
    out = []
    ns = {"print": lambda *a: out.append(a)}
    exec(compile(code, "<t>", "exec"), ns)
    return out


# ======================================================================== rename

def test_rename_variable_in_file(root):
    src = "x = 1\nprint(x)\nx = x + 1\n"
    d = ok_json(run(root, "rename", {"m.py": src}, "m.py", 2, 6,
                    "--new-name", "total"))
    assert d["changed_files"] == {
        "m.py": "total = 1\nprint(total)\ntotal = total + 1\n"}
    assert d["renames"] == {}


def test_rename_respects_local_shadowing(root):
    src = ("def f():\n"
           "    x = 2\n"
           "    return x\n"
           "x = 1\n"
           "print(x)\n")
    d = ok_json(run(root, "rename", {"m.py": src}, "m.py", 5, 6,
                    "--new-name", "glob"))
    assert d["changed_files"] == {"m.py": (
        "def f():\n"
        "    x = 2\n"
        "    return x\n"
        "glob = 1\n"
        "print(glob)\n")}


def test_rename_parameter(root):
    src = "def f(a):\n    return a + a\n\nf(1)\n"
    d = ok_json(run(root, "rename", {"m.py": src}, "m.py", 2, 11,
                    "--new-name", "val"))
    assert d["changed_files"] == {
        "m.py": "def f(val):\n    return val + val\n\nf(1)\n"}


PROJ = {
    "helper.py": "def make():\n    return 1\n",
    "main.py": "from helper import make\nmake()\n",
    "other.py": "def make():\n    return 2\n\nmake()\n",
    "user.py": "import helper\nhelper.make()\n",
}


def test_rename_across_project_only_changed_files(root):
    d = ok_json(run(root, "rename", PROJ, "main.py", 2, 0,
                    "--new-name", "build"))
    assert d["changed_files"] == {
        "helper.py": "def build():\n    return 1\n",
        "main.py": "from helper import build\nbuild()\n",
        "user.py": "import helper\nhelper.build()\n",
    }
    assert d["renames"] == {}


def test_rename_from_definition_site(root):
    d = ok_json(run(root, "rename", PROJ, "helper.py", 1, 4,
                    "--new-name", "build"))
    assert set(d["changed_files"]) == {"helper.py", "main.py", "user.py"}
    assert d["changed_files"]["main.py"] == "from helper import build\nbuild()\n"


def test_rename_does_not_write_files(root):
    ok_json(run(root, "rename", PROJ, "main.py", 2, 0, "--new-name", "build"))
    assert (root / "main.py").read_text() == PROJ["main.py"]
    assert (root / "helper.py").read_text() == PROJ["helper.py"]


def test_rename_class_and_method(root):
    files = {
        "a.py": "class Box:\n    def size(self):\n        return 1\n",
        "b.py": "from a import Box\nb = Box()\nb.size()\n",
    }
    d = ok_json(run(root, "rename", files, "b.py", 2, 4, "--new-name", "Crate"))
    assert d["changed_files"] == {
        "a.py": "class Crate:\n    def size(self):\n        return 1\n",
        "b.py": "from a import Crate\nb = Crate()\nb.size()\n",
    }


def test_rename_module_file(root):
    files = {
        "foo.py": "def f():\n    return 1\n",
        "main.py": "import foo\nfrom foo import f\nfoo.f()\n",
    }
    d = ok_json(run(root, "rename", files, "main.py", 1, 7,
                    "--new-name", "bar"))
    assert d["renames"] == {"foo.py": "bar.py"}
    assert d["changed_files"]["main.py"] == "import bar\nfrom bar import f\nbar.f()\n"


def test_rename_package_directory(root):
    files = {
        "pkg/__init__.py": "VALUE = 1\n",
        "main.py": "from pkg import VALUE\nimport pkg\nprint(pkg.VALUE)\n",
    }
    d = ok_json(run(root, "rename", files, "main.py", 1, 5,
                    "--new-name", "newpkg"))
    assert d["renames"] == {"pkg": "newpkg"}
    assert d["changed_files"]["main.py"] == (
        "from newpkg import VALUE\nimport newpkg\nprint(newpkg.VALUE)\n")


def test_rename_diff_output(root):
    src = "x = 1\nprint(x)\n"
    r = run(root, "rename", {"m.py": src}, "m.py", 1, 0, "--new-name", "y", "--diff")
    assert r.returncode == 0, r.stderr
    with pytest.raises(ValueError):
        json.loads(r.stdout)
    lines = r.stdout.splitlines()
    assert any(l.startswith("---") and "m.py" in l for l in lines)
    assert any(l.startswith("+++") and "m.py" in l for l in lines)
    assert any(l.startswith("@@") for l in lines)
    assert "-x = 1" in lines
    assert "+y = 1" in lines
    assert "-print(x)" in lines
    assert "+print(y)" in lines


def test_rename_diff_excludes_unchanged_files(root):
    r = run(root, "rename", PROJ, "main.py", 2, 0, "--new-name", "build", "--diff")
    assert r.returncode == 0, r.stderr
    assert "other.py" not in r.stdout
    assert "user.py" in r.stdout
    assert "+from helper import build" in r.stdout.splitlines()


@pytest.mark.parametrize("bad", ["1abc", "a-b", "", "has space"])
def test_rename_invalid_identifier(root, bad):
    failed(run(root, "rename", {"m.py": "x = 1\nprint(x)\n"}, "m.py", 1, 0,
               "--new-name", bad))


def test_rename_cursor_not_on_name(root):
    src = "x = 1\nprint(x)\n"
    failed(run(root, "rename", {"m.py": src}, "m.py", 1, 4, "--new-name", "y"))


def test_rename_collision(root):
    src = "x = 1\ny = 2\nprint(x, y)\n"
    r = run(root, "rename", {"m.py": src}, "m.py", 1, 0, "--new-name", "y")
    failed(r)
    assert (r.stdout + r.stderr).strip()


# ======================================================================== inline

def test_inline_simple(root):
    src = "x = 5\nprint(x)\n"
    d = ok_json(run(root, "inline", {"m.py": src}, "m.py", 2, 6))
    assert d["changed_files"] == {"m.py": "print(5)\n"}
    assert d["renames"] == {}


def test_inline_from_definition_multiple_refs(root):
    src = "a = 2\nx = a * 3\nprint(x)\nprint(x + 1)\n"
    d = ok_json(run(root, "inline", {"m.py": src}, "m.py", 2, 0))
    out = d["changed_files"]["m.py"]
    assert "x" not in out
    assert norm(out) == norm("a = 2\nprint(a * 3)\nprint(a * 3 + 1)\n")
    assert exec_out(out) == exec_out(src)


def test_inline_adds_parens_for_precedence(root):
    src = "a = 1\nb = 2\nx = a + b\ny = x * 2\nprint(y)\n"
    d = ok_json(run(root, "inline", {"m.py": src}, "m.py", 4, 4))
    out = d["changed_files"]["m.py"]
    assert norm(out) == norm("a = 1\nb = 2\ny = (a + b) * 2\nprint(y)\n")
    assert exec_out(out) == [(6,)]


def test_inline_parens_for_right_operand(root):
    src = "x = 3 - 1\nprint(10 - x)\n"
    d = ok_json(run(root, "inline", {"m.py": src}, "m.py", 2, 11))
    out = d["changed_files"]["m.py"]
    assert exec_out(out) == [(8,)]
    assert norm(out) == norm("print(10 - (3 - 1))\n")


def test_inline_in_function(root):
    src = ("def f(n):\n"
           "    m = n + 1\n"
           "    return m * m\n"
           "print(f(2))\n")
    d = ok_json(run(root, "inline", {"m.py": src}, "m.py", 3, 11))
    out = d["changed_files"]["m.py"]
    assert norm(out) == norm("def f(n):\n    return (n + 1) * (n + 1)\nprint(f(2))\n")
    assert exec_out(out) == [(9,)]


def test_inline_diff(root):
    src = "x = 5\nprint(x)\n"
    r = run(root, "inline", {"m.py": src}, "m.py", 2, 6, "--diff")
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    assert "-x = 5" in lines
    assert "-print(x)" in lines
    assert "+print(5)" in lines


def test_inline_function_rejected(root):
    src = "def f():\n    return 1\nprint(f())\n"
    failed(run(root, "inline", {"m.py": src}, "m.py", 3, 6),
           "cannot inline a function/class definition")


def test_inline_class_rejected(root):
    src = "class K:\n    pass\nk = K()\n"
    failed(run(root, "inline", {"m.py": src}, "m.py", 3, 4),
           "cannot inline a function/class definition")


def test_inline_unused_rejected(root):
    src = "x = 5\nprint(1)\n"
    failed(run(root, "inline", {"m.py": src}, "m.py", 1, 0),
           "name has no references to inline")


def test_inline_cursor_not_on_name(root):
    failed(run(root, "inline", {"m.py": "x = 5\nprint(x)\n"}, "m.py", 1, 4))


# ======================================================================== extract-variable

def test_extract_variable_module_level(root):
    src = "x = foo(1 + 2)\n"
    s = col_of(src, 1, "1")
    d = ok_json(run(root, "extract-variable", {"m.py": src}, "m.py", 1, s,
                    "--until", f"1:{s + 5}", "--name", "total"))
    assert d["changed_files"] == {"m.py": "total = 1 + 2\nx = foo(total)\n"}
    assert d["renames"] == {}


def test_extract_variable_indented(root):
    src = ("def f(a, b):\n"
           "    if a:\n"
           "        return (a * b) + 1\n"
           "    return 0\n")
    line = src.split("\n")[2]
    s = line.index("a * b")
    d = ok_json(run(root, "extract-variable", {"m.py": src}, "m.py", 3, s,
                    "--until", f"3:{s + 5}", "--name", "prod"))
    out = d["changed_files"]["m.py"]
    assert out.split("\n")[2] == "        prod = a * b"
    assert norm(out) == norm("def f(a, b):\n"
                             "    if a:\n"
                             "        prod = a * b\n"
                             "        return prod + 1\n"
                             "    return 0\n")


def test_extract_variable_multiline_statement(root):
    src = ("result = compute(\n"
           "    alpha + beta,\n"
           "    gamma)\n")
    s = col_of(src, 2, "alpha")
    e = col_of(src, 2, ",")
    d = ok_json(run(root, "extract-variable", {"m.py": src}, "m.py", 2, s,
                    "--until", f"2:{e}", "--name", "ab"))
    out = d["changed_files"]["m.py"]
    assert out.startswith("ab = alpha + beta\nresult = compute(")
    assert norm(out) == norm("ab = alpha + beta\nresult = compute(ab, gamma)\n")


def test_extract_variable_diff(root):
    src = "x = foo(1 + 2)\n"
    s = col_of(src, 1, "1")
    r = run(root, "extract-variable", {"m.py": src}, "m.py", 1, s,
            "--until", f"1:{s + 5}", "--name", "total", "--diff")
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    assert "-x = foo(1 + 2)" in lines
    assert "+total = 1 + 2" in lines
    assert "+x = foo(total)" in lines


def test_extract_variable_partial_selection(root):
    src = "x = foo(1 + 2)\n"
    s = col_of(src, 1, "foo")
    failed(run(root, "extract-variable", {"m.py": src}, "m.py", 1, s,
               "--until", f"1:{s + 5}", "--name", "v"),
           "selection is not a complete expression")


def test_extract_variable_invalid_name(root):
    src = "x = foo(1 + 2)\n"
    s = col_of(src, 1, "1")
    failed(run(root, "extract-variable", {"m.py": src}, "m.py", 1, s,
               "--until", f"1:{s + 5}", "--name", "2bad"))


# ======================================================================== extract-function

def find_def(tree, name):
    for i, node in enumerate(tree.body):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return i, node
    raise AssertionError(f"no top-level def {name}")


FN_SRC = ("def main():\n"          # 1
          "    a = 1\n"            # 2
          "    b = a + 2\n"        # 3
          "    c = b * 2\n"        # 4
          "    print(c)\n"         # 5
          "\n"
          "main()\n")


def test_extract_function_single_return(root):
    d = ok_json(run(root, "extract-function", {"m.py": FN_SRC}, "m.py", 3, 4,
                    "--until", "4:13", "--name", "helper"))
    out = d["changed_files"]["m.py"]
    tree = ast.parse(out)
    hi, helper = find_def(tree, "helper")
    mi, main = find_def(tree, "main")
    assert hi < mi
    assert [a.arg for a in helper.args.args] == ["a"]
    assert ast.unparse(helper.body[-1]) == "return c"
    assert [ast.unparse(s) for s in main.body] == [
        "a = 1", "c = helper(a)", "print(c)"]
    assert exec_out(out) == exec_out(FN_SRC) == [(6,)]


def test_extract_function_multiple_returns(root):
    src = ("def main():\n"           # 1
           "    a = 1\n"             # 2
           "    q = 5\n"             # 3
           "    b = a + q\n"         # 4
           "    c = q * 2\n"         # 5
           "    print(b, c)\n"       # 6
           "\n"
           "main()\n")
    d = ok_json(run(root, "extract-function", {"m.py": src}, "m.py", 4, 4,
                    "--until", "5:13", "--name", "calc"))
    out = d["changed_files"]["m.py"]
    tree = ast.parse(out)
    _, calc = find_def(tree, "calc")
    _, main = find_def(tree, "main")
    assert [a.arg for a in calc.args.args] == ["a", "q"]
    assert ast.unparse(calc.body[-1]) in ("return (b, c)", "return b, c")
    assert [ast.unparse(s) for s in main.body] == [
        "a = 1", "q = 5", "b, c = calc(a, q)", "print(b, c)"]
    assert exec_out(out) == [(6, 10)]


def test_extract_function_param_order_first_appearance(root):
    src = ("def main(x, y):\n"
           "    z = y - x\n"
           "    print(z)\n"
           "\n"
           "main(1, 5)\n")
    d = ok_json(run(root, "extract-function", {"m.py": src}, "m.py", 2, 4,
                    "--until", "3:12", "--name", "work"))
    out = d["changed_files"]["m.py"]
    _, work = find_def(ast.parse(out), "work")
    assert [a.arg for a in work.args.args] == ["y", "x"]
    assert exec_out(out) == [(4,)]


def test_extract_function_inserted_at_enclosing_indent(root):
    src = ("class K:\n"
           "    def m(self, a):\n"
           "        b = a + 1\n"
           "        return b\n"
           "\n"
           "print(K().m(1))\n")
    d = ok_json(run(root, "extract-function", {"m.py": src}, "m.py", 3, 8,
                    "--until", "3:17", "--name", "inc"))
    out = d["changed_files"]["m.py"]
    assert "    def inc(a):" in out.split("\n")
    assert out.index("def inc(") < out.index("def m(")
    assert exec_out(out) == [(2,)]


def test_extract_function_module_level(root):
    src = ("x = 1\n"          # 1
           "y = x + 1\n"      # 2
           "z = y * 2\n"      # 3
           "print(z)\n")      # 4
    d = ok_json(run(root, "extract-function", {"m.py": src}, "m.py", 2, 0,
                    "--until", "3:9", "--name", "step"))
    out = d["changed_files"]["m.py"]
    tree = ast.parse(out)
    si, step = find_def(tree, "step")
    assert ast.unparse(tree.body[0]) == "x = 1"
    assert si == 1
    assert [a.arg for a in step.args.args] == ["x"]
    assert ast.unparse(step.body[-1]) == "return z"
    assert [ast.unparse(s) for s in tree.body[si + 1:]] == ["z = step(x)", "print(z)"]
    assert exec_out(out) == [(4,)]


def test_extract_function_no_return_value(root):
    src = ("def main():\n"
           "    a = 3\n"
           "    print(a)\n"
           "\n"
           "main()\n")
    d = ok_json(run(root, "extract-function", {"m.py": src}, "m.py", 3, 4,
                    "--until", "3:12", "--name", "show"))
    out = d["changed_files"]["m.py"]
    _, main = find_def(ast.parse(out), "main")
    assert [ast.unparse(s) for s in main.body] == ["a = 3", "show(a)"]
    assert exec_out(out) == [(3,)]


def test_extract_function_diff(root):
    r = run(root, "extract-function", {"m.py": FN_SRC}, "m.py", 3, 4,
            "--until", "4:13", "--name", "helper", "--diff")
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    assert any(l.startswith("@@") for l in lines)
    assert any(l.startswith("+") and "def helper(a):" in l for l in lines)
    assert "-    b = a + 2" in lines


def test_extract_function_partial_statement(root):
    failed(run(root, "extract-function", {"m.py": FN_SRC}, "m.py", 3, 8,
               "--until", "3:13", "--name", "helper"))


def test_extract_function_invalid_name(root):
    failed(run(root, "extract-function", {"m.py": FN_SRC}, "m.py", 3, 4,
               "--until", "4:13", "--name", "not-valid"))


# ======================================================================== errors

def errors(root, src):
    write_tree(root, {"m.py": src})
    r = run_sith("errors", root / "m.py", cwd=root)
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    assert set(data.keys()) == {"errors"}
    for e in data["errors"]:
        assert set(e.keys()) == {"line", "column", "until_line",
                                 "until_column", "message"}
        assert all(isinstance(e[k], int) for k in
                   ("line", "column", "until_line", "until_column"))
        assert isinstance(e["message"], str) and e["message"]
        assert (e["until_line"], e["until_column"]) >= (e["line"], e["column"])
    return data["errors"]


def test_errors_clean_file(root):
    assert errors(root, "x = 1\ndef f():\n    return x\n") == []


def test_errors_clean_file_exact_output(root):
    write_tree(root, {"m.py": "x = 1\n"})
    r = run_sith("errors", root / "m.py", cwd=root)
    assert r.returncode == 0
    assert json.loads(r.stdout) == {"errors": []}


def test_errors_reports_syntax_error_location(root):
    errs = errors(root, "x = 1\ny = = 2\nz = 3\n")
    assert len(errs) >= 1
    assert errs[0]["line"] == 2


def test_errors_unclosed_paren(root):
    errs = errors(root, "a = 1\nprint(a\n")
    assert len(errs) >= 1
    assert errs[0]["line"] in (2, 3)


def test_errors_bad_indent(root):
    errs = errors(root, "def f():\nreturn 1\n")
    assert len(errs) >= 1
    assert errs[0]["line"] == 2


def test_errors_missing_file(root):
    r = run_sith("errors", root / "nope.py", cwd=root)
    assert r.returncode == 1
