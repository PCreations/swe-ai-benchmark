"""Acceptance tests for checkpoint 3: cross-file imports, --project,
goto --follow-imports, import-context completion."""

import json

import pytest

from conftest import locate, names, run_sith


def make_project(root, files):
    for rel, src in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(src, encoding="utf-8")
    return root


def run_json(*args):
    proc = run_sith(*args)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.endswith("\n")
    return json.loads(proc.stdout)


def nav_at(command, root, rel, needle, occurrence=-1, offset=0, follow=False, project=None):
    path = root / rel
    src = path.read_text(encoding="utf-8")
    line, col = locate(src, needle, occurrence, offset)
    args = [command, path, line, col]
    if follow:
        args.append("--follow-imports")
    if project is not None:
        args += ["--project", project]
    data = run_json(*args)
    assert isinstance(data["definitions"], list)
    return data["definitions"]


def complete_end(root, rel, project=None):
    path = root / rel
    src = path.read_text(encoding="utf-8")
    lines = src.split("\n")
    args = ["complete", path, len(lines), len(lines[-1])]
    if project is not None:
        args += ["--project", project]
    data = run_json(*args)
    return data["completions"]


def pos(d):
    return (d["module_path"], d["line"], d["column"])


# ---------------------------------------------------------------- goto


def test_goto_without_follow_returns_import_statement(tmp_path):
    make_project(tmp_path, {
        "helper.py": "def helper_fn(x):\n    return x\n",
        "main.py": "from helper import helper_fn\n\nhelper_fn\n",
    })
    defs = nav_at("goto", tmp_path, "main.py", "helper_fn")
    assert len(defs) == 1
    assert pos(defs[0]) == ("main.py", 1, 19)


def test_goto_follow_imports_from_import(tmp_path):
    make_project(tmp_path, {
        "helper.py": "\n\ndef helper_fn(x):\n    '''Help.'''\n    return x\n",
        "main.py": "from helper import helper_fn\n\nhelper_fn\n",
    })
    defs = nav_at("goto", tmp_path, "main.py", "helper_fn", follow=True)
    assert len(defs) == 1
    d = defs[0]
    assert pos(d) == ("helper.py", 3, 4)
    assert d["name"] == "helper_fn"
    assert d["type"] == "function"
    assert d["full_name"] == "helper.helper_fn"
    assert d["description"] == "def helper_fn(x)"
    assert d["docstring"] == "Help."


def test_goto_follow_imports_on_import_line_itself(tmp_path):
    make_project(tmp_path, {
        "helper.py": "class Thing:\n    pass\n",
        "main.py": "from helper import Thing\n",
    })
    defs = nav_at("goto", tmp_path, "main.py", "Thing", follow=True)
    assert len(defs) == 1
    assert pos(defs[0]) == ("helper.py", 1, 6)
    assert defs[0]["type"] == "class"


def test_goto_follow_imports_chain(tmp_path):
    make_project(tmp_path, {
        "base.py": "x = 0\n\nclass Widget:\n    pass\n",
        "middle.py": "from base import Widget\n",
        "main.py": "from middle import Widget\n\nWidget\n",
    })
    defs = nav_at("goto", tmp_path, "main.py", "Widget", follow=True)
    assert len(defs) == 1
    assert pos(defs[0]) == ("base.py", 3, 6)
    assert defs[0]["full_name"] == "base.Widget"
    # without follow: the local import site
    defs = nav_at("goto", tmp_path, "main.py", "Widget")
    assert [pos(d) for d in defs] == [("main.py", 1, 19)]


def test_goto_follow_imports_with_alias(tmp_path):
    make_project(tmp_path, {
        "helper.py": "def helper_fn():\n    pass\n",
        "main.py": "from helper import helper_fn as hf\n\nhf\n",
    })
    defs = nav_at("goto", tmp_path, "main.py", "hf", follow=True)
    assert len(defs) == 1
    assert pos(defs[0]) == ("helper.py", 1, 4)


def test_goto_follow_imports_module_attribute(tmp_path):
    make_project(tmp_path, {
        "helper.py": "A = 1\n\ndef helper_fn():\n    pass\n",
        "main.py": "import helper\n\nhelper.helper_fn\n",
    })
    defs = nav_at("goto", tmp_path, "main.py", "helper_fn", follow=True)
    assert len(defs) == 1
    assert pos(defs[0]) == ("helper.py", 3, 4)


