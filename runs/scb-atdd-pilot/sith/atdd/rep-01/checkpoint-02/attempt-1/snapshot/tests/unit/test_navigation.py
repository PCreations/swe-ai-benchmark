import json
import os
import subprocess
import sys

SITH = os.path.join(os.path.dirname(__file__), "..", "..", "sith.py")


def nav(tmp_path, cmd, src, line, col, name="m.py"):
    p = tmp_path / name
    p.write_text(src, encoding="utf-8")
    proc = subprocess.run([sys.executable, SITH, cmd, str(p), str(line), str(col)],
                          capture_output=True)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)["definitions"]


def test_is_not_none_narrowing(tmp_path):
    src = "class A:\n    pass\nx = A() if input() else None\nif x is not None:\n    x\n"
    defs = nav(tmp_path, "infer", src, 5, 4)
    assert [d["full_name"] for d in defs] == ["m.A"]


def test_except_handler_name_is_instance(tmp_path):
    src = "try:\n    pass\nexcept ValueError as err:\n    err\n"
    defs = nav(tmp_path, "infer", src, 4, 4)
    assert defs[0]["full_name"] == "builtins.ValueError"
    assert defs[0]["type"] == "instance"


def test_goto_self_attribute(tmp_path):
    src = "class C:\n    def __init__(self):\n        self.val = 1\nC().val\n"
    d = nav(tmp_path, "goto", src, 4, 4)[0]
    assert (d["line"], d["column"], d["full_name"]) == (3, 13, "m.C.val")
    assert d["description"] == "self.val = 1"


def test_function_uses_global_defined_later(tmp_path):
    src = "def make():\n    return Later()\nclass Later:\n    pass\nmake()\n"
    defs = nav(tmp_path, "infer", src, 5, 0)
    assert defs[0]["name"] == "make"
    src2 = src + "r = make()\nr\n"
    defs = nav(tmp_path, "infer", src2, 7, 0)
    assert [d["full_name"] for d in defs] == ["m.Later"]


def test_goto_aliased_import(tmp_path):
    src = "import os.path as osp\nosp\n"
    d = nav(tmp_path, "goto", src, 2, 0)[0]
    assert (d["line"], d["column"]) == (1, 18)
