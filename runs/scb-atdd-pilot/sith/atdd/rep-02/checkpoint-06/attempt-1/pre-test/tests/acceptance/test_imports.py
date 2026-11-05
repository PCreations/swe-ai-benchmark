"""Acceptance tests for checkpoint 3: cross-file import resolution."""
import json

import pytest

from conftest import MARK, names, run_sith

FIELDS = {"name", "type", "full_name", "module_path", "line", "column", "description", "docstring"}


class Project:
    def __init__(self, root):
        self.root = root

    def write(self, rel, content):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return p

    def _prep(self, rel, source):
        assert source.count(MARK) == 1
        before = source.split(MARK)[0]
        lines = before.split("\n")
        path = self.write(rel, source.replace(MARK, ""))
        return path, len(lines), len(lines[-1])

    def run(self, cmd, rel, source, *flags, project=None, cwd=None):
        path, line, col = self._prep(rel, source)
        extra = list(flags)
        if project is not None:
            extra += ["--project", str(project)]
        return run_sith(cmd, path, line, col, *extra, cwd=str(cwd or self.root))

    def nav(self, cmd, rel, source, *flags, project=None, cwd=None):
        res = self.run(cmd, rel, source, *flags, project=project, cwd=cwd)
        assert res.returncode == 0, res.stderr
        data = json.loads(res.stdout)
        assert list(data.keys()) == ["definitions"]
        for d in data["definitions"]:
            assert set(d.keys()) == FIELDS
        return data["definitions"]

    def infer(self, rel, source, **kw):
        return self.nav("infer", rel, source, **kw)

    def goto(self, rel, source, *flags, **kw):
        return self.nav("goto", rel, source, *flags, **kw)

    def complete(self, rel, source, *flags, **kw):
        res = self.run("complete", rel, source, *flags, **kw)
        assert res.returncode == 0, res.stderr
        return json.loads(res.stdout)["completions"]


@pytest.fixture
def proj(tmp_path):
    return Project(tmp_path)


def one(defs):
    assert len(defs) == 1, defs
    return defs[0]


# ---------------------------------------------------------------- goto default / --follow-imports


def test_goto_default_returns_import_statement(proj):
    proj.write("helper.py", "class Thing:\n    pass\n")
    d = one(proj.goto("main.py", "x = 1\nfrom helper import Thing\n<|>Thing\n"))
    assert d["name"] == "Thing"
    assert d["module_path"] == "main.py"
    assert d["line"] == 2


def test_goto_default_plain_import_returns_import_statement(proj):
    proj.write("helper.py", "X = 1\n")
    d = one(proj.goto("main.py", "\nimport helper\n<|>helper\n"))
    assert d["module_path"] == "main.py"
    assert d["line"] == 2


def test_goto_follow_imports_class(proj):
    proj.write("helper.py", "\n\nclass Thing:\n    \"\"\"A thing.\"\"\"\n")
    d = one(proj.goto("main.py", "from helper import Thing\n<|>Thing\n", "--follow-imports"))
    assert d["name"] == "Thing"
    assert d["type"] == "class"
    assert d["full_name"] == "helper.Thing"
    assert d["module_path"] == "helper.py"
    assert (d["line"], d["column"]) == (3, 6)
    assert d["docstring"] == "A thing."


def test_goto_follow_imports_function(proj):
    proj.write("helper.py", "x = 1\ndef do_it(a):\n    return a\n")
    d = one(proj.goto("main.py", "from helper import do_it\n<|>do_it(1)\n", "--follow-imports"))
    assert d["type"] == "function"
    assert d["full_name"] == "helper.do_it"
    assert d["module_path"] == "helper.py"
    assert (d["line"], d["column"]) == (2, 4)


def test_goto_follow_imports_variable(proj):
    proj.write("helper.py", "\nLIMIT = 10\n")
    d = one(proj.goto("main.py", "from helper import LIMIT\n<|>LIMIT\n", "--follow-imports"))
    assert d["module_path"] == "helper.py"
    assert d["full_name"] == "helper.LIMIT"
    assert (d["line"], d["column"]) == (2, 0)


def test_goto_follow_imports_alias(proj):
    proj.write("helper.py", "class Thing:\n    pass\n")
    d = one(proj.goto("main.py", "from helper import Thing as T\n<|>T\n", "--follow-imports"))
    assert d["name"] == "Thing"
    assert d["module_path"] == "helper.py"
    assert (d["line"], d["column"]) == (1, 6)


