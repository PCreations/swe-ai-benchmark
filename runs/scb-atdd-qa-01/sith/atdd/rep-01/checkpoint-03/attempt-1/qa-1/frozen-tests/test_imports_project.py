"""Acceptance tests for checkpoint 3: project root, cross-file import
resolution, `goto --follow-imports`, and import-context completion."""
import json
import os
import subprocess
import sys
import textwrap

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SITH = os.path.join(ROOT, "sith.py")
TIMEOUT = 50

FIELDS = {"name", "type", "full_name", "module_path", "line", "column",
          "description", "docstring"}


def run(args, cwd):
    return subprocess.run(
        [sys.executable, SITH] + [str(a) for a in args],
        capture_output=True, text=True, timeout=TIMEOUT, cwd=str(cwd),
    )


def make(root, files):
    """Create files (relative posix paths -> source) under root."""
    for rel, content in files.items():
        p = root.joinpath(*rel.split("/"))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(content), encoding="utf-8")
    return root


def locate(path, line, token, occurrence=0, offset=0):
    text = path.read_text(encoding="utf-8").split("\n")[line - 1]
    col = -1
    for _ in range(occurrence + 1):
        col = text.index(token, col + 1)
    return col + offset


def nav(cmd, root, rel, line, token, occurrence=0, offset=0,
        project=None, follow=False):
    path = root.joinpath(*rel.split("/"))
    col = locate(path, line, token, occurrence, offset)
    args = [cmd, path, line, col]
    if project is not None:
        args += ["--project", project]
    if follow:
        args.append("--follow-imports")
    proc = run(args, cwd=root)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert list(data.keys()) == ["definitions"]
    for d in data["definitions"]:
        assert set(d.keys()) == FIELDS
    return data["definitions"]


def infer(*a, **k):
    return nav("infer", *a, **k)


def goto(*a, **k):
    return nav("goto", *a, **k)


def complete(root, rel, line=None, col=None, project=None):
    path = root.joinpath(*rel.split("/"))
    lines = path.read_text(encoding="utf-8").rstrip("\n").split("\n")
    if line is None:
        line, col = len(lines), len(lines[-1])
    args = ["complete", path, line, col]
    if project is not None:
        args += ["--project", project]
    proc = run(args, cwd=root)
    assert proc.returncode == 0, proc.stderr
    comps = json.loads(proc.stdout)["completions"]
    return comps


def names(comps):
    return [c["name"] for c in comps]


def by_name(comps):
    return {c["name"]: c for c in comps}


MODELS = """\
class User:
    \"\"\"A user.\"\"\"

    def __init__(self, name):
        self.name = name

    def greet(self):
        return "hi"


def make_user(name):
    return User(name)


_hidden = 1
"""


# ---------------------------------------------------------------------------
# Project root / module qualified names / path convention
# ---------------------------------------------------------------------------


def test_project_flag_resolves_package_module_from_subdir(tmp_path):
    make(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/models.py": MODELS,
        "app/main.py": "from pkg.models import User\nu = User('a')\nu\n",
    })
    defs = infer(tmp_path, "app/main.py", 3, "u", project=tmp_path)
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "User"
    assert d["type"] == "instance"
    assert d["full_name"] == "pkg.models.User"
    assert d["module_path"] == "pkg/models.py"
    assert (d["line"], d["column"]) == (1, 6)


def test_without_project_flag_root_is_file_directory(tmp_path):
    # pkg lives at tmp_path, but the file is in app/ and no --project given:
    # the root is app/, so `pkg` cannot be found.
    make(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/models.py": MODELS,
        "app/main.py": "from pkg.models import User\nu = User('a')\nu\n",
    })
    assert infer(tmp_path, "app/main.py", 3, "u") == []


