"""Acceptance tests reproducing QA round 4 findings (checkpoint 2, QA round 1).

QA observations reproduced here:
  * the edit menu prompt is worded "... would like to edit" / "choose what ..."
    (QA waits for the pattern 'would like to edit|choose what');
  * the item view and the edit menu advertise their commands in the same
    parenthesised-letter style as the main menu, e.g. "(e)dit", "(d)elete",
    "(c)ategory", "n(o)tes";
  * the first setup prompt is a line of its own reading "Master key:"
    (QA waits for '\\nmaster key:\\s*$');
  * after an invalid multi-result selection the menu is redrawn on a screen
    cleared with the "cursor home, erase to end of screen" idiom ESC[H ESC[J.
"""
import re

import pytest

from conftest import MASTER

ANSI_RE = re.compile(r"\x1b(\[[0-9;?]*[A-Za-z]|c)")
EDIT_PROMPT_RE = re.compile(r"would like to edit|choose what", re.I)
HOME_ERASE_SEQ = "\x1b[H\x1b[J"


def plain(text):
    return ANSI_RE.sub("", text).replace("\r", "")


def ok(r):
    assert not r.timed_out, r.output
    assert r.returncode == 0, r.output


def paren_option(text, word):
    """True when `word` is advertised with one parenthesised letter group,
    e.g. '(e)dit', 'n(o)tes', '(url)'."""
    for m in re.finditer(r"(\w*)\((\w+)\)(\w*)", text):
        if (m.group(1) + m.group(2) + m.group(3)).lower() == word.lower():
            return True
    return False


@pytest.fixture
def secret_vault(ready_vault):
    v = ready_vault
    r = v.session(v.add_secret("OldNameXyz", "https://old.example", "olduser",
                               "oldpw", ["note-marker-1"]) + ["q"])
    ok(r)
    assert "1 saved in the vault" in r.output
    return v


def after_item_view(r):
    out = plain(r.output)
    idx = out.find("note-marker-1")
    assert idx >= 0, out
    return out[idx + len("note-marker-1"):]


# ---------------------------------------------------------------- item view

def test_item_view_prompt_advertises_edit_and_delete(secret_vault):
    r = secret_vault.session(["s", "OldNameXyz", "b", "q"])
    ok(r)
    tail = after_item_view(r)
    assert paren_option(tail, "edit"), tail
    assert paren_option(tail, "delete"), tail


# ---------------------------------------------------------------- edit menu

def test_edit_menu_prompt_asks_what_to_edit(secret_vault):
    # EOF after "e": the edit menu is displayed, then the program quits
    r = secret_vault.session(["s", "OldNameXyz", "e"])
    assert not r.timed_out, r.output
    tail = after_item_view(r)
    assert EDIT_PROMPT_RE.search(tail), tail


def test_edit_menu_lists_all_targets_with_parenthesised_keys(secret_vault):
    r = secret_vault.session(["s", "OldNameXyz", "e"])
    assert not r.timed_out, r.output
    tail = after_item_view(r)
    for word in ("category", "name", "url", "login", "password", "notes"):
        assert paren_option(tail, word), (word, tail)
    assert any(paren_option(tail, w) for w in ("back", "return", "cancel")), tail


def _edit_keys(tail):
    keys = {}
    for word in ("category", "name", "url", "login", "password", "notes", "back"):
        for m in re.finditer(r"(\w*)\((\w+)\)(\w*)", tail):
            if (m.group(1) + m.group(2) + m.group(3)).lower() == word:
                keys[word] = m.group(2).lower()
    return keys


def test_edit_name_flow_after_what_to_edit_prompt_then_delete(secret_vault):
    v = secret_vault
    probe = v.session(["s", "OldNameXyz", "e"])
    tail = after_item_view(probe)
    assert EDIT_PROMPT_RE.search(tail), tail
    keys = _edit_keys(tail)
    assert "name" in keys, tail
    r = v.session(["s", "OldNameXyz", "e", keys["name"], "NewNameAbc",
                   "d", "y", "q"])
    ok(r)
    out = after_item_view(r)
    m = EDIT_PROMPT_RE.search(out)
    assert m, out
    assert "OldNameXyz" in out[m.end():], out  # previous value shown
    assert "0 saved in the vault" in out, out


def test_edit_category_without_categories_returns_to_what_to_edit_prompt(secret_vault):
    v = secret_vault
    probe = v.session(["s", "OldNameXyz", "e"])
    tail = after_item_view(probe)
    keys = _edit_keys(tail)
    assert "category" in keys and "back" in keys, tail
    r = v.session(["s", "OldNameXyz", "e", keys["category"], keys["back"], "b", "q"])
    ok(r)
    out = after_item_view(r)
    prompts = EDIT_PROMPT_RE.findall(out)
    assert len(prompts) >= 2, out  # edit prompt shown again after "Empty!"
    first = EDIT_PROMPT_RE.search(out)
    assert "Empty!" in out[first.end():], out


# ---------------------------------------------------------------- setup prompt

def test_setup_first_prompt_is_master_key_line_piped(vault):
    r = vault.run(["SetupKey1234", "SetupKey1234", "SetupKey1234", "q"])
    assert not r.timed_out, r.output
    out = plain(r.output)
    # QA round 2 (checkpoint 2) waits for 'choose(?: a)? master key:\s*$'; the
    # "Choose a master key:" wording is therefore accepted as well.
    assert re.search(r"(^|\n)(choose(?: a)? )?master key:", out, re.I), out


def test_setup_master_key_line_hidden_in_tty(vault):
    pytest.importorskip("pty")
    from test_qa_round1 import PtySession

    secret = "TtySetupKey77"
    s = PtySession(vault.home)
    try:
        s.expect(r"welcome")
        s.expect(r"\n(?:choose(?: a)? )?master key:\s*$", timeout=15)
        m = s.mark()
        s.send(secret)
        s.expect(r"(confirm|again|repeat|re-?enter)[^\n]*:\s*$", timeout=15)
        s.send(secret)
        s.expect(r"salt", timeout=30)
        assert secret not in s.buf[m:], s.buf
    finally:
        s.close()


# ---------------------------------------------------------------- clear screen

def test_multi_result_invalid_selection_menu_cleared_with_home_erase(ready_vault):
    v = ready_vault
    lines = []
    lines += v.add_secret("alpha backup", "https://a.io", "ann", "p1", ["note-a"])
    lines += v.add_secret("beta backup", "https://b.io", "ben", "p2", ["note-b"])
    lines += v.add_secret("gamma backup", "https://g.io", "gus", "p3", ["note-g"])
    lines += v.add_secret("delta", "https://d.io", "dan", "p4", ["note-d"])
    r = v.session(lines + ["s", "backup", "99", "q"])
    ok(r)
    assert "gamma backup" in r.output.lower()
    assert HOME_ERASE_SEQ in r.output, repr(r.output[-300:])
    final = plain(r.output.split(HOME_ERASE_SEQ)[-1]).lower()
    assert "4 saved in the vault" in final, repr(final)
    assert "gamma backup" not in final, repr(final)
    assert "welcome" not in final, repr(final)