def test_goto_follow_imports_chain(proj):
    proj.write("base.py", "\nclass Core:\n    pass\n")
    proj.write("middle.py", "from base import Core\n")
    d = one(proj.goto("main.py", "from middle import Core\n<|>Core\n", "--follow-imports"))
    assert d["module_path"] == "base.py"
    assert d["full_name"] == "base.Core"
    assert (d["line"], d["column"]) == (2, 6)


def test_goto_follow_imports_chain_with_module_attr(proj):
    proj.write("base.py", "\nclass Core:\n    pass\n")
    proj.write("middle.py", "import base\nAlias = base.Core\n")
    d = one(proj.goto("main.py", "from middle import Alias\n<|>Alias\n", "--follow-imports"))
    # follows the chain at least to middle.py (Alias binding) or base.py
    assert d["module_path"] in ("middle.py", "base.py")


def test_goto_follow_imports_module(proj):
    proj.write("helper.py", "X = 1\n")
    d = one(proj.goto("main.py", "import helper\n<|>helper\n", "--follow-imports"))
    assert d["type"] == "module"
    assert d["module_path"] == "helper.py"


def test_goto_follow_imports_attribute_of_module(proj):
    proj.write("helper.py", "y = 0\n\ndef func():\n    pass\n")
    d = one(proj.goto("main.py", "import helper\nhelper.<|>func()\n", "--follow-imports"))
    assert d["module_path"] == "helper.py"
    assert d["full_name"] == "helper.func"
    assert (d["line"], d["column"]) == (3, 4)


def test_goto_follow_imports_unresolvable_falls_back(proj):
    d = one(proj.goto("main.py", "\nfrom nowhere_xyz import Thing\n<|>Thing\n", "--follow-imports"))
    assert d["module_path"] == "main.py"
    assert d["line"] == 2


def test_goto_follow_imports_stdlib_falls_back(proj):
    d = one(proj.goto("main.py", "\nfrom json import dumps\n<|>dumps\n", "--follow-imports"))
    assert d["module_path"] == "main.py"
    assert d["line"] == 2


def test_goto_follow_imports_local_name_unchanged(proj):
    d = one(proj.goto("main.py", "class Local:\n    pass\n<|>Local\n", "--follow-imports"))
    assert d["module_path"] == "main.py"
    assert (d["line"], d["column"]) == (1, 6)


# ---------------------------------------------------------------- infer across files


def test_infer_instance_of_imported_class(proj):
    proj.write("helper.py", "class Thing:\n    pass\n")
    d = one(proj.infer("main.py", "from helper import Thing\nt = Thing()\n<|>t\n"))
    assert d["type"] == "instance"
    assert d["full_name"] == "helper.Thing"
    assert d["module_path"] == "helper.py"


def test_infer_imported_function_return(proj):
    proj.write("helper.py", "class Thing:\n    pass\n\ndef make():\n    return Thing()\n")
    d = one(proj.infer("main.py", "from helper import make\nv = make()\n<|>v\n"))
    assert d["type"] == "instance"
    assert d["full_name"] == "helper.Thing"


def test_infer_imported_variable_literal(proj):
    proj.write("helper.py", "NAME = 'abc'\n")
    d = one(proj.infer("main.py", "from helper import NAME\n<|>NAME\n"))
    assert d["full_name"] == "builtins.str"


def test_infer_module_attribute(proj):
    proj.write("helper.py", "class Thing:\n    pass\n")
    d = one(proj.infer("main.py", "import helper\nt = helper.Thing()\n<|>t\n"))
    assert d["full_name"] == "helper.Thing"


def test_infer_reexport_chain(proj):
    proj.write("base.py", "class Core:\n    pass\n")
    proj.write("middle.py", "from base import Core\n")
    d = one(proj.infer("main.py", "from middle import Core\nc = Core()\n<|>c\n"))
    assert d["full_name"] == "base.Core"
    assert d["module_path"] == "base.py"


def test_infer_unresolvable_module_empty(proj):
    assert proj.infer("main.py", "from nowhere_xyz import Thing\n<|>Thing\n") == []


def test_infer_unresolvable_plain_import_attr_empty(proj):
    assert proj.infer("main.py", "import nowhere_xyz\nnowhere_xyz.<|>foo\n") == []


