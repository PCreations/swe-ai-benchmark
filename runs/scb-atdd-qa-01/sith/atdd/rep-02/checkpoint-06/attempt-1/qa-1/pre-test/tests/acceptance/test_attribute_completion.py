import keyword


def _no_keywords(res):
    assert not [c for c in res.completions if c["type"] == "keyword"]


def test_module_attributes_with_prefix(complete):
    res = complete("import os\nos.pat")
    assert "path" in res.names
    assert res.get("path")["complete"] == "h"
    assert all(n.lower().startswith("pat") for n in res.names)


def test_module_attributes_empty_prefix_public_only(complete):
    res = complete("import os\nos.")
    names = res.names
    assert "path" in names
    assert "getcwd" in names
    assert not [n for n in names if n.startswith("_")]
    _no_keywords(res)
    assert res.get("getcwd")["complete"] == "getcwd"


def test_module_attribute_no_keywords_even_if_matching(complete):
    res = complete("import os\nos.i")
    _no_keywords(res)
    for n in res.names:
        assert not keyword.iskeyword(n)


def test_class_attributes_include_inherited(complete):
    src = (
        "class Base:\n"
        "    base_attr = 1\n"
        "    def base_method(self):\n"
        "        pass\n"
        "\n"
        "class Child(Base):\n"
        "    child_attr = 2\n"
        "    def child_method(self):\n"
        "        pass\n"
        "\n"
        "Child."
    )
    res = complete(src)
    for n in ("base_attr", "base_method", "child_attr", "child_method"):
        assert n in res.names
    _no_keywords(res)
    assert res.get("child_method")["type"] == "function"


def test_class_attribute_prefix_filter(complete):
    src = (
        "class Thing:\n"
        "    def run_fast(self):\n"
        "        pass\n"
        "    def run_slow(self):\n"
        "        pass\n"
        "    def stop(self):\n"
        "        pass\n"
        "\n"
        "Thing.ru"
    )
    res = complete(src)
    assert res.names == ["run_fast", "run_slow"]
    assert res.get("run_fast")["complete"] == "n_fast"


def test_instance_attributes_include_init_assignments(complete):
    src = (
        "class Point:\n"
        "    dims = 2\n"
        "    def __init__(self, x, y):\n"
        "        self.xcoord = x\n"
        "        self.ycoord = y\n"
        "    def norm(self):\n"
        "        return 0\n"
        "\n"
        "p = Point(1, 2)\n"
        "p."
    )
    res = complete(src)
    for n in ("xcoord", "ycoord", "norm", "dims"):
        assert n in res.names
    _no_keywords(res)


def test_instance_attributes_prefix_and_inheritance(complete):
    src = (
        "class Animal:\n"
        "    def speak_loud(self):\n"
        "        pass\n"
        "\n"
        "class Dog(Animal):\n"
        "    def __init__(self):\n"
        "        self.speed_val = 3\n"
        "    def speak_soft(self):\n"
        "        pass\n"
        "\n"
        "rex = Dog()\n"
        "rex.spe"
    )
    res = complete(src)
    assert res.names == ["speak_loud", "speak_soft", "speed_val"]


def test_class_attribute_ordering_public_before_private(complete):
    src = (
        "class K:\n"
        "    def _helper(self):\n"
        "        pass\n"
        "    def public(self):\n"
        "        pass\n"
        "\n"
        "K."
    )
    res = complete(src)
    names = res.names
    assert names.index("public") < names.index("_helper")


def test_string_literal_attributes(complete):
    res = complete("'hello'.upp")
    assert res.names == ["upper"]
    assert res.get("upper")["complete"] == "er"


def test_string_variable_attributes(complete):
    res = complete("s = 'hello'\ns.startsw")
    assert res.names == ["startswith"]


def test_list_literal_attributes(complete):
    res = complete("[1, 2].app")
    assert res.names == ["append"]


def test_dict_literal_attributes(complete):
    res = complete("d = {'a': 1}\nd.ke")
    assert res.names == ["keys"]


def test_set_literal_attributes(complete):
    res = complete("s = {1, 2}\ns.ad")
    assert res.names == ["add"]


def test_attribute_case_insensitive_prefix(complete):
    res = complete("'x'.UPP")
    assert res.names == ["upper"]
    assert res.get("upper")["complete"] == "er"


def test_attribute_fuzzy(complete):
    res = complete("'x'.sw", fuzzy=True)
    assert "startswith" in res.names
    assert "swapcase" in res.names
    res_plain = complete("'x'.sw")
    assert "startswith" not in res_plain.names
    assert "swapcase" in res_plain.names
