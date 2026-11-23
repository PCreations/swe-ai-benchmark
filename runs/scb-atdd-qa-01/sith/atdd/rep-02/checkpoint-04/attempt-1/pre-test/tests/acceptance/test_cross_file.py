"""Acceptance tests for checkpoint 3: project root, cross-file import
resolution, `goto --follow-imports`, import-context completion and
cross-file attribute completion."""

import json

import pytest

from conftest import run_sith

DEF_KEYS = {
    "name",
    "type",
    "full_name",
    "module_path",
    "line",
    "column",
    "description",
    "docstring",
}


class Project:
    def __init__(self, base):
        self.root = base / "proj"
        self.root.mkdir()
        self.base = base

    def write(self, files):
        for rel, content in files.items():
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")

    def _args(self, cmd, rel, line, col, flags, project):
        args = [cmd, str(self.root / rel), str(line), str(col), *flags]
        if project is True:
            args += ["--project", str(self.root)]
        elif project:
            args += ["--project", str(project)]
        return args

    def nav(self, cmd, rel, line, col, *flags, project=True):
        res = run_sith(self._args(cmd, rel, line, col, flags, project), self.base)
        assert res.returncode == 0, f"exit {res.returncode}, stderr: {res.stderr}"
        data = json.loads(res.stdout)
        assert list(data.keys()) == ["definitions"]
        for d in data["definitions"]:
            assert set(d.keys()) == DEF_KEYS, d
        return data["definitions"]

    def complete(self, rel, line=None, col=None, project=True):
        text = (self.root / rel).read_text(encoding="utf-8")
        lines = text.split("\n")
        if line is None:
            line = len(lines)
        if col is None:
            col = len(lines[line - 1])
        res = run_sith(self._args("complete", rel, line, col, (), project), self.base)
        assert res.returncode == 0, f"exit {res.returncode}, stderr: {res.stderr}"
        return res


@pytest.fixture
def proj(tmp_path):
    return Project(tmp_path)


HELPER = (
    '"""Helper module."""\n'                    # 1
    "__version__ = '1'\n"                       # 2
    "_private_thing = 1\n"                      # 3
    "\n"                                        # 4
    "def helper_fn(x):\n"                       # 5
    '    """Do help."""\n'                      # 6
    "    return x\n"                            # 7
    "\n"                                        # 8
    "class Product:\n"                          # 9
    "    def describe(self):\n"                 # 10
    "        pass\n"                            # 11
    "\n"                                        # 12
    "class HelperClass:\n"                      # 13
    '    """A helper class."""\n'               # 14
    "    attr_one = 1\n"                        # 15
    "    def make(self):\n"                     # 16
    "        return Product()\n"                # 17
    "    def _hidden(self):\n"                  # 18
    "        pass\n"                            # 19
)


# ---------------------------------------------------------------------------
# --project flag / project root
# ---------------------------------------------------------------------------

def test_project_flag_sets_module_path_and_full_name_base(proj):
    proj.write({
        "pkg/__init__.py": "",
        "pkg/main.py": "class Widget:\n    pass\nw = Widget()\nw\n",
    })
    (d,) = proj.nav("infer", "pkg/main.py", 4, 0)
    assert d["module_path"] == "pkg/main.py"
    assert d["full_name"] == "pkg.main.Widget"
    assert d["line"] == 1 and d["column"] == 6


def test_default_project_root_is_file_directory(proj):
    proj.write({
        "pkg/__init__.py": "",
        "pkg/main.py": "class Widget:\n    pass\nw = Widget()\nw\n",
    })
    (d,) = proj.nav("infer", "pkg/main.py", 4, 0, project=None)
    assert d["module_path"] == "main.py"
    assert d["full_name"] == "main.Widget"


def test_project_flag_accepted_by_complete(proj):
    proj.write({"main.py": "alpha_value = 1\nalpha_"})
    res = proj.complete("main.py")
    assert "alpha_value" in res.names


def test_imports_resolved_from_project_root_not_file_dir(proj):
    proj.write({
        "lib/__init__.py": "",
        "lib/util.py": "def util_fn():\n    pass\n",
        "app/main.py": "from lib.util import util_fn\nutil_fn\n",
    })
    (d,) = proj.nav("infer", "app/main.py", 2, 0)
    assert d["name"] == "util_fn"
    assert d["type"] == "function"
    assert d["module_path"] == "lib/util.py"
    assert d["full_name"] == "lib.util.util_fn"
    assert d["line"] == 1 and d["column"] == 4


