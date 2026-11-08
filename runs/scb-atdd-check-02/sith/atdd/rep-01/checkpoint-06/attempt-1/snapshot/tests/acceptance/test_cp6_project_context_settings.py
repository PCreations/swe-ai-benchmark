"""Acceptance tests for project config, `context` and --setting (cp 6)."""
import json
import sys

from cp6_helpers import (at, at_end, by_name, make_project, ok_json, pos,
                         run_in, run_sith)

DEFAULTS = {"environment_path": "", "sys_path": [], "added_sys_path": [],
            "smart_sys_path": True}


def load_cfg(d):
    return json.loads((d / ".sith" / "project.json").read_text("utf-8"))


# ------------------------------------------------------------ project init

def test_project_init_defaults(tmp_path):
    r = run_sith("project", "init", tmp_path)
    assert r.returncode == 0, r.stderr
    cfg = load_cfg(tmp_path)
    for k, v in DEFAULTS.items():
        assert cfg[k] == v, k


def test_project_init_cwd_default(tmp_path):
    r = run_in(tmp_path, "project", "init")
    assert r.returncode == 0, r.stderr
    cfg = load_cfg(tmp_path)
    for k, v in DEFAULTS.items():
        assert cfg[k] == v, k


def test_project_init_with_flags(tmp_path):
    a, b, c = (str(tmp_path / n) for n in ("a", "b", "c"))
    r = run_sith("project", "init", tmp_path, "--environment", sys.executable,
                 "--sys-path", a + "," + b, "--added-sys-path", c)
    assert r.returncode == 0, r.stderr
    cfg = load_cfg(tmp_path)
    assert cfg["environment_path"] == sys.executable
    assert cfg["sys_path"] == [a, b]
    assert cfg["added_sys_path"] == [c]
    assert cfg["smart_sys_path"] is True


def test_project_init_merges_existing(tmp_path):
    a, c = str(tmp_path / "a"), str(tmp_path / "c")
    assert run_sith("project", "init", tmp_path, "--environment",
                    sys.executable, "--sys-path", a).returncode == 0
    assert run_sith("project", "init", tmp_path,
                    "--added-sys-path", c).returncode == 0
    cfg = load_cfg(tmp_path)
    assert cfg["environment_path"] == sys.executable
    assert cfg["sys_path"] == [a]
    assert cfg["added_sys_path"] == [c]


def test_project_init_preserves_manual_fields(tmp_path):
    (tmp_path / ".sith").mkdir()
    (tmp_path / ".sith" / "project.json").write_text(json.dumps(
        {"environment_path": "", "sys_path": [], "added_sys_path": [],
         "smart_sys_path": False}), encoding="utf-8")
    c = str(tmp_path / "c")
    assert run_sith("project", "init", tmp_path,
                    "--added-sys-path", c).returncode == 0
    cfg = load_cfg(tmp_path)
    assert cfg["smart_sys_path"] is False
    assert cfg["added_sys_path"] == [c]


# ------------------------------------------------------- config loading

LIB = "def lib_func():\n    return 1\n"
MAIN = "from libmod import lib_func\nlib_func\n"


def _write_cfg(root, **kw):
    cfg = dict(DEFAULTS)
    cfg.update(kw)
    (root / ".sith").mkdir(exist_ok=True)
    (root / ".sith" / "project.json").write_text(json.dumps(cfg), "utf-8")


def _goto_lib(root, *extra):
    src = (root / "app" / "main.py").read_text("utf-8")
    line, col = pos(src, "lib_func", offset=1)
    return ok_json(run_sith("goto", root / "app" / "main.py", line, col,
                            "--project", root, "--follow-imports",
                            *extra))["definitions"]


def _hits(defs, suffix):
    return [d for d in defs
            if d["module_path"].replace("\\", "/").endswith(suffix)]


def _lib_project(tmp_path):
    return make_project(tmp_path, {"libs/libmod.py": LIB,
                                   "app/main.py": MAIN,
                                   "helper.py": "def helper_fn():\n    pass\n"})


