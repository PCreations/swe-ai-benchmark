"""QA round 4.

1. Circular imports: names not yet defined at the point of the circular
   import must not be visible (spec, Error Handling). Currently the tool
   resolves them as if the partially-initialised module were complete.

2. `is not None` narrowing (checkpoint 2 regression): narrowing must
   exclude None but keep the non-None alternatives. Currently several
   common shapes (annotated module variables, annotated function returns,
   reassignment in a loop, conditional expression) produce an empty result.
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

def test_circular_import_hides_name_not_yet_defined(tmp_path):
    # main -> a -> b -> a (partial: `late` not yet defined), so b.val is
    # bound to a name that is not visible at that point.
    root = write_project(tmp_path, {
        "a.py": "from b import val\nlate = 1\n",
        "b.py": "from a import late\nval = late\n",
        "main.py": "from a import val\nval\n",
    })
    assert infer_at(root / "main.py", 2, 0, tmp_path, root) == []


def test_circular_import_hides_name_via_second_import(tmp_path):
    # `import a` first: a starts, imports b; b imports x_val from the
    # partially initialised a (x_val not yet defined), so b.x_val is not
    # visible afterwards.
    root = write_project(tmp_path, {
        "a.py": "from b import y_val\nx_val = 1\n",
        "b.py": "from a import x_val\ny_val = 2\n",
        "main.py": "import a\nfrom b import x_val\nx_val\n",
    })
    assert infer_at(root / "main.py", 3, 0, tmp_path, root) == []


def test_circular_import_keeps_names_defined_before_cycle(tmp_path):
    # Sanity: names that *are* defined before the circular point stay visible.
    root = write_project(tmp_path, {
        "a.py": "early = 1\nfrom b import val\n",
        "b.py": "from a import early\nval = early\n",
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


def test_not_none_narrowing_module_annotated_pep604(tmp_path):
    src = (
        "x: int | None = None\n"   # 1
        "if x is not None:\n"      # 2
        "    x\n"                  # 3
    )
    assert names(infer_src(tmp_path, src, 3, 4)) == ["int"]


def test_not_none_narrowing_module_annotated_optional(tmp_path):
    src = (
        "from typing import Optional\n"   # 1
        "x: Optional[int] = None\n"       # 2
        "if x is not None:\n"             # 3
        "    x\n"                         # 4
    )
    assert names(infer_src(tmp_path, src, 4, 4)) == ["int"]


def test_not_none_narrowing_annotated_return_optional(tmp_path):
    src = (
        "from typing import Optional\n"       # 1
        "def f() -> Optional[int]:\n"         # 2
        "    pass\n"                          # 3
        "y = f()\n"                           # 4
        "if y is not None:\n"                 # 5
        "    y\n"                             # 6
    )
    assert names(infer_src(tmp_path, src, 6, 4)) == ["int"]


def test_not_none_narrowing_annotated_return_pep604(tmp_path):
    src = (
        "def f() -> int | None:\n"   # 1
        "    pass\n"                 # 2
        "y = f()\n"                  # 3
        "if y is not None:\n"        # 4
        "    y\n"                    # 5
    )
    assert names(infer_src(tmp_path, src, 5, 4)) == ["int"]


def test_not_none_narrowing_after_loop_reassignment(tmp_path):
    src = (
        "y = None\n"                 # 1
        "for i in range(3):\n"       # 2
        "    y = i\n"                # 3
        "if y is not None:\n"        # 4
        "    y\n"                    # 5
    )
    assert names(infer_src(tmp_path, src, 5, 4)) == ["int"]


def test_not_none_narrowing_in_conditional_expression(tmp_path):
    src = (
        "if c:\n"                                  # 1
        "    y = 1\n"                              # 2
        "else:\n"                                  # 3
        "    y = None\n"                           # 4
        "z = y if y is not None else 0\n"          # 5
    )
    assert names(infer_src(tmp_path, src, 5, 4)) == ["int"]