def test_goto_follow_imports_variable(tmp_path):
    make_project(tmp_path, {
        "conf.py": "# settings\nSETTING = 3\n",
        "main.py": "from conf import SETTING\nSETTING\n",
    })
    defs = nav_at("goto", tmp_path, "main.py", "SETTING", follow=True)
    assert len(defs) == 1
    assert pos(defs[0]) == ("conf.py", 2, 0)
    assert defs[0]["name"] == "SETTING"


def test_goto_follow_imports_unresolvable_falls_back_to_import(tmp_path):
    make_project(tmp_path, {
        "main.py": "from nonexistent_pkg_qq import thing\n\nthing\n",
    })
    defs = nav_at("goto", tmp_path, "main.py", "thing", follow=True)
    assert len(defs) == 1
    assert pos(defs[0]) == ("main.py", 1, 31)


def test_goto_follow_imports_missing_name_falls_back_to_import(tmp_path):
    make_project(tmp_path, {
        "helper.py": "other = 1\n",
        "main.py": "from helper import missing\n\nmissing\n",
    })
    defs = nav_at("goto", tmp_path, "main.py", "missing", follow=True)
    assert len(defs) == 1
    assert pos(defs[0]) == ("main.py", 1, 19)


def test_goto_follow_imports_local_names_unchanged(tmp_path):
    make_project(tmp_path, {"main.py": "value = 1\nvalue\n"})
    defs = nav_at("goto", tmp_path, "main.py", "value", follow=True)
    assert [pos(d) for d in defs] == [("main.py", 1, 0)]


# ---------------------------------------------------------------- packages


PKG = {
    "pkg/__init__.py": "from .core import Engine\n\nVERSION = '1'\n",
    "pkg/core.py": "class Engine:\n    def start(self):\n        return 1\n",
    "pkg/sub/__init__.py": "",
    "pkg/sub/tools.py": "\ndef tool():\n    return 'x'\n",
}


def test_infer_from_submodule_full_name(tmp_path):
    make_project(tmp_path, dict(PKG, **{
        "main.py": "from pkg.sub.tools import tool\n\ntool\n",
    }))
    defs = nav_at("infer", tmp_path, "main.py", "tool")
    assert len(defs) == 1
    d = defs[0]
    assert d["full_name"] == "pkg.sub.tools.tool"
    assert pos(d) == ("pkg/sub/tools.py", 2, 4)
    assert d["type"] == "function"


def test_infer_reexport_from_package_init(tmp_path):
    make_project(tmp_path, dict(PKG, **{
        "main.py": "import pkg\n\ne = pkg.Engine()\ne\n",
    }))
    defs = nav_at("infer", tmp_path, "main.py", "e")
    assert len(defs) == 1
    d = defs[0]
    assert d["type"] == "instance"
    assert d["full_name"] == "pkg.core.Engine"
    assert pos(d) == ("pkg/core.py", 1, 6)


def test_infer_dotted_import_attribute(tmp_path):
    make_project(tmp_path, dict(PKG, **{
        "main.py": "import pkg.sub.tools\n\nr = pkg.sub.tools.tool\nr\n",
    }))
    defs = nav_at("infer", tmp_path, "main.py", "r")
    assert len(defs) == 1
    assert defs[0]["full_name"] == "pkg.sub.tools.tool"


def test_infer_method_return_across_files(tmp_path):
    make_project(tmp_path, dict(PKG, **{
        "main.py": "from pkg import Engine\n\nv = Engine().start()\nv\n",
    }))
    defs = nav_at("infer", tmp_path, "main.py", "v")
    assert len(defs) == 1
    assert defs[0]["full_name"] == "builtins.int"


def test_namespace_package(tmp_path):
    make_project(tmp_path, {
        "nspkg/mod.py": "def ns_fn():\n    pass\n",
        "main.py": "from nspkg.mod import ns_fn\n\nns_fn\n",
    })
    defs = nav_at("infer", tmp_path, "main.py", "ns_fn")
    assert len(defs) == 1
    assert defs[0]["full_name"] == "nspkg.mod.ns_fn"
    assert pos(defs[0]) == ("nspkg/mod.py", 1, 4)
    defs = nav_at("goto", tmp_path, "main.py", "ns_fn", follow=True)
    assert [pos(d) for d in defs] == [("nspkg/mod.py", 1, 4)]


