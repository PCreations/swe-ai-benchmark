"""Acceptance tests for checkpoint 5: rename, inline, extract-variable,
extract-function and errors."""
import ast
import json
import subprocess
import sys
import textwrap

import pytest

from conftest import MARK, run_sith


class Proj:
    def __init__(self, root):
        self.root = root

    def write(self, rel, content=""):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(content), encoding="utf-8")
        return p

    def prepare(self, rel, source):
        source = textwrap.dedent(source)
        assert source.count(MARK) == 1
        idx = source.index(MARK)
        before = source[:idx]
        line = before.count("\n") + 1
        col = len(before) - (before.rfind("\n") + 1)
        path = self.write(rel, source.replace(MARK, ""))
        return path, line, col

    def run(self, cmd, path, line, col, *extra):
        return run_sith(cmd, path, line, col, *extra, "--project", self.root)


def ok_json(proc):
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    data = json.loads(proc.stdout.decode("utf-8"))
    assert isinstance(data, dict)
    return data


def edit_result(proc):
    data = ok_json(proc)
    assert set(data.keys()) == {"changed_files", "renames"}, data
    assert isinstance(data["changed_files"], dict)
    assert isinstance(data["renames"], dict)
    return data


def fails(proc, message=None):
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert proc.stdout.strip() == b"", proc.stdout
    if message is not None:
        assert message in proc.stderr.decode(errors="replace"), proc.stderr


def exec_output(tmp_path, source, name="prog_check.py"):
    d = tmp_path / "_exec"
    d.mkdir(exist_ok=True)
    p = d / name
    p.write_text(source, encoding="utf-8")
    proc = subprocess.run([sys.executable, str(p)], capture_output=True, cwd=str(d), timeout=60)
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    return proc.stdout.decode()


@pytest.fixture
def proj(tmp_path):
    return Proj(tmp_path)


# =================================================================== rename

def test_rename_module_variable_in_file(proj):
    path, line, col = proj.prepare("main.py", """\
        <|>count = 1
        print(count)
        count += 2
        """)
    data = edit_result(proj.run("rename", path, line, col, "--new-name", "total"))
    assert data["changed_files"] == {"main.py": "total = 1\nprint(total)\ntotal += 2\n"}
    assert data["renames"] == {}


def test_rename_from_usage_site(proj):
    path, line, col = proj.prepare("main.py", """\
        count = 1
        print(<|>count)
        """)
    data = edit_result(proj.run("rename", path, line, col, "--new-name", "total"))
    assert data["changed_files"] == {"main.py": "total = 1\nprint(total)\n"}


def test_rename_local_does_not_touch_shadowed_global(proj):
    path, line, col = proj.prepare("main.py", """\
        x = 1

        def f():
            <|>x = 2
            return x

        print(x)
        """)
    data = edit_result(proj.run("rename", path, line, col, "--new-name", "y"))
    assert data["changed_files"] == {
        "main.py": "x = 1\n\ndef f():\n    y = 2\n    return y\n\nprint(x)\n"
    }


def test_rename_function_across_project(proj):
    proj.write("a.py", "def helper():\n    return 1\n")
    proj.write("c.py", "def helper():\n    return 2\n")
    proj.write("d.py", "x = 1\n")
    path, line, col = proj.prepare("b.py", """\
        from a import helper
        <|>helper()
        """)
    data = edit_result(proj.run("rename", path, line, col, "--new-name", "assist"))
    assert data["changed_files"] == {
        "a.py": "def assist():\n    return 1\n",
        "b.py": "from a import assist\nassist()\n",
    }
    assert data["renames"] == {}


def test_rename_function_parameter(proj):
    path, line, col = proj.prepare("main.py", """\
        def area(<|>w, h):
            return w * h
        """)
    data = edit_result(proj.run("rename", path, line, col, "--new-name", "width"))
    assert data["changed_files"] == {"main.py": "def area(width, h):\n    return width * h\n"}


def test_rename_module_file(proj):
    proj.write("utils.py", "def helper():\n    return 1\n")
    proj.write("other.py", "from utils import helper\nhelper()\n")
    path, line, col = proj.prepare("main.py", """\
        import <|>utils
        utils.helper()
        """)
    data = edit_result(proj.run("rename", path, line, col, "--new-name", "tools"))
    assert data["renames"] == {"utils.py": "tools.py"}
    changed = data["changed_files"]
    assert changed["main.py"] == "import tools\ntools.helper()\n"
    assert changed["other.py"] == "from tools import helper\nhelper()\n"
    # utils.py content is unchanged, so it is not a changed file
    assert "utils.py" not in changed


