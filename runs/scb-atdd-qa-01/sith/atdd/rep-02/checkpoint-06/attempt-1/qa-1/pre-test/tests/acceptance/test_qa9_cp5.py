"""QA round 9 (checkpoint 5, QA round 1)."""

import json

from conftest import run_sith


def write_project(tmp_path, files):
    root = tmp_path / "proj"
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return root


def run_ok(tmp_path, root, *args):
    res = run_sith([*args, "--project", str(root)], tmp_path)
    assert res.returncode == 0, res.stderr
    return res


# --- extract-variable: --until pointing at the last character ----------------
# QA: a basic extract-variable scenario was rejected with "selection is not a
# complete expression". The selection end given as the position of the last
# selected character (inclusive) must be accepted as well.

EV_SRC = ("def f(a, b, c):\n"
          "    result = a + b * c\n"   # `b * c` spans cols 17..21
          "    return result\n")


def test_extract_variable_until_last_char_inclusive(tmp_path):
    root = write_project(tmp_path, {"main.py": EV_SRC})
    res = run_ok(tmp_path, root, "extract-variable", str(root / "main.py"),
                 "2", "17", "--until", "2:21", "--name", "prod")
    out = json.loads(res.stdout)
    assert out["changed_files"] == {
        "main.py": ("def f(a, b, c):\n"
                    "    prod = b * c\n"
                    "    result = a + prod\n"
                    "    return result\n")
    }


def test_extract_variable_until_inclusive_diff(tmp_path):
    root = write_project(tmp_path, {"main.py": "x = compute(1, 2) + 3\nprint(x)\n"})
    res = run_ok(tmp_path, root, "extract-variable", str(root / "main.py"),
                 "1", "4", "--until", "1:16", "--name", "v", "--diff")
    out = res.stdout
    assert "---" in out and "+++" in out and "@@" in out
    assert "+v = compute(1, 2)" in out
    assert "+x = v + 3" in out
    assert "-x = compute(1, 2) + 3" in out


# --- rename: alias-backed references ------------------------------------------

UTIL = "def helper():\n    return 1\n\ndef other():\n    return 2\n"
MAIN_ALIAS = "from util import helper as h, other as o\nh()\no()\n"


def test_rename_definition_updates_aliased_import(tmp_path):
    root = write_project(tmp_path, {"util.py": UTIL, "main.py": MAIN_ALIAS})
    res = run_ok(tmp_path, root, "rename", str(root / "util.py"), "1", "4",
                 "--new-name", "assist")
    changed = json.loads(res.stdout)["changed_files"]
    assert changed["util.py"].startswith("def assist():\n")
    assert changed["main.py"] == "from util import assist as h, other as o\nh()\no()\n"


def test_rename_from_aliased_import_name_updates_definition(tmp_path):
    root = write_project(tmp_path, {"util.py": UTIL, "main.py": MAIN_ALIAS})
    # cursor on `helper` inside the import statement
    res = run_ok(tmp_path, root, "rename", str(root / "main.py"), "1", "18",
                 "--new-name", "assist")
    changed = json.loads(res.stdout)["changed_files"]
    assert changed["main.py"] == "from util import assist as h, other as o\nh()\no()\n"
    assert changed["util.py"] == "def assist():\n    return 1\n\ndef other():\n    return 2\n"


# --- infer: `is not None` narrowing of an Optional stdlib return -------------

def test_infer_is_not_none_narrowing_optional_stdlib_return(tmp_path):
    src = "import os\nx = os.getenv('HOME')\nif x is not None:\n    x\n"
    root = write_project(tmp_path, {"main.py": src})
    res = run_ok(tmp_path, root, "infer", str(root / "main.py"), "4", "4")
    names = [d["name"] for d in json.loads(res.stdout)["definitions"]]
    assert names == ["str"]
