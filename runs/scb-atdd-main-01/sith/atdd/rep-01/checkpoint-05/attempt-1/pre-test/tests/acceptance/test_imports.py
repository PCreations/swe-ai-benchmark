"""Acceptance tests for cross-file import resolution (checkpoint 3)."""
import json

import pytest

from conftest import MARK, ROOT, names, run_sith

KEYS = {"name", "type", "full_name", "module_path", "line", "column", "description", "docstring"}


def put(base, rel, text):
    p = base.joinpath(*rel.split("/"))
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def locate(src):
    assert src.count(MARK) == 1
    idx = src.index(MARK)
    before = src[:idx]
    return before.count("\n") + 1, len(before.split("\n")[-1]), src.replace(MARK, "")


def _ok_json(r):
    assert r.returncode == 0, r.stderr.decode(errors="replace")
    out = r.stdout.decode("utf-8")
    assert out.endswith("\n")
    return json.loads(out)


def nav(base, cmd, rel, src, *extra, project=None, cwd=None):
    line, col, text = locate(src)
    path = put(base, rel, text)
    args = [cmd, path, line, col, *extra]
    if project is not None:
        args += ["--project", project]
    data = _ok_json(run_sith(*args, cwd=cwd or ROOT))
    defs = data["definitions"]
    assert isinstance(defs, list)
    for d in defs:
        assert KEYS <= set(d), d
    return defs


def comp(base, rel, src, project=None):
    line, col, text = locate(src)
    path = put(base, rel, text)
    args = ["complete", path, line, col]
    if project is not None:
        args += ["--project", project]
    data = _ok_json(run_sith(*args, cwd=ROOT))
    assert isinstance(data["completions"], list)
    return data["completions"]


def short(defs):
    return [(d["name"], d["module_path"], d["line"], d["column"]) for d in defs]


HELPER = (
    '"""Helper module."""\n'           # 1
    "\n"                               # 2
    "def hfn(a):\n"                    # 3
    "    '''Help.'''\n"                # 4
    "    return a\n"                   # 5
    "\n"                               # 6
    "class Widget:\n"                  # 7
    "    def spin(self):\n"            # 8
    "        return 1\n"               # 9
    "    def _secret(self):\n"         # 10
    "        pass\n"                   # 11
    "\n"                               # 12
    "COUNT = 3\n"                      # 13
    "_private = 4\n"                   # 14
)


# ------------------------------------------------------------ goto --follow-imports


def test_goto_default_returns_import_statement(tmp_path):
    put(tmp_path, "helper.py", HELPER)
    defs = nav(tmp_path, "goto", "main.py", "\nfrom helper import hfn\nhf<|>n(1)\n")
    assert len(defs) == 1
    assert defs[0]["module_path"] == "main.py"
    assert defs[0]["line"] == 2
    assert defs[0]["name"] == "hfn"


def test_goto_follow_imports_function(tmp_path):
    put(tmp_path, "helper.py", HELPER)
    defs = nav(tmp_path, "goto", "main.py", "from helper import hfn\nhf<|>n(1)\n", "--follow-imports")
    assert len(defs) == 1
    d = defs[0]
    assert (d["name"], d["module_path"], d["line"], d["column"]) == ("hfn", "helper.py", 3, 4)
    assert d["type"] == "function"
    assert d["full_name"] == "helper.hfn"
    assert d["docstring"] == "Help."


def test_goto_follow_imports_class_with_alias(tmp_path):
    put(tmp_path, "helper.py", HELPER)
    defs = nav(tmp_path, "goto", "main.py",
               "from helper import Widget as W\nw = <|>W()\n", "--follow-imports")
    assert short(defs) == [("Widget", "helper.py", 7, 6)]
    assert defs[0]["type"] == "class"
    assert defs[0]["full_name"] == "helper.Widget"


def test_goto_follow_imports_on_import_line_itself(tmp_path):
    put(tmp_path, "helper.py", HELPER)
    defs = nav(tmp_path, "goto", "main.py", "from helper import <|>COUNT\n", "--follow-imports")
    assert short(defs) == [("COUNT", "helper.py", 13, 0)]


