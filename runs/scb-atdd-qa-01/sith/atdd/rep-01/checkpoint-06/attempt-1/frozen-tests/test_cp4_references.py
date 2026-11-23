"""Checkpoint 4: `references` subcommand."""
from _cp4_helpers import make, references


def _tuples(refs):
    return [(r["module_path"], r["line"], r["column"], r["is_definition"])
            for r in refs]


def test_references_module_variable_file_scope(tmp_path):
    make(tmp_path, {"m.py": '''\
total = 1
print(total)
other = total + total
'''})
    refs = references(tmp_path, "m.py", 2, "total")
    assert _tuples(refs) == [
        ("m.py", 1, 0, True),
        ("m.py", 2, 6, False),
        ("m.py", 3, 8, False),
        ("m.py", 3, 16, False),
    ]


def test_references_from_definition_site(tmp_path):
    make(tmp_path, {"m.py": '''\
def helper():
    pass


helper()
x = helper
'''})
    refs = references(tmp_path, "m.py", 1, "helper")
    assert _tuples(refs) == [
        ("m.py", 1, 4, True),
        ("m.py", 5, 0, False),
        ("m.py", 6, 4, False),
    ]


def test_references_class_name(tmp_path):
    make(tmp_path, {"m.py": '''\
class Shape:
    pass


s = Shape()
isinstance(s, Shape)
'''})
    refs = references(tmp_path, "m.py", 5, "Shape")
    assert _tuples(refs) == [
        ("m.py", 1, 6, True),
        ("m.py", 5, 4, False),
        ("m.py", 6, 14, False),
    ]


def test_references_local_shadowing_excluded(tmp_path):
    make(tmp_path, {"m.py": '''\
count = 0


def f():
    count = 5
    return count


print(count)
'''})
    refs = references(tmp_path, "m.py", 9, "count")
    assert _tuples(refs) == [
        ("m.py", 1, 0, True),
        ("m.py", 9, 6, False),
    ]


def test_references_local_variable_only_in_function(tmp_path):
    make(tmp_path, {"m.py": '''\
count = 0


def f():
    count = 5
    return count


print(count)
'''})
    refs = references(tmp_path, "m.py", 6, "count")
    assert _tuples(refs) == [
        ("m.py", 5, 4, True),
        ("m.py", 6, 11, False),
    ]


def test_references_import_is_definition(tmp_path):
    make(tmp_path, {"m.py": '''\
import os
os.getcwd()
'''})
    refs = references(tmp_path, "m.py", 2, "os")
    assert _tuples(refs) == [
        ("m.py", 1, 7, True),
        ("m.py", 2, 0, False),
    ]


def test_references_parameter(tmp_path):
    make(tmp_path, {"m.py": '''\
def area(width, height):
    return width * height
'''})
    refs = references(tmp_path, "m.py", 2, "width")
    assert _tuples(refs) == [
        ("m.py", 1, 9, True),
        ("m.py", 2, 11, False),
    ]


PROJECT = {
    "pkg/__init__.py": "",
    "pkg/util.py": '''\
def helper():
    return 1


helper()
''',
    "app.py": '''\
from pkg.util import helper

helper()
''',
    "other.py": '''\
def helper():
    return 2


helper()
''',
}


def test_references_default_scope_is_file(tmp_path):
    make(tmp_path, PROJECT)
    refs = references(tmp_path, "app.py", 3, "helper", project=tmp_path)
    assert _tuples(refs) == [
        ("app.py", 1, 21, True),
        ("app.py", 3, 0, False),
    ]


def test_references_explicit_file_scope(tmp_path):
    make(tmp_path, PROJECT)
    refs = references(tmp_path, "pkg/util.py", 5, "helper", scope="file",
                      project=tmp_path)
    assert _tuples(refs) == [
        ("pkg/util.py", 1, 4, True),
        ("pkg/util.py", 5, 0, False),
    ]


def test_references_project_scope_same_symbol_only(tmp_path):
    make(tmp_path, PROJECT)
    refs = references(tmp_path, "app.py", 3, "helper", scope="project",
                      project=tmp_path)
    assert _tuples(refs) == [
        ("app.py", 1, 21, True),
        ("app.py", 3, 0, False),
        ("pkg/util.py", 1, 4, True),
        ("pkg/util.py", 5, 0, False),
    ]


def test_references_project_scope_from_definition(tmp_path):
    make(tmp_path, PROJECT)
    refs = references(tmp_path, "pkg/util.py", 1, "helper", scope="project",
                      project=tmp_path)
    paths = sorted({r["module_path"] for r in refs})
    assert paths == ["app.py", "pkg/util.py"]
    assert ("pkg/util.py", 1, 4, True) in _tuples(refs)


def test_references_project_scope_unrelated_symbol(tmp_path):
    make(tmp_path, PROJECT)
    refs = references(tmp_path, "other.py", 5, "helper", scope="project",
                      project=tmp_path)
    assert _tuples(refs) == [
        ("other.py", 1, 4, True),
        ("other.py", 5, 0, False),
    ]


def test_references_project_scope_attribute_access(tmp_path):
    make(tmp_path, {
        "lib.py": "def run():\n    pass\n",
        "a.py": "import lib\nlib.run()\n",
        "b.py": "def run():\n    pass\nrun()\n",
    })
    refs = references(tmp_path, "lib.py", 1, "run", scope="project",
                      project=tmp_path)
    assert _tuples(refs) == [
        ("a.py", 2, 4, False),
        ("lib.py", 1, 4, True),
    ]
