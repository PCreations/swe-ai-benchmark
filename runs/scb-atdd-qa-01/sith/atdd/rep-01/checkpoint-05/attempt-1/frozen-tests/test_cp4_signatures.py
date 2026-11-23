"""Checkpoint 4: `signatures` subcommand."""
from _cp4_helpers import make, locate, signatures

FUNC = '''\
def calc(a, b: int, c=1, d: int=2, *args, **kwargs) -> int:
    """Compute things."""
    return a


def plain(x, y):
    return x


def star(a, *rest):
    pass


def kw(a, **opts):
    pass
'''


def _sig_at(tmp_path, call_line_src, token, occurrence=0, offset=0,
            extra=""):
    make(tmp_path, {"m.py": FUNC + extra + call_line_src + "\n"})
    path = tmp_path / "m.py"
    line = len(path.read_text().rstrip("\n").split("\n"))
    col = locate(path, line, token, occurrence, offset)
    return signatures(tmp_path, "m.py", line, col)


def test_signature_full_rendering(tmp_path):
    sigs = _sig_at(tmp_path, "calc(1, 2)", "1")
    assert len(sigs) == 1
    s = sigs[0]
    assert s["name"] == "calc"
    assert s["params"] == ["a", "b: int", "c=1", "d: int=2", "*args",
                           "**kwargs"]
    assert s["description"] == \
        "def calc(a, b: int, c=1, d: int=2, *args, **kwargs) -> int"
    assert s["docstring"] == "Compute things."
    assert s["index"] == 0


def test_signature_index_right_after_open_paren(tmp_path):
    sigs = _sig_at(tmp_path, "plain()", "(", offset=1)
    assert len(sigs) == 1
    assert sigs[0]["index"] == 0


def test_signature_index_second_positional(tmp_path):
    sigs = _sig_at(tmp_path, "plain(10, 20)", "20")
    assert [s["index"] for s in sigs] == [1]


def test_signature_no_return_annotation_and_no_docstring(tmp_path):
    sigs = _sig_at(tmp_path, "plain(10, 20)", "10")
    s = sigs[0]
    assert s["name"] == "plain"
    assert s["params"] == ["x", "y"]
    assert s["description"] == "def plain(x, y)"
    assert s["docstring"] == ""


def test_signature_keyword_argument_maps_to_declared_param(tmp_path):
    sigs = _sig_at(tmp_path, "calc(1, c=5)", "5")
    assert sigs[0]["index"] == 2


def test_signature_keyword_argument_out_of_order(tmp_path):
    sigs = _sig_at(tmp_path, "plain(y=1, x=2)", "1")
    assert sigs[0]["index"] == 1


def test_signature_extra_positional_maps_to_star_args(tmp_path):
    sigs = _sig_at(tmp_path, "star(1, 2, 3)", "3")
    assert sigs[0]["params"] == ["a", "*rest"]
    assert sigs[0]["index"] == 1


def test_signature_extra_positional_without_star_args_is_null(tmp_path):
    sigs = _sig_at(tmp_path, "plain(1, 2, 3)", "3")
    assert len(sigs) == 1
    assert sigs[0]["index"] is None


def test_signature_unknown_keyword_maps_to_kwargs(tmp_path):
    sigs = _sig_at(tmp_path, "kw(1, zzz=4)", "4")
    assert sigs[0]["params"] == ["a", "**opts"]
    assert sigs[0]["index"] == 1


def test_signature_unknown_keyword_without_kwargs_is_null(tmp_path):
    sigs = _sig_at(tmp_path, "plain(1, zzz=4)", "4")
    assert sigs[0]["index"] is None


def test_signature_known_keyword_beside_kwargs(tmp_path):
    sigs = _sig_at(tmp_path, "calc(1, 2, d=7)", "7")
    assert sigs[0]["index"] == 3


def test_signature_outside_call_is_empty(tmp_path):
    make(tmp_path, {"m.py": FUNC + "value = 3\nvalue\n"})
    assert (tmp_path / "m.py").read_text().split("\n")[16] == "value"
    sigs = signatures(tmp_path, "m.py", 17, 2)
    assert sigs == []


def test_signature_on_function_name_before_paren_is_empty(tmp_path):
    make(tmp_path, {"m.py": FUNC + "plain(1, 2)\n"})
    assert (tmp_path / "m.py").read_text().split("\n")[15] == "plain(1, 2)"
    sigs = signatures(tmp_path, "m.py", 16, 2)
    assert sigs == []


def test_signature_after_closing_paren_is_empty(tmp_path):
    make(tmp_path, {"m.py": FUNC + "x = plain(1, 2)\n"})
    path = tmp_path / "m.py"
    col = len("x = plain(1, 2)")
    assert path.read_text().split("\n")[15] == "x = plain(1, 2)"
    assert signatures(tmp_path, "m.py", 16, col) == []


