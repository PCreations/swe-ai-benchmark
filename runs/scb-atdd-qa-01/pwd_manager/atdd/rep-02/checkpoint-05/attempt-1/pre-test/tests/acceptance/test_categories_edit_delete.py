"""Acceptance tests for checkpoint 2: categories, editing and deleting secrets."""
import re

import pytest

from conftest import MASTER, add_cmds
from test_qa_round1 import pty_app_factory, _setup_via_pty, MENU_HINT  # noqa: F401

YN_RX = re.compile(r"\[\s*y\s*/\s*n\s*\]", re.I)
DELETED_RX = re.compile(r"deleted|removed", re.I)
EDITED_RX = re.compile(r"updated|changed|modified|edited|success", re.I)
CAT_ADDED_RX = re.compile(r"added|created|category[^\n]*saved|saved[^\n]*category", re.I)
CAT_RENAMED_RX = re.compile(r"renamed|updated|changed", re.I)


DELETE_RX = re.compile(r"\(?d\)?elete", re.I)


def find_delete(out, last=False):
    """Position of the item view's delete command ("delete" or "(d)elete")."""
    ms = list(DELETE_RX.finditer(out))
    if not ms:
        return -1
    return (ms[-1] if last else ms[0]).start()


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def add_with_cat(cat_id, name, url, login, password, notes=()):
    """Add a secret when at least one category exists (category asked first)."""
    return ["a", cat_id, name, url, login, password] + list(notes) + [""]


def add_cats(*names):
    cmds = ["cat"]
    for n in names:
        cmds += ["a", n]
    return cmds + ["b"]


def row_for(out, name):
    """Last listing line containing the given secret name."""
    rows = [l for l in out.splitlines() if re.search(r"(^|\s)%s(\s|$)" % re.escape(name), l)]
    assert rows, out
    return rows[-1]


FIELD_WORDS = {
    "category": r"categor(?:y|ies)",
    "name": r"name",
    "url": r"url",
    "login": r"login",
    "password": r"password",
    "notes": r"notes?",
    "back": r"back|cancel|return|exit|done|nothing",
}


def _find_key(text, field):
    word = FIELD_WORDS[field]
    # Inline marker, e.g. "(n)ame", "n(o)tes", "[u]rl".
    for m in re.finditer(r"(\w*)[\[(](\w+)[\])](\w*)", text):
        if re.fullmatch(word, (m.group(1) + m.group(2) + m.group(3)), re.I):
            return m.group(2).lower()
    pats = [
        r"[\[(]\s*(\w+)\s*[\])]\s*[-:=]?\s*(?:%s)\b" % word,   # [n] name, (1) Name
        r"(?:^|\s)(\w{1,3})\s*[).:\-=]\s*(?:%s)\b" % word,      # 1) name, n - name
        r"\b(?:%s)\s*[\[(]\s*(\w+)\s*[\])]" % word,             # name (n)
    ]
    for p in pats:
        m = re.search(p, text, re.I | re.M)
        if m:
            return m.group(1).lower()
    return None


def edit_keys(app, item_query):
    """Open the edit menu of a secret and discover the key of each choice."""
    r = app.session(["s", item_query, "e"])
    out = r.out
    # The edit menu is printed after the item view prompt (which lists delete).
    idx = find_delete(out, last=True)
    assert idx != -1, "item view does not offer delete:\n" + out
    tail = out[idx:]
    nl = tail.find("\n")
    tail = tail[nl + 1:] if nl != -1 else ""
    keys = {f: _find_key(tail, f) for f in FIELD_WORDS}
    missing = [f for f in ("category", "name", "url", "login", "password", "notes")
               if keys[f] is None]
    assert not missing, "edit menu choices not found %r in:\n%s" % (missing, out)
    if keys["back"] is None:
        keys["back"] = "b"
    return keys


# --------------------------------------------------------------------------
# Category management
# --------------------------------------------------------------------------

def test_category_menu_prompt_and_empty(ready_app):
    r = ready_app.session(["cat", "b", "q"])
    low = r.out.lower()
    for words in ("add category", "rename category", "delete category"):
        assert words in low, r.out
    assert "Empty!" in r.out
    assert r.out.count("0 saved in the vault") >= 2, r.out
    assert r.returncode == 0


def test_category_screen_clears_terminal(ready_app):
    r = ready_app.session(["cat", "b", "q"])
    idx = r.out.lower().find("add category")
    assert idx != -1, r.out
    menu_idx = r.out.find("0 saved in the vault")
    assert "\033[2J" in r.out[menu_idx:idx], r.out


