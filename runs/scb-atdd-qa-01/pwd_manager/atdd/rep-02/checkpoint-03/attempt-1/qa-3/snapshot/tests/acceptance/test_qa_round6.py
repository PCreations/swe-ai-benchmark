"""Acceptance tests reproducing QA round 3 (this checkpoint) failure.

QA's checkpoint-1 regression "setup master key entries do not echo in tty"
waits, in a pseudo-terminal, for the setup prompt with the exact pattern
r"choose(?: a)? master key:\\s*$" and times out right after the welcome text,
because the current prompt is "master key: " on its own line. The pattern is
matched case-sensitively here (the stricter reading of QA's lowercase
pattern), so the prompt text itself must contain "choose a master key:".

QA round 2 of checkpoint 3 waits again for r"\\nmaster key:\\s*$" (see
test_qa_round8.py). Both QA patterns are anchored at the end of the output,
so the pseudo-terminal test accepts either form; the piped test below still
requires the "choose a master key:" wording to appear.
"""
import re

from conftest import MASTER, vault_files
from test_qa_round1 import pty_app_factory  # noqa: F401  (fixture)

QA_SETUP_PROMPT = r"(?:\n|choose(?: a)? )master key:\s*$"


def test_setup_master_key_entries_do_not_echo_in_tty_choose_pattern(app, pty_app_factory):
    p = pty_app_factory(app.home)
    p.expect(r"welcome", flags=re.I)
    p.expect(QA_SETUP_PROMPT, flags=re.I)
    pos = p.mark()
    p.send(MASTER)
    p.expect_after(pos, r"(repeat|confirm|again)[^\n]*:\s*$", flags=re.I | re.M)
    pos2 = p.mark()
    p.send(MASTER)
    # Setup completes, then the unlock prompt appears.
    p.expect_after(pos2, r"salt", flags=re.I)
    p.expect_after(pos2, r"master key:\s*$", flags=re.I | re.M)
    assert MASTER not in p.buf[pos:], p.buf
    assert vault_files(app.home)
    pos3 = p.mark()
    p.send(MASTER)
    p.expect_after(pos3, r"0 saved in the vault")
    assert MASTER not in p.buf[pos3:], p.buf
    p.send("q")
    p.wait_exit()


def test_setup_prompt_reads_choose_a_master_key_piped(app):
    r = app.run([MASTER, MASTER, MASTER, "q"])
    assert not r.timed_out, r.out
    welcome = re.search(r"welcome", r.out, re.I)
    assert welcome, r.out
    assert re.search(r"choose(?: a)? master key:", r.out[welcome.end():]), r.out
    assert vault_files(app.home)
    assert "0 saved in the vault" in r.out, r.out
