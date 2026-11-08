"""Acceptance tests for checkpoint 2: categories, editing and deleting secrets."""
import re

import pytest

from conftest import add_input

_CONFIRM = re.compile(
    r"(updated|renamed|saved|added|created|deleted|removed|success|changed|modified)",
    re.I,
)


class CONFIRM_WORDS:
    """Finds a confirmation message, ignoring the main menu's counter line."""

    @staticmethod
    def search(text):
        return _CONFIRM.search(re.sub(r"\d+ saved in the vault", "", text))
YN_MARKER = re.compile(r"\[\s*y\s*/\s*n\s*\]", re.I)
FIELDS = ("category", "name", "url", "login", "password", "notes")


def has_row(output, *parts):
    pattern = r".*".join(re.escape(p) for p in parts)
    return any(re.search(pattern, line) for line in output.splitlines())


def add_cat_input(name):
    return f"cat\na\n{name}\nb\n"


def add_with_cat(cat_id, name, url, login, password, notes=()):
    text = f"a\n{cat_id}\n{name}\n{url}\n{login}\n{password}\n"
    for line in notes:
        text += f"{line}\n"
    return text + "\n"


def item_segment(output, name):
    """Text starting at the last line of the output containing a row for `name`.

    A row line has a numeric ID before the name; this keeps note lines that
    merely mention the name (e.g. "alpha note one") from being taken as the row.
    """
    lines = output.splitlines()
    row = re.compile(r"\b\d+\b.*" + re.escape(name))
    rows = [i for i, line in enumerate(lines) if row.search(line)]
    idx = max(rows) if rows else max(i for i, line in enumerate(lines) if name in line)
    return "\n".join(lines[idx:])


@pytest.fixture
def with_cats(ready_vault):
    r = ready_vault.session(add_cat_input("Work") + add_cat_input("Personal"))
    assert "Personal" in r.output, r
    return ready_vault


@pytest.fixture
def cat_secrets(with_cats):
    """Categories Work(1), Personal(2); secrets alpha(1, Work), beta(2, none)."""
    r = with_cats.session(
        add_with_cat(1, "alpha", "https://alpha.example.com", "user2", "pw-alpha-SECRET",
                     ["alpha note one"])
        + add_with_cat("", "beta", "https://beta.example.org", "bob", "pw-beta-SECRET")
    )
    assert "2 saved in the vault" in r.output, r
    return with_cats


def parse_edit_keys(prompt_text):
    keys = {}
    for field in FIELDS + ("back",):
        words = {"back": r"(?:back|return|cancel)"}.get(field, field)
        m = re.search(r"[\[\(]\s*(\w+)\s*[\]\)]\s*" + words, prompt_text, re.I)
        if not m:
            m = re.search(r"\b(\w+)\s*[:=)\-]\s*" + words, prompt_text, re.I)
        if m:
            keys[field] = m.group(1)
    return keys


@pytest.fixture
def edit_keys(cat_secrets):
    r = cat_secrets.session("s\nbeta\ne\n")
    keys = parse_edit_keys(r.output)
    missing = [f for f in FIELDS + ("back",) if f not in keys]
    assert not missing, (missing, r)
    return keys


# ---------------------------------------------------------------- category menu


def test_main_menu_advertises_category_command(ready_vault):
    r = ready_vault.session("")
    assert "cat" in r.output.lower(), r


def test_category_menu_prompt_and_empty_table(ready_vault):
    r = ready_vault.session("cat\nb\n")
    low = r.output.lower()
    for text in ("add category", "rename category", "delete category"):
        assert text in low, (text, r)
    assert "Empty!" in r.output, r


def test_category_menu_back_returns_to_main_menu(ready_vault):
    r = ready_vault.session("cat\nb\n")
    tail = r.output[r.output.lower().rfind("delete category"):]
    assert "saved in the vault" in tail, r


