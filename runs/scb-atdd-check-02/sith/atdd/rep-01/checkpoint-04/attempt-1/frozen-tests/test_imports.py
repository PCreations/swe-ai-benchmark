"""Acceptance tests for cross-file import resolution (checkpoint 3)."""
import json

from conftest import names, run_sith

FIELDS = {"name", "type", "full_name", "module_path", "line", "column",
          "description", "docstring"}


def make_project(root, files):
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return root


def pos(src, needle, occurrence=-1, offset=0):
    idxs, start = [], 0
    while True:
        i = src.find(needle, start)
        if i < 0:
            break
        idxs.append(i)
        start = i + 1
    assert idxs, needle
    i = idxs[occurrence] + offset
    before = src[:i]
    return before.count("\n") + 1, i - (before.rfind("\n") + 1)


def run_defs(cmd, path, line, col, project=None, follow=False):
    args = [cmd, path, line, col]
    if follow:
        args.append("--follow-imports")
    if project is not None:
        args += ["--project", project]
    r = run_sith(*args)
    assert r.returncode == 0, f"exit {r.returncode}; stderr={r.stderr}"
    assert r.stdout.endswith("\n")
    body = r.stdout[:-1]
    data = json.loads(body)
    assert list(data.keys()) == ["definitions"]
    assert body == json.dumps(data, separators=(",", ":"))
    for d in data["definitions"]:
        assert set(d.keys()) == FIELDS
    return data["definitions"]


def q(cmd, root, rel, needle, occurrence=-1, offset=0, project=None, follow=False):
    path = root / rel
    src = path.read_text(encoding="utf-8")
    line, col = pos(src, needle, occurrence, offset)
    return run_defs(cmd, path, line, col, project=project, follow=follow)


def complete_end(root, rel, project=None):
    path = root / rel
    src = path.read_text(encoding="utf-8")
    lines = src.split("\n")
    args = ["complete", path, len(lines), len(lines[-1])]
    if project is not None:
        args += ["--project", project]
    r = run_sith(*args)
    assert r.returncode == 0, f"exit {r.returncode}; stderr={r.stderr}"
    assert r.stdout.endswith("\n")
    return json.loads(r.stdout)["completions"]


def by_name(c):
    return {x["name"]: x for x in c}


# ---------------------------------------------------------------------------
# goto --follow-imports
# ---------------------------------------------------------------------------

def test_goto_follow_imports_from_import(tmp_path):
    make_project(tmp_path, {
        "helper.py": "import os\n\ndef thing(a):\n    \"\"\"Doc.\"\"\"\n    return a\n",
        "main.py": "from helper import thing\nthing(1)\n",
    })
    defs = q("goto", tmp_path, "main.py", "thing", follow=True)
    assert defs == [{
        "name": "thing", "type": "function", "full_name": "helper.thing",
        "module_path": "helper.py", "line": 3, "column": 4,
        "description": "def thing(a)", "docstring": "Doc.",
    }]


def test_goto_without_follow_returns_import_statement(tmp_path):
    make_project(tmp_path, {
        "helper.py": "def thing():\n    pass\n",
        "main.py": "from helper import thing\nthing()\n",
    })
    defs = q("goto", tmp_path, "main.py", "thing")
    assert len(defs) == 1
    assert defs[0]["module_path"] == "main.py"
    assert (defs[0]["line"], defs[0]["column"]) == (1, 19)
    assert defs[0]["description"] == "from helper import thing"


def test_goto_follow_imports_class(tmp_path):
    make_project(tmp_path, {
        "models.py": "class User:\n    pass\n",
        "main.py": "from models import User\nu = User()\n",
    })
    defs = q("goto", tmp_path, "main.py", "User", follow=True)
    assert len(defs) == 1
    d = defs[0]
    assert d["type"] == "class"
    assert d["full_name"] == "models.User"
    assert d["module_path"] == "models.py"
    assert (d["line"], d["column"]) == (1, 6)