def test_project_flag_explicit_infer(tmp_path):
    make(tmp_path, {
        "lib/__init__.py": "",
        "lib/util.py": "def helper(x):\n    return x\n",
        "app/main.py": "from lib.util import helper\nhelper\n",
    })
    path = tmp_path / "app" / "main.py"
    proc = run(["infer", path, 2, 0, "--project", tmp_path], cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    defs = json.loads(proc.stdout)["definitions"]
    assert [(d["full_name"], d["module_path"]) for d in defs] == [
        ("lib.util.helper", "lib/util.py")]


def test_main_file_full_name_uses_project_root(tmp_path):
    make(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/sub/__init__.py": "",
        "pkg/sub/mod.py": "class Widget:\n    pass\n\nw = Widget()\nw\n",
    })
    defs = infer(tmp_path, "pkg/sub/mod.py", 5, "w", project=tmp_path)
    assert len(defs) == 1
    assert defs[0]["full_name"] == "pkg.sub.mod.Widget"
    assert defs[0]["module_path"] == "pkg/sub/mod.py"


def test_infer_function_in_nested_package_uses_posix_path(tmp_path):
    make(tmp_path, {
        "a/__init__.py": "",
        "a/b/__init__.py": "",
        "a/b/c.py": "def deep(x):\n    \"\"\"Deep doc.\"\"\"\n    return x\n",
        "main.py": "from a.b.c import deep\ndeep\n",
    })
    defs = infer(tmp_path, "main.py", 2, "deep")
    assert len(defs) == 1
    d = defs[0]
    assert d["type"] == "function"
    assert d["full_name"] == "a.b.c.deep"
    assert d["module_path"] == "a/b/c.py"
    assert "\\" not in d["module_path"]
    assert (d["line"], d["column"]) == (1, 4)
    assert d["description"] == "def deep(x)"
    assert "Deep doc." in d["docstring"]


# ---------------------------------------------------------------------------
# Absolute imports
# ---------------------------------------------------------------------------


def test_import_module_then_attribute_access(tmp_path):
    make(tmp_path, {
        "models.py": MODELS,
        "main.py": "import models\nu = models.make_user('x')\nu\n",
    })
    defs = infer(tmp_path, "main.py", 3, "u")
    assert [(d["name"], d["type"], d["full_name"], d["module_path"]) for d in defs] == [
        ("User", "instance", "models.User", "models.py")]


def test_import_dotted_package_attribute(tmp_path):
    make(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/models.py": MODELS,
        "main.py": "import pkg.models\nu = pkg.models.User('a')\nu\n",
    })
    defs = infer(tmp_path, "main.py", 3, "u")
    assert [(d["full_name"], d["module_path"]) for d in defs] == [
        ("pkg.models.User", "pkg/models.py")]


def test_import_as_alias(tmp_path):
    make(tmp_path, {
        "models.py": MODELS,
        "main.py": "import models as m\nm.User\n",
    })
    defs = infer(tmp_path, "main.py", 2, "User")
    assert [(d["type"], d["full_name"], d["line"], d["column"]) for d in defs] == [
        ("class", "models.User", 1, 6)]


def test_infer_module_name_is_module(tmp_path):
    make(tmp_path, {
        "models.py": MODELS,
        "main.py": "import models\nmodels\n",
    })
    defs = infer(tmp_path, "main.py", 2, "models")
    assert len(defs) == 1
    assert defs[0]["type"] == "module"
    assert defs[0]["module_path"] == "models.py"


def test_package_init_reexport(tmp_path):
    make(tmp_path, {
        "pkg/__init__.py": "from .models import User\n",
        "pkg/models.py": MODELS,
        "main.py": "from pkg import User\nUser('a').greet\n",
    })
    defs = infer(tmp_path, "main.py", 2, "greet")
    assert [(d["type"], d["full_name"], d["module_path"], d["line"]) for d in defs] == [
        ("function", "pkg.models.User.greet", "pkg/models.py", 7)]


def test_namespace_package_import(tmp_path):
    make(tmp_path, {
        "nspkg/tools.py": "def tool():\n    return 1\n",
        "main.py": "from nspkg.tools import tool\ntool\n",
    })
    defs = infer(tmp_path, "main.py", 2, "tool")
    assert [(d["full_name"], d["module_path"], d["line"]) for d in defs] == [
        ("nspkg.tools.tool", "nspkg/tools.py", 1)]