def test_goto_follow_imports_through_chain(tmp_path):
    put(tmp_path, "c.py", "\n\ndef deep():\n    pass\n")
    put(tmp_path, "b.py", "from c import deep\n")
    put(tmp_path, "a.py", "from b import deep as d2\n")
    defs = nav(tmp_path, "goto", "main.py", "from a import d2\n<|>d2()\n", "--follow-imports")
    assert short(defs) == [("deep", "c.py", 3, 4)]
    assert defs[0]["full_name"] == "c.deep"


def test_goto_follow_imports_module_attribute(tmp_path):
    put(tmp_path, "helper.py", HELPER)
    defs = nav(tmp_path, "goto", "main.py", "import helper\nhelper.Wid<|>get\n", "--follow-imports")
    assert short(defs) == [("Widget", "helper.py", 7, 6)]


def test_goto_follow_imports_unresolvable_falls_back(tmp_path):
    defs = nav(tmp_path, "goto", "main.py",
               "\nfrom nonexistent_zzq_mod import thing\n<|>thing\n", "--follow-imports")
    assert len(defs) == 1
    assert defs[0]["module_path"] == "main.py"
    assert defs[0]["line"] == 2


def test_goto_follow_imports_stdlib_falls_back(tmp_path):
    defs = nav(tmp_path, "goto", "main.py",
               "\n\nfrom json import dumps\n<|>dumps\n", "--follow-imports")
    assert len(defs) == 1
    assert defs[0]["module_path"] == "main.py"
    assert defs[0]["line"] == 3


def test_goto_follow_imports_local_name_unchanged(tmp_path):
    defs = nav(tmp_path, "goto", "main.py", "zz = 1\nprint(<|>zz)\n", "--follow-imports")
    assert short(defs) == [("zz", "main.py", 1, 0)]


# ------------------------------------------------------------ infer across files


def test_infer_imported_class_instance(tmp_path):
    put(tmp_path, "helper.py", HELPER)
    defs = nav(tmp_path, "infer", "main.py", "from helper import Widget\nw = Widget()\n<|>w\n")
    assert len(defs) == 1
    d = defs[0]
    assert (d["name"], d["type"], d["full_name"]) == ("Widget", "instance", "helper.Widget")
    assert (d["module_path"], d["line"], d["column"]) == ("helper.py", 7, 6)


def test_infer_imported_method_return(tmp_path):
    put(tmp_path, "helper.py", HELPER)
    defs = nav(tmp_path, "infer", "main.py", "import helper\nr = helper.Widget().spin()\n<|>r\n")
    assert [d["full_name"] for d in defs] == ["builtins.int"]


def test_infer_imported_variable(tmp_path):
    put(tmp_path, "helper.py", HELPER)
    defs = nav(tmp_path, "infer", "main.py", "from helper import COUNT\n<|>COUNT\n")
    assert [d["full_name"] for d in defs] == ["builtins.int"]


def test_infer_chain_reexport(tmp_path):
    put(tmp_path, "c.py", "class Deep:\n    pass\n")
    put(tmp_path, "b.py", "from c import Deep\n")
    defs = nav(tmp_path, "infer", "main.py", "import b\nx = b.Deep()\n<|>x\n")
    assert [(d["type"], d["full_name"], d["module_path"]) for d in defs] == [
        ("instance", "c.Deep", "c.py")]


def test_infer_nonexistent_module_empty(tmp_path):
    assert nav(tmp_path, "infer", "main.py", "from nope_zzq import thing\n<|>thing\n") == []
    assert nav(tmp_path, "infer", "main.py", "import nope_zzq\nnope_zzq.<|>thing\n") == []


# ------------------------------------------------------------ packages / project root


def _pkg(tmp_path):
    put(tmp_path, "pkg/__init__.py", "from .core import Engine\n")
    put(tmp_path, "pkg/core.py", "class Engine:\n    def run(self):\n        return 'ok'\n")
    put(tmp_path, "pkg/sub/__init__.py", "")
    put(tmp_path, "pkg/sub/leaf.py", "\ndef leaf_fn():\n    return 1.5\n")
    put(tmp_path, "pkg/sub/rel.py",
        "from ..core import Engine\nfrom . import leaf\nfrom .leaf import leaf_fn\n")