def test_without_project_flag_sibling_package_unresolvable(proj):
    proj.write({
        "lib/__init__.py": "",
        "lib/util.py": "def util_fn():\n    pass\n",
        "app/main.py": "from lib.util import util_fn\nutil_fn\n",
    })
    assert proj.nav("infer", "app/main.py", 2, 0, project=None) == []


# ---------------------------------------------------------------------------
# infer across files
# ---------------------------------------------------------------------------

def test_infer_function_from_nested_package(proj):
    proj.write({
        "pkg/__init__.py": "",
        "pkg/sub/__init__.py": "",
        "pkg/sub/tools.py": "def tool():\n    '''Tool doc.'''\n    pass\n",
        "main.py": "from pkg.sub.tools import tool\ntool\n",
    })
    (d,) = proj.nav("infer", "main.py", 2, 0)
    assert d["module_path"] == "pkg/sub/tools.py"
    assert d["full_name"] == "pkg.sub.tools.tool"
    assert d["type"] == "function"
    assert d["docstring"] == "Tool doc."


def test_infer_instance_of_imported_class(proj):
    proj.write({"helper.py": HELPER,
                "main.py": "from helper import HelperClass\nobj = HelperClass()\nobj\n"})
    (d,) = proj.nav("infer", "main.py", 3, 0)
    assert d["name"] == "HelperClass"
    assert d["type"] == "instance"
    assert d["full_name"] == "helper.HelperClass"
    assert d["module_path"] == "helper.py"
    assert d["line"] == 13 and d["column"] == 6
    assert d["docstring"] == "A helper class."


def test_infer_method_return_across_files(proj):
    proj.write({"helper.py": HELPER,
                "main.py": "from helper import HelperClass\nres = HelperClass().make()\nres\n"})
    (d,) = proj.nav("infer", "main.py", 3, 0)
    assert d["type"] == "instance"
    assert d["full_name"] == "helper.Product"
    assert d["module_path"] == "helper.py"


def test_infer_via_module_attribute(proj):
    proj.write({"helper.py": HELPER, "main.py": "import helper\nhelper.helper_fn\n"})
    col = len("helper.")
    (d,) = proj.nav("infer", "main.py", 2, col)
    assert d["full_name"] == "helper.helper_fn"
    assert d["module_path"] == "helper.py"
    assert d["line"] == 5 and d["column"] == 4


def test_infer_via_dotted_import(proj):
    proj.write({
        "pkg/__init__.py": "",
        "pkg/mod.py": "class Thing:\n    pass\n",
        "main.py": "import pkg.mod\nt = pkg.mod.Thing()\nt\n",
    })
    (d,) = proj.nav("infer", "main.py", 3, 0)
    assert d["full_name"] == "pkg.mod.Thing"
    assert d["module_path"] == "pkg/mod.py"
    assert d["type"] == "instance"


def test_infer_aliased_import(proj):
    proj.write({"helper.py": HELPER, "main.py": "from helper import helper_fn as hf\nhf\n"})
    (d,) = proj.nav("infer", "main.py", 2, 0)
    assert d["full_name"] == "helper.helper_fn"
    assert d["module_path"] == "helper.py"


def test_infer_reexport_through_package_init(proj):
    proj.write({
        "pkg/__init__.py": "from pkg.impl import Engine\n",
        "pkg/impl.py": "class Engine:\n    pass\n",
        "main.py": "from pkg import Engine\nEngine\n",
    })
    (d,) = proj.nav("infer", "main.py", 2, 0)
    assert d["type"] == "class"
    assert d["full_name"] == "pkg.impl.Engine"
    assert d["module_path"] == "pkg/impl.py"


def test_project_module_shadows_stdlib(proj):
    proj.write({
        "calendar.py": "def my_cal():\n    pass\n",
        "main.py": "from calendar import my_cal\nmy_cal\n",
    })
    (d,) = proj.nav("infer", "main.py", 2, 0)
    assert d["module_path"] == "calendar.py"
    assert d["full_name"] == "calendar.my_cal"


def test_namespace_package_import(proj):
    proj.write({
        "nspkg/mod.py": "def ns_fn():\n    pass\n",
        "main.py": "from nspkg.mod import ns_fn\nns_fn\n",
    })
    (d,) = proj.nav("infer", "main.py", 2, 0)
    assert d["module_path"] == "nspkg/mod.py"
    assert d["full_name"] == "nspkg.mod.ns_fn"


