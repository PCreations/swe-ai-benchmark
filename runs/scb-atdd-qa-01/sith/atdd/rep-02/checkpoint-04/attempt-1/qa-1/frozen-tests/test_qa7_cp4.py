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
