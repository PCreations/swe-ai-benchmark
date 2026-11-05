"""Acceptance tests for checkpoint 2: categories, editing and deleting secrets.

Edit menu keys (chosen interface for this checkpoint):
  c category, n name, u URL, l login, p password, o notes, b back.
"""
import re

from conftest import MASTER

EDIT_CATEGORY = "c"
EDIT_NAME = "n"
EDIT_URL = "u"
EDIT_LOGIN = "l"
EDIT_PASSWORD = "p"
EDIT_NOTES = "o"
EDIT_BACK = "b"


def low(s):
    return s.lower()


def row_line(output, *cells):
    for line in output.splitlines():
        if all(c in line for c in cells):
            return line
    return None


def cat_row(output, cat_id, name):
    """Find a category-table line containing the ID (as a word) and the name."""
    for line in output.splitlines():
        if name in line and re.search(rf"(?<!\d){cat_id}(?!\d)", line):
            return line
    return None


def add_category(v, name):
    return v.run([MASTER, "cat", "a", name, "b", "q"])


def add_secret(v, cat_choice, name, url, login, password, notes=()):
    """Add a secret when at least one category exists (category prompt first)."""
    return v.run([MASTER, "a", cat_choice, name, url, login, password,
                  *notes, "", "q"])


def categories_screen(v):
    return v.run([MASTER, "cat", "b", "q"])


# ---------------------------------------------------------------- menu


def test_main_menu_advertises_category_command(ready_vault):
    res = ready_vault.run([MASTER, "q"])
    out = re.sub(r"[\[\]()<>{}*_|]", "", low(res.output))
    for word in ("search", "all", "add", "quit", "cat"):
        assert word in out


def test_category_screen_empty_and_prompt(ready_vault):
    res = ready_vault.run([MASTER, "cat", "b", "q"])
    out = low(res.output)
    assert "Empty!" in res.output
    assert "add category" in out
    assert "rename category" in out
    assert "delete category" in out
    # 'b' goes back to main menu, which is displayed again
    assert res.output.count("0 saved in the vault") >= 2
    assert res.returncode == 0


# ---------------------------------------------------------------- add / rename


def test_add_category_confirms_and_lists_with_id(ready_vault):
    res = add_category(ready_vault, "WorkCat")
    tail = res.output[low(res.output).find("add category"):]
    assert "WorkCat" in tail  # confirmation mentions it / is printed
    res = categories_screen(ready_vault)
    assert "Empty!" not in res.output
    assert cat_row(res.output, 1, "WorkCat")


def test_category_ids_auto_increment(ready_vault):
    add_category(ready_vault, "FirstCat")
    add_category(ready_vault, "SecondCat")
    res = ready_vault.run([MASTER, "cat", "a", "ThirdCat", "b", "q"])
    res = categories_screen(ready_vault)
    assert cat_row(res.output, 1, "FirstCat")
    assert cat_row(res.output, 2, "SecondCat")
    assert cat_row(res.output, 3, "ThirdCat")


def test_rename_category(ready_vault):
    add_category(ready_vault, "OldCatName")
    res = ready_vault.run([MASTER, "cat", "r", "1", "NewCatName", "b", "q"])
    out = res.output
    # table shown on the screen and again before the ID prompt
    assert out.count("OldCatName") >= 2
    assert "NewCatName" in out
    res = categories_screen(ready_vault)
    assert cat_row(res.output, 1, "NewCatName")
    assert "OldCatName" not in res.output


# ---------------------------------------------------------------- delete category


def test_delete_unused_category_with_yes(ready_vault):
    add_category(ready_vault, "TempCat")
    res = ready_vault.run([MASTER, "cat", "d", "1", "y", "b", "q"])
    assert "[y / n]" in res.output
    res = categories_screen(ready_vault)
    assert "TempCat" not in res.output
    assert "Empty!" in res.output


def test_delete_category_default_no(ready_vault):
    add_category(ready_vault, "KeepCat")
    res = ready_vault.run([MASTER, "cat", "d", "1", "", "b", "q"])
    assert "[y / n]" in res.output
    res = categories_screen(ready_vault)
    assert cat_row(res.output, 1, "KeepCat")


def test_delete_category_explicit_no(ready_vault):
    add_category(ready_vault, "KeepCat")
    ready_vault.run([MASTER, "cat", "d", "1", "n", "b", "q"])
    res = categories_screen(ready_vault)
    assert cat_row(res.output, 1, "KeepCat")


def test_delete_category_invalid_answer_reprompts(ready_vault):
    add_category(ready_vault, "TempCat")
    res = ready_vault.run([MASTER, "cat", "d", "1", "maybe", "y", "b", "q"])
    assert res.output.count("[y / n]") >= 2
    res = categories_screen(ready_vault)
    assert "TempCat" not in res.output


