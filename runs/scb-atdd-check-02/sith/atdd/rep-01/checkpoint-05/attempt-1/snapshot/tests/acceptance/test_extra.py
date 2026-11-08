from conftest import names


def test_self_attributes_inside_method(comp):
    src = (
        "class A:\n"
        "    def __init__(self):\n"
        "        self.val = 'x'\n"
        "    def m(self):\n"
        "        self.v"
    )
    assert names(comp.complete_at_end(src)) == ["val"]


def test_unclosed_bracket_does_not_capture_following_lines(comp):
    src = "def f(x):\n\nx = (1,\nfoo = [1]\nfoo.ap"
    assert names(comp.complete_at_end(src)) == ["append"]
