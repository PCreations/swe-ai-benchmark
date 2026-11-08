"""Acceptance tests: categories, item edit and item delete (checkpoint 2)."""
import re

import pytest

YN_RE = re.compile(r"\[\s*y\s*/\s*n\s*\]", re.IGNORECASE)
CLEAR_RE = re.compile(r"\x1b\[2J|\x1bc")

FIELDS = ["category", "name", "url", "login", "password", "notes"]
BACK_WORDS = ["back", "return", "cancel", "exit", "done"]


# ---------------------------------------------------------------- helpers


def add_category(v, name):
    return v.session(["cat", "a", name, "b", "q"])


def add_secret(v, cat, name, url, login, password, notes=()):
    """Add a secret when at least one category exists (cat may be '')."""
    return v.session(["a", cat, name, url, login, password] + list(notes) + ["", "q"])


def list_categories(v):
    r = v.session(["cat", "b", "q"])
    return r


def row_line(text, *needles):
    lines = [l for l in text.splitlines() if all(n in l for n in needles)]
    return lines


def new_output(v, prefix_lines, extra_lines):
    """Output produced by extra_lines after prefix_lines (EOF ends both runs)."""
    a = v.session(prefix_lines).out
    b = v.session(prefix_lines + extra_lines).out
    i = 0
    n = min(len(a), len(b))
    while i < n and a[i] == b[i]:
        i += 1
    return b[i:]


def parse_menu(text):
    """Map field/back -> key from a menu prompt like '[c] category  [n] name ...'."""
    patterns = [
        r"\[\s*([^\]\s]+)\s*\]\s*([^\[\n]*)",
        r"\(\s*([^)\s]+)\s*\)\s*([^\(\n]*)",
        r"(?m)^\s*([A-Za-z0-9]{1,3})\s*[.):\-=]\s*(.*)$",
        r"\b([A-Za-z0-9]{1,3})\s*[:=\-]\s*([A-Za-z][^,;|\n]*)",
    ]
    for pat in patterns:
        mapping = {}
        for key, label in re.findall(pat, text):
            words = re.findall(r"[a-z]+", (key + label).lower()) + re.findall(
                r"[a-z]+", label.lower()
            )
            for w in words:
                hit = None
                for f in FIELDS:
                    if w == f or (f == "notes" and w == "note"):
                        hit = f
                for b in BACK_WORDS:
                    if w == b:
                        hit = "back"
                if hit and hit not in mapping:
                    mapping[hit] = key
                    break
        if all(f in mapping for f in FIELDS) and "back" in mapping:
            return mapping
    return None


def edit_keys(v, query):
    text = new_output(v, ["s", query], ["e"])
    mapping = parse_menu(text)
    assert mapping, f"could not identify edit menu options in:\n{text}"
    return mapping


@pytest.fixture
def cat_vault(ready_vault):
    v = ready_vault
    add_category(v, "Work")
    add_category(v, "Home")
    return v


@pytest.fixture
def cat_secret(cat_vault):
    v = cat_vault
    add_secret(v, "", "GitHub", "https://github.com", "alice", "pw-gh", ["gh note"])
    return v


# ---------------------------------------------------------------- category menu


def test_main_menu_mentions_cat(ready_vault):
    r = ready_vault.session(["q"])
    assert "cat" in r.out.lower()


def test_category_menu_empty_prompt_and_back(ready_vault):
    r = ready_vault.session(["cat", "b", "q"])
    low = r.out.lower()
    assert "add category" in low
    assert "rename category" in low
    assert "delete category" in low
    assert "Empty!" in r.out
    assert r.out.count("0 saved in the vault") >= 2
    assert r.returncode == 0


def test_category_menu_clears_screen(ready_vault):
    raw = ready_vault.session(["cat", "b", "q"]).raw
    screens = CLEAR_RE.split(raw)
    # some cleared screen shows the category menu
    assert any(
        "add category" in sc.lower() and "saved in the vault" not in sc
        for sc in screens[1:]
    ), raw


def test_add_category_persists_with_id(ready_vault):
    r = add_category(ready_vault, "Work")
    assert r.returncode == 0
    r = list_categories(ready_vault)
    lines = row_line(r.out, "Work")
    assert lines, r.out
    assert re.search(r"\b1\b", lines[0])
    assert "Empty!" not in r.out


