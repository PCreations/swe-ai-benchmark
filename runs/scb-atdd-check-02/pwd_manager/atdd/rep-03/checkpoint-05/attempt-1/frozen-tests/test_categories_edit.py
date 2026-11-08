"""Acceptance tests: categories, editing and deleting secrets.

Each session ends either with an explicit command or with end of input
(the program quits cleanly on EOF), so tests do not depend on where a
sub-menu returns after an action unless the specification states it.
"""
import re

import pytest

from conftest import SAMPLE


# ---------------------------------------------------------------- helpers


def add_category(runner, name):
    r = runner.session(f"cat\na\n{name}\n")
    assert r.returncode == 0, r.all_output
    return r


def categories_screen(runner):
    return runner.session("cat\n")


def add_secret_cmd(category, name, url, login, password, notes=()):
    text = f"a\n{category}\n{name}\n{url}\n{login}\n{password}\n"
    for line in notes:
        text += f"{line}\n"
    return text + "\n"


def rows_with(output, text):
    return [l for l in output.splitlines() if text in l]


def item_row(runner, name):
    """Row of the given secret in the 'show all' table."""
    r = runner.session("all\nb\nq\n")
    rows = rows_with(r.stdout, name)
    assert rows, r.all_output
    return rows[-1]


FIELD_HINTS = [
    ("category", ("categ",)),
    ("name", ("name",)),
    ("url", ("url",)),
    ("login", ("login", "user")),
    ("password", ("pass", "pwd")),
    ("notes", ("note",)),
    ("back", ("back", "return", "cancel", "exit", "done")),
]

KEY_PATTERNS = [
    re.compile(r"\[([^\]\s]{1,3})\](\s*)([A-Za-z]+)"),
    re.compile(r"\(([^)\s]{1,3})\)(\s*)([A-Za-z]+)"),
    re.compile(r"(?:^|\s)([A-Za-z0-9]{1,2})[).:\-](\s+)([A-Za-z]+)", re.M),
]


def discover_edit_keys(runner, search="alphamail"):
    """Open the edit menu and map each field to the key shown in the menu."""
    r = runner.session(f"s\n{search}\ne\n")
    # The edit menu is whatever is printed after the item view: compare with
    # the same session that stops at the item view (output is deterministic).
    base = runner.session(f"s\n{search}\n").stdout
    common = 0
    while (common < len(base) and common < len(r.stdout)
           and base[common] == r.stdout[common]):
        common += 1
    tail = r.stdout[common:]
    keys = {}
    for pattern in KEY_PATTERNS:
        for m in pattern.finditer(tail):
            key, gap, word = m.group(1), m.group(2), m.group(3)
            label = (word if gap else key + word).lower()
            for field, hints in FIELD_HINTS:
                if field not in keys and any(h in label for h in hints):
                    keys[field] = key
        if all(f in keys for f, _ in FIELD_HINTS[:6]):
            break
    return keys, r


@pytest.fixture
def with_categories(ready):
    add_category(ready, "WorkCat")
    add_category(ready, "HomeCat")
    return ready


@pytest.fixture
def edit_keys(populated):
    keys, r = discover_edit_keys(populated)
    for field in ("category", "name", "url", "login", "password", "notes"):
        assert field in keys, f"edit menu field {field!r} not found:\n{r.stdout}"
    return keys


# ---------------------------------------------------------------- category menu


def test_main_menu_advertises_categories(ready):
    out = ready.session("q\n").all_output.lower()
    assert "cat" in out
    for word in ("search", "all", "add", "quit"):
        assert word in out


def test_category_screen_empty_and_prompt(ready):
    r = ready.session("cat\nb\nq\n")
    assert r.returncode == 0, r.all_output
    out = r.stdout
    assert "Empty!" in out
    low = out.lower()
    assert "add category" in low
    assert "rename category" in low
    assert "delete category" in low


def test_category_back_returns_to_main_menu(ready):
    r = ready.session("cat\nb\nq\n")
    assert r.returncode == 0
    out = r.stdout
    assert "delete category" in out.lower()
    assert out.count("saved in the vault") >= 2
    assert out.rfind("saved in the vault") > out.lower().find("delete category")


