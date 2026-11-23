"""Acceptance tests reproducing QA round 2 failures."""
import re

from conftest import MASTER, vault_files
from test_qa_round1 import pty_app_factory  # noqa: F401  (fixture)


def test_setup_confirm_prompt_in_tty_and_entries_do_not_echo(app, pty_app_factory):
    # QA drives setup through a terminal and waits for a confirmation
    # prompt ending in "confirm master key:".
    p = pty_app_factory(app.home)
    p.expect(r"master key:\s*$", flags=re.I | re.M)
    pos = p.mark()
    p.send(MASTER)
    p.expect_after(pos, r"confirm master key:\s*$", flags=re.I | re.M)
    pos2 = p.mark()
    p.send(MASTER)
    # Setup finishes, then the unlock prompt appears.
    p.expect_after(pos2, r"master key:\s*$", flags=re.I | re.M)
    assert MASTER not in p.buf[pos:], p.buf
    assert vault_files(app.home)
    pos3 = p.mark()
    p.send(MASTER)
    p.expect_after(pos3, r"0 saved in the vault")
    assert MASTER not in p.buf[pos3:], p.buf
    p.send("q")
    p.wait_exit()


def test_setup_asks_to_confirm_master_key_piped(app):
    # Same prompt wording requirement, verified without a terminal.
    r = app.run([MASTER, MASTER, MASTER, "q"])
    assert not r.timed_out, r.out
    assert re.search(r"confirm master key:", r.out, re.I), r.out
    assert vault_files(app.home)
    assert "0 saved in the vault" in r.out, r.out