def test_nonexistent_module_returns_empty(proj):
    proj.write({"main.py": "from nonexistent_mod_qzx import thing\nthing\n"})
    assert proj.nav("infer", "main.py", 2, 0) == []


def test_nonexistent_module_attribute_completion_empty(proj):
    proj.write({"main.py": "import nonexistent_mod_qzx\nnonexistent_mod_qzx."})
    res = proj.complete("main.py")
    assert res.completions == []


def test_syntax_error_in_imported_file_tolerated(proj):
    proj.write({
        "broken.py": "def good_fn():\n    pass\n\ndef bad(:\n    pass\n",
        "main.py": "from broken import good_fn\ngood_fn\n",
    })
    (d,) = proj.nav("infer", "main.py", 2, 0)
    assert d["full_name"] == "broken.good_fn"
    assert d["module_path"] == "broken.py"


# ---------------------------------------------------------------------------
# Relative imports
# ---------------------------------------------------------------------------

def test_relative_import_sibling(proj):
    proj.write({
        "pkg/__init__.py": "",
        "pkg/b.py": "def b_fn():\n    pass\n",
        "pkg/a.py": "from .b import b_fn\nb_fn\n",
    })
    (d,) = proj.nav("infer", "pkg/a.py", 2, 0)
    assert d["full_name"] == "pkg.b.b_fn"
    assert d["module_path"] == "pkg/b.py"


def test_relative_import_parent_package(proj):
    proj.write({
        "pkg/__init__.py": "",
        "pkg/common.py": "def shared():\n    pass\n",
        "pkg/sub/__init__.py": "",
        "pkg/sub/leaf.py": "from ..common import shared\nshared\n",
    })
    (d,) = proj.nav("infer", "pkg/sub/leaf.py", 2, 0)
    assert d["full_name"] == "pkg.common.shared"
    assert d["module_path"] == "pkg/common.py"


def test_relative_import_from_dot_package(proj):
    proj.write({
        "pkg/__init__.py": "",
        "pkg/b.py": "def b_fn():\n    pass\n",
        "pkg/a.py": "from . import b\nb.b_fn\n",
    })
    (d,) = proj.nav("infer", "pkg/a.py", 2, 2)
    assert d["full_name"] == "pkg.b.b_fn"


def test_relative_import_above_project_root_unresolvable(proj):
    # outside.py lives in the parent of the project root.
    (proj.base / "outside.py").write_text("def out_fn():\n    pass\n", encoding="utf-8")
    proj.write({"main.py": "from ..outside import out_fn\nout_fn\n"})
    assert proj.nav("infer", "main.py", 2, 0) == []


# ---------------------------------------------------------------------------
# Star imports
# ---------------------------------------------------------------------------

SHAPES = (
    "class Circle:\n"
    "    pass\n"
    "def area():\n"
    "    pass\n"
    "_private_shape = 1\n"
)


def test_star_import_public_names(proj):
    proj.write({"shapes.py": SHAPES, "main.py": "from shapes import *\nCircle\n"})
    (d,) = proj.nav("infer", "main.py", 2, 0)
    assert d["full_name"] == "shapes.Circle"
    assert d["type"] == "class"
    assert d["module_path"] == "shapes.py"


def test_star_import_excludes_private(proj):
    proj.write({"shapes.py": SHAPES, "main.py": "from shapes import *\n_private_shape\n"})
    assert proj.nav("infer", "main.py", 2, 0) == []


def test_star_import_completion(proj):
    proj.write({"shapes.py": SHAPES, "main.py": "from shapes import *\nCirc"})
    res = proj.complete("main.py")
    assert "Circle" in res.names


def test_star_import_completion_excludes_private(proj):
    proj.write({"shapes.py": SHAPES, "main.py": "from shapes import *\n_private_sh"})
    res = proj.complete("main.py")
    assert "_private_shape" not in res.names


def test_star_import_respects_dunder_all(proj):
    proj.write({
        "exp.py": "__all__ = ['exported']\nexported = 1\nnot_exported = 2\n",
        "main.py": "from exp import *\nexported\nnot_exported\n",
    })
    (d,) = proj.nav("infer", "main.py", 2, 0)
    assert d["full_name"] == "builtins.int"
    assert proj.nav("infer", "main.py", 3, 0) == []