def test_added_sys_path_makes_module_resolvable(tmp_path):
    root = _lib_project(tmp_path)
    assert _hits(_goto_lib(root), "libmod.py") == []
    _write_cfg(root, added_sys_path=[str(root / "libs")])
    defs = _goto_lib(root)
    assert len(defs) == 1
    assert defs[0]["name"] == "lib_func"
    assert defs[0]["module_path"].replace("\\", "/").endswith(
        "libs/libmod.py")
    assert defs[0]["line"] == 1


def test_explicit_sys_path_makes_module_resolvable(tmp_path):
    root = _lib_project(tmp_path)
    _write_cfg(root, sys_path=[str(root / "libs")])
    defs = _hits(_goto_lib(root), "libs/libmod.py")
    assert len(defs) == 1
    assert defs[0]["name"] == "lib_func"
    assert defs[0]["line"] == 1


def test_smart_sys_path_false_only_explicit_paths(tmp_path):
    root = _lib_project(tmp_path)
    (root / "app" / "main.py").write_text(
        "from libmod import lib_func\nfrom helper import helper_fn\n"
        "lib_func\nhelper_fn\n", encoding="utf-8")
    src = (root / "app" / "main.py").read_text("utf-8")

    def go(needle):
        line, col = pos(src, needle, offset=1)
        return ok_json(run_sith("goto", root / "app" / "main.py", line, col,
                                "--project", root, "--follow-imports"))[
            "definitions"]

    # Default: project root is auto-added, libs is not.
    assert len(_hits(go("helper_fn"), "helper.py")) == 1
    assert _hits(go("lib_func"), "libmod.py") == []
    _write_cfg(root, smart_sys_path=False,
               added_sys_path=[str(root / "libs")])
    assert len(_hits(go("lib_func"), "libmod.py")) == 1
    assert _hits(go("helper_fn"), "helper.py") == []


def test_setting_overrides_project_config(tmp_path):
    root = _lib_project(tmp_path)
    (root / "app" / "main.py").write_text(
        "from helper import helper_fn\nhelper_fn\n", encoding="utf-8")
    src = (root / "app" / "main.py").read_text("utf-8")
    line, col = pos(src, "helper_fn", offset=1)
    args = ("goto", root / "app" / "main.py", line, col, "--project", root,
            "--follow-imports")
    _write_cfg(root, smart_sys_path=False)
    assert _hits(ok_json(run_sith(*args))["definitions"], "helper.py") == []
    defs = ok_json(run_sith(*args, "--setting", "smart_sys_path=true"))[
        "definitions"]
    assert len(_hits(defs, "helper.py")) == 1
    _write_cfg(root, smart_sys_path=True)
    assert len(_hits(ok_json(run_sith(*args))["definitions"],
                     "helper.py")) == 1
    defs = ok_json(run_sith(*args, "--setting", "smart_sys_path=false"))[
        "definitions"]
    assert _hits(defs, "helper.py") == []


# ------------------------------------------------------------ context

CTX_SRC = '''\
import os

class Outer:
    attr = 1

    class Inner:
        def method(self):
            value = 1
            return value

    async def amethod(self):
        pass

def top():
    def nested():
        x = 2
        return x
    return nested

y = 3
'''


def context(tmp_path, needle, offset=0):
    p, line, col = at(tmp_path, CTX_SRC, needle, offset=offset)
    data = ok_json(run_sith("context", p, line, col))
    assert list(data) == ["context"]
    for e in data["context"]:
        assert set(e) == {"name", "type", "line", "column"}
    return data["context"]


def test_context_module_level(tmp_path):
    assert context(tmp_path, "y = 3") == []
    assert context(tmp_path, "import os", offset=3) == []


