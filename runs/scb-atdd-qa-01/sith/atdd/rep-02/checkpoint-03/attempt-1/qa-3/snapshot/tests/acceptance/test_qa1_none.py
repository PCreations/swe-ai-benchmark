"""QA round 1: the None builtin must be reported with name "None"
(full_name "builtins.None"), not "NoneType"."""

import json

from conftest import run_sith

MAYBE = (
    "def maybe(flag):\n"        # 1
    "    if flag:\n"            # 2
    "        return None\n"     # 3
    "    return 3\n"            # 4
    "y = maybe(True)\n"         # 5
    "y\n"                       # 6
    "if y is None:\n"           # 7
    "    y\n"                   # 8
    "if y is not None:\n"       # 9
    "    y\n"                   # 10
    "else:\n"                   # 11
    "    y\n"                   # 12
)


def infer(tmp_path, source, line, col):
    path = tmp_path / "main.py"
    path.write_text(source, encoding="utf-8")
    res = run_sith(["infer", str(path), str(line), str(col)], tmp_path)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)["definitions"]


def assert_none(d):
    assert d["name"] == "None"
    assert d["full_name"] == "builtins.None"
    assert d["type"] == "instance"
    assert d["module_path"] == ""
    assert (d["line"], d["column"]) == (0, 0)


def test_implicit_none_for_no_return(tmp_path):
    src = "def noop():\n    x = 1\n\nv = noop()\nv\n"
    (d,) = infer(tmp_path, src, 5, 0)
    assert_none(d)


def test_bare_return_yields_none(tmp_path):
    src = "def noop():\n    return\n\nv = noop()\nv\n"
    (d,) = infer(tmp_path, src, 5, 0)
    assert_none(d)


def test_union_before_narrowing_contains_none(tmp_path):
    ds = infer(tmp_path, MAYBE, 6, 0)
    assert sorted(d["name"] for d in ds) == ["None", "int"]


def test_is_none_narrowing_in_if_branch(tmp_path):
    (d,) = infer(tmp_path, MAYBE, 8, 4)
    assert_none(d)


def test_is_not_none_narrowing_excludes_none(tmp_path):
    ds = infer(tmp_path, MAYBE, 10, 4)
    names = [d["name"] for d in ds]
    assert names == ["int"]
    assert "None" not in names and "NoneType" not in names
    # The else branch of `is not None` keeps only None.
    (d,) = infer(tmp_path, MAYBE, 12, 4)
    assert_none(d)
