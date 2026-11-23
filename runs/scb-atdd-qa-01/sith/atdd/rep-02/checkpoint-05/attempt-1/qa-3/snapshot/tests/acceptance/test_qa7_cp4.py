"""QA round 7 (checkpoint 4, QA round 1)."""

import json

from conftest import run_sith


def write_project(tmp_path, files):
    root = tmp_path / "proj"
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return root


def run(tmp_path, root, *args):
    res = run_sith([*args, "--project", str(root)], tmp_path)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


# --- signatures: dataclass constructors ------------------------------------

def test_signatures_dataclass_constructor_fields(tmp_path):
    src = ("from dataclasses import dataclass\n"
           "@dataclass\n"
           "class Point:\n"
           "    x: float\n"
           "    y: float = 0.0\n"
           "Point(1, ")
    root = write_project(tmp_path, {"main.py": src})
    sigs = run(tmp_path, root, "signatures", str(root / "main.py"), "6", "9")["signatures"]
    assert len(sigs) == 1
    s = sigs[0]
    assert s["name"] == "Point"
    assert s["params"] == ["x: float", "y: float=0.0"]
    assert s["index"] == 1


def test_signatures_dataclass_qualified_decorator(tmp_path):
    src = ("import dataclasses\n"
           "@dataclasses.dataclass\n"
           "class User:\n"
           "    name: str\n"
           "    age: int = 0\n"
           "User(")
    root = write_project(tmp_path, {"main.py": src})
    sigs = run(tmp_path, root, "signatures", str(root / "main.py"), "6", "5")["signatures"]
    assert len(sigs) == 1
    assert sigs[0]["params"] == ["name: str", "age: int=0"]
    assert sigs[0]["index"] == 0


# --- goto with stubs ---------------------------------------------------------

UTIL_PY = ("class Thing:\n"
           "    def run(self):\n"
           "        return 1\n")
UTIL_PYI = ("class Thing:\n"
            "    def run(self) -> int: ...\n")


def test_goto_method_prefers_py_source_when_stub_exists(tmp_path):
    root = write_project(tmp_path, {
        "util.py": UTIL_PY,
        "util.pyi": UTIL_PYI,
        "main.py": "import util\nt = util.Thing()\nt.run()\n",
    })
    defs = run(tmp_path, root, "goto", str(root / "main.py"), "3", "2")["definitions"]
    assert len(defs) == 1
    assert defs[0]["module_path"] == "util.py"
    assert (defs[0]["line"], defs[0]["column"]) == (2, 8)


def test_goto_uses_stub_when_module_only_exists_as_stub(tmp_path):
    root = write_project(tmp_path, {
        "stubs/ext.pyi": "def only() -> int: ...\n",
        "main.py": "import ext\next.only()\n",
    })
    defs = run(tmp_path, root, "goto", str(root / "main.py"), "2", "5")["definitions"]
    assert any(d["module_path"] == "stubs/ext.pyi" and d["line"] == 1
               for d in defs), defs


# --- references: unresolved name ---------------------------------------------

def test_references_unresolved_name_returns_empty(tmp_path):
    root = write_project(tmp_path, {"main.py": "undefined_thing\nundefined_thing()\n"})
    data = run(tmp_path, root, "references", str(root / "main.py"), "1", "0")
    assert data["references"] == []


# --- search robustness ------------------------------------------------------

def test_search_ranks_across_files_and_skips_locals(tmp_path):
    root = write_project(tmp_path, {
        "alpha.py": "def target():\n    target_local = 1\n    return target_local\n",
        "beta.py": "MixedCaseValue = 1\nclass TargetBox:\n    pass\n",
        "gamma.py": "def retarget():\n    pass\n",
        "broken.py": "def oops(:\n",
    })
    defs = run(tmp_path, root, "search", "target")["definitions"]
    got = [(d["name"], d["module_path"]) for d in defs]
    assert got == [("target", "alpha.py"), ("TargetBox", "beta.py"),
                   ("retarget", "gamma.py")]
    defs = run(tmp_path, root, "search", "mixedcasevalue")["definitions"]
    assert [d["name"] for d in defs] == ["MixedCaseValue"]


# --- is not None narrowing over annotated parameters ---------------------------

def test_infer_not_none_narrowing_loop_over_annotated_param(tmp_path):
    src = ("def f(xs: list[int | None]):\n"
           "    for x in xs:\n"
           "        if x is not None:\n"
           "            x\n")
    root = write_project(tmp_path, {"main.py": src})
    defs = run(tmp_path, root, "infer", str(root / "main.py"), "4", "12")["definitions"]
    assert [d["name"] for d in defs] == ["int"]


def test_infer_not_none_narrowing_comprehension_over_annotated_param(tmp_path):
    src = ("def f(xs: list[str | None]):\n"
           "    return [x for x in xs if x is not None]\n")
    root = write_project(tmp_path, {"main.py": src})
    defs = run(tmp_path, root, "infer", str(root / "main.py"), "2", "12")["definitions"]
    assert [d["name"] for d in defs] == ["str"]


# --- circular import: class bodies run at import time --------------------------

def test_circular_import_class_body_hides_late_name(tmp_path):
    root = write_project(tmp_path, {
        "a.py": "import b\nx = 1\n",
        "b.py": "import a\nclass K:\n    y = a.x\n",
        "main.py": "import a\nimport b\nb.K.y\n",
    })
    assert run(tmp_path, root, "infer", str(root / "main.py"), "3", "4")["definitions"] == []