def test_project_module_shadows_stdlib(tmp_path):
    make(tmp_path, {
        "json.py": "def loads_custom():\n    return 1\n",
        "main.py": "import json\njson.loads_custom\n",
    })
    defs = infer(tmp_path, "main.py", 2, "loads_custom")
    assert [(d["full_name"], d["module_path"]) for d in defs] == [
        ("json.loads_custom", "json.py")]


def test_stdlib_module_resolves(tmp_path):
    make(tmp_path, {"main.py": "import json\njson.dumps\n"})
    defs = infer(tmp_path, "main.py", 2, "dumps")
    assert len(defs) == 1
    assert defs[0]["type"] == "function"
    assert defs[0]["full_name"] == "json.dumps"


def test_nonexistent_module_infer_empty(tmp_path):
    make(tmp_path, {"main.py": "import nosuchmod_zz\nnosuchmod_zz.thing\n"})
    assert infer(tmp_path, "main.py", 2, "thing") == []
    assert infer(tmp_path, "main.py", 2, "nosuchmod_zz") == []


def test_nonexistent_from_import_infer_empty(tmp_path):
    make(tmp_path, {"main.py": "from nosuchmod_zz import Thing\nThing\n"})
    assert infer(tmp_path, "main.py", 2, "Thing") == []


def test_missing_name_in_existing_module_infer_empty(tmp_path):
    make(tmp_path, {
        "models.py": MODELS,
        "main.py": "from models import Missing\nMissing\n",
    })
    assert infer(tmp_path, "main.py", 2, "Missing") == []


def test_infer_follows_chain_of_reexports(tmp_path):
    make(tmp_path, {
        "a.py": "from b import Thing\n",
        "b.py": "from c import Thing\n",
        "c.py": "class Thing:\n    pass\n",
        "main.py": "from a import Thing\nt = Thing()\nt\n",
    })
    defs = infer(tmp_path, "main.py", 3, "t")
    assert [(d["type"], d["full_name"], d["module_path"]) for d in defs] == [
        ("instance", "c.Thing", "c.py")]


def test_imported_variable_type(tmp_path):
    make(tmp_path, {
        "conf.py": "TIMEOUT = 30\nNAME = 'svc'\n",
        "main.py": "from conf import TIMEOUT, NAME\nTIMEOUT\nNAME\n",
    })
    assert [d["full_name"] for d in infer(tmp_path, "main.py", 2, "TIMEOUT")] == ["builtins.int"]
    assert [d["full_name"] for d in infer(tmp_path, "main.py", 3, "NAME")] == ["builtins.str"]


def test_syntax_error_in_imported_file_tolerated(tmp_path):
    make(tmp_path, {
        "broken.py": "class Good:\n    pass\n\ndef bad(:\n    pass\n",
        "main.py": "from broken import Good\ng = Good()\ng\n",
    })
    defs = infer(tmp_path, "main.py", 3, "g")
    assert [(d["type"], d["full_name"], d["module_path"]) for d in defs] == [
        ("instance", "broken.Good", "broken.py")]


# ---------------------------------------------------------------------------
# Relative imports
# ---------------------------------------------------------------------------


def test_relative_import_same_package(tmp_path):
    make(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/models.py": MODELS,
        "pkg/service.py": "from .models import User\nu = User('a')\nu\n",
    })
    defs = infer(tmp_path, "pkg/service.py", 3, "u", project=tmp_path)
    assert [(d["full_name"], d["module_path"]) for d in defs] == [
        ("pkg.models.User", "pkg/models.py")]


def test_relative_import_parent_package(tmp_path):
    make(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/models.py": MODELS,
        "pkg/sub/__init__.py": "",
        "pkg/sub/svc.py": "from ..models import make_user\nmake_user\n",
    })
    defs = infer(tmp_path, "pkg/sub/svc.py", 2, "make_user", project=tmp_path)
    assert [(d["type"], d["full_name"], d["module_path"], d["line"]) for d in defs] == [
        ("function", "pkg.models.make_user", "pkg/models.py", 11)]


