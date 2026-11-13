"""Acceptance tests for categories, editing and deleting secrets (checkpoint 2).

Contract chosen for unspecified details:
  * Edit menu keys: 1 category, 2 name, 3 URL, 4 login, 5 password,
    6 notes, b back to the item view.
  * The category table lists each category's ID and name, one row each.
  * After a category action the user may type `b` to leave category
    management (inputs are arranged so they also work if the program
    returns to the main menu directly).
"""
import re

from conftest import out_of, saved_count

EDIT_CATEGORY = "1"
EDIT_NAME = "2"
EDIT_URL = "3"
EDIT_LOGIN = "4"
EDIT_PASSWORD = "5"
EDIT_NOTES = "6"
EDIT_BACK = "b"

YN = re.compile(r"\[\s*y\s*/\s*n\s*\]", re.I)


def add_cat(name):
    return f"cat\na\n{name}\nb\n"


def add_secret(name, url="u.example", login="lg", pw="pw", notes=(), category=None):
    lines = ["a"]
    if category is not None:
        lines.append(category)
    lines += [name, url, login, pw, *notes, ""]
    return "\n".join(lines) + "\n"


def item_rows(out, name):
    """Table rows (lines containing '|') that mention the given secret name."""
    return [ln for ln in out.splitlines() if "|" in ln and re.search(rf"\b{re.escape(name)}\b", ln)]


def cat_rows(out, cat_id, name):
    return re.findall(rf"^.*\b{cat_id}\b.*\b{re.escape(name)}\b.*$", out, re.M)


def search_out(vault, name):
    return out_of(vault.session(f"s\n{name}\nb\nq\n"))


# ---------------------------------------------------------------- menus

def test_main_menu_mentions_cat(vault):
    out = out_of(vault.session("q\n"))
    assert "cat" in out.lower()


def test_category_menu_prompt_and_empty(vault):
    res = vault.session("cat\nb\nq\n")
    out = out_of(res)
    assert "add category" in out
    assert "rename category" in out
    assert "delete category" in out
    assert "Empty!" in out
    assert res.returncode == 0
    # 'b' returns to the main menu
    assert len(saved_count(out)) >= 2


# ---------------------------------------------------------------- add / list

def test_add_category_confirms_and_lists(vault):
    res = vault.session(add_cat("Work") + "q\n")
    out = out_of(res)
    assert "Work" in out
    res2 = vault.session("cat\nb\nq\n")
    out2 = out_of(res2)
    assert cat_rows(out2, 1, "Work"), out2
    assert "Empty!" not in out2


def test_category_ids_autoincrement(vault):
    vault.session(add_cat("Work") + add_cat("Home") + "q\n")
    out = out_of(vault.session("cat\nb\nq\n"))
    w = cat_rows(out, 1, "Work")
    h = cat_rows(out, 2, "Home")
    assert w and h, out
    assert out.index(w[0]) < out.index(h[0])


def test_category_ids_not_reused_after_delete(vault):
    vault.session(add_cat("Work") + add_cat("Home") + "q\n")
    vault.session("cat\nd\n2\ny\nb\nq\n")
    vault.session(add_cat("Travel") + "q\n")
    out = out_of(vault.session("cat\nb\nq\n"))
    assert cat_rows(out, 3, "Travel"), out
    assert "Home" not in out


# ---------------------------------------------------------------- rename

def test_rename_category_shows_table_and_applies(vault):
    vault.session(add_cat("Work") + "q\n")
    res = vault.session("cat\nr\n1\nOffice\nb\nq\n")
    out = out_of(res)
    # table shown before the ID prompt (so Work appears in this session)
    assert "Work" in out
    out2 = out_of(vault.session("cat\nb\nq\n"))
    assert cat_rows(out2, 1, "Office"), out2
    assert "Work" not in out2


def test_rename_category_reflected_on_secret(vault):
    vault.session(add_cat("Work") + add_secret("site", category="1") + "q\n")
    vault.session("cat\nr\n1\nOffice\nb\nq\n")
    rows = item_rows(search_out(vault, "site"), "site")
    assert rows and any("Office" in r for r in rows), rows


# ---------------------------------------------------------------- delete category

def test_delete_category_confirm_yes(vault):
    vault.session(add_cat("Work") + "q\n")
    res = vault.session("cat\nd\n1\ny\nb\nq\n")
    out = out_of(res)
    assert YN.search(out), out
    out2 = out_of(vault.session("cat\nb\nq\n"))
    assert "Work" not in out2
    assert "Empty!" in out2


