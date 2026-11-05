"""Acceptance tests for checkpoint 3: cross-file import resolution."""
import json
import textwrap

import pytest

from conftest import MARK, names, run_sith


FIELDS = {"name", "type", "full_name", "module_path", "line", "column", "description", "docstring"}


class Project:
    def __init__(self, root):
        self.root = root

    def write(self, rel, content=""):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(content), encoding="utf-8")
        return p

    def _prepare(self, rel, source):
        source = textwrap.dedent(source)
        assert source.count(MARK) == 1
        idx = source.index(MARK)
        before = source[:idx]
        line = before.count("\n") + 1
        col = len(before) - (before.rfind("\n") + 1)
        path = self.write(rel, source.replace(MARK, ""))
        return path, line, col

    def run(self, cmd, rel, source, *extra, project=None):
        path, line, col = self._prepare(rel, source)
        args = [cmd, path, line, col, *extra]
        if project is not None:
            args += ["--project", project]
        return run_sith(*args)

    def nav(self, cmd, source, *extra, rel="main.py", project=None):
        proc = self.run(cmd, rel, source, *extra, project=project)
        assert proc.returncode == 0, proc.stderr.decode(errors="replace")
        data = json.loads(proc.stdout.decode("utf-8"))
        assert list(data.keys()) == ["definitions"]
        for d in data["definitions"]:
            assert set(d.keys()) == FIELDS, d
        return data["definitions"]

    def infer(self, source, **kw):
        return self.nav("infer", source, **kw)

    def goto(self, source, follow=False, **kw):
        extra = ["--follow-imports"] if follow else []
        return self.nav("goto", source, *extra, **kw)

    def complete(self, source, rel="main.py", project=None):
        proc = self.run("complete", rel, source, project=project)
        assert proc.returncode == 0, proc.stderr.decode(errors="replace")
        data = json.loads(proc.stdout.decode("utf-8"))
        return data["completions"]


@pytest.fixture
def proj(tmp_path):
    p = Project(tmp_path)
    p.write("pkg/__init__.py", "PKG_CONST = 1\n")
    p.write("pkg/mod.py", '''\
        def helper(x):
            """Helps."""
            return x

        class Widget:
            def spin(self):
                pass
            def _hidden(self):
                pass

        _private_thing = 1
        ''')
    p.write("pkg/sub/__init__.py", "")
    p.write("pkg/sub/deep.py", "def deep_fn():\n    pass\n")
    return p


def one(defs):
    assert len(defs) == 1, defs
    return defs[0]


def loc(d):
    return d["module_path"], d["line"], d["column"]


# ---------------------------------------------------------------- goto without --follow-imports

def test_goto_default_returns_from_import_statement(proj):
    d = one(proj.goto("from pkg.mod import helper\n<|>helper(1)\n"))
    assert loc(d) == ("main.py", 1, 20)
    assert d["name"] == "helper"


def test_goto_default_returns_import_statement_for_module(proj):
    d = one(proj.goto("import pkg.mod\nimport os\n<|>os\n"))
    assert loc(d) == ("main.py", 2, 7)


# ---------------------------------------------------------------- goto --follow-imports

def test_goto_follow_imports_function(proj):
    d = one(proj.goto("from pkg.mod import helper\n<|>helper(1)\n", follow=True))
    assert d["type"] == "function"
    assert loc(d) == ("pkg/mod.py", 1, 4)
    assert d["full_name"] == "pkg.mod.helper"
    assert d["description"] == "def helper(x)"
    assert "Helps." in d["docstring"]


def test_goto_follow_imports_class(proj):
    d = one(proj.goto("from pkg.mod import Widget\nw = <|>Widget()\n", follow=True))
    assert d["type"] == "class"
    assert loc(d) == ("pkg/mod.py", 5, 6)
    assert d["full_name"] == "pkg.mod.Widget"


def test_goto_follow_imports_aliased(proj):
    d = one(proj.goto("from pkg.mod import helper as h\n<|>h(1)\n", follow=True))
    assert loc(d) == ("pkg/mod.py", 1, 4)


def test_goto_follow_imports_chain(proj):
    proj.write("reexport.py", "from pkg.mod import helper\n")
    proj.write("reexport2.py", "from reexport import helper\n")
    d = one(proj.goto("from reexport2 import helper\n<|>helper\n", follow=True))
    assert loc(d) == ("pkg/mod.py", 1, 4)
    assert d["full_name"] == "pkg.mod.helper"