def test_star_import_dunder_all_includes_private(proj):
    proj.write({
        "exp.py": "__all__ = ['_special']\ndef _special():\n    pass\n",
        "main.py": "from exp import *\n_special\n",
    })
    (d,) = proj.nav("infer", "main.py", 2, 0)
    assert d["full_name"] == "exp._special"


# ---------------------------------------------------------------------------
# Circular imports
# ---------------------------------------------------------------------------

def test_circular_imports_terminate(proj):
    proj.write({
        "a.py": "from b import y_val\nx_val = 1\n",
        "b.py": "from a import x_val\ny_val = 2\n",
        "main.py": "from a import y_val\ny_val\n",
    })
    (d,) = proj.nav("infer", "main.py", 2, 0)
    assert d["full_name"] == "builtins.int"
    proj.nav("goto", "main.py", 2, 0, "--follow-imports")


def test_circular_star_imports_terminate(proj):
    proj.write({
        "a.py": "from b import *\nx_val = 1\n",
        "b.py": "from a import *\ny_val = 2\n",
        "main.py": "from a import *\ny_v",
    })
    res = proj.complete("main.py")
    assert "y_val" in res.names


# ---------------------------------------------------------------------------
# goto --follow-imports
# ---------------------------------------------------------------------------

def test_goto_without_follow_returns_import_statement(proj):
    proj.write({"helper.py": HELPER, "main.py": "from helper import helper_fn\n\nhelper_fn(1)\n"})
    (d,) = proj.nav("goto", "main.py", 3, 0)
    assert d["module_path"] == "main.py"
    assert d["line"] == 1
    assert d["column"] == 19
    assert d["description"] == "from helper import helper_fn"


def test_goto_follow_imports_to_function(proj):
    proj.write({"helper.py": HELPER, "main.py": "from helper import helper_fn\n\nhelper_fn(1)\n"})
    (d,) = proj.nav("goto", "main.py", 3, 0, "--follow-imports")
    assert d["name"] == "helper_fn"
    assert d["type"] == "function"
    assert d["full_name"] == "helper.helper_fn"
    assert d["module_path"] == "helper.py"
    assert d["line"] == 5
    assert d["column"] == 4
    assert d["docstring"] == "Do help."


def test_goto_follow_imports_to_class(proj):
    proj.write({"helper.py": HELPER, "main.py": "from helper import HelperClass\nHelperClass\n"})
    (d,) = proj.nav("goto", "main.py", 2, 3, "--follow-imports")
    assert d["type"] == "class"
    assert d["full_name"] == "helper.HelperClass"
    assert d["module_path"] == "helper.py"
    assert (d["line"], d["column"]) == (13, 6)


def test_goto_follow_imports_from_import_statement_name(proj):
    proj.write({"helper.py": HELPER, "main.py": "from helper import helper_fn\n"})
    (d,) = proj.nav("goto", "main.py", 1, 20, "--follow-imports")
    assert d["module_path"] == "helper.py"
    assert (d["line"], d["column"]) == (5, 4)


def test_goto_follow_imports_alias(proj):
    proj.write({"helper.py": HELPER, "main.py": "from helper import helper_fn as hf\nhf\n"})
    (d,) = proj.nav("goto", "main.py", 2, 0, "--follow-imports")
    assert d["module_path"] == "helper.py"
    assert (d["line"], d["column"]) == (5, 4)


def test_goto_follow_imports_module_attribute(proj):
    proj.write({"helper.py": HELPER, "main.py": "import helper\nhelper.HelperClass\n"})
    (d,) = proj.nav("goto", "main.py", 2, len("helper.") + 2, "--follow-imports")
    assert d["full_name"] == "helper.HelperClass"
    assert d["module_path"] == "helper.py"
    assert (d["line"], d["column"]) == (13, 6)


def test_goto_follow_imports_chain(proj):
    proj.write({
        "pkg/__init__.py": "from pkg.middle import Engine\n",
        "pkg/middle.py": "from pkg.impl import Engine\n",
        "pkg/impl.py": "\n\nclass Engine:\n    pass\n",
        "main.py": "from pkg import Engine\nEngine\n",
    })
    (d,) = proj.nav("goto", "main.py", 2, 0, "--follow-imports")
    assert d["module_path"] == "pkg/impl.py"
    assert d["full_name"] == "pkg.impl.Engine"
    assert (d["line"], d["column"]) == (3, 6)
    # without the flag: stop at the import in main.py
    (g,) = proj.nav("goto", "main.py", 2, 0)
    assert g["module_path"] == "main.py"
    assert g["line"] == 1


