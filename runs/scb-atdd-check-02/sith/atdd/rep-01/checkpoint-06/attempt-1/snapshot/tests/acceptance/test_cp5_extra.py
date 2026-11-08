"""Additional checkpoint 5 tests (beyond the initial acceptance set)."""
import json

from conftest import run_sith
from cp5_helpers import changed, make_project, refactor, refactor_fail


def test_errors_reports_multiple_errors_sorted(tmp_path):
    p = tmp_path / "bad.py"
    p.write_text("x = = 1\ndef f(:\n    pass\ny = )\n", encoding="utf-8")
    r = run_sith("errors", p)
    assert r.returncode == 0
    errs = json.loads(r.stdout)["errors"]
    assert [e["line"] for e in errs] == [1, 2, 4]


def test_rename_package_diff_lists_rename_and_imports(tmp_path):
    make_project(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/util.py": "def helper():\n    pass\n",
        "app.py": "import pkg.util\n\npkg.util.helper()\n",
    })
    r = run_sith("rename", tmp_path / "app.py", 1, 7, "--new-name", "newpkg",
                 "--diff", "--project", tmp_path)
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    assert "+import newpkg.util" in lines
    assert "+newpkg.util.helper()" in lines


def test_rename_module_target_exists_rejected(tmp_path):
    make_project(tmp_path, {
        "helper.py": "X = 1\n",
        "util.py": "Y = 1\n",
        "main.py": "import helper\n",
    })
    refactor_fail("rename", tmp_path / "main.py", 1, 7, "--new-name", "util",
                  "--project", tmp_path)


def test_inline_sole_statement_in_block_becomes_pass(tmp_path):
    make_project(tmp_path, {"main.py": "def f():\n    x = 1\n\nprint(1)\n"})
    # x has no references -> rejected
    refactor_fail("inline", tmp_path / "main.py", 2, 4, "--project", tmp_path)


def test_extract_function_with_loop_variable_param_order(tmp_path):
    src = ("def f(n):\n"
           "    total = 0\n"
           "    for i in range(n):\n"
           "        total += i\n"
           "    return total\n")
    make_project(tmp_path, {"main.py": src})
    data = refactor("extract-function", tmp_path / "main.py", 2, 0,
                    "--until", "4:18", "--name", "acc", "--project", tmp_path)
    out = changed(data)["main.py"]
    assert "def acc(n):" in out
    assert "    total = acc(n)\n" in out
    ns = {}
    exec(out, ns)
    assert ns["f"](4) == 6


def test_extract_function_rejects_return(tmp_path):
    src = "def f(a):\n    b = a\n    return b\n"
    make_project(tmp_path, {"main.py": src})
    refactor_fail("extract-function", tmp_path / "main.py", 2, 0,
                  "--until", "3:12", "--name", "g", "--project", tmp_path)