def test_goto_follow_imports_attribute_of_module(proj):
    d = one(proj.goto("import pkg.mod\npkg.mod.<|>helper(1)\n", follow=True))
    assert loc(d) == ("pkg/mod.py", 1, 4)


def test_goto_follow_unresolvable_falls_back_to_import(proj):
    d = one(proj.goto("from nosuch_thirdparty_mod import thing\n<|>thing\n", follow=True))
    assert loc(d) == ("main.py", 1, 35)
    assert d["name"] == "thing"


def test_goto_follow_missing_name_in_found_module_falls_back(proj):
    d = one(proj.goto("from pkg.mod import not_there\n<|>not_there\n", follow=True))
    assert loc(d) == ("main.py", 1, 20)


def test_goto_follow_flag_without_imports_is_harmless(proj):
    d = one(proj.goto("def local():\n    pass\n<|>local()\n", follow=True))
    assert loc(d) == ("main.py", 1, 4)


# ---------------------------------------------------------------- infer across files

def test_infer_from_import_in_package(proj):
    d = one(proj.infer("from pkg.mod import helper\n<|>helper\n"))
    assert d["type"] == "function"
    assert d["full_name"] == "pkg.mod.helper"
    assert loc(d) == ("pkg/mod.py", 1, 4)


def test_infer_instance_of_imported_class(proj):
    d = one(proj.infer("from pkg.mod import Widget\nw = Widget()\n<|>w\n"))
    assert d["type"] == "instance"
    assert d["full_name"] == "pkg.mod.Widget"
    assert loc(d) == ("pkg/mod.py", 5, 6)


def test_infer_dotted_import_attribute(proj):
    d = one(proj.infer("import pkg.sub.deep\npkg.sub.deep.<|>deep_fn\n"))
    assert d["full_name"] == "pkg.sub.deep.deep_fn"
    assert loc(d) == ("pkg/sub/deep.py", 1, 4)


def test_infer_import_as_module(proj):
    d = one(proj.infer("import pkg.mod as m\n<|>m\n"))
    assert d["type"] == "module"
    assert d["module_path"] == "pkg/mod.py"


def test_infer_from_package_import_submodule(proj):
    d = one(proj.infer("from pkg import mod\nmod.<|>Widget\n"))
    assert d["full_name"] == "pkg.mod.Widget"
    assert d["module_path"] == "pkg/mod.py"


def test_infer_package_init_name(proj):
    d = one(proj.infer("from pkg import PKG_CONST\n<|>PKG_CONST\n"))
    assert d["full_name"] == "builtins.int"


def test_infer_return_type_across_files(proj):
    proj.write("factory.py", "from pkg.mod import Widget\ndef build():\n    return Widget()\n")
    d = one(proj.infer("from factory import build\nx = build()\n<|>x\n"))
    assert d["type"] == "instance"
    assert d["full_name"] == "pkg.mod.Widget"


def test_infer_nonexistent_module_is_empty(proj):
    assert proj.infer("import nosuch_mod_xyz\nnosuch_mod_xyz.<|>attr\n") == []


def test_infer_nonexistent_from_import_is_empty(proj):
    assert proj.infer("from nosuch_mod_xyz import thing\n<|>thing\n") == []


def test_infer_stdlib_module(proj):
    d = one(proj.infer("import json\n<|>json\n"))
    assert d["type"] == "module"
    assert d["name"] == "json"


# ---------------------------------------------------------------- relative imports

def test_relative_import_sibling(proj):
    d = one(proj.infer("from .mod import helper\n<|>helper\n", rel="pkg/user.py",
                       project=proj.root))
    assert d["full_name"] == "pkg.mod.helper"
    assert loc(d) == ("pkg/mod.py", 1, 4)


def test_relative_import_dot_module(proj):
    d = one(proj.infer("from . import mod\nmod.<|>helper\n", rel="pkg/user.py",
                       project=proj.root))
    assert loc(d) == ("pkg/mod.py", 1, 4)


def test_relative_import_parent(proj):
    d = one(proj.infer("from ..mod import Widget\n<|>Widget\n", rel="pkg/sub/user.py",
                       project=proj.root))
    assert d["full_name"] == "pkg.mod.Widget"
    assert loc(d) == ("pkg/mod.py", 5, 6)


def test_relative_import_goto_follow(proj):
    d = one(proj.goto("from .mod import helper\n<|>helper\n", follow=True,
                      rel="pkg/user.py", project=proj.root))
    assert loc(d) == ("pkg/mod.py", 1, 4)