def test_goto_follow_imports_relative_chain(proj):
    proj.write({
        "pkg/__init__.py": "",
        "pkg/b.py": "def b_fn():\n    pass\n",
        "pkg/a.py": "from .b import b_fn\n",
        "main.py": "from pkg.a import b_fn\nb_fn\n",
    })
    (d,) = proj.nav("goto", "main.py", 2, 0, "--follow-imports")
    assert d["module_path"] == "pkg/b.py"
    assert (d["line"], d["column"]) == (1, 4)


def test_goto_follow_imports_variable(proj):
    proj.write({
        "conf.py": "\nSETTING = 42\n",
        "main.py": "from conf import SETTING\nSETTING\n",
    })
    (d,) = proj.nav("goto", "main.py", 2, 0, "--follow-imports")
    assert d["module_path"] == "conf.py"
    assert d["name"] == "SETTING"
    assert (d["line"], d["column"]) == (2, 0)


def test_goto_follow_imports_unresolvable_falls_back_to_import(proj):
    proj.write({"main.py": "from nonexistent_mod_qzx import thing\nthing\n"})
    (d,) = proj.nav("goto", "main.py", 2, 0, "--follow-imports")
    assert d["module_path"] == "main.py"
    assert d["name"] == "thing"
    assert d["line"] == 1
    assert d["column"] == len("from nonexistent_mod_qzx import ")


def test_goto_follow_imports_local_name_unchanged(proj):
    proj.write({"main.py": "value = 1\nvalue\n"})
    (d,) = proj.nav("goto", "main.py", 2, 0, "--follow-imports")
    assert d["module_path"] == "main.py"
    assert (d["line"], d["column"]) == (1, 0)


def test_goto_follow_imports_with_project_flag_order(proj):
    proj.write({
        "lib/__init__.py": "",
        "lib/util.py": "def util_fn():\n    pass\n",
        "app/main.py": "from lib.util import util_fn\nutil_fn\n",
    })
    args = ["goto", "--project", str(proj.root), str(proj.root / "app/main.py"), "2", "0",
            "--follow-imports"]
    res = run_sith(args, proj.base)
    if res.returncode != 0:
        # flags placed after positionals must certainly be accepted
        args = ["goto", str(proj.root / "app/main.py"), "2", "0", "--follow-imports",
                "--project", str(proj.root)]
        res = run_sith(args, proj.base)
    assert res.returncode == 0, res.stderr
    (d,) = res.data["definitions"]
    assert d["module_path"] == "lib/util.py"


# ---------------------------------------------------------------------------
# Import-context completion
# ---------------------------------------------------------------------------

def test_import_completes_project_modules(proj):
    proj.write({"helper.py": HELPER, "pkg/__init__.py": "", "main.py": "import hel"})
    res = proj.complete("main.py")
    assert "helper" in res.names
    assert res.get("helper")["complete"] == "per"
    assert all(n.startswith("hel") for n in res.names)


def test_import_empty_prefix_lists_project_and_stdlib(proj):
    proj.write({"helper.py": HELPER, "pkg/__init__.py": "", "nspkg/m.py": "", "main.py": "import "})
    res = proj.complete("main.py")
    for n in ("helper", "pkg", "os", "json"):
        assert n in res.names
    assert not [c for c in res.completions if c["type"] == "keyword"]


def test_import_completion_includes_namespace_package(proj):
    proj.write({"nsdir_pkg/m.py": "", "main.py": "import nsdir_"})
    res = proj.complete("main.py")
    assert "nsdir_pkg" in res.names


def test_from_import_completes_stdlib_module_names(proj):
    proj.write({"main.py": "from collections import Ord"})
    res = proj.complete("main.py")
    assert "OrderedDict" in res.names
    assert res.get("OrderedDict")["complete"] == "eredDict"


def test_from_module_import_names(proj):
    proj.write({"helper.py": HELPER, "main.py": "from helper import "})
    res = proj.complete("main.py")
    for n in ("helper_fn", "HelperClass", "Product"):
        assert n in res.names
    assert "_private_thing" not in res.names
    assert "__version__" not in res.names
    assert not [c for c in res.completions if c["type"] == "keyword"]
    assert res.get("helper_fn")["type"] == "function"
    assert res.get("HelperClass")["type"] == "class"


