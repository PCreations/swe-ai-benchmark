"""Checkpoint 4: stub (.pyi) support and dynamic parameter inference."""
from cp4_helpers import proj  # noqa: F401


def setup_inline(proj):
    proj.write(
        "mod.py",
        "def compute(x):\n"          # 1
        "    return [x]\n"           # 2
        "\n"
        "def get():\n"               # 4
        "    return 1\n"             # 5
    )
    proj.write(
        "mod.pyi",
        "def compute(x: int) -> str: ...\n"
        "def get() -> str: ...\n"
        "def only_in_stub() -> int: ...\n"
    )


def test_signature_from_inline_stub(proj):
    setup_inline(proj)
    sigs = proj.signatures("from mod import compute\ncompute(<|>)\n")
    assert len(sigs) == 1
    s = sigs[0]
    assert s["name"] == "compute"
    assert s["params"] == ["x: int"]
    assert s["description"] == "def compute(x: int) -> str"
    assert s["index"] == 0


def test_infer_return_type_from_stub_overrides_runtime(proj):
    setup_inline(proj)
    defs = proj.nav("infer", "from mod import get\nr = get()\n<|>r\n")
    assert [d["full_name"] for d in defs] == ["builtins.str"]


def test_infer_return_type_from_stub_unannotated_runtime(proj):
    setup_inline(proj)
    defs = proj.nav("infer", "from mod import compute\nr = compute(1)\n<|>r\n")
    assert [d["full_name"] for d in defs] == ["builtins.str"]


def test_complete_uses_stub_return_type(proj):
    setup_inline(proj)
    comps = proj.complete("from mod import get\nget().<|>\n")
    got = [c["name"] for c in comps]
    assert "upper" in got
    assert "bit_length" not in got


def test_goto_navigates_to_py_source(proj):
    setup_inline(proj)
    defs = proj.nav("goto", "import mod\nmod.<|>compute(1)\n")
    assert len(defs) == 1
    assert defs[0]["module_path"] == "mod.py"
    assert defs[0]["line"] == 1
    assert defs[0]["column"] == 4


def test_goto_stub_only_definition(proj):
    setup_inline(proj)
    defs = proj.nav("goto", "import mod\nmod.<|>only_in_stub()\n")
    assert len(defs) == 1
    assert defs[0]["module_path"] == "mod.pyi"
    assert defs[0]["line"] == 3


def test_stubs_directory_module(proj):
    proj.write("lib.py", "def make(n):\n    return n\n")
    proj.write("stubs/lib.pyi", "def make(n: int) -> bytes: ...\n")
    sigs = proj.signatures("import lib\nlib.make(<|>)\n")
    assert len(sigs) == 1
    assert sigs[0]["params"] == ["n: int"]
    assert sigs[0]["description"] == "def make(n: int) -> bytes"
    defs = proj.nav("infer", "import lib\nv = lib.make(1)\n<|>v\n")
    assert [d["full_name"] for d in defs] == ["builtins.bytes"]


def test_stubs_directory_package_init(proj):
    proj.write("pkg/__init__.py", "def build():\n    return 1\n")
    proj.write("stubs/pkg/__init__.pyi", "def build() -> float: ...\n")
    defs = proj.nav("infer", "import pkg\nv = pkg.build()\n<|>v\n")
    assert [d["full_name"] for d in defs] == ["builtins.float"]


def test_stub_class_attribute_completion(proj):
    proj.write("shapes.py", "class Box:\n    def __init__(self):\n        self.size = None\n")
    proj.write("shapes.pyi", "class Box:\n    size: int\n    def __init__(self) -> None: ...\n")
    comps = proj.complete("from shapes import Box\nBox().size.<|>\n")
    assert "bit_length" in [c["name"] for c in comps]


def test_dynamic_param_inference_infer(proj):
    src = "def f(x):\n    return <|>x\n\nf(1)\n"
    defs = proj.nav("infer", src)
    assert [d["full_name"] for d in defs] == ["builtins.int"]


def test_dynamic_param_inference_return_value(proj):
    src = "def ident(x):\n    return x\n\nv = ident('s')\n<|>v\n"
    defs = proj.nav("infer", src)
    assert [d["full_name"] for d in defs] == ["builtins.str"]


def test_dynamic_inference_ignores_other_files(proj):
    proj.write("lib.py", "def g(p):\n    return p\n")
    proj.write("caller.py", "from lib import g\ng(1)\n")
    defs = proj.nav("infer", "def g(p):\n    return <|>p\n", rel="lib.py")
    assert defs == []