def test_relative_import_above_root_unresolvable(proj):
    assert proj.infer("from .. import mod\n<|>mod\n", rel="pkg/user.py",
                      project=proj.root / "pkg") == []


def test_relative_import_above_root_goto_follow_falls_back(proj):
    d = one(proj.goto("from ..mod import helper\n<|>helper\n", follow=True,
                      rel="pkg/user.py", project=proj.root / "pkg"))
    # project root is pkg/, so the current file's path is relative to it
    assert loc(d) == ("user.py", 1, 17)


# ---------------------------------------------------------------- --project

def test_project_flag_enables_resolution_from_subdir(proj):
    proj.write("lib.py", "def lib_fn():\n    pass\n")
    d = one(proj.infer("from lib import lib_fn\n<|>lib_fn\n", rel="app/main.py",
                       project=proj.root))
    assert d["full_name"] == "lib.lib_fn"
    assert loc(d) == ("lib.py", 1, 4)


def test_without_project_root_is_file_dir(proj):
    proj.write("lib.py", "def lib_fn():\n    pass\n")
    assert proj.infer("from lib import lib_fn\n<|>lib_fn\n", rel="app/main.py") == []


def test_project_flag_module_path_of_current_file(proj):
    d = one(proj.infer("def here():\n    pass\n<|>here\n", rel="app/main.py",
                       project=proj.root))
    assert d["module_path"] == "app/main.py"
    assert d["full_name"] == "app.main.here"


def test_project_flag_default_goto_import_path(proj):
    d = one(proj.goto("from pkg.mod import helper\n<|>helper\n", rel="app/main.py",
                      project=proj.root))
    assert loc(d) == ("app/main.py", 1, 20)


def test_project_flag_on_complete(proj):
    proj.write("lib.py", "def lib_fn():\n    pass\n")
    n = names(proj.complete("import lib\nlib.lib<|>\n", rel="app/main.py", project=proj.root))
    assert n == ["lib_fn"]


# ---------------------------------------------------------------- star imports

def test_star_import_without_all(proj):
    proj.write("stars.py", "def pub():\n    pass\ndef _priv():\n    pass\n")
    d = one(proj.infer("from stars import *\n<|>pub\n"))
    assert loc(d) == ("stars.py", 1, 4)


def test_star_import_hides_private(proj):
    proj.write("stars.py", "def pub():\n    pass\ndef _priv():\n    pass\n")
    assert proj.infer("from stars import *\n<|>_priv\n") == []


def test_star_import_respects_all(proj):
    proj.write("stars.py", "__all__ = ['_listed']\ndef _listed():\n    pass\ndef unlisted():\n    pass\n")
    d = one(proj.infer("from stars import *\n<|>_listed\n"))
    assert loc(d) == ("stars.py", 2, 4)
    assert proj.infer("from stars import *\n<|>unlisted\n") == []


def test_star_import_names_completed(proj):
    proj.write("stars.py", "def star_alpha():\n    pass\ndef _star_hidden():\n    pass\n")
    n = names(proj.complete("from stars import *\nstar_<|>\n"))
    assert n == ["star_alpha"]


def test_star_import_goto_follow(proj):
    proj.write("stars.py", "def pub():\n    pass\n")
    d = one(proj.goto("from stars import *\n<|>pub\n", follow=True))
    assert loc(d) == ("stars.py", 1, 4)


# ---------------------------------------------------------------- namespace packages

def test_namespace_package_import(proj):
    proj.write("nspkg/inner.py", "class NsThing:\n    pass\n")
    d = one(proj.infer("from nspkg.inner import NsThing\n<|>NsThing\n"))
    assert d["full_name"] == "nspkg.inner.NsThing"
    assert loc(d) == ("nspkg/inner.py", 1, 6)


def test_namespace_package_completion(proj):
    proj.write("nspkg/inner.py", "class NsThing:\n    pass\n")
    assert "inner" in names(proj.complete("from nspkg import <|>\n"))


# ---------------------------------------------------------------- circular / broken imports

def test_circular_import_terminates(proj):
    proj.write("cyc_a.py", "from cyc_b import b_fn\ndef a_fn():\n    pass\n")
    proj.write("cyc_b.py", "from cyc_a import a_fn\ndef b_fn():\n    pass\n")
    d = one(proj.infer("from cyc_a import b_fn\n<|>b_fn\n"))
    assert loc(d) == ("cyc_b.py", 2, 4)