def test_goto_follow_imports_through_chain(tmp_path):
    make_project(tmp_path, {
        "c.py": "\n\nVALUE = 42\n",
        "b.py": "from c import VALUE\n",
        "main.py": "from b import VALUE\nprint(VALUE)\n",
    })
    defs = q("goto", tmp_path, "main.py", "VALUE", follow=True)
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "VALUE"
    assert d["module_path"] == "c.py"
    assert (d["line"], d["column"]) == (3, 0)


def test_goto_follow_imports_aliased_name(tmp_path):
    make_project(tmp_path, {
        "helper.py": "def original():\n    pass\n",
        "main.py": "from helper import original as alias\nalias()\n",
    })
    defs = q("goto", tmp_path, "main.py", "alias", follow=True)
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "original"
    assert d["module_path"] == "helper.py"
    assert (d["line"], d["column"]) == (1, 4)


def test_goto_follow_imports_module_import(tmp_path):
    make_project(tmp_path, {
        "helper.py": "X = 1\n",
        "main.py": "import helper\nhelper.X\n",
    })
    defs = q("goto", tmp_path, "main.py", "helper", follow=True)
    assert len(defs) == 1
    d = defs[0]
    assert d["type"] == "module"
    assert d["module_path"] == "helper.py"
    assert d["full_name"] == "helper"


def test_goto_follow_imports_missing_module_falls_back(tmp_path):
    make_project(tmp_path, {
        "main.py": "from no_such_module_xyz import thing\nthing()\n",
    })
    defs = q("goto", tmp_path, "main.py", "thing", follow=True)
    assert len(defs) == 1
    d = defs[0]
    assert d["module_path"] == "main.py"
    # `thing` starts at column 31: len("from no_such_module_xyz import ").
    assert (d["line"], d["column"]) == (1, 31)
    assert d["description"] == "from no_such_module_xyz import thing"


def test_goto_follow_imports_missing_name_falls_back(tmp_path):
    make_project(tmp_path, {
        "helper.py": "OTHER = 1\n",
        "main.py": "from helper import missing_name\nmissing_name\n",
    })
    defs = q("goto", tmp_path, "main.py", "missing_name", follow=True)
    assert len(defs) == 1
    d = defs[0]
    assert d["module_path"] == "main.py"
    assert (d["line"], d["column"]) == (1, 19)


def test_goto_follow_imports_stdlib_falls_back_to_import(tmp_path):
    make_project(tmp_path, {
        "main.py": "from os import getcwd\ngetcwd()\n",
    })
    defs = q("goto", tmp_path, "main.py", "getcwd", follow=True)
    assert len(defs) == 1
    d = defs[0]
    assert d["module_path"] == "main.py"
    assert (d["line"], d["column"]) == (1, 15)
    assert d["description"] == "from os import getcwd"


def test_goto_follow_imports_local_name_unchanged(tmp_path):
    make_project(tmp_path, {"main.py": "x = 1\nprint(x)\n"})
    defs = q("goto", tmp_path, "main.py", "x", follow=True)
    assert len(defs) == 1
    assert (defs[0]["line"], defs[0]["column"]) == (1, 0)
    assert defs[0]["module_path"] == "main.py"


def test_goto_follow_imports_relative(tmp_path):
    make_project(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/util.py": "def tool():\n    pass\n",
        "pkg/main.py": "from .util import tool\ntool()\n",
    })
    defs = q("goto", tmp_path, "pkg/main.py", "tool", follow=True,
             project=tmp_path)
    assert len(defs) == 1
    d = defs[0]
    assert d["module_path"] == "pkg/util.py"
    assert d["full_name"] == "pkg.util.tool"
    assert (d["line"], d["column"]) == (1, 4)


# ---------------------------------------------------------------------------
# --project root
# ---------------------------------------------------------------------------

def test_project_root_used_for_absolute_imports(tmp_path):
    make_project(tmp_path, {
        "shared.py": "class Config:\n    \"\"\"Cfg.\"\"\"\n",
        "app/sub/main.py": "from shared import Config\nc = Config()\nc\n",
    })
    defs = q("infer", tmp_path, "app/sub/main.py", "c", project=tmp_path)
    assert defs == [{
        "name": "Config", "type": "instance", "full_name": "shared.Config",
        "module_path": "shared.py", "line": 1, "column": 6,
        "description": "instance of Config", "docstring": "Cfg.",
    }]