def test_from_module_import_prefix(proj):
    proj.write({"helper.py": HELPER, "main.py": "from helper import HelperC"})
    res = proj.complete("main.py")
    assert res.names == ["HelperClass"]
    assert res.get("HelperClass")["complete"] == "lass"


def test_from_module_import_uses_dunder_all(proj):
    proj.write({
        "exp.py": "__all__ = ['beta', 'alpha']\nalpha = 1\nbeta = 2\ngamma = 3\n",
        "main.py": "from exp import ",
    })
    res = proj.complete("main.py")
    assert sorted(res.names) == ["alpha", "beta"]


def test_from_submodule_import_names(proj):
    proj.write({
        "pkg/__init__.py": "",
        "pkg/sub.py": "def sub_fn():\n    pass\nSUB_CONST = 1\n",
        "main.py": "from pkg.sub import ",
    })
    res = proj.complete("main.py")
    assert "sub_fn" in res.names
    assert "SUB_CONST" in res.names


def test_from_import_cursor_in_middle_of_statement(proj):
    proj.write({"helper.py": HELPER, "main.py": "from helper import helper_fn\nx = 1\n"})
    res = proj.complete("main.py", line=1, col=len("from helper import help"))
    assert "helper_fn" in res.names
    assert res.get("helper_fn")["complete"] == "er_fn"


def test_from_relative_import_names(proj):
    proj.write({
        "pkg/__init__.py": "",
        "pkg/b.py": "def b_fn():\n    pass\n",
        "pkg/a.py": "from .b import b_",
    })
    res = proj.complete("pkg/a.py")
    assert "b_fn" in res.names


def test_from_nonexistent_module_import_completion_empty(proj):
    proj.write({"main.py": "from nonexistent_mod_qzx import "})
    res = proj.complete("main.py")
    assert res.completions == []


# ---------------------------------------------------------------------------
# Cross-file attribute completion
# ---------------------------------------------------------------------------

def test_module_attribute_completion(proj):
    proj.write({"helper.py": HELPER, "main.py": "import helper\nhelper."})
    res = proj.complete("main.py")
    for n in ("helper_fn", "HelperClass", "Product"):
        assert n in res.names
    assert not [n for n in res.names if n.startswith("_")]


def test_module_attribute_completion_with_prefix(proj):
    proj.write({"helper.py": HELPER, "main.py": "import helper\nhelper.help"})
    res = proj.complete("main.py")
    assert "helper_fn" in res.names
    assert res.get("helper_fn")["complete"] == "er_fn"
    assert all(n.lower().startswith("help") for n in res.names)
    assert "Product" not in res.names


def test_imported_class_instance_attribute_completion(proj):
    proj.write({"helper.py": HELPER,
                "main.py": "from helper import HelperClass\nobj = HelperClass()\nobj."})
    res = proj.complete("main.py")
    assert "make" in res.names
    assert "attr_one" in res.names
    # private members come after public ones; dunders are not offered first
    names = res.names
    if "_hidden" in names:
        assert names.index("make") < names.index("_hidden")
    assert res.get("make")["type"] == "function"


def test_method_return_attribute_completion_across_files(proj):
    proj.write({"helper.py": HELPER,
                "main.py": "from helper import HelperClass\nHelperClass().make().desc"})
    res = proj.complete("main.py")
    assert "describe" in res.names


def test_submodule_attribute_completion_via_from_import(proj):
    proj.write({
        "pkg/__init__.py": "",
        "pkg/sub.py": "def sub_fn():\n    pass\n",
        "main.py": "from pkg import sub\nsub.",
    })
    res = proj.complete("main.py")
    assert "sub_fn" in res.names


def test_aliased_module_attribute_completion(proj):
    proj.write({
        "pkg/__init__.py": "",
        "pkg/sub.py": "def sub_fn():\n    pass\n",
        "main.py": "import pkg.sub as s\ns.",
    })
    res = proj.complete("main.py")
    assert "sub_fn" in res.names


def test_imported_name_visible_in_name_completion(proj):
    proj.write({"helper.py": HELPER, "main.py": "from helper import HelperClass\nHelperC"})
    res = proj.complete("main.py")
    assert "HelperClass" in res.names
    assert res.get("HelperClass")["type"] == "class"