def test_rename_package_directory(proj):
    proj.write("pkg/__init__.py", "")
    proj.write("pkg/mod.py", "VALUE = 1\n")
    path, line, col = proj.prepare("main.py", """\
        from <|>pkg.mod import VALUE
        print(VALUE)
        """)
    data = edit_result(proj.run("rename", path, line, col, "--new-name", "lib"))
    assert data["renames"] == {"pkg": "lib"}
    assert data["changed_files"]["main.py"] == "from lib.mod import VALUE\nprint(VALUE)\n"


def test_rename_diff_output(proj):
    path, line, col = proj.prepare("main.py", """\
        <|>count = 1
        print(count)
        """)
    proc = proj.run("rename", path, line, col, "--new-name", "total", "--diff")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout.decode()
    with pytest.raises(ValueError):
        json.loads(out)
    lines = out.splitlines()
    assert any(l.startswith("---") and "main.py" in l for l in lines), out
    assert any(l.startswith("+++") and "main.py" in l for l in lines), out
    assert any(l.startswith("@@") for l in lines), out
    assert "-count = 1" in lines
    assert "+total = 1" in lines
    assert "-print(count)" in lines
    assert "+print(total)" in lines


def test_rename_diff_only_changed_files(proj):
    proj.write("other.py", "y = 1\n")
    path, line, col = proj.prepare("main.py", "<|>count = 1\n")
    proc = proj.run("rename", path, line, col, "--new-name", "total", "--diff")
    assert proc.returncode == 0, proc.stderr
    assert "other.py" not in proc.stdout.decode()


@pytest.mark.parametrize("bad", ["1abc", "foo-bar", "has space", ""])
def test_rename_invalid_identifier(proj, bad):
    path, line, col = proj.prepare("main.py", "<|>count = 1\nprint(count)\n")
    fails(proj.run("rename", path, line, col, "--new-name", bad))


def test_rename_cursor_not_on_name(proj):
    path, line, col = proj.prepare("main.py", "count = <|>1\nprint(count)\n")
    fails(proj.run("rename", path, line, col, "--new-name", "total"))


def test_rename_cursor_on_whitespace(proj):
    path, line, col = proj.prepare("main.py", "count = 1\n<|>\nprint(count)\n")
    fails(proj.run("rename", path, line, col, "--new-name", "total"))


def test_rename_collision_exits_1(proj):
    path, line, col = proj.prepare("main.py", """\
        <|>alpha = 1
        beta = 2
        print(alpha, beta)
        """)
    proc = proj.run("rename", path, line, col, "--new-name", "beta")
    fails(proc)
    assert proc.stderr.strip()


def test_rename_does_not_write_invalid_output_on_failure(proj):
    path, line, col = proj.prepare("main.py", "<|>count = 1\n")
    fails(proj.run("rename", path, line, col, "--new-name", "9x", "--diff"))


# =================================================================== inline

def test_inline_simple_constant(proj):
    path, line, col = proj.prepare("main.py", """\
        <|>x = 5
        print(x + 1)
        """)
    data = edit_result(proj.run("inline", path, line, col))
    assert data["changed_files"] == {"main.py": "print(5 + 1)\n"}
    assert data["renames"] == {}


def test_inline_from_reference_site(proj):
    path, line, col = proj.prepare("main.py", """\
        x = 5
        print(<|>x + 1)
        """)
    data = edit_result(proj.run("inline", path, line, col))
    assert data["changed_files"] == {"main.py": "print(5 + 1)\n"}


def test_inline_multiple_references(proj):
    path, line, col = proj.prepare("main.py", """\
        <|>name = "hi"
        print(name)
        print(name.upper())
        """)
    data = edit_result(proj.run("inline", path, line, col))
    assert data["changed_files"] == {"main.py": 'print("hi")\nprint("hi".upper())\n'}


def test_inline_adds_parentheses_for_precedence(proj, tmp_path):
    path, line, col = proj.prepare("main.py", """\
        a = 2
        b = 3
        <|>x = a + b
        print(x * 4)
        """)
    data = edit_result(proj.run("inline", path, line, col))
    new = data["changed_files"]["main.py"]
    assert "(a + b) * 4" in new
    assert "x" not in new
    assert exec_output(tmp_path, new) == "20\n"


def test_inline_parentheses_for_attribute_access(proj, tmp_path):
    path, line, col = proj.prepare("main.py", """\
        <|>x = 1 + 2
        print(x.bit_length())
        """)
    data = edit_result(proj.run("inline", path, line, col))
    new = data["changed_files"]["main.py"]
    assert "(1 + 2).bit_length()" in new
    assert exec_output(tmp_path, new) == "2\n"


