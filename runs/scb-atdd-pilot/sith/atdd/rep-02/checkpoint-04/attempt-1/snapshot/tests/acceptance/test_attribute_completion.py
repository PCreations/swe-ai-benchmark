from conftest import by_name, names


def test_module_attributes_public_only(sith):
    comps = sith.complete("import os\nos.<|>\n")
    got = names(comps)
    assert "path" in got
    assert "getcwd" in got
    assert "environ" in got
    assert not any(n.startswith("_") for n in got)
    assert not any(c["type"] == "keyword" for c in comps)
    for c in comps:
        assert c["complete"] == c["name"]


def test_module_attribute_prefix(sith):
    comps = sith.complete("import os\nos.getc<|>\n")
    g = by_name(comps, "getcwd")
    assert g["complete"] == "wd"
    assert g["type"] == "function"
    for n in names(comps):
        assert n.lower().startswith("getc")


def test_module_attribute_case_insensitive(sith):
    comps = sith.complete("import os\nos.GETC<|>\n")
    assert by_name(comps, "getcwd")["complete"] == "wd"


def test_module_attribute_fuzzy(sith):
    comps = sith.complete("import os\nos.gcw<|>\n", "--fuzzy")
    assert "getcwd" in names(comps)


def test_local_module_attributes(sith):
    sith.write("mylib.py", "def lib_func():\n    pass\n\nclass LibClass:\n    pass\n\n_secret = 1\nLIB_CONST = 3\n")
    comps = sith.complete("import mylib\nmylib.<|>\n")
    got = names(comps)
    assert {"lib_func", "LibClass", "LIB_CONST"} <= set(got)
    assert "_secret" not in got
    assert by_name(comps, "lib_func")["type"] == "function"
    assert by_name(comps, "LibClass")["type"] == "class"


def test_no_keywords_after_dot_with_keyword_like_prefix(sith):
    comps = sith.complete("import os\nos.i<|>\n")
    assert "if" not in names(comps)
    assert "import" not in names(comps)
    assert "in" not in names(comps)


CLASS_SRC = (
    "class Base:\n"
    "    base_attr = 1\n"
    "    def base_method(self):\n"
    "        pass\n"
    "\n"
    "class Child(Base):\n"
    "    child_attr = 'x'\n"
    "    def __init__(self, v):\n"
    "        self.inst_attr = v\n"
    "        self.other_inst = []\n"
    "    def child_method(self):\n"
    "        pass\n"
    "    def _private_method(self):\n"
    "        pass\n"
    "\n"
)


def test_class_attributes_with_inheritance(sith):
    comps = sith.complete(CLASS_SRC + "Child.<|>\n")
    got = names(comps)
    for n in ("base_attr", "base_method", "child_attr", "child_method", "_private_method"):
        assert n in got
    assert "inst_attr" not in got
    assert not any(c["type"] == "keyword" for c in comps)
    assert by_name(comps, "child_method")["type"] == "function"


def test_instance_attributes_include_init_assignments(sith):
    comps = sith.complete(CLASS_SRC + "obj = Child(3)\nobj.<|>\n")
    got = names(comps)
    for n in ("base_attr", "base_method", "child_attr", "child_method", "inst_attr", "other_inst"):
        assert n in got
    assert not any(c["type"] == "keyword" for c in comps)


def test_instance_attribute_prefix(sith):
    comps = sith.complete(CLASS_SRC + "obj = Child(3)\nobj.inst<|>\n")
    assert names(comps) == ["inst_attr"]
    assert comps[0]["complete"] == "_attr"


def test_attribute_ordering(sith):
    comps = sith.complete(CLASS_SRC + "obj = Child(3)\nobj.<|>\n")
    got = names(comps)
    assert got.index("child_method") < got.index("_private_method")
    assert got.index("base_attr") < got.index("child_attr")
    if "__init__" in got:
        assert got.index("_private_method") < got.index("__init__")


def test_string_literal_attributes(sith):
    comps = sith.complete("'hello'.<|>\n")
    got = names(comps)
    for n in ("upper", "lower", "split", "join", "startswith"):
        assert n in got
    assert "append" not in got


def test_string_literal_prefix(sith):
    comps = sith.complete("\"abc\".up<|>\n")
    assert names(comps) == ["upper"]
    assert comps[0]["complete"] == "per"


def test_list_literal_attributes(sith):
    got = names(sith.complete("[1, 2].<|>\n"))
    for n in ("append", "extend", "pop", "sort"):
        assert n in got
    assert "upper" not in got


def test_dict_literal_attributes(sith):
    got = names(sith.complete("{'a': 1}.<|>\n"))
    for n in ("keys", "values", "items", "get"):
        assert n in got
    assert "append" not in got


def test_set_literal_attributes(sith):
    got = names(sith.complete("{1, 2}.<|>\n"))
    for n in ("add", "discard", "union"):
        assert n in got
    assert "keys" not in got


def test_variable_bound_to_literal(sith):
    got = names(sith.complete("items = []\nitems.app<|>\n"))
    assert got == ["append"]
