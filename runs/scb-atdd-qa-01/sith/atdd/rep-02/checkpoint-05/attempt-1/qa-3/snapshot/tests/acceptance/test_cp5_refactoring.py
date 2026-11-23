"""Acceptance tests for checkpoint 5: refactorings (`rename`, `inline`,
`extract-variable`, `extract-function`) and `errors`."""

import json
import re
import subprocess
import sys

import pytest

from conftest import run_sith


class Project:
    def __init__(self, base):
        self.root = base / "proj"
        self.root.mkdir()
        self.base = base

    def write(self, files):
        for rel, content in files.items():
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")

    def raw(self, cmd, rel, line, col, *extra):
        args = [cmd, str(self.root / rel), str(line), str(col), *extra,
                "--project", str(self.root)]
        return run_sith(args, self.base)

    def ok(self, cmd, rel, line, col, *extra):
        res = self.raw(cmd, rel, line, col, *extra)
        assert res.returncode == 0, f"exit {res.returncode}, stderr: {res.stderr}"
        data = json.loads(res.stdout)
        assert "changed_files" in data
        return data

    def fail(self, cmd, rel, line, col, *extra, message=None):
        res = self.raw(cmd, rel, line, col, *extra)
        assert res.returncode == 1, (res.returncode, res.stdout, res.stderr)
        assert "changed_files" not in res.stdout
        if message is not None:
            assert message in (res.stderr + res.stdout)
        return res


@pytest.fixture
def proj(tmp_path):
    return Project(tmp_path)


def run_python(code, tmp_path):
    p = tmp_path / "_exec_check.py"
    p.write_text(code, encoding="utf-8")
    out = subprocess.run([sys.executable, str(p)], capture_output=True,
                         text=True, timeout=30, cwd=str(tmp_path))
    assert out.returncode == 0, out.stderr
    return out.stdout


# ---------------------------------------------------------------- rename


def test_rename_cross_file_function(proj):
    proj.write({
        "helper.py": "def greet():\n    return 'hi'\n",
        "main.py": "from helper import greet\n\nprint(greet())\n",
        "other.py": "x = 1\n",
    })
    data = proj.ok("rename", "main.py", 3, 6, "--new-name", "hello")
    assert data["changed_files"] == {
        "helper.py": "def hello():\n    return 'hi'\n",
        "main.py": "from helper import hello\n\nprint(hello())\n",
    }
    assert data["renames"] == {}


def test_rename_local_variable_only_changes_its_scope(proj):
    proj.write({
        "main.py": (
            "def f():\n"
            "    value = 1\n"
            "    return value + 1\n"
            "\n"
            "def g():\n"
            "    value = 2\n"
            "    return value\n"
        ),
    })
    data = proj.ok("rename", "main.py", 2, 4, "--new-name", "count")
    assert data["changed_files"] == {
        "main.py": (
            "def f():\n"
            "    count = 1\n"
            "    return count + 1\n"
            "\n"
            "def g():\n"
            "    value = 2\n"
            "    return value\n"
        ),
    }
    assert data["renames"] == {}


def test_rename_from_definition_updates_references(proj):
    proj.write({
        "main.py": "class Box:\n    pass\n\nb = Box()\nprint(isinstance(b, Box))\n",
    })
    data = proj.ok("rename", "main.py", 1, 6, "--new-name", "Crate")
    assert data["changed_files"] == {
        "main.py": "class Crate:\n    pass\n\nb = Crate()\nprint(isinstance(b, Crate))\n",
    }


def test_rename_module_file(proj):
    proj.write({
        "helper.py": "def f():\n    return 1\n",
        "main.py": "import helper\n\nprint(helper.f())\n",
    })
    data = proj.ok("rename", "main.py", 1, 7, "--new-name", "util")
    assert data["renames"] == {"helper.py": "util.py"}
    assert data["changed_files"]["main.py"] == "import util\n\nprint(util.f())\n"
    assert "helper.py" not in data["changed_files"] or \
        data["changed_files"]["helper.py"] == "def f():\n    return 1\n"


