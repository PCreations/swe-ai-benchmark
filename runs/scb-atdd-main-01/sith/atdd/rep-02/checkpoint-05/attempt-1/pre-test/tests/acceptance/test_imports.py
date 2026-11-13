"""Acceptance tests for checkpoint 3: cross-file import resolution."""
import json

import pytest

from conftest import run_sith

KEYS = {"name", "type", "full_name", "module_path", "line", "column", "description", "docstring"}


def make_project(tmp_path, files):
    root = tmp_path / "proj"
    root.mkdir(exist_ok=True)
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return root


def locate(source, needle, occurrence=1, offset=0):
    idx = -1
    for _ in range(occurrence):
        idx = source.index(needle, idx + 1)
    idx += offset
    line = source.count("\n", 0, idx) + 1
    col = idx - (source.rfind("\n", 0, idx) + 1)
    return line, col


def defs_of(res):
    assert res.returncode == 0, res.stderr
    data = json.loads(res.stdout)
    assert list(data.keys()) == ["definitions"]
    for d in data["definitions"]:
        assert set(d.keys()) == KEYS, d
    return data["definitions"]


def nav(cmd, tmp_path, files, main, needle, occurrence=1, offset=0,
        project=True, follow=False):
    root = make_project(tmp_path, files)
    src = files[main]
    line, col = locate(src, needle, occurrence, offset)
    args = [cmd, root / main, line, col]
    if follow:
        args.append("--follow-imports")
    if project:
        args += ["--project", root]
    return defs_of(run_sith(args, tmp_path))


def single(defs):
    assert len(defs) == 1, defs
    return defs[0]


def complete_at_end(tmp_path, files, main, project=True):
    root = make_project(tmp_path, files)
    src = files[main]
    lines = src.split("\n")
    args = ["complete", root / main, len(lines), len(lines[-1])]
    if project:
        args += ["--project", root]
    res = run_sith(args, tmp_path)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)["completions"]


def names(comps):
    return [c["name"] for c in comps]


UTIL = '''\
"""Utility module."""
CONST = 3


def helper(x):
    """Help with x."""
    return x


class Widget:
    def spin(self):
        return 1

    def _hidden(self):
        return 2
'''

PKG_FILES = {
    "lib/__init__.py": "",
    "lib/util.py": UTIL,
    "app/main.py": "from lib.util import helper, Widget\nhelper(1)\nw = Widget()\nw\n",
}


# ---------------------------------------------------------------- project root


def test_infer_function_from_package_in_project_root(tmp_path):
    d = single(nav("infer", tmp_path, PKG_FILES, "app/main.py", "helper(1)"))
    assert d["name"] == "helper"
    assert d["type"] == "function"
    assert d["module_path"] == "lib/util.py"
    assert d["full_name"] == "lib.util.helper"
    assert d["line"] == 5
    assert d["column"] == 4
    assert "Help with x." in d["docstring"]


def test_infer_instance_from_package_class(tmp_path):
    d = single(nav("infer", tmp_path, PKG_FILES, "app/main.py", "w\n"))
    assert d["name"] == "Widget"
    assert d["type"] == "instance"
    assert d["module_path"] == "lib/util.py"
    assert d["full_name"] == "lib.util.Widget"
    assert d["line"] == 10
    assert d["column"] == 6


def test_without_project_flag_root_is_file_directory(tmp_path):
    # lib/ is not next to app/main.py, so the import is unresolvable.
    defs = nav("infer", tmp_path, PKG_FILES, "app/main.py", "helper(1)", project=False)
    assert defs == []


def test_without_project_flag_sibling_module_resolves(tmp_path):
    files = {
        "app/main.py": "from tools import CONST\nCONST\n",
        "app/tools.py": UTIL,
    }
    d = single(nav("infer", tmp_path, files, "app/main.py", "CONST\n", occurrence=2, project=False))
    assert d["name"] == "int"
    assert d["type"] == "instance"


def test_module_path_of_current_file_relative_to_project(tmp_path):
    d = single(nav("goto", tmp_path, PKG_FILES, "app/main.py", "helper(1)"))
    assert d["module_path"] == "app/main.py"


# ---------------------------------------------------------------- goto / --follow-imports


