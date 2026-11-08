"""Additional checks for import-context completion and follow-imports."""
from conftest import ok, run_sith
from test_project import write_tree


def run(tmp_path, cmd, files, target, line, col, *extra):
    root = tmp_path / "proj"
    write_tree(root, files)
    return ok(run_sith(cmd, root / target, line, col, *extra, "--project", root, cwd=tmp_path))


def test_complete_parenthesized_multiline_from_import(tmp_path):
    files = {"pkg/__init__.py": "", "pkg/tools.py": "def hammer():\n    pass\n",
             "pkg/a.py": "from .tools import (\n    ha"}
    r = run(tmp_path, "complete", files, "pkg/a.py", 2, 6)
    assert r.names == ["hammer"]


def test_complete_relative_from_dot_lists_siblings(tmp_path):
    files = {"pkg/__init__.py": "", "pkg/tools.py": "X = 1\n", "pkg/a.py": "from . import to"}
    r = run(tmp_path, "complete", files, "pkg/a.py", 1, 16)
    assert r.names == ["tools"]
    assert r.get("tools")["type"] == "module"


def test_complete_dotted_import_submodule(tmp_path):
    files = {"pkg/__init__.py": "", "pkg/tools.py": "X = 1\n", "main.py": "import pkg.t"}
    r = run(tmp_path, "complete", files, "main.py", 1, 12)
    assert r.names == ["tools"]


def test_goto_follow_imports_on_dotted_import_component(tmp_path):
    files = {"pkg/__init__.py": "", "pkg/tools.py": "X = 1\n", "main.py": "import pkg.tools\n"}
    r = run(tmp_path, "goto", files, "main.py", 1, 12, "--follow-imports")
    d = r.data["definitions"]
    assert [(x["name"], x["type"], x["module_path"], x["line"]) for x in d] == [
        ("tools", "module", "pkg/tools.py", 1)]
