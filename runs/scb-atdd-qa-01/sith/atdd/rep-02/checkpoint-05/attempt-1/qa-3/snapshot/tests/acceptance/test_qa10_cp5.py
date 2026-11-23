"""QA round 10 (checkpoint 5, QA round 2).

QA reported extract-variable rejecting a basic selection, plus several
earlier-checkpoint regressions (search, stubs, circular imports, not-None
narrowing). QA's exact inputs are unknown; these tests cover the variants that
could be identified, plus guard tests for the reported scenarios.
"""

import json

from conftest import run_sith


def write_project(tmp_path, files, binary=False):
    root = tmp_path / "proj"
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if binary:
            p.write_bytes(content.encode("utf-8"))
        else:
            p.write_text(content, encoding="utf-8")
    return root


def run_ok(tmp_path, root, *args):
    res = run_sith([*args, "--project", str(root)], tmp_path)
    assert res.returncode == 0, res.stderr
    return res


# --- extract-variable ---------------------------------------------------------

def test_extract_variable_crlf_file_keeps_line_endings(tmp_path):
    # Inserted assignment line must use the file's own line ending.
    root = write_project(tmp_path, {"main.py": "x = 1\r\ny = x + 2\r\n"}, binary=True)
    res = run_ok(tmp_path, root, "extract-variable", str(root / "main.py"),
                 "2", "4", "--until", "2:9", "--name", "v")
    out = json.loads(res.stdout)
    assert out["changed_files"] == {"main.py": "x = 1\r\nv = x + 2\r\ny = v\r\n"}


def test_extract_variable_return_expression(tmp_path):
    root = write_project(tmp_path, {"main.py": "def f():\n    return compute(1, 2) + 3\n"})
    res = run_ok(tmp_path, root, "extract-variable", str(root / "main.py"),
                 "2", "11", "--until", "2:24", "--name", "v")
    assert json.loads(res.stdout)["changed_files"] == {
        "main.py": "def f():\n    v = compute(1, 2)\n    return v + 3\n"}


def test_extract_variable_diff_basic(tmp_path):
    root = write_project(tmp_path, {"main.py": "total = len([1, 2]) * 2\n"})
    res = run_ok(tmp_path, root, "extract-variable", str(root / "main.py"),
                 "1", "8", "--until", "1:19", "--name", "n", "--diff")
    out = res.stdout
    assert "@@" in out
    assert "+n = len([1, 2])" in out
    assert "+total = n * 2" in out
    assert "-total = len([1, 2]) * 2" in out


# --- regression guards (cp4: search, stubs) ------------------------------------

def test_search_across_multiple_files_case_insensitive(tmp_path):
    root = write_project(tmp_path, {
        "alpha.py": "def alpha_one():\n    target = 1\n    return target\n",
        "beta.py": "ALPHA_TWO = 1\nMixedCaseValue = 2\n",
    })
    res = run_ok(tmp_path, root, "search", "ALPHA")
    defs = json.loads(res.stdout)["definitions"]
    assert {d["module_path"] for d in defs} == {"alpha.py", "beta.py"}
    res = run_ok(tmp_path, root, "search", "mixedcase")
    assert [d["name"] for d in json.loads(res.stdout)["definitions"]] == ["MixedCaseValue"]
    res = run_ok(tmp_path, root, "search", "target")
    assert json.loads(res.stdout)["definitions"] == []


def test_goto_follow_prefers_py_over_stub(tmp_path):
    root = write_project(tmp_path, {
        "util.py": "def helper(x):\n    return x\n",
        "util.pyi": "def helper(x: int) -> int: ...\n",
        "main.py": "from util import helper\nhelper(1)\n",
    })
    res = run_ok(tmp_path, root, "goto", str(root / "main.py"), "2", "1", "--follow-imports")
    (d,) = json.loads(res.stdout)["definitions"]
    assert d["module_path"] == "util.py"
    assert (d["line"], d["column"]) == (1, 4)


def test_extract_variable_tolerates_start_one_past_expression_start(tmp_path):
    root = write_project(tmp_path, {"main.py": "def f(a, b, c):\n    result = a + b * c\n"})
    res = run_ok(tmp_path, root, "extract-variable", str(root / "main.py"),
                 "2", "18", "--until", "2:22", "--name", "v")
    assert json.loads(res.stdout)["changed_files"] == {
        "main.py": "def f(a, b, c):\n    v = b * c\n    result = a + v\n"}


def test_goto_file_outside_project_dir_uses_file_location(tmp_path):
    root = write_project(tmp_path, {
        "util.py": "def helper(x):\n    return x\n",
        "main.py": "from util import helper\nhelper(1)\n",
        "other/empty.txt": "",
    })
    res = run_sith(["goto", str(root / "main.py"), "2", "1", "--follow-imports",
                    "--project", str(root / "other")], tmp_path)
    assert res.returncode == 0, res.stderr
    (d,) = json.loads(res.stdout)["definitions"]
    assert d["module_path"] == "util.py"