def test_category_ids_autoincrement(cat_vault):
    r = list_categories(cat_vault)
    work = row_line(r.out, "Work")
    home = row_line(r.out, "Home")
    assert work and home, r.out
    assert re.search(r"\b1\b", work[0])
    assert re.search(r"\b2\b", home[0])


def test_rename_category(cat_vault):
    r = cat_vault.session(["cat", "r", "1", "Office", "b", "q"])
    assert r.returncode == 0
    r = list_categories(cat_vault)
    assert row_line(r.out, "Office")
    assert not row_line(r.out, "Work")
    assert row_line(r.out, "Home")
    assert re.search(r"\b1\b", row_line(r.out, "Office")[0])


def test_rename_shows_table_before_id_prompt(cat_vault):
    text = new_output(cat_vault, ["cat"], ["r"])
    assert "Work" in text and "Home" in text, text


def test_delete_shows_table_before_id_prompt(cat_vault):
    text = new_output(cat_vault, ["cat"], ["d"])
    assert "Work" in text and "Home" in text, text


def test_delete_unused_category_confirm_yes(cat_vault):
    r = cat_vault.session(["cat", "d", "2", "y", "b", "q"])
    assert YN_RE.search(r.out), r.out
    r = list_categories(cat_vault)
    assert row_line(r.out, "Work")
    assert not row_line(r.out, "Home")


def test_delete_category_default_no(cat_vault):
    r = cat_vault.session(["cat", "d", "2", "", "b", "q"])
    assert YN_RE.search(r.out)
    r = list_categories(cat_vault)
    assert row_line(r.out, "Home")


def test_delete_category_explicit_no(cat_vault):
    cat_vault.session(["cat", "d", "2", "n", "b", "q"])
    r = list_categories(cat_vault)
    assert row_line(r.out, "Home")


def test_delete_category_invalid_answer_reprompts(cat_vault):
    r = cat_vault.session(["cat", "d", "2", "maybe", "y", "b", "q"])
    assert len(YN_RE.findall(r.out)) >= 2, r.out
    r = list_categories(cat_vault)
    assert not row_line(r.out, "Home")
    assert row_line(r.out, "Work")


def test_delete_last_category_shows_empty(ready_vault):
    add_category(ready_vault, "Solo")
    ready_vault.session(["cat", "d", "1", "y", "b", "q"])
    r = list_categories(ready_vault)
    assert "Empty!" in r.out
    assert "Solo" not in r.out


def test_deleted_category_not_offered_for_new_secret(cat_vault):
    cat_vault.session(["cat", "d", "2", "y", "b", "q"])
    r = cat_vault.session(["a", "2", "Box", "https://box.example", "bo", "pw", "", "q"])
    assert "Home" not in r.out
    assert "Work" in r.out
    r = cat_vault.session(["s", "Box", "b", "q"])
    assert not row_line(r.out, "Box", "Home")


def test_delete_in_use_category_refused(cat_vault):
    add_secret(cat_vault, "1", "GitHub", "https://github.com", "alice", "pw")
    r = cat_vault.session(["cat", "d", "1", "y", "b", "q"])
    assert r.returncode == 0
    r = list_categories(cat_vault)
    assert row_line(r.out, "Work")
    r = cat_vault.session(["s", "GitHub", "b", "q"])
    assert row_line(r.out, "GitHub", "Work"), r.out
    # still assignable
    r = cat_vault.session(["a", "1", "Other", "https://o.example", "oo", "pw", "", "q"])
    r = cat_vault.session(["s", "Other", "b", "q"])
    assert row_line(r.out, "Other", "Work")


# ---------------------------------------------------------------- add with category


def test_add_secret_with_category(cat_vault):
    r = add_secret(cat_vault, "1", "GitHub", "https://github.com", "alice", "pw", ["n1"])
    assert "Work" in r.out and "Home" in r.out  # category table shown first
    assert "1 saved in the vault" in r.out
    r = cat_vault.session(["s", "GitHub", "b", "q"])
    lines = row_line(r.out, "GitHub", "alice")
    assert lines and "Work" in lines[0], r.out
    assert "n1" in r.out


def test_add_secret_category_shown_in_show_all(cat_vault):
    add_secret(cat_vault, "2", "GitHub", "https://github.com", "alice", "pw")
    r = cat_vault.session(["all", "b", "q"])
    lines = row_line(r.out, "GitHub", "alice")
    assert lines and "Home" in lines[0]