def test_add_category_confirms_and_lists_with_ids(ready_app):
    r = ready_app.session(["cat", "a", "Alpha", "a", "Beta", "b", "q"])
    assert CAT_ADDED_RX.search(r.out), r.out
    r = ready_app.session(["cat", "b", "q"])
    assert "Empty!" not in r.out
    a, b = row_for(r.out, "Alpha"), row_for(r.out, "Beta")
    assert re.search(r"(^|\D)1(\D|$)", a), a
    assert re.search(r"(^|\D)2(\D|$)", b), b


def test_rename_category_by_id(ready_app):
    ready_app.session(add_cats("Alpha", "Beta") + ["q"])
    r = ready_app.session(["cat", "r", "2", "Gamma", "b", "q"])
    assert CAT_RENAMED_RX.search(r.out), r.out
    r = ready_app.session(["cat", "b", "q"])
    assert "Gamma" in r.out and "Alpha" in r.out
    assert "Beta" not in r.out
    assert re.search(r"(^|\D)2(\D|$)", row_for(r.out, "Gamma"))


def test_rename_shows_category_table_before_id_prompt(ready_app):
    ready_app.session(add_cats("Alpha") + ["q"])
    r = ready_app.session(["cat", "r", "1", "Omega", "b", "q"])
    # After the category menu prompt answered with "r", Alpha is listed again
    # before the program asks for the new name.
    first_prompt = r.out.lower().find("rename category")
    assert first_prompt != -1, r.out
    after = r.out[first_prompt:]
    nl = after.find("\n")
    assert "Alpha" in after[nl:], r.out


def test_delete_unused_category_confirm_yes(ready_app):
    ready_app.session(add_cats("Alpha", "Beta") + ["q"])
    r = ready_app.session(["cat", "d", "1", "y", "b", "q"])
    assert YN_RX.search(r.out), r.out
    r = ready_app.session(["cat", "b", "q"])
    assert "Alpha" not in r.out
    assert "Beta" in r.out


def test_delete_category_default_is_no(ready_app):
    ready_app.session(add_cats("Alpha") + ["q"])
    r = ready_app.session(["cat", "d", "1", "", "b", "q"])
    assert YN_RX.search(r.out), r.out
    r = ready_app.session(["cat", "b", "q"])
    assert "Alpha" in r.out


def test_delete_category_answer_no_keeps_it(ready_app):
    ready_app.session(add_cats("Alpha") + ["q"])
    ready_app.session(["cat", "d", "1", "n", "b", "q"])
    r = ready_app.session(["cat", "b", "q"])
    assert "Alpha" in r.out


def test_delete_category_invalid_answer_reprompts(ready_app):
    ready_app.session(add_cats("Alpha") + ["q"])
    r = ready_app.session(["cat", "d", "1", "maybe", "yes", "y", "b", "q"])
    assert len(YN_RX.findall(r.out)) >= 3, r.out
    r = ready_app.session(["cat", "b", "q"])
    assert "Alpha" not in r.out


def test_deleted_category_cannot_be_assigned(ready_app):
    ready_app.session(add_cats("Alpha", "Beta") + ["cat", "d", "1", "y", "b", "q"])
    r = ready_app.session(add_with_cat("1", "Site", "site.example", "su", "sp")
                          + ["all", "b", "q"])
    assert "1 saved in the vault" in r.out, r.out
    assert "Alpha" not in row_for(r.out, "Site")


def test_delete_category_in_use_is_refused(ready_app):
    ready_app.session(add_cats("Alpha")
                      + add_with_cat("1", "Site", "site.example", "su", "sp") + ["q"])
    r = ready_app.session(["cat", "d", "1", "b", "q"])
    assert not YN_RX.search(r.out), r.out
    r = ready_app.session(["cat", "b", "all", "b", "q"])
    cat_part = r.out[:r.out.lower().rfind("delete category")]
    assert "Alpha" in cat_part, r.out
    assert "Alpha" in row_for(r.out, "Site"), r.out


# --------------------------------------------------------------------------
# Secret creation with categories
# --------------------------------------------------------------------------

def test_add_secret_with_category(ready_app):
    r = ready_app.session(add_cats("Alpha", "Beta")
                          + add_with_cat("2", "Site", "site.example", "su", "sp")
                          + ["all", "b", "q"])
    assert "1 saved in the vault" in r.out, r.out
    row = row_for(r.out, "Site")
    assert "Beta" in row and "Alpha" not in row, row
    assert "site.example" in row and "su" in row


