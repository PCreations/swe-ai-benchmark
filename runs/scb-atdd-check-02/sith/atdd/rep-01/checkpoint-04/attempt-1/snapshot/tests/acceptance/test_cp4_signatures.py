"""Acceptance tests for the `signatures` subcommand (checkpoint 4)."""
from cp4_helpers import make_project, signatures


def test_signature_basic_second_param(tmp_path):
    make_project(tmp_path, {"main.py":
        'def add(a, b):\n    """Add two numbers."""\n    return a + b\n\nadd(1, 2)\n'})
    sigs = signatures(tmp_path, "main.py", "2)")
    assert sigs == [{
        "name": "add", "params": ["a", "b"], "index": 1,
        "description": "def add(a, b)", "docstring": "Add two numbers.",
    }]


def test_signature_right_after_open_paren_is_index_0(tmp_path):
    make_project(tmp_path, {"main.py": "def add(a, b):\n    return a\n\nadd()\n"})
    sigs = signatures(tmp_path, "main.py", "add()", offset=4)
    assert len(sigs) == 1
    assert sigs[0]["index"] == 0
    assert sigs[0]["docstring"] == ""


def test_signature_param_rendering_and_return_annotation(tmp_path):
    src = ("def f(a: int, b: int = 3, c=None, *args: str, **kwargs: int) -> bool:\n"
           "    return True\n\nf(1)\n")
    make_project(tmp_path, {"main.py": src})
    sigs = signatures(tmp_path, "main.py", "1)")
    assert len(sigs) == 1
    s = sigs[0]
    assert s["name"] == "f"
    assert s["params"] == ["a: int", "b: int=3", "c=None", "*args: str",
                           "**kwargs: int"]
    assert s["index"] == 0
    assert s["description"] == ("def f(a: int, b: int=3, c=None, *args: str, "
                                "**kwargs: int) -> bool")


def test_signature_bare_star_forms(tmp_path):
    make_project(tmp_path, {"main.py":
        "def g(x, *args, **kwargs):\n    pass\n\ng(1)\n"})
    s = signatures(tmp_path, "main.py", "1)")[0]
    assert s["params"] == ["x", "*args", "**kwargs"]
    assert s["description"] == "def g(x, *args, **kwargs)"


def test_signature_keyword_argument_maps_to_param(tmp_path):
    make_project(tmp_path, {"main.py":
        "def f(a, b, c):\n    pass\n\nf(1, c=3)\n"})
    s = signatures(tmp_path, "main.py", "3)")[0]
    assert s["index"] == 2


def test_signature_extra_positional_goes_to_star_args(tmp_path):
    make_project(tmp_path, {"main.py":
        "def f(a, *args, **kw):\n    pass\n\nf(1, 2, 3)\n"})
    s = signatures(tmp_path, "main.py", "3)")[0]
    assert s["index"] == 1


def test_signature_extra_positional_without_star_args_is_null(tmp_path):
    make_project(tmp_path, {"main.py":
        "def f(a, b):\n    pass\n\nf(1, 2, 3)\n"})
    sigs = signatures(tmp_path, "main.py", "3)")
    assert len(sigs) == 1
    assert sigs[0]["index"] is None


def test_signature_unknown_keyword_goes_to_kwargs(tmp_path):
    make_project(tmp_path, {"main.py":
        "def f(a, *args, **kw):\n    pass\n\nf(1, zz=3)\n"})
    s = signatures(tmp_path, "main.py", "3)")[0]
    assert s["index"] == 2


def test_signature_unknown_keyword_without_kwargs_is_null(tmp_path):
    make_project(tmp_path, {"main.py":
        "def f(a, b):\n    pass\n\nf(1, zz=3)\n"})
    s = signatures(tmp_path, "main.py", "3)")[0]
    assert s["index"] is None


def test_signature_outside_call_is_empty(tmp_path):
    make_project(tmp_path, {"main.py":
        "def f(a):\n    pass\n\nx = 1\nf(x)\n"})
    assert signatures(tmp_path, "main.py", "x = 1", offset=4) == []


def test_signature_after_closing_paren_is_empty(tmp_path):
    make_project(tmp_path, {"main.py":
        "def f(a):\n    pass\n\nf(1)  \n"})
    assert signatures(tmp_path, "main.py", "f(1)", offset=5) == []


def test_signature_nested_call_uses_innermost(tmp_path):
    make_project(tmp_path, {"main.py":
        "def outer(a, b):\n    pass\n\ndef inner(x, y, z):\n    pass\n\n"
        "outer(1, inner(2, 3))\n"})
    sigs = signatures(tmp_path, "main.py", "3))")
    assert len(sigs) == 1
    assert sigs[0]["name"] == "inner"
    assert sigs[0]["index"] == 1


def test_signature_method_excludes_self(tmp_path):
    make_project(tmp_path, {"main.py":
        "class C:\n    def meth(self, x, y=2):\n        \"\"\"M.\"\"\"\n"
        "        return x\n\nc = C()\nc.meth(1, 5)\n"})
    sigs = signatures(tmp_path, "main.py", "5)")
    assert sigs == [{
        "name": "meth", "params": ["x", "y=2"], "index": 1,
        "description": "def meth(x, y=2)", "docstring": "M.",
    }]


def test_signature_class_call_uses_init(tmp_path):
    make_project(tmp_path, {"main.py":
        "class Point:\n    def __init__(self, x, y):\n        self.x = x\n\n"
        "Point(1, 2)\n"})
    sigs = signatures(tmp_path, "main.py", "2)")
    assert len(sigs) == 1
    assert sigs[0]["name"] == "Point"
    assert sigs[0]["params"] == ["x", "y"]
    assert sigs[0]["index"] == 1


def test_signature_imported_function(tmp_path):
    make_project(tmp_path, {
        "helper.py": "def thing(alpha, beta=1):\n    return alpha\n",
        "main.py": "from helper import thing\nthing(0, )\n",
    })
    sigs = signatures(tmp_path, "main.py", "thing(0, )", offset=9,
                      project=tmp_path)
    assert len(sigs) == 1
    assert sigs[0]["name"] == "thing"
    assert sigs[0]["params"] == ["alpha", "beta=1"]
    assert sigs[0]["index"] == 1


def test_signature_uses_adjacent_stub_annotations(tmp_path):
    make_project(tmp_path, {
        "helper.py": "def thing(a, b):\n    return a\n",
        "helper.pyi": "def thing(a: int, b: str) -> float: ...\n",
        "main.py": "from helper import thing\nthing(1, 'x')\n",
    })
    sigs = signatures(tmp_path, "main.py", "'x'", project=tmp_path)
    assert len(sigs) == 1
    s = sigs[0]
    assert s["params"] == ["a: int", "b: str"]
    assert s["index"] == 1
    assert s["description"] == "def thing(a: int, b: str) -> float"


def test_signature_uses_project_stubs_dir(tmp_path):
    make_project(tmp_path, {
        "helper.py": "def thing(a):\n    return a\n",
        "stubs/helper.pyi": "def thing(a: bytes) -> int: ...\n",
        "main.py": "from helper import thing\nthing(1)\n",
    })
    sigs = signatures(tmp_path, "main.py", "1)", project=tmp_path)
    assert len(sigs) == 1
    assert sigs[0]["params"] == ["a: bytes"]
    assert sigs[0]["description"] == "def thing(a: bytes) -> int"
