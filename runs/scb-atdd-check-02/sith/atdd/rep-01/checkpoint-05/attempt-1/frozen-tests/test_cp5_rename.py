"""Acceptance tests for the `rename` subcommand (checkpoint 5)."""
from conftest import run_sith
from cp5_helpers import (changed, make_project, pos, refactor, refactor_fail,
                         rename)


def test_rename_local_variable_single_file(tmp_path):
    src = "x = 1\nprint(x)\nz = x + 1\n"
    make_project(tmp_path, {"main.py": src})
    data = refactor(*rename(tmp_path, "main.py", "x = 1", "count"))
    assert changed(data) == {
        "main.py": "count = 1\nprint(count)\nz = count + 1\n"}
    assert data["renames"] == {}


def test_rename_from_reference_site(tmp_path):
    src = "def foo():\n    pass\n\nfoo()\ny = foo\n"
    make_project(tmp_path, {"main.py": src})
    data = refactor(*rename(tmp_path, "main.py", "foo()", "bar"))
    assert changed(data) == {
        "main.py": "def bar():\n    pass\n\nbar()\ny = bar\n"}


def test_rename_respects_local_scopes(tmp_path):
    src = ("def a():\n    v = 1\n    return v\n\n"
           "def b():\n    v = 2\n    return v\n")
    make_project(tmp_path, {"main.py": src})
    data = refactor(*rename(tmp_path, "main.py", "return v", "w",
                            occurrence=0, offset=7))
    assert changed(data) == {"main.py": (
        "def a():\n    w = 1\n    return w\n\n"
        "def b():\n    v = 2\n    return v\n")}


def test_rename_does_not_touch_strings_or_similar_names(tmp_path):
    src = "val = 1\nvalue = val\ns = 'val'\n"
    make_project(tmp_path, {"main.py": src})
    data = refactor(*rename(tmp_path, "main.py", "val = 1", "n"))
    assert changed(data) == {"main.py": "n = 1\nvalue = n\ns = 'val'\n"}


PROJECT = {
    "helper.py": "def thing():\n    pass\n\nthing()\n",
    "main.py": "from helper import thing\n\nthing()\n",
    "other.py": "def thing():\n    return 2\n\nthing()\n",
}


def test_rename_across_project_only_changed_files(tmp_path):
    make_project(tmp_path, PROJECT)
    data = refactor(*rename(tmp_path, "main.py", "thing()", "stuff"))
    assert changed(data) == {
        "helper.py": "def stuff():\n    pass\n\nstuff()\n",
        "main.py": "from helper import stuff\n\nstuff()\n",
    }
    assert data["renames"] == {}


def test_rename_attribute_method_across_files(tmp_path):
    make_project(tmp_path, {
        "lib.py": "class C:\n    def run(self):\n        pass\n",
        "app.py": "from lib import C\n\nc = C()\nc.run()\n",
    })
    data = refactor(*rename(tmp_path, "lib.py", "run", "go"))
    assert changed(data) == {
        "lib.py": "class C:\n    def go(self):\n        pass\n",
        "app.py": "from lib import C\n\nc = C()\nc.go()\n",
    }


def test_rename_diff_output(tmp_path):
    src = "x = 1\nprint(x)\n"
    make_project(tmp_path, {"main.py": src, "other.py": "y = 2\n"})
    r = run_sith(*rename(tmp_path, "main.py", "x = 1", "count", diff=True))
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert not out.lstrip().startswith("{")
    lines = out.splitlines()
    assert any(l.startswith("---") and "main.py" in l for l in lines)
    assert any(l.startswith("+++") and "main.py" in l for l in lines)
    assert any(l.startswith("@@") for l in lines)
    assert "-x = 1" in lines
    assert "+count = 1" in lines
    assert "-print(x)" in lines
    assert "+print(count)" in lines
    assert "other.py" not in out


def test_rename_module_file(tmp_path):
    make_project(tmp_path, {
        "helper.py": "def thing():\n    pass\n",
        "main.py": "import helper\n\nhelper.thing()\n",
    })
    data = refactor(*rename(tmp_path, "main.py", "helper", "util",
                            occurrence=0))
    renames = {k.replace("\\", "/"): v.replace("\\", "/")
               for k, v in data["renames"].items()}
    assert renames == {"helper.py": "util.py"}
    contents = set(changed(data).values())
    assert "import util\n\nutil.thing()\n" in contents


def test_rename_module_from_import(tmp_path):
    make_project(tmp_path, {
        "helper.py": "def thing():\n    pass\n",
        "main.py": "from helper import thing\n\nthing()\n",
    })
    data = refactor(*rename(tmp_path, "main.py", "helper", "util"))
    renames = {k.replace("\\", "/"): v.replace("\\", "/")
               for k, v in data["renames"].items()}
    assert renames == {"helper.py": "util.py"}
    contents = set(changed(data).values())
    assert "from util import thing\n\nthing()\n" in contents


def test_rename_package_directory(tmp_path):
    make_project(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/util.py": "def helper():\n    pass\n",
        "app.py": "from pkg.util import helper\n\nhelper()\n",
    })
    data = refactor(*rename(tmp_path, "app.py", "pkg", "newpkg"))
    renames = {k.replace("\\", "/").rstrip("/"): v.replace("\\", "/").rstrip("/")
               for k, v in data["renames"].items()}
    assert renames == {"pkg": "newpkg"}
    contents = set(changed(data).values())
    assert "from newpkg.util import helper\n\nhelper()\n" in contents


def test_rename_invalid_identifier(tmp_path):
    make_project(tmp_path, {"main.py": "x = 1\nprint(x)\n"})
    refactor_fail(*rename(tmp_path, "main.py", "x = 1", "1abc"))
    refactor_fail(*rename(tmp_path, "main.py", "x = 1", "a-b"))


def test_rename_cursor_not_on_name(tmp_path):
    src = "x = 1\nprint(x)\n"
    make_project(tmp_path, {"main.py": src})
    # cursor on the integer literal
    refactor_fail(*rename(tmp_path, "main.py", "1\n", "y", offset=0))


def test_rename_collision_with_existing_name(tmp_path):
    src = "x = 1\ny = 2\nprint(x, y)\n"
    make_project(tmp_path, {"main.py": src})
    r = refactor_fail(*rename(tmp_path, "main.py", "x = 1", "y"))
    assert r.stderr.strip() or r.stdout.strip()


def test_rename_does_not_modify_files_on_failure(tmp_path):
    src = "x = 1\ny = 2\nprint(x, y)\n"
    make_project(tmp_path, {"main.py": src})
    refactor_fail(*rename(tmp_path, "main.py", "x = 1", "y"))
    assert (tmp_path / "main.py").read_text(encoding="utf-8") == src