def test_goto_default_returns_import_statement(tmp_path):
    d = single(nav("goto", tmp_path, PKG_FILES, "app/main.py", "helper(1)"))
    assert d["name"] == "helper"
    assert d["module_path"] == "app/main.py"
    assert d["line"] == 1
    assert d["column"] == 21


def test_goto_follow_imports_returns_source_definition(tmp_path):
    d = single(nav("goto", tmp_path, PKG_FILES, "app/main.py", "helper(1)", follow=True))
    assert d["name"] == "helper"
    assert d["type"] == "function"
    assert d["module_path"] == "lib/util.py"
    assert d["full_name"] == "lib.util.helper"
    assert d["line"] == 5
    assert d["column"] == 4


def test_goto_follow_imports_class(tmp_path):
    d = single(nav("goto", tmp_path, PKG_FILES, "app/main.py", "Widget()", follow=True))
    assert d["name"] == "Widget"
    assert d["type"] == "class"
    assert d["module_path"] == "lib/util.py"
    assert d["line"] == 10
    assert d["column"] == 6


def test_goto_follow_imports_on_import_statement_name(tmp_path):
    d = single(nav("goto", tmp_path, PKG_FILES, "app/main.py", "helper,", follow=True))
    assert d["module_path"] == "lib/util.py"
    assert d["line"] == 5
    assert d["column"] == 4


def test_goto_follow_imports_through_chain(tmp_path):
    files = {
        "c.py": "\n\ndef final():\n    pass\n",
        "b.py": "from c import final\n",
        "a.py": "from b import final\nfinal()\n",
    }
    d = single(nav("goto", tmp_path, files, "a.py", "final()", follow=True))
    assert d["name"] == "final"
    assert d["module_path"] == "c.py"
    assert d["line"] == 3
    assert d["column"] == 4


def test_goto_follow_imports_through_alias(tmp_path):
    files = {
        "lib/__init__.py": "",
        "lib/util.py": UTIL,
        "main.py": "from lib.util import helper as h\nh(2)\n",
    }
    d = single(nav("goto", tmp_path, files, "main.py", "h(2)", follow=True))
    assert d["module_path"] == "lib/util.py"
    assert d["line"] == 5
    assert d["column"] == 4


def test_goto_follow_imports_variable(tmp_path):
    files = {"conf.py": "x = 0\nVALUE = 42\n", "main.py": "from conf import VALUE\nVALUE\n"}
    d = single(nav("goto", tmp_path, files, "main.py", "VALUE\n", occurrence=2, follow=True))
    assert d["name"] == "VALUE"
    assert d["module_path"] == "conf.py"
    assert d["line"] == 2
    assert d["column"] == 0


def test_goto_follow_imports_local_definition_unchanged(tmp_path):
    files = {"main.py": "def local():\n    pass\nlocal()\n"}
    d = single(nav("goto", tmp_path, files, "main.py", "local()", follow=True))
    assert d["module_path"] == "main.py"
    assert d["line"] == 1
    assert d["column"] == 4


def test_goto_follow_imports_missing_module_falls_back_to_import(tmp_path):
    files = {"main.py": "from nosuchmodule_qq import thing\nthing\n"}
    d = single(nav("goto", tmp_path, files, "main.py", "thing\n", occurrence=2, follow=True))
    assert d["name"] == "thing"
    assert d["module_path"] == "main.py"
    assert d["line"] == 1
    assert d["column"] == 28


def test_goto_follow_imports_stdlib_falls_back_to_import(tmp_path):
    files = {"main.py": "from json import dumps\ndumps\n"}
    d = single(nav("goto", tmp_path, files, "main.py", "dumps\n", occurrence=2, follow=True))
    assert d["name"] == "dumps"
    assert d["module_path"] == "main.py"
    assert d["line"] == 1
    assert d["column"] == 17


def test_goto_follow_imports_missing_name_in_project_module_falls_back(tmp_path):
    files = {"conf.py": "x = 1\n", "main.py": "from conf import absent\nabsent\n"}
    d = single(nav("goto", tmp_path, files, "main.py", "absent\n", occurrence=2, follow=True))
    assert d["module_path"] == "main.py"
    assert d["line"] == 1
    assert d["column"] == 17


# ---------------------------------------------------------------- relative imports


