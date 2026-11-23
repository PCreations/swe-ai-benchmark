"""QA round 2: `is not None` narrowing must exclude None but keep the other
possible types; it must not produce an empty result when the non-None
alternatives come from union annotations or from instance state assigned
in several methods."""

import json

from conftest import run_sith


def infer(tmp_path, source, line, col):
    path = tmp_path / "main.py"
    path.write_text(source, encoding="utf-8")
    res = run_sith(["infer", str(path), str(line), str(col)], tmp_path)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)["definitions"]


def names(ds):
    return sorted(d["name"] for d in ds)


def test_not_none_narrowing_pep604_param_annotation(tmp_path):
    src = (
        "def f(a: int | None):\n"   # 1
        "    if a is not None:\n"   # 2
        "        a\n"               # 3
    )
    assert names(infer(tmp_path, src, 3, 8)) == ["int"]


def test_not_none_narrowing_optional_param_annotation(tmp_path):
    src = (
        "from typing import Optional\n"   # 1
        "def f(a: Optional[int]):\n"      # 2
        "    if a is not None:\n"         # 3
        "        a\n"                     # 4
    )
    assert names(infer(tmp_path, src, 4, 8)) == ["int"]


BOX = (
    "class Foo:\n"                        # 1
    "    pass\n"                          # 2
    "class Box:\n"                        # 3
    "    def __init__(self):\n"           # 4
    "        self.item = None\n"          # 5
    "    def put(self):\n"                # 6
    "        self.item = Foo()\n"         # 7
    "b = Box()\n"                         # 8
)


def test_instance_attribute_union_across_methods(tmp_path):
    src = BOX + "b.item\n"                # 9
    assert names(infer(tmp_path, src, 9, 2)) == ["Foo", "None"]


def test_not_none_narrowing_of_attribute_value_variable(tmp_path):
    src = BOX + (
        "x = b.item\n"                    # 9
        "if x is not None:\n"             # 10
        "    x\n"                         # 11
    )
    ds = infer(tmp_path, src, 11, 4)
    assert names(ds) == ["Foo"]
    (d,) = ds
    assert d["type"] == "instance"
    assert d["full_name"] == "main.Foo"
    assert (d["module_path"], d["line"], d["column"]) == ("main.py", 1, 6)
