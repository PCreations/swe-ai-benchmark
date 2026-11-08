"""Unit tests for the Tab-completion line editor and helpers (no pty needed)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import pwd_manager as pm  # noqa: E402

NAME_A = "team @work #ops? main"
NAME_B = "zz team @work #ops? m"


def type_keys(editor, keys):
    echoed = "".join(editor.feed(ch) for ch in keys)
    return echoed


@pytest.mark.parametrize("partial", ["team @w", "team @work #ops? m", "team"])
def test_completes_names_with_special_characters(partial):
    ed = pm.LineEditor("> ", [NAME_A, NAME_B])
    echoed = type_keys(ed, partial + "\t\r")
    assert ed.done
    assert ed.buf == NAME_A
    assert echoed == NAME_A + "\n"


@pytest.mark.parametrize(
    "partial, full",
    [("alice.s", "alice.smith@corp.example"), ("ops team #", "ops team #1@corp?")],
)
def test_completes_logins(partial, full):
    ed = pm.LineEditor("Login: ", ["alice.smith@corp.example", "ops team #1@corp?", ""])
    type_keys(ed, partial + "\t\r")
    assert ed.buf == full


def test_ambiguous_completion_extends_common_prefix_then_lists():
    ed = pm.LineEditor("> ", ["abc-one", "abc-two"])
    assert type_keys(ed, "a\t") == "a" + "bc-"
    listing = ed.feed("\t")
    assert "abc-one" in listing and "abc-two" in listing
    assert ed.buf == "abc-"


def test_no_match_keeps_text_and_backspace_edits():
    ed = pm.LineEditor("> ", ["alpha"])
    type_keys(ed, "zz\t\x7f\r")
    assert ed.buf == "z"


def test_case_insensitive_fallback():
    ed = pm.LineEditor("> ", ["GitHub"])
    type_keys(ed, "git\t")
    assert ed.buf == "GitHub"


def test_suggestions_differ_consecutively():
    seen = [pm.generate_password() for _ in range(3)]
    assert len(set(seen)) == 3
    assert all(len(p) == pm.SUGGEST_LENGTH for p in seen)


def test_mask_never_matches_password_length():
    for n in range(1, 40):
        assert len(pm.password_mask("x" * n)) != n
