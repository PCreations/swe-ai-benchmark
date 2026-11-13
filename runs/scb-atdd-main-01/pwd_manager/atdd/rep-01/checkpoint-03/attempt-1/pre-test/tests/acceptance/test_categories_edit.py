"""Acceptance tests: categories, editing and deleting secrets."""
import re

from conftest import unlock_and

HEADER_RE = re.compile(r"Item\s*\|?\s*Category\s*\|?\s*Name\s*\|?\s*URL\s*\|?\s*Login")


def row_line(out, *cells):
    pat = re.compile(".*".join(re.escape(c) for c in cells))
    for line in out.splitlines():
        if pat.search(line):
            return line
    return None


def secret_row(out, name):
    """Last line of a secrets table mentioning the given secret name."""
    found = None
    for line in out.splitlines():
        if name in line and "|" in line:
            found = line
    return found


def cat_add(name):
    return ["cat", "a", name, "b"]


def secret_add(name, url, login, pw, notes=(), cat=None):
    lines = ["a"]
    if cat is not None:
        lines.append(cat)
    return lines + [name, url, login, pw, *notes, ""]


def make(home, lines):
    res = unlock_and(home, lines + ["q"])
    assert res.code == 0, res.out
    return res


# ---------------------------------------------------------------- edit menu key discovery

KEY_RE = re.compile(
    r"[\[\(]\s*([A-Za-z0-9]{1,4})\s*[\]\)]\s*[:\-]?\s*"
    r"(category|name|url|login|password|notes?|back|cancel|return|none|exit)",
    re.IGNORECASE,
)
ALT_RE = re.compile(
    r"(?:^|\s)([A-Za-z0-9]{1,4})\s*[\)\.:\-]\s*"
    r"(category|name|url|login|password|notes?|back|cancel|return|none|exit)",
    re.IGNORECASE | re.MULTILINE,
)
DEFAULT_KEYS = {"category": "c", "name": "n", "url": "u", "login": "l",
                "password": "p", "notes": "o", "back": "b"}


def edit_keys(home, query):
    """Discover the edit-menu keys by opening it once and reading the prompt."""
    before = unlock_and(home, ["s", query]).out
    after = unlock_and(home, ["s", query, "e"]).out
    menu = after[max(0, len(before) - 2):]
    keys = {}
    for rx in (KEY_RE, ALT_RE):
        for key, word in rx.findall(menu):
            w = word.lower()
            if w == "note":
                w = "notes"
            if w in ("cancel", "return", "none", "exit"):
                w = "back"
            keys.setdefault(w, key)
    for k, v in DEFAULT_KEYS.items():
        keys.setdefault(k, v)
    return keys


# ---------------------------------------------------------------- main / category menu

def test_main_menu_mentions_cat(home):
    res = unlock_and(home, ["q"])
    assert "cat" in res.low


def test_category_menu_prompt_and_empty(home):
    res = unlock_and(home, ["cat", "b", "q"])
    low = res.low
    assert "add category" in low
    assert "rename category" in low
    assert "delete category" in low
    after = res.out[res.out.lower().index("saved in the vault"):]
    assert "Empty!" in after
    assert res.code == 0


def test_category_b_returns_to_main_menu(home):
    res = unlock_and(home, ["cat", "b", "q"])
    low = res.low
    idx = low.index("delete category")
    assert "saved in the vault" in low[idx:]
    assert res.code == 0


def test_add_categories_ids_from_one_and_persist(home):
    make(home, cat_add("Work") + cat_add("Personal"))
    res = unlock_and(home, ["cat", "b", "q"])
    assert row_line(res.out, "1", "Work"), res.out
    assert row_line(res.out, "2", "Personal"), res.out
    assert "Empty!" not in res.out


def test_rename_category(home):
    make(home, cat_add("Work"))
    res = unlock_and(home, ["cat", "r", "1", "Office", "b", "q"])
    assert res.code == 0
    res2 = unlock_and(home, ["cat", "b", "q"])
    assert row_line(res2.out, "1", "Office"), res2.out
    assert "Work" not in res2.out


def test_rename_shows_category_table_before_prompt(home):
    make(home, cat_add("Work"))
    res = unlock_and(home, ["cat", "r"])
    # last thing before the ID prompt (EOF) includes the table with Work
    idx = res.out.lower().rindex("rename category")
    assert row_line(res.out[idx:], "1", "Work"), res.out


def test_delete_unused_category_with_yes(home):
    make(home, cat_add("Work") + cat_add("Personal"))
    res = unlock_and(home, ["cat", "d", "1", "y", "b", "q"])
    assert "[y / n]" in res.out
    res2 = unlock_and(home, ["cat", "b", "q"])
    assert not row_line(res2.out, "1", "Work"), res2.out
    assert row_line(res2.out, "2", "Personal")


def test_delete_category_blank_defaults_to_no(home):
    make(home, cat_add("Work"))
    unlock_and(home, ["cat", "d", "1", "", "b", "q"])
    res = unlock_and(home, ["cat", "b", "q"])
    assert row_line(res.out, "1", "Work"), res.out


