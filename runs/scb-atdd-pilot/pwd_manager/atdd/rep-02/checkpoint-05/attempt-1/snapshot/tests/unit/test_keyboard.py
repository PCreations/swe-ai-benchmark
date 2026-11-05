import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import pwd_manager as pm  # noqa: E402

NAMES = ["Work Mail @acme #2?", "Work Mail @other", "Old Work Mail @acme #1?"]


class FakeReadline:
    def __init__(self, line):
        self.line = line

    def get_line_buffer(self):
        return self.line

    def get_endidx(self):
        return len(self.line)


def all_matches(complete, text):
    out, state = [], 0
    while True:
        m = complete(text, state)
        if m is None:
            return out
        out.append(m)
        state += 1


def test_completer_whole_line_without_readline(monkeypatch):
    monkeypatch.setattr(pm, "get_readline", lambda: None)
    comp = pm.make_completer(NAMES)
    assert all_matches(comp, "Work Mail @a") == ["Work Mail @acme #2?"]
    assert all_matches(comp, "Wor") == ["Work Mail @acme #2?", "Work Mail @other"]


def test_completer_handles_word_split_by_readline(monkeypatch):
    # readline implementations that still split on spaces pass only "@a"
    monkeypatch.setattr(pm, "get_readline", lambda: FakeReadline("Work Mail @a"))
    comp = pm.make_completer(NAMES)
    assert all_matches(comp, "@a") == ["@acme #2?"]


def test_mask_never_matches_length():
    for n in range(1, 40):
        pw = "x" * n
        assert len(pm.mask_for(pw)) != n


def test_suggestions_differ_consecutively():
    seen = [pm.generate_password() for _ in range(50)]
    assert all(a != b for a, b in zip(seen, seen[1:]))


def test_copy_empty_value_does_not_touch_clipboard(monkeypatch, capsys):
    called = []
    monkeypatch.setattr(pm, "clipboard_copy", lambda t: called.append(t))
    pm.copy_action({"login": "", "password": "", "url": ""}, "p")
    assert "nothing to copy" in capsys.readouterr().out.lower()
    assert called == []


def test_clear_leaves_changed_clipboard(monkeypatch):
    monkeypatch.setattr(pm, "clipboard_paste", lambda: "other")
    monkeypatch.setattr(pm, "clipboard_copy", lambda t: (_ for _ in ()).throw(AssertionError))
    assert pm.clipboard_clear_if_unchanged("secret") is False