REL_FILES = {
    "pkg/__init__.py": "",
    "pkg/b.py": "def thing():\n    return 1\n",
    "pkg/a.py": "from .b import thing\nthing()\n",
    "pkg/c.py": "from . import b\nb.thing()\n",
    "pkg/sub/__init__.py": "",
    "pkg/sub/m.py": "from ..b import thing\nthing()\n",
}


def test_relative_import_same_package(tmp_path):
    d = single(nav("infer", tmp_path, REL_FILES, "pkg/a.py", "thing()"))
    assert d["module_path"] == "pkg/b.py"
    assert d["full_name"] == "pkg.b.thing"
    assert d["line"] == 1
    assert d["column"] == 4


def test_relative_import_of_sibling_module(tmp_path):
    d = single(nav("infer", tmp_path, REL_FILES, "pkg/c.py", "thing()"))
    assert d["module_path"] == "pkg/b.py"
    assert d["name"] == "thing"


def test_relative_import_parent_package(tmp_path):
    d = single(nav("infer", tmp_path, REL_FILES, "pkg/sub/m.py", "thing()"))
    assert d["module_path"] == "pkg/b.py"
    assert d["full_name"] == "pkg.b.thing"


def test_relative_import_follow_imports(tmp_path):
    d = single(nav("goto", tmp_path, REL_FILES, "pkg/sub/m.py", "thing()", follow=True))
    assert d["module_path"] == "pkg/b.py"
    assert d["line"] == 1
    assert d["column"] == 4


def test_relative_import_above_project_root_unresolvable(tmp_path):
    files = {
        "outside.py": "def thing():\n    return 1\n",
        "inner/main.py": "from ..outside import thing\nthing()\n",
    }
    root = make_project(tmp_path, files)
    src = files["inner/main.py"]
    line, col = locate(src, "thing()")
    res = run_sith(["infer", root / "inner/main.py", line, col, "--project", root / "inner"],
                   tmp_path)
    assert defs_of(res) == []


# ---------------------------------------------------------------- star imports


def test_star_import_without_all_exports_public_names(tmp_path):
    files = {
        "mod.py": "def pub_func():\n    pass\n_priv_val = 1\npub_val = 2\n",
        "main.py": "from mod import *\npub",
    }
    comps = names(complete_at_end(tmp_path, files, "main.py"))
    assert "pub_func" in comps
    assert "pub_val" in comps


def test_star_import_without_all_hides_private(tmp_path):
    files = {
        "mod.py": "_priv_val = 1\npub_val = 2\n",
        "main.py": "from mod import *\n_priv",
    }
    assert "_priv_val" not in names(complete_at_end(tmp_path, files, "main.py"))


def test_star_import_with_all_uses_exactly_all(tmp_path):
    files = {
        "mod.py": "__all__ = ['zz_one', '_zz_hidden']\nzz_one = 1\nzz_two = 2\n_zz_hidden = 3\n",
        "main.py": "from mod import *\n",
    }
    root = make_project(tmp_path, files)
    for prefix, present, absent in [("zz_", ["zz_one"], ["zz_two"]),
                                    ("_zz", ["_zz_hidden"], [])]:
        (root / "main.py").write_text("from mod import *\n" + prefix, encoding="utf-8")
        res = run_sith(["complete", root / "main.py", 2, len(prefix), "--project", root],
                       tmp_path)
        assert res.returncode == 0, res.stderr
        got = names(json.loads(res.stdout)["completions"])
        for n in present:
            assert n in got, (prefix, got)
        for n in absent:
            assert n not in got, (prefix, got)


def test_star_import_infer(tmp_path):
    files = {
        "mod.py": "class Gadget:\n    pass\n",
        "main.py": "from mod import *\ng = Gadget()\ng\n",
    }
    d = single(nav("infer", tmp_path, files, "main.py", "g\n", occurrence=1))
    assert d["name"] == "Gadget"
    assert d["type"] == "instance"
    assert d["module_path"] == "mod.py"


def test_star_import_name_not_in_all_unresolved(tmp_path):
    files = {
        "mod.py": "__all__ = ['a']\na = 1\nb = 2\n",
        "main.py": "from mod import *\nb\n",
    }
    assert nav("infer", tmp_path, files, "main.py", "b\n") == []


# ---------------------------------------------------------------- namespace packages


