"""Checkpoint 4: `.pyi` stub support and dynamic parameter inference."""
from _cp4_helpers import (make, locate, signatures, infer_defs, completions)


RUNTIME = '''\
def fetch(url, retries=3):
    return _backend(url)


def size():
    return 1


class Conn:
    def __init__(self):
        self.handle = _open()
'''

STUB = '''\
def fetch(url: str, retries: int=3) -> bytes: ...
def size() -> str: ...
def stub_only() -> int: ...

class Conn:
    handle: str
    def __init__(self) -> None: ...
'''


def _proj(tmp_path, stub_rel="netlib.pyi"):
    return make(tmp_path, {
        "netlib.py": RUNTIME,
        stub_rel: STUB,
        "main.py": '''\
import netlib
from netlib import fetch, size, Conn
netlib.fetch("u", 1)
r = size()
r
''',
        "comp.py": "from netlib import Conn\nc = Conn()\nc.handle.",
    })


def test_stub_adjacent_signature_annotations(tmp_path):
    _proj(tmp_path)
    col = locate(tmp_path / "main.py", 3, "1")
    sigs = signatures(tmp_path, "main.py", 3, col, project=tmp_path)
    assert len(sigs) == 1
    s = sigs[0]
    assert s["name"] == "fetch"
    assert s["params"] == ["url: str", "retries: int=3"]
    assert s["description"] == "def fetch(url: str, retries: int=3) -> bytes"
    assert s["index"] == 1


def test_stub_dir_signature_annotations(tmp_path):
    _proj(tmp_path, stub_rel="stubs/netlib.pyi")
    col = locate(tmp_path / "main.py", 3, '"u"')
    sigs = signatures(tmp_path, "main.py", 3, col, project=tmp_path)
    assert len(sigs) == 1
    assert sigs[0]["params"] == ["url: str", "retries: int=3"]
    assert sigs[0]["index"] == 0


def test_stub_package_dir_init_pyi(tmp_path):
    _proj(tmp_path, stub_rel="stubs/netlib/__init__.pyi")
    col = locate(tmp_path / "main.py", 3, '"u"')
    sigs = signatures(tmp_path, "main.py", 3, col, project=tmp_path)
    assert len(sigs) == 1
    assert sigs[0]["params"] == ["url: str", "retries: int=3"]


def test_stub_return_type_used_by_infer(tmp_path):
    _proj(tmp_path)
    defs = infer_defs(tmp_path, "main.py", 5, 0, project=tmp_path)
    assert [(d["name"], d["type"]) for d in defs] == [("str", "instance")]


def test_stub_return_type_from_stubs_dir_used_by_infer(tmp_path):
    _proj(tmp_path, stub_rel="stubs/netlib.pyi")
    defs = infer_defs(tmp_path, "main.py", 5, 0, project=tmp_path)
    assert [(d["name"], d["type"]) for d in defs] == [("str", "instance")]


def test_stub_attribute_annotation_used_by_complete(tmp_path):
    _proj(tmp_path)
    comps = completions(tmp_path, "comp.py", project=tmp_path)
    assert "upper" in comps
    assert "startswith" in comps


def test_goto_navigates_to_runtime_source_not_stub(tmp_path):
    _proj(tmp_path)
    col = locate(tmp_path / "main.py", 3, "fetch")
    defs = infer_defs(tmp_path, "main.py", 3, col, project=tmp_path,
                      cmd="goto")
    assert [(d["module_path"], d["line"]) for d in defs] == [("netlib.py", 1)]


def test_goto_follow_imports_navigates_to_runtime_source(tmp_path):
    _proj(tmp_path)
    col = locate(tmp_path / "main.py", 4, "size")
    defs = infer_defs(tmp_path, "main.py", 4, col, project=tmp_path,
                      cmd="goto", follow=True)
    assert [(d["module_path"], d["line"]) for d in defs] == [("netlib.py", 5)]


def test_goto_definition_only_in_stub(tmp_path):
    _proj(tmp_path)
    (tmp_path / "use.py").write_text(
        "import netlib\nnetlib.stub_only()\n", encoding="utf-8")
    col = locate(tmp_path / "use.py", 2, "stub_only")
    defs = infer_defs(tmp_path, "use.py", 2, col, project=tmp_path,
                      cmd="goto")
    assert [(d["module_path"], d["line"], d["name"]) for d in defs] == \
        [("netlib.pyi", 3, "stub_only")]


def test_stub_annotations_take_precedence_over_inferred(tmp_path):
    make(tmp_path, {
        "calc.py": "def value():\n    return 42\n",
        "calc.pyi": "def value() -> str: ...\n",
        "main.py": "from calc import value\nv = value()\nv\n",
    })
    defs = infer_defs(tmp_path, "main.py", 3, 0, project=tmp_path)
    assert [d["name"] for d in defs] == ["str"]


def test_no_stub_still_infers_from_source(tmp_path):
    make(tmp_path, {
        "calc.py": "def value():\n    return 42\n",
        "main.py": "from calc import value\nv = value()\nv\n",
    })
    defs = infer_defs(tmp_path, "main.py", 3, 0, project=tmp_path)
    assert [d["name"] for d in defs] == ["int"]


# ---------------------------------------------------------------------------
# Dynamic parameter inference (call sites in the same file)
# ---------------------------------------------------------------------------


def test_dynamic_param_inference_from_call_site(tmp_path):
    make(tmp_path, {"m.py": '''\
def shout(text):
    return text


shout("hello")
'''})
    col = locate(tmp_path / "m.py", 2, "text")
    defs = infer_defs(tmp_path, "m.py", 2, col)
    assert [(d["name"], d["type"]) for d in defs] == [("str", "instance")]


def test_dynamic_param_inference_multiple_call_sites(tmp_path):
    make(tmp_path, {"m.py": '''\
def ident(v):
    return v


ident(1)
ident("a")
'''})
    col = locate(tmp_path / "m.py", 2, "v")
    defs = infer_defs(tmp_path, "m.py", 2, col)
    assert sorted(d["name"] for d in defs) == ["int", "str"]


def test_dynamic_param_inference_keyword_call(tmp_path):
    make(tmp_path, {"m.py": '''\
def scale(a, factor):
    return factor


scale(1, factor=2.5)
'''})
    col = locate(tmp_path / "m.py", 2, "factor")
    defs = infer_defs(tmp_path, "m.py", 2, col)
    assert [d["name"] for d in defs] == ["float"]


def test_dynamic_param_inference_not_used_when_annotated(tmp_path):
    make(tmp_path, {"m.py": '''\
def shout(text: bytes):
    return text


shout("hello")
'''})
    col = locate(tmp_path / "m.py", 2, "text")
    defs = infer_defs(tmp_path, "m.py", 2, col)
    assert [d["name"] for d in defs] == ["bytes"]


def test_dynamic_param_inference_ignores_other_files(tmp_path):
    make(tmp_path, {
        "lib.py": "def shout(text):\n    return text\n",
        "main.py": "from lib import shout\nshout('x')\n",
    })
    col = locate(tmp_path / "lib.py", 2, "text")
    defs = infer_defs(tmp_path, "lib.py", 2, col, project=tmp_path)
    assert defs == []