def test_circular_import_goto_follow_terminates(proj):
    proj.write("loop_a.py", "from loop_b import x\n")
    proj.write("loop_b.py", "from loop_a import x\n")
    proc = proj.run("goto", "main.py", "from loop_a import x\n<|>x\n", "--follow-imports")
    assert proc.returncode == 0
    defs = json.loads(proc.stdout)["definitions"]
    assert isinstance(defs, list)


def test_circular_import_completion_terminates(proj):
    proj.write("cyc_a.py", "from cyc_b import *\ndef a_fn():\n    pass\n")
    proj.write("cyc_b.py", "from cyc_a import *\ndef b_fn():\n    pass\n")
    n = names(proj.complete("import cyc_a\ncyc_a.<|>\n"))
    assert "a_fn" in n


def test_syntax_error_in_imported_file(proj):
    proj.write("broken.py", "def good_fn():\n    pass\ndef bad(:\n    pass\n")
    d = one(proj.infer("from broken import good_fn\n<|>good_fn\n"))
    assert loc(d) == ("broken.py", 1, 4)


# ---------------------------------------------------------------- import completions

def test_complete_import_top_level_names(proj):
    proj.write("toolbox.py", "")
    n = names(proj.complete("import pk<|>\n"))
    assert "pkg" in n
    n = names(proj.complete("import tool<|>\n"))
    assert n == ["toolbox"]


def test_complete_import_stdlib_module(proj):
    assert "json" in names(proj.complete("import js<|>\n"))


def test_complete_import_empty_prefix_lists_modules(proj):
    n = names(proj.complete("import <|>\n"))
    assert "pkg" in n
    assert "if" not in n and "print" not in n


def test_complete_import_dotted_submodule(proj):
    n = names(proj.complete("import pkg.<|>\n"))
    assert "mod" in n and "sub" in n


def test_complete_from_import_names(proj):
    n = names(proj.complete("from pkg.mod import <|>\n"))
    assert "helper" in n and "Widget" in n
    assert "abs" not in n and "if" not in n


def test_complete_from_import_prefix(proj):
    comps = proj.complete("from pkg.mod import hel<|>\n")
    assert names(comps) == ["helper"]
    assert comps[0]["complete"] == "per"
    assert comps[0]["type"] == "function"


def test_complete_from_import_package_includes_submodules(proj):
    n = names(proj.complete("from pkg import <|>\n"))
    assert "mod" in n and "sub" in n and "PKG_CONST" in n


def test_complete_from_submodule_import(proj):
    n = names(proj.complete("from pkg.sub.deep import <|>\n"))
    assert "deep_fn" in n


def test_complete_from_import_uses_all(proj):
    proj.write("exp.py", "__all__ = ['exported']\nexported = 1\nnot_exported = 2\n")
    n = names(proj.complete("from exp import <|>\n"))
    assert "exported" in n
    assert "not_exported" not in n


def test_complete_from_import_unknown_module(proj):
    assert proj.complete("from nosuch_mod_xyz import <|>\n") == []


def test_complete_from_import_multiple_names(proj):
    n = names(proj.complete("from pkg.mod import helper, Wid<|>\n"))
    assert n == ["Widget"]


def test_complete_from_import_parenthesized(proj):
    n = names(proj.complete("from pkg.mod import (\n    helper,\n    Wid<|>\n)\n"))
    assert n == ["Widget"]


def test_complete_from_relative_import(proj):
    n = names(proj.complete("from .mod import <|>\n", rel="pkg/user.py", project=proj.root))
    assert "helper" in n and "Widget" in n


def test_complete_from_stdlib_import(proj):
    n = names(proj.complete("from os import pat<|>\n"))
    assert "path" in n


# ---------------------------------------------------------------- cross-file attribute completion

def test_complete_module_attribute(proj):
    n = names(proj.complete("import pkg.mod\npkg.mod.<|>\n"))
    assert "helper" in n and "Widget" in n


def test_complete_module_attribute_prefix(proj):
    assert names(proj.complete("from pkg import mod\nmod.Wi<|>\n")) == ["Widget"]


def test_complete_imported_instance_attributes(proj):
    n = names(proj.complete("from pkg.mod import Widget\nw = Widget()\nw.<|>\n"))
    assert "spin" in n
    assert n.index("spin") < n.index("_hidden")


def test_complete_imported_function_return_attributes(proj):
    proj.write("factory.py", "from pkg.mod import Widget\ndef build():\n    return Widget()\n")
    assert "spin" in names(proj.complete("from factory import build\nbuild().<|>\n"))


def test_complete_unknown_module_attribute_empty(proj):
    assert proj.complete("import nosuch_mod_xyz\nnosuch_mod_xyz.<|>\n") == []
