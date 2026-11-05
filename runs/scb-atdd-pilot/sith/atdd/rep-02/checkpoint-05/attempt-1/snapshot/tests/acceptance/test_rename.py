"""Checkpoint 5: `rename` subcommand."""
import json

import pytest

from cp5_helpers import apply_diff, rf, split_diff  # noqa: F401


def test_rename_variable_in_single_file(rf):
    src = "x = 1\nprint(<|>x)\ny = x + 1\n"
    data = rf.ok(rf.rename("main.py", src, "count"))
    assert data["changed_files"] == {"main.py": "count = 1\nprint(count)\ny = count + 1\n"}
    assert data.get("renames", {}) == {}


def test_rename_output_has_renames_key(rf):
    data = rf.ok(rf.rename("main.py", "<|>x = 1\nprint(x)\n", "z"))
    assert data["renames"] == {}
    assert data["changed_files"] == {"main.py": "z = 1\nprint(z)\n"}


def test_rename_does_not_modify_files_on_disk(rf):
    src = "x = 1\nprint(<|>x)\n"
    rf.ok(rf.rename("main.py", src, "count"))
    assert rf.read("main.py") == "x = 1\nprint(x)\n"


def test_rename_local_does_not_touch_shadowed_global(rf):
    src = (
        "x = 1\n"
        "def f():\n"
        "    x = 2\n"
        "    return <|>x\n"
        "print(x)\n"
    )
    data = rf.ok(rf.rename("main.py", src, "local"))
    assert data["changed_files"] == {
        "main.py": "x = 1\ndef f():\n    local = 2\n    return local\nprint(x)\n"
    }


def test_rename_function_across_files(rf):
    rf.write("lib.py", "def helper():\n    return 1\n")
    rf.write("other.py", "def unrelated():\n    return 2\n")
    src = "from lib import helper\nprint(<|>helper())\n"
    data = rf.ok(rf.rename("main.py", src, "assist"))
    assert data["changed_files"] == {
        "lib.py": "def assist():\n    return 1\n",
        "main.py": "from lib import assist\nprint(assist())\n",
    }
    assert data["renames"] == {}


def test_rename_from_definition_site_updates_importers(rf):
    rf.write("main.py", "import lib\nprint(lib.VALUE)\n")
    data = rf.ok(rf.rename("lib.py", "<|>VALUE = 3\n", "AMOUNT"))
    assert data["changed_files"] == {
        "lib.py": "AMOUNT = 3\n",
        "main.py": "import lib\nprint(lib.AMOUNT)\n",
    }


def test_rename_method_and_attribute_uses(rf):
    src = (
        "class K:\n"
        "    def <|>run(self):\n"
        "        return 1\n"
        "k = K()\n"
        "k.run()\n"
    )
    data = rf.ok(rf.rename("main.py", src, "go"))
    assert data["changed_files"] == {
        "main.py": "class K:\n    def go(self):\n        return 1\nk = K()\nk.go()\n"
    }


def test_rename_module_file(rf):
    rf.write("utils.py", "def h():\n    return 1\n")
    src = "import <|>utils\nprint(utils.h())\n"
    data = rf.ok(rf.rename("main.py", src, "helpers"))
    assert data["renames"] == {"utils.py": "helpers.py"}
    assert data["changed_files"]["main.py"] == "import helpers\nprint(helpers.h())\n"


def test_rename_module_from_import(rf):
    rf.write("utils.py", "def h():\n    return 1\n")
    rf.write("second.py", "import utils\nutils.h()\n")
    src = "from <|>utils import h\nprint(h())\n"
    data = rf.ok(rf.rename("main.py", src, "tools"))
    assert data["renames"] == {"utils.py": "tools.py"}
    assert data["changed_files"]["main.py"] == "from tools import h\nprint(h())\n"
    assert data["changed_files"]["second.py"] == "import tools\ntools.h()\n"


def test_rename_package_directory(rf):
    rf.write("pkg/__init__.py", "")
    rf.write("pkg/mod.py", "def f():\n    return 1\n")
    src = "from <|>pkg.mod import f\nprint(f())\n"
    data = rf.ok(rf.rename("main.py", src, "lib"))
    assert data["renames"] == {"pkg": "lib"}
    assert data["changed_files"]["main.py"] == "from lib.mod import f\nprint(f())\n"


def test_rename_diff_output(rf):
    src = "x = 1\nprint(<|>x)\n"
    res = rf.rename("main.py", src, "y2", "--diff")
    assert res.returncode == 0, res.stderr
    with pytest.raises(ValueError):
        json.loads(res.stdout)
    out = res.stdout
    assert "--- " in out and "+++ " in out and "@@" in out
    assert "-x = 1" in out and "+y2 = 1" in out
    assert "-print(x)" in out and "+print(y2)" in out
    files = split_diff(out)
    assert len(files) == 1
    (header, body), = files.items()
    assert "main.py" in header
    assert apply_diff("x = 1\nprint(x)\n", body) == "y2 = 1\nprint(y2)\n"


def test_rename_diff_multiple_files_matches_json(rf):
    rf.write("lib.py", "def helper():\n    return 1\n")
    rf.write("unrelated.py", "z = 0\n")
    src = "from lib import helper\nprint(<|>helper())\n"
    data = rf.ok(rf.rename("main.py", src, "assist"))
    res = rf.rename("main.py", src, "assist", "--diff")
    assert res.returncode == 0, res.stderr
    files = split_diff(res.stdout)
    assert len(files) == 2
    originals = {"lib.py": rf.read("lib.py"), "main.py": rf.read("main.py")}
    seen = set()
    for header, body in files.items():
        (rel,) = [r for r in originals if header.endswith(r)]
        seen.add(rel)
        assert apply_diff(originals[rel], body) == data["changed_files"][rel]
    assert seen == {"lib.py", "main.py"}
    assert "unrelated.py" not in res.stdout


@pytest.mark.parametrize("bad", ["1abc", "foo-bar", "a b", ""])
def test_rename_invalid_identifier(rf, bad):
    rf.fails(rf.rename("main.py", "x = 1\nprint(<|>x)\n", bad))
    assert rf.read("main.py") == "x = 1\nprint(x)\n"


def test_rename_cursor_not_on_name(rf):
    rf.fails(rf.rename("main.py", "x = 1\nprint(x)<|>\n", "y"))
    rf.fails(rf.rename("main.py", "x <|>= 1\nprint(x)\n", "y"))


def test_rename_collision_with_existing_name(rf):
    res = rf.fails(rf.rename("main.py", "x = 1\ny = 2\nprint(<|>x, y)\n", "y"))
    assert (res.stdout + res.stderr).strip() != ""


def test_rename_collision_in_function_scope(rf):
    src = (
        "def f(a, b):\n"
        "    return <|>a + b\n"
    )
    rf.fails(rf.rename("main.py", src, "b"))