def test_project_root_module_path_and_full_name_for_current_file(tmp_path):
    make_project(tmp_path, {
        "app/__init__.py": "",
        "app/core.py": "def run():\n    pass\nrun\n",
    })
    defs = q("infer", tmp_path, "app/core.py", "run", project=tmp_path)
    assert len(defs) == 1
    d = defs[0]
    assert d["module_path"] == "app/core.py"
    assert d["full_name"] == "app.core.run"


def test_default_project_root_is_file_directory(tmp_path):
    make_project(tmp_path, {
        "shared.py": "class Config:\n    pass\n",
        "app/main.py": "from shared import Config\nc = Config()\nc\n",
    })
    # Without --project the root is app/, so `shared` is not found.
    assert q("infer", tmp_path, "app/main.py", "c") == []


def test_default_root_finds_sibling_module(tmp_path):
    make_project(tmp_path, {
        "app/shared.py": "class Config:\n    pass\n",
        "app/main.py": "from shared import Config\nc = Config()\nc\n",
    })
    defs = q("infer", tmp_path, "app/main.py", "c")
    assert len(defs) == 1
    assert defs[0]["module_path"] == "shared.py"
    assert defs[0]["full_name"] == "shared.Config"


def test_project_flag_before_positionals(tmp_path):
    make_project(tmp_path, {
        "shared.py": "VAL = 'x'\n",
        "app/main.py": "from shared import VAL\nVAL\n",
    })
    path = tmp_path / "app/main.py"
    r = run_sith("infer", "--project", tmp_path, path, 2, 0)
    assert r.returncode == 0, r.stderr
    defs = json.loads(r.stdout)["definitions"]
    assert [d["full_name"] for d in defs] == ["builtins.str"]


# ---------------------------------------------------------------------------
# infer across files
# ---------------------------------------------------------------------------

def test_infer_function_return_across_files(tmp_path):
    make_project(tmp_path, {
        "factory.py": "def make():\n    return [1, 2]\n",
        "main.py": "from factory import make\nr = make()\nr\n",
    })
    defs = q("infer", tmp_path, "main.py", "r")
    assert [d["full_name"] for d in defs] == ["builtins.list"]


def test_infer_through_reexport_chain(tmp_path):
    make_project(tmp_path, {
        "base.py": "class Engine:\n    pass\n",
        "mid.py": "from base import Engine\n",
        "main.py": "from mid import Engine\ne = Engine()\ne\n",
    })
    defs = q("infer", tmp_path, "main.py", "e")
    assert len(defs) == 1
    d = defs[0]
    assert d["type"] == "instance"
    assert d["full_name"] == "base.Engine"
    assert d["module_path"] == "base.py"


def test_infer_dotted_package_import_attribute(tmp_path):
    make_project(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/mod.py": "def f():\n    return 'x'\n",
        "main.py": "import pkg.mod\nr = pkg.mod.f()\nr\n",
    })
    defs = q("infer", tmp_path, "main.py", "r")
    assert [d["full_name"] for d in defs] == ["builtins.str"]


def test_infer_import_as_module(tmp_path):
    make_project(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/mod.py": "NUM = 3\n",
        "main.py": "import pkg.mod as m\nm.NUM\n",
    })
    defs = q("infer", tmp_path, "main.py", "NUM")
    assert [d["full_name"] for d in defs] == ["builtins.int"]


def test_infer_module_object(tmp_path):
    make_project(tmp_path, {
        "pkg/__init__.py": "\"\"\"Pkg doc.\"\"\"\n",
        "pkg/mod.py": "\"\"\"Mod doc.\"\"\"\n",
        "main.py": "from pkg import mod\nmod\n",
    })
    defs = q("infer", tmp_path, "main.py", "mod")
    assert len(defs) == 1
    d = defs[0]
    assert d["type"] == "module"
    assert d["full_name"] == "pkg.mod"
    assert d["module_path"] == "pkg/mod.py"