def test_relative_import_dot_only(tmp_path):
    make(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/models.py": MODELS,
        "pkg/service.py": "from . import models\nmodels.User\n",
    })
    defs = infer(tmp_path, "pkg/service.py", 2, "User", project=tmp_path)
    assert [(d["type"], d["full_name"], d["module_path"]) for d in defs] == [
        ("class", "pkg.models.User", "pkg/models.py")]


def test_relative_import_above_project_root_unresolvable(tmp_path):
    # outside.py exists above the project root, but must not be reachable.
    make(tmp_path, {
        "outside.py": "class Out:\n    pass\n",
        "proj/__init__.py": "",
        "proj/mod.py": "from ..outside import Out\nOut\n",
    })
    defs = infer(tmp_path, "proj/mod.py", 2, "Out", project=tmp_path / "proj")
    assert defs == []


# ---------------------------------------------------------------------------
# Star imports
# ---------------------------------------------------------------------------


def test_star_import_without_all_public_names(tmp_path):
    make(tmp_path, {
        "models.py": MODELS,
        "main.py": "from models import *\nUser\n_hidden\n",
    })
    defs = infer(tmp_path, "main.py", 2, "User")
    assert [(d["type"], d["full_name"]) for d in defs] == [("class", "models.User")]
    assert infer(tmp_path, "main.py", 3, "_hidden") == []


def test_star_import_with_all(tmp_path):
    make(tmp_path, {
        "mod.py": "__all__ = ['exported', '_special']\n"
                  "def exported():\n    pass\n"
                  "def not_exported():\n    pass\n"
                  "def _special():\n    pass\n",
        "main.py": "from mod import *\nexported\nnot_exported\n_special\n",
    })
    assert [d["full_name"] for d in infer(tmp_path, "main.py", 2, "exported")] == ["mod.exported"]
    assert infer(tmp_path, "main.py", 3, "not_exported") == []
    assert [d["full_name"] for d in infer(tmp_path, "main.py", 4, "_special")] == ["mod._special"]


def test_star_import_completion(tmp_path):
    make(tmp_path, {
        "models.py": MODELS,
        "main.py": "from models import *\nmake_\n",
    })
    comps = complete(tmp_path, "main.py")
    assert "make_user" in names(comps)


# ---------------------------------------------------------------------------
# Circular imports
# ---------------------------------------------------------------------------


def test_circular_import_does_not_hang(tmp_path):
    make(tmp_path, {
        "a.py": "from b import B\n\nclass A:\n    pass\n",
        "b.py": "from a import A\n\nclass B:\n    pass\n",
        "main.py": "from a import A, B\nA\nB\n",
    })
    defs_a = infer(tmp_path, "main.py", 2, "A")
    assert [(d["full_name"], d["module_path"]) for d in defs_a] == [("a.A", "a.py")]
    defs_b = infer(tmp_path, "main.py", 3, "B")
    assert [(d["full_name"], d["module_path"]) for d in defs_b] == [("b.B", "b.py")]


def test_circular_star_imports_do_not_hang(tmp_path):
    make(tmp_path, {
        "a.py": "from b import *\nX = 1\n",
        "b.py": "from a import *\nY = 2\n",
        "main.py": "from a import *\nY\n",
    })
    proc_defs = infer(tmp_path, "main.py", 2, "Y")
    assert [d["full_name"] for d in proc_defs] == ["builtins.int"]


def test_self_import_does_not_hang(tmp_path):
    make(tmp_path, {"main.py": "import main\nmain.foo\nfoo = 1\n"})
    path = tmp_path / "main.py"
    for cmd in ("infer", "goto"):
        proc = run([cmd, path, 2, 5], cwd=tmp_path)
        assert proc.returncode == 0, proc.stderr
        json.loads(proc.stdout)


# ---------------------------------------------------------------------------
# goto / --follow-imports
# ---------------------------------------------------------------------------


def test_goto_default_returns_import_statement(tmp_path):
    make(tmp_path, {
        "models.py": MODELS,
        "main.py": "import os\nfrom models import User\nUser('a')\n",
    })
    defs = goto(tmp_path, "main.py", 3, "User")
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "User"
    assert d["module_path"] == "main.py"
    assert (d["line"], d["column"]) == (2, 19)


