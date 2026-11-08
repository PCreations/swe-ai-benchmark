"""Additional regression tests for infer/goto beyond the original acceptance set."""

from conftest import locate, nav


def _at(tmp_path, command, source, needle, occurrence=-1, offset=0):
    path = tmp_path / "main.py"
    path.write_text(source, encoding="utf-8")
    line, col = locate(source, needle, occurrence, offset)
    return nav(command, path, line, col)


def test_guard_clause_is_none_narrows_following_code(tmp_path):
    src = (
        "class A:\n"
        "    pass\n"
        "\n"
        "def f(x=None):\n"
        "    if x is None:\n"
        "        return 0\n"
        "    x = x\n"
        "    return x\n"
        "\n"
        "def g(y=None):\n"
        "    if y is None:\n"
        "        return 0\n"
        "    return y\n"
    )
    defs = _at(tmp_path, "infer", src, "y\n", -1)
    # ``y`` defaults to None and the guard removes it: nothing is left.
    assert defs == []


def test_goto_builtin_function(tmp_path):
    defs = _at(tmp_path, "goto", "print(1)\n", "print", offset=1)
    assert len(defs) == 1
    assert defs[0]["full_name"] == "builtins.print"
    assert defs[0]["module_path"] == "" and defs[0]["line"] == 0


def test_goto_instance_attribute(tmp_path):
    src = "class A:\n    def __init__(self):\n        self.items = []\n\na = A()\na.items\n"
    defs = _at(tmp_path, "goto", src, "items", -1, offset=1)
    assert [(d["line"], d["column"], d["full_name"]) for d in defs] == [(3, 13, "main.A.items")]


def test_infer_try_except_union(tmp_path):
    src = "try:\n    k = 1\nexcept ValueError:\n    k = 'e'\nk\n"
    defs = _at(tmp_path, "infer", src, "k\n", -1)
    assert sorted(d["full_name"] for d in defs) == ["builtins.int", "builtins.str"]


def test_infer_property_on_instance(tmp_path):
    src = (
        "class A:\n"
        "    @property\n"
        "    def size(self):\n"
        "        return 3\n"
        "\n"
        "s = A().size\n"
        "s\n"
    )
    defs = _at(tmp_path, "infer", src, "s\n", -1)
    assert [d["full_name"] for d in defs] == ["builtins.int"]
