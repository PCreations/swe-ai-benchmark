"""Unit tests for tab-completion and password helpers (no terminal needed)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import pwd_manager  # noqa: E402


class FakeReadline:
    def __init__(self, line, begidx=0):
        self.line, self.begidx = line, begidx

    def get_line_buffer(self):
        return self.line

    def get_begidx(self):
        return self.begidx

    def get_endidx(self):
        return len(self.line)


def all_matches(complete):
    out, state = [], 0
    while (m := complete("", state)) is not None:
        out.append(m)
        state += 1
    return out


NAMES = ["Team Wiki @dev #7?", "Old Team Wiki @dev #9", "alphamail"]


@pytest.mark.parametrize("partial", ["Team W", "Team Wiki @dev #", "Team Wiki @dev #7"])
def test_completion_whole_line(monkeypatch, partial):
    monkeypatch.setattr(pwd_manager, "readline", FakeReadline(partial))
    assert all_matches(pwd_manager._make_completer(NAMES)) == ["Team Wiki @dev #7?"]


def test_completion_respects_word_start(monkeypatch):
    # If the line editor still splits words (e.g. at '#'), only the tail is replaced.
    line = "Team Wiki @dev #"
    monkeypatch.setattr(pwd_manager, "readline", FakeReadline(line, begidx=line.index("#")))
    assert all_matches(pwd_manager._make_completer(NAMES)) == ["#7?"]


def test_suggestions_differ():
    seen = [pwd_manager.suggest_password() for _ in range(20)]
    assert all(a != b for a, b in zip(seen, seen[1:]))


@pytest.mark.parametrize("partial", ["Team W", "Team Wiki @dev #", "Team Wiki @dev #7"])
def test_complete_text_full_line(partial):
    assert pwd_manager.complete_text(partial, NAMES)[0] == "Team Wiki @dev #7?"


def test_complete_text_ambiguous_extends_common_prefix():
    new, matches = pwd_manager.complete_text("a", ["abc@x", "abd #y", "z"])
    assert new == "ab" and matches == ["abc@x", "abd #y"]
