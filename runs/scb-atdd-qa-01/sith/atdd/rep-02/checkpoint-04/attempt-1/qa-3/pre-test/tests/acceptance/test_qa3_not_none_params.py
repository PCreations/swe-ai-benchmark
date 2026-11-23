"""QA round 3: `is not None` narrowing must exclude None while keeping the
other reachable types, also for unannotated parameters whose values come
from static propagation through calls (call-site arguments) and defaults.
Currently such a parameter infers to nothing, so the narrowed result is an
empty list instead of the non-None type."""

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


def test_not_none_narrowing_of_param_with_none_default_and_instance_call(tmp_path):
    src = (
        "class Foo:\n"                    # 1
        "    pass\n"                      # 2
        "def handle(obj=None):\n"         # 3
        "    if obj is not None:\n"       # 4
        "        obj\n"                   # 5
        "handle(Foo())\n"                 # 6
    )
    ds = infer(tmp_path, src, 5, 8)
    assert names(ds) == ["Foo"]
    (d,) = ds
    assert d["type"] == "instance"
    assert d["full_name"] == "main.Foo"
    assert (d["module_path"], d["line"], d["column"]) == ("main.py", 1, 6)


def test_not_none_narrowing_of_param_called_with_value_and_none(tmp_path):
    src = (
        "class Foo:\n"                    # 1
        "    pass\n"                      # 2
        "def handle(obj):\n"              # 3
        "    if obj is not None:\n"       # 4
        "        obj\n"                   # 5
        "handle(Foo())\n"                 # 6
        "handle(None)\n"                  # 7
    )
    assert names(infer(tmp_path, src, 5, 8)) == ["Foo"]


def test_not_none_narrowing_of_param_with_none_default_and_int_call(tmp_path):
    src = (
        "def g(y=None):\n"                # 1
        "    if y is not None:\n"         # 2
        "        y\n"                     # 3
        "g(5)\n"                          # 4
    )
    assert names(infer(tmp_path, src, 3, 8)) == ["int"]