def test_goto_follow_imports_returns_source_definition(tmp_path):
    make(tmp_path, {
        "models.py": MODELS,
        "main.py": "import os\nfrom models import User\nUser('a')\n",
    })
    defs = goto(tmp_path, "main.py", 3, "User", follow=True)
    assert defs == [{
        "name": "User", "type": "class", "full_name": "models.User",
        "module_path": "models.py", "line": 1, "column": 6,
        "description": "class User", "docstring": defs[0]["docstring"],
    }]
    assert "A user." in defs[0]["docstring"]


def test_goto_follow_imports_through_chain(tmp_path):
    make(tmp_path, {
        "pkg/__init__.py": "from .impl import run\n",
        "pkg/impl.py": "x = 1\n\n\ndef run(arg):\n    return arg\n",
        "main.py": "from pkg import run\nrun(1)\n",
    })
    defs = goto(tmp_path, "main.py", 2, "run", follow=True)
    assert [(d["name"], d["type"], d["full_name"], d["module_path"], d["line"], d["column"])
            for d in defs] == [("run", "function", "pkg.impl.run", "pkg/impl.py", 4, 4)]
    # Without the flag: the import in main.py
    defs = goto(tmp_path, "main.py", 2, "run")
    assert [(d["module_path"], d["line"]) for d in defs] == [("main.py", 1)]


def test_goto_follow_imports_with_alias(tmp_path):
    make(tmp_path, {
        "models.py": MODELS,
        "main.py": "from models import make_user as mk\nmk('a')\n",
    })
    defs = goto(tmp_path, "main.py", 2, "mk", follow=True)
    assert [(d["name"], d["full_name"], d["module_path"], d["line"], d["column"])
            for d in defs] == [("make_user", "models.make_user", "models.py", 11, 4)]


def test_goto_follow_imports_variable(tmp_path):
    make(tmp_path, {
        "conf.py": "import os\n\nTIMEOUT = 30\n",
        "main.py": "from conf import TIMEOUT\nprint(TIMEOUT)\n",
    })
    defs = goto(tmp_path, "main.py", 2, "TIMEOUT", follow=True)
    assert [(d["name"], d["type"], d["full_name"], d["module_path"], d["line"], d["column"])
            for d in defs] == [("TIMEOUT", "statement", "conf.TIMEOUT", "conf.py", 3, 0)]


def test_goto_follow_imports_module_attribute(tmp_path):
    make(tmp_path, {
        "models.py": MODELS,
        "main.py": "import models\nmodels.make_user('a')\n",
    })
    defs = goto(tmp_path, "main.py", 2, "make_user", follow=True)
    assert [(d["full_name"], d["module_path"], d["line"], d["column"]) for d in defs] == [
        ("models.make_user", "models.py", 11, 4)]


def test_goto_follow_imports_unresolvable_falls_back_to_import(tmp_path):
    make(tmp_path, {
        "main.py": "import os\nfrom nosuchpkg_zz import thing\nthing()\n",
    })
    defs = goto(tmp_path, "main.py", 3, "thing", follow=True)
    assert len(defs) == 1
    d = defs[0]
    assert d["name"] == "thing"
    assert d["module_path"] == "main.py"
    # "from nosuchpkg_zz import " is 25 characters long.
    assert (d["line"], d["column"]) == (2, 25)


def test_goto_follow_imports_missing_name_falls_back_to_import(tmp_path):
    make(tmp_path, {
        "models.py": MODELS,
        "main.py": "from models import Nope\nNope\n",
    })
    defs = goto(tmp_path, "main.py", 2, "Nope", follow=True)
    assert [(d["name"], d["module_path"], d["line"]) for d in defs] == [
        ("Nope", "main.py", 1)]


def test_goto_follow_imports_with_project_flag(tmp_path):
    make(tmp_path, {
        "lib/__init__.py": "",
        "lib/util.py": "def helper(x):\n    return x\n",
        "app/main.py": "from lib.util import helper\nhelper(1)\n",
    })
    defs = goto(tmp_path, "app/main.py", 2, "helper", project=tmp_path, follow=True)
    assert [(d["full_name"], d["module_path"], d["line"], d["column"]) for d in defs] == [
        ("lib.util.helper", "lib/util.py", 1, 4)]