def test_infer_package_submodule_paths(tmp_path):
    _pkg(tmp_path)
    defs = nav(tmp_path, "infer", "main.py", "from pkg.sub.leaf import leaf_fn\n<|>leaf_fn\n")
    assert len(defs) == 1
    d = defs[0]
    assert d["full_name"] == "pkg.sub.leaf.leaf_fn"
    assert d["module_path"] == "pkg/sub/leaf.py"
    assert (d["line"], d["column"]) == (2, 4)


def test_infer_package_init_module(tmp_path):
    _pkg(tmp_path)
    defs = nav(tmp_path, "infer", "main.py", "import pkg\n<|>pkg\n")
    assert len(defs) == 1
    assert defs[0]["type"] == "module"
    assert defs[0]["module_path"] == "pkg/__init__.py"
    assert defs[0]["full_name"] == "pkg"


def test_infer_dotted_import_attribute(tmp_path):
    _pkg(tmp_path)
    defs = nav(tmp_path, "infer", "main.py", "import pkg.sub.leaf\nr = pkg.sub.leaf.leaf_fn()\n<|>r\n")
    assert [d["full_name"] for d in defs] == ["builtins.float"]


def test_relative_imports_with_project(tmp_path):
    _pkg(tmp_path)
    src = "from ..core import Engine\nfrom . import leaf\nfrom .leaf import leaf_fn\n<|>Engine\n"
    defs = nav(tmp_path, "infer", "pkg/sub/rel.py", src, project=tmp_path)
    assert [(d["type"], d["full_name"], d["module_path"]) for d in defs] == [
        ("class", "pkg.core.Engine", "pkg/core.py")]


def test_relative_import_of_sibling_module(tmp_path):
    _pkg(tmp_path)
    src = "from . import leaf\nr = leaf.leaf_fn()\n<|>r\n"
    defs = nav(tmp_path, "infer", "pkg/sub/rel.py", src, project=tmp_path)
    assert [d["full_name"] for d in defs] == ["builtins.float"]


def test_relative_import_goto_follow(tmp_path):
    _pkg(tmp_path)
    src = "from .leaf import leaf_fn\n<|>leaf_fn()\n"
    defs = nav(tmp_path, "goto", "pkg/sub/rel.py", src, "--follow-imports", project=tmp_path)
    assert short(defs) == [("leaf_fn", "pkg/sub/leaf.py", 2, 4)]


def test_relative_import_from_init(tmp_path):
    _pkg(tmp_path)
    defs = nav(tmp_path, "infer", "main.py", "from pkg import Engine\nr = Engine().run()\n<|>r\n")
    assert [d["full_name"] for d in defs] == ["builtins.str"]


def test_relative_import_above_root_unresolvable(tmp_path):
    put(tmp_path, "outside.py", "X = 1\n")
    put(tmp_path, "proj/pkg/__init__.py", "")
    src = "from ...outside import X\n<|>X\n"
    defs = nav(tmp_path, "infer", "proj/pkg/m.py", src, project=tmp_path / "proj")
    assert defs == []


def test_project_flag_changes_module_names(tmp_path):
    _pkg(tmp_path)
    # project = tmp_path: file inside pkg/sub gets a dotted name
    defs = nav(tmp_path, "infer", "pkg/sub/user.py",
               "def local_fn():\n    pass\n<|>local_fn\n", project=tmp_path)
    assert defs[0]["full_name"] == "pkg.sub.user.local_fn"
    assert defs[0]["module_path"] == "pkg/sub/user.py"


def test_default_project_root_is_file_dir(tmp_path):
    put(tmp_path, "proj/helper.py", HELPER)
    defs = nav(tmp_path, "infer", "proj/main.py", "from helper import hfn\n<|>hfn\n")
    assert len(defs) == 1
    assert defs[0]["module_path"] == "helper.py"
    assert defs[0]["full_name"] == "helper.hfn"


def test_project_root_used_for_absolute_imports(tmp_path):
    _pkg(tmp_path)
    src = "from pkg.core import Engine\n<|>Engine\n"
    # inside pkg/sub with project root at tmp_path: `pkg` resolvable
    defs = nav(tmp_path, "infer", "pkg/sub/user2.py", src, project=tmp_path)
    assert [(d["full_name"], d["module_path"]) for d in defs] == [("pkg.core.Engine", "pkg/core.py")]