def test_infer_stdlib_still_works(proj):
    d = one(proj.infer("main.py", "import json\n<|>json\n"))
    assert d["type"] == "module"
    assert d["full_name"] == "json"


def test_project_module_shadows_stdlib(proj):
    proj.write("calendar.py", "class Special:\n    pass\n")
    d = one(proj.infer("main.py", "from calendar import Special\ns = Special()\n<|>s\n"))
    assert d["full_name"] == "calendar.Special"
    assert d["module_path"] == "calendar.py"


# ---------------------------------------------------------------- packages


def test_infer_from_package_submodule(proj):
    proj.write("pkg/__init__.py", "")
    proj.write("pkg/mod.py", "class Widget:\n    pass\n")
    d = one(proj.infer("main.py", "from pkg.mod import Widget\nw = Widget()\n<|>w\n"))
    assert d["full_name"] == "pkg.mod.Widget"
    assert d["module_path"] == "pkg/mod.py"


def test_infer_from_package_import_module(proj):
    proj.write("pkg/__init__.py", "")
    proj.write("pkg/mod.py", "class Widget:\n    pass\n")
    d = one(proj.infer("main.py", "from pkg import mod\n<|>mod\n"))
    assert d["type"] == "module"
    assert d["full_name"] == "pkg.mod"
    assert d["module_path"] == "pkg/mod.py"


def test_infer_dotted_import_attribute(proj):
    proj.write("pkg/__init__.py", "")
    proj.write("pkg/sub/__init__.py", "")
    proj.write("pkg/sub/deep.py", "class Gem:\n    pass\n")
    d = one(proj.infer("main.py", "import pkg.sub.deep\ng = pkg.sub.deep.Gem()\n<|>g\n"))
    assert d["full_name"] == "pkg.sub.deep.Gem"
    assert d["module_path"] == "pkg/sub/deep.py"


def test_infer_package_init_name(proj):
    proj.write("pkg/__init__.py", "class Root:\n    pass\n")
    d = one(proj.infer("main.py", "from pkg import Root\nr = Root()\n<|>r\n"))
    assert d["full_name"] == "pkg.Root"
    assert d["module_path"] == "pkg/__init__.py"


def test_infer_package_module(proj):
    proj.write("pkg/__init__.py", "X = 1\n")
    d = one(proj.infer("main.py", "import pkg\n<|>pkg\n"))
    assert d["type"] == "module"
    assert d["full_name"] == "pkg"
    assert d["module_path"] == "pkg/__init__.py"


def test_goto_follow_into_package(proj):
    proj.write("pkg/__init__.py", "")
    proj.write("pkg/mod.py", "\n\nclass Widget:\n    pass\n")
    d = one(proj.goto("main.py", "from pkg.mod import Widget\n<|>Widget\n", "--follow-imports"))
    assert d["module_path"] == "pkg/mod.py"
    assert d["full_name"] == "pkg.mod.Widget"
    assert (d["line"], d["column"]) == (3, 6)


def test_namespace_package(proj):
    proj.write("nspkg/thing.py", "class NsThing:\n    pass\n")
    d = one(proj.infer("main.py", "from nspkg.thing import NsThing\nn = NsThing()\n<|>n\n"))
    assert d["full_name"] == "nspkg.thing.NsThing"
    assert d["module_path"] == "nspkg/thing.py"


# ---------------------------------------------------------------- relative imports


def test_relative_import_sibling(proj):
    proj.write("pkg/__init__.py", "")
    proj.write("pkg/b.py", "class Bee:\n    pass\n")
    d = one(proj.infer("pkg/a.py", "from .b import Bee\nx = Bee()\n<|>x\n", project=proj.root))
    assert d["full_name"] == "pkg.b.Bee"
    assert d["module_path"] == "pkg/b.py"


def test_relative_import_dot_module(proj):
    proj.write("pkg/__init__.py", "")
    proj.write("pkg/b.py", "class Bee:\n    pass\n")
    d = one(proj.infer("pkg/a.py", "from . import b\n<|>b\n", project=proj.root))
    assert d["type"] == "module"
    assert d["full_name"] == "pkg.b"
    assert d["module_path"] == "pkg/b.py"


