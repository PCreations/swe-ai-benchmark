"""Acceptance tests for the `references` subcommand (checkpoint 4)."""
from cp4_helpers import make_project, references


def test_references_file_scope_function(tmp_path):
    make_project(tmp_path, {"main.py":
        "def foo():\n    pass\n\nfoo()\ny = foo\n"})
    refs = references(tmp_path, "main.py", "foo()")
    assert refs == [
        ("main.py", 1, 4, True),
        ("main.py", 4, 0, False),
        ("main.py", 5, 4, False),
    ]


def test_references_from_definition_site(tmp_path):
    make_project(tmp_path, {"main.py": "x = 1\nprint(x)\nz = x + 1\n"})
    refs = references(tmp_path, "main.py", "x = 1", offset=0)
    assert refs == [
        ("main.py", 1, 0, True),
        ("main.py", 2, 6, False),
        ("main.py", 3, 4, False),
    ]


def test_references_local_scopes_are_distinct(tmp_path):
    src = ("def a():\n    v = 1\n    return v\n\n"
           "def b():\n    v = 2\n    return v\n")
    make_project(tmp_path, {"main.py": src})
    refs = references(tmp_path, "main.py", "return v", occurrence=0, offset=7)
    assert refs == [("main.py", 2, 4, True), ("main.py", 3, 11, False)]


def test_references_sorted_and_include_parameter(tmp_path):
    src = "def f(p):\n    q = p\n    return p\n"
    make_project(tmp_path, {"main.py": src})
    refs = references(tmp_path, "main.py", "return p", offset=7)
    assert refs == [
        ("main.py", 1, 6, True),
        ("main.py", 2, 8, False),
        ("main.py", 3, 11, False),
    ]


def test_references_attribute_method(tmp_path):
    src = ("class C:\n    def run(self):\n        pass\n\n"
           "c = C()\nc.run()\n")
    make_project(tmp_path, {"main.py": src})
    refs = references(tmp_path, "main.py", "run()")
    assert refs == [("main.py", 2, 8, True), ("main.py", 6, 2, False)]


PROJECT = {
    "helper.py": "def thing():\n    pass\n\nthing()\n",
    "main.py": "from helper import thing\n\nthing()\n",
    "other.py": "def thing():\n    return 2\n\nthing()\n",
}


def test_references_default_scope_is_file(tmp_path):
    make_project(tmp_path, PROJECT)
    refs = references(tmp_path, "main.py", "thing()", project=tmp_path)
    assert refs == [("main.py", 1, 19, True), ("main.py", 3, 0, False)]


def test_references_explicit_file_scope(tmp_path):
    make_project(tmp_path, PROJECT)
    refs = references(tmp_path, "helper.py", "thing()", scope="file",
                      project=tmp_path)
    assert refs == [("helper.py", 1, 4, True), ("helper.py", 4, 0, False)]


def test_references_project_scope_same_symbol_only(tmp_path):
    make_project(tmp_path, PROJECT)
    refs = references(tmp_path, "main.py", "thing()", scope="project",
                      project=tmp_path)
    assert refs == [
        ("helper.py", 1, 4, True),
        ("helper.py", 4, 0, False),
        ("main.py", 1, 19, True),
        ("main.py", 3, 0, False),
    ]


def test_references_project_scope_from_definition(tmp_path):
    make_project(tmp_path, PROJECT)
    refs = references(tmp_path, "other.py", "def thing", offset=4,
                      scope="project", project=tmp_path)
    assert refs == [("other.py", 1, 4, True), ("other.py", 4, 0, False)]


def test_references_project_scope_module_attribute_access(tmp_path):
    make_project(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/util.py": "def helper():\n    pass\n",
        "app.py": "import pkg.util\n\npkg.util.helper()\n",
    })
    refs = references(tmp_path, "pkg/util.py", "helper", scope="project",
                      project=tmp_path)
    assert refs == [("app.py", 3, 9, False), ("pkg/util.py", 1, 4, True)]
