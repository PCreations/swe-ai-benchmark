"""Extra checkpoint 4 regression tests (overloads, attribute references, constructor call sites)."""
from cp4_helpers import proj  # noqa: F401

CLS = (
    "class K:\n"                       # 1
    "    def __init__(self, v):\n"     # 2
    "        self.v = v\n"             # 3
    "    def get(self):\n"             # 4
    "        return self.v\n"          # 5
    "k = K(3)\n"                       # 6
)


def test_overloads_return_multiple_signatures(proj):
    src = (
        "from typing import overload\n"
        "@overload\n"
        "def h(x: int) -> int: ...\n"
        "@overload\n"
        "def h(x: str) -> str: ...\n"
        "def h(x):\n"
        "    return x\n"
        "h(<|>)\n"
    )
    sigs = proj.signatures(src)
    assert [s["description"] for s in sigs] == ["def h(x: int) -> int", "def h(x: str) -> str"]
    assert all(s["index"] == 0 for s in sigs)


def test_instance_attribute_references(proj):
    refs = proj.references(CLS + "k.<|>v\n")
    assert [(r["line"], r["column"], r["is_definition"]) for r in refs] == [
        (3, 13, True), (5, 20, False), (7, 2, False)]


def test_dynamic_inference_through_constructor(proj):
    defs = proj.nav("infer", CLS + "k.<|>v\n")
    assert [d["full_name"] for d in defs] == ["builtins.int"]


def test_multiline_call_keyword(proj):
    sigs = proj.signatures(CLS.replace("def get(self)", "def get(self, a, *, b=1)")
                           + "k.get(1,\n      b=<|>2)\n")
    assert len(sigs) == 1
    assert sigs[0]["params"] == ["a", "b=1"]
    assert sigs[0]["index"] == 1