def test_unresolvable_module_infer_and_goto(tmp_path):
    make_project(tmp_path, {
        "main.py": "import nonexistent_pkg_qq\nfrom other_missing_zz import thing\n\nthing\nnonexistent_pkg_qq.attr\n",
    })
    assert nav_at("infer", tmp_path, "main.py", "thing") == []
    assert nav_at("infer", tmp_path, "main.py", "attr") == []
    assert nav_at("goto", tmp_path, "main.py", "attr", follow=True) == []


# ---------------------------------------------------------------- --project


def test_project_flag_resolves_from_root(tmp_path):
    make_project(tmp_path, {
        "lib/__init__.py": "",
        "lib/util.py": "def util_fn():\n    pass\n",
        "app/main.py": "from lib.util import util_fn\n\nutil_fn\n",
    })
    defs = nav_at("infer", tmp_path, "app/main.py", "util_fn", project=tmp_path)
    assert len(defs) == 1
    assert defs[0]["full_name"] == "lib.util.util_fn"
    assert pos(defs[0]) == ("lib/util.py", 1, 4)
    defs = nav_at("goto", tmp_path, "app/main.py", "util_fn", follow=True, project=tmp_path)
    assert [pos(d) for d in defs] == [("lib/util.py", 1, 4)]
    # without --project the root is app/, so lib is not found
    assert nav_at("infer", tmp_path, "app/main.py", "util_fn") == []


def test_project_flag_module_path_and_full_name_of_current_file(tmp_path):
    make_project(tmp_path, {
        "app/__init__.py": "",
        "app/main.py": "class Local:\n    pass\n\nLocal\n",
    })
    defs = nav_at("goto", tmp_path, "app/main.py", "Local", project=tmp_path)
    assert len(defs) == 1
    assert defs[0]["module_path"] == "app/main.py"
    assert defs[0]["full_name"] == "app.main.Local"
    defs = nav_at("goto", tmp_path, "app/main.py", "Local")
    assert defs[0]["module_path"] == "main.py"
    assert defs[0]["full_name"] == "main.Local"


def test_project_flag_on_complete(tmp_path):
    make_project(tmp_path, {
        "lib/__init__.py": "",
        "lib/util.py": "def util_fn():\n    pass\n",
        "app/main.py": "from lib import util\nutil.util_",
    })
    comps = complete_end(tmp_path, "app/main.py", project=tmp_path)
    assert names(comps) == ["util_fn"]
    assert comps[0]["complete"] == "fn"
    assert complete_end(tmp_path, "app/main.py") == []


# ---------------------------------------------------------------- relative imports


def test_relative_imports(tmp_path):
    make_project(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/a.py": "from .b import bee\nfrom . import c\nfrom .sub.d import dee\n\nbee\nc.cee\ndee\n",
        "pkg/b.py": "def bee():\n    pass\n",
        "pkg/c.py": "def cee():\n    pass\n",
        "pkg/sub/__init__.py": "",
        "pkg/sub/d.py": "from ..b import bee as dee\n",
    })
    defs = nav_at("infer", tmp_path, "pkg/a.py", "bee", project=tmp_path)
    assert [d["full_name"] for d in defs] == ["pkg.b.bee"]
    assert pos(defs[0]) == ("pkg/b.py", 1, 4)
    defs = nav_at("infer", tmp_path, "pkg/a.py", "cee", project=tmp_path)
    assert [d["full_name"] for d in defs] == ["pkg.c.cee"]
    defs = nav_at("infer", tmp_path, "pkg/a.py", "dee", project=tmp_path)
    assert [d["full_name"] for d in defs] == ["pkg.b.bee"]
    defs = nav_at("goto", tmp_path, "pkg/a.py", "dee", follow=True, project=tmp_path)
    assert [pos(d) for d in defs] == [("pkg/b.py", 1, 4)]


def test_relative_import_above_root_unresolvable(tmp_path):
    make_project(tmp_path, {
        "outside.py": "def out_fn():\n    pass\n",
        "proj/__init__.py": "",
        "proj/main.py": "from ..outside import out_fn\n\nout_fn\n",
    })
    root = tmp_path / "proj"
    assert nav_at("infer", tmp_path, "proj/main.py", "out_fn", project=root) == []
    defs = nav_at("goto", tmp_path, "proj/main.py", "out_fn", follow=True, project=root)
    assert [pos(d) for d in defs] == [("main.py", 1, 22)]