def test_add_secret_skip_category(cat_vault):
    r = add_secret(cat_vault, "", "GitHub", "https://github.com", "alice", "pw", ["n1"])
    assert "1 saved in the vault" in r.out
    r = cat_vault.session(["s", "GitHub", "b", "q"])
    lines = row_line(r.out, "GitHub", "alice")
    assert lines and "Work" not in lines[0] and "Home" not in lines[0]
    assert "n1" in r.out


def test_add_secret_unknown_category_uncategorized(cat_vault):
    r = add_secret(cat_vault, "99", "GitHub", "https://github.com", "alice", "pw", ["n1"])
    assert "1 saved in the vault" in r.out
    r = cat_vault.session(["s", "GitHub", "b", "q"])
    lines = row_line(r.out, "GitHub", "alice")
    assert lines and "Work" not in lines[0] and "Home" not in lines[0]
    cells = [c.strip() for c in re.split(r"\s{2,}|\|", lines[0]) if c.strip()]
    assert cells[:4] == ["1", "GitHub", "https://github.com", "alice"]


def test_add_secret_no_categories_skips_selection(ready_vault):
    r = ready_vault.session(["a", "Plain", "https://p.example", "pl", "pw", "nn", "", "q"])
    assert "1 saved in the vault" in r.out
    r = ready_vault.session(["s", "Plain", "b", "q"])
    assert row_line(r.out, "Plain", "https://p.example", "pl")
    assert "nn" in r.out


# ---------------------------------------------------------------- edit


def test_edit_name(cat_secret):
    k = edit_keys(cat_secret, "GitHub")
    r = cat_secret.session(["s", "GitHub", "e", k["name"], "GitHub2", "b", "q"])
    assert r.returncode == 0
    r = cat_secret.session(["s", "GitHub2", "b", "q"])
    assert row_line(r.out, "GitHub2", "alice")
    assert "1 saved in the vault" in r.out


def test_edit_shows_current_value(cat_secret):
    k = edit_keys(cat_secret, "GitHub")
    text = new_output(cat_secret, ["s", "GitHub", "e"], [k["url"]])
    assert "https://github.com" in text


def test_edit_url_and_login(cat_secret):
    k = edit_keys(cat_secret, "GitHub")
    cat_secret.session(["s", "GitHub", "e", k["url"], "https://gh.example", "b", "q"])
    cat_secret.session(["s", "GitHub", "e", k["login"], "alice2", "b", "q"])
    r = cat_secret.session(["s", "GitHub", "b", "q"])
    assert row_line(r.out, "GitHub", "https://gh.example", "alice2"), r.out


def test_edit_returns_to_item_view(cat_secret):
    k = edit_keys(cat_secret, "GitHub")
    # after the edit we are in the item view: 'e' again opens the edit menu
    r = cat_secret.session(
        ["s", "GitHub", "e", k["login"], "bob", "e", k["url"], "https://x.example", "b", "q"]
    )
    assert r.returncode == 0
    r = cat_secret.session(["s", "GitHub", "b", "q"])
    assert row_line(r.out, "GitHub", "https://x.example", "bob"), r.out


def test_edit_password_keeps_secret(cat_secret):
    k = edit_keys(cat_secret, "GitHub")
    r = cat_secret.session(["s", "GitHub", "e", k["password"], "new-pw-123", "b", "q"])
    assert r.returncode == 0
    assert "new-pw-123" not in r.out
    blob = b"".join(cat_secret.files().values())
    assert b"new-pw-123" not in blob
    r = cat_secret.session(["s", "GitHub", "b", "q"])
    assert row_line(r.out, "GitHub", "alice")


def test_edit_notes(cat_secret):
    k = edit_keys(cat_secret, "GitHub")
    cat_secret.session(["s", "GitHub", "e", k["notes"], "fresh-a", "fresh-b", "", "b", "q"])
    r = cat_secret.session(["s", "GitHub", "b", "q"])
    assert "fresh-a" in r.out and "fresh-b" in r.out
    assert "gh note" not in r.out