def test_add_category_listed_with_ids(ready):
    r = add_category(ready, "WorkCat")
    assert "WorkCat" in r.stdout  # confirmation
    add_category(ready, "HomeCat")
    out = categories_screen(ready).stdout
    assert "Empty!" not in out
    work = rows_with(out, "WorkCat")
    home = rows_with(out, "HomeCat")
    assert work and re.search(r"\b1\b", work[-1]), out
    assert home and re.search(r"\b2\b", home[-1]), out
    assert out.find("WorkCat") < out.find("HomeCat")


def test_rename_category(with_categories):
    r = with_categories.session("cat\nr\n1\nOfficeCat\n")
    assert r.returncode == 0, r.all_output
    assert "OfficeCat" in r.stdout  # confirmation
    out = categories_screen(with_categories).stdout
    assert rows_with(out, "OfficeCat") and re.search(r"\b1\b", rows_with(out, "OfficeCat")[-1])
    assert "WorkCat" not in out
    assert "HomeCat" in out


def test_rename_shows_category_table_before_prompt(with_categories):
    r = with_categories.session("cat\nr\n")
    out = r.stdout
    # The table is shown again after the category menu prompt, right before ID prompt.
    menu_pos = out.lower().rfind("rename category")
    assert "WorkCat" in out[menu_pos:], out


def test_delete_unused_category_confirm_yes(with_categories):
    r = with_categories.session("cat\nd\n2\ny\n")
    assert r.returncode == 0, r.all_output
    assert "[y / n]" in r.stdout
    out = categories_screen(with_categories).stdout
    assert "HomeCat" not in out
    assert "WorkCat" in out


def test_delete_category_shows_table_before_prompt(with_categories):
    r = with_categories.session("cat\nd\n")
    out = r.stdout
    menu_pos = out.lower().rfind("delete category")
    assert "HomeCat" in out[menu_pos:], out


def test_delete_category_default_no(with_categories):
    r = with_categories.session("cat\nd\n2\n\n")
    assert r.returncode == 0, r.all_output
    assert "[y / n]" in r.stdout
    assert "HomeCat" in categories_screen(with_categories).stdout


def test_delete_category_answer_n_keeps(with_categories):
    with_categories.session("cat\nd\n2\nn\n")
    assert "HomeCat" in categories_screen(with_categories).stdout


def test_delete_category_invalid_answer_reprompts(with_categories):
    r = with_categories.session("cat\nd\n2\nmaybe\nyes\ny\n")
    assert r.returncode == 0, r.all_output
    assert r.stdout.count("[y / n]") >= 3, r.stdout
    assert "HomeCat" not in categories_screen(with_categories).stdout


def test_delete_last_category_shows_empty(ready):
    add_category(ready, "OnlyCat")
    ready.session("cat\nd\n1\ny\n")
    out = categories_screen(ready).stdout
    assert "OnlyCat" not in out
    assert "Empty!" in out


def test_delete_category_in_use_refused(with_categories):
    r = with_categories.session(add_secret_cmd(1, "worksite", "w.example", "wuser", "pw-work-1"))
    assert r.returncode == 0, r.all_output
    r = with_categories.session("cat\nd\n1\ny\n")
    assert r.returncode == 0, r.all_output
    out = categories_screen(with_categories).stdout
    assert "WorkCat" in out
    assert "WorkCat" in item_row(with_categories, "worksite")
    # Category still selectable when adding a secret.
    r = with_categories.session(add_secret_cmd(1, "worksite2", "w2.example", "wuser2", "pw-work-2"))
    assert "WorkCat" in r.stdout
    assert "WorkCat" in item_row(with_categories, "worksite2")


def test_deleted_category_cannot_be_assigned(with_categories):
    with_categories.session("cat\nd\n1\ny\n")
    r = with_categories.session(add_secret_cmd(1, "orphan", "o.example", "ouser", "pw-orphan"))
    assert r.returncode == 0, r.all_output
    row = item_row(with_categories, "orphan")
    assert "WorkCat" not in row
    assert "o.example" in row and "ouser" in row  # '1' consumed by category prompt


# ---------------------------------------------------------------- add secret with category


