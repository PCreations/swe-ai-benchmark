"""Acceptance tests reproducing QA round 2 (this checkpoint) failures.

QA's checkpoint-1 regression "setup master key entries do not echo in tty"
waits, in a pseudo-terminal, for the setup prompt with the exact pattern
r"\nmaster key:\s*$" -- i.e. the prompt text "master key:" starting its own
line, at the end of the output so far. The current "Choose a master key: "
prompt never matches, so QA times out right after the welcome message.

QA round 3 of this checkpoint reverted to r"choose(?: a)? master key:\s*$"
(see test_qa_round6.py). Both patterns are anchored at the end of the output,
so no prompt can satisfy both; the specification fixes no wording, so these
tests accept either form and test_qa_round6.py pins QA's latest pattern.
"""
import re

from conftest import MASTER, vault_files
from test_qa_round1 import pty_app_factory  # noqa: F401  (fixture)

QA_SETUP_PROMPT = r"(?:\n|choose(?: a)? )master key:\s*$"


def test_setup_master_key_entries_do_not_echo_in_tty_qa_pattern(app, pty_app_factory):
    p = pty_app_factory(app.home)
    p.expect(r"welcome", flags=re.I)
    p.expect(QA_SETUP_PROMPT, flags=re.I)
    pos = p.mark()
    p.send(MASTER)
    p.expect_after(pos, r"(repeat|confirm|again)[^\n]*:\s*$", flags=re.I | re.M)
    pos2 = p.mark()
    p.send(MASTER)
    # Setup completes, then the unlock prompt appears.
    p.expect_after(pos2, r"master key:\s*$", flags=re.I | re.M)
    assert MASTER not in p.buf[pos:], p.buf
    assert vault_files(app.home)
    pos3 = p.mark()
    p.send(MASTER)
    p.expect_after(pos3, r"0 saved in the vault")
    assert MASTER not in p.buf[pos3:], p.buf
    p.send("q")
    p.wait_exit()


def test_setup_master_key_prompt_starts_own_line_piped(app):
    r = app.run([MASTER, MASTER, MASTER, "q"])
    assert not r.timed_out, r.out
    welcome = re.search(r"welcome", r.out, re.I)
    assert welcome, r.out
    # The first prompt after the welcome text is "master key:" on its own line
    # or "choose (a) master key:" (QA's latest pattern, see test_qa_round6.py).
    assert re.search(r"(?:\n|choose(?: a)? )master key:", r.out[welcome.end():],
                     re.I), r.out
    assert vault_files(app.home)
    assert "0 saved in the vault" in r.out, r.out