def test_infer_package_init_path_uses_forward_slashes(tmp_path):
    make_project(tmp_path, {
        "pkg/__init__.py": "class Root:\n    pass\n",
        "main.py": "from pkg import Root\nRoot\n",
    })
    defs = q("infer", tmp_path, "main.py", "Root")
    assert len(defs) == 1
    assert defs[0]["module_path"] == "pkg/__init__.py"
    assert defs[0]["full_name"] == "pkg.Root"


def test_infer_namespace_package(tmp_path):
    make_project(tmp_path, {
        "ns/inner.py": "def g():\n    return 1.5\n",
        "main.py": "from ns.inner import g\nr = g()\nr\n",
    })
    defs = q("infer", tmp_path, "main.py", "r")
    assert [d["full_name"] for d in defs] == ["builtins.float"]


def test_infer_relative_import_sibling(tmp_path):
    make_project(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/b.py": "class B:\n    pass\n",
        "pkg/a.py": "from .b import B\nx = B()\nx\n",
    })
    defs = q("infer", tmp_path, "pkg/a.py", "x", project=tmp_path)
    assert len(defs) == 1
    assert defs[0]["full_name"] == "pkg.b.B"
    assert defs[0]["module_path"] == "pkg/b.py"


def test_infer_relative_import_parent(tmp_path):
    make_project(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/common.py": "TAG = b'x'\n",
        "pkg/sub/__init__.py": "",
        "pkg/sub/leaf.py": "from ..common import TAG\nTAG\n",
    })
    defs = q("infer", tmp_path, "pkg/sub/leaf.py", "TAG", project=tmp_path)
    assert [d["full_name"] for d in defs] == ["builtins.bytes"]


def test_infer_relative_import_from_package_init(tmp_path):
    make_project(tmp_path, {
        "pkg/__init__.py": "def helper():\n    return 1\n",
        "pkg/a.py": "from . import helper\nr = helper()\nr\n",
    })
    defs = q("infer", tmp_path, "pkg/a.py", "r", project=tmp_path)
    assert [d["full_name"] for d in defs] == ["builtins.int"]


def test_relative_import_above_project_root_is_unresolvable(tmp_path):
    make_project(tmp_path, {
        "outside.py": "X = 1\n",
        "proj/__init__.py": "",
        "proj/a.py": "from ..outside import X\nX\n",
    })
    defs = q("infer", tmp_path, "proj/a.py", "X", project=tmp_path / "proj")
    assert defs == []


def test_star_import_without_all(tmp_path):
    make_project(tmp_path, {
        "lib.py": "def pub():\n    return 1\ndef _priv():\n    return 2\n",
        "main.py": "from lib import *\nres = pub()\nres\n_priv\n",
    })
    defs = q("infer", tmp_path, "main.py", "res")
    assert [d["full_name"] for d in defs] == ["builtins.int"]
    assert q("infer", tmp_path, "main.py", "_priv") == []


def test_star_import_respects_all(tmp_path):
    make_project(tmp_path, {
        "lib.py": (
            "__all__ = ['exported', '_special']\n"
            "def exported():\n    return 1\n"
            "def not_exported():\n    return 2\n"
            "def _special():\n    return 'x'\n"
        ),
        "main.py": "from lib import *\nexported\nnot_exported\n_special\n",
    })
    d1 = q("infer", tmp_path, "main.py", "exported", occurrence=0)
    assert [d["full_name"] for d in d1] == ["lib.exported"]
    assert q("infer", tmp_path, "main.py", "not_exported") == []
    d3 = q("infer", tmp_path, "main.py", "_special")
    assert [d["full_name"] for d in d3] == ["lib._special"]


def test_missing_module_gives_empty_results(tmp_path):
    make_project(tmp_path, {
        "main.py": "import nonexistent_pkg_qq\nfrom nonexistent_pkg_qq import y\n"
                   "nonexistent_pkg_qq.attr\ny\n",
    })
    assert q("infer", tmp_path, "main.py", "attr") == []
    assert q("infer", tmp_path, "main.py", "y") == []


