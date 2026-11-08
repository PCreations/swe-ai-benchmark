"""Acceptance tests for cross-file import resolution (checkpoint 3)."""
import pytest

from conftest import ok, run_sith


def write_tree(root, files):
    for rel, content in files.items():
        p = root.joinpath(*rel.split("/"))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")


def col_of(text, line, needle):
    return text.split("\n")[line - 1].index(needle)


@pytest.fixture
def proj(tmp_path):
    """Build a project tree, then run a command on one of its files."""
    root = tmp_path / "proj"
    root.mkdir()

    def _run(cmd, files, target, line, col, *extra, project=None, cwd=None):
        write_tree(root, files)
        src = files[target]
        if isinstance(col, str):
            col = col_of(src, line, col)
        elif col is None:
            col = len(src.split("\n")[line - 1])
        args = [cmd, root.joinpath(*target.split("/")), line, col, *extra]
        if project is not None:
            args += ["--project", project]
        return ok(run_sith(*args, cwd=cwd or tmp_path))

    _run.root = root
    return _run


def defs_of(r):
    return r.data["definitions"]


def brief(defs):
    return [(d["name"], d["type"], d["full_name"], d["module_path"], d["line"], d["column"])
            for d in defs]


HELPER = (
    "class Thing:\n"                        # 1
    "    \"\"\"A thing.\"\"\"\n"            # 2
    "    def run(self):\n"                  # 3
    "        return 'ok'\n"                 # 4
    "\n"                                    # 5
    "def make():\n"                         # 6
    "    \"\"\"Make a thing.\"\"\"\n"       # 7
    "    return Thing()\n"                  # 8
    "\n"                                    # 9
    "COUNT = 3\n"                           # 10
    "_secret = 1\n"                         # 11
)


# ---------------------------------------------------------------- goto --follow-imports

def test_goto_without_follow_returns_import_statement(proj):
    files = {"helper.py": HELPER, "main.py": "from helper import make\nmake()\n"}
    defs = defs_of(proj("goto", files, "main.py", 2, 0))
    assert len(defs) == 1
    assert defs[0]["module_path"] == "main.py"
    assert defs[0]["line"] == 1
    assert defs[0]["name"] == "make"


def test_goto_follow_imports_reaches_function_definition(proj):
    files = {"helper.py": HELPER, "main.py": "from helper import make\nmake()\n"}
    defs = defs_of(proj("goto", files, "main.py", 2, 0, "--follow-imports"))
    assert defs == [{
        "name": "make", "type": "function", "full_name": "helper.make",
        "module_path": "helper.py", "line": 6, "column": 4,
        "description": "def make()", "docstring": "Make a thing.",
    }]


def test_goto_follow_imports_on_import_name_itself(proj):
    files = {"helper.py": HELPER, "main.py": "from helper import Thing\n"}
    defs = defs_of(proj("goto", files, "main.py", 1, "Thing", "--follow-imports"))
    assert brief(defs) == [("Thing", "class", "helper.Thing", "helper.py", 1, 6)]


def test_goto_follow_imports_through_reexport_chain(proj):
    files = {
        "core.py": "def target(x):\n    return x\n",
        "middle.py": "from core import target\n",
        "main.py": "from middle import target\ntarget(1)\n",
    }
    defs = defs_of(proj("goto", files, "main.py", 2, 0, "--follow-imports"))
    assert brief(defs) == [("target", "function", "core.target", "core.py", 1, 4)]


def test_goto_follow_imports_with_alias(proj):
    files = {"helper.py": HELPER, "main.py": "from helper import make as mk\nmk()\n"}
    defs = defs_of(proj("goto", files, "main.py", 2, 0, "--follow-imports"))
    assert brief(defs) == [("make", "function", "helper.make", "helper.py", 6, 4)]


def test_goto_follow_imports_module_attribute(proj):
    files = {"helper.py": HELPER, "main.py": "import helper\nhelper.COUNT\n"}
    defs = defs_of(proj("goto", files, "main.py", 2, "COUNT", "--follow-imports"))
    assert [(d["name"], d["module_path"], d["line"], d["column"]) for d in defs] == [
        ("COUNT", "helper.py", 10, 0)]


