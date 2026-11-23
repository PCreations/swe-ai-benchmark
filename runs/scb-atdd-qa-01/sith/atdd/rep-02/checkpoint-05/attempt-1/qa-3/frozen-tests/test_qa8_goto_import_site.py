"""QA round 8 (checkpoint 4, QA round 3).

Checkpoint 3 regression: `goto` without `--follow-imports` with the cursor
on the imported name *inside the import statement* must return the import
site itself (the name in the importing file, with the import statement as
description), not follow the import to the defining module. Currently the
tool follows the import (returns shapes.py / "class Circle").
"""

import json

from conftest import run_sith

SHAPES = "class Circle:\n    def __init__(self, r):\n        self.r = r\n"
MAIN = "from shapes import Circle\nc = Circle(1)\n"


def write_project(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "shapes.py").write_text(SHAPES, encoding="utf-8")
    (root / "main.py").write_text(MAIN, encoding="utf-8")
    return root


def goto(tmp_path, root, line, col, *extra):
    res = run_sith(["goto", str(root / "main.py"), str(line), str(col),
                    "--project", str(root), *extra], tmp_path)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)["definitions"]


def test_goto_default_on_import_symbol_returns_import_site(tmp_path):
    root = write_project(tmp_path)
    defs = goto(tmp_path, root, 1, 21)  # cursor inside `Circle` of the import
    assert len(defs) == 1
    d = defs[0]
    assert d["module_path"] == "main.py"
    assert (d["line"], d["column"]) == (1, 19)


def test_goto_import_site_has_import_description_and_type(tmp_path):
    root = write_project(tmp_path)
    defs = goto(tmp_path, root, 1, 19)
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "Circle"
    assert "from shapes import Circle" in d["description"]
    assert d["type"] == "class"


def test_goto_usage_without_follow_still_returns_import_site(tmp_path):
    # Sanity (currently passing): usage -> import site in main.py.
    root = write_project(tmp_path)
    defs = goto(tmp_path, root, 2, 4)
    assert [(d["module_path"], d["line"], d["column"]) for d in defs] == [("main.py", 1, 19)]


def test_goto_import_symbol_with_follow_imports_reaches_definition(tmp_path):
    # Sanity (currently passing): --follow-imports reaches the class.
    root = write_project(tmp_path)
    defs = goto(tmp_path, root, 1, 21, "--follow-imports")
    assert [(d["module_path"], d["line"], d["column"]) for d in defs] == [("shapes.py", 1, 6)]
