"""QA round 5 (checkpoint 3, QA round 2).

1. Circular imports: names not yet defined at the point of the circular
   import must not be visible (spec, Error Handling). Earlier tests covered
   `from a import name`; the tool still leaks late names when the partially
   initialised module is accessed as `import a` + `a.name`, or through star
   imports.

2. `is not None` narrowing (checkpoint 2 regression): narrowing must exclude
   None but keep the non-None alternatives. The result is currently empty for
   variables bound by tuple unpacking, walrus assignments and comprehension
   targets, and None is not excluded for `self` attributes.
"""

import json

from conftest import run_sith


def infer_at(path, line, col, cwd, project=None):
    args = ["infer", str(path), str(line), str(col)]
    if project is not None:
        args += ["--project", str(project)]
    res = run_sith(args, cwd)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)["definitions"]


def names(ds):
    return sorted(d["name"] for d in ds)


def write_project(tmp_path, files):
    root = tmp_path / "proj"
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return root


# ---------------------------------------------------------------------------
# Circular imports
# ---------------------------------------------------------------------------

def test_circular_import_module_attribute_not_yet_defined(tmp_path):
    # main -> a -> b; b does `import a` (partial: `late` not yet defined)
    # and reads a.late, which is not visible at that point.
    root = write_project(tmp_path, {
        "a.py": "from b import val\nlate = 1\n",
        "b.py": "import a\nval = a.late\n",
        "main.py": "from a import val\nval\n",
    })
    assert infer_at(root / "main.py", 2, 0, tmp_path, root) == []


def test_circular_import_module_attribute_via_attribute_chain(tmp_path):
    # main: import a -> a: import b -> b: import a (partial), val = a.late
    root = write_project(tmp_path, {
        "a.py": "import b\nlate = 1\n",
        "b.py": "import a\nval = a.late\n",
        "main.py": "import a\na.b.val\n",
    })
    assert infer_at(root / "main.py", 2, 4, tmp_path, root) == []


def test_circular_import_module_attribute_from_imported_module(tmp_path):
    root = write_project(tmp_path, {
        "a.py": "import b\nlate = 1\n",
        "b.py": "import a\nval = a.late\n",
        "main.py": "from a import late\nimport b\nb.val\n",
    })
    assert infer_at(root / "main.py", 3, 2, tmp_path, root) == []


def test_circular_star_import_hides_name_not_yet_defined(tmp_path):
    # a: from b import * -> b: from a import * (a has no names yet), so
    # `late` is not visible in b and b.val has no type.
    root = write_project(tmp_path, {
        "a.py": "from b import *\nlate = 1\n",
        "b.py": "from a import *\nval = late\n",
        "main.py": "from a import val\nval\n",
    })
    assert infer_at(root / "main.py", 2, 0, tmp_path, root) == []


def test_circular_module_attribute_defined_before_cycle_stays_visible(tmp_path):
    # Sanity: a name defined before the circular point is visible.
    root = write_project(tmp_path, {
        "a.py": "late = 1\nfrom b import val\n",
        "b.py": "import a\nval = a.late\n",
        "main.py": "from a import val\nval\n",
    })
    assert names(infer_at(root / "main.py", 2, 0, tmp_path, root)) == ["int"]


# ---------------------------------------------------------------------------
# `is not None` narrowing
# ---------------------------------------------------------------------------

def infer_src(tmp_path, src, line, col):
    path = tmp_path / "main.py"
    path.write_text(src, encoding="utf-8")
    return infer_at(path, line, col, tmp_path)


def test_not_none_narrowing_tuple_unpacking(tmp_path):
    src = (
        "a, b = 1, None\n"         # 1
        "if a is not None:\n"      # 2
        "    a\n"                  # 3
    )
    assert names(infer_src(tmp_path, src, 3, 4)) == ["int"]


def test_not_none_narrowing_walrus(tmp_path):
    src = (
        "def f(a):\n"                          # 1
        "    if a:\n"                          # 2
        "        return 1\n"                   # 3
        "    return None\n"                    # 4
        "if (y := f(1)) is not None:\n"        # 5
        "    y\n"                              # 6
    )
    assert names(infer_src(tmp_path, src, 6, 4)) == ["int"]


def test_not_none_narrowing_comprehension_filter(tmp_path):
    src = "ys = [y for y in [1, None] if y is not None]\n"
    assert names(infer_src(tmp_path, src, 1, 6)) == ["int"]


def test_not_none_narrowing_self_attribute(tmp_path):
    src = (
        "class A:\n"                               # 1
        "    def __init__(self):\n"                # 2
        "        self.v = None\n"                  # 3
        "    def set(self):\n"                     # 4
        "        self.v = 1\n"                     # 5
        "    def m(self):\n"                       # 6
        "        if self.v is not None:\n"         # 7
        "            self.v\n"                     # 8
    )
    assert names(infer_src(tmp_path, src, 8, 17)) == ["int"]
