"""Acceptance tests reproducing QA findings of checkpoint 2, QA round 3.

QA observations reproduced here:
  * "edit name then delete secret: Missing edit option for name." -- QA could
    not find the key to type for the name field in the edit menu. The menu
    advertises it as "(n)ame", where the key is glued to the word; QA's
    parser expects a key that stands on its own before the field label,
    e.g. "[n] name", "(n) name", "n) name", "n. name", "n - name" or
    "1) name".
  * "setup master key entries do not echo in tty": QA, in the session that
    performs the first-run setup, waits for the pattern '\\nmaster key:\\s*$',
    i.e. a prompt line that *starts* with "Master key:". The first setup
    prompt must read "Choose a master key:" (QA round 2), so the line QA waits
    for is the unlock prompt that follows the setup ("Enter master key:"
    does not match).
  * "multi result invalid selection returns to menu": QA's 'gamma backup' not
    in ... check is evaluated on the whole session output, i.e. the marker
    QA uses to find the end of the result table is missing. The selection
    prompt shown under the result table must ask for an "item ID" (the table
    column holding the IDs is "Item"); everything after the last such prompt
    is the invalid-selection notice and the main menu.
"""
import re

import pytest

from conftest import MASTER

ANSI_RE = re.compile(r"\x1b(\[[0-9;?]*[A-Za-z]|c)")
EDIT_PROMPT_RE = re.compile(r"would like to edit|choose what", re.I)


def plain(text):
    return ANSI_RE.sub("", text).replace("\r", "")


def ok(r):
    assert not r.timed_out, r.output
    assert r.returncode == 0, r.output


def standalone_key(text, word):
    """Key advertised separately before `word`: '[n] name', '(n) name',
    'n) name', 'n. name', 'n - name', 'n: name', '1) name'."""
    rx = re.compile(
        r"(?:^|[\s,|])(?:\[(\w+)\]|\((\w+)\)|(\w+)[).:]|(\w+)\s+-)\s*%s\b" % re.escape(word),
        re.I | re.M,
    )
    m = rx.search(text)
    if not m:
        return None
    return next(g for g in m.groups() if g)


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


# ---------------------------------------------------------------- edit name + delete

def test_edit_menu_advertises_name_key_standalone(secret_vault):
    r = secret_vault.session(["s", "OldNameXyz", "e"])
    assert not r.timed_out, r.output
    tail = after_item_view(r)
    m = EDIT_PROMPT_RE.search(tail)
    assert m, tail
    for word in ("category", "name", "url", "login", "password", "notes"):
        assert standalone_key(tail, word), ("Missing edit option for %s" % word, tail)


def test_edit_name_then_delete_secret(secret_vault):
    v = secret_vault
    probe = v.session(["s", "OldNameXyz", "e"])
    assert not probe.timed_out, probe.output
    tail = after_item_view(probe)
    key = standalone_key(tail, "name")
    assert key, ("Missing edit option for name", tail)
    r = v.session(["s", "OldNameXyz", "e", key, "NewNameAbc", "d", "y", "q"])
    ok(r)
    out = after_item_view(r)
    assert "OldNameXyz" in out, out  # current value shown before editing
    assert re.search(r"updated|changed|renamed|saved", out, re.I), out
    assert "NewNameAbc" in out, out
    assert re.search(r"deleted|removed", out, re.I), out
    assert "0 saved in the vault" in out, out


# ---------------------------------------------------------------- setup + unlock in tty

def test_setup_then_unlock_master_key_line_hidden_in_tty(vault):
    pytest.importorskip("pty")
    from test_qa_round1 import PtySession

    secret = "TtySetupKey88"
    s = PtySession(vault.home)
    try:
        s.expect(r"welcome", timeout=15)
        s.expect(r"choose(?: a)? master key:\s*$", timeout=15)
        m = s.mark()
        s.send(secret)
        s.expect(r"(confirm|again|repeat|re-?enter)[^\n]*:\s*$", timeout=15)
        s.send(secret)
        s.expect(r"salt", timeout=30)
        s.expect(r"\nmaster key:\s*$", timeout=15)
        s.send(secret)
        s.expect(r"saved in the vault", timeout=30)
        assert secret not in s.buf[m:], s.buf
        s.send("q")
    finally:
        s.close()


# ---------------------------------------------------------------- multi-result invalid selection

def test_multi_result_invalid_selection_after_item_id_prompt(vault):
    lines = [MASTER, MASTER, MASTER]
    lines += vault.add_secret("alpha backup", "https://a.io", "ann", "p1", ["note-a"])
    lines += vault.add_secret("beta backup", "https://b.io", "ben", "p2", ["note-b"])
    lines += vault.add_secret("gamma backup", "https://g.io", "gus", "p3", ["note-g"])
    lines += vault.add_secret("delta", "https://d.io", "dan", "p4", ["note-d"])
    r = vault.run(lines + ["s", "backup", "99", "q"])
    assert not r.timed_out and r.returncode == 0, r.output
    out = re.sub(r"[ \t]+", " ", plain(r.output).lower())
    assert "gamma backup" in out, out  # the result table was shown
    assert "item id" in out, out
    final = out.rpartition("item id")[2]
    assert "invalid" in final, final
    assert "4 saved in the vault" in final, final
    assert "gamma backup" not in final, final
    assert "note-g" not in final, final