def test_signature_method_excludes_self(tmp_path):
    make(tmp_path, {"m.py": '''\
class Box:
    def put(self, item, count: int=1) -> bool:
        """Put an item."""
        return True


b = Box()
b.put("x", 2)
'''})
    path = tmp_path / "m.py"
    col = locate(path, 8, "2")
    sigs = signatures(tmp_path, "m.py", 8, col)
    assert len(sigs) == 1
    s = sigs[0]
    assert s["name"] == "put"
    assert s["params"] == ["item", "count: int=1"]
    assert s["description"] == "def put(item, count: int=1) -> bool"
    assert s["docstring"] == "Put an item."
    assert s["index"] == 1


def test_signature_class_call_uses_init(tmp_path):
    make(tmp_path, {"m.py": '''\
class Point:
    def __init__(self, x, y=0):
        self.x = x
        self.y = y


p = Point(1, 2)
'''})
    path = tmp_path / "m.py"
    col = locate(path, 7, "1")
    sigs = signatures(tmp_path, "m.py", 7, col)
    assert len(sigs) == 1
    assert sigs[0]["name"] == "Point"
    assert sigs[0]["params"] == ["x", "y=0"]
    assert sigs[0]["index"] == 0


def test_signature_nested_call_uses_innermost(tmp_path):
    sigs = _sig_at(tmp_path, "plain(star(1, 2), 3)", "2")
    assert len(sigs) == 1
    assert sigs[0]["name"] == "star"
    assert sigs[0]["index"] == 1


def test_signature_outer_call_after_nested_call(tmp_path):
    sigs = _sig_at(tmp_path, "plain(star(1, 2), 3)", "3")
    assert len(sigs) == 1
    assert sigs[0]["name"] == "plain"
    assert sigs[0]["index"] == 1


def test_signature_multiple_candidates_sorted_by_line(tmp_path):
    make(tmp_path, {"m.py": '''\
import random

if random.random() > 0.5:
    def pick(a, b):
        pass
else:
    def pick(a, b, c):
        pass

pick(1, 2)
'''})
    path = tmp_path / "m.py"
    col = locate(path, 10, "1")
    sigs = signatures(tmp_path, "m.py", 10, col)
    assert [s["params"] for s in sigs] == [["a", "b"], ["a", "b", "c"]]
    assert [s["index"] for s in sigs] == [0, 0]


def test_signature_imported_function_project(tmp_path):
    make(tmp_path, {
        "lib/__init__.py": "",
        "lib/tools.py": '''\
def join(sep: str, *parts: str) -> str:
    """Join parts."""
    return sep
''',
        "app.py": "from lib.tools import join\njoin('-', 'a', 'b')\n",
    })
    path = tmp_path / "app.py"
    col = locate(path, 2, "'b'")
    sigs = signatures(tmp_path, "app.py", 2, col, project=tmp_path)
    assert len(sigs) == 1
    s = sigs[0]
    assert s["name"] == "join"
    assert s["params"] == ["sep: str", "*parts: str"]
    assert s["description"] == "def join(sep: str, *parts: str) -> str"
    assert s["docstring"] == "Join parts."
    assert s["index"] == 1


def test_signature_kwargs_annotation(tmp_path):
    make(tmp_path, {"m.py": '''\
def conf(**values: int):
    pass

conf(a=1)
'''})
    path = tmp_path / "m.py"
    col = locate(path, 4, "1")
    sigs = signatures(tmp_path, "m.py", 4, col)
    assert sigs[0]["params"] == ["**values: int"]
    assert sigs[0]["description"] == "def conf(**values: int)"
    assert sigs[0]["index"] == 0


def test_signature_overloads_listed_in_line_order(tmp_path):
    make(tmp_path, {"m.py": '''\
from typing import overload


@overload
def conv(x: int) -> int: ...
@overload
def conv(x: str) -> str: ...
def conv(x):
    return x


conv(1)
'''})
    col = locate(tmp_path / "m.py", 12, "1")
    sigs = signatures(tmp_path, "m.py", 12, col)
    assert [s["description"] for s in sigs] == [
        "def conv(x: int) -> int", "def conv(x: str) -> str"]
    assert [s["index"] for s in sigs] == [0, 0]


def test_signature_multiline_call_keyword_only(tmp_path):
    make(tmp_path, {"m.py": '''\
def opt(a, *, flag=False):
    pass


opt(
    1,
    flag=True)
'''})
    col = locate(tmp_path / "m.py", 7, "True")
    sigs = signatures(tmp_path, "m.py", 7, col)
    assert len(sigs) == 1
    assert sigs[0]["params"] == ["a", "*", "flag=False"]
    assert sigs[0]["index"] == 2