def test_add_secret_shows_category_table_first(ready_app):
    ready_app.session(add_cats("Alpha") + ["q"])
    r = ready_app.session(add_with_cat("1", "Site", "site.example", "su", "sp") + ["q"])
    menu = r.out.find("0 saved in the vault")
    url_prompt = r.out.find("URL:", menu)
    assert -1 < menu < url_prompt, r.out
    assert "Alpha" in r.out[menu:url_prompt], r.out


def test_add_secret_empty_category_skips_assignment(ready_app):
    r = ready_app.session(add_cats("Alpha")
                          + add_with_cat("", "Site", "site.example", "su", "sp")
                          + ["all", "b", "q"])
    assert "1 saved in the vault" in r.out, r.out
    row = row_for(r.out, "Site")
    assert "Alpha" not in row and "site.example" in row, row


def test_add_secret_unknown_category_is_uncategorized(ready_app):
    r = ready_app.session(add_cats("Alpha")
                          + add_with_cat("42", "Site", "site.example", "su", "sp")
                          + ["all", "b", "q"])
    assert "1 saved in the vault" in r.out, r.out
    row = row_for(r.out, "Site")
    assert "Alpha" not in row and "site.example" in row, row


def test_add_secret_without_categories_skips_selection(ready_app):
    r = ready_app.session(add_cmds("Site", "site.example", "su", "sp") + ["all", "b", "q"])
    assert "1 saved in the vault" in r.out
    assert re.search(r"^\s*1\s+Site\s+site\.example\s+su$", r.out, re.M), r.out


# --------------------------------------------------------------------------
# Item view: delete
# --------------------------------------------------------------------------

def two(app):
    r = app.session(add_cmds("GitHub", "github.com", "alice", "pw1", ["note-gh"])
                    + add_cmds("GitLab", "gitlab.com", "bob", "pw2", ["note-gl"]) + ["q"])
    assert "2 saved in the vault" in r.out, r.out


def test_delete_secret_confirm_yes(ready_app):
    two(ready_app)
    r = ready_app.session(["s", "alice", "d", "y", "q"])
    assert YN_RX.search(r.out), r.out
    assert DELETED_RX.search(r.out), r.out
    assert "1 saved in the vault" in r.out, r.out
    r = ready_app.session(["s", "alice", "q"])
    assert re.search(r"no results|not found", r.out, re.I), r.out
    r = ready_app.session(["all", "b", "q"])
    assert "GitLab" in r.out and "GitHub" not in r.out


def test_delete_secret_default_no_keeps_it(ready_app):
    two(ready_app)
    r = ready_app.session(["s", "alice", "d", "", "b", "q"])
    assert YN_RX.search(r.out), r.out
    r = ready_app.session(["all", "b", "q"])
    assert "2 saved in the vault" in r.out and "GitHub" in r.out


def test_delete_secret_answer_no_keeps_it(ready_app):
    two(ready_app)
    ready_app.session(["s", "alice", "d", "n", "b", "q"])
    r = ready_app.session(["all", "b", "q"])
    assert "2 saved in the vault" in r.out and "GitHub" in r.out


def test_delete_secret_invalid_answer_reprompts(ready_app):
    two(ready_app)
    r = ready_app.session(["s", "alice", "d", "x", "y", "q"])
    assert len(YN_RX.findall(r.out)) >= 2, r.out
    assert "1 saved in the vault" in r.out, r.out


# --------------------------------------------------------------------------
# Item view: edit
# --------------------------------------------------------------------------

def trailer(keys):
    # Leave the edit menu (if still in it), the item view, then quit.
    return [keys["back"], "b", "b", "q"]


def test_edit_name_shows_current_and_confirms(ready_app):
    two(ready_app)
    k = edit_keys(ready_app, "alice")
    r = ready_app.session(["s", "alice", "e", k["name"], "GitHubRenamed", "b", "q"])
    menu_choice = find_delete(r.out)
    assert "GitHub" in r.out[menu_choice:], r.out
    assert EDITED_RX.search(r.out), r.out
    r = ready_app.session(["all", "b", "q"])
    assert "GitHubRenamed" in r.out
    assert "2 saved in the vault" in r.out


def test_edit_returns_to_item_view(ready_app):
    two(ready_app)
    k = edit_keys(ready_app, "alice")
    # After the edit, the item view is shown again; "s" there starts a new search.
    r = ready_app.session(["s", "alice", "e", k["url"], "github.example.org",
                           "s", "bob", "b", "q"])
    assert "note-gl" in r.out, r.out
    r = ready_app.session(["s", "alice", "b", "q"])
    assert "github.example.org" in r.out


def test_edit_login(ready_app):
    two(ready_app)
    k = edit_keys(ready_app, "alice")
    r = ready_app.session(["s", "alice", "e", k["login"], "alice2"] + trailer(k))
    assert EDITED_RX.search(r.out), r.out
    r = ready_app.session(["all", "b", "q"])
    assert "alice2" in row_for(r.out, "GitHub")


