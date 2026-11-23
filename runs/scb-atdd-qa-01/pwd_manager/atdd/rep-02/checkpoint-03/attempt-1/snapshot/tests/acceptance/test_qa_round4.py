"""Acceptance tests reproducing the QA failures of this checkpoint (QA round 1).

QA drives the edit flow by waiting for the edit menu prompt with the
pattern ``would like to edit|choose what``; the item view prompt must
advertise its edit/delete commands in the same "(x)word" style as the
main menu; and the setup prompt is awaited with ``choose(?: a)? master key:``.
"""
import re

from conftest import MASTER, add_cmds, vault_files
from test_qa_round1 import pty_app_factory  # noqa: F401  (fixture)
from test_categories_edit_delete import (FIELD_WORDS, DELETE_RX, _find_key, add_cats,
                                         find_delete, two)

EDIT_PROMPT = re.compile(r"would like to edit|choose what", re.I)
EDITED_RX = re.compile(r"updated|changed|modified|edited|success", re.I)
# QA round 2 of this checkpoint waits for r"\nmaster key:\s*$" instead of the
# round-1 r"choose(?: a)? master key:\s*$"; the specification fixes no
# wording, so either form is accepted here (see test_qa_round5.py).
SETUP_PROMPT = r"(?:\n|choose(?: a)? )master key:\s*$"
TARGETS = ("category", "name", "url", "login", "password", "notes")


def edit_menu_keys(app, query):
    """Open the edit menu; it must be prompted the way QA waits for it."""
    r = app.session(["s", query, "e"])
    m = EDIT_PROMPT.search(r.out)
    assert m, "edit prompt (%s) not found:\n%s" % (EDIT_PROMPT.pattern, r.out)
    # The choices are listed around the prompt (same line or just before it).
    start = find_delete(r.out[:m.start()], last=True)
    menu = r.out[start + 1 if start != -1 else 0:]
    keys = {f: _find_key(menu, f) for f in FIELD_WORDS}
    missing = [f for f in TARGETS if keys[f] is None]
    assert not missing, "edit choices %r not found in:\n%s" % (missing, r.out)
    keys["back"] = keys["back"] or "b"
    return keys


def after_edit_prompt(out):
    m = EDIT_PROMPT.search(out)
    assert m, out
    return out[m.end():]


def trailer(k):
    # Leave the edit menu (if still in it), the item view, then quit.
    return [k["back"], "b", "b", "q"]


# --------------------------------------------------------------------------
# Prompts
# --------------------------------------------------------------------------

def test_item_view_prompt_includes_edit_and_delete_commands(ready_app):
    two(ready_app)
    r = ready_app.session(["s", "alice", "b", "q"])
    assert re.search(r"\(e\)dit", r.out, re.I), r.out
    assert re.search(r"\(d\)elete", r.out, re.I), r.out


def test_edit_menu_lists_all_edit_targets(ready_app):
    two(ready_app)
    edit_menu_keys(ready_app, "alice")


# --------------------------------------------------------------------------
# Edit flows
# --------------------------------------------------------------------------

def test_edit_name_then_delete_secret(ready_app):
    two(ready_app)
    k = edit_menu_keys(ready_app, "alice")
    r = ready_app.session(["s", "alice", "e", k["name"], "GitHubRenamed", "d", "y", "q"])
    tail = after_edit_prompt(r.out)
    assert "GitHub" in tail and EDITED_RX.search(tail), r.out
    assert re.search(r"deleted|removed", tail, re.I), r.out
    assert "1 saved in the vault" in tail, r.out
    r = ready_app.session(["all", "b", "q"])
    assert "GitHubRenamed" not in r.out and "alice" not in r.out, r.out
    assert "GitLab" in r.out, r.out


def test_edit_name_mentions_previous_value(ready_app):
    two(ready_app)
    k = edit_menu_keys(ready_app, "alice")
    r = ready_app.session(["s", "alice", "e", k["name"], "Renamed"] + trailer(k))
    tail = after_edit_prompt(r.out)
    assert "GitHub" in tail and EDITED_RX.search(tail), r.out


def test_edit_url_shows_current_then_new_value(ready_app):
    two(ready_app)
    k = edit_menu_keys(ready_app, "alice")
    r = ready_app.session(["s", "alice", "e", k["url"], "new.github.com"] + trailer(k))
    tail = after_edit_prompt(r.out)
    assert "github.com" in tail and EDITED_RX.search(tail), r.out
    r = ready_app.session(["s", "alice", "b", "q"])
    assert re.search(r"GitHub\s+new\.github\.com\s+alice", r.out), r.out


def test_edit_login_shows_current_then_new_value(ready_app):
    two(ready_app)
    k = edit_menu_keys(ready_app, "alice")
    r = ready_app.session(["s", "alice", "e", k["login"], "alice2"] + trailer(k))
    tail = after_edit_prompt(r.out)
    assert "alice" in tail and EDITED_RX.search(tail), r.out
    r = ready_app.session(["s", "alice2", "b", "q"])
    assert re.search(r"GitHub\s+github\.com\s+alice2", r.out), r.out


def test_edit_url_login_and_notes_update_item_view(ready_app):
    two(ready_app)
    k = edit_menu_keys(ready_app, "alice")
    r = ready_app.session(["s", "alice",
                           "e", k["url"], "u2.example.com",
                           "e", k["login"], "carol",
                           "e", k["notes"], "fresh-note", ""] + ["b", "q"])
    assert len(EDITED_RX.findall(after_edit_prompt(r.out))) >= 3, r.out
    r = ready_app.session(["s", "carol", "b", "q"])
    assert re.search(r"GitHub\s+u2\.example\.com\s+carol", r.out), r.out
    assert "fresh-note" in r.out and "note-gh" not in r.out, r.out


