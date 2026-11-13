"""Extra regression tests for checkpoint 4 behaviour."""
import json

from conftest import run_sith

OVERLOAD_SRC = (
    "from typing import overload\n"
    "\n"
    "\n"
    "class P:\n"
    "    def __init__(self, v):\n"
    "        self.v = v\n"
    "\n"
    "\n"
    "@overload\n"
    "def f(x: int) -> int: ...\n"
    "@overload\n"
    "def f(x: str) -> str: ...\n"
    "def f(x):\n"
    "    return x\n"
    "\n"
    "\n"
    "p = P(3)\n"
    "p.v\n"
    "f(1)\n"
)


def _run(tmp_path, args):
    (tmp_path / "main.py").write_text(OVERLOAD_SRC, encoding="utf-8")
    res = run_sith([args[0], tmp_path / "main.py", *args[1:]], tmp_path)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def test_signatures_overloads_sorted_by_line(tmp_path):
    out = _run(tmp_path, ["signatures", 19, 2])["signatures"]
    assert [s["description"] for s in out] == [
        "def f(x: int) -> int",
        "def f(x: str) -> str",
    ]
    assert all(s["index"] == 0 for s in out)


def test_references_attribute_distinct_from_param(tmp_path):
    out = _run(tmp_path, ["references", 18, 2])["references"]
    assert [(r["line"], r["column"], r["is_definition"]) for r in out] == [
        (6, 13, True),
        (18, 2, False),
    ]
    out = _run(tmp_path, ["references", 5, 23])["references"]
    assert [(r["line"], r["column"], r["is_definition"]) for r in out] == [
        (5, 23, True),
        (6, 17, False),
    ]


def test_signatures_inside_string_argument(tmp_path):
    (tmp_path / "main.py").write_text("def g(a, b):\n    pass\n\n\ng('x, y', ", encoding="utf-8")
    res = run_sith(["signatures", tmp_path / "main.py", 5, 10], tmp_path)
    out = json.loads(res.stdout)["signatures"]
    assert len(out) == 1 and out[0]["index"] == 1
