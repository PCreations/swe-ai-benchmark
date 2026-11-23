"""QA round 2 for checkpoint 4.

1. ``goto uses stub when definition only in stub`` -- when a module exists
   only as a ``.pyi`` stub (no runtime ``.py`` at all), the definition only
   exists in the stub, so ``goto`` must navigate there. Currently the module
   is not resolved and ``goto`` returns ``[]``.

2. ``infer is not none narrowing excludes none: assert []`` -- the value
   comes from a builtin call whose result is ``Optional[T]``
   (``next(it, None)``, ``os.environ.get``). Narrowing with ``is not None``
   must keep ``T``; currently the result is empty.

3. ``circular import hides name not yet defined`` could not be reproduced:
   every additional cycle variant tried (entry from third modules, aliases,
   attribute access, class bodies, functions called at import time, packages,
   different cwd / --project / --follow-imports) already returns the expected
   result. No new test is added for it in this round.
"""
from _cp4_helpers import make, infer_defs


def _locs(defs):
    return [(d["module_path"], d["line"]) for d in defs]


# ---------------------------------------------------------------------------
# goto into modules that exist only as stubs
# ---------------------------------------------------------------------------


def test_goto_attribute_of_stub_only_module_adjacent(tmp_path):
    make(tmp_path, {
        "onlystub.pyi": "def only() -> int: ...\n",
        "main.py": "import onlystub\nonlystub.only()\n",
    })
    defs = infer_defs(tmp_path, "main.py", 2, 9, cmd="goto")
    assert any(d["module_path"] == "onlystub.pyi" for d in defs), defs
    assert _locs(defs) == [("onlystub.pyi", 1)]


def test_goto_from_import_of_stub_only_module_follow_imports(tmp_path):
    make(tmp_path, {
        "onlystub.pyi": "X: int\ndef only() -> int: ...\n",
        "main.py": "from onlystub import only\nonly()\n",
    })
    defs = infer_defs(tmp_path, "main.py", 2, 0, cmd="goto", follow=True)
    assert _locs(defs) == [("onlystub.pyi", 2)]


def test_goto_attribute_of_stub_only_module_in_stubs_dir(tmp_path):
    make(tmp_path, {
        "stubs/extlib.pyi": "def ext() -> str: ...\n",
        "main.py": "import extlib\nextlib.ext()\n",
    })
    defs = infer_defs(tmp_path, "main.py", 2, 7, project=tmp_path, cmd="goto")
    assert _locs(defs) == [("stubs/extlib.pyi", 1)]


def test_infer_return_of_stub_only_module_function(tmp_path):
    make(tmp_path, {
        "onlystub.pyi": "def only() -> int: ...\n",
        "main.py": "import onlystub\nr = onlystub.only()\nr\n",
    })
    defs = infer_defs(tmp_path, "main.py", 3, 0)
    assert [d["full_name"] for d in defs] == ["builtins.int"]


# ---------------------------------------------------------------------------
# `is not None` narrowing of Optional results of builtin calls
# ---------------------------------------------------------------------------


def test_is_not_none_next_with_none_default(tmp_path):
    make(tmp_path, {"m.py": "x = next(iter([1]), None)\n"
                            "if x is not None:\n"
                            "    x\n"})
    defs = infer_defs(tmp_path, "m.py", 3, 4)
    assert [d["full_name"] for d in defs] == ["builtins.int"]


def test_is_not_none_os_environ_get(tmp_path):
    make(tmp_path, {"m.py": "import os\n"
                            "v = os.environ.get('A')\n"
                            "if v is not None:\n"
                            "    v\n"})
    defs = infer_defs(tmp_path, "m.py", 4, 4)
    assert [d["full_name"] for d in defs] == ["builtins.str"]