def test_add_secret_with_category(with_categories):
    r = with_categories.session(add_secret_cmd(2, "homesite", "h.example", "huser", "pw-home-1", ["n-home"]))
    assert r.returncode == 0, r.all_output
    out = r.stdout
    # Category table shown before the secret fields.
    assert "HomeCat" in out and "WorkCat" in out
    assert "1 saved in the vault" in out
    row = item_row(with_categories, "homesite")
    assert "HomeCat" in row
    assert "h.example" in row and "huser" in row
    assert "WorkCat" not in row


def test_add_secret_skip_category(with_categories):
    r = with_categories.session(add_secret_cmd("", "plainsite", "p.example", "puser", "pw-plain"))
    assert r.returncode == 0, r.all_output
    row = item_row(with_categories, "plainsite")
    assert "p.example" in row and "puser" in row
    assert "WorkCat" not in row and "HomeCat" not in row


def test_add_secret_unknown_category_is_uncategorized(with_categories):
    r = with_categories.session(add_secret_cmd(99, "unkcat", "u.example", "uuser", "pw-unk"))
    assert r.returncode == 0, r.all_output
    row = item_row(with_categories, "unkcat")
    assert "u.example" in row and "uuser" in row
    assert "WorkCat" not in row and "HomeCat" not in row


def test_category_rename_reflected_on_secret(with_categories):
    with_categories.session(add_secret_cmd(1, "worksite", "w.example", "wuser", "pw-work-1"))
    with_categories.session("cat\nr\n1\nOfficeCat\n")
    row = item_row(with_categories, "worksite")
    assert "OfficeCat" in row


# ---------------------------------------------------------------- item view: delete


def test_item_view_delete_confirmed(populated):
    r = populated.session("s\nbetabank\nd\ny\n")
    assert r.returncode == 0, r.all_output
    out = r.stdout
    assert "[y / n]" in out
    after = out[out.rfind("[y / n]"):]
    assert "2 saved in the vault" in after  # back to the main menu
    r2 = populated.session("s\nbetabank\nq\n")
    low = r2.all_output.lower()
    assert "no results" in low or "not found" in low
    assert "2 saved in the vault" in r2.stdout


def test_item_view_delete_default_no(populated):
    r = populated.session("s\nbetabank\nd\n\n")
    assert r.returncode == 0, r.all_output
    assert "[y / n]" in r.stdout
    assert "3 saved in the vault" in populated.session("q\n").stdout
    r2 = populated.session("s\nbetabank\nb\nq\n")
    assert "pin-hint-BETA" in r2.stdout


def test_item_view_delete_n_keeps(populated):
    populated.session("s\nbetabank\nd\nn\n")
    assert "3 saved in the vault" in populated.session("q\n").stdout


def test_item_view_delete_invalid_answer_reprompts(populated):
    r = populated.session("s\nbetabank\nd\nwhat\ny\n")
    assert r.stdout.count("[y / n]") >= 2, r.stdout
    assert "2 saved in the vault" in populated.session("q\n").stdout


def test_delete_then_add_new_secret_works(populated):
    populated.session("s\ngammashop\nd\ny\n")
    populated.add_secrets([dict(name="zetanew", url="z.example", login="zed",
                                password="pw-zeta-1", notes=[])])
    r = populated.session("all\nb\nq\n")
    assert "zetanew" in r.stdout
    assert "gammashop" not in r.stdout
    assert "3 saved in the vault" in r.stdout


# ---------------------------------------------------------------- item view: edit


def test_edit_menu_lists_fields(edit_keys):
    assert len(set(edit_keys[f] for f in
                   ("category", "name", "url", "login", "password", "notes"))) == 6


def test_edit_name(populated, edit_keys):
    k = edit_keys["name"]
    r = populated.session(f"s\nalphamail\ne\n{k}\nomegamail\n")
    assert r.returncode == 0, r.all_output
    out = r.stdout
    # Current value shown after the edit menu, and item view shown again with new name.
    assert out.rfind("omegamail") > out.rfind("alphamail")
    assert rows_with(out[out.rfind("alphamail"):], "omegamail")
    r2 = populated.session("s\nomegamail\nb\nq\n")
    assert "recovery-code-ALPHA" in r2.stdout
    r3 = populated.session("s\nalphamail\nq\n")
    low = r3.all_output.lower()
    assert "no results" in low or "not found" in low