def test_rename_package_directory(proj):
    proj.write({
        "pkg/__init__.py": "VALUE = 1\n",
        "main.py": "from pkg import VALUE\n\nprint(VALUE)\n",
    })
    data = proj.ok("rename", "main.py", 1, 5, "--new-name", "newpkg")
    assert data["renames"] == {"pkg": "newpkg"}
    assert data["changed_files"]["main.py"] == "from newpkg import VALUE\n\nprint(VALUE)\n"


def test_rename_diff_output_is_plain_unified_diff(proj):
    proj.write({"main.py": "alpha = 1\nprint(alpha)\n"})
    res = proj.raw("rename", "main.py", 1, 0, "--new-name", "beta", "--diff")
    assert res.returncode == 0, res.stderr
    out = res.stdout
    with pytest.raises(ValueError):
        json.loads(out)
    lines = out.splitlines()
    assert any(l.startswith("---") for l in lines)
    assert any(l.startswith("+++") for l in lines)
    assert any(l.startswith("@@") for l in lines)
    assert "-alpha = 1" in lines
    assert "+beta = 1" in lines
    assert "-print(alpha)" in lines
    assert "+print(beta)" in lines


def test_rename_invalid_identifier_exits_1(proj):
    proj.write({"main.py": "alpha = 1\nprint(alpha)\n"})
    proj.fail("rename", "main.py", 1, 0, "--new-name", "1bad")


def test_rename_cursor_not_on_name_exits_1(proj):
    proj.write({"main.py": "alpha = 1\nprint(alpha)\n"})
    proj.fail("rename", "main.py", 1, 6, "--new-name", "beta")


def test_rename_collision_exits_1(proj):
    proj.write({"main.py": "alpha = 1\nbeta = 2\nprint(alpha, beta)\n"})
    res = proj.fail("rename", "main.py", 1, 0, "--new-name", "beta")
    assert (res.stderr + res.stdout).strip() != ""


def test_rename_does_not_touch_unrelated_files(proj):
    proj.write({
        "a.py": "def run():\n    pass\n\nrun()\n",
        "b.py": "def run():\n    pass\n\nrun()\n",
    })
    data = proj.ok("rename", "a.py", 4, 0, "--new-name", "go")
    assert data["changed_files"] == {"a.py": "def go():\n    pass\n\ngo()\n"}


# ---------------------------------------------------------------- inline


def test_inline_simple_variable(proj, tmp_path):
    proj.write({"main.py": "x = 5\nprint(x + 1)\nprint(x)\n"})
    data = proj.ok("inline", "main.py", 2, 6)
    assert data["changed_files"] == {"main.py": "print(5 + 1)\nprint(5)\n"}


def test_inline_from_definition(proj):
    proj.write({"main.py": "x = 5\nprint(x + 1)\n"})
    data = proj.ok("inline", "main.py", 1, 0)
    assert data["changed_files"] == {"main.py": "print(5 + 1)\n"}


def test_inline_adds_parentheses_for_precedence(proj, tmp_path):
    proj.write({"main.py": "x = 1 + 2\nprint(x * 3)\n"})
    data = proj.ok("inline", "main.py", 2, 6)
    new = data["changed_files"]["main.py"]
    assert "x =" not in new
    assert "(1 + 2) * 3" in new
    assert run_python(new, tmp_path) == "9\n"


def test_inline_inside_function(proj, tmp_path):
    proj.write({
        "main.py": (
            "def f(a, b):\n"
            "    s = a - b\n"
            "    return 10 - s\n"
            "\n"
            "print(f(5, 3))\n"
        ),
    })
    data = proj.ok("inline", "main.py", 3, 16)
    new = data["changed_files"]["main.py"]
    assert "s =" not in new
    assert run_python(new, tmp_path) == "8\n"


def test_inline_function_definition_rejected(proj):
    proj.write({"main.py": "def f():\n    return 1\n\nprint(f())\n"})
    proj.fail("inline", "main.py", 4, 6,
              message="cannot inline a function/class definition")


def test_inline_class_definition_rejected(proj):
    proj.write({"main.py": "class C:\n    pass\n\nprint(C())\n"})
    proj.fail("inline", "main.py", 1, 6,
              message="cannot inline a function/class definition")


