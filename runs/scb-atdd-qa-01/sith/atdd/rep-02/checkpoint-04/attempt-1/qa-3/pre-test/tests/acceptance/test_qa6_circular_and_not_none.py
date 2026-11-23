"""QA round 6 (checkpoint 3, QA round 3).

1. Circular imports: names not yet defined at the point of the circular
   import must not be visible (spec, Error Handling). The tool still leaks
   late names when the cycle goes through package submodules
   (`from . import a` / `import pkg.a` and attribute access on the partially
   initialised submodule).

2. `is not None` narrowing (checkpoint 2 regression): narrowing must exclude
   None and keep the non-None alternatives. The result is currently empty
   when the narrowed variable is a loop target over a named list/tuple or
   over an annotated `list[int | None]`, and None is not excluded when a
   module-level variable is narrowed inside a function.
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
# Circular imports through package submodules
# ---------------------------------------------------------------------------

def test_circular_relative_submodule_import_hides_late_name(tmp_path):
    # main -> pkg.a -> pkg.b -> `from . import a` (partial: `late` not yet
    # defined), so b.val = a.late has no type.
    root = write_project(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/a.py": "from . import b\nlate = 1\n",
        "pkg/b.py": "from . import a\nval = a.late\n",
        "main.py": "from pkg.a import b\nb.val\n",
    })
    assert infer_at(root / "main.py", 2, 2, tmp_path, root) == []


def test_circular_dotted_submodule_import_hides_late_name(tmp_path):
    # main -> pkg.a -> `import pkg.b` -> `import pkg.a` (partial), so
    # pkg.a.late is not visible when pkg.b.val is bound.
    root = write_project(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/a.py": "import pkg.b\nlate = 1\n",
        "pkg/b.py": "import pkg.a\nval = pkg.a.late\n",
        "main.py": "import pkg.a\npkg.b.val\n",
    })
    assert infer_at(root / "main.py", 2, 6, tmp_path, root) == []


def test_circular_relative_submodule_defined_before_cycle_stays_visible(tmp_path):
    # Sanity: defined before the circular point -> visible.
    root = write_project(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/a.py": "late = 1\nfrom . import b\n",
        "pkg/b.py": "from . import a\nval = a.late\n",
        "main.py": "from pkg.a import b\nb.val\n",
    })
    assert names(infer_at(root / "main.py", 2, 2, tmp_path, root)) == ["int"]


# ---------------------------------------------------------------------------
# `is not None` narrowing
# ---------------------------------------------------------------------------

def infer_src(tmp_path, src, line, col):
    path = tmp_path / "main.py"
    path.write_text(src, encoding="utf-8")
    return infer_at(path, line, col, tmp_path)


def test_not_none_narrowing_loop_over_named_list(tmp_path):
    src = (
        "xs = [1, None]\n"             # 1
        "for x in xs:\n"               # 2
        "    if x is not None:\n"      # 3
        "        x\n"                  # 4
    )
    assert names(infer_src(tmp_path, src, 4, 8)) == ["int"]


def test_not_none_narrowing_loop_over_named_tuple_literal(tmp_path):
    src = (
        "xs = (1, None)\n"             # 1
        "for x in xs:\n"               # 2
        "    if x is not None:\n"      # 3
        "        x\n"                  # 4
    )
    assert names(infer_src(tmp_path, src, 4, 8)) == ["int"]


def test_not_none_narrowing_loop_over_annotated_optional_list(tmp_path):
    src = (
        "lst: list[int | None] = []\n"  # 1
        "for x in lst:\n"               # 2
        "    if x is not None:\n"       # 3
        "        x\n"                   # 4
    )
    assert names(infer_src(tmp_path, src, 4, 8)) == ["int"]


def test_not_none_narrowing_global_inside_function(tmp_path):
    src = (
        "x = 1 if input() else None\n"  # 1
        "def f():\n"                    # 2
        "    if x is not None:\n"       # 3
        "        x\n"                   # 4
    )
    assert names(infer_src(tmp_path, src, 4, 8)) == ["int"]
