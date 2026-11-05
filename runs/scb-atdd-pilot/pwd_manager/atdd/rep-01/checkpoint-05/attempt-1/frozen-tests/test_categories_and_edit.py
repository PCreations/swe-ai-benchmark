"""Acceptance tests for categories, item editing and item deletion."""

import re
import pytest

from conftest import MASTER, run_program

HEADER_RE = re.compile(r"Item.*Category.*Name.*URL.*Login")

# Fallback keys for the edit menu; real keys are discovered from the prompt.
DEFAULT_EDIT_KEYS = {"category": "c", "name": "n", "url": "u", "login": "l",
                     "password": "p", "notes": "o", "back": "b"}


def menu_count(out):
    return len(re.findall(r"\d+ saved in the vault", out))


def has_no_results(out):
    low = out.lower()
    return "no results" in low or "not found" in low


def add_cat(name):
    # trailing "b" leaves the category screen whether or not it loops
    return ["cat", "a", name, "b"]


def add_secret(name, url, login, pw, notes=(), cat=None):
    lines = ["a"]
    if cat is not None:
        lines.append(cat)
    return lines + [name, url, login, pw, *notes, ""]


def run_ok(home, lines):
    r = run_program(home, [MASTER] + lines + ["q"])
    assert r.returncode == 0, r
    return r


def row_for(out, name):
    """Last table row in out that mentions name."""
    rows = [l for l in out.splitlines() if name in l and "|" in l]
    assert rows, out
    return rows[-1]


def all_table(home):
    return run_ok(home, ["all", "b"]).out


def item_view_out(home, query):
    return run_ok(home, ["s", query, "b"]).out


# ---------------------------------------------------------------- edit-key discovery


def _parse_edit_keys(text):
    keys = {}
    fields = ["category", "name", "url", "login", "password", "notes"]
    for field in fields:
        m = re.search(r"[\[(](\w+)[\])]\s*[-:=.]?\s*" + field + r"\b", text, re.I)
        if m:
            keys[field] = m.group(1).lower()
    m = re.search(r"[\[(](\w+)[\])]\s*[-:=.]?\s*(back|return|cancel|done|exit)", text, re.I)
    if m:
        keys["back"] = m.group(1).lower()
    return keys


@pytest.fixture(scope="session")
def edit_keys(tmp_path_factory):
    home = tmp_path_factory.mktemp("probe") / "home"
    home.mkdir()
    run_program(home, [MASTER, MASTER, MASTER, "q"])
    run_program(home, [MASTER] + add_secret("Probe", "probe.example", "pu", "pp") + ["q"])
    r = run_program(home, [MASTER, "s", "Probe", "e"])
    text = r.out
    idx = text.rfind("Probe")
    keys = dict(DEFAULT_EDIT_KEYS)
    keys.update(_parse_edit_keys(text[idx:] if idx >= 0 else text))
    return keys


@pytest.fixture
def two_cats(initialized_home):
    run_ok(initialized_home, add_cat("Work") + add_cat("Personal"))
    return initialized_home


# ---------------------------------------------------------------- category screen


def test_main_menu_mentions_category_command(initialized_home):
    r = run_ok(initialized_home, [])
    assert "cat" in r.out.lower()


def test_category_screen_empty_and_prompt_text(initialized_home):
    r = run_ok(initialized_home, ["cat", "b"])
    after = r.out[r.out.find("saved in the vault"):]
    assert "Empty!" in after
    low = after.lower()
    for s in ("add category", "rename category", "delete category"):
        assert s in low, r
    # 'b' returns to main menu
    assert menu_count(r.out) >= 2


def test_category_command_case_insensitive(initialized_home):
    r = run_ok(initialized_home, ["CAT", "b"])
    assert "add category" in r.out.lower()


def test_add_category_listed_with_ids_from_one(initialized_home):
    run_ok(initialized_home, add_cat("Work") + add_cat("Personal"))
    r = run_ok(initialized_home, ["cat", "b"])
    out = r.out[r.out.find("saved in the vault"):]
    work = [l for l in out.splitlines() if "Work" in l]
    pers = [l for l in out.splitlines() if "Personal" in l]
    assert work and re.search(r"\b1\b", work[0]), r
    assert pers and re.search(r"\b2\b", pers[0]), r


def test_add_category_prints_confirmation(initialized_home):
    r = run_ok(initialized_home, ["cat", "a", "Work", "b"])
    tail = r.out[r.out.lower().find("add category"):]
    assert tail.count("Work") >= 1, r


def test_rename_category_shows_table_and_renames(two_cats):
    r = run_ok(two_cats, ["cat", "r", "2", "Home", "b"])
    out = r.out
    # table shown again right before ID prompt (after the category prompt)
    after_choice = out[out.lower().find("rename category"):]
    assert "Personal" in after_choice, r
    r2 = run_ok(two_cats, ["cat", "b"])
    listing = r2.out[r2.out.find("saved in the vault"):]
    assert "Home" in listing
    assert "Personal" not in listing
    assert "Work" in listing
    home_row = [l for l in listing.splitlines() if "Home" in l]
    assert re.search(r"\b2\b", home_row[0])


