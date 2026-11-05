import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import pwd_manager as pm  # noqa: E402


class FakeRL:
    def __init__(self, line, begidx):
        self.line, self.beg = line, begidx

    def get_line_buffer(self):
        return self.line

    def get_begidx(self):
        return self.beg

    def get_endidx(self):
        return len(self.line)


def all_matches(comp, text):
    out, i = [], 0
    while (m := comp(text, i)) is not None:
        out.append(m)
        i += 1
    return out


OPTIONS = ["Zeta acc@x #9?", "Other thing", "Bank of #1 @home?"]


def test_completer_whole_line():
    comp = pm.make_completer(OPTIONS, FakeRL("Zeta acc@x #", 0))
    assert all_matches(comp, "Zeta acc@x #") == ["Zeta acc@x #9?"]


def test_completer_with_word_delimiters():
    # readline split the word at the last '#'
    line = "Zeta acc@x #"
    comp = pm.make_completer(OPTIONS, FakeRL(line, line.rindex("#") + 1))
    assert all_matches(comp, "") == ["9?"]
    line = "Bank o"
    comp = pm.make_completer(OPTIONS, FakeRL(line, 5))
    assert all_matches(comp, "o") == ["of #1 @home?"]


def test_suggestions_are_random_and_strong():
    a, b = pm.suggest_password(), pm.suggest_password()
    assert a != b and len(a) == pm.SUGGEST_LENGTH
    assert any(c.isdigit() for c in a) and any(not c.isalnum() for c in a)
