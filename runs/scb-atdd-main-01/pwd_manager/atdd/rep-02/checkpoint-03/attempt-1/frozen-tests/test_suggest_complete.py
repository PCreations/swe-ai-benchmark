"""Acceptance tests for password suggestions and tab completion (checkpoint 3).

Contract chosen for unspecified details:
  * The suggestion is printed on its own line (containing "suggest" or
    "generated password") right before the password prompt; it needs no
    extra input.
  * Tab completion uses the terminal line editor when stdin is a terminal;
    the tests drive the program through a pseudo-terminal.
"""
import re
import sys

import pytest

from conftest import out_of
from interact import PtyLive, base_env, unlock_pty

SUGGEST = re.compile(r"(?i)suggest|generated password")

pytestmark_pty = pytest.mark.skipif(sys.platform == "win32", reason="needs a pty")


def suggestion_lines(out):
    return [ln for ln in out.splitlines() if SUGGEST.search(ln)]


def assert_suggestion_before_prompt(out, after_marker, prompt_word):
    lines = out.splitlines()
    start = max(i for i, ln in enumerate(lines) if after_marker in ln)
    rest = lines[start:]
    sug = [i for i, ln in enumerate(rest) if SUGGEST.search(ln)]
    assert sug, out
    following = [ln for ln in rest[sug[0] + 1:]
                 if prompt_word.lower() in ln.lower() and not SUGGEST.search(ln)]
    assert following, f"no password prompt after suggestion:\n{out}"


# ------------------------------------------------------------- suggestions

def test_add_shows_suggestion_before_password_prompt(vault):
    res = vault.session(vault.add_input("sugsite", "s.example", "sug", "MyOwnPw-111") + "q\n")
    out = out_of(res)
    assert res.returncode == 0
    assert_suggestion_before_prompt(out, "Login:", "Password")
    assert "saved" in out.lower()


def test_typed_password_is_stored_not_suggestion(vault):
    vault.session(vault.add_input("sugsite", "s.example", "sug", "MyOwnPw-111") + "q\n")
    out = out_of(vault.session("s\nsugsite\no\nb\nq\n"))
    assert "MyOwnPw-111" in out


def test_edit_password_shows_suggestion(vault):
    vault.session(vault.add_input("site", "u.example", "lg", "OldPw-1") + "q\n")
    res = vault.session("s\nsite\ne\n5\nBrandNewPw777\nb\nq\n")
    out = out_of(res)
    assert res.returncode == 0
    assert_suggestion_before_prompt(out, "Current password", "New password")
    out2 = out_of(vault.session("s\nsite\no\nb\nq\n"))
    assert "BrandNewPw777" in out2


def test_consecutive_suggestions_differ(vault):
    cmds = (vault.add_input("one", "1.example", "l1", "pw1")
            + vault.add_input("two", "2.example", "l2", "pw2")
            + vault.add_input("three", "3.example", "l3", "pw3")
            + "s\none\ne\n5\nnewpw\nb\nq\n")
    out = out_of(vault.session(cmds))
    lines = suggestion_lines(out)
    assert len(lines) >= 4, out
    for a, b in zip(lines, lines[1:]):
        assert a != b, lines


# ------------------------------------------------------------- tab completion

def add_all(vault, entries):
    cmds = "".join(vault.add_input(*e) for e in entries) + "q\n"
    res = vault.session(cmds)
    assert res.returncode == 0, out_of(res)


ENTRIES = [
    ("My bank @ home #1?", "https://bank1.example", "ann lee#7@corp?", "pw1"),
    ("My bag", "https://bag.example", "bob", "pw2"),
    ("Box@home #2?", "https://boxhome.example", "carl", "pw3"),
    ("Box@work", "https://boxwork.example", "dora", "pw4"),
]


def complete_search(vault, partial, full, url):
    p = PtyLive(base_env(vault.home), vault.home)
    try:
        unlock_pty(p)
        p.send("s\n")
        p.expect(r"(?i)search query")
        mark = p.mark()
        p.send(partial + "\t")
        p.expect(re.escape(full[len(partial):]), timeout=10, start=mark)
        p.send("\n")
        p.expect(re.escape(url), timeout=15, start=mark)
        p.send("b\n")
        p.expect(r"saved in the vault", timeout=10, start=mark)
        p.send("q\n")
    finally:
        p.close()


@pytestmark_pty
def test_search_completion_with_spaces_and_symbols(vault):
    add_all(vault, ENTRIES)
    complete_search(vault, "My ban", "My bank @ home #1?", "bank1.example")


@pytestmark_pty
def test_search_completion_partial_containing_special_chars(vault):
    add_all(vault, ENTRIES)
    complete_search(vault, "Box@home #", "Box@home #2?", "boxhome.example")


@pytestmark_pty
def test_search_completion_partial_with_at_sign(vault):
    add_all(vault, ENTRIES)
    complete_search(vault, "Box@w", "Box@work", "boxwork.example")


@pytestmark_pty
def test_login_completion_during_add(vault):
    add_all(vault, ENTRIES)
    p = PtyLive(base_env(vault.home), vault.home)
    try:
        unlock_pty(p)
        p.send("a\n")
        p.expect(r"Name:")
        p.send("newsite\n")
        p.expect(r"URL:")
        p.send("https://new.example\n")
        m = p.expect(r"Login:")
        mark = m.end()
        p.send("ann l\t")
        p.expect(re.escape("ee#7@corp?"), timeout=10, start=mark)
        p.send("\n")
        p.expect(r"Password:", start=mark)
        p.send("NewSitePw\n")
        p.expect(r"Notes", start=mark)
        p.send("\n")
        p.expect(r"saved in the vault", start=mark)
        p.send("q\n")
    finally:
        p.close()
    out = out_of(vault.session("s\nnewsite\nb\nq\n"))
    rows = [ln for ln in out.splitlines() if "|" in ln and "newsite" in ln]
    assert rows and "ann lee#7@corp?" in rows[0], out
