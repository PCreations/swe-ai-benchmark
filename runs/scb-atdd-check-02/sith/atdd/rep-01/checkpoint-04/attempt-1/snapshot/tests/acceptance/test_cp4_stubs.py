"""Acceptance tests for .pyi stub support and dynamic param inference (checkpoint 4)."""
from cp4_helpers import complete_end, defs, make_project


def full_names(ds):
    return sorted(d["full_name"] for d in ds)


def test_infer_return_type_from_adjacent_stub(tmp_path):
    make_project(tmp_path, {
        "helper.py": "def make():\n    return 1\n",
        "helper.pyi": "def make() -> str: ...\n",
        "main.py": "from helper import make\nr = make()\nr\n",
    })
    ds = defs("infer", tmp_path, "main.py", "r", project=tmp_path)
    assert full_names(ds) == ["builtins.str"]


def test_infer_return_type_from_stubs_dir(tmp_path):
    make_project(tmp_path, {
        "helper.py": "def make():\n    return 1\n",
        "stubs/helper.pyi": "def make() -> bytes: ...\n",
        "main.py": "from helper import make\nr = make()\nr\n",
    })
    ds = defs("infer", tmp_path, "main.py", "r", project=tmp_path)
    assert full_names(ds) == ["builtins.bytes"]


def test_infer_from_stubs_dir_package_init(tmp_path):
    make_project(tmp_path, {
        "lib/__init__.py": "def make():\n    return 1\n",
        "stubs/lib/__init__.pyi": "def make() -> float: ...\n",
        "main.py": "from lib import make\nr = make()\nr\n",
    })
    ds = defs("infer", tmp_path, "main.py", "r", project=tmp_path)
    assert full_names(ds) == ["builtins.float"]


def test_adjacent_stub_takes_precedence_over_stubs_dir(tmp_path):
    make_project(tmp_path, {
        "helper.py": "def make():\n    return 1\n",
        "helper.pyi": "def make() -> str: ...\n",
        "stubs/helper.pyi": "def make() -> bytes: ...\n",
        "main.py": "from helper import make\nr = make()\nr\n",
    })
    ds = defs("infer", tmp_path, "main.py", "r", project=tmp_path)
    assert full_names(ds) == ["builtins.str"]


def test_without_stub_infers_from_source(tmp_path):
    make_project(tmp_path, {
        "helper.py": "def make():\n    return 1\n",
        "main.py": "from helper import make\nr = make()\nr\n",
    })
    ds = defs("infer", tmp_path, "main.py", "r", project=tmp_path)
    assert full_names(ds) == ["builtins.int"]


def test_goto_follow_navigates_to_py_not_stub(tmp_path):
    make_project(tmp_path, {
        "helper.py": "\n\ndef make():\n    return 1\n",
        "helper.pyi": "def make() -> str: ...\n",
        "main.py": "from helper import make\nmake()\n",
    })
    ds = defs("goto", tmp_path, "main.py", "make", project=tmp_path,
              follow=True)
    assert len(ds) == 1
    assert ds[0]["module_path"] == "helper.py"
    assert (ds[0]["line"], ds[0]["column"]) == (3, 4)


def test_goto_follow_stub_only_definition(tmp_path):
    make_project(tmp_path, {
        "helper.py": "def make():\n    return 1\n",
        "helper.pyi": "def make() -> str: ...\ndef only_stub() -> int: ...\n",
        "main.py": "from helper import only_stub\nonly_stub()\n",
    })
    ds = defs("goto", tmp_path, "main.py", "only_stub", project=tmp_path,
              follow=True)
    assert len(ds) == 1
    assert ds[0]["module_path"] == "helper.pyi"
    assert (ds[0]["line"], ds[0]["column"]) == (2, 4)


def test_complete_uses_stub_return_type(tmp_path):
    make_project(tmp_path, {
        "helper.py": "def make():\n    return 1\n",
        "helper.pyi": "def make() -> str: ...\n",
        "main.py": "from helper import make\nmake().upp",
    })
    names = [c["name"] for c in complete_end(tmp_path, "main.py",
                                             project=tmp_path)]
    assert "upper" in names


def test_complete_uses_stub_class_attribute_annotation(tmp_path):
    make_project(tmp_path, {
        "models.py": "class User:\n    def __init__(self):\n        self.name = load()\n",
        "models.pyi": "class User:\n    name: str\n    def __init__(self) -> None: ...\n",
        "main.py": "from models import User\nUser().name.st",
    })
    names = [c["name"] for c in complete_end(tmp_path, "main.py",
                                             project=tmp_path)]
    assert "startswith" in names
    assert "strip" in names


def test_stub_annotation_overrides_inferred_attribute(tmp_path):
    make_project(tmp_path, {
        "models.py": "class User:\n    def __init__(self):\n        self.age = 'x'\n",
        "models.pyi": "class User:\n    age: int\n",
        "main.py": "from models import User\nu = User()\nu.age\n",
    })
    ds = defs("infer", tmp_path, "main.py", "age", project=tmp_path)
    assert full_names(ds) == ["builtins.int"]


# ---------------------------------------------------------------------------
# Dynamic parameter inference
# ---------------------------------------------------------------------------

def test_infer_param_from_call_sites(tmp_path):
    make_project(tmp_path, {"main.py":
        "def f(a):\n    return a\n\nf(1)\nf('s')\n"})
    ds = defs("infer", tmp_path, "main.py", "return a", offset=7)
    assert full_names(ds) == ["builtins.int", "builtins.str"]


def test_infer_param_from_keyword_call_site(tmp_path):
    make_project(tmp_path, {"main.py":
        "def f(a, b):\n    return b\n\nf(1, b=2.5)\n"})
    ds = defs("infer", tmp_path, "main.py", "return b", offset=7)
    assert full_names(ds) == ["builtins.float"]


def test_infer_annotated_param_ignores_call_sites(tmp_path):
    make_project(tmp_path, {"main.py":
        "def f(a: int):\n    return a\n\nf('s')\n"})
    ds = defs("infer", tmp_path, "main.py", "return a", offset=7)
    assert full_names(ds) == ["builtins.int"]


def test_infer_param_does_not_search_other_files(tmp_path):
    make_project(tmp_path, {
        "helper.py": "def g(a):\n    return a\n",
        "main.py": "from helper import g\ng('s')\n",
    })
    ds = defs("infer", tmp_path, "helper.py", "return a", offset=7,
              project=tmp_path)
    assert "builtins.str" not in full_names(ds)
