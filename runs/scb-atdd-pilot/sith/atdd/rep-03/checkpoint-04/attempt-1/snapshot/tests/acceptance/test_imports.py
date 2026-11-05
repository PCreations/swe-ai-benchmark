"""Acceptance tests for checkpoint 3: cross-file import resolution."""
import json
import os

import pytest

from conftest import CURSOR, names, run_sith

C = CURSOR

PROJECT = {
    "pkg/__init__.py": "PKG_FLAG = True\n",
    "pkg/core.py": (
        "class Engine:\n"                      # 1
        "    def start(self):\n"               # 2
        "        return 1\n"                   # 3
        "    def stop(self):\n"                # 4
        "        return 0\n"                   # 5
        "\n"                                   # 6
        "def make_engine():\n"                 # 7
        "    return Engine()\n"                # 8
        "\n"                                   # 9
        "CONST = 1\n"                          # 10
        "_private = 2\n"                       # 11
    ),
    "pkg/alias.py": "from .core import Engine as Motor\n",
    "pkg/relay.py": "from pkg.alias import Motor\n",
    "pkg/sub/__init__.py": "",
    "pkg/sub/leaf.py": (
        "from ..core import Engine\n"
        "from .. import core\n"
        "\n"
        "def leaf_fn():\n"
        "    return 1\n"
    ),
    "starmod.py": (
        "__all__ = ['exported', 'Exported']\n"
        "exported = 1\n"
        "class Exported:\n"
        "    pass\n"
        "also_public = 2\n"
    ),
    "plainmod.py": "visible = 1\n_hidden = 2\n__dunder_thing__ = 3\n",
    "ns/nsmod.py": "def ns_func():\n    return 1\n",
    "circ_a.py": "import circ_b\nA_VAL = 1\nfrom circ_b import loop_name\n",
    "circ_b.py": "from circ_a import *\nB_VAL = 2\nfrom circ_a import loop_name\n",
    "broken.py": (
        "def good():\n"
        "    return 1\n"
        "\n"
        "def bad(:\n"
        "    pass\n"
    ),
    "calendar.py": "def my_cal():\n    return 1\n",
}


def make_project(root, files=PROJECT):
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return root


@pytest.fixture
def proj(tmp_path):
    return make_project(tmp_path / "proj")


def place(root, source, rel="main.py"):
    assert source.count(C) == 1
    idx = source.index(C)
    before = source[:idx]
    line = before.count("\n") + 1
    col = len(before.split("\n")[-1])
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source.replace(C, ""), encoding="utf-8")
    return path, line, col


def run(cmd, root, source, *extra, rel="main.py"):
    path, line, col = place(root, source, rel)
    proc = run_sith(cmd, path, line, col, *extra)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    data = json.loads(proc.stdout.decode("utf-8"))
    key = "completions" if cmd == "complete" else "definitions"
    assert isinstance(data[key], list)
    return data[key]


def infer(root, source, *extra, rel="main.py"):
    return run("infer", root, source, *extra, rel=rel)


def goto(root, source, *extra, rel="main.py"):
    return run("goto", root, source, *extra, rel=rel)


def complete(root, source, *extra, rel="main.py"):
    return run("complete", root, source, *extra, rel=rel)


def one(defs):
    assert len(defs) == 1, defs
    return defs[0]


# ---------------------------------------------------------------- goto

def test_goto_default_returns_import_statement(proj):
    d = one(goto(proj, "from pkg.core import Engine\n" + C + "Engine()\n"))
    assert d["name"] == "Engine"
    assert d["module_path"] == "main.py"
    assert (d["line"], d["column"]) == (1, 21)
    assert d["description"] == "from pkg.core import Engine"


def test_goto_follow_imports_class(proj):
    d = one(goto(proj, "from pkg.core import Engine\n" + C + "Engine()\n",
                 "--follow-imports"))
    assert d["name"] == "Engine"
    assert d["type"] == "class"
    assert d["full_name"] == "pkg.core.Engine"
    assert d["module_path"] == "pkg/core.py"
    assert (d["line"], d["column"]) == (1, 6)


def test_goto_follow_imports_function(proj):
    d = one(goto(proj, "from pkg.core import make_engine\n" + C + "make_engine()\n",
                 "--follow-imports"))
    assert d["type"] == "function"
    assert d["full_name"] == "pkg.core.make_engine"
    assert d["module_path"] == "pkg/core.py"
    assert (d["line"], d["column"]) == (7, 4)


def test_goto_follow_imports_variable(proj):
    d = one(goto(proj, "from pkg.core import CONST\nprint(" + C + "CONST)\n",
                 "--follow-imports"))
    assert d["module_path"] == "pkg/core.py"
    assert (d["line"], d["column"]) == (10, 0)