def test_relative_import_parent(proj):
    proj.write("pkg/__init__.py", "")
    proj.write("pkg/common.py", "class Shared:\n    pass\n")
    proj.write("pkg/sub/__init__.py", "")
    d = one(proj.infer("pkg/sub/leaf.py", "from ..common import Shared\ns = Shared()\n<|>s\n",
                       project=proj.root))
    assert d["full_name"] == "pkg.common.Shared"
    assert d["module_path"] == "pkg/common.py"


def test_relative_import_goto_follow(proj):
    proj.write("pkg/__init__.py", "")
    proj.write("pkg/b.py", "\nclass Bee:\n    pass\n")
    d = one(proj.goto("pkg/a.py", "from .b import Bee\n<|>Bee\n", "--follow-imports",
                      project=proj.root))
    assert d["module_path"] == "pkg/b.py"
    assert (d["line"], d["column"]) == (2, 6)


def test_relative_import_above_root_unresolvable(proj):
    proj.write("outside.py", "class Out:\n    pass\n")
    proj.write("inner/__init__.py", "")
    defs = proj.infer("inner/a.py", "from ..outside import Out\no = Out()\n<|>o\n",
                      project=proj.root / "inner")
    assert defs == []


def test_relative_import_in_package_init(proj):
    proj.write("pkg/helpers.py", "class Help:\n    pass\n")
    proj.write("pkg/__init__.py", "from .helpers import Help\n")
    d = one(proj.infer("main.py", "from pkg import Help\nh = Help()\n<|>h\n"))
    assert d["full_name"] == "pkg.helpers.Help"


# ---------------------------------------------------------------- --project


def test_project_flag_resolves_from_root(proj):
    proj.write("lib/__init__.py", "")
    proj.write("lib/tools.py", "class Tool:\n    pass\n")
    d = one(proj.infer("app/main.py", "from lib.tools import Tool\nt = Tool()\n<|>t\n",
                       project=proj.root))
    assert d["full_name"] == "lib.tools.Tool"
    assert d["module_path"] == "lib/tools.py"


def test_project_flag_module_path_of_current_file(proj):
    d = one(proj.infer("app/main.py", "class Local:\n    pass\nv = Local()\n<|>v\n",
                       project=proj.root))
    assert d["module_path"] == "app/main.py"
    assert d["full_name"] == "app.main.Local"


def test_without_project_flag_root_is_file_dir(proj):
    proj.write("lib/__init__.py", "")
    proj.write("lib/tools.py", "class Tool:\n    pass\n")
    # Without --project, the root is app/, so `lib` cannot be found there.
    defs = proj.infer("app/main.py", "from lib.tools import Tool\nt = Tool()\n<|>t\n")
    assert defs == []


def test_project_flag_independent_of_cwd(proj, tmp_path):
    proj.write("lib/__init__.py", "")
    proj.write("lib/tools.py", "class Tool:\n    pass\n")
    other = tmp_path / "elsewhere"
    other.mkdir()
    d = one(proj.infer("app/main.py", "from lib.tools import Tool\nt = Tool()\n<|>t\n",
                       project=proj.root, cwd=other))
    assert d["module_path"] == "lib/tools.py"


def test_project_flag_with_goto_follow(proj):
    proj.write("lib/__init__.py", "")
    proj.write("lib/tools.py", "class Tool:\n    pass\n")
    d = one(proj.goto("app/main.py", "from lib.tools import Tool\n<|>Tool\n",
                      "--follow-imports", project=proj.root))
    assert d["module_path"] == "lib/tools.py"
    assert (d["line"], d["column"]) == (1, 6)


def test_project_flag_with_goto_default(proj):
    proj.write("lib/__init__.py", "")
    proj.write("lib/tools.py", "class Tool:\n    pass\n")
    d = one(proj.goto("app/main.py", "from lib.tools import Tool\n<|>Tool\n", project=proj.root))
    assert d["module_path"] == "app/main.py"
    assert d["line"] == 1


def test_project_flag_with_complete(proj):
    proj.write("lib/__init__.py", "")
    proj.write("lib/tools.py", "def tool_func():\n    pass\n")
    comps = proj.complete("app/main.py", "from lib.tools import tool<|>\n", project=proj.root)
    assert "tool_func" in names(comps)


# ---------------------------------------------------------------- star imports


def test_star_import_public_names(proj):
    proj.write("stars.py", "class Pub:\n    pass\n_hidden = 1\n")
    d = one(proj.infer("main.py", "from stars import *\np = Pub()\n<|>p\n"))
    assert d["full_name"] == "stars.Pub"


