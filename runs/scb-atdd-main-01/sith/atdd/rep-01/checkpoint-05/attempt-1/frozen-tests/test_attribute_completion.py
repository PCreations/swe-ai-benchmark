import keyword

from conftest import by_name, names


def _no_keywords(comps):
    assert all(c["type"] != "keyword" for c in comps)


def test_module_attributes_public_only(sith):
    comps = sith.complete("import json\njson.<|>\n")
    got = names(comps)
    assert "dumps" in got and "loads" in got
    assert not any(n.startswith("_") for n in got)
    _no_keywords(comps)
    assert by_name(comps, "dumps")["type"] == "function"
    assert by_name(comps, "dumps")["complete"] == "dumps"


def test_module_attribute_prefix(sith):
    comps = sith.complete("import json\njson.du<|>\n")
    assert names(comps) == ["dump", "dumps"]
    assert by_name(comps, "dumps")["complete"] == "mps"


def test_local_module_attributes(sith):
    sith.write("zzmod.py", "def zz_fn():\n    pass\nclass ZzC:\n    pass\nzz_val = 1\n_hidden = 2\n")
    comps = sith.complete("import zzmod\nzzmod.<|>\n")
    got = names(comps)
    assert {"zz_fn", "ZzC", "zz_val"} <= set(got)
    assert "_hidden" not in got


CLASSES = (
    "class Base:\n"
    "    base_attr = 1\n"
    "    def base_method(self):\n"
    "        pass\n"
    "class Child(Base):\n"
    "    child_attr = 2\n"
    "    def __init__(self):\n"
    "        self.inst_attr = 3\n"
    "    def child_method(self):\n"
    "        pass\n"
)


def test_class_attributes_with_inheritance(sith):
    comps = sith.complete(CLASSES + "Child.<|>\n")
    got = set(names(comps))
    assert {"base_attr", "base_method", "child_attr", "child_method"} <= got
    _no_keywords(comps)
    assert by_name(comps, "child_method")["type"] == "function"
    assert by_name(comps, "child_method")["description"] == "def child_method(...)"


def test_instance_attributes_include_self_assignments(sith):
    comps = sith.complete(CLASSES + "obj = Child()\nobj.<|>\n")
    got = set(names(comps))
    assert {"base_attr", "base_method", "child_attr", "child_method", "inst_attr"} <= got
    _no_keywords(comps)


def test_instance_attribute_prefix(sith):
    comps = sith.complete(CLASSES + "obj = Child()\nobj.ch<|>\n")
    assert names(comps) == ["child_attr", "child_method"]
    assert by_name(comps, "child_method")["complete"] == "ild_method"


def test_attribute_ordering_public_before_dunder(sith):
    comps = sith.complete(CLASSES + "obj = Child()\nobj.<|>\n")
    got = names(comps)
    assert "__init__" in got
    assert got.index("child_method") < got.index("__init__")
    public = [n for n in got if not n.startswith("_")]
    assert public == sorted(public, key=str.lower)
    assert got[: len(public)] == public


def test_string_literal_attributes(sith):
    comps = sith.complete("'abc'.<|>\n")
    got = set(names(comps))
    assert {"upper", "join", "split", "startswith"} <= got
    _no_keywords(comps)


def test_string_literal_prefix(sith):
    comps = sith.complete("'abc'.upp<|>\n")
    assert names(comps) == ["upper"]
    assert comps[0]["complete"] == "er"


def test_list_dict_set_literals(sith):
    assert {"append", "extend", "pop"} <= set(names(sith.complete("[1, 2].<|>\n")))
    assert {"keys", "items", "values"} <= set(names(sith.complete("{'a': 1}.<|>\n")))
    assert {"add", "union", "discard"} <= set(names(sith.complete("{1, 2}.<|>\n")))


def test_variable_bound_to_literal(sith):
    comps = sith.complete("zz = [1]\nzz.app<|>\n")
    assert names(comps) == ["append"]


def test_attribute_prefix_case_insensitive(sith):
    comps = sith.complete("import json\njson.DU<|>\n")
    assert names(comps) == ["dump", "dumps"]
    assert by_name(comps, "dump")["complete"] == "mp"


def test_attribute_fuzzy(sith):
    comps = sith.complete("import json\njson.dps<|>\n", "--fuzzy")
    assert "dumps" in names(comps)
    assert "dump" not in names(comps)


def test_attribute_with_prefix_matching_keyword_has_no_keyword(sith):
    comps = sith.complete("'abc'.i<|>\n")
    got = names(comps)
    assert "index" in got
    assert not any(n in keyword.kwlist for n in got)
    _no_keywords(comps)