def test_goto_follow_imports_local_name_unchanged(tmp_path):
    make(tmp_path, {"main.py": "value = 1\nprint(value)\n"})
    defs = goto(tmp_path, "main.py", 2, "value", follow=True)
    assert [(d["name"], d["module_path"], d["line"], d["column"]) for d in defs] == [
        ("value", "main.py", 1, 0)]


# ---------------------------------------------------------------------------
# Import-context completion
# ---------------------------------------------------------------------------


def _check_groups(ns):
    def group(n):
        if n.startswith("__") and n.endswith("__"):
            return 2
        return 1 if n.startswith("_") else 0
    gs = [group(n) for n in ns]
    assert gs == sorted(gs)


def test_complete_import_top_level_project_modules(tmp_path):
    make(tmp_path, {
        "zz_alpha.py": "",
        "zz_beta/__init__.py": "",
        "zz_nsdir/mod.py": "",
        "main.py": "import zz_\n",
    })
    comps = complete(tmp_path, "main.py")
    d = by_name(comps)
    assert {"zz_alpha", "zz_beta", "zz_nsdir"} <= set(d)
    assert d["zz_alpha"]["complete"] == "alpha"
    assert d["zz_alpha"]["type"] == "module"
    assert d["zz_beta"]["type"] == "module"
    ns = names(comps)
    assert ns.index("zz_alpha") < ns.index("zz_beta")


def test_complete_import_does_not_offer_non_modules(tmp_path):
    make(tmp_path, {
        "zz_mod.py": "",
        "zz_data.txt": "hello",
        "main.py": "import zz_\n",
    })
    ns = names(complete(tmp_path, "main.py"))
    assert "zz_mod" in ns
    assert "zz_data" not in ns
    assert "zz_data.txt" not in ns


def test_complete_import_includes_stdlib(tmp_path):
    make(tmp_path, {"main.py": "import jso\n"})
    d = by_name(complete(tmp_path, "main.py"))
    assert "json" in d
    assert d["json"]["complete"] == "n"


def test_complete_import_empty_prefix(tmp_path):
    make(tmp_path, {"zz_local.py": "", "main.py": "import \n"})
    comps = complete(tmp_path, "main.py", 1, 7)
    ns = names(comps)
    assert "zz_local" in ns
    assert "os" in ns
    # Import context: no keywords or local variable names.
    assert "def" not in ns
    assert "print" not in ns


def test_complete_import_project_flag(tmp_path):
    make(tmp_path, {
        "zz_rootmod.py": "",
        "app/main.py": "import zz_\n",
    })
    assert "zz_rootmod" in names(complete(tmp_path, "app/main.py", project=tmp_path))
    assert "zz_rootmod" not in names(complete(tmp_path, "app/main.py"))


def test_complete_from_import_names(tmp_path):
    make(tmp_path, {
        "models.py": MODELS,
        "main.py": "from models import \n",
    })
    comps = complete(tmp_path, "main.py", 1, 19)
    d = by_name(comps)
    assert {"User", "make_user"} <= set(d)
    assert "_hidden" not in d
    assert d["User"]["type"] == "class"
    assert d["make_user"]["type"] == "function"
    assert "def" not in d
    _check_groups(names(comps))


def test_complete_from_import_prefix(tmp_path):
    make(tmp_path, {
        "models.py": MODELS,
        "main.py": "from models import ma\n",
    })
    comps = complete(tmp_path, "main.py")
    assert names(comps) == ["make_user"]
    assert comps[0]["complete"] == "ke_user"


def test_complete_from_import_respects_all(tmp_path):
    make(tmp_path, {
        "mod.py": "__all__ = ['b_one', 'a_two']\n"
                  "def a_two():\n    pass\n"
                  "def b_one():\n    pass\n"
                  "def c_three():\n    pass\n",
        "main.py": "from mod import \n",
    })
    comps = complete(tmp_path, "main.py", 1, 16)
    ns = names(comps)
    assert "a_two" in ns and "b_one" in ns
    assert "c_three" not in ns
    assert ns.index("a_two") < ns.index("b_one")