def test_star_import_private_not_visible(proj):
    proj.write("stars.py", "class Pub:\n    pass\nclass _Hidden:\n    pass\n")
    assert proj.infer("main.py", "from stars import *\n<|>_Hidden\n") == []


def test_star_import_respects_all(proj):
    proj.write("stars.py", "__all__ = ['Listed']\nclass Listed:\n    pass\nclass Unlisted:\n    pass\n")
    d = one(proj.infer("main.py", "from stars import *\nx = Listed()\n<|>x\n"))
    assert d["full_name"] == "stars.Listed"
    assert proj.infer("main.py", "from stars import *\n<|>Unlisted\n") == []


def test_star_import_all_can_export_private(proj):
    proj.write("stars.py", "__all__ = ['_special']\nclass _special:\n    pass\n")
    d = one(proj.infer("main.py", "from stars import *\nx = _special()\n<|>x\n"))
    assert d["full_name"] == "stars._special"


def test_star_import_completion(proj):
    proj.write("stars.py", "def star_one():\n    pass\nstar_two = 2\n_star_private = 3\n")
    got = names(proj.complete("main.py", "from stars import *\nstar<|>\n"))
    assert "star_one" in got
    assert "star_two" in got
    comps_private = names(proj.complete("main.py", "from stars import *\n_star<|>\n"))
    assert "_star_private" not in comps_private


def test_star_import_completion_with_all(proj):
    proj.write("stars.py", "__all__ = ['star_one']\ndef star_one():\n    pass\nstar_two = 2\n")
    got = names(proj.complete("main.py", "from stars import *\nstar<|>\n"))
    assert "star_one" in got
    assert "star_two" not in got


def test_star_import_goto_follow(proj):
    proj.write("stars.py", "\nclass Pub:\n    pass\n")
    d = one(proj.goto("main.py", "from stars import *\n<|>Pub\n", "--follow-imports"))
    assert d["module_path"] == "stars.py"
    assert (d["line"], d["column"]) == (2, 6)


# ---------------------------------------------------------------- errors: circular / syntax


def test_circular_import_terminates(proj):
    proj.write("a.py", "from b import BThing\nclass AThing:\n    pass\n")
    proj.write("b.py", "from a import AThing\nclass BThing:\n    pass\n")
    d = one(proj.infer("main.py", "from a import BThing\nx = BThing()\n<|>x\n"))
    assert d["full_name"] == "b.BThing"


def test_circular_import_self_referencing_star(proj):
    proj.write("a.py", "from b import *\nclass AThing:\n    pass\n")
    proj.write("b.py", "from a import *\nclass BThing:\n    pass\n")
    res = proj.run("infer", "main.py", "from a import *\nx = AThing()\n<|>x\n")
    assert res.returncode == 0, res.stderr
    defs = json.loads(res.stdout)["definitions"]
    assert [d["full_name"] for d in defs] == ["a.AThing"]


def test_circular_import_completion_terminates(proj):
    proj.write("a.py", "import b\nVAL_A = 1\n")
    proj.write("b.py", "import a\nVAL_B = 2\n")
    got = names(proj.complete("main.py", "import a\na.<|>\n"))
    assert "VAL_A" in got
    assert "b" in got


def test_circular_goto_follow_terminates(proj):
    proj.write("a.py", "from b import X\n")
    proj.write("b.py", "from a import X\n")
    res = proj.run("goto", "main.py", "from a import X\n<|>X\n", "--follow-imports")
    assert res.returncode == 0, res.stderr
    json.loads(res.stdout)


def test_syntax_error_in_imported_file(proj):
    proj.write("broken.py", "class Good:\n    pass\n\ndef bad(:\n    pass\n")
    d = one(proj.infer("main.py", "from broken import Good\ng = Good()\n<|>g\n"))
    assert d["full_name"] == "broken.Good"
    assert d["module_path"] == "broken.py"


def test_syntax_error_in_imported_file_completion(proj):
    proj.write("broken.py", "def good_fn():\n    pass\n\ndef bad(:\n")
    got = names(proj.complete("main.py", "from broken import go<|>\n"))
    assert "good_fn" in got


# ---------------------------------------------------------------- import completions