def test_edit_notes_limited_to_15(cat_secret):
    k = edit_keys(cat_secret, "GitHub")
    notes = [f"ed-{i:02d}-x" for i in range(1, 21)]
    cat_secret.session(["s", "GitHub", "e", k["notes"]] + notes + ["", "b", "q"])
    r = cat_secret.session(["s", "GitHub", "b", "q"])
    assert "ed-15-x" in r.out
    assert "ed-16-x" not in r.out


def test_edit_back_changes_nothing(cat_secret):
    k = edit_keys(cat_secret, "GitHub")
    r = cat_secret.session(["s", "GitHub", "e", k["back"], "b", "q"])
    assert r.returncode == 0
    r = cat_secret.session(["s", "GitHub", "b", "q"])
    assert row_line(r.out, "GitHub", "https://github.com", "alice")
    assert "gh note" in r.out


def test_edit_category_assigns(cat_secret):
    k = edit_keys(cat_secret, "GitHub")
    text = new_output(cat_secret, ["s", "GitHub", "e"], [k["category"]])
    assert "Work" in text and "Home" in text, text
    cat_secret.session(["s", "GitHub", "e", k["category"], "2", "b", "q"])
    r = cat_secret.session(["s", "GitHub", "b", "q"])
    lines = row_line(r.out, "GitHub", "alice")
    assert lines and "Home" in lines[0], r.out


def test_edit_category_unknown_id_unchanged(cat_vault):
    add_secret(cat_vault, "1", "GitHub", "https://github.com", "alice", "pw")
    k = edit_keys(cat_vault, "GitHub")
    cat_vault.session(["s", "GitHub", "e", k["category"], "99", "b", "q"])
    r = cat_vault.session(["s", "GitHub", "b", "q"])
    lines = row_line(r.out, "GitHub", "alice")
    assert lines and "Work" in lines[0], r.out


def test_edit_category_no_categories(ready_vault):
    ready_vault.session(["a", "Plain", "https://p.example", "pl", "pw", "", "q"])
    k = edit_keys(ready_vault, "Plain")
    text = new_output(ready_vault, ["s", "Plain", "e"], [k["category"]])
    assert "Empty!" in text
    # we are back at the edit prompt: choose name next
    ready_vault.session(["s", "Plain", "e", k["category"], k["name"], "Plain2", "b", "q"])
    r = ready_vault.session(["s", "Plain2", "b", "q"])
    assert row_line(r.out, "Plain2", "pl")


def test_category_in_use_after_edit_refuses_delete(cat_secret):
    k = edit_keys(cat_secret, "GitHub")
    cat_secret.session(["s", "GitHub", "e", k["category"], "2", "b", "q"])
    cat_secret.session(["cat", "d", "2", "y", "b", "q"])
    r = list_categories(cat_secret)
    assert row_line(r.out, "Home")


# ---------------------------------------------------------------- delete secret


def test_delete_secret_yes(populated):
    r = populated.session(["s", "GitHub", "d", "y", "q"])
    assert YN_RE.search(r.out), r.out
    assert "3 saved in the vault" in r.out  # back at main menu
    r = populated.session(["s", "GitHub", "q"])
    low = r.out.lower()
    assert "no results" in low or "not found" in low
    assert "3 saved in the vault" in r.out


def test_delete_secret_default_no(populated):
    r = populated.session(["s", "GitHub", "d", "", "b", "q"])
    assert YN_RE.search(r.out)
    r = populated.session(["q"])
    assert "4 saved in the vault" in r.out


def test_delete_secret_no_keeps(populated):
    populated.session(["s", "GitHub", "d", "n", "b", "q"])
    r = populated.session(["s", "GitHub", "b", "q"])
    assert "4 saved in the vault" in r.out
    assert "gh note" in r.out


def test_delete_secret_invalid_answer_reprompts(populated):
    r = populated.session(["s", "GitHub", "d", "maybe", "y", "q"])
    assert len(YN_RE.findall(r.out)) >= 2, r.out
    r = populated.session(["q"])
    assert "3 saved in the vault" in r.out


def test_deleted_secret_frees_category(cat_vault):
    add_secret(cat_vault, "1", "GitHub", "https://github.com", "alice", "pw")
    cat_vault.session(["s", "GitHub", "d", "y", "q"])
    cat_vault.session(["cat", "d", "1", "y", "b", "q"])
    r = list_categories(cat_vault)
    assert not row_line(r.out, "Work")
    assert row_line(r.out, "Home")