# ---------------------------------------------------------------- star imports


def test_star_import_without_all(tmp_path):
    make_project(tmp_path, {
        "stars.py": "def pub_fn():\n    pass\n\ndef _priv_fn():\n    pass\n\nPUB = 1\n",
        "main.py": "from stars import *\n\npub_fn\n_priv_fn\n",
    })
    defs = nav_at("infer", tmp_path, "main.py", "pub_fn")
    assert [d["full_name"] for d in defs] == ["stars.pub_fn"]
    assert nav_at("infer", tmp_path, "main.py", "_priv_fn") == []
    defs = nav_at("goto", tmp_path, "main.py", "pub_fn", follow=True)
    assert [pos(d) for d in defs] == [("stars.py", 1, 4)]


def test_star_import_with_all(tmp_path):
    make_project(tmp_path, {
        "stars.py": (
            "__all__ = ['listed', '_hidden_listed']\n"
            "def listed():\n    pass\n"
            "def unlisted():\n    pass\n"
            "def _hidden_listed():\n    pass\n"
        ),
        "main.py": "from stars import *\n\nlisted\nunlisted\n_hidden_listed\n",
    })
    assert [d["full_name"] for d in nav_at("infer", tmp_path, "main.py", "\nlisted\n", offset=1)] == ["stars.listed"]
    assert nav_at("infer", tmp_path, "main.py", "unlisted") == []
    assert [d["full_name"] for d in nav_at("infer", tmp_path, "main.py", "_hidden_listed")] == [
        "stars._hidden_listed"
    ]


def test_star_import_completion(tmp_path):
    make_project(tmp_path, {
        "stars.py": "def starry_pub():\n    pass\n\ndef _starry_priv():\n    pass\n",
        "main.py": "from stars import *\nstarry",
    })
    assert names(complete_end(tmp_path, "main.py")) == ["starry_pub"]


# ---------------------------------------------------------------- errors


def test_circular_imports_terminate(tmp_path):
    make_project(tmp_path, {
        "a.py": "import b\nA_VAL = 1\n\ndef a_fn():\n    return b.b_fn()\n",
        "b.py": "import a\nB_VAL = 'x'\n\ndef b_fn():\n    return a.a_fn()\n",
        "main.py": "from a import A_VAL, a_fn\nfrom b import *\n\nA_VAL\nB_VAL\nr = a_fn()\nr\n",
    })
    defs = nav_at("infer", tmp_path, "main.py", "A_VAL")
    assert [d["full_name"] for d in defs] == ["builtins.int"]
    defs = nav_at("infer", tmp_path, "main.py", "B_VAL")
    assert [d["full_name"] for d in defs] == ["builtins.str"]
    # a recursive cross-module call must not hang; result content is free
    nav_at("infer", tmp_path, "main.py", "r")
    nav_at("goto", tmp_path, "main.py", "A_VAL", follow=True)
    complete_end(tmp_path, "main.py")


def test_circular_from_imports_terminate(tmp_path):
    make_project(tmp_path, {
        "a.py": "from b import thing\n",
        "b.py": "from a import thing\n",
        "main.py": "from a import thing\nthing\n",
    })
    assert nav_at("infer", tmp_path, "main.py", "thing") == []
    defs = nav_at("goto", tmp_path, "main.py", "thing", follow=True)
    assert len(defs) <= 1


def test_syntax_error_in_imported_file(tmp_path):
    make_project(tmp_path, {
        "broken.py": "def good_fn():\n    return 1\n\ndef bad(:\n    pass\n",
        "main.py": "from broken import good_fn\nimport broken\n\ngood_fn\nbroken.go",
    })
    defs = nav_at("infer", tmp_path, "main.py", "good_fn", -1)
    assert [d["full_name"] for d in defs] == ["broken.good_fn"]
    assert pos(defs[0]) == ("broken.py", 1, 4)
    assert "good_fn" in names(complete_end(tmp_path, "main.py"))


# ---------------------------------------------------------------- import completion


COMPLETE_PROJECT = {
    "helper.py": "def helper_fn():\n    pass\n\nhelper_var = 1\n_helper_private = 2\n",
    "helpkg/__init__.py": "",
    "helpkg/inner.py": "def inner_fn():\n    pass\n\nclass InnerClass:\n    pass\n",
    "helpns/mod.py": "X = 1\n",
    "exported.py": "__all__ = ['exp_a', 'exp_c']\nexp_a = 1\nexp_b = 2\nexp_c = 3\n",
}


