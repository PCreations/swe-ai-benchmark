"""Acceptance tests reproducing QA findings of checkpoint 2, QA round 2.

QA observations reproduced here:
  * "setup master key entries do not echo in tty": QA waits for the pattern
    'choose(?: a)? master key:\\s*$', i.e. the first hidden setup prompt itself
    reads "Choose a master key:" (a separate "Please choose a master key."
    sentence followed by a bare "Master key:" prompt does not match).
  * "multi result invalid selection returns to menu": QA's assertion
    ('gamma backup' not in ...) is evaluated on the whole session output,
    starting at the setup banner -- i.e. the marker QA uses to locate what
    happens after the invalid selection is absent. The program returns to
    the menu silently; an invalid selection must be reported to the user
    ("invalid ...") before the main menu is shown again.
"""
import re

import pytest

from conftest import MASTER

ANSI_RE = re.compile(r"\x1b(\[[0-9;?]*[A-Za-z]|c)")


def plain(text):
    return ANSI_RE.sub("", text).replace("\r", "")


# ---------------------------------------------------------------- setup prompt

def test_setup_prompt_reads_choose_a_master_key_and_is_hidden_in_tty(vault):
    pytest.importorskip("pty")
    from test_qa_round1 import PtySession

    secret = "ChooseHidden321"
    s = PtySession(vault.home)
    try:
        s.expect(r"welcome", timeout=15)
        s.expect(r"choose(?: a)? master key:\s*$", timeout=15)
        m = s.mark()
        s.send(secret)
        s.expect(r"(confirm|again|repeat|re-?enter)[^\n]*:\s*$", timeout=15)
        s.send(secret)
        s.expect(r"salt", timeout=30)
        assert secret not in s.buf[m:], s.buf
    finally:
        s.close()


def test_setup_prompt_reads_choose_a_master_key_piped(vault):
    r = vault.run([MASTER, MASTER, MASTER, "q"])
    assert not r.timed_out, r.output
    out = plain(r.output)
    assert re.search(r"choose(?: a)? master key:[ \t]*(confirm|$)", out, re.I | re.M), out


# ---------------------------------------------------------------- invalid selection

def test_multi_result_invalid_selection_reported_then_menu(vault):
    # Single process from setup to quit, like QA's scenario.
    lines = [MASTER, MASTER, MASTER]
    lines += vault.add_secret("alpha backup", "https://a.io", "ann", "p1", ["note-a"])
    lines += vault.add_secret("beta backup", "https://b.io", "ben", "p2", ["note-b"])
    lines += vault.add_secret("gamma backup", "https://g.io", "gus", "p3", ["note-g"])
    lines += vault.add_secret("delta", "https://d.io", "dan", "p4", ["note-d"])
    r = vault.run(lines + ["s", "backup", "99", "q"])
    assert not r.timed_out and r.returncode == 0, r.output
    out = re.sub(r"[ \t]+", " ", plain(r.output).lower())
    table_end = out.rfind("gamma backup")
    assert table_end >= 0, out
    after_table = out[table_end:]
    # the invalid choice is reported to the user ...
    assert "invalid" in after_table, after_table
    # ... and then the main menu is shown, without the search results
    final = out.split("invalid")[-1]
    assert "4 saved in the vault" in final, final
    assert "gamma backup" not in final, final
    assert "note-g" not in final, final