def test_inline_parentheses_for_right_operand_subtraction(proj, tmp_path):
    path, line, col = proj.prepare("main.py", """\
        <|>x = 3 - 1
        print(10 - x)
        """)
    data = edit_result(proj.run("inline", path, line, col))
    new = data["changed_files"]["main.py"]
    assert exec_output(tmp_path, new) == "8\n"
    assert "x" not in new


def test_inline_inside_function(proj, tmp_path):
    path, line, col = proj.prepare("main.py", """\
        def f(a, b):
            <|>s = a - b
            return -s

        print(f(5, 2))
        """)
    data = edit_result(proj.run("inline", path, line, col))
    new = data["changed_files"]["main.py"]
    assert exec_output(tmp_path, new) == "-3\n"
    tree = ast.parse(new)
    func = tree.body[0]
    assert len(func.body) == 1 and isinstance(func.body[0], ast.Return)


def test_inline_diff_output(proj):
    path, line, col = proj.prepare("main.py", "<|>x = 5\nprint(x)\n")
    proc = proj.run("inline", path, line, col, "--diff")
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.decode().splitlines()
    assert any(l.startswith("---") and "main.py" in l for l in lines)
    assert "-x = 5" in lines
    assert "-print(x)" in lines
    assert "+print(5)" in lines


def test_inline_function_definition_rejected(proj):
    path, line, col = proj.prepare("main.py", """\
        def <|>f():
            return 1
        print(f())
        """)
    fails(proj.run("inline", path, line, col), "cannot inline a function/class definition")


def test_inline_class_definition_rejected(proj):
    path, line, col = proj.prepare("main.py", """\
        class <|>C:
            pass
        print(C())
        """)
    fails(proj.run("inline", path, line, col), "cannot inline a function/class definition")


def test_inline_unused_name_rejected(proj):
    path, line, col = proj.prepare("main.py", "<|>x = 5\nprint(1)\n")
    fails(proj.run("inline", path, line, col), "name has no references to inline")


def test_inline_cursor_not_on_name(proj):
    path, line, col = proj.prepare("main.py", "x = <|>5\nprint(x)\n")
    fails(proj.run("inline", path, line, col))


# ========================================================= extract-variable

def test_extract_variable_module_level(proj):
    src = "result = max(a + b, c)\n"
    path = proj.write("main.py", src)
    data = edit_result(proj.run("extract-variable", path, 1, 13,
                                "--until", "1:18", "--name", "total"))
    assert data["changed_files"] == {"main.py": "total = a + b\nresult = max(total, c)\n"}
    assert data["renames"] == {}


def test_extract_variable_in_function_keeps_indentation(proj):
    src = "def f(a, b, c):\n    x = 1\n    return max(a * b, c)\n"
    path = proj.write("main.py", src)
    data = edit_result(proj.run("extract-variable", path, 3, 15,
                                "--until", "3:20", "--name", "prod"))
    assert data["changed_files"] == {
        "main.py": "def f(a, b, c):\n    x = 1\n    prod = a * b\n    return max(prod, c)\n"
    }


def test_extract_variable_whole_call(proj):
    src = "print(len(items) + 1)\n"
    path = proj.write("main.py", src)
    data = edit_result(proj.run("extract-variable", path, 1, 6,
                                "--until", "1:16", "--name", "n"))
    assert data["changed_files"] == {"main.py": "n = len(items)\nprint(n + 1)\n"}


def test_extract_variable_multiline_statement_inserts_before_statement(proj, tmp_path):
    src = "a = 2\nb = 3\nvalue = max(\n    a * b,\n    1,\n)\nprint(value)\n"
    path = proj.write("main.py", src)
    data = edit_result(proj.run("extract-variable", path, 4, 4,
                                "--until", "4:9", "--name", "prod"))
    new = data["changed_files"]["main.py"]
    assert new.splitlines()[:4] == ["a = 2", "b = 3", "prod = a * b", "value = max("]
    assert "    prod,\n" in new
    assert exec_output(tmp_path, new) == "6\n"


def test_extract_variable_partial_expression_rejected(proj):
    src = "result = max(a + b, c)\n"
    path = proj.write("main.py", src)
    fails(proj.run("extract-variable", path, 1, 9, "--until", "1:15", "--name", "v"),
          "selection is not a complete expression")


def test_extract_variable_partial_binop_rejected(proj):
    src = "result = a + b * c\n"
    path = proj.write("main.py", src)
    # selects "a + b" which is not a node: b binds to "b * c"
    fails(proj.run("extract-variable", path, 1, 9, "--until", "1:14", "--name", "v"),
          "selection is not a complete expression")