def test_complete_from_submodule_import(tmp_path):
    make(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/sub/__init__.py": "",
        "pkg/sub/tools.py": "def hammer():\n    pass\n\nclass Saw:\n    pass\n",
        "main.py": "from pkg.sub.tools import \n",
    })
    comps = complete(tmp_path, "main.py", 1, 26)
    d = by_name(comps)
    assert {"hammer", "Saw"} <= set(d)
    assert d["Saw"]["type"] == "class"


def test_complete_from_package_import_lists_submodules(tmp_path):
    make(tmp_path, {
        "pkg/__init__.py": "VERSION = 1\n",
        "pkg/alpha_mod.py": "",
        "pkg/beta_pkg/__init__.py": "",
        "main.py": "from pkg import \n",
    })
    d = by_name(complete(tmp_path, "main.py", 1, 16))
    assert {"VERSION", "alpha_mod", "beta_pkg"} <= set(d)
    assert d["alpha_mod"]["type"] == "module"


def test_complete_import_dotted_submodule(tmp_path):
    make(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/alpha_mod.py": "",
        "pkg/also_mod.py": "",
        "pkg/beta.py": "",
        "main.py": "import pkg.al\n",
    })
    comps = complete(tmp_path, "main.py")
    assert sorted(names(comps)) == ["alpha_mod", "also_mod"]
    assert by_name(comps)["alpha_mod"]["complete"] == "pha_mod"


def test_complete_from_stdlib_module(tmp_path):
    make(tmp_path, {"main.py": "from json import dum\n"})
    d = by_name(complete(tmp_path, "main.py"))
    assert {"dump", "dumps"} <= set(d)


def test_complete_from_nonexistent_module_empty(tmp_path):
    make(tmp_path, {"main.py": "from nosuchmod_zz import \n"})
    assert complete(tmp_path, "main.py", 1, 25) == []


def test_complete_relative_from_import(tmp_path):
    make(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/models.py": MODELS,
        "pkg/service.py": "from .models import mak\n",
    })
    comps = complete(tmp_path, "pkg/service.py", project=tmp_path)
    assert names(comps) == ["make_user"]


# ---------------------------------------------------------------------------
# Cross-file attribute completion
# ---------------------------------------------------------------------------


def test_complete_module_attribute(tmp_path):
    make(tmp_path, {
        "models.py": MODELS,
        "main.py": "import models\nmodels.\n",
    })
    comps = complete(tmp_path, "main.py", 2, 7)
    d = by_name(comps)
    assert {"User", "make_user"} <= set(d)
    assert d["User"]["type"] == "class"
    assert d["make_user"]["type"] == "function"
    _check_groups(names(comps))


def test_complete_module_attribute_prefix(tmp_path):
    make(tmp_path, {
        "models.py": MODELS,
        "main.py": "import models\nmodels.ma\n",
    })
    comps = complete(tmp_path, "main.py")
    assert names(comps) == ["make_user"]
    assert comps[0]["complete"] == "ke_user"


def test_complete_imported_class_instance_attributes(tmp_path):
    make(tmp_path, {
        "models.py": MODELS,
        "main.py": "from models import User\nu = User('a')\nu.\n",
    })
    d = by_name(complete(tmp_path, "main.py", 3, 2))
    assert {"greet", "name"} <= set(d)
    assert d["greet"]["type"] == "function"


def test_complete_imported_function_return_attributes(tmp_path):
    make(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/models.py": MODELS,
        "app/main.py": "from pkg.models import make_user\nmake_user('a').gr\n",
    })
    comps = complete(tmp_path, "app/main.py", project=tmp_path)
    assert names(comps) == ["greet"]


def test_complete_unresolvable_module_attributes_empty(tmp_path):
    make(tmp_path, {"main.py": "import nosuchmod_zz\nnosuchmod_zz.\n"})
    assert complete(tmp_path, "main.py", 2, 13) == []