def test_goto_follow_imports_package_submodule(proj):
    files = {
        "pkg/__init__.py": "",
        "pkg/tools.py": "def hammer():\n    pass\n",
        "main.py": "from pkg.tools import hammer\nhammer()\n",
    }
    defs = defs_of(proj("goto", files, "main.py", 2, 0, "--follow-imports"))
    assert brief(defs) == [("hammer", "function", "pkg.tools.hammer", "pkg/tools.py", 1, 4)]


def test_goto_follow_imports_unresolvable_falls_back_to_import(proj):
    files = {"main.py": "from not_a_real_module_xyz import gadget\ngadget()\n"}
    defs = defs_of(proj("goto", files, "main.py", 2, 0, "--follow-imports"))
    assert len(defs) == 1
    assert (defs[0]["name"], defs[0]["module_path"], defs[0]["line"]) == ("gadget", "main.py", 1)


def test_goto_follow_imports_stdlib_falls_back_to_import(proj):
    files = {"main.py": "from os.path import join\njoin('a', 'b')\n"}
    defs = defs_of(proj("goto", files, "main.py", 2, 0, "--follow-imports"))
    assert len(defs) == 1
    assert (defs[0]["name"], defs[0]["module_path"], defs[0]["line"]) == ("join", "main.py", 1)


def test_goto_follow_imports_local_name_unchanged(proj):
    files = {"main.py": "def local():\n    pass\nlocal()\n"}
    defs = defs_of(proj("goto", files, "main.py", 3, 0, "--follow-imports"))
    assert brief(defs) == [("local", "function", "main.local", "main.py", 1, 4)]


# ---------------------------------------------------------------- --project

def test_project_flag_resolves_modules_from_root(proj):
    files = {
        "lib/__init__.py": "",
        "lib/util.py": "def helper_fn():\n    return 1\n",
        "app/main.py": "from lib.util import helper_fn\nhelper_fn()\n",
    }
    root = proj.root
    defs = defs_of(proj("goto", files, "app/main.py", 2, 0, "--follow-imports",
                        project=root))
    assert brief(defs) == [("helper_fn", "function", "lib.util.helper_fn",
                            "lib/util.py", 1, 4)]


def test_project_defaults_to_file_directory(proj):
    files = {
        "lib/__init__.py": "",
        "lib/util.py": "def helper_fn():\n    return 1\n",
        "app/main.py": "from lib.util import helper_fn\nr = helper_fn()\nr\n",
    }
    # Without --project the root is app/, so lib is not found.
    r = proj("infer", files, "app/main.py", 3, 0)
    assert r.stdout == '{"definitions":[]}\n'
    # With --project it resolves.
    r2 = proj("infer", files, "app/main.py", 3, 0, project=proj.root)
    assert [d["full_name"] for d in defs_of(r2)] == ["builtins.int"]


def test_project_qualified_names_and_posix_paths(proj):
    files = {
        "pkg/__init__.py": "",
        "pkg/sub/__init__.py": "",
        "pkg/sub/deep.py": "class Deep:\n    pass\n\nDeep\n",
    }
    defs = defs_of(proj("goto", files, "pkg/sub/deep.py", 4, 0, project=proj.root))
    assert brief(defs) == [("Deep", "class", "pkg.sub.deep.Deep", "pkg/sub/deep.py", 1, 6)]


def test_project_flag_independent_of_cwd(proj, tmp_path):
    files = {"helper.py": HELPER, "main.py": "from helper import make\nmake()\n"}
    other = tmp_path / "elsewhere"
    other.mkdir()
    defs = defs_of(proj("goto", files, "main.py", 2, 0, "--follow-imports",
                        project=proj.root, cwd=other))
    assert brief(defs) == [("make", "function", "helper.make", "helper.py", 6, 4)]


def test_project_flag_accepted_by_complete(proj):
    files = {"helper.py": HELPER, "main.py": "import helper\nhelper.ma"}
    r = proj("complete", files, "main.py", 2, None, project=proj.root)
    assert r.get("make")["complete"] == "ke"


