"""Unit tests for the tab-completion helpers (no terminal needed)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pwd_manager as pm  # noqa: E402

NAMES = ["Zeta #1 @home? x", "Other", "My Bank #2"]


class FakeReadline:
    def __init__(self, buf):
        self.buf = buf

    def get_line_buffer(self):
        return self.buf

    def get_endidx(self):
        return len(self.buf)


def matches(line, text):
    comp = pm.Completion.__new__(pm.Completion)
    comp.candidates = NAMES
    comp.readline = FakeReadline(line)
    out, i = [], 0
    while (m := comp._complete(text, i)) is not None:
        out.append(m)
        i += 1
    return out


def test_whole_line_completion_with_special_chars():
    assert matches("Zeta #1 @h", "Zeta #1 @h") == ["Zeta #1 @home? x"]


def test_word_split_completion_returns_remaining_part():
    assert matches("Zeta #1 @h", "h") == ["home? x"]
    assert matches("My Ba", "Ba") == ["Bank #2"]


def test_resolve_completed_strips_editing_artifacts():
    assert pm.resolve_completed("Zeta\\ #1\\ @home\\?\\ x ", NAMES) == "Zeta #1 @home? x"
    assert pm.resolve_completed("My Bank #2 ", NAMES) == "My Bank #2"
    assert pm.resolve_completed("free text ", NAMES) == "free text "


def test_consecutive_suggestions_differ():
    a, b = pm.suggest_password(), pm.suggest_password()
    assert a != b and len(a) == pm.SUGGESTION_LENGTH