@pytest.mark.parametrize("bad", ["1v", "a-b"])
def test_extract_variable_invalid_name(proj, bad):
    path = proj.write("main.py", "result = max(a + b, c)\n")
    fails(proj.run("extract-variable", path, 1, 13, "--until", "1:18", "--name", bad))


def test_extract_variable_diff_output(proj):
    path = proj.write("main.py", "result = max(a + b, c)\n")
    proc = proj.run("extract-variable", path, 1, 13, "--until", "1:18",
                    "--name", "total", "--diff")
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.decode().splitlines()
    assert any(l.startswith("+++") and "main.py" in l for l in lines)
    assert "-result = max(a + b, c)" in lines
    assert "+total = a + b" in lines
    assert "+result = max(total, c)" in lines


# ========================================================= extract-function

def _func(tree, name):
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError("function %s not found at module level" % name)


def test_extract_function_params_and_tuple_return(proj, tmp_path):
    src = (
        "def main():\n"
        "    a = 1\n"
        "    b = 2\n"
        "    c = a + b\n"
        "    d = c * 2\n"
        "    print(c, d)\n"
        "\n"
        "main()\n"
    )
    path = proj.write("main.py", src)
    data = edit_result(proj.run("extract-function", path, 4, 0,
                                "--until", "5:13", "--name", "calc"))
    assert set(data["changed_files"]) == {"main.py"}
    new = data["changed_files"]["main.py"]
    assert exec_output(tmp_path, new) == "3 6\n"
    tree = ast.parse(new)
    names = [n.name for n in tree.body if isinstance(n, ast.FunctionDef)]
    assert names == ["calc", "main"]
    calc = _func(tree, "calc")
    assert [a.arg for a in calc.args.args] == ["a", "b"]
    ret = calc.body[-1]
    assert isinstance(ret, ast.Return) and isinstance(ret.value, ast.Tuple)
    assert [e.id for e in ret.value.elts] == ["c", "d"]
    assert "    c, d = calc(a, b)\n" in new
    assert "def calc(a, b):\n    c = a + b\n    d = c * 2\n    return c, d\n" in new


def test_extract_function_single_return_value(proj, tmp_path):
    src = (
        "def main(x):\n"
        "    y = x * 2\n"
        "    z = y + 1\n"
        "    return z\n"
        "\n"
        "print(main(4))\n"
    )
    path = proj.write("main.py", src)
    data = edit_result(proj.run("extract-function", path, 2, 0,
                                "--until", "3:13", "--name", "step"))
    new = data["changed_files"]["main.py"]
    assert exec_output(tmp_path, new) == "9\n"
    tree = ast.parse(new)
    step = _func(tree, "step")
    assert [a.arg for a in step.args.args] == ["x"]
    ret = step.body[-1]
    assert isinstance(ret, ast.Return) and isinstance(ret.value, ast.Name)
    assert ret.value.id == "z"
    assert "    z = step(x)\n" in new


def test_extract_function_no_return_value(proj, tmp_path):
    src = (
        "def main(msg, n):\n"
        "    print(msg)\n"
        "    print(n)\n"
        "    return None\n"
        "\n"
        "main('a', 1)\n"
    )
    path = proj.write("main.py", src)
    data = edit_result(proj.run("extract-function", path, 2, 0,
                                "--until", "3:12", "--name", "show"))
    new = data["changed_files"]["main.py"]
    assert exec_output(tmp_path, new) == "a\n1\n"
    tree = ast.parse(new)
    show = _func(tree, "show")
    assert [a.arg for a in show.args.args] == ["msg", "n"]
    assert not any(isinstance(s, ast.Return) and s.value is not None for s in show.body)
    assert "    show(msg, n)\n" in new


def test_extract_function_params_ordered_by_first_appearance(proj, tmp_path):
    src = (
        "def main():\n"
        "    p = 1\n"
        "    q = 2\n"
        "    r = 3\n"
        "    print(r, p, q)\n"
        "\n"
        "main()\n"
    )
    path = proj.write("main.py", src)
    data = edit_result(proj.run("extract-function", path, 5, 0,
                                "--until", "5:18", "--name", "out"))
    new = data["changed_files"]["main.py"]
    tree = ast.parse(new)
    assert [a.arg for a in _func(tree, "out").args.args] == ["r", "p", "q"]
    assert "    out(r, p, q)\n" in new
    assert exec_output(tmp_path, new) == "3 1 2\n"