def test_delete_category_shows_table_before_id_prompt(ready_vault):
    add_category(ready_vault, "ShownCat")
    res = ready_vault.run([MASTER, "cat", "d", "1", "n", "b", "q"])
    # once on the category screen, once right before the ID prompt
    assert res.output.count("ShownCat") >= 2


def test_delete_category_in_use_refused(ready_vault):
    add_category(ready_vault, "UsedCat")
    add_secret(ready_vault, "1", "github", "https://github.com", "alice",
               "pw-gggggg")
    res = ready_vault.run([MASTER, "cat", "d", "1", "y", "b", "q"])
    assert res.returncode == 0
    res = categories_screen(ready_vault)
    assert cat_row(res.output, 1, "UsedCat")
    # assignment kept
    res = ready_vault.run([MASTER, "s", "github", "b", "q"])
    assert row_line(res.output, "github", "UsedCat", "https://github.com")


def test_deleted_category_cannot_be_assigned(ready_vault):
    add_category(ready_vault, "GoneCat")
    add_category(ready_vault, "StayCat")
    ready_vault.run([MASTER, "cat", "d", "1", "y", "b", "q"])
    res = add_secret(ready_vault, "1", "site", "https://s.example", "sam",
                     "pw-sssss")
    assert "GoneCat" not in res.output
    res = ready_vault.run([MASTER, "s", "site", "b", "q"])
    line = row_line(res.output, "site", "https://s.example", "sam")
    assert line and "GoneCat" not in line and "StayCat" not in line


# ---------------------------------------------------------------- add secret with category


def test_add_secret_with_category(ready_vault):
    add_category(ready_vault, "MailCat")
    res = add_secret(ready_vault, "1", "gmail", "https://mail.example", "ann",
                     "pw-mmmmm", ["mail note"])
    out = res.output
    # category table shown before secret fields
    assert out.find("MailCat") >= 0
    assert out.find("MailCat") < out.find("Name")
    assert "1 saved in the vault" in out
    res = ready_vault.run([MASTER, "s", "gmail", "b", "q"])
    assert row_line(res.output, "gmail", "MailCat", "https://mail.example", "ann")
    assert "mail note" in res.output


def test_add_secret_skip_category_with_blank(ready_vault):
    add_category(ready_vault, "MailCat")
    add_secret(ready_vault, "", "plain", "https://p.example", "pp", "pw-ppppp")
    res = ready_vault.run([MASTER, "s", "plain", "b", "q"])
    line = row_line(res.output, "plain", "https://p.example", "pp")
    assert line and "MailCat" not in line


def test_add_secret_unknown_category_is_uncategorized(ready_vault):
    add_category(ready_vault, "MailCat")
    add_secret(ready_vault, "99", "plain", "https://p.example", "pp", "pw-ppppp")
    res = ready_vault.run([MASTER, "s", "plain", "b", "q"])
    line = row_line(res.output, "plain", "https://p.example", "pp")
    assert line and "MailCat" not in line
    assert "1 saved in the vault" in res.output


def test_add_secret_without_categories_skips_selection(ready_vault):
    # unchanged checkpoint-1 input sequence must still work
    ready_vault.add("nocat", "https://n.example", "nn", "pw-nnnnn", ["n-note"])
    res = ready_vault.run([MASTER, "s", "nocat", "b", "q"])
    assert row_line(res.output, "nocat", "https://n.example", "nn")
    assert "n-note" in res.output


def test_category_shown_in_all_listing(ready_vault):
    add_category(ready_vault, "BankCat")
    add_secret(ready_vault, "1", "bank", "https://bank.example", "bob", "pw-bbbbb")
    res = ready_vault.run([MASTER, "all", "b", "q"])
    assert row_line(res.output, "bank", "BankCat", "https://bank.example", "bob")


def test_renamed_category_reflected_on_secret(ready_vault):
    add_category(ready_vault, "OldCat")
    add_secret(ready_vault, "1", "bank", "https://bank.example", "bob", "pw-bbbbb")
    ready_vault.run([MASTER, "cat", "r", "1", "RenamedCat", "b", "q"])
    res = ready_vault.run([MASTER, "all", "b", "q"])
    assert row_line(res.output, "bank", "RenamedCat", "https://bank.example")


# ---------------------------------------------------------------- item view: delete


def test_item_view_advertises_edit_and_delete(ready_vault):
    ready_vault.add("alpha", "https://a.example", "ann", "pw-aaaaa")
    res = ready_vault.run([MASTER, "s", "alpha", "b", "q"])
    out = low(res.output)
    assert "edit" in out and "delete" in out