# ---------------------------------------------------------------- relative imports

def test_relative_import_sibling_module(proj):
    files = {
        "pkg/__init__.py": "",
        "pkg/models.py": "class Model:\n    pass\n",
        "pkg/views.py": "from .models import Model\nm = Model()\nm\n",
    }
    defs = defs_of(proj("infer", files, "pkg/views.py", 3, 0, project=proj.root))
    assert brief(defs) == [("Model", "instance", "pkg.models.Model", "pkg/models.py", 1, 6)]


def test_relative_import_from_dot(proj):
    files = {
        "pkg/__init__.py": "",
        "pkg/models.py": "class Model:\n    pass\n",
        "pkg/views.py": "from . import models\nmodels.Model\n",
    }
    defs = defs_of(proj("goto", files, "pkg/views.py", 2, "Model", "--follow-imports",
                        project=proj.root))
    assert brief(defs) == [("Model", "class", "pkg.models.Model", "pkg/models.py", 1, 6)]


def test_relative_import_parent_package(proj):
    files = {
        "pkg/__init__.py": "",
        "pkg/base.py": "def base_fn():\n    return 'b'\n",
        "pkg/sub/__init__.py": "",
        "pkg/sub/leaf.py": "from ..base import base_fn\nv = base_fn()\nv\n",
    }
    defs = defs_of(proj("infer", files, "pkg/sub/leaf.py", 3, 0, project=proj.root))
    assert [d["full_name"] for d in defs] == ["builtins.str"]


def test_relative_import_above_root_unresolvable(proj):
    files = {
        "outside.py": "def out_fn():\n    return 1\n",
        "pkg/__init__.py": "",
        "pkg/inner.py": "from ..outside import out_fn\nv = out_fn()\nv\n",
    }
    r = proj("infer", files, "pkg/inner.py", 3, 0, project=proj.root / "pkg")
    assert r.stdout == '{"definitions":[]}\n'


# ---------------------------------------------------------------- star imports

def test_star_import_respects_all(proj):
    files = {
        "api.py": "__all__ = ['exported_a']\nexported_a = 1\nexported_b = 2\n",
        "main.py": "from api import *\nexported_",
    }
    r = proj("complete", files, "main.py", 2, None)
    assert "exported_a" in r.names
    assert "exported_b" not in r.names


def test_star_import_all_can_include_underscore(proj):
    files = {
        "api.py": "__all__ = ['_special']\n_special = 'x'\nplain = 1\n",
        "main.py": "from api import *\n_special\n",
    }
    defs = defs_of(proj("infer", files, "main.py", 2, 0))
    assert [d["full_name"] for d in defs] == ["builtins.str"]


def test_star_import_infer_and_goto(proj):
    files = {"helper.py": HELPER, "main.py": "from helper import *\nobj = make()\nobj\n"}
    defs = defs_of(proj("infer", files, "main.py", 3, 0))
    assert brief(defs) == [("Thing", "instance", "helper.Thing", "helper.py", 1, 6)]


def test_star_import_private_not_visible(proj):
    files = {"helper.py": HELPER, "main.py": "from helper import *\n_secret\n"}
    r = proj("infer", files, "main.py", 2, 0)
    assert r.stdout == '{"definitions":[]}\n'


# ---------------------------------------------------------------- infer across files

def test_infer_imported_class_attribute_method_result(proj):
    files = {"helper.py": HELPER,
             "main.py": "from helper import make\nres = make().run()\nres\n"}
    defs = defs_of(proj("infer", files, "main.py", 3, 0))
    assert [d["full_name"] for d in defs] == ["builtins.str"]


def test_infer_module_attribute_via_import_as(proj):
    files = {"helper.py": HELPER, "main.py": "import helper as h\nh.COUNT\n"}
    defs = defs_of(proj("infer", files, "main.py", 2, "COUNT"))
    assert [d["full_name"] for d in defs] == ["builtins.int"]