def test_namespace_package_import(tmp_path):
    files = {
        "ns/inner.py": "def nsfunc():\n    pass\n",
        "main.py": "from ns.inner import nsfunc\nnsfunc()\n",
    }
    d = single(nav("infer", tmp_path, files, "main.py", "nsfunc()"))
    assert d["module_path"] == "ns/inner.py"
    assert d["full_name"] == "ns.inner.nsfunc"


def test_import_package_attribute_chain(tmp_path):
    files = {
        "lib/__init__.py": "",
        "lib/util.py": UTIL,
        "main.py": "import lib.util\nlib.util.helper(1)\n",
    }
    d = single(nav("infer", tmp_path, files, "main.py", "helper(1)"))
    assert d["module_path"] == "lib/util.py"
    assert d["line"] == 5


def test_infer_module_import(tmp_path):
    files = {"lib/__init__.py": "", "lib/util.py": UTIL, "main.py": "from lib import util\nutil\n"}
    d = single(nav("infer", tmp_path, files, "main.py", "util\n", occurrence=2))
    assert d["type"] == "module"
    assert d["module_path"] == "lib/util.py"
    assert d["full_name"] == "lib.util"


# ---------------------------------------------------------------- error handling


def test_circular_imports_terminate(tmp_path):
    files = {
        "a.py": "from b import bee\n\ndef ay():\n    return 1\n",
        "b.py": "from a import ay\n\ndef bee():\n    return 2\n",
        "main.py": "from a import ay, bee\nay()\nbee()\n",
    }
    d = single(nav("infer", tmp_path, files, "main.py", "bee()"))
    assert d["module_path"] == "b.py"
    assert d["name"] == "bee"
    d2 = single(nav("infer", tmp_path, files, "main.py", "ay()"))
    assert d2["module_path"] == "a.py"


def test_circular_star_imports_terminate(tmp_path):
    files = {
        "a.py": "from b import *\nA_VAL = 1\n",
        "b.py": "from a import *\nB_VAL = 2\n",
        "main.py": "from a import *\nB_VAL\n",
    }
    root = make_project(tmp_path, files)
    res = run_sith(["infer", root / "main.py", 2, 0, "--project", root], tmp_path)
    defs_of(res)  # must terminate with valid output
    res = run_sith(["complete", root / "main.py", 2, 2, "--project", root], tmp_path)
    assert res.returncode == 0, res.stderr


def test_nonexistent_module_infer_and_goto_empty(tmp_path):
    files = {"main.py": "import nosuchmod_qq\nnosuchmod_qq.attr\n"}
    assert nav("infer", tmp_path, files, "main.py", "attr") == []
    assert nav("goto", tmp_path, files, "main.py", "attr") == []


def test_nonexistent_module_attribute_completion_empty(tmp_path):
    files = {"main.py": "import nosuchmod_qq\nnosuchmod_qq."}
    assert complete_at_end(tmp_path, files, "main.py") == []


def test_syntax_error_in_imported_file_tolerated(tmp_path):
    files = {
        "broken.py": "def good():\n    return 1\n\ndef bad(:\n    pass\n",
        "main.py": "from broken import good\ngood()\n",
    }
    d = single(nav("infer", tmp_path, files, "main.py", "good()"))
    assert d["module_path"] == "broken.py"
    assert d["line"] == 1
    assert d["column"] == 4


# ---------------------------------------------------------------- import completion


COMP_FILES = {
    "zqmod.py": "__doc__ = 'x'\ndef zq_pub():\n    pass\n_zq_priv = 1\nzq_val = 2\n",
    "zqpkg/__init__.py": "PKG_CONST = 1\n",
    "zqpkg/zqsub.py": "def sub_func():\n    pass\nsub_val = 1\n",
    "zqall.py": "__all__ = ['listed']\nlisted = 1\nunlisted = 2\n",
}


def with_main(src):
    files = dict(COMP_FILES)
    files["main.py"] = src
    return files


def test_import_completes_project_modules(tmp_path):
    comps = complete_at_end(tmp_path, with_main("import zq"), "main.py")
    got = names(comps)
    assert "zqmod" in got
    assert "zqpkg" in got
    assert "zqall" in got
    for c in comps:
        assert c["name"].startswith("zq")
        assert c["type"] == "module"
    zm = [c for c in comps if c["name"] == "zqmod"][0]
    assert zm["complete"] == "mod"


