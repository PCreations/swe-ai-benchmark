"""Checkpoint 4: `signatures` subcommand."""
from cp4_helpers import proj  # noqa: F401

FULL = (
    "def f(x: int, y: str=None, *args, z=3, **kw: int) -> bool:\n"
    "    \"\"\"Do f.\"\"\"\n"
    "    return True\n"
    "\n"
)


def one(sigs):
    assert len(sigs) == 1, sigs
    return sigs[0]


def test_basic_signature_second_param(proj):
    s = one(proj.signatures("def add(a, b):\n    return a + b\n\nadd(1, <|>)\n"))
    assert s["name"] == "add"
    assert s["params"] == ["a", "b"]
    assert s["index"] == 1
    assert s["description"] == "def add(a, b)"
    assert s["docstring"] == ""


def test_first_param_right_after_paren(proj):
    s = one(proj.signatures("def add(a, b):\n    return a + b\n\nadd(<|>)\n"))
    assert s["index"] == 0


def test_param_rendering_and_return_annotation(proj):
    s = one(proj.signatures(FULL + "f(<|>)\n"))
    assert s["name"] == "f"
    assert s["params"] == ["x: int", "y: str=None", "*args", "z=3", "**kw: int"]
    assert s["description"] == "def f(x: int, y: str=None, *args, z=3, **kw: int) -> bool"
    assert s["docstring"] == "Do f."
    assert s["index"] == 0


def test_keyword_argument_maps_to_declared_param(proj):
    s = one(proj.signatures(FULL + "f(1, z=<|>)\n"))
    assert s["index"] == 3


def test_keyword_for_positional_param(proj):
    s = one(proj.signatures(FULL + "f(1, y=<|>)\n"))
    assert s["index"] == 1


def test_extra_positional_maps_to_star_args(proj):
    s = one(proj.signatures(FULL + "f(1, 'a', 2, 3<|>)\n"))
    assert s["index"] == 2


def test_unknown_keyword_maps_to_kwargs(proj):
    s = one(proj.signatures(FULL + "f(1, other=<|>)\n"))
    assert s["index"] == 4


def test_extra_positional_without_star_args_is_null(proj):
    s = one(proj.signatures("def g(a):\n    pass\n\ng(1, 2<|>)\n"))
    assert s["index"] is None


def test_unknown_keyword_without_kwargs_is_null(proj):
    s = one(proj.signatures("def g(a):\n    pass\n\ng(nope=<|>)\n"))
    assert s["index"] is None


def test_method_excludes_self(proj):
    src = (
        "class C:\n"
        "    def m(self, a, b=2):\n"
        "        pass\n"
        "\n"
        "c = C()\n"
        "c.m(1, <|>)\n"
    )
    s = one(proj.signatures(src))
    assert s["name"] == "m"
    assert s["params"] == ["a", "b=2"]
    assert s["description"] == "def m(a, b=2)"
    assert s["index"] == 1


def test_class_call_uses_init(proj):
    src = (
        "class Point:\n"
        "    def __init__(self, x, y):\n"
        "        self.x = x\n"
        "\n"
        "Point(1, <|>)\n"
    )
    s = one(proj.signatures(src))
    assert s["name"] == "Point"
    assert s["params"] == ["x", "y"]
    assert s["index"] == 1


def test_nested_call_innermost(proj):
    src = (
        "def outer(a, b):\n    pass\n\n"
        "def inner(p, q, r):\n    pass\n\n"
        "outer(1, inner(1, 2, <|>))\n"
    )
    s = one(proj.signatures(src))
    assert s["name"] == "inner"
    assert s["index"] == 2


def test_after_nested_call_back_in_outer(proj):
    src = (
        "def outer(a, b):\n    pass\n\n"
        "def inner(p, q, r):\n    pass\n\n"
        "outer(inner(1, 2, 3), <|>)\n"
    )
    s = one(proj.signatures(src))
    assert s["name"] == "outer"
    assert s["index"] == 1


def test_comma_in_string_not_counted(proj):
    s = one(proj.signatures("def add(a, b, c):\n    pass\n\nadd('x, y', <|>)\n"))
    assert s["index"] == 1


def test_outside_call_returns_empty(proj):
    assert proj.signatures("def add(a, b):\n    pass\n\nx = 1<|>\n") == []


def test_after_closing_paren_returns_empty(proj):
    assert proj.signatures("def add(a, b):\n    pass\n\nadd(1, 2)<|>\n") == []


def test_cross_module_signature(proj):
    proj.write("helper.py", "def util(name, count=1):\n    \"\"\"Helper.\"\"\"\n    pass\n")
    s = one(proj.signatures("from helper import util\nutil('a', <|>)\n"))
    assert s["name"] == "util"
    assert s["params"] == ["name", "count=1"]
    assert s["docstring"] == "Helper."
    assert s["index"] == 1