def test_extract_function_inside_method_indentation(proj, tmp_path):
    src = (
        "class K:\n"
        "    def run(self, v):\n"
        "        w = v + 1\n"
        "        return w\n"
        "\n"
        "print(K().run(1))\n"
    )
    path = proj.write("main.py", src)
    data = edit_result(proj.run("extract-function", path, 3, 0,
                                "--until", "3:17", "--name", "bump"))
    new = data["changed_files"]["main.py"]
    # inserted before the enclosing function, at that function's indentation
    lines = new.splitlines()
    def_idx = next(i for i, l in enumerate(lines) if "def bump(" in l)
    run_idx = next(i for i, l in enumerate(lines) if "def run(" in l)
    assert def_idx < run_idx
    assert lines[def_idx].startswith("    def bump(")
    assert compile(new, "main.py", "exec")


def test_extract_function_module_level(proj, tmp_path):
    src = (
        "x = 10\n"
        "y = x * 2\n"
        "z = y + 1\n"
        "print(z)\n"
    )
    path = proj.write("main.py", src)
    data = edit_result(proj.run("extract-function", path, 2, 0,
                                "--until", "3:9", "--name", "compute"))
    new = data["changed_files"]["main.py"]
    assert exec_output(tmp_path, new) == "21\n"
    tree = ast.parse(new)
    # function inserted immediately before the first selected line
    assert isinstance(tree.body[0], ast.Assign)
    assert isinstance(tree.body[1], ast.FunctionDef) and tree.body[1].name == "compute"
    compute = tree.body[1]
    # module-level name read in selection becomes a parameter
    assert [a.arg for a in compute.args.args] == ["x"]
    ret = compute.body[-1]
    assert isinstance(ret, ast.Return) and isinstance(ret.value, ast.Name)
    assert ret.value.id == "z"
    assert "z = compute(x)\n" in new
    assert new.startswith("x = 10\n")


def test_extract_function_partial_statement_rejected(proj):
    src = "def main():\n    a = 1\n    b = a + 2\n    return b\n"
    path = proj.write("main.py", src)
    fails(proj.run("extract-function", path, 3, 8, "--until", "3:13", "--name", "g"))


@pytest.mark.parametrize("bad", ["2fn", "my-fn"])
def test_extract_function_invalid_name(proj, bad):
    src = "def main():\n    a = 1\n    print(a)\n"
    path = proj.write("main.py", src)
    fails(proj.run("extract-function", path, 3, 0, "--until", "3:12", "--name", bad))


def test_extract_function_diff_output(proj):
    src = "def main():\n    a = 1\n    print(a)\n"
    path = proj.write("main.py", src)
    proc = proj.run("extract-function", path, 3, 0, "--until", "3:12",
                    "--name", "show", "--diff")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout.decode()
    lines = out.splitlines()
    with pytest.raises(ValueError):
        json.loads(out)
    assert any(l.startswith("---") and "main.py" in l for l in lines)
    assert any(l.startswith("+") and "def show(a):" in l for l in lines)
    assert "+    show(a)" in lines


# =================================================================== errors

def errors_of(path):
    data = ok_json(run_sith("errors", path))
    assert set(data.keys()) == {"errors"}
    for e in data["errors"]:
        assert set(e.keys()) == {"line", "column", "until_line", "until_column", "message"}, e
        assert isinstance(e["message"], str) and e["message"]
        assert (e["until_line"], e["until_column"]) >= (e["line"], e["column"])
    return data["errors"]


def test_errors_clean_file(tmp_path):
    p = tmp_path / "ok.py"
    p.write_text("def f(x):\n    return x + 1\n", encoding="utf-8")
    proc = run_sith("errors", p)
    assert proc.returncode == 0
    assert proc.stdout.decode() == '{"errors":[]}\n'


def test_errors_missing_colon(tmp_path):
    p = tmp_path / "bad.py"
    p.write_text("x = 1\nif x\n    pass\n", encoding="utf-8")
    errs = errors_of(p)
    assert errs
    assert errs[0]["line"] == 2


def test_errors_bad_def(tmp_path):
    p = tmp_path / "bad.py"
    p.write_text("a = 1\nb = 2\ndef f(:\n    pass\n", encoding="utf-8")
    errs = errors_of(p)
    assert errs
    assert errs[0]["line"] == 3
    assert 0 <= errs[0]["column"] <= 7


def test_errors_unclosed_paren_still_exit_0(tmp_path):
    p = tmp_path / "bad.py"
    p.write_text("print((1, 2)\n", encoding="utf-8")
    proc = run_sith("errors", p)
    assert proc.returncode == 0
    assert json.loads(proc.stdout)["errors"]


def test_errors_missing_file(tmp_path):
    proc = run_sith("errors", tmp_path / "nope.py")
    assert proc.returncode == 1
    assert proc.stderr.strip()