def test_goto_follow_imports_through_alias_chain(proj):
    d = one(goto(proj, "from pkg.relay import Motor\n" + C + "Motor()\n",
                 "--follow-imports"))
    assert d["full_name"] == "pkg.core.Engine"
    assert d["module_path"] == "pkg/core.py"
    assert (d["line"], d["column"]) == (1, 6)


def test_goto_follow_imports_module_attribute(proj):
    d = one(goto(proj, "import pkg.core as pc\npc." + C + "Engine()\n",
                 "--follow-imports"))
    assert d["full_name"] == "pkg.core.Engine"
    assert d["module_path"] == "pkg/core.py"
    assert (d["line"], d["column"]) == (1, 6)


def test_goto_follow_imports_method_on_imported_instance(proj):
    src = "from pkg.core import make_engine\ne = make_engine()\ne." + C + "start()\n"
    d = one(goto(proj, src, "--follow-imports"))
    assert d["full_name"] == "pkg.core.Engine.start"
    assert d["module_path"] == "pkg/core.py"
    assert (d["line"], d["column"]) == (2, 8)


def test_goto_follow_imports_module_name(proj):
    d = one(goto(proj, "import pkg.core as pc\n" + C + "pc\n", "--follow-imports"))
    assert d["type"] == "module"
    assert d["module_path"] == "pkg/core.py"


def test_goto_follow_imports_stdlib_falls_back_to_import(proj):
    d = one(goto(proj, "from os.path import join\n" + C + "join('a')\n",
                 "--follow-imports"))
    assert d["name"] == "join"
    assert d["module_path"] == "main.py"
    assert (d["line"], d["column"]) == (1, 20)


def test_goto_follow_imports_missing_module_falls_back(proj):
    d = one(goto(proj, "from nosuchmod_xyz import thing\n" + C + "thing\n",
                 "--follow-imports"))
    assert d["name"] == "thing"
    assert d["module_path"] == "main.py"
    assert (d["line"], d["column"]) == (1, 26)


def test_goto_follow_imports_missing_name_falls_back(proj):
    d = one(goto(proj, "from pkg.core import nope\n" + C + "nope\n",
                 "--follow-imports"))
    assert d["module_path"] == "main.py"
    assert d["line"] == 1


def test_goto_follow_imports_local_name_unchanged(proj):
    d = one(goto(proj, "value = 1\nprint(" + C + "value)\n", "--follow-imports"))
    assert d["module_path"] == "main.py"
    assert (d["line"], d["column"]) == (1, 0)


def test_goto_follow_imports_circular_terminates(proj):
    d = one(goto(proj, "from circ_a import loop_name\n" + C + "loop_name\n",
                 "--follow-imports"))
    assert d["module_path"] == "main.py"
    assert d["line"] == 1


# ---------------------------------------------------------------- infer

def test_infer_imported_class(proj):
    d = one(infer(proj, "from pkg.core import Engine\n" + C + "Engine\n"))
    assert d["type"] == "class"
    assert d["full_name"] == "pkg.core.Engine"
    assert d["module_path"] == "pkg/core.py"
    assert d["line"] == 1


def test_infer_return_value_across_files(proj):
    d = one(infer(proj, "from pkg.core import make_engine\ne = make_engine()\nprint(" + C + "e)\n"))
    assert d["type"] == "instance"
    assert d["full_name"] == "pkg.core.Engine"
    assert d["module_path"] == "pkg/core.py"


def test_infer_through_alias_chain(proj):
    d = one(infer(proj, "from pkg.relay import Motor\nm = Motor()\nprint(" + C + "m)\n"))
    assert d["type"] == "instance"
    assert d["full_name"] == "pkg.core.Engine"


def test_infer_dotted_import_attribute(proj):
    d = one(infer(proj, "import pkg.core\nx = pkg.core.CONST\nprint(" + C + "x)\n"))
    assert d["full_name"] == "builtins.int"


def test_infer_package_module(proj):
    d = one(infer(proj, "import pkg\n" + C + "pkg\n"))
    assert d["type"] == "module"
    assert d["full_name"] == "pkg"
    assert d["module_path"] == "pkg/__init__.py"


def test_infer_submodule(proj):
    d = one(infer(proj, "import pkg.core as pc\n" + C + "pc\n"))
    assert d["type"] == "module"
    assert d["full_name"] == "pkg.core"
    assert d["module_path"] == "pkg/core.py"


def test_infer_from_package_import_submodule(proj):
    d = one(infer(proj, "from pkg.sub import leaf\n" + C + "leaf\n"))
    assert d["type"] == "module"
    assert d["full_name"] == "pkg.sub.leaf"
    assert d["module_path"] == "pkg/sub/leaf.py"