def test_infer_dotted_package_import(proj):
    files = {
        "pkg/__init__.py": "",
        "pkg/tools.py": "class Hammer:\n    pass\n",
        "main.py": "import pkg.tools\nh = pkg.tools.Hammer()\nh\n",
    }
    defs = defs_of(proj("infer", files, "main.py", 3, 0))
    assert brief(defs) == [("Hammer", "instance", "pkg.tools.Hammer", "pkg/tools.py", 1, 6)]


def test_infer_package_init_reexport(proj):
    files = {
        "pkg/__init__.py": "from .tools import Hammer\n",
        "pkg/tools.py": "class Hammer:\n    pass\n",
        "main.py": "from pkg import Hammer\nh = Hammer()\nh\n",
    }
    defs = defs_of(proj("infer", files, "main.py", 3, 0))
    assert brief(defs) == [("Hammer", "instance", "pkg.tools.Hammer", "pkg/tools.py", 1, 6)]


def test_infer_namespace_package(proj):
    files = {
        "nspkg/mod.py": "class Ns:\n    pass\n",
        "main.py": "from nspkg.mod import Ns\nn = Ns()\nn\n",
    }
    defs = defs_of(proj("infer", files, "main.py", 3, 0))
    assert brief(defs) == [("Ns", "instance", "nspkg.mod.Ns", "nspkg/mod.py", 1, 6)]


def test_infer_nonexistent_module_empty(proj):
    files = {"main.py": "import nosuchmodule_xyz\nnosuchmodule_xyz.attr\n"}
    r = proj("infer", files, "main.py", 2, "attr")
    assert r.stdout == '{"definitions":[]}\n'


def test_infer_nonexistent_name_in_existing_module_empty(proj):
    files = {"helper.py": HELPER, "main.py": "from helper import missing_name\nmissing_name\n"}
    r = proj("infer", files, "main.py", 2, 0)
    assert r.stdout == '{"definitions":[]}\n'


def test_project_module_shadows_nothing_when_missing_falls_to_stdlib(proj):
    files = {"main.py": "import json\njson\n"}
    defs = defs_of(proj("infer", files, "main.py", 2, 0))
    assert len(defs) == 1
    assert defs[0]["type"] == "module"
    assert defs[0]["name"] == "json"


def test_project_module_takes_precedence_over_stdlib(proj):
    files = {
        "json.py": "def custom_loader():\n    return 1\n",
        "main.py": "import json\njson.custom_loader\n",
    }
    defs = defs_of(proj("goto", files, "main.py", 2, "custom_loader", "--follow-imports"))
    assert brief(defs) == [("custom_loader", "function", "json.custom_loader", "json.py", 1, 4)]


# ---------------------------------------------------------------- error handling

def test_circular_imports_terminate(proj):
    files = {
        "a.py": "import b\nA_VAL = 1\n",
        "b.py": "import a\nfrom a import A_VAL\nB_VAL = 'b'\n",
        "main.py": "from a import A_VAL\nfrom b import B_VAL\nA_VAL\nB_VAL\n",
    }
    defs = defs_of(proj("infer", files, "main.py", 3, 0))
    assert [d["full_name"] for d in defs] == ["builtins.int"]
    defs = defs_of(proj("infer", files, "main.py", 4, 0))
    assert [d["full_name"] for d in defs] == ["builtins.str"]


def test_circular_from_imports_complete_terminates(proj):
    files = {
        "a.py": "from b import *\nalpha_name = 1\n",
        "b.py": "from a import *\nbeta_name = 2\n",
        "main.py": "from a import *\n",
    }
    files["main.py"] += "beta"
    r = proj("complete", files, "main.py", 2, None)
    assert isinstance(r.completions, list)


def test_syntax_error_in_imported_file(proj):
    files = {
        "broken.py": "good_one = 1\ndef bad(:\n    pass\n",
        "main.py": "from broken import good_one\ngood_one\n",
    }
    defs = defs_of(proj("infer", files, "main.py", 2, 0))
    assert [d["full_name"] for d in defs] == ["builtins.int"]


# ---------------------------------------------------------------- import completion