def test_delete_secret_yes(ready_vault):
    ready_vault.add("alpha", "https://a.example", "ann", "pw-aaaaa")
    ready_vault.add("beta", "https://b.example", "ben", "pw-bbbbb")
    res = ready_vault.run([MASTER, "s", "alpha", "d", "y", "q"])
    assert "[y / n]" in res.output
    # returns to main menu with updated count
    assert "1 saved in the vault" in res.output
    assert res.returncode == 0
    res = ready_vault.run([MASTER, "s", "alpha", "q"])
    out = low(res.output)
    assert "no results" in out or "not found" in out
    res = ready_vault.run([MASTER, "all", "b", "q"])
    assert row_line(res.output, "beta", "https://b.example", "ben")


def test_delete_secret_default_no_keeps_it(ready_vault):
    ready_vault.add("alpha", "https://a.example", "ann", "pw-aaaaa")
    res = ready_vault.run([MASTER, "s", "alpha", "d", "", "b", "q"])
    assert "[y / n]" in res.output
    assert res.returncode == 0
    res = ready_vault.run([MASTER, "q"])
    assert "1 saved in the vault" in res.output


def test_delete_secret_explicit_no_keeps_it(ready_vault):
    ready_vault.add("alpha", "https://a.example", "ann", "pw-aaaaa")
    res = ready_vault.run([MASTER, "s", "alpha", "d", "n", "b", "q"])
    assert "[y / n]" in res.output
    # back in item view, 'b' returns to the menu still showing 1 secret
    assert res.output.count("1 saved in the vault") >= 2
    res = ready_vault.run([MASTER, "q"])
    assert "1 saved in the vault" in res.output


def test_delete_secret_invalid_answer_reprompts(ready_vault):
    ready_vault.add("alpha", "https://a.example", "ann", "pw-aaaaa")
    res = ready_vault.run([MASTER, "s", "alpha", "d", "what", "y", "q"])
    assert res.output.count("[y / n]") >= 2
    assert "0 saved in the vault" in res.output


def test_deleting_secret_frees_category(ready_vault):
    add_category(ready_vault, "UsedCat")
    add_secret(ready_vault, "1", "github", "https://github.com", "alice",
               "pw-gggggg")
    res = ready_vault.run([MASTER, "s", "github", "d", "y", "q"])
    assert "0 saved in the vault" in res.output
    res = ready_vault.run([MASTER, "cat", "d", "1", "y", "b", "q"])
    assert "[y / n]" in res.output
    res = categories_screen(ready_vault)
    assert "UsedCat" not in res.output


# ---------------------------------------------------------------- item view: edit


def _edit(v, query, *lines):
    return v.run([MASTER, "s", query, "e", *lines, "b", "q"])


def test_edit_name(ready_vault):
    ready_vault.add("oldname", "https://a.example", "ann", "pw-aaaaa")
    res = _edit(ready_vault, "oldname", EDIT_NAME, "newname")
    assert res.output.count("oldname") >= 2  # table + current value
    assert res.returncode == 0
    res = ready_vault.run([MASTER, "all", "b", "q"])
    assert row_line(res.output, "newname", "https://a.example", "ann")
    assert "oldname" not in res.output


def test_edit_url(ready_vault):
    ready_vault.add("alpha", "https://old-url.example", "ann", "pw-aaaaa")
    res = _edit(ready_vault, "alpha", EDIT_URL, "https://new-url.example")
    assert res.output.count("https://old-url.example") >= 2
    res = ready_vault.run([MASTER, "all", "b", "q"])
    assert row_line(res.output, "alpha", "https://new-url.example", "ann")


def test_edit_login(ready_vault):
    ready_vault.add("alpha", "https://a.example", "oldlogin", "pw-aaaaa")
    res = _edit(ready_vault, "alpha", EDIT_LOGIN, "newlogin")
    assert res.output.count("oldlogin") >= 2
    res = ready_vault.run([MASTER, "all", "b", "q"])
    assert row_line(res.output, "alpha", "https://a.example", "newlogin")


def test_edit_password_changes_vault(ready_vault):
    ready_vault.add("alpha", "https://a.example", "ann", "OldPassw0rd")
    payload_before = ready_vault.all_bytes()
    res = _edit(ready_vault, "alpha", EDIT_PASSWORD, "NewPassw0rdZZ")
    assert res.returncode == 0
    assert "1 saved in the vault" in res.output
    after = ready_vault.all_bytes()
    assert after != payload_before, "password edit should be saved"
    assert b"NewPassw0rdZZ" not in after
    res = ready_vault.run([MASTER, "q"])
    assert "1 saved in the vault" in res.output


