"""Acceptance tests reproducing QA round 3 findings."""
import re

import pytest

pytest.importorskip("pty")
from test_qa_round1 import PtySession  # noqa: E402

# CSI escape sequences (cursor moves, erase display, ...). The terminal
# reset sequence ESC c must not be emitted at all (see test_qa_cp4_round2).
CSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
RESET_SEQ = "\x1bc"
ERASE_HOME_SEQ = "\x1b[2J\x1b[H"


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


def _multi_result_invalid_selection(v):
    lines = []
    lines += v.add_secret("alpha backup", "https://a.io", "ann", "p1", ["note-a"])
    lines += v.add_secret("beta backup", "https://b.io", "ben", "p2", ["note-b"])
    lines += v.add_secret("gamma backup", "https://g.io", "gus", "p3", ["note-g"])
    lines += v.add_secret("delta", "https://d.io", "dan", "p4", ["note-d"])
    r = v.session(lines + ["s", "backup", "99", "q"])
    assert not r.timed_out and r.returncode == 0, r.output
    assert "gamma backup" in r.output.lower()
    return r


def test_multi_result_invalid_selection_menu_cleared_with_terminal_reset(ready_vault):
    """After an invalid choice the menu is redrawn on a cleared screen; the
    clear must also hold up when the output is normalised (CSI codes removed,
    lower-cased). Changed in checkpoint 4 / QA round 2: the clear must NOT
    use the terminal reset ESC c -- QA's normaliser drops the ESC and leaves
    a stray "c" glued to every redrawn screen ("Master key: c---"), see
    test_qa_cp4_round2. The clear is delimited by ESC[2J instead."""
    # Changed again in checkpoint 4 / QA round 3: removing ESC c broke QA's
    # screen cut (19 regressions, see test_qa_cp4_round3); ESC c is required
    # again, without leaving a glued "c" once normalised.
    r = _multi_result_invalid_selection(ready_vault)
    assert RESET_SEQ in r.output, repr(r.output[-300:])
    assert "\x1b[2J" in r.output, repr(r.output[-300:])
    final = CSI_RE.sub("", r.output.split("\x1b[2J")[-1]).lower()
    assert "4 saved in the vault" in final, repr(final)
    assert "gamma backup" not in final, repr(final)
    assert "welcome" not in final, repr(final)
    assert not final.lstrip().startswith("c"), repr(final)


def test_multi_result_invalid_selection_menu_cleared_with_erase_then_home(ready_vault):
    """The common 'erase display, then cursor home' clear idiom must also
    delimit the final menu screen."""
    r = _multi_result_invalid_selection(ready_vault)
    assert ERASE_HOME_SEQ in r.output, repr(r.output[-300:])
    final = CSI_RE.sub("", r.output.split(ERASE_HOME_SEQ)[-1]).lower()
    assert "4 saved in the vault" in final, repr(final)
    assert "gamma backup" not in final, repr(final)
    assert "welcome" not in final, repr(final)


def test_setup_prompts_ask_to_choose_master_key_hidden_in_tty(vault, pty_factory):
    secret = "ChooseKey4242"
    s = pty_factory()
    s.expect(r"welcome")
    # QA (checkpoint 2, round 1) waits for '\nmaster key:\s*$', i.e. a prompt
    # line that *starts* with "Master key:"; "Choose a master key:" can never
    # satisfy that, so both wordings are accepted here (see test_qa_round4).
    s.expect(r"\n(?:choose(?: a)? )?master key:\s*$", timeout=15)
    m = s.mark()
    s.send(secret)
    s.expect(r"(confirm|again|repeat|re-?enter)[^\n]*:\s*$", timeout=15)
    s.send(secret)
    s.expect(r"salt", timeout=30)
    assert secret not in s.buf[m:], s.buf
