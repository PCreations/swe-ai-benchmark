"""QA round 1 for checkpoint 4: dataclass constructor signatures, goto through
from-imports of stub-backed modules, and search result shape."""
import json

from _cp4_helpers import make, locate, signatures, run, infer_defs


def test_signatures_dataclass_constructor_fields(tmp_path):
    make(tmp_path, {"m.py": '''\
from dataclasses import dataclass


@dataclass
class Point:
    x: float
    y: float = 0.0


Point(1,
'''})
    sigs = signatures(tmp_path, "m.py", 10)
    assert len(sigs) == 1
    s = sigs[0]
    assert s["name"] == "Point"
    assert s["params"] == ["x: float", "y: float=0.0"]
    assert s["description"] == "def Point(x: float, y: float=0.0)"
    assert s["index"] == 1


def test_signatures_dataclass_qualified_decorator_and_inheritance(tmp_path):
    make(tmp_path, {"m.py": '''\
import dataclasses


@dataclasses.dataclass(frozen=True)
class User:
    name: str
    age: int = 0


@dataclasses.dataclass
class Admin(User):
    level: int = 1


User(
Admin("a", 1,
'''})
    sigs = signatures(tmp_path, "m.py", 15)
    assert [s["params"] for s in sigs] == [["name: str", "age: int=0"]]
    assert sigs[0]["index"] == 0
    sigs = signatures(tmp_path, "m.py", 16)
    assert [s["params"] for s in sigs] == \
        [["name: str", "age: int=0", "level: int=1"]]
    assert sigs[0]["index"] == 2


def _stub_proj(tmp_path, stub_rel="util.pyi"):
    return make(tmp_path, {
        "util.py": "def helper(x):\n    return x\n",
        stub_rel: "def helper(x: int) -> int: ...\ndef stub_only() -> str: ...\n",
        "main.py": "from util import helper, stub_only\nhelper(1)\nstub_only()\n",
    })


def test_goto_from_import_prefers_py_source_when_stub_exists(tmp_path):
    _stub_proj(tmp_path)
    for line, col in ((2, 0), (1, locate(tmp_path / "main.py", 1, "helper"))):
        defs = infer_defs(tmp_path, "main.py", line, col, cmd="goto")
        assert [(d["module_path"], d["line"]) for d in defs] == [("util.py", 1)]


def test_goto_from_import_uses_stub_when_only_in_stub(tmp_path):
    _stub_proj(tmp_path)
    defs = infer_defs(tmp_path, "main.py", 3, 0, cmd="goto")
    assert [(d["module_path"], d["line"]) for d in defs] == [("util.pyi", 2)]


def test_goto_from_import_stub_in_stubs_dir(tmp_path):
    _stub_proj(tmp_path, "stubs/util.pyi")
    defs = infer_defs(tmp_path, "main.py", 3, 0, project=tmp_path, cmd="goto")
    assert [(d["module_path"], d["line"]) for d in defs] == [("stubs/util.pyi", 2)]
    defs = infer_defs(tmp_path, "main.py", 2, 0, project=tmp_path, cmd="goto")
    assert [(d["module_path"], d["line"]) for d in defs] == [("util.py", 1)]


def test_search_results_exposed_under_common_keys(tmp_path):
    make(tmp_path, {
        "alpha.py": "MixedCaseValue = 1\n\ndef calc():\n    target = 1\n",
        "beta.py": "target = 2\nclass Calculator:\n    pass\n",
    })
    proc = run(["search", "calc", "--project", tmp_path], tmp_path)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    for key in ("definitions", "results"):
        assert [(r["name"], r["module_path"]) for r in data[key]] == \
            [("calc", "alpha.py"), ("Calculator", "beta.py")]