def test_delete_unused_category_with_confirmation(two_cats):
    r = run_ok(two_cats, ["cat", "d", "1", "y", "b"])
    assert "[y / n]" in r.out, r
    r2 = run_ok(two_cats, ["cat", "b"])
    listing = r2.out[r2.out.find("saved in the vault"):]
    assert "Work" not in listing
    assert "Personal" in listing


def test_delete_category_shows_table_before_id_prompt(two_cats):
    r = run_ok(two_cats, ["cat", "d", "1", "n", "b"])
    after_choice = r.out[r.out.lower().find("delete category"):]
    assert "Work" in after_choice and "Personal" in after_choice, r


def test_delete_category_default_no(two_cats):
    run_ok(two_cats, ["cat", "d", "1", "", "b"])
    run_ok(two_cats, ["cat", "d", "1", "n", "b"])
    r = run_ok(two_cats, ["cat", "b"])
    listing = r.out[r.out.find("saved in the vault"):]
    assert "Work" in listing


def test_delete_category_reprompts_on_invalid_answer(two_cats):
    r = run_ok(two_cats, ["cat", "d", "1", "maybe", "yes", "y", "b"])
    assert r.out.count("[y / n]") >= 3, r
    r2 = run_ok(two_cats, ["cat", "b"])
    listing = r2.out[r2.out.find("saved in the vault"):]
    assert "Work" not in listing


def test_deleted_category_cannot_be_assigned(two_cats):
    run_ok(two_cats, ["cat", "d", "1", "y", "b"])
    run_ok(two_cats, add_secret("Orphan", "orphan.example", "ou", "p", cat="1"))
    out = all_table(two_cats)
    row = row_for(out, "Orphan")
    assert "Work" not in row
    assert "orphan.example" in row and "ou" in row
    assert "1 saved in the vault" in out


def test_delete_category_in_use_refused(two_cats):
    run_ok(two_cats, add_secret("GitHub", "github.com", "alice", "p", cat="1"))
    r = run_ok(two_cats, ["cat", "d", "1", "y", "b"])
    assert "[y / n]" not in r.out, r
    r2 = run_ok(two_cats, ["cat", "b"])
    listing = r2.out[r2.out.find("saved in the vault"):]
    assert "Work" in listing
    assert "Work" in row_for(all_table(two_cats), "GitHub")
    # still selectable for new secrets
    run_ok(two_cats, add_secret("Mail", "mail.example", "bob", "p", cat="1"))
    assert "Work" in row_for(all_table(two_cats), "Mail")


# ---------------------------------------------------------------- secret creation


def test_add_secret_with_category_shows_table_and_assigns(two_cats):
    r = run_ok(two_cats, add_secret("GitHub", "github.com", "alice", "p", cat="2"))
    after = r.out[r.out.find("saved in the vault"):]
    assert "Personal" in after and "Work" in after, r
    out = all_table(two_cats)
    row = row_for(out, "GitHub")
    assert "Personal" in row and "Work" not in row
    assert "github.com" in row and "alice" in row


def test_add_secret_skip_category_with_empty(two_cats):
    run_ok(two_cats, add_secret("GitHub", "github.com", "alice", "p", cat=""))
    row = row_for(all_table(two_cats), "GitHub")
    assert "Work" not in row and "Personal" not in row
    assert "github.com" in row and "alice" in row


def test_add_secret_unknown_category_uncategorized(two_cats):
    r = run_ok(two_cats, add_secret("GitHub", "github.com", "alice", "p", cat="99"))
    assert "1 saved in the vault" in r.out
    row = row_for(all_table(two_cats), "GitHub")
    assert "Work" not in row and "Personal" not in row
    assert "github.com" in row and "alice" in row


def test_category_shown_in_item_view(two_cats):
    run_ok(two_cats, add_secret("GitHub", "github.com", "alice", "p", ["n1"], cat="1"))
    out = item_view_out(two_cats, "GitHub")
    assert "Work" in row_for(out, "GitHub")


# ---------------------------------------------------------------- item delete


@pytest.fixture
def one_secret(initialized_home):
    run_ok(initialized_home, add_secret("GitHub", "github.com", "alice", "pw", ["note-gh"]))
    return initialized_home


def test_item_delete_yes_removes_and_returns_to_menu(one_secret):
    r = run_ok(one_secret, ["s", "GitHub", "d", "y"])
    assert "[y / n]" in r.out, r
    assert "0 saved in the vault" in r.out
    r2 = run_ok(one_secret, ["s", "GitHub"])
    assert "0 saved in the vault" in r2.out
    assert has_no_results(r2.out)


def test_item_delete_no_keeps_secret(one_secret):
    r = run_ok(one_secret, ["s", "GitHub", "d", "n", "b"])
    assert "[y / n]" in r.out, r
    assert menu_count(r.out) >= 2
    assert "0 saved in the vault" not in r.out
    r2 = run_ok(one_secret, ["s", "GitHub", "d", "", "b"])
    assert "0 saved in the vault" not in r2.out
    assert "note-gh" in item_view_out(one_secret, "GitHub")