def test_namespace_package(tmp_path):
    put(tmp_path, "ns/mod.py", "\ndef nfn():\n    return 1\n")
    defs = nav(tmp_path, "goto", "main.py", "from ns.mod import nfn\n<|>nfn\n", "--follow-imports")
    assert short(defs) == [("nfn", "ns/mod.py", 2, 4)]
    assert defs[0]["full_name"] == "ns.mod.nfn"


def test_project_module_shadows_stdlib_order(tmp_path):
    # project root is searched before the standard library
    put(tmp_path, "json.py", "def only_here_zz():\n    pass\n")
    defs = nav(tmp_path, "goto", "main.py",
               "import json\njson.only_here<|>_zz\n", "--follow-imports")
    assert short(defs) == [("only_here_zz", "json.py", 1, 4)]


# ------------------------------------------------------------ star imports


def test_star_import_without_all(tmp_path):
    put(tmp_path, "helper.py", HELPER)
    defs = nav(tmp_path, "infer", "main.py", "from helper import *\n<|>Widget\n")
    assert [(d["type"], d["full_name"]) for d in defs] == [("class", "helper.Widget")]
    assert nav(tmp_path, "infer", "main.py", "from helper import *\n<|>_private\n") == []


def test_star_import_with_all(tmp_path):
    put(tmp_path, "m.py", "__all__ = ['_shown']\n_shown = 1\nhidden = 2\n")
    assert [d["full_name"] for d in
            nav(tmp_path, "infer", "main.py", "from m import *\n<|>_shown\n")] == ["builtins.int"]
    assert nav(tmp_path, "infer", "main.py", "from m import *\n<|>hidden\n") == []


def test_star_import_completion(tmp_path):
    put(tmp_path, "helper.py", HELPER)
    got = names(comp(tmp_path, "main.py", "from helper import *\nWid<|>\n"))
    assert "Widget" in got


def test_star_import_goto_follow(tmp_path):
    put(tmp_path, "helper.py", HELPER)
    defs = nav(tmp_path, "goto", "main.py", "from helper import *\n<|>hfn\n", "--follow-imports")
    assert short(defs) == [("hfn", "helper.py", 3, 4)]


# ------------------------------------------------------------ import completions


def test_complete_import_local_modules(tmp_path):
    put(tmp_path, "zzalpha.py", "")
    put(tmp_path, "zzbeta/__init__.py", "")
    put(tmp_path, "other.py", "")
    comps = comp(tmp_path, "main.py", "import zz<|>\n")
    assert names(comps) == ["zzalpha", "zzbeta"]
    assert comps[0]["complete"] == "alpha"
    assert all(c["type"] == "module" for c in comps)


def test_complete_import_empty_prefix_includes_local_and_stdlib(tmp_path):
    put(tmp_path, "zzalpha.py", "")
    got = names(comp(tmp_path, "main.py", "import <|>\n"))
    assert "zzalpha" in got
    assert "json" in got and "os" in got
    assert len(got) == len(set(got))


def test_complete_import_stdlib_prefix(tmp_path):
    got = names(comp(tmp_path, "main.py", "import jso<|>\n"))
    assert "json" in got


def test_complete_from_module_import_names(tmp_path):
    put(tmp_path, "helper.py", HELPER)
    comps = comp(tmp_path, "main.py", "from helper import <|>\n")
    got = names(comps)
    assert {"hfn", "Widget", "COUNT"} <= set(got)
    assert "_private" not in got
    assert by(comps, "hfn")["type"] == "function"
    assert by(comps, "Widget")["type"] == "class"


def test_complete_from_module_import_prefix(tmp_path):
    put(tmp_path, "m.py", "def aa_one():\n    pass\naa_two = 1\nbb = 2\n")
    comps = comp(tmp_path, "main.py", "from m import aa<|>\n")
    assert names(comps) == ["aa_one", "aa_two"]
    assert comps[0]["complete"] == "_one"


def test_complete_from_module_import_uses_all(tmp_path):
    put(tmp_path, "m.py", "__all__ = ['exported']\nexported = 1\nnot_exported = 2\n")
    got = names(comp(tmp_path, "main.py", "from m import <|>\n"))
    assert "exported" in got
    assert "not_exported" not in got