def test_complete_import_top_level_modules(proj):
    files = {
        "helpermod.py": "X = 1\n",
        "helperpkg/__init__.py": "",
        "main.py": "import helper",
    }
    r = proj("complete", files, "main.py", 1, None)
    assert "helpermod" in r.names
    assert "helperpkg" in r.names
    assert r.get("helpermod")["complete"] == "mod"
    assert r.get("helpermod")["type"] == "module"
    assert all(n.lower().startswith("helper") for n in r.names)


def test_complete_import_empty_prefix_includes_project_and_stdlib(proj):
    files = {"helpermod.py": "X = 1\n", "main.py": "import "}
    r = proj("complete", files, "main.py", 1, None)
    assert "helpermod" in r.names
    assert "os" in r.names
    assert "json" in r.names
    assert "if" not in r.names
    assert "print" not in r.names


def test_complete_import_stdlib_prefix(proj):
    files = {"main.py": "import collec"}
    r = proj("complete", files, "main.py", 1, None)
    assert r.get("collections")["complete"] == "tions"


def test_complete_from_import_names(proj):
    files = {"helper.py": HELPER, "main.py": "from helper import "}
    r = proj("complete", files, "main.py", 1, None)
    for n in ("Thing", "make", "COUNT"):
        assert n in r.names, n
    assert "_secret" not in r.names
    assert "if" not in r.names
    assert r.get("Thing")["type"] == "class"
    assert r.get("make")["type"] == "function"
    names = r.names
    assert names.index("COUNT") < names.index("make") < names.index("Thing")


def test_complete_from_import_prefix(proj):
    files = {"helper.py": HELPER, "main.py": "from helper import ma"}
    r = proj("complete", files, "main.py", 1, None)
    assert r.names == ["make"]
    assert r.get("make")["complete"] == "ke"


def test_complete_from_import_respects_all(proj):
    files = {
        "api.py": "__all__ = ['visible_one']\nvisible_one = 1\nvisible_two = 2\n",
        "main.py": "from api import visible",
    }
    r = proj("complete", files, "main.py", 1, None)
    assert r.names == ["visible_one"]


def test_complete_from_submodule_import(proj):
    files = {
        "pkg/__init__.py": "",
        "pkg/tools.py": "def hammer():\n    pass\n\ndef handsaw():\n    pass\n",
        "main.py": "from pkg.tools import ha",
    }
    r = proj("complete", files, "main.py", 1, None)
    assert r.names == ["hammer", "handsaw"]
    assert r.get("hammer")["type"] == "function"


def test_complete_from_stdlib_import(proj):
    files = {"main.py": "from os.path import joi"}
    r = proj("complete", files, "main.py", 1, None)
    assert "join" in r.names


def test_complete_from_nonexistent_module_empty(proj):
    files = {"main.py": "from nosuchmodule_xyz import "}
    r = proj("complete", files, "main.py", 1, None)
    assert r.completions == []


# ---------------------------------------------------------------- cross-file attribute completion

def test_complete_module_attribute_project_module(proj):
    files = {"helper.py": HELPER, "main.py": "import helper\nhelper."}
    r = proj("complete", files, "main.py", 2, None)
    for n in ("Thing", "make", "COUNT"):
        assert n in r.names, n
    assert "_secret" not in r.names
    assert r.get("make")["description"] == "def make(...)"


def test_complete_attribute_of_imported_instance(proj):
    files = {"helper.py": HELPER, "main.py": "from helper import make\nobj = make()\nobj.r"}
    r = proj("complete", files, "main.py", 3, None)
    assert r.get("run") == {"name": "run", "complete": "un", "type": "function",
                            "description": "def run(...)"}


def test_complete_attribute_of_imported_class(proj):
    files = {"helper.py": HELPER, "main.py": "from helper import Thing\nThing."}
    r = proj("complete", files, "main.py", 2, None)
    assert "run" in r.names


def test_complete_attribute_nonexistent_module_empty(proj):
    files = {"main.py": "import nosuchmodule_xyz\nnosuchmodule_xyz."}
    r = proj("complete", files, "main.py", 2, None)
    assert r.completions == []