def test_circular_imports_terminate(tmp_path):
    make_project(tmp_path, {
        "a.py": "from b import B_VAL\nA_VAL = 1\n",
        "b.py": "from a import A_VAL\nB_VAL = 'b'\n",
        "main.py": "from a import B_VAL\nB_VAL\n",
    })
    defs = q("infer", tmp_path, "main.py", "B_VAL")
    assert [d["full_name"] for d in defs] == ["builtins.str"]


def test_circular_self_import_terminates(tmp_path):
    make_project(tmp_path, {
        "main.py": "from main import thing\nthing = 1\nthing\n",
    })
    r = run_sith("infer", tmp_path / "main.py", 3, 0)
    assert r.returncode == 0, r.stderr
    json.loads(r.stdout)


def test_syntax_error_in_imported_file(tmp_path):
    make_project(tmp_path, {
        "broken.py": "def good():\n    return 1\n\ndef bad(:\n    pass\n",
        "main.py": "from broken import good\nr = good()\nr\n",
    })
    defs = q("infer", tmp_path, "main.py", "r")
    assert [d["full_name"] for d in defs] == ["builtins.int"]


def test_local_module_shadows_stdlib(tmp_path):
    make_project(tmp_path, {
        "json.py": "def loads():\n    return 7\n",
        "main.py": "import json\nr = json.loads()\nr\n",
    })
    defs = q("infer", tmp_path, "main.py", "r")
    assert [d["full_name"] for d in defs] == ["builtins.int"]


def test_stdlib_still_resolves(tmp_path):
    make_project(tmp_path, {"main.py": "import os\nos\n"})
    defs = q("infer", tmp_path, "main.py", "os")
    assert len(defs) == 1
    assert defs[0]["type"] == "module"
    assert defs[0]["name"] == "os"


# ---------------------------------------------------------------------------
# complete: import context
# ---------------------------------------------------------------------------

def test_complete_import_top_level_local_modules(tmp_path):
    make_project(tmp_path, {
        "zzmodule_one.py": "",
        "zzpackage/__init__.py": "",
        "zznamespace/x.py": "",
        "main.py": "import zz",
    })
    c = by_name(complete_end(tmp_path, "main.py"))
    assert set(c) == {"zzmodule_one", "zzpackage", "zznamespace"}
    assert c["zzmodule_one"]["type"] == "module"
    assert c["zzmodule_one"]["complete"] == "module_one"
    assert c["zzpackage"]["type"] == "module"


def test_complete_import_includes_stdlib(tmp_path):
    make_project(tmp_path, {"main.py": "import collec"})
    c = by_name(complete_end(tmp_path, "main.py"))
    assert "collections" in c
    assert c["collections"]["complete"] == "tions"
    assert c["collections"]["type"] == "module"


def test_complete_import_no_keywords_or_builtins(tmp_path):
    make_project(tmp_path, {"main.py": "import pri"})
    ns = names(complete_end(tmp_path, "main.py"))
    assert "print" not in ns
    assert "property" not in ns


def test_complete_from_import_without_prefix(tmp_path):
    make_project(tmp_path, {
        "lib.py": (
            "def beta():\n    pass\n"
            "class Alpha:\n    pass\n"
            "_hidden = 1\n"
            "CONST = 2\n"
        ),
        "main.py": "from lib import ",
    })
    c = complete_end(tmp_path, "main.py")
    ns = names(c)
    assert "Alpha" in ns and "beta" in ns and "CONST" in ns
    assert "_hidden" not in ns
    assert all(x["type"] != "keyword" for x in c)
    assert "print" not in ns
    d = by_name(c)
    assert d["beta"]["type"] == "function"
    assert d["Alpha"]["type"] == "class"
    assert d["beta"]["complete"] == "beta"