def test_edit_password_from_blank_updates_value(ready_app):
    ready_app.session(add_cmds("Blank", "blank.example.com", "alice", "") + ["q"])
    k = edit_menu_keys(ready_app, "alice")
    r = ready_app.session(["s", "alice", "e", k["password"], "NewSecretPw99"] + trailer(k))
    assert EDITED_RX.search(after_edit_prompt(r.out)), r.out
    # The new password is shown on the next edit (current value display).
    r = ready_app.session(["s", "alice", "e", k["password"], "Other"] + trailer(k))
    assert "NewSecretPw99" in after_edit_prompt(r.out), r.out


def test_edit_notes_from_empty_saves_value(ready_app):
    ready_app.session(add_cmds("NoNotes", "nn.example.com", "alice", "pw") + ["q"])
    k = edit_menu_keys(ready_app, "alice")
    r = ready_app.session(["s", "alice", "e", k["notes"], "first", "second", ""] + trailer(k))
    assert EDITED_RX.search(after_edit_prompt(r.out)), r.out
    r = ready_app.session(["s", "alice", "b", "q"])
    assert re.search(r"first\s*\n\s*second", r.out), r.out


def test_edit_notes_over_fifteen_lines_truncates(ready_app):
    two(ready_app)
    k = edit_menu_keys(ready_app, "alice")
    lines = ["line-%02d" % i for i in range(1, 18)]
    r = ready_app.session(["s", "alice", "e", k["notes"]] + lines + [""] + trailer(k))
    assert EDITED_RX.search(after_edit_prompt(r.out)), r.out
    r = ready_app.session(["s", "alice", "b", "q"])
    assert "line-15" in r.out and "line-16" not in r.out, r.out
    assert "note-gh" not in r.out, r.out


def test_edit_category_with_no_categories_returns_to_edit_menu(ready_app):
    two(ready_app)
    k = edit_menu_keys(ready_app, "alice")
    r = ready_app.session(["s", "alice", "e", k["category"]] + trailer(k))
    tail = after_edit_prompt(r.out)
    assert "Empty!" in tail, r.out
    # Back at the edit prompt.
    assert EDIT_PROMPT.search(tail[tail.find("Empty!"):]), r.out
    r = ready_app.session(["all", "b", "q"])
    assert re.search(r"^\s*1\s+GitHub\s+github\.com\s+alice$", r.out, re.M), r.out


def test_category_table_precedes_edit_category_id_prompt(ready_app):
    ready_app.session(add_cats("Work")
                      + ["a", "", "GitHub", "github.com", "alice", "pw", "", "q"])
    k = edit_menu_keys(ready_app, "alice")
    r = ready_app.session(["s", "alice", "e", k["category"], "1"] + trailer(k))
    tail = after_edit_prompt(r.out)
    m = re.search(r"^\s*1\s+Work\s*$", tail, re.M)
    assert m, r.out
    assert re.match(r"\s*[^\n]*ID[^\n]*:", tail[m.end():], re.I), r.out
    assert EDITED_RX.search(tail[m.end():]), r.out
    r = ready_app.session(["all", "b", "q"])
    assert re.search(r"^\s*1\s+Work\s+GitHub\s+github\.com\s+alice$", r.out, re.M), r.out


def test_edit_persists_across_restart(ready_app):
    two(ready_app)
    k = edit_menu_keys(ready_app, "alice")
    ready_app.session(["s", "alice", "e", k["name"], "GitHubPersisted"] + trailer(k))
    r = ready_app.session(["all", "b", "q"])
    assert re.search(r"^\s*1\s+GitHubPersisted\s+github\.com\s+alice$", r.out, re.M), r.out


# --------------------------------------------------------------------------
# Terminal checks (need a pseudo-terminal)
# --------------------------------------------------------------------------

def test_edit_password_hidden_in_terminal_after_edit_prompt(app, pty_app_factory):
    app.setup()
    two(app)
    k = edit_menu_keys(app, "alice")
    p = pty_app_factory(app.home)
    p.expect(r"master key:\s*$", flags=re.I | re.M)
    p.send(MASTER)
    p.expect(r"saved in the vault")
    pos = p.mark()
    p.send("s")
    p.send("alice")
    p.expect_after(pos, DELETE_RX.pattern, flags=re.I)
    pos = p.mark()
    p.send("e")
    p.expect_after(pos, EDIT_PROMPT.pattern, flags=re.I)
    pos = p.mark()
    p.send(k["password"])
    p.expect_after(pos, r"password[^\n]*:\s*$", flags=re.I | re.M)
    pos2 = p.mark()
    p.send("TtyEditedPw4321Q")
    p.expect_after(pos2, EDITED_RX.pattern, flags=re.I)
    assert "TtyEditedPw4321Q" not in p.buf[pos2:], p.buf
    for line in trailer(k):
        p.send(line)
    p.wait_exit()


def test_setup_choose_master_key_prompt_in_tty_without_echo(app, pty_app_factory):
    p = pty_app_factory(app.home)
    p.expect(SETUP_PROMPT, flags=re.I)
    pos = p.mark()
    p.send(MASTER)
    p.expect_after(pos, r"(repeat|confirm|again)[^\n]*:\s*$", flags=re.I | re.M)
    pos2 = p.mark()
    p.send(MASTER)
    p.expect_after(pos2, r"master key:\s*$", flags=re.I | re.M)
    assert MASTER not in p.buf[pos:], p.buf
    assert vault_files(app.home)
    pos3 = p.mark()
    p.send(MASTER)
    p.expect_after(pos3, r"0 saved in the vault")
    p.send("q")
    p.wait_exit()