def test_infer_relative_import_parent(proj):
    src = PROJECT["pkg/sub/leaf.py"] + "print(" + C + "Engine)\n"
    d = one(infer(proj, src, "--project", str(proj), rel="pkg/sub/leaf.py"))
    assert d["full_name"] == "pkg.core.Engine"
    assert d["module_path"] == "pkg/core.py"


def test_infer_relative_from_dot_import_module(proj):
    src = PROJECT["pkg/sub/leaf.py"] + "print(" + C + "core)\n"
    d = one(infer(proj, src, "--project", str(proj), rel="pkg/sub/leaf.py"))
    assert d["type"] == "module"
    assert d["full_name"] == "pkg.core"


def test_infer_relative_sibling(proj):
    d = one(infer(proj, "from .core import make_engine\n" + C + "make_engine\n",
                  "--project", str(proj), rel="pkg/other.py"))
    assert d["full_name"] == "pkg.core.make_engine"
    assert d["module_path"] == "pkg/core.py"


def test_relative_import_above_project_root_unresolvable(tmp_path):
    root = make_project(tmp_path / "proj")
    # decoy above the project root must not be found
    (tmp_path / "decoy.py").write_text("def trap():\n    return 1\n", encoding="utf-8")
    src = "from ...decoy import trap\n" + C + "trap\n"
    assert infer(root, src, "--project", str(root), rel="pkg/m.py") == []


def test_relative_import_without_project_flag_above_file_dir(proj):
    # without --project the root is the file's directory, so ".." escapes it
    src = PROJECT["pkg/sub/leaf.py"] + "print(" + C + "Engine)\n"
    assert infer(proj, src, rel="pkg/sub/leaf.py") == []


def test_namespace_package(proj):
    d = one(infer(proj, "from ns.nsmod import ns_func\n" + C + "ns_func\n"))
    assert d["full_name"] == "ns.nsmod.ns_func"
    assert d["module_path"] == "ns/nsmod.py"


def test_project_shadows_stdlib(proj):
    d = one(infer(proj, "from calendar import my_cal\n" + C + "my_cal\n"))
    assert d["full_name"] == "calendar.my_cal"
    assert d["module_path"] == "calendar.py"


def test_missing_module_infer_empty(proj):
    assert infer(proj, "import nosuchmod_xyz\nx = nosuchmod_xyz.thing\n" + C + "x\n") == []


def test_circular_import_terminates(proj):
    d = one(infer(proj, "from circ_a import A_VAL\nprint(" + C + "A_VAL)\n"))
    assert d["full_name"] == "builtins.int"


def test_circular_import_other_side(proj):
    d = one(infer(proj, "from circ_b import B_VAL\nprint(" + C + "B_VAL)\n"))
    assert d["full_name"] == "builtins.int"


def test_syntax_error_in_imported_file(proj):
    d = one(infer(proj, "from broken import good\n" + C + "good\n"))
    assert d["full_name"] == "broken.good"
    assert d["module_path"] == "broken.py"
    assert (d["line"], d["column"]) == (1, 4)


# ---------------------------------------------------------------- --project

def _nested_main(proj):
    return "from pkg.core import Engine\n" + C + "Engine\n"


def test_project_flag_resolves_from_root(proj):
    d = one(infer(proj, _nested_main(proj), "--project", str(proj), rel="src/app/main.py"))
    assert d["full_name"] == "pkg.core.Engine"
    assert d["module_path"] == "pkg/core.py"


def test_project_flag_omitted_uses_file_dir(proj):
    assert infer(proj, _nested_main(proj), rel="src/app/main.py") == []


def test_project_flag_module_path_of_current_file(proj):
    src = "value = 1\nprint(" + C + "value)\n"
    d = one(goto(proj, src, "--project", str(proj), rel="src/app/main.py"))
    assert d["module_path"] == "src/app/main.py"
    assert d["full_name"] == "src.app.main.value"


def test_project_flag_with_goto_follow(proj):
    d = one(goto(proj, "from pkg.core import Engine\n" + C + "Engine\n",
                 "--project", str(proj), "--follow-imports", rel="src/app/main.py"))
    assert d["module_path"] == "pkg/core.py"
    assert (d["line"], d["column"]) == (1, 6)


def test_project_flag_with_complete(proj):
    comps = complete(proj, "from pkg.core import Engine\nEngine()." + C,
                     "--project", str(proj), rel="src/app/main.py")
    assert names(comps)[:2] == ["start", "stop"]


def test_project_flag_before_positionals(proj):
    path, line, col = place(proj, "from pkg.core import Engine\n" + C + "Engine\n",
                            "src/app/main.py")
    proc = run_sith("infer", "--project", proj, path, line, col)
    assert proc.returncode == 0, proc.stderr
    defs = json.loads(proc.stdout.decode("utf-8"))["definitions"]
    assert [d["module_path"] for d in defs] == ["pkg/core.py"]


