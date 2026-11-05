"""Unit tests for helpers that the pty-based acceptance tests exercise end to end."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pwd_manager as pm  # noqa: E402

NAMES = {"My Bank @ home #1?", "Decoy", "Other"}


@pytest.mark.parametrize("line,text", [
    ("My B", "My B"),            # no word splitting (delims cleared)
    ("My B", "B"),               # GNU-style split on spaces
    ("My Bank @ h", "h"),
    ("My Bank @ home #", ""),    # split right after a delimiter
    ("My Bank @ home #", "#"),
])
def test_completion_returns_replacement_for_word(line, text):
    matches = pm.complete_suffixes(NAMES, line, text)
    assert len(matches) == 1
    assert line[:len(line) - len(text)] + matches[0] == "My Bank @ home #1?"


def test_completion_no_match_and_multiple():
    assert pm.complete_suffixes(NAMES, "Zzz", "Zzz") == []
    assert pm.complete_suffixes({"alice.a", "alice.b"}, "alice.", "alice.") == \
        ["alice.a", "alice.b"]


def test_suggestions_are_strong_and_fresh(capsys, monkeypatch):
    monkeypatch.setattr(pm, "read_hidden", lambda prompt: "typed")
    seen = []
    for _ in range(3):
        assert pm.read_password("Password: ") == "typed"
        line = [l for l in capsys.readouterr().out.splitlines() if "Suggested" in l][0]
        seen.append(line.split(": ", 1)[1])
    assert seen[0] != seen[1] != seen[2]
    assert all(len(s) == pm.SUGGESTION_LENGTH for s in seen)


@pytest.mark.parametrize("pw", ["x", "12345678", "a" * 16, "b" * 40])
def test_reveal_mask_hides_length(capsys, monkeypatch, pw):
    monkeypatch.setattr(pm.time, "sleep", lambda s: None)
    pm.reveal_password({"password": pw}, delay=0)
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "Password: " + pw
    mask = out[-1].split(": ", 1)[1]
    assert set(mask) == {"*"} and len(mask) != len(pw)


def test_clear_only_when_unchanged(monkeypatch):
    board = {"v": "secret"}

    def run(cmd, data=None):
        if cmd == ["paste"]:
            return board["v"]
        board["v"] = data or ""
        return ""

    monkeypatch.setattr(pm, "_clipboard_commands", lambda: (["copy"], ["paste"], None))
    monkeypatch.setattr(pm, "_run_clip", run)
    board["v"] = "other"
    assert pm.clipboard_clear_if_unchanged("secret") is False
    assert board["v"] == "other"
    board["v"] = "secret"
    assert pm.clipboard_clear_if_unchanged("secret") is True
    assert board["v"] == ""