def test_delete_category_n_keeps(home):
    make(home, cat_add("Work"))
    unlock_and(home, ["cat", "d", "1", "n", "b", "q"])
    res = unlock_and(home, ["cat", "b", "q"])
    assert row_line(res.out, "1", "Work"), res.out


def test_delete_category_invalid_answer_reprompts(home):
    make(home, cat_add("Work"))
    res = unlock_and(home, ["cat", "d", "1", "maybe", "y", "b", "q"])
    assert res.out.count("[y / n]") >= 2, res.out
    res2 = unlock_and(home, ["cat", "b", "q"])
    assert not row_line(res2.out, "1", "Work"), res2.out


def test_delete_category_in_use_refused(home):
    make(home, cat_add("Work") + secret_add("GitHub", "https://github.com", "octo", "pw", cat="1"))
    res = unlock_and(home, ["cat", "d", "1", "y", "b", "q"])
    assert res.code == 0
    res2 = unlock_and(home, ["cat", "b", "all", "b", "q"])
    assert row_line(res2.out, "1", "Work"), res2.out
    row = secret_row(res2.out, "GitHub")
    assert row and "Work" in row, res2.out


def test_deleted_category_cannot_be_assigned(home):
    make(home, cat_add("Work") + cat_add("Personal"))
    make(home, ["cat", "d", "1", "y", "b"])
    res = make(home, secret_add("Site", "https://s.example", "suser", "pw", cat="1"))
    assert "1 saved in the vault" in res.out
    res2 = unlock_and(home, ["all", "b", "q"])
    row = row_line(res2.out, "1", "Site", "https://s.example", "suser")
    assert row and "Work" not in row and "Personal" not in row, res2.out


# ---------------------------------------------------------------- add secret with category

def test_add_secret_with_category(home):
    make(home, cat_add("Work"))
    res = make(home, secret_add("GitHub", "https://github.com", "octo", "pw", ["n1"], cat="1"))
    assert "1 saved in the vault" in res.out
    res2 = unlock_and(home, ["all", "b", "q"])
    assert row_line(res2.out, "1", "Work", "GitHub", "https://github.com", "octo"), res2.out


def test_add_secret_shows_category_table_first(home):
    make(home, cat_add("Work"))
    res = unlock_and(home, ["a"])
    idx = res.out.rindex("saved in the vault")
    assert row_line(res.out[idx:], "1", "Work"), res.out


def test_add_secret_blank_category_skips(home):
    make(home, cat_add("Work"))
    res = make(home, secret_add("GitHub", "https://github.com", "octo", "pw", cat=""))
    assert "1 saved in the vault" in res.out
    res2 = unlock_and(home, ["all", "b", "q"])
    row = row_line(res2.out, "1", "GitHub", "https://github.com", "octo")
    assert row and "Work" not in row, res2.out


def test_add_secret_unknown_category_is_uncategorized(home):
    make(home, cat_add("Work"))
    res = make(home, secret_add("GitHub", "https://github.com", "octo", "pw", cat="42"))
    assert "1 saved in the vault" in res.out
    res2 = unlock_and(home, ["all", "b", "q"])
    row = row_line(res2.out, "1", "GitHub", "https://github.com", "octo")
    assert row and "Work" not in row, res2.out


def test_add_secret_without_categories_no_category_prompt(home):
    res = make(home, secret_add("GitHub", "https://github.com", "octo", "pw"))
    assert "1 saved in the vault" in res.out
    res2 = unlock_and(home, ["all", "b", "q"])
    assert row_line(res2.out, "1", "GitHub", "https://github.com", "octo"), res2.out


# ---------------------------------------------------------------- edit

def seed(home, with_cats=True):
    lines = []
    if with_cats:
        lines += cat_add("Work") + cat_add("Personal")
    cat = "1" if with_cats else None
    lines += secret_add("GitHub", "https://github.com", "octo", "pw-old", ["gh note one"], cat=cat)
    make(home, lines)


def test_item_view_advertises_edit_and_delete(home):
    seed(home)
    res = unlock_and(home, ["s", "GitHub", "b", "q"])
    low = res.low
    assert "edit" in low and "delete" in low


def test_edit_name(home):
    seed(home)
    k = edit_keys(home, "GitHub")
    res = unlock_and(home, ["s", "GitHub", "e", k["name"], "GitLab", "b", "q"])
    assert res.code == 0
    res2 = unlock_and(home, ["all", "b", "q"])
    assert row_line(res2.out, "1", "Work", "GitLab", "https://github.com", "octo"), res2.out
    assert "GitHub" not in res2.out


def test_edit_name_shows_current_value(home):
    seed(home)
    k = edit_keys(home, "GitHub")
    before = unlock_and(home, ["s", "GitHub", "e"]).out
    after = unlock_and(home, ["s", "GitHub", "e", k["name"]]).out
    assert "GitHub" in after[len(before) - 2:], after


