"""Acceptance tests reproducing QA round 2 findings."""
import re

import pytest

from conftest import MASTER

pytest.importorskip("pty")
from test_qa_round1 import PtySession  # noqa: E402

ANSI_RE = re.compile(r"\x1b(\[[0-9;?]*[A-Za-z]|c)")
# The canonical "clear" sequence (what `clear` emits on xterm-like terminals):
# cursor home followed by erase display.
CLEAR_SEQ = "\x1b[H\x1b[2J"

HEADER_RE = re.compile(r"^\s*Item\s+Category\s+Name\s+URL\s+Login\s*$", re.M)


def plain(text):
    return ANSI_RE.sub("", text).replace("\r", "")


@pytest.fixture
def pty_factory(vault):
    sessions = []

    def factory():
        s = PtySession(vault.home)
        sessions.append(s)
        return s

    yield factory
    for s in sessions:
        s.close()


# ---------------------------------------------------------------- table format

def test_list_table_is_plain_whitespace_columns_in_order(ready_vault):
    v = ready_vault
    lines = v.add_secret("Header Check", "https://hdr.example.com", "hdr-user", "pw")
    r = v.session(lines + ["all", "b", "q"])
    assert not r.timed_out and r.returncode == 0, r.output
    out = plain(r.output)
    # header line: the five column titles, whitespace separated, nothing else
    assert HEADER_RE.search(out) is not None, out
    row = re.search(
        r"^\s*1\s+Header Check\s+https://hdr\.example\.com\s+hdr-user$", out, re.M)
    assert row is not None, out


def test_ids_continue_auto_incrementing_after_vault_restart(ready_vault):
    v = ready_vault
    r1 = v.session(v.add_secret("Persisted First Entry", "https://persist-one.example.com",
                                "persist-one", "pw1") + ["q"])
    assert not r1.timed_out and r1.returncode == 0, r1.output
    r2 = v.session(v.add_secret("Persisted Second Entry", "https://persist-two.example.com",
                                "persist-two", "pw2") + ["all", "b", "q"])
    assert not r2.timed_out and r2.returncode == 0, r2.output
    out = plain(r2.output)
    assert "2 saved in the vault" in out
    assert re.search(r"^\s*1\s+Persisted First Entry\s+https://persist-one\.example\.com"
                     r"\s+persist-one$", out, re.M), out
    assert re.search(r"^\s*2\s+Persisted Second Entry\s+https://persist-two\.example\.com"
                     r"\s+persist-two$", out, re.M), out


# ---------------------------------------------------------------- clear screen

def test_multi_result_invalid_selection_returns_to_cleared_menu(ready_vault):
    v = ready_vault
    lines = []
    lines += v.add_secret("alpha backup", "https://a.io", "ann", "p1", ["note-a"])
    lines += v.add_secret("beta backup", "https://b.io", "ben", "p2", ["note-b"])
    lines += v.add_secret("gamma backup", "https://g.io", "gus", "p3", ["note-g"])
    lines += v.add_secret("delta", "https://d.io", "dan", "p4", ["note-d"])
    r = v.session(lines + ["s", "backup", "99", "q"])
    assert not r.timed_out and r.returncode == 0, r.output
    assert "gamma backup" in r.output.lower()
    # The menu must be redrawn on a screen cleared with the standard
    # home + erase sequence; what follows the last clear is only the menu.
    assert CLEAR_SEQ in r.output, repr(r.output[-300:])
    final = plain(r.output.split(CLEAR_SEQ)[-1]).lower()
    assert "4 saved in the vault" in final, repr(final)
    assert "gamma backup" not in final, repr(final)
    assert "welcome" not in final, repr(final)


# ---------------------------------------------------------------- tty setup prompt

def test_setup_master_key_prompt_on_own_line_and_hidden_in_tty(vault, pty_factory):
    secret = "TtySetupKey77"
    s = pty_factory()
    s.expect(r"welcome")
    # the first setup prompt starts its own line and asks for a master key
    # (the spec says the user is asked to *choose* a master key, so a
    # "Choose a master key:" wording is accepted too -- see QA round 3)
    s.expect(r"\n(?:choose(?: a)? )?master key:\s*$", timeout=15)
    m = s.mark()
    s.send(secret)
    s.expect(r"(confirm|again|repeat|re-?enter)[^\n]*:\s*$", timeout=15)
    s.send(secret)
    s.expect(r"salt", timeout=30)
    assert secret not in s.buf[m:], s.buf