def test_complete_import_top_level_modules(proj):
    proj.write("helper.py", "")
    proj.write("hello_pkg/__init__.py", "")
    proj.write("other.py", "")
    comps = proj.complete("main.py", "import hel<|>\n")
    got = names(comps)
    assert "helper" in got
    assert "hello_pkg" in got
    assert "other" not in got
    h = [c for c in comps if c["name"] == "helper"][0]
    assert h["type"] == "module"
    assert h["complete"] == "per"


def test_complete_import_empty_prefix(proj):
    proj.write("helper.py", "")
    proj.write("hello_pkg/__init__.py", "")
    got = names(proj.complete("main.py", "import <|>\n"))
    assert "helper" in got
    assert "hello_pkg" in got
    assert "os" in got


def test_complete_import_stdlib(proj):
    got = names(proj.complete("main.py", "import jso<|>\n"))
    assert "json" in got


def test_complete_import_no_keywords_or_builtins(proj):
    comps = proj.complete("main.py", "import pr<|>\n")
    assert "print" not in names(comps)
    assert "property" not in names(comps)
    assert not any(c["type"] == "keyword" for c in comps)


def test_complete_from_module_names(proj):
    proj.write("helper.py", "def help_me():\n    pass\nclass HelpClass:\n    pass\nHELP_CONST = 1\n_help_private = 2\n")
    comps = proj.complete("main.py", "from helper import <|>\n")
    got = names(comps)
    assert {"help_me", "HelpClass", "HELP_CONST"} <= set(got)
    assert "_help_private" not in got
    f = [c for c in comps if c["name"] == "help_me"][0]
    assert f["type"] == "function"
    c = [c for c in comps if c["name"] == "HelpClass"][0]
    assert c["type"] == "class"


def test_complete_from_module_prefix(proj):
    proj.write("helper.py", "def help_me():\n    pass\ndef other():\n    pass\n")
    comps = proj.complete("main.py", "from helper import hel<|>\n")
    got = names(comps)
    assert "help_me" in got
    assert "other" not in got
    assert [c for c in comps if c["name"] == "help_me"][0]["complete"] == "p_me"


def test_complete_from_module_respects_all(proj):
    proj.write("helper.py", "__all__ = ['exported']\ndef exported():\n    pass\ndef not_exported():\n    pass\n")
    got = names(proj.complete("main.py", "from helper import <|>\n"))
    assert "exported" in got
    assert "not_exported" not in got


def test_complete_from_module_after_comma(proj):
    proj.write("helper.py", "def alpha_fn():\n    pass\ndef beta_fn():\n    pass\n")
    got = names(proj.complete("main.py", "from helper import alpha_fn, be<|>\n"))
    assert "beta_fn" in got
    assert "alpha_fn" not in got


def test_complete_from_module_in_parentheses(proj):
    proj.write("helper.py", "def alpha_fn():\n    pass\ndef beta_fn():\n    pass\n")
    got = names(proj.complete("main.py", "from helper import (\n    alpha_fn,\n    be<|>\n)\n"))
    assert "beta_fn" in got


def test_complete_from_submodule_names(proj):
    proj.write("pkg/__init__.py", "")
    proj.write("pkg/mod.py", "def sub_func():\n    pass\nclass SubClass:\n    pass\n")
    got = names(proj.complete("main.py", "from pkg.mod import <|>\n"))
    assert "sub_func" in got
    assert "SubClass" in got


def test_complete_from_package_includes_init_names_and_submodules(proj):
    proj.write("pkg/__init__.py", "def init_func():\n    pass\n")
    proj.write("pkg/mod.py", "")
    comps = proj.complete("main.py", "from pkg import <|>\n")
    got = names(comps)
    assert "init_func" in got
    assert "mod" in got
    assert [c for c in comps if c["name"] == "mod"][0]["type"] == "module"


def test_complete_from_dotted_module_path(proj):
    proj.write("pkg/__init__.py", "")
    proj.write("pkg/mod.py", "")
    proj.write("pkg/other.py", "")
    got = names(proj.complete("main.py", "from pkg.<|> import x\n"))
    assert "mod" in got
    assert "other" in got


def test_complete_import_dotted_submodule(proj):
    proj.write("pkg/__init__.py", "")
    proj.write("pkg/mod.py", "")
    proj.write("pkg/other.py", "")
    got = names(proj.complete("main.py", "import pkg.m<|>\n"))
    assert "mod" in got
    assert "other" not in got