def test_edit_url_shows_current_value(populated, edit_keys):
    k = edit_keys["url"]
    r = populated.session(f"s\nbetabank\ne\n{k}\nhttps://newbank.example\n")
    out = r.stdout
    # Old URL appears at least twice: item view table and current value.
    assert out.count("https://bank.example.org") >= 2, out
    row = item_row(populated, "betabank")
    assert "https://newbank.example" in row
    assert "https://bank.example.org" not in row


def test_edit_login(populated, edit_keys):
    k = edit_keys["login"]
    r = populated.session(f"s\nbetabank\ne\n{k}\nrobert\n")
    assert r.returncode == 0, r.all_output
    assert r.stdout.count("bob") >= 2
    row = item_row(populated, "betabank")
    assert "robert" in row


def test_edit_password_not_plaintext(populated, edit_keys):
    k = edit_keys["password"]
    r = populated.session(f"s\nbetabank\ne\n{k}\nNewPw-BETA-424242\n")
    assert r.returncode == 0, r.all_output
    # Returned to the item view after the edit: the item row is shown again.
    assert len(rows_with(r.stdout, "https://bank.example.org")) >= 2, r.stdout
    blobs = b"".join(p.read_bytes() for p in populated.vault_dir.rglob("*") if p.is_file())
    assert b"NewPw-BETA-424242" not in blobs
    assert "3 saved in the vault" in populated.session("q\n").stdout


def test_edit_notes(populated, edit_keys):
    k = edit_keys["notes"]
    r = populated.session(f"s\nbetabank\ne\n{k}\nfresh-note-1\nfresh-note-2\n\n")
    assert r.returncode == 0, r.all_output
    assert r.stdout.count("pin-hint-BETA") >= 2  # current value shown
    r2 = populated.session("s\nbetabank\nb\nq\n")
    assert "fresh-note-1" in r2.stdout and "fresh-note-2" in r2.stdout
    assert "pin-hint-BETA" not in r2.stdout


def test_edit_notes_capped_at_15(populated, edit_keys):
    k = edit_keys["notes"]
    notes = "".join(f"editline{i:02d}\n" for i in range(1, 18))
    populated.session(f"s\ngammashop\ne\n{k}\n{notes}\n")
    out = populated.session("s\ngammashop\nb\nq\n").stdout
    for i in range(1, 16):
        assert f"editline{i:02d}" in out
    assert "editline16" not in out and "editline17" not in out


def test_edit_back_changes_nothing(populated):
    keys, r = discover_edit_keys(populated)
    assert "back" in keys, r.stdout
    r = populated.session(f"s\nbetabank\ne\n{keys['back']}\n")
    assert r.returncode == 0, r.all_output
    row = item_row(populated, "betabank")
    assert "https://bank.example.org" in row and "bob" in row


def test_edit_category_no_categories(populated, edit_keys):
    k = edit_keys["category"]
    r = populated.session(f"s\nbetabank\ne\n{k}\n")
    assert r.returncode == 0, r.all_output
    out = r.stdout
    pos = out.rfind("betabank")
    assert "Empty!" in out[pos:]
    # Returned to the edit prompt: the category option is offered again.
    tail = out[out.find("Empty!", pos):]
    assert re.search(r"categ", tail, re.I), out


def test_edit_category_assign(populated, edit_keys):
    add_category(populated, "WorkCat")
    add_category(populated, "HomeCat")
    k = edit_keys["category"]
    r = populated.session(f"s\nbetabank\ne\n{k}\n2\n")
    assert r.returncode == 0, r.all_output
    out = r.stdout
    assert "WorkCat" in out  # category table shown
    row = item_row(populated, "betabank")
    assert "HomeCat" in row


def test_edit_category_change_and_unknown(populated, edit_keys):
    add_category(populated, "WorkCat")
    add_category(populated, "HomeCat")
    k = edit_keys["category"]
    populated.session(f"s\nbetabank\ne\n{k}\n1\n")
    assert "WorkCat" in item_row(populated, "betabank")
    r = populated.session(f"s\nbetabank\ne\n{k}\n77\n")
    assert r.returncode == 0, r.all_output
    row = item_row(populated, "betabank")
    assert "WorkCat" in row
    # Edited category now in use: deletion is refused.
    populated.session("cat\nd\n1\ny\n")
    assert "WorkCat" in categories_screen(populated).stdout