def test_import_completes_stdlib_modules(tmp_path):
    got = names(complete_at_end(tmp_path, with_main("import jso"), "main.py"))
    assert "json" in got


def test_import_empty_prefix_lists_modules(tmp_path):
    got = names(complete_at_end(tmp_path, with_main("import "), "main.py"))
    assert "zqmod" in got
    assert "zqpkg" in got


def test_from_import_completes_module_names(tmp_path):
    got = names(complete_at_end(tmp_path, with_main("from zqmod import zq"), "main.py"))
    assert "zq_pub" in got
    assert "zq_val" in got


def test_from_import_empty_prefix_public_names(tmp_path):
    got = names(complete_at_end(tmp_path, with_main("from zqmod import "), "main.py"))
    assert "zq_pub" in got
    assert "zq_val" in got
    assert "_zq_priv" not in got


def test_from_import_respects_all(tmp_path):
    got = names(complete_at_end(tmp_path, with_main("from zqall import "), "main.py"))
    assert "listed" in got
    assert "unlisted" not in got


def test_from_import_types(tmp_path):
    comps = complete_at_end(tmp_path, with_main("from zqmod import zq"), "main.py")
    by = {c["name"]: c for c in comps}
    assert by["zq_pub"]["type"] == "function"
    assert by["zq_pub"]["complete"] == "_pub"
    assert by["zq_val"]["type"] == "instance"


def test_from_import_ordering_public_then_private(tmp_path):
    files = with_main("from zqord import ")
    files["zqord.py"] = "b_name = 1\na_name = 2\n"
    got = names(complete_at_end(tmp_path, files, "main.py"))
    assert got.index("a_name") < got.index("b_name")


def test_from_package_import_names(tmp_path):
    got = names(complete_at_end(tmp_path, with_main("from zqpkg import PKG"), "main.py"))
    assert "PKG_CONST" in got


def test_from_submodule_import_names(tmp_path):
    got = names(complete_at_end(tmp_path, with_main("from zqpkg.zqsub import "), "main.py"))
    assert "sub_func" in got
    assert "sub_val" in got


def test_from_stdlib_import_names(tmp_path):
    got = names(complete_at_end(tmp_path, with_main("from json import dum"), "main.py"))
    assert "dumps" in got
    assert "dump" in got


def test_from_nonexistent_module_import_completion_empty(tmp_path):
    got = complete_at_end(tmp_path, with_main("from nosuchmod_qq import "), "main.py")
    assert got == []


def test_import_completion_in_subdir_uses_project_root(tmp_path):
    files = dict(COMP_FILES)
    files["app/main.py"] = "import zqp"
    got = names(complete_at_end(tmp_path, files, "app/main.py"))
    assert "zqpkg" in got


# ---------------------------------------------------------------- cross-file attribute completion


def test_attribute_completion_on_imported_module(tmp_path):
    comps = complete_at_end(tmp_path, with_main("import zqmod\nzqmod.zq"), "main.py")
    by = {c["name"]: c for c in comps}
    assert "zq_pub" in by
    assert by["zq_pub"]["type"] == "function"
    assert "zq_val" in by


def test_attribute_completion_on_imported_submodule(tmp_path):
    got = names(complete_at_end(
        tmp_path, with_main("from zqpkg import zqsub\nzqsub."), "main.py"))
    assert "sub_func" in got
    assert "sub_val" in got


def test_attribute_completion_on_dotted_import(tmp_path):
    got = names(complete_at_end(
        tmp_path, with_main("import zqpkg.zqsub\nzqpkg.zqsub.sub"), "main.py"))
    assert "sub_func" in got


def test_attribute_completion_on_imported_class_instance(tmp_path):
    files = {"lib/__init__.py": "", "lib/util.py": UTIL,
             "app/main.py": "from lib.util import Widget\nWidget().sp"}
    comps = complete_at_end(tmp_path, files, "app/main.py")
    assert names(comps) == ["spin"]
    assert comps[0]["type"] == "function"


def test_attribute_completion_with_relative_import(tmp_path):
    files = dict(REL_FILES)
    files["pkg/d.py"] = "from . import b\nb.thi"
    got = names(complete_at_end(tmp_path, files, "pkg/d.py"))
    assert got == ["thing"]