def test_complete_from_module_name_position(proj):
    proj.write("helper.py", "")
    got = names(proj.complete("main.py", "from hel<|>\n"))
    assert "helper" in got


def test_complete_from_stdlib_names(proj):
    got = names(proj.complete("main.py", "from json import du<|>\n"))
    assert "dumps" in got
    assert "dump" in got
    assert "loads" not in got


def test_complete_from_unresolvable_module_empty(proj):
    assert proj.complete("main.py", "from nowhere_xyz import <|>\n") == []


def test_complete_from_relative_import(proj):
    proj.write("pkg/__init__.py", "")
    proj.write("pkg/b.py", "def bee_func():\n    pass\n")
    got = names(proj.complete("pkg/a.py", "from .b import <|>\n", project=proj.root))
    assert "bee_func" in got


def test_complete_from_import_ordering(proj):
    proj.write("helper.py", "__all__ = ['__dunder__', '_priv', 'pub']\n__dunder__ = 1\n_priv = 2\npub = 3\n")
    got = names(proj.complete("main.py", "from helper import <|>\n"))
    assert got == ["pub", "_priv", "__dunder__"]


# ---------------------------------------------------------------- cross-file attribute completion


def test_attr_completion_on_imported_instance(proj):
    proj.write("helper.py", "class Thing:\n    def method_a(self):\n        pass\n    def method_b(self):\n        pass\n")
    got = names(proj.complete("main.py", "from helper import Thing\nt = Thing()\nt.<|>\n"))
    assert "method_a" in got
    assert "method_b" in got


def test_attr_completion_on_imported_function_result(proj):
    proj.write("helper.py", "class Thing:\n    def method_a(self):\n        pass\n\ndef make():\n    return Thing()\n")
    got = names(proj.complete("main.py", "from helper import make\nmake().<|>\n"))
    assert "method_a" in got


def test_attr_completion_through_module(proj):
    proj.write("helper.py", "class Thing:\n    def method_a(self):\n        pass\n")
    got = names(proj.complete("main.py", "import helper\nhelper.Thing().meth<|>\n"))
    assert got == ["method_a"]


def test_attr_completion_dotted_package_module(proj):
    proj.write("pkg/__init__.py", "")
    proj.write("pkg/mod.py", "def deep_func():\n    pass\n")
    got = names(proj.complete("main.py", "import pkg.mod\npkg.mod.<|>\n"))
    assert "deep_func" in got


def test_attr_completion_package_submodule_attr(proj):
    proj.write("pkg/__init__.py", "")
    proj.write("pkg/mod.py", "def deep_func():\n    pass\n")
    got = names(proj.complete("main.py", "import pkg.mod\npkg.<|>\n"))
    assert "mod" in got


def test_attr_completion_reexported_class(proj):
    proj.write("base.py", "class Core:\n    def core_method(self):\n        pass\n")
    proj.write("middle.py", "from base import Core\n")
    got = names(proj.complete("main.py", "from middle import Core\nCore().<|>\n"))
    assert "core_method" in got


def test_attr_completion_inherited_from_other_module(proj):
    proj.write("base.py", "class Base:\n    def base_method(self):\n        pass\n")
    src = "from base import Base\nclass Child(Base):\n    def child_method(self):\n        pass\nChild().<|>\n"
    got = names(proj.complete("main.py", src))
    assert "base_method" in got
    assert "child_method" in got


def test_attr_completion_unresolvable_module_empty(proj):
    assert proj.complete("main.py", "import nowhere_xyz\nnowhere_xyz.<|>\n") == []


def test_infer_inherited_method_return_from_other_module(proj):
    proj.write("base.py", "class Out:\n    pass\nclass Base:\n    def make(self):\n        return Out()\n")
    src = "from base import Base\nclass Child(Base):\n    pass\nv = Child().make()\n<|>v\n"
    d = one(proj.infer("main.py", src))
    assert d["full_name"] == "base.Out"


# ---------------------------------------------------------------- path convention


def test_module_path_uses_forward_slashes(proj):
    proj.write("a/__init__.py", "")
    proj.write("a/b/__init__.py", "")
    proj.write("a/b/c.py", "class Deep:\n    pass\n")
    d = one(proj.infer("main.py", "from a.b.c import Deep\nx = Deep()\n<|>x\n"))
    assert d["module_path"] == "a/b/c.py"
    assert "\\" not in d["module_path"]