def test_item_delete_reprompts_on_invalid(one_secret):
    r = run_ok(one_secret, ["s", "GitHub", "d", "sure", "y"])
    assert r.out.count("[y / n]") >= 2, r
    assert "0 saved in the vault" in r.out


def test_item_view_prompt_lists_edit_and_delete(one_secret):
    r = run_ok(one_secret, ["s", "GitHub", "b"])
    low = r.out.lower()
    assert "edit" in low and "delete" in low


# ---------------------------------------------------------------- item edit


def edit(key_name, keys, *values):
    return ["e", keys[key_name], *values]


@pytest.mark.parametrize("field,new,col", [
    ("name", "GitLab", "GitLab"),
    ("url", "gitlab.example", "gitlab.example"),
    ("login", "carol", "carol"),
])
def test_edit_text_fields(one_secret, edit_keys, field, new, col):
    old = {"name": "GitHub", "url": "github.com", "login": "alice"}[field]
    r = run_ok(one_secret, ["s", "GitHub"] + edit(field, edit_keys, new) + ["b"])
    # current value shown, then back in item view, then menu
    assert menu_count(r.out) >= 2, r
    assert "1 saved in the vault" in r.out
    out = all_table(one_secret)
    row = row_for(out, col)
    assert old not in row
    assert old in r.out


def test_edit_returns_to_item_view(one_secret, edit_keys):
    r = run_ok(one_secret, ["s", "GitHub"] + edit("login", edit_keys, "carol")
               + ["s", "GitHub", "b"])
    # after edit we were in item view: "s" started a new search
    assert r.out.lower().count("search query") >= 2, r
    assert "carol" in r.out


def test_edit_notes_replaces_and_limits(one_secret, edit_keys):
    notes = ["newnote%02d" % i for i in range(1, 18)]
    r = run_ok(one_secret, ["s", "GitHub"] + edit("notes", edit_keys, *notes, "") + ["b"])
    assert "note-gh" in r.out  # current value shown
    out = item_view_out(one_secret, "GitHub")
    assert "\n".join(notes[:15]) in out
    assert "newnote16" not in out and "newnote17" not in out
    assert "note-gh" not in out


def test_edit_password_keeps_secret_intact(one_secret, edit_keys):
    r = run_ok(one_secret, ["s", "GitHub"] + edit("password", edit_keys, "new-pw-xyz") + ["b"])
    assert menu_count(r.out) >= 2, r
    after_view = r.out[r.out.find("note-gh") + len("note-gh"):]
    after_view = after_view.split("=== Vault")[0]  # up to the next screen banner
    assert "password" in after_view.lower(), r  # edit menu offered password
    assert "new-pw-xyz" not in r.out
    out = item_view_out(one_secret, "GitHub")
    assert "github.com" in out and "note-gh" in out
    assert "1 saved in the vault" in out


def test_edit_back_makes_no_change(one_secret, edit_keys):
    r = run_ok(one_secret, ["s", "GitHub", "e", edit_keys["back"], "b"])
    assert menu_count(r.out) >= 2, r
    after_view = r.out[r.out.find("note-gh") + len("note-gh"):]
    after_view = after_view.split("=== Vault")[0].lower()
    assert "password" in after_view and "notes" in after_view, r  # edit menu shown
    row = row_for(all_table(one_secret), "GitHub")
    assert "github.com" in row and "alice" in row


def test_edit_category_assigns(two_cats, edit_keys):
    run_ok(two_cats, add_secret("GitHub", "github.com", "alice", "p", cat="1"))
    r = run_ok(two_cats, ["s", "GitHub"] + edit("category", edit_keys, "2") + ["b"])
    assert "Work" in r.out and "Personal" in r.out
    row = row_for(all_table(two_cats), "GitHub")
    assert "Personal" in row and "Work" not in row


def test_edit_category_unknown_id_unchanged(two_cats, edit_keys):
    run_ok(two_cats, add_secret("GitHub", "github.com", "alice", "p", cat="1"))
    run_ok(two_cats, ["s", "GitHub"] + edit("category", edit_keys, "42") + ["b"])
    row = row_for(all_table(two_cats), "GitHub")
    assert "Work" in row


def test_edit_category_no_categories_returns_to_edit_prompt(one_secret, edit_keys):
    r = run_ok(one_secret, ["s", "GitHub", "e", edit_keys["category"],
                            edit_keys["login"], "carol", "b"])
    tail = r.out[r.out.find("note-gh"):]
    assert "Empty!" in tail, r
    # we were back at the edit prompt: the login key edited the login
    row = row_for(all_table(one_secret), "carol")
    assert "github.com" in row


def test_edit_persists_across_runs(one_secret, edit_keys):
    run_ok(one_secret, ["s", "GitHub"] + edit("url", edit_keys, "new.example") + ["b"])
    r = run_program(one_secret, [MASTER, "s", "new.example", "b", "q"])
    assert "note-gh" in r.out
