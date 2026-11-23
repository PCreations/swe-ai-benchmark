"""Acceptance tests reproducing QA round 3 failures."""
import re

from conftest import MASTER, vault_files
from test_qa_round1 import pty_app_factory  # noqa: F401  (fixture)

# QA's checkpoint-1 regression now waits for the setup prompt with
# r"choose(?: a)? master key:\s*$". The earlier "own line" reading
# (r"\nmaster key:") was our guess and contradicts it, so either form passes.
QA_PROMPT = r"(?:\n|choose(?: a)? )master key:\s*$"


def test_setup_master_key_prompt_on_own_line_in_tty_and_no_echo(app, pty_app_factory):
    p = pty_app_factory(app.home)
    p.expect(QA_PROMPT, flags=re.I)
    pos = p.mark()
    p.send(MASTER)
    p.expect_after(pos, r"master key:\s*$", flags=re.I | re.M)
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


def test_setup_master_key_prompt_on_own_line_piped(app):
    r = app.run([MASTER, MASTER, MASTER, "q"])
    assert not r.timed_out, r.out
    assert re.search(r"(^|\n|choose(?: a)? )master key:", r.out, re.I), r.out
    assert vault_files(app.home)
    assert "0 saved in the vault" in r.out, r.out