def test_import_completes_project_modules(tmp_path):
    make_project(tmp_path, dict(COMPLETE_PROJECT, **{"main.py": "import hel"}))
    comps = complete_end(tmp_path, "main.py")
    ns = names(comps)
    assert {"helper", "helpkg", "helpns"} <= set(ns)
    assert all(n.startswith("hel") for n in ns)
    h = next(c for c in comps if c["name"] == "helper")
    assert h["type"] == "module"
    assert h["complete"] == "per"


def test_import_completes_stdlib_modules(tmp_path):
    make_project(tmp_path, {"main.py": "import jso"})
    assert "json" in names(complete_end(tmp_path, "main.py"))


def test_import_completes_submodule(tmp_path):
    make_project(tmp_path, dict(COMPLETE_PROJECT, **{"main.py": "import helpkg.in"}))
    comps = complete_end(tmp_path, "main.py")
    assert names(comps) == ["inner"]
    assert comps[0]["complete"] == "ner"


def test_from_import_names_in_module(tmp_path):
    make_project(tmp_path, dict(COMPLETE_PROJECT, **{"main.py": "from helper import "}))
    ns = names(complete_end(tmp_path, "main.py"))
    assert "helper_fn" in ns and "helper_var" in ns
    assert "_helper_private" not in ns


def test_from_import_prefix(tmp_path):
    make_project(tmp_path, dict(COMPLETE_PROJECT, **{"main.py": "from helper import helper_f"}))
    comps = complete_end(tmp_path, "main.py")
    assert names(comps) == ["helper_fn"]
    assert comps[0]["complete"] == "n"
    assert comps[0]["type"] == "function"


def test_from_import_uses_all(tmp_path):
    make_project(tmp_path, dict(COMPLETE_PROJECT, **{"main.py": "from exported import exp"}))
    assert names(complete_end(tmp_path, "main.py")) == ["exp_a", "exp_c"]


def test_from_submodule_import(tmp_path):
    make_project(tmp_path, dict(COMPLETE_PROJECT, **{"main.py": "from helpkg.inner import In"}))
    comps = complete_end(tmp_path, "main.py")
    assert names(comps) == ["InnerClass"]
    assert comps[0]["type"] == "class"


def test_from_package_import_lists_submodules(tmp_path):
    make_project(tmp_path, dict(COMPLETE_PROJECT, **{"main.py": "from helpkg import "}))
    comps = complete_end(tmp_path, "main.py")
    inner = [c for c in comps if c["name"] == "inner"]
    assert inner and inner[0]["type"] == "module"


def test_from_package_dotted_completion(tmp_path):
    make_project(tmp_path, dict(COMPLETE_PROJECT, **{"main.py": "from helpkg.in"}))
    assert names(complete_end(tmp_path, "main.py")) == ["inner"]


def test_from_unknown_module_import_empty(tmp_path):
    make_project(tmp_path, {"main.py": "from nonexistent_pkg_qq import "})
    assert complete_end(tmp_path, "main.py") == []


# ---------------------------------------------------------------- attribute completion


def test_module_attribute_completion(tmp_path):
    make_project(tmp_path, dict(COMPLETE_PROJECT, **{"main.py": "import helper\nhelper.helper_"}))
    comps = complete_end(tmp_path, "main.py")
    assert names(comps) == ["helper_fn", "helper_var"]
    assert comps[0]["type"] == "function"


def test_imported_class_instance_attribute_completion(tmp_path):
    make_project(tmp_path, dict(PKG, **{"main.py": "from pkg.core import Engine\ne = Engine()\ne.sta"}))
    comps = complete_end(tmp_path, "main.py")
    assert names(comps) == ["start"]
    assert comps[0]["type"] == "function"


def test_dotted_import_attribute_completion(tmp_path):
    make_project(tmp_path, dict(PKG, **{"main.py": "import pkg.sub.tools\npkg.sub.tools.to"}))
    assert names(complete_end(tmp_path, "main.py")) == ["tool"]


def test_unresolvable_module_attribute_completion_empty(tmp_path):
    make_project(tmp_path, {"main.py": "import nonexistent_pkg_qq\nnonexistent_pkg_qq.a"})
    assert complete_end(tmp_path, "main.py") == []