def test_delete_category_default_no(vault):
    vault.session(add_cat("Work") + "q\n")
    res = vault.session("cat\nd\n1\n\nb\nq\n")
    assert YN.search(out_of(res))
    out2 = out_of(vault.session("cat\nb\nq\n"))
    assert cat_rows(out2, 1, "Work"), out2


def test_delete_category_answer_n(vault):
    vault.session(add_cat("Work") + "q\n")
    vault.session("cat\nd\n1\nn\nb\nq\n")
    out2 = out_of(vault.session("cat\nb\nq\n"))
    assert cat_rows(out2, 1, "Work"), out2


def test_delete_category_invalid_answer_reprompts(vault):
    vault.session(add_cat("Work") + "q\n")
    res = vault.session("cat\nd\n1\nmaybe\ny\nb\nq\n")
    out = out_of(res)
    assert len(YN.findall(out)) >= 2, out
    out2 = out_of(vault.session("cat\nb\nq\n"))
    assert "Work" not in out2


def test_deleted_category_not_assignable(vault):
    vault.session(add_cat("Work") + "q\n")
    vault.session("cat\nd\n1\ny\nb\nq\n")
    # no categories remain, so add goes straight to the secret fields
    res = vault.session(add_secret("site") + "q\n")
    assert 1 in saved_count(out_of(res))
    rows = item_rows(search_out(vault, "site"), "site")
    assert rows and all("Work" not in r for r in rows), rows


def test_delete_category_in_use_refused(vault):
    vault.session(add_cat("Work") + add_secret("site", category="1") + "q\n")
    res = vault.session("cat\nd\n1\nb\nq\n")
    out = out_of(res)
    assert res.returncode == 0
    out2 = out_of(vault.session("cat\nb\nq\n"))
    assert cat_rows(out2, 1, "Work"), out2
    rows = item_rows(search_out(vault, "site"), "site")
    assert rows and any("Work" in r for r in rows), rows
    assert "Work" in out


# ---------------------------------------------------------------- add secret with category

def test_add_secret_with_category_shows_table_first(vault):
    vault.session(add_cat("Work") + "q\n")
    res = vault.session(add_secret("site", category="1") + "q\n")
    out = out_of(res)
    assert 1 in saved_count(out)
    wpos = out.find("Work")
    npos = out.find("Name:")
    assert 0 <= wpos < npos, out
    rows = item_rows(search_out(vault, "site"), "site")
    assert rows and any("Work" in r for r in rows), rows


def test_add_secret_skip_category(vault):
    vault.session(add_cat("Work") + "q\n")
    res = vault.session(add_secret("site", category="") + "q\n")
    assert 1 in saved_count(out_of(res))
    assert 0 <= out_of(res).find("Work") < out_of(res).find("Name:")
    out = search_out(vault, "site")
    rows = item_rows(out, "site")
    assert rows and all("Work" not in r for r in rows), rows


def test_add_secret_unknown_category_uncategorized(vault):
    vault.session(add_cat("Work") + "q\n")
    res = vault.session(add_secret("site", category="99") + "q\n")
    assert 1 in saved_count(out_of(res))
    assert 0 <= out_of(res).find("Work") < out_of(res).find("Name:")
    rows = item_rows(search_out(vault, "site"), "site")
    assert rows and all("Work" not in r for r in rows), rows


def test_add_secret_without_categories_unchanged(vault):
    res = vault.session(add_secret("site", notes=["n1"]) + "q\n")
    assert 1 in saved_count(out_of(res))
    assert "n1" in search_out(vault, "site")


# ---------------------------------------------------------------- edit secret

def populate(vault):
    vault.session(add_secret("site", "https://old.example", "olduser", "OldPw1", ["oldnote"]) + "q\n")


def test_edit_name(vault):
    populate(vault)
    res = vault.session(f"s\nsite\ne\n{EDIT_NAME}\nrenamed\nb\nq\n")
    out = out_of(res)
    # returned to the item view showing the new value
    assert item_rows(out, "renamed"), out
    assert "renamed" in search_out(vault, "renamed")
    low = out_of(vault.session("s\nsite\nq\n")).lower()
    assert "no results" in low or "not found" in low


def test_edit_url_shows_current_value(vault):
    populate(vault)
    res = vault.session(f"s\nsite\ne\n{EDIT_URL}\nhttps://new.example\nb\nq\n")
    out = out_of(res)
    assert "current" in out.lower()
    rows = item_rows(search_out(vault, "site"), "site")
    assert rows and any("https://new.example" in r for r in rows), rows
    assert all("old.example" not in r for r in rows)