def test_edit_notes_replaces_notes(ready_vault):
    ready_vault.add("alpha", "https://a.example", "ann", "pw-aaaaa", ["OLD-NOTE"])
    res = _edit(ready_vault, "alpha", EDIT_NOTES, "NEW-NOTE-1", "NEW-NOTE-2", "")
    assert res.returncode == 0
    res = ready_vault.run([MASTER, "s", "alpha", "b", "q"])
    assert "NEW-NOTE-1\nNEW-NOTE-2" in res.output
    assert "OLD-NOTE" not in res.output


def test_edit_notes_limited_to_15_lines(ready_vault):
    ready_vault.add("alpha", "https://a.example", "ann", "pw-aaaaa", ["OLD-NOTE"])
    notes = [f"newline{i:02d}" for i in range(1, 19)]
    res = _edit(ready_vault, "alpha", EDIT_NOTES, *notes, "")
    assert res.returncode == 0
    res = ready_vault.run([MASTER, "s", "alpha", "b", "q"])
    assert "\n".join(notes[:15]) in res.output
    assert "newline16" not in res.output
    assert "1 saved in the vault" in res.output


def test_edit_returns_to_item_view(ready_vault):
    ready_vault.add("alpha", "https://a.example", "ann", "pw-aaaaa")
    ready_vault.add("beta", "https://b.example", "ben", "pw-bbbbb", ["NOTE-B"])
    # after edit we are back in the item view: 's' starts a new search
    res = ready_vault.run([MASTER, "s", "alpha", "e", EDIT_LOGIN, "annie",
                           "s", "beta", "b", "q"])
    assert "NOTE-B" in res.output
    assert res.returncode == 0
    res = ready_vault.run([MASTER, "all", "b", "q"])
    assert row_line(res.output, "alpha", "https://a.example", "annie")


def test_edit_back_without_change(ready_vault):
    ready_vault.add("alpha", "https://a.example", "ann", "pw-aaaaa")
    before = ready_vault.files()
    res = ready_vault.run([MASTER, "s", "alpha", "e", EDIT_BACK, "b", "q"])
    assert res.returncode == 0
    # the edit menu lists the editable fields
    assert "password" in low(res.output) and "notes" in low(res.output)
    assert ready_vault.files() == before
    assert res.output.count("1 saved in the vault") >= 2
    res = ready_vault.run([MASTER, "all", "b", "q"])
    assert row_line(res.output, "alpha", "https://a.example", "ann")


def test_edit_category_assign(ready_vault):
    add_category(ready_vault, "WorkCat")
    add_secret(ready_vault, "", "alpha", "https://a.example", "ann", "pw-aaaaa")
    res = _edit(ready_vault, "alpha", EDIT_CATEGORY, "1")
    assert res.returncode == 0
    # category table shown before the ID prompt
    assert "WorkCat" in res.output
    res = ready_vault.run([MASTER, "all", "b", "q"])
    assert row_line(res.output, "alpha", "WorkCat", "https://a.example")


def test_edit_category_unknown_id_keeps_value(ready_vault):
    add_category(ready_vault, "WorkCat")
    add_secret(ready_vault, "1", "alpha", "https://a.example", "ann", "pw-aaaaa")
    res = _edit(ready_vault, "alpha", EDIT_CATEGORY, "99")
    assert res.returncode == 0
    res = ready_vault.run([MASTER, "all", "b", "q"])
    assert row_line(res.output, "alpha", "WorkCat", "https://a.example")


def test_edit_category_change_frees_old_category(ready_vault):
    add_category(ready_vault, "OldCat")
    add_category(ready_vault, "NewCat")
    add_secret(ready_vault, "1", "alpha", "https://a.example", "ann", "pw-aaaaa")
    res = _edit(ready_vault, "alpha", EDIT_CATEGORY, "2")
    # current value shown, then category table (both names) before ID prompt
    out = res.output
    assert "NewCat" in out and out.count("OldCat") >= 2
    ready_vault.run([MASTER, "cat", "d", "1", "y", "b", "q"])
    res = categories_screen(ready_vault)
    assert "OldCat" not in res.output
    assert cat_row(res.output, 2, "NewCat")
    res = ready_vault.run([MASTER, "all", "b", "q"])
    assert row_line(res.output, "alpha", "NewCat", "https://a.example")


def test_edit_category_with_no_categories(ready_vault):
    ready_vault.add("alpha", "https://a.example", "ann", "pw-aaaaa")
    # returns to the edit prompt: 'b' leaves edit, 'b' leaves item view
    res = ready_vault.run([MASTER, "s", "alpha", "e", EDIT_CATEGORY,
                           EDIT_BACK, "b", "q"])
    assert "Empty!" in res.output
    assert res.output.count("1 saved in the vault") >= 2
    assert res.returncode == 0
    res = ready_vault.run([MASTER, "all", "b", "q"])
    assert row_line(res.output, "alpha", "https://a.example", "ann")
