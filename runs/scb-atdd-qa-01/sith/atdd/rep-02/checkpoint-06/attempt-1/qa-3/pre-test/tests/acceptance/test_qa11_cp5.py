"""QA round 11 (checkpoint 5, QA round 3).

QA again reported extract-variable rejecting a basic selection and several
cp2-cp4 regressions (search, stubs, circular imports, not-None narrowing).
QA's exact inputs/environment are unknown and none of the variants probed
here reproduce the failure on Python 3.12; these are guard tests for the
reported scenarios.
"""

import json

from conftest import run_sith


def write_project(tmp_path, files):
    root = tmp_path / "proj"
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return root


def run_ok(tmp_path, root, *args):
    res = run_sith([*args, "--project", str(root)], tmp_path)
    assert res.returncode == 0, res.stderr
    return res


SRC = "def compute(a, b):\n    return a + b\n\n\nresult = compute(1, 2) * 3\nprint(result)\n"
EXPECTED = ("def compute(a, b):\n    return a + b\n\n\nvalue = compute(1, 2)\n"
            "result = value * 3\nprint(result)\n")


def test_extract_variable_call_inside_binop(tmp_path):
    root = write_project(tmp_path, {"main.py": SRC})
    res = run_ok(tmp_path, root, "extract-variable", str(root / "main.py"),
                 "5", "9", "--until", "5:22", "--name", "value")
    assert json.loads(res.stdout)["changed_files"] == {"main.py": EXPECTED}


def test_extract_variable_call_inside_binop_diff(tmp_path):
    root = write_project(tmp_path, {"main.py": SRC})
    res = run_ok(tmp_path, root, "extract-variable", str(root / "main.py"),
                 "5", "9", "--until", "5:22", "--name", "value", "--diff")
    assert "+value = compute(1, 2)" in res.stdout
    assert "+result = value * 3" in res.stdout
    assert "-result = compute(1, 2) * 3" in res.stdout


def test_extract_variable_tab_indented(tmp_path):
    root = write_project(tmp_path, {"main.py": "def f(a):\n\treturn a * 2 + 1\n"})
    res = run_ok(tmp_path, root, "extract-variable", str(root / "main.py"),
                 "2", "8", "--until", "2:13", "--name", "v")
    assert json.loads(res.stdout)["changed_files"] == {
        "main.py": "def f(a):\n\tv = a * 2\n\treturn v + 1\n"}


def test_search_project_with_trailing_slash(tmp_path):
    root = write_project(tmp_path, {"alpha.py": "def alpha_one():\n    pass\n"})
    res = run_ok(tmp_path, str(root) + "/", "search", "alpha")
    defs = json.loads(res.stdout)["definitions"]
    assert [d["module_path"] for d in defs] == ["alpha.py"]


def test_search_defaults_to_cwd(tmp_path):
    root = write_project(tmp_path, {"alpha.py": "def alpha_one():\n    pass\n"})
    res = run_sith(["search", "alpha"], root)
    assert res.returncode == 0, res.stderr
    assert [d["name"] for d in json.loads(res.stdout)["definitions"]] == ["alpha_one"]