def test_complete_from_submodule_import(tmp_path):
    _pkg(tmp_path)
    got = names(comp(tmp_path, "main.py", "from pkg.sub.leaf import <|>\n"))
    assert "leaf_fn" in got


def test_complete_from_package_import_includes_submodule(tmp_path):
    _pkg(tmp_path)
    got = names(comp(tmp_path, "main.py", "from pkg.sub import le<|>\n"))
    assert "leaf" in got


def test_complete_from_stdlib_import(tmp_path):
    got = names(comp(tmp_path, "main.py", "from json import du<|>\n"))
    assert got == ["dump", "dumps"]


def test_complete_from_nonexistent_module_empty(tmp_path):
    assert comp(tmp_path, "main.py", "from nope_zzq import <|>\n") == []


def test_complete_from_import_second_name(tmp_path):
    put(tmp_path, "m.py", "def aa_one():\n    pass\naa_two = 1\nbb = 2\n")
    got = names(comp(tmp_path, "main.py", "from m import bb, aa_t<|>\n"))
    assert got == ["aa_two"]


def test_complete_import_with_project_flag(tmp_path):
    _pkg(tmp_path)
    # `pkg` is only importable from the project root, not from pkg/sub
    got = names(comp(tmp_path, "pkg/sub/x.py", "from pkg.core import Eng<|>\n", project=tmp_path))
    assert got == ["Engine"]


def test_complete_dotted_import_submodule(tmp_path):
    _pkg(tmp_path)
    got = names(comp(tmp_path, "main.py", "import pkg.su<|>\n"))
    assert "sub" in got


# ------------------------------------------------------------ cross-file attributes


def test_complete_attribute_of_imported_instance(tmp_path):
    put(tmp_path, "helper.py", HELPER)
    comps = comp(tmp_path, "main.py", "from helper import Widget\nw = Widget()\nw.<|>\n")
    got = names(comps)
    assert "spin" in got
    assert by(comps, "spin")["type"] == "function"


def test_complete_attribute_of_dotted_module(tmp_path):
    _pkg(tmp_path)
    got = names(comp(tmp_path, "main.py", "import pkg.sub.leaf\npkg.sub.leaf.<|>\n"))
    assert "leaf_fn" in got


def test_complete_attribute_of_reexported_class(tmp_path):
    _pkg(tmp_path)
    got = names(comp(tmp_path, "main.py", "from pkg import Engine\nEngine().r<|>\n"))
    assert got == ["run"]


def test_complete_attribute_of_nonexistent_module_empty(tmp_path):
    assert comp(tmp_path, "main.py", "import nope_zzq\nnope_zzq.<|>\n") == []


# ------------------------------------------------------------ robustness


def test_circular_imports_terminate(tmp_path):
    put(tmp_path, "ca.py", "A_VAL = 1\nfrom cb import B_VAL\n")
    put(tmp_path, "cb.py", "B_VAL = 'b'\nfrom ca import A_VAL\n")
    defs = nav(tmp_path, "infer", "main.py", "from ca import B_VAL\n<|>B_VAL\n")
    assert [d["full_name"] for d in defs] == ["builtins.str"]
    defs = nav(tmp_path, "goto", "main.py", "from ca import A_VAL\n<|>A_VAL\n", "--follow-imports")
    assert short(defs) == [("A_VAL", "ca.py", 1, 0)]
    got = names(comp(tmp_path, "main.py", "import ca\nca.<|>\n"))
    assert "A_VAL" in got


def test_self_import_terminates(tmp_path):
    put(tmp_path, "selfie.py", "from selfie import *\nfrom selfie import thing\nthing = 1\n")
    defs = nav(tmp_path, "infer", "main.py", "import selfie\nselfie.<|>thing\n")
    assert all(KEYS <= set(d) for d in defs)


def test_syntax_error_in_imported_file(tmp_path):
    put(tmp_path, "broken.py", "def good():\n    return 1\n\ndef bad(:\n    pass\n")
    defs = nav(tmp_path, "goto", "main.py", "from broken import good\n<|>good\n", "--follow-imports")
    assert short(defs) == [("good", "broken.py", 1, 4)]


def by(comps, name):
    for c in comps:
        if c["name"] == name:
            return c
    raise AssertionError(f"{name!r} not in {names(comps)[:50]}")