def test_inline_unused_name_rejected(proj):
    proj.write({"main.py": "x = 5\nprint(1)\n"})
    proj.fail("inline", "main.py", 1, 0,
              message="name has no references to inline")


def test_inline_diff(proj):
    proj.write({"main.py": "x = 5\nprint(x)\n"})
    res = proj.raw("inline", "main.py", 2, 6, "--diff")
    assert res.returncode == 0, res.stderr
    lines = res.stdout.splitlines()
    assert any(l.startswith("---") for l in lines)
    assert any(l.startswith("+++") for l in lines)
    assert "-x = 5" in lines
    assert "-print(x)" in lines
    assert "+print(5)" in lines


# ---------------------------------------------------------- extract-variable


def test_extract_variable_in_function(proj):
    proj.write({
        "main.py": (
            "def f(a, b):\n"
            "    result = foo(a + b, 3)\n"
            "    return result\n"
        ),
    })
    data = proj.ok("extract-variable", "main.py", 2, 17,
                   "--until", "2:22", "--name", "total")
    assert data["changed_files"] == {
        "main.py": (
            "def f(a, b):\n"
            "    total = a + b\n"
            "    result = foo(total, 3)\n"
            "    return result\n"
        ),
    }


def test_extract_variable_module_level(proj, tmp_path):
    proj.write({"main.py": "w = 4\nprint(w * 2 + 1)\n"})
    data = proj.ok("extract-variable", "main.py", 2, 6,
                   "--until", "2:11", "--name", "doubled")
    new = data["changed_files"]["main.py"]
    assert new == "w = 4\ndoubled = w * 2\nprint(doubled + 1)\n"
    assert run_python(new, tmp_path) == "9\n"


def test_extract_variable_partial_selection_rejected(proj):
    proj.write({"main.py": "def g(a, b):\n    return max(a, b)\n"})
    proj.fail("extract-variable", "main.py", 2, 11,
              "--until", "2:16", "--name", "m",
              message="selection is not a complete expression")


def test_extract_variable_invalid_name_rejected(proj):
    proj.write({"main.py": "w = 4\nprint(w * 2 + 1)\n"})
    proj.fail("extract-variable", "main.py", 2, 6,
              "--until", "2:11", "--name", "bad-name")


def test_extract_variable_diff(proj):
    proj.write({"main.py": "w = 4\nprint(w * 2 + 1)\n"})
    res = proj.raw("extract-variable", "main.py", 2, 6,
                   "--until", "2:11", "--name", "doubled", "--diff")
    assert res.returncode == 0, res.stderr
    lines = res.stdout.splitlines()
    assert any(l.startswith("+++") for l in lines)
    assert "+doubled = w * 2" in lines
    assert "-print(w * 2 + 1)" in lines
    assert "+print(doubled + 1)" in lines


# ---------------------------------------------------------- extract-function


def test_extract_function_module_level_params_and_return(proj, tmp_path):
    src = "a = 1\nb = 2\nc = a + b\nprint(c)\n"
    proj.write({"main.py": src})
    data = proj.ok("extract-function", "main.py", 3, 0,
                   "--until", "3:9", "--name", "compute")
    new = data["changed_files"]["main.py"]
    assert re.search(r"^def compute\(a, b\):$", new, re.M), new
    assert re.search(r"^    return c$", new, re.M), new
    assert re.search(r"^c = compute\(a, b\)$", new, re.M), new
    # inserted immediately before the first selected line (after b = 2)
    assert new.index("b = 2") < new.index("def compute") < new.index("c = compute")
    assert run_python(new, tmp_path) == "3\n"


def test_extract_function_inside_function_multiple_returns(proj, tmp_path):
    src = (
        "def main():\n"
        "    x = 1\n"
        "    y = 2\n"
        "    s = x + y\n"
        "    p = x * y\n"
        "    print(s, p)\n"
        "\n"
        "main()\n"
    )
    proj.write({"main.py": src})
    data = proj.ok("extract-function", "main.py", 4, 0,
                   "--until", "5:13", "--name", "helper")
    new = data["changed_files"]["main.py"]
    assert re.search(r"^def helper\(x, y\):$", new, re.M), new
    assert re.search(r"^    return \(?s, p\)?$", new, re.M), new
    assert re.search(r"^    s, p = helper\(x, y\)$", new, re.M), new
    assert new.index("def helper") < new.index("def main")
    assert run_python(new, tmp_path) == "3 2\n"