def test_add_categories_auto_increment_ids(with_cats):
    r = with_cats.session("cat\nb\n")
    assert has_row(r.output, "1", "Work"), r
    assert has_row(r.output, "2", "Personal"), r
    assert "Empty!" not in r.output, r


def test_add_category_prints_confirmation(ready_vault):
    r = ready_vault.session(add_cat_input("Banking"))
    assert CONFIRM_WORDS.search(r.output), r
    r2 = ready_vault.session("cat\nb\n")
    assert has_row(r2.output, "1", "Banking"), r2


def test_rename_category(with_cats):
    r = with_cats.session("cat\nr\n1\nJob\nb\n")
    assert CONFIRM_WORDS.search(r.output), r
    r2 = with_cats.session("cat\nb\n")
    assert has_row(r2.output, "1", "Job"), r2
    assert "Work" not in r2.output, r2
    assert has_row(r2.output, "2", "Personal"), r2


def test_rename_shows_category_table_before_id_prompt(with_cats):
    r = with_cats.session("cat\nr\n1\nJob\nb\n")
    # table shown at menu entry and again before the ID prompt
    assert r.output.count("Personal") >= 2, r


def test_delete_unused_category_with_yes(with_cats):
    r = with_cats.session("cat\nd\n2\ny\nb\n")
    assert YN_MARKER.search(r.output), r
    r2 = with_cats.session("cat\nb\n")
    assert "Personal" not in r2.output, r2
    assert has_row(r2.output, "1", "Work"), r2


def test_deleted_category_cannot_be_assigned(with_cats):
    with_cats.session("cat\nd\n2\ny\nb\n")
    with_cats.session(add_with_cat(2, "zeta", "https://zeta.example", "zed", "pw"))
    r = with_cats.session("s\nzeta\nb\n")
    view = item_segment(r.output, "zeta")
    assert has_row(view, "1", "zeta", "https://zeta.example", "zed"), r
    assert "Personal" not in view, r


def test_delete_category_blank_answer_defaults_to_no(with_cats):
    r = with_cats.session("cat\nd\n2\n\nb\n")
    assert YN_MARKER.search(r.output), r
    r2 = with_cats.session("cat\nb\n")
    assert has_row(r2.output, "2", "Personal"), r2


def test_delete_category_n_keeps_it(with_cats):
    with_cats.session("cat\nd\n2\nn\nb\n")
    r2 = with_cats.session("cat\nb\n")
    assert has_row(r2.output, "2", "Personal"), r2


def test_delete_category_invalid_answer_reprompts(with_cats):
    r = with_cats.session("cat\nd\n2\nmaybe\ny\nb\n")
    assert len(YN_MARKER.findall(r.output)) >= 2, r
    r2 = with_cats.session("cat\nb\n")
    assert "Personal" not in r2.output, r2


def test_delete_category_in_use_is_refused(cat_secrets):
    cat_secrets.session("cat\nd\n1\ny\ny\nb\n")
    r = cat_secrets.session("cat\nb\n")
    assert has_row(r.output, "1", "Work"), r
    r2 = cat_secrets.session("s\nalpha\nb\n")
    view = item_segment(r2.output, "alpha")
    assert has_row(view, "1", "Work", "alpha"), r2


# ---------------------------------------------------------------- add with category


def test_add_without_categories_skips_selection(ready_vault):
    ready_vault.session(add_input("solo", "https://solo.example", "sol", "pw"))
    r = ready_vault.session("s\nsolo\nb\n")
    assert has_row(r.output, "1", "solo", "https://solo.example", "sol"), r


def test_add_shows_category_table_and_assigns(with_cats):
    r = with_cats.session(add_with_cat(2, "home", "https://home.example", "hm", "pw"))
    assert has_row(r.output, "1", "Work"), r
    assert has_row(r.output, "2", "Personal"), r
    assert "1 saved in the vault" in r.output, r
    r2 = with_cats.session("s\nhome\nb\n")
    view = item_segment(r2.output, "home")
    assert has_row(view, "1", "Personal", "home", "https://home.example", "hm"), r2


