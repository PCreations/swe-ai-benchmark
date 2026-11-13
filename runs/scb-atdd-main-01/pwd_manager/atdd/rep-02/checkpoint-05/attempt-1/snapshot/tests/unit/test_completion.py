import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pwd_manager as m  # noqa: E402

NAMES = ["My bank @ home #1?", "My bag", "Box@home #2?", "Box@work"]


def test_unique_completion_with_special_chars():
    assert m.complete_line("My ban", NAMES)[0] == "My bank @ home #1?"
    assert m.complete_line("Box@home #", NAMES)[0] == "Box@home #2?"
    assert m.complete_line("Box@w", NAMES)[0] == "Box@work"


def test_ambiguous_completes_common_prefix():
    new, matches = m.complete_line("My", NAMES)
    assert new == "My ba" and len(matches) == 2


def test_no_match_keeps_buffer():
    assert m.complete_line("zzz", NAMES) == ("zzz", [])


def test_suggestions_differ():
    a = m.generate_password()
    assert len(a) == m.SUGGEST_LENGTH and a != m.generate_password()