def test_extract_function_param_order_by_first_appearance(proj, tmp_path):
    src = (
        "def run(first, second):\n"
        "    total = second * 10 + first\n"
        "    return total\n"
        "\n"
        "print(run(1, 2))\n"
    )
    proj.write({"main.py": src})
    data = proj.ok("extract-function", "main.py", 2, 0,
                   "--until", "2:31", "--name", "calc")
    new = data["changed_files"]["main.py"]
    assert re.search(r"^def calc\(second, first\):$", new, re.M), new
    assert re.search(r"^    total = calc\(second, first\)$", new, re.M), new
    assert run_python(new, tmp_path) == "21\n"


def test_extract_function_no_return_when_unused_after(proj, tmp_path):
    src = (
        "def main(n):\n"
        "    msg = 'n=' + str(n)\n"
        "    print(msg)\n"
        "    return n\n"
        "\n"
        "main(4)\n"
    )
    proj.write({"main.py": src})
    data = proj.ok("extract-function", "main.py", 2, 0,
                   "--until", "3:14", "--name", "show")
    new = data["changed_files"]["main.py"]
    assert re.search(r"^def show\(n\):$", new, re.M), new
    assert re.search(r"^    show\(n\)$", new, re.M), new
    assert run_python(new, tmp_path) == "n=4\n"


def test_extract_function_partial_statement_rejected(proj):
    src = "def main():\n    x = 1\n    y = x + 2\n    return y\n"
    proj.write({"main.py": src})
    proj.fail("extract-function", "main.py", 3, 8,
              "--until", "3:13", "--name", "part")


def test_extract_function_invalid_name_rejected(proj):
    src = "a = 1\nb = 2\nc = a + b\nprint(c)\n"
    proj.write({"main.py": src})
    proj.fail("extract-function", "main.py", 3, 0,
              "--until", "3:9", "--name", "9x")


def test_extract_function_diff(proj):
    src = "a = 1\nb = 2\nc = a + b\nprint(c)\n"
    proj.write({"main.py": src})
    res = proj.raw("extract-function", "main.py", 3, 0,
                   "--until", "3:9", "--name", "compute", "--diff")
    assert res.returncode == 0, res.stderr
    lines = res.stdout.splitlines()
    assert any(l.startswith("---") for l in lines)
    assert any(l.startswith("+++") for l in lines)
    assert "+def compute(a, b):" in lines
    assert "-c = a + b" in lines


# ---------------------------------------------------------------- errors


def test_errors_none_for_valid_file(tmp_path):
    p = tmp_path / "ok.py"
    p.write_text("x = 1\nprint(x)\n", encoding="utf-8")
    res = run_sith(["errors", str(p)], tmp_path)
    assert res.returncode == 0, res.stderr
    assert res.stdout == '{"errors":[]}\n'


def test_errors_reports_syntax_error(tmp_path):
    p = tmp_path / "bad.py"
    p.write_text("x = 1\ndef broken(:\n    pass\n", encoding="utf-8")
    res = run_sith(["errors", str(p)], tmp_path)
    assert res.returncode == 0, res.stderr
    data = json.loads(res.stdout)
    assert list(data.keys()) == ["errors"]
    errs = data["errors"]
    assert len(errs) >= 1
    for e in errs:
        assert set(e.keys()) == {"line", "column", "until_line",
                                 "until_column", "message"}
        assert isinstance(e["line"], int) and isinstance(e["column"], int)
        assert isinstance(e["message"], str) and e["message"]
        assert (e["until_line"], e["until_column"]) >= (e["line"], e["column"])
    assert errs[0]["line"] == 2


def test_errors_missing_file_exits_1(tmp_path):
    res = run_sith(["errors", str(tmp_path / "nope.py")], tmp_path)
    assert res.returncode == 1
    assert res.stderr.strip() != ""