def test_add_with_blank_category_is_uncategorized(cat_secrets):
    r = cat_secrets.session("s\nbeta\nb\n")
    view = item_segment(r.output, "beta")
    assert has_row(view, "2", "beta", "https://beta.example.org", "bob"), r
    assert "Work" not in view and "Personal" not in view, r


def test_add_with_unknown_category_is_uncategorized(with_cats):
    r = with_cats.session(add_with_cat(42, "odd", "https://odd.example", "oddu", "pw"))
    assert "1 saved in the vault" in r.output, r
    r2 = with_cats.session("s\nodd\nb\n")
    view = item_segment(r2.output, "odd")
    assert has_row(view, "1", "odd", "https://odd.example", "oddu"), r2
    assert "Work" not in view and "Personal" not in view, r2


# ---------------------------------------------------------------- delete secret


def test_delete_secret_yes(cat_secrets):
    r = cat_secrets.session("s\nbeta\nd\ny\n")
    assert YN_MARKER.search(r.output), r
    tail = r.output[YN_MARKER.search(r.output).end():]
    assert CONFIRM_WORDS.search(tail), r
    assert "1 saved in the vault" in tail, r
    r2 = cat_secrets.session("s\nbeta\n")
    low = r2.output.lower()
    assert "no results" in low or "not found" in low, r2


def test_delete_secret_blank_keeps_it(cat_secrets):
    r = cat_secrets.session("s\nbeta\nd\n\nb\n")
    assert YN_MARKER.search(r.output), r
    r2 = cat_secrets.session("")
    assert "2 saved in the vault" in r2.output, r2


def test_delete_secret_invalid_answer_reprompts(cat_secrets):
    r = cat_secrets.session("s\nbeta\nd\nperhaps\nn\nb\n")
    assert len(YN_MARKER.findall(r.output)) >= 2, r
    r2 = cat_secrets.session("")
    assert "2 saved in the vault" in r2.output, r2


def test_item_view_advertises_edit_and_delete(cat_secrets):
    r = cat_secrets.session("s\nbeta\nb\n")
    low = re.sub(r"[^a-z]", "", r.output.lower())
    assert "edit" in low and "delete" in low, r


# ---------------------------------------------------------------- edit secret


def test_edit_menu_lists_fields(edit_keys):
    assert len(set(edit_keys[f].lower() for f in FIELDS)) == len(FIELDS)


def test_edit_name(cat_secrets, edit_keys):
    r = cat_secrets.session(f"s\nbeta\ne\n{edit_keys['name']}\nbetanew\nb\n")
    assert CONFIRM_WORDS.search(r.output), r
    # back in item view showing the new value
    assert has_row(r.output, "2", "betanew"), r
    r2 = cat_secrets.session("s\nbetanew\nb\n")
    assert has_row(item_segment(r2.output, "betanew"), "2", "betanew",
                   "https://beta.example.org", "bob"), r2


def test_edit_url_shows_current_value(cat_secrets, edit_keys):
    r = cat_secrets.session(f"s\nbeta\ne\n{edit_keys['url']}\nhttps://new.example\nb\n")
    first_edit = r.output.lower().find("password")  # first shown in edit menu
    assert "https://beta.example.org" in r.output[first_edit:], r
    r2 = cat_secrets.session("s\nbeta\nb\n")
    assert has_row(item_segment(r2.output, "beta"), "2", "beta", "https://new.example", "bob"), r2


def test_edit_login(cat_secrets, edit_keys):
    cat_secrets.session(f"s\nbeta\ne\n{edit_keys['login']}\nrobert\nb\n")
    r = cat_secrets.session("s\nbeta\nb\n")
    assert has_row(item_segment(r.output, "beta"), "2", "beta", "https://beta.example.org",
                   "robert"), r