def test_complete_from_import_with_prefix(tmp_path):
    make_project(tmp_path, {
        "lib.py": "def process_a():\n    pass\ndef process_b():\n    pass\nother = 1\n",
        "main.py": "from lib import proc",
    })
    c = complete_end(tmp_path, "main.py")
    assert names(c) == ["process_a", "process_b"]
    assert by_name(c)["process_a"]["complete"] == "ess_a"


def test_complete_from_import_respects_all(tmp_path):
    make_project(tmp_path, {
        "lib.py": "__all__ = ['visible']\ndef visible():\n    pass\ndef invisible():\n    pass\n",
        "main.py": "from lib import ",
    })
    ns = names(complete_end(tmp_path, "main.py"))
    assert "visible" in ns
    assert "invisible" not in ns


def test_complete_from_submodule_import(tmp_path):
    make_project(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/sub.py": "def sub_func():\n    pass\nSUB_CONST = 1\n",
        "main.py": "from pkg.sub import sub",
    })
    c = by_name(complete_end(tmp_path, "main.py"))
    # Prefix matching is case-insensitive, as for name completions.
    assert set(c) == {"sub_func", "SUB_CONST"}
    assert c["sub_func"]["complete"] == "_func"


def test_complete_from_import_continuation_after_comma(tmp_path):
    make_project(tmp_path, {
        "lib.py": "def first():\n    pass\ndef fourth():\n    pass\n",
        "main.py": "from lib import first, fo",
    })
    assert names(complete_end(tmp_path, "main.py")) == ["fourth"]


def test_complete_from_stdlib_import(tmp_path):
    make_project(tmp_path, {"main.py": "from os import getc"})
    c = by_name(complete_end(tmp_path, "main.py"))
    assert "getcwd" in c
    assert c["getcwd"]["complete"] == "wd"


def test_complete_from_missing_module_is_empty(tmp_path):
    make_project(tmp_path, {"main.py": "from nonexistent_mod_qq import "})
    assert complete_end(tmp_path, "main.py") == []


def test_complete_from_import_uses_project_root(tmp_path):
    make_project(tmp_path, {
        "rootlib.py": "def root_fn():\n    pass\n",
        "app/main.py": "from rootlib import ro",
    })
    assert names(complete_end(tmp_path, "app/main.py", project=tmp_path)) == ["root_fn"]


def test_complete_import_uses_project_root(tmp_path):
    make_project(tmp_path, {
        "qqrootmod.py": "",
        "app/main.py": "import qqroot",
    })
    assert names(complete_end(tmp_path, "app/main.py", project=tmp_path)) == ["qqrootmod"]


# ---------------------------------------------------------------------------
# complete: cross-file attributes
# ---------------------------------------------------------------------------

def test_complete_attribute_of_imported_class_instance(tmp_path):
    make_project(tmp_path, {
        "models.py": (
            "class User:\n"
            "    def __init__(self):\n"
            "        self.name = 'n'\n"
            "    def save(self):\n"
            "        pass\n"
        ),
        "main.py": "from models import User\nu = User()\nu.",
    })
    c = by_name(complete_end(tmp_path, "main.py"))
    assert c["name"]["type"] == "instance"
    assert c["save"]["type"] == "function"


def test_complete_attribute_of_dotted_import(tmp_path):
    make_project(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/mod.py": "def deep_fn():\n    pass\nOTHER = 1\n",
        "main.py": "import pkg.mod\npkg.mod.de",
    })
    assert names(complete_end(tmp_path, "main.py")) == ["deep_fn"]


def test_complete_attribute_via_project_root(tmp_path):
    make_project(tmp_path, {
        "shared.py": "class Cfg:\n    def load(self):\n        pass\n",
        "app/main.py": "from shared import Cfg\nCfg().lo",
    })
    assert names(complete_end(tmp_path, "app/main.py", project=tmp_path)) == ["load"]


def test_complete_attribute_of_function_return_across_files(tmp_path):
    make_project(tmp_path, {
        "factory.py": "def make():\n    return 'text'\n",
        "main.py": "from factory import make\nmake().upp",
    })
    assert names(complete_end(tmp_path, "main.py")) == ["upper"]