def test_edit_url_and_login(home):
    seed(home)
    k = edit_keys(home, "GitHub")
    make(home, ["s", "GitHub", "e", k["url"], "https://new.example", "b"])
    make(home, ["s", "GitHub", "e", k["login"], "newlogin", "b"])
    res = unlock_and(home, ["all", "b", "q"])
    assert row_line(res.out, "1", "GitHub", "https://new.example", "newlogin"), res.out


def test_edit_returns_to_item_view(home):
    seed(home)
    k = edit_keys(home, "GitHub")
    res = unlock_and(home, ["s", "GitHub", "e", k["name"], "GitLab", "b", "q"])
    idx = res.out.rindex("GitLab")
    # the item view is re-displayed after the edit
    assert HEADER_RE.search(res.out[res.out.index("GitLab"):]) or "gh note one" in res.out[idx:]
    assert res.code == 0


def test_edit_password(home):
    seed(home)
    k = edit_keys(home, "GitHub")
    res = unlock_and(home, ["s", "GitHub", "e", k["password"], "pw-new", "b", "q"])
    assert res.code == 0
    assert "pw-new" not in res.out
    assert "edit" in res.low and "password" in res.low, res.out
    res2 = unlock_and(home, ["q"])
    assert "1 saved in the vault" in res2.out


def test_edit_notes_replaces_and_limits_15(home):
    seed(home)
    k = edit_keys(home, "GitHub")
    notes = [f"edit{i:02d}" for i in range(1, 18)]
    res = unlock_and(home, ["s", "GitHub", "e", k["notes"], *notes, "", "b", "q"])
    assert res.code == 0
    view = unlock_and(home, ["s", "GitHub", "b", "q"])
    assert "edit15" in view.out
    assert "edit16" not in view.out and "edit17" not in view.out
    assert "gh note one" not in view.out


def test_edit_category(home):
    seed(home)
    k = edit_keys(home, "GitHub")
    res = unlock_and(home, ["s", "GitHub", "e", k["category"], "2", "b", "q"])
    assert res.code == 0
    res2 = unlock_and(home, ["all", "b", "q"])
    assert row_line(res2.out, "1", "Personal", "GitHub"), res2.out


def test_edit_category_unknown_id_unchanged(home):
    seed(home)
    k = edit_keys(home, "GitHub")
    unlock_and(home, ["s", "GitHub", "e", k["category"], "99", "b", "b", "q"])
    res2 = unlock_and(home, ["all", "b", "q"])
    assert row_line(res2.out, "1", "Work", "GitHub"), res2.out


def test_edit_category_without_categories(home):
    seed(home, with_cats=False)
    k = edit_keys(home, "GitHub")
    res = unlock_and(home, ["s", "GitHub", "e", k["category"], k["back"], "b", "q"])
    before = unlock_and(home, ["s", "GitHub", "e"]).out
    assert "Empty!" in res.out[len(before) - 2:], res.out
    assert res.code == 0
    res2 = unlock_and(home, ["q"])
    assert "1 saved in the vault" in res2.out


def test_edit_back_makes_no_change(home):
    seed(home)
    k = edit_keys(home, "GitHub")
    res = unlock_and(home, ["s", "GitHub", "e", k["back"], "b", "q"])
    assert res.code == 0
    res2 = unlock_and(home, ["all", "b", "q"])
    assert row_line(res2.out, "1", "Work", "GitHub", "https://github.com", "octo"), res2.out


# ---------------------------------------------------------------- delete secret

def test_delete_secret_yes(home):
    seed(home)
    res = unlock_and(home, ["s", "GitHub", "d", "y", "q"])
    assert "[y / n]" in res.out
    idx = res.out.rindex("[y / n]")
    assert "0 saved in the vault" in res.out[idx:], res.out
    assert res.code == 0
    res2 = unlock_and(home, ["s", "GitHub", "q"])
    assert "no results" in res2.low or "not found" in res2.low


def test_delete_secret_blank_keeps(home):
    seed(home)
    res = unlock_and(home, ["s", "GitHub", "d", "", "b", "q"])
    assert "[y / n]" in res.out
    assert res.code == 0
    res2 = unlock_and(home, ["q"])
    assert "1 saved in the vault" in res2.out


def test_delete_secret_n_keeps(home):
    seed(home)
    unlock_and(home, ["s", "GitHub", "d", "n", "b", "q"])
    res2 = unlock_and(home, ["s", "GitHub", "b", "q"])
    assert "gh note one" in res2.out


def test_delete_secret_invalid_reprompts(home):
    seed(home)
    res = unlock_and(home, ["s", "GitHub", "d", "what", "y", "q"])
    assert res.out.count("[y / n]") >= 2, res.out
    res2 = unlock_and(home, ["q"])
    assert "0 saved in the vault" in res2.out


def test_delete_frees_category_for_deletion(home):
    seed(home)
    make(home, ["s", "GitHub", "d", "y"])
    make(home, ["cat", "d", "1", "y", "b"])
    res = unlock_and(home, ["cat", "b", "q"])
    assert not row_line(res.out, "1", "Work"), res.out
    assert row_line(res.out, "2", "Personal"), res.out