def test_edit_password(cat_secrets, edit_keys):
    r = cat_secrets.session(f"s\nbeta\ne\n{edit_keys['password']}\nnew-pw-SECRET\nb\n")
    assert CONFIRM_WORDS.search(r.output), r
    blob = b"".join(f.read_bytes() for f in cat_secrets.files())
    assert b"new-pw-SECRET" not in blob
    r2 = cat_secrets.session("")
    assert "2 saved in the vault" in r2.output, r2


def test_edit_notes(cat_secrets, edit_keys):
    cat_secrets.session(f"s\nalpha\ne\n{edit_keys['notes']}\nfresh one\nfresh two\n\nb\n")
    r = cat_secrets.session("s\nalpha\nb\n")
    view = item_segment(r.output, "alpha")
    assert "fresh one\nfresh two" in view, r
    assert "alpha note one" not in view, r


def test_edit_notes_limited_to_15_lines(cat_secrets, edit_keys):
    notes = [f"edline{i:02d}" for i in range(1, 18)]
    body = "".join(f"{n}\n" for n in notes)
    cat_secrets.session(f"s\nbeta\ne\n{edit_keys['notes']}\n{body}\nb\n")
    r = cat_secrets.session("s\nbeta\nb\n")
    view = item_segment(r.output, "beta")
    assert "\n".join(notes[:15]) in view, r
    assert "edline16" not in view and "edline17" not in view, r


def test_edit_back_changes_nothing(cat_secrets, edit_keys):
    cat_secrets.session(f"s\nbeta\ne\n{edit_keys['back']}\nb\n")
    r = cat_secrets.session("s\nbeta\nb\n")
    assert has_row(item_segment(r.output, "beta"), "2", "beta", "https://beta.example.org",
                   "bob"), r


def test_edit_category_assigns(cat_secrets, edit_keys):
    r = cat_secrets.session(f"s\nbeta\ne\n{edit_keys['category']}\n2\nb\n")
    assert CONFIRM_WORDS.search(r.output), r
    r2 = cat_secrets.session("s\nbeta\nb\n")
    assert has_row(item_segment(r2.output, "beta"), "2", "Personal", "beta"), r2


def test_edit_category_shows_current_value(cat_secrets, edit_keys):
    r = cat_secrets.session(f"s\nalpha\ne\n{edit_keys['category']}\n2\nb\n")
    first_edit = r.output.lower().find("password")
    seg = r.output[first_edit:]
    # current value plus the category table row
    assert seg.count("Work") >= 2, r
    assert has_row(seg, "2", "Personal"), r


def test_edit_category_unknown_id_unchanged(cat_secrets, edit_keys):
    cat_secrets.session(f"s\nalpha\ne\n{edit_keys['category']}\n77\nb\nb\n")
    r = cat_secrets.session("s\nalpha\nb\n")
    assert has_row(item_segment(r.output, "alpha"), "1", "Work", "alpha"), r


def test_edit_category_without_categories(ready_vault):
    ready_vault.session(add_input("solo", "https://solo.example", "sol", "pw"))
    r0 = ready_vault.session("s\nsolo\ne\n")
    keys = parse_edit_keys(r0.output)
    assert "category" in keys, r0
    r = ready_vault.session(f"s\nsolo\ne\n{keys['category']}\nb\nb\n")
    idx = r.output.lower().find("password")
    seg = r.output[idx:]
    assert "Empty!" in seg, r
    # returns to the edit prompt
    assert r.output.lower().count("password") >= 2, r
    r2 = ready_vault.session("s\nsolo\nb\n")
    assert has_row(item_segment(r2.output, "solo"), "1", "solo", "https://solo.example"), r2


def test_category_in_use_after_edit_cannot_be_deleted(cat_secrets, edit_keys):
    cat_secrets.session(f"s\nbeta\ne\n{edit_keys['category']}\n2\nb\n")
    cat_secrets.session("cat\nd\n2\ny\ny\nb\n")
    r = cat_secrets.session("cat\nb\n")
    assert has_row(r.output, "2", "Personal"), r