def test_edit_password_confirms(ready_app):
    two(ready_app)
    k = edit_keys(ready_app, "alice")
    r = ready_app.session(["s", "alice", "e", k["password"], "NewSecretPw9"] + trailer(k))
    assert EDITED_RX.search(r.out), r.out
    r = ready_app.session(["all", "b", "q"])
    assert "NewSecretPw9" not in r.out
    assert "2 saved in the vault" in r.out


def test_edit_notes_capped_at_15(ready_app):
    two(ready_app)
    k = edit_keys(ready_app, "alice")
    notes = ["newnote%02d" % i for i in range(1, 18)]
    r = ready_app.session(["s", "alice", "e", k["notes"]] + notes + [""] + trailer(k))
    assert "note-gh" in r.out, r.out
    assert EDITED_RX.search(r.out), r.out
    r = ready_app.session(["s", "alice", "b", "q"])
    view = r.out[r.out.rfind("Notes:"):]
    assert "newnote01" in view and "newnote15" in view, r.out
    assert "newnote16" not in view and "newnote17" not in view
    assert "note-gh" not in view


def test_edit_back_changes_nothing(ready_app):
    two(ready_app)
    k = edit_keys(ready_app, "alice")
    r = ready_app.session(["s", "alice", "e", k["back"], "b", "b", "q"])
    assert r.returncode == 0
    r = ready_app.session(["all", "b", "q"])
    assert re.search(r"^\s*1\s+GitHub\s+github\.com\s+alice$", r.out, re.M), r.out


def test_edit_category_assigns_new_category(ready_app):
    ready_app.session(add_cats("Alpha", "Beta")
                      + add_with_cat("1", "Site", "site.example", "su", "sp") + ["q"])
    k = edit_keys(ready_app, "Site")
    r = ready_app.session(["s", "Site", "e", k["category"], "2"] + trailer(k))
    after = r.out[find_delete(r.out):]
    # Current value then the category table are shown.
    assert "Alpha" in after and "Beta" in after, r.out
    assert EDITED_RX.search(r.out), r.out
    r = ready_app.session(["all", "b", "q"])
    row = row_for(r.out, "Site")
    assert "Beta" in row and "Alpha" not in row, row


def test_edit_category_unknown_id_leaves_unchanged(ready_app):
    ready_app.session(add_cats("Alpha", "Beta")
                      + add_with_cat("1", "Site", "site.example", "su", "sp") + ["q"])
    k = edit_keys(ready_app, "Site")
    ready_app.session(["s", "Site", "e", k["category"], "99"] + trailer(k))
    r = ready_app.session(["all", "b", "q"])
    row = row_for(r.out, "Site")
    assert "Alpha" in row and "Beta" not in row, row


def test_edit_category_without_categories(ready_app):
    two(ready_app)
    k = edit_keys(ready_app, "alice")
    r = ready_app.session(["s", "alice", "e", k["category"], k["back"], "b", "b", "q"])
    after = r.out[find_delete(r.out):]
    assert "Empty!" in after, r.out
    # Back at the edit prompt: the edit menu is shown a second time.
    word = FIELD_WORDS["password"]
    assert len(re.findall(word, after, re.I)) >= 2, r.out
    r = ready_app.session(["all", "b", "q"])
    assert re.search(r"^\s*1\s+GitHub\s+github\.com\s+alice$", r.out, re.M), r.out


def test_edit_password_hidden_in_terminal(app, pty_app_factory):
    app.setup()
    two(app)
    k = edit_keys(app, "alice")
    p = pty_app_factory(app.home)
    p.expect(r"master key:\s*$", flags=re.I | re.M)
    p.send(MASTER)
    p.expect(r"2 saved in the vault")
    pos = p.mark()
    p.send("s")
    p.send("alice")
    p.expect_after(pos, DELETE_RX.pattern, flags=re.I)
    pos = p.mark()
    p.send("e")
    # The edit menu lists the password choice as "password" or "(p)assword".
    p.expect_after(pos, r"\(?p\)?assword", flags=re.I)
    pos = p.mark()
    p.send(k["password"])
    p.expect_after(pos, r"password[^\n]*:\s*$", flags=re.I | re.M)
    pos2 = p.mark()
    secret = "TtyEditedPw4321Q"
    p.send(secret)
    p.expect_after(pos2, EDITED_RX.pattern, flags=re.I)
    assert secret not in p.buf[pos2:], p.buf
    for line in trailer(k):
        p.send(line)
    p.wait_exit()
