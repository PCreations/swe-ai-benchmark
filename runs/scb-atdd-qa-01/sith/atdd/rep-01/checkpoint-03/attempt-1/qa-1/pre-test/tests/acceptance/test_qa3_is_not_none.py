"""QA round 3: `is not None` narrowing still returns an empty result
(QA failure: ``infer is not none narrowing excludes none: assert []``).

Round 2 fixed narrowing for annotated parameters/variables, call-site
parameters and attributes read at module level. The remaining scenarios
where the narrowed result is wrongly empty are those where the non-None
possibility comes from:

* a function's declared return annotation (``-> Optional[X]``), which is the
  only static source of the non-None type when the body's ``return`` value is
  not resolvable;
* an instance attribute assigned from outside the class, read through
  ``self`` inside a method.

In each case narrowing with ``is not None`` must drop None and keep the other
possibility -- never return an empty list.
"""
import json
import os
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SITH = os.path.join(ROOT, "sith.py")


def _infer(tmp_path, source, line, col):
    path = tmp_path / "mod.py"
    path.write_text(source, encoding="utf-8")
    proc = subprocess.run([sys.executable, SITH, "infer", str(path), str(line), str(col)],
                          capture_output=True, text=True, timeout=50, cwd=str(tmp_path))
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)["definitions"]


def _full_names(defs):
    return [d["full_name"] for d in defs]


def test_optional_return_annotation_of_called_function(tmp_path):
    src = ("from typing import Optional\n"
           "\n"
           "class Item:\n"
           "    pass\n"
           "\n"
           "def find(store, key) -> Optional[Item]:\n"
           "    return store.get(key)\n"
           "\n"
           "r = find({}, 'k')\n"
           "if r is not None:\n"
           "    r\n")
    defs = _infer(tmp_path, src, 11, 4)
    assert defs, "Optional[Item] return annotation narrowed by `is not None` must give Item"
    assert _full_names(defs) == ["mod.Item"]
    assert defs[0]["type"] == "instance"


def test_optional_return_annotation_builtin(tmp_path):
    src = ("from typing import Optional\n"
           "\n"
           "def lookup(table, key) -> Optional[int]:\n"
           "    return table.get(key)\n"
           "\n"
           "v = lookup({}, 'a')\n"
           "if v is not None:\n"
           "    v\n")
    defs = _infer(tmp_path, src, 8, 4)
    assert _full_names(defs) == ["builtins.int"]


def test_pep604_string_return_annotation(tmp_path):
    src = ("class A:\n"
           "    pass\n"
           "\n"
           "def g(x) -> 'A | None':\n"
           "    return x.get()\n"
           "\n"
           "r = g(1)\n"
           "if r is not None:\n"
           "    r\n")
    defs = _infer(tmp_path, src, 9, 4)
    assert _full_names(defs) == ["mod.A"]


def test_self_attribute_assigned_outside_class_read_in_method(tmp_path):
    src = ("class A:\n"
           "    def __init__(self):\n"
           "        self.v = None\n"
           "\n"
           "    def m(self):\n"
           "        if self.v is not None:\n"
           "            self.v\n"
           "\n"
           "a = A()\n"
           "a.v = 2\n")
    defs = _infer(tmp_path, src, 7, 17)
    assert defs, "external assignment a.v = 2 must survive `is not None` narrowing"
    assert _full_names(defs) == ["builtins.int"]