def test_forward_slash_paths(proj):
    d = one(infer(proj, "from pkg.sub.leaf import leaf_fn\n" + C + "leaf_fn\n"))
    assert d["module_path"] == "pkg/sub/leaf.py"
    assert "\\" not in d["module_path"]


# ---------------------------------------------------------------- star imports

def test_star_import_respects_all(proj):
    got = names(complete(proj, "from starmod import *\n" + C))
    assert "exported" in got
    assert "Exported" in got
    assert "also_public" not in got


def test_star_import_without_all_public_only(proj):
    got = names(complete(proj, "from plainmod import *\n" + C))
    assert "visible" in got
    assert "_hidden" not in got
    assert "__dunder_thing__" not in got


def test_star_import_infer(proj):
    d = one(infer(proj, "from pkg.core import *\ne = make_engine()\nprint(" + C + "e)\n"))
    assert d["full_name"] == "pkg.core.Engine"


def test_star_import_all_excludes_infer(proj):
    assert infer(proj, "from starmod import *\nprint(" + C + "also_public)\n") == []


# ---------------------------------------------------------------- import completions

def test_complete_import_top_level_project_modules(proj):
    comps = complete(proj, "import " + C)
    got = names(comps)
    for n in ("pkg", "starmod", "plainmod", "ns", "circ_a"):
        assert n in got
    assert by_type(comps, "pkg") == "module"
    assert all(c["type"] != "keyword" for c in comps)


def test_complete_import_prefix(proj):
    comps = complete(proj, "import pk" + C)
    assert "pkg" in names(comps)
    c = [c for c in comps if c["name"] == "pkg"][0]
    assert c["complete"] == "g"
    assert all(n.lower().startswith("pk") for n in names(comps))


def test_complete_import_includes_stdlib(proj):
    got = names(complete(proj, "import o" + C))
    assert "os" in got


def test_complete_import_submodule_after_dot(proj):
    got = names(complete(proj, "import pkg." + C))
    assert "core" in got
    assert "sub" in got
    assert "alias" in got


def test_complete_from_module_import_names(proj):
    comps = complete(proj, "from pkg.core import " + C)
    got = names(comps)
    assert got == ["CONST", "Engine", "make_engine"]
    assert by_type(comps, "Engine") == "class"
    assert by_type(comps, "make_engine") == "function"


def test_complete_from_module_import_prefix(proj):
    comps = complete(proj, "from pkg.core import ma" + C)
    assert names(comps) == ["make_engine"]
    assert comps[0]["complete"] == "ke_engine"


def test_complete_from_module_import_uses_all(proj):
    got = names(complete(proj, "from starmod import " + C))
    assert sorted(got, key=str.lower) == sorted(["exported", "Exported"], key=str.lower)
    assert "also_public" not in got


def test_complete_from_package_import_submodule(proj):
    got = names(complete(proj, "from pkg.sub import " + C))
    assert "leaf" in got


def test_complete_from_package_import_names(proj):
    got = names(complete(proj, "from pkg import " + C))
    assert "PKG_FLAG" in got
    assert "core" in got


def test_complete_from_stdlib_import(proj):
    got = names(complete(proj, "from os.path import jo" + C))
    assert "join" in got


def test_complete_from_missing_module_empty(proj):
    assert complete(proj, "from nosuchmod_xyz import " + C) == []


def test_complete_from_module_name_part(proj):
    got = names(complete(proj, "from pk" + C))
    assert "pkg" in got


def test_complete_from_relative_import(proj):
    got = names(complete(proj, "from .core import " + C, "--project", str(proj),
                          rel="pkg/other.py"))
    assert "Engine" in got
    assert "make_engine" in got


# ---------------------------------------------------------------- cross-file attribute completion

def test_complete_attribute_of_imported_class_instance(proj):
    comps = complete(proj, "from pkg.core import Engine\nEngine()." + C)
    got = names(comps)
    assert got[:2] == ["start", "stop"]
    assert by_type(comps, "start") == "function"


def test_complete_attribute_of_imported_return_value(proj):
    got = names(complete(proj, "from pkg.core import make_engine\nmake_engine().st" + C))
    assert got == ["start", "stop"]


def test_complete_attribute_of_imported_module(proj):
    got = names(complete(proj, "import pkg.core\npkg.core." + C))
    assert "Engine" in got
    assert "make_engine" in got
    assert "CONST" in got
    assert "_private" not in got


def test_complete_attribute_of_aliased_module(proj):
    got = names(complete(proj, "from pkg import core as c\nc.mak" + C))
    assert got == ["make_engine"]


def test_complete_attribute_missing_module_empty(proj):
    assert complete(proj, "import nosuchmod_xyz\nnosuchmod_xyz." + C) == []


def by_type(comps, name):
    m = [c for c in comps if c["name"] == name]
    assert m, (name, names(comps))
    return m[0]["type"]