def test_context_nested_class_method(tmp_path):
    ctx = context(tmp_path, "value = 1", offset=2)
    assert ctx == [
        {"name": "Outer", "type": "class", "line": 3, "column": 0},
        {"name": "Inner", "type": "class", "line": 6, "column": 4},
        {"name": "method", "type": "function", "line": 7, "column": 8},
    ]


def test_context_class_body(tmp_path):
    ctx = context(tmp_path, "attr = 1", offset=1)
    assert ctx == [{"name": "Outer", "type": "class", "line": 3,
                    "column": 0}]


def test_context_async_method(tmp_path):
    ctx = context(tmp_path, "pass", offset=1)
    assert [(e["name"], e["type"]) for e in ctx] == [
        ("Outer", "class"), ("amethod", "function")]
    assert ctx[1]["line"] == 11
    assert ctx[1]["column"] == 4


def test_context_nested_function(tmp_path):
    ctx = context(tmp_path, "x = 2", offset=1)
    assert ctx == [
        {"name": "top", "type": "function", "line": 14, "column": 0},
        {"name": "nested", "type": "function", "line": 15, "column": 4},
    ]


def test_context_with_project(tmp_path):
    p, line, col = at(tmp_path, CTX_SRC, "return nested", offset=2)
    data = ok_json(run_sith("context", p, line, col, "--project", tmp_path))
    assert [e["name"] for e in data["context"]] == ["top"]


# ------------------------------------------------------------ settings

def test_setting_add_bracket(tmp_path):
    src = "def zz_func():\n    pass\nclass ZzClass:\n    pass\nzz_val = 1\nzz"
    p, line, col = at_end(tmp_path, src)
    c = by_name(ok_json(run_sith("complete", p, line, col, "--setting",
                                 "add_bracket=true"))["completions"])
    assert c["zz_func"]["complete"] == "_func("
    assert c["ZzClass"]["complete"] == "Class("
    assert c["zz_val"]["complete"] == "_val"


def test_add_bracket_default_off(tmp_path):
    src = "def zz_func():\n    pass\nzz"
    p, line, col = at_end(tmp_path, src)
    c = by_name(ok_json(run_sith("complete", p, line, col))["completions"])
    assert c["zz_func"]["complete"] == "_func"


def test_setting_case_insensitive(tmp_path):
    src = "FooBar = 1\nfoo_x = 2\nfoo"
    p, line, col = at_end(tmp_path, src)
    default = [c["name"] for c in ok_json(
        run_sith("complete", p, line, col))["completions"]]
    assert "FooBar" in default and "foo_x" in default
    sens = [c["name"] for c in ok_json(run_sith(
        "complete", p, line, col, "--setting",
        "case_insensitive=FALSE"))["completions"]]
    assert "foo_x" in sens
    assert "FooBar" not in sens


def test_multiple_settings(tmp_path):
    src = "def zz_func():\n    pass\nZZ_CONST = 1\nzz"
    p, line, col = at_end(tmp_path, src)
    c = by_name(ok_json(run_sith(
        "complete", p, line, col, "--setting", "add_bracket=True",
        "--setting", "case_insensitive=false"))["completions"])
    assert c["zz_func"]["complete"] == "_func("
    assert "ZZ_CONST" not in c


def test_setting_accepted_on_other_commands(tmp_path):
    p, line, col = at(tmp_path, "x = 1\nx\n", "x", occurrence=-1)
    for cmd in ("infer", "goto"):
        r = run_sith(cmd, p, line, col, "--setting", "dynamic_params=false")
        assert r.returncode == 0, r.stderr


def test_invalid_setting_name(tmp_path):
    p, line, col = at_end(tmp_path, "x = 1\nx")
    r = run_sith("complete", p, line, col, "--setting", "no_such=true")
    assert r.returncode == 1


def test_invalid_setting_value(tmp_path):
    p, line, col = at_end(tmp_path, "x = 1\nx")
    for bad in ("add_bracket=maybe", "case_insensitive", "add_bracket="):
        r = run_sith("complete", p, line, col, "--setting", bad)
        assert r.returncode == 1, bad
