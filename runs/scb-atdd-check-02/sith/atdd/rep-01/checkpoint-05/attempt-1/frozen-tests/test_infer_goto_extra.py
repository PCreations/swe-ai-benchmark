from test_infer_goto import goto, infer, full_names


def test_infer_is_not_none_narrowing(tmp_path):
    src = (
        "def f(flag):\n"
        "    v = None\n"
        "    if flag:\n"
        "        v = 'a'\n"
        "    if v is not None:\n"
        "        v\n"
    )
    assert full_names(infer(tmp_path, src, "v")) == ["builtins.str"]


def test_infer_early_return_excludes_none(tmp_path):
    src = (
        "def f(flag):\n"
        "    v = None\n"
        "    if flag:\n"
        "        v = 1\n"
        "    if v is None:\n"
        "        return\n"
        "    v\n"
    )
    assert full_names(infer(tmp_path, src, "v")) == ["builtins.int"]


def test_infer_reassignment_uses_latest(tmp_path):
    src = "x = 1\nx = 'a'\nx\n"
    assert full_names(infer(tmp_path, src, "x")) == ["builtins.str"]


def test_infer_property_value(tmp_path):
    src = (
        "class C:\n"
        "    @property\n"
        "    def size(self):\n"
        "        return 3\n"
        "C().size\n"
    )
    assert full_names(infer(tmp_path, src, "size")) == ["builtins.int"]


def test_goto_aliased_import_column(tmp_path):
    src = "import os.path as osp\nosp\n"
    defs = goto(tmp_path, src, "osp")
    assert [(d["line"], d["column"], d["description"]) for d in defs] == [
        (1, 18, "import os.path as osp")]
