from conftest import goto, infer, names


def test_is_none_narrowing(sith):
    src = "def g(x=None):\n    if x is None:\n        return <|>x\n"
    assert [d["full_name"] for d in infer(sith, src)] == ["builtins.None"]


def test_is_not_none_removes_none(sith):
    src = (
        "import sys\nclass A:\n    pass\n"
        "v = A() if sys.argv else None\n"
        "if v is not None:\n    <|>v\n"
    )
    assert [(d["name"], d["type"]) for d in infer(sith, src)] == [("A", "instance")]


def test_early_exit_isinstance_narrowing(sith):
    src = (
        "class A:\n    def a_meth(self):\n        pass\n"
        "def h(p):\n    if not isinstance(p, A):\n        raise TypeError\n    p.<|>\n"
    )
    assert "a_meth" in names(sith.complete(src))


def test_call_arguments_flow_into_return(sith):
    src = "def ident(v):\n    return v\nr = ident('s')\n<|>r\n"
    assert [d["full_name"] for d in infer(sith, src)] == ["builtins.str"]


def test_self_referencing_assignment(sith):
    src = "x = 1\nx = x + 1.5\n<|>x\n"
    assert [d["full_name"] for d in infer(sith, src)] == ["builtins.float"]


def test_goto_on_definition_name_is_itself(sith):
    defs = goto(sith, "def f<|>oo():\n    pass\n")
    assert [(d["name"], d["line"], d["column"]) for d in defs] == [("foo", 1, 4)]


def test_goto_instance_attribute_assignment(sith):
    src = (
        "class Car:\n    def __init__(self):\n        self.speed = 1\n"
        "c = Car()\nc.<|>speed\n"
    )
    defs = goto(sith, src)
    assert [(d["name"], d["line"], d["column"]) for d in defs] == [("speed", 3, 13)]
