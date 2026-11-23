def test_self_attribute_completion_in_method(complete):
    src = (
        "class A:\n"
        "    def __init__(self):\n"
        "        self.value_x = 1\n"
        "    def meth(self):\n"
        "        self.val"
    )
    res = complete(src)
    assert res.names == ["value_x"]
    assert res.get("value_x")["description"] == "instance of int"


def test_class_body_names_not_visible_in_method(complete):
    src = (
        "class A:\n"
        "    class_level_q = 1\n"
        "    def meth(self):\n"
        "        class_level_"
    )
    res = complete(src)
    assert "class_level_q" not in res.names


def test_cursor_in_empty_function_body(complete):
    src = "def outer_func(arg_zz):\n    "
    res = complete(src)
    assert "arg_zz" in res.names
    assert "outer_func" in res.names


def test_unknown_import_is_module(complete):
    res = complete("import no_such_module_qq\nno_such")
    item = res.get("no_such_module_qq")
    assert item["type"] == "module"
    assert item["description"] == "module no_such_module_qq"


def test_import_alias(complete):
    res = complete("import os.path as osp_alias\nosp_alias.joi")
    assert "join" in res.names