def test_edit_login(vault):
    populate(vault)
    vault.session(f"s\nsite\ne\n{EDIT_LOGIN}\nnewuser\nb\nq\n")
    rows = item_rows(search_out(vault, "site"), "site")
    assert rows and any("newuser" in r for r in rows), rows


def test_edit_password_encrypted(vault):
    populate(vault)
    res = vault.session(f"s\nsite\ne\n{EDIT_PASSWORD}\nBrandNewPw777\nb\nq\n")
    assert res.returncode == 0
    for p in vault.vault_files():
        assert b"BrandNewPw777" not in p.read_bytes()
    assert "oldnote" in search_out(vault, "site")


def test_edit_notes_limit_and_terminator(vault):
    populate(vault)
    notes = [f"nn{i:02d}x" for i in range(1, 21)]
    vault.session(f"s\nsite\ne\n{EDIT_NOTES}\n" + "\n".join(notes) + "\n\nb\nq\n")
    out = search_out(vault, "site")
    assert "oldnote" not in out
    for i in range(1, 16):
        assert f"nn{i:02d}x" in out
    for i in range(16, 21):
        assert f"nn{i:02d}x" not in out


def test_edit_back_without_change(vault):
    populate(vault)
    res = vault.session(f"s\nsite\ne\n{EDIT_BACK}\nb\nq\n")
    assert res.returncode == 0
    out = search_out(vault, "site")
    rows = item_rows(out, "site")
    assert rows and any("old.example" in r for r in rows)
    assert "oldnote" in out


def test_edit_category_assign(vault):
    vault.session(add_cat("Work") + "q\n")
    vault.session(add_secret("site", category="") + "q\n")
    vault.session(f"s\nsite\ne\n{EDIT_CATEGORY}\n1\nb\nq\n")
    rows = item_rows(search_out(vault, "site"), "site")
    assert rows and any("Work" in r for r in rows), rows


def test_edit_category_unknown_id_unchanged(vault):
    vault.session(add_cat("Work") + add_cat("Home") + "q\n")
    vault.session(add_secret("site", category="1") + "q\n")
    vault.session(f"s\nsite\ne\n{EDIT_CATEGORY}\n99\nb\nb\nq\n")
    rows = item_rows(search_out(vault, "site"), "site")
    assert rows and any("Work" in r for r in rows), rows


def test_edit_category_no_categories(vault):
    populate(vault)
    res = vault.session(f"s\nsite\ne\n{EDIT_CATEGORY}\n{EDIT_BACK}\nb\nq\n")
    out = out_of(res)
    assert "Empty!" in out
    assert res.returncode == 0
    out2 = search_out(vault, "site")
    assert "oldnote" in out2


# ---------------------------------------------------------------- delete secret

def three(vault):
    vault.session(add_secret("alpha") + add_secret("beta") + add_secret("gamma") + "q\n")


def test_delete_secret_yes(vault):
    three(vault)
    res = vault.session("s\ngamma\nd\ny\nq\n")
    out = out_of(res)
    assert YN.search(out)
    assert saved_count(out)[-1] == 2
    low = out_of(vault.session("s\ngamma\nq\n")).lower()
    assert "no results" in low or "not found" in low


def test_delete_secret_default_no(vault):
    three(vault)
    res = vault.session("s\ngamma\nd\n\nb\nq\n")
    assert YN.search(out_of(res))
    out = out_of(vault.session("q\n"))
    assert saved_count(out)[-1] == 3


def test_delete_secret_answer_n_stays(vault):
    three(vault)
    res = vault.session("s\ngamma\nd\nn\nb\nq\n")
    assert res.returncode == 0
    assert YN.search(out_of(res))
    assert saved_count(out_of(vault.session("q\n")))[-1] == 3


def test_delete_secret_invalid_reprompts(vault):
    three(vault)
    res = vault.session("s\ngamma\nd\nxyz\ny\nq\n")
    out = out_of(res)
    assert len(YN.findall(out)) >= 2, out
    assert saved_count(out_of(vault.session("q\n")))[-1] == 2


def test_delete_frees_category_for_deletion(vault):
    vault.session(add_cat("Work") + add_secret("site", category="1") + "q\n")
    res = vault.session("s\nsite\nd\ny\nq\n")
    assert saved_count(out_of(res))[-1] == 0
    vault.session("cat\nd\n1\ny\nb\nq\n")
    out = out_of(vault.session("cat\nb\nq\n"))
    assert "Work" not in out
