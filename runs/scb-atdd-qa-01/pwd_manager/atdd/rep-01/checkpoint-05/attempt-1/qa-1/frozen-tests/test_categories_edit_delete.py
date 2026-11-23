"""Acceptance tests for checkpoint 2: categories, editing and deleting secrets."""
import re

import pytest

from conftest import MASTER

ANSI_RE = re.compile(r"\x1b(\[[0-9;?]*[A-Za-z]|c)")
CLEAR_RE = re.compile(r"\x1b\[2J|\x1bc")
YN_RE = re.compile(r"\[\s*y\s*/\s*n\s*\]", re.I)
CONFIRM_RE = re.compile(
    r"updated|saved|changed|success|edited|modified|done|renamed|deleted|removed|added|created",
    re.I)


def plain(text):
    return ANSI_RE.sub("", text).replace("\r", "")


def ok(r):
    assert not r.timed_out, r.output
    assert r.returncode == 0, r.output


# ---------------------------------------------------------------- helpers

def add_category(v, name):
    r = v.session(["cat", "a", name, "b", "q"])
    ok(r)
    return r


def add_secret_cat(cat_id, name, url, login, pwd, notes=()):
    """Add-secret input lines when at least one category exists."""
    return ["a", cat_id, name, url, login, pwd, *notes, ""]


def rows_with(text, needle):
    return [l for l in plain(text).splitlines() if needle in l]


def listing(v):
    r = v.session(["all", "b", "q"])
    ok(r)
    return plain(r.output)


def category_screen(v):
    r = v.session(["cat", "b", "q"])
    ok(r)
    return plain(r.output)


def cat_row(text, cat_id, name):
    return [l for l in text.splitlines()
            if re.search(r"(^|\s)%s(\s|$)" % re.escape(name), l)
            and re.search(r"(^|\s)%d(\s|$)" % cat_id, l)]


_FIELD_WORDS = {
    "category": ["category"],
    "name": ["name"],
    "url": ["url"],
    "login": ["login"],
    "password": ["password"],
    "notes": ["notes", "note"],
    "back": ["back", "return", "cancel", "exit", "nothing"],
}
_DEFAULT_KEYS = {"category": "c", "name": "n", "url": "u", "login": "l",
                 "password": "p", "notes": "o", "back": "b"}


def _find_key(text, words):
    hits = []
    for w in words:
        pats = [
            r"[\[\(<]\s*([a-z0-9]+)\s*[\]\)>]\s*[-:=.]?\s*%s\b" % w,
            r"(?<![\w\[\(])([a-z0-9]{1,3})\s*[\]\)]\s*[-:=]?\s*%s\b" % w,
            r"(?<![\w\[\(])([a-z0-9]{1,3})\s*[-:=]\s*%s\b" % w,
        ]
        for p in pats:
            for m in re.finditer(p, text, re.I):
                hits.append((m.start(), m.group(1).lower()))
        for m in re.finditer(r"(\w*)[\[\(](\w+)[\]\)](\w*)", text):
            if (m.group(1) + m.group(2) + m.group(3)).lower() == w:
                hits.append((m.start(), m.group(2).lower()))
    if not hits:
        return None
    return max(hits)[1]


def discover_edit_keys(v, query, note_marker):
    """Open the edit menu of an existing secret, then end input (EOF) and
    parse the keys advertised by the edit menu."""
    r = v.session(["s", query, "e"])
    assert not r.timed_out, r.output
    out = plain(r.output)
    idx = out.find(note_marker)
    assert idx >= 0, out
    text = out[idx + len(note_marker):]
    keys = {}
    for field, words in _FIELD_WORDS.items():
        keys[field] = _find_key(text, words) or _DEFAULT_KEYS[field]
    return keys


@pytest.fixture
def one_secret(ready_vault):
    v = ready_vault
    r = v.session(v.add_secret("OldNameXyz", "https://old.example", "olduser",
                               "oldpw", ["note-marker-1"]) + ["q"])
    ok(r)
    assert "1 saved in the vault" in r.output
    v.keys = discover_edit_keys(v, "OldNameXyz", "note-marker-1")
    return v


# ---------------------------------------------------------------- category menu

def test_main_menu_mentions_cat_command(ready_vault):
    r = ready_vault.session(["q"])
    ok(r)
    assert "cat" in plain(r.output).lower()


def test_category_menu_clears_screen_shows_empty_and_prompt(ready_vault):
    r = ready_vault.session(["cat", "b", "q"])
    ok(r)
    screens = [s for s in CLEAR_RE.split(r.output) if "add category" in s.lower()]
    assert screens, r.output
    scr = plain(screens[0]).lower()
    assert "empty!" in scr
    assert "rename category" in scr
    assert "delete category" in scr
    assert "saved in the vault" not in scr


def test_category_menu_b_returns_to_main_menu(ready_vault):
    r = ready_vault.session(["cat", "b", "q"])
    ok(r)
    out = plain(r.output)
    last = out.lower().rfind("add category")
    assert last >= 0
    assert "0 saved in the vault" in out[last:]


def test_add_categories_ids_start_at_one(ready_vault):
    v = ready_vault
    r = v.session(["cat", "a", "Work", "a", "Personal", "b", "q"])
    ok(r)
    assert CONFIRM_RE.search(plain(r.output)), r.output
    scr = category_screen(v)
    assert cat_row(scr, 1, "Work"), scr
    assert cat_row(scr, 2, "Personal"), scr


def test_categories_persist_and_empty_gone(ready_vault):
    v = ready_vault
    add_category(v, "Banking")
    r = v.session(["cat", "b", "q"])
    ok(r)
    screens = [plain(s) for s in CLEAR_RE.split(r.output) if "add category" in s.lower()]
    assert screens
    assert "Banking" in screens[0]
    assert "Empty!" not in screens[0]


def test_rename_category_shows_table_and_renames(ready_vault):
    v = ready_vault
    add_category(v, "Wrok")
    r = v.session(["cat", "r", "1", "Work", "b", "q"])
    ok(r)
    out = plain(r.output)
    # the table is shown on the category screen and again before the ID prompt
    assert out.count("Wrok") >= 2, out
    assert CONFIRM_RE.search(out), out
    scr = category_screen(v)
    assert cat_row(scr, 1, "Work"), scr
    assert "Wrok" not in scr


def test_delete_unused_category_with_confirmation(ready_vault):
    v = ready_vault
    add_category(v, "Temp")
    r = v.session(["cat", "d", "1", "y", "b", "q"])
    ok(r)
    out = plain(r.output)
    assert YN_RE.search(out), out
    assert out.count("Temp") >= 2, out  # table shown before the ID prompt
    scr = category_screen(v)
    assert "Temp" not in scr
    assert "Empty!" in scr
    # no categories left: adding a secret skips category selection
    r2 = v.session(v.add_secret("plain", "https://p.io", "pu", "pw") + ["q"])
    ok(r2)
    assert "1 saved in the vault" in r2.output
    rows = rows_with(listing(v), "https://p.io")
    assert rows and "Temp" not in rows[-1]


def test_delete_category_default_no_keeps_it(ready_vault):
    v = ready_vault
    add_category(v, "Keepme")
    r = v.session(["cat", "d", "1", "", "b", "q"])
    ok(r)
    assert YN_RE.search(plain(r.output)), r.output
    assert cat_row(category_screen(v), 1, "Keepme")


def test_delete_category_explicit_no_keeps_it(ready_vault):
    v = ready_vault
    add_category(v, "Keepme")
    r = v.session(["cat", "d", "1", "n", "b", "q"])
    ok(r)
    assert cat_row(category_screen(v), 1, "Keepme")


def test_yes_no_prompt_reprompts_on_invalid_answer(ready_vault):
    v = ready_vault
    add_category(v, "Gone")
    r = v.session(["cat", "d", "1", "maybe", "yes", "y", "b", "q"])
    ok(r)
    assert len(YN_RE.findall(plain(r.output))) >= 3, r.output
    assert "Gone" not in category_screen(v)


def test_delete_category_in_use_is_refused(ready_vault):
    v = ready_vault
    add_category(v, "Busy")
    r = v.session(add_secret_cat("1", "busysite", "https://busy.io", "bu", "pw") + ["q"])
    ok(r)
    assert "1 saved in the vault" in r.output
    r2 = v.session(["cat", "d", "1", "y", "b", "q"])
    ok(r2)
    assert cat_row(category_screen(v), 1, "Busy")
    rows = rows_with(listing(v), "https://busy.io")
    assert rows and "Busy" in rows[-1], rows


# ---------------------------------------------------------------- add with category

def test_add_secret_with_category_shows_table_and_assigns(ready_vault):
    v = ready_vault
    add_category(v, "Work")
    add_category(v, "Home")
    r = v.session(add_secret_cat("2", "homesite", "https://home.io", "hu", "pw") + ["q"])
    ok(r)
    out = plain(r.output)
    assert "1 saved in the vault" in out
    url_prompt = out.lower().find("url:")
    assert url_prompt >= 0
    before = out[:url_prompt]
    assert cat_row(before, 1, "Work") and cat_row(before, 2, "Home"), out
    rows = rows_with(listing(v), "https://home.io")
    assert rows and "Home" in rows[-1] and "Work" not in rows[-1], rows


def test_add_secret_skip_category_with_empty_answer(ready_vault):
    v = ready_vault
    add_category(v, "Work")
    r = v.session(add_secret_cat("", "nocat", "https://nocat.io", "nu", "pw") + ["q"])
    ok(r)
    assert "1 saved in the vault" in r.output
    out = listing(v)
    assert re.search(r"^\s*1\s+nocat\s+https://nocat\.io\s+nu$", out, re.M), out


def test_add_secret_unknown_category_id_left_uncategorized(ready_vault):
    v = ready_vault
    add_category(v, "Work")
    r = v.session(add_secret_cat("99", "unk", "https://unk.io", "uu", "pw") + ["q"])
    ok(r)
    assert "1 saved in the vault" in r.output
    out = listing(v)
    assert re.search(r"^\s*1\s+unk\s+https://unk\.io\s+uu$", out, re.M), out


# ---------------------------------------------------------------- edit secret

def test_edit_name_shows_current_value_and_returns_to_item_view(one_secret):
    v = one_secret
    r = v.session(["s", "OldNameXyz", "e", v.keys["name"], "NewNameAbc", "b", "q"])
    ok(r)
    out = plain(r.output)
    after = out[out.find("note-marker-1") + 1:]
    assert "OldNameXyz" in after, out  # current value shown before editing
    assert CONFIRM_RE.search(after), out
    # back in the item view showing the new name
    assert out.count("note-marker-1") >= 2, out
    assert "NewNameAbc" in after
    rows = rows_with(listing(v), "https://old.example")
    assert rows and "NewNameAbc" in rows[-1] and "OldNameXyz" not in rows[-1]


def test_edit_url_and_login(one_secret):
    v = one_secret
    r = v.session(["s", "OldNameXyz", "e", v.keys["url"], "https://new.example",
                   "e", v.keys["login"], "newuser", "b", "q"])
    ok(r)
    out = plain(r.output)
    assert "https://old.example" in out[out.find("note-marker-1"):]
    rows = rows_with(listing(v), "OldNameXyz")
    assert rows and "https://new.example" in rows[-1] and "newuser" in rows[-1], rows
    assert "olduser" not in rows[-1]


def test_edit_password_completes(one_secret):
    v = one_secret
    r = v.session(["s", "OldNameXyz", "e", v.keys["password"], "BrandNewPw77", "b", "q"])
    ok(r)
    out = plain(r.output)
    after = out[out.find("note-marker-1") + 1:]
    assert CONFIRM_RE.search(after), out
    assert "note-marker-1" in after  # returned to the item view
    for f in v.files():
        assert b"BrandNewPw77" not in f.read_bytes()


def test_edit_notes_capped_at_15_lines(one_secret):
    v = one_secret
    notes = ["en%02d" % i for i in range(1, 18)]
    r = v.session(["s", "OldNameXyz", "e", v.keys["notes"], *notes, "", "b", "q"])
    ok(r)
    r2 = v.session(["s", "OldNameXyz", "b", "q"])
    ok(r2)
    out = plain(r2.output)
    assert "note-marker-1" not in out
    seg = out[out.find("Notes:"):]
    for n in notes[:15]:
        assert n in seg
    assert "en16" not in seg and "en17" not in seg


def test_edit_back_makes_no_change(one_secret):
    v = one_secret
    r = v.session(["s", "OldNameXyz", "e", v.keys["back"], "b", "q"])
    ok(r)
    assert "1 saved in the vault" in r.output
    rows = rows_with(listing(v), "https://old.example")
    assert rows and "OldNameXyz" in rows[-1] and "olduser" in rows[-1]


def test_edit_category_assigns_new_category(one_secret):
    v = one_secret
    add_category(v, "Alpha")
    add_category(v, "Beta")
    r = v.session(["s", "OldNameXyz", "e", v.keys["category"], "2", "b", "q"])
    ok(r)
    out = plain(r.output)
    after = out[out.find("note-marker-1"):]
    assert cat_row(after, 1, "Alpha") and cat_row(after, 2, "Beta"), out
    rows = rows_with(listing(v), "https://old.example")
    assert rows and "Beta" in rows[-1], rows
    # change again: current value (Beta) shown, unknown ID leaves it unchanged
    r2 = v.session(["s", "OldNameXyz", "e", v.keys["category"], "99", "b", "q"])
    ok(r2)
    rows = rows_with(listing(v), "https://old.example")
    assert rows and "Beta" in rows[-1] and "Alpha" not in rows[-1], rows


def test_edit_category_without_categories_prints_empty_and_returns(one_secret):
    v = one_secret
    r = v.session(["s", "OldNameXyz", "e", v.keys["category"],
                   v.keys["back"], "b", "q"])
    ok(r)
    out = plain(r.output)
    after = out[out.find("note-marker-1"):]
    assert "Empty!" in after, out
    assert "1 saved in the vault" in out
    rows = rows_with(listing(v), "https://old.example")
    assert rows and "OldNameXyz" in rows[-1]


# ---------------------------------------------------------------- delete secret

def test_delete_secret_yes_removes_and_returns_to_menu(one_secret):
    v = one_secret
    r = v.session(["s", "OldNameXyz", "d", "y", "q"])
    ok(r)
    out = plain(r.output)
    assert YN_RE.search(out), out
    after = out[out.find("note-marker-1"):]
    assert CONFIRM_RE.search(after), out
    assert "0 saved in the vault" in after
    r2 = v.session(["s", "OldNameXyz", "q"])
    ok(r2)
    low = plain(r2.output).lower()
    assert "no results" in low or "not found" in low
    assert "Empty!" in listing(v)


def test_delete_secret_default_no_keeps_it(one_secret):
    v = one_secret
    r = v.session(["s", "OldNameXyz", "d", "", "b", "q"])
    ok(r)
    out = plain(r.output)
    assert YN_RE.search(out), out
    assert "0 saved in the vault" not in out
    assert "1 saved in the vault" in out[out.find("note-marker-1"):]
    assert rows_with(listing(v), "https://old.example")


def test_delete_secret_invalid_then_n_keeps_it(one_secret):
    v = one_secret
    r = v.session(["s", "OldNameXyz", "d", "maybe", "n", "b", "q"])
    ok(r)
    out = plain(r.output)
    assert len(YN_RE.findall(out)) >= 2, out
    assert "0 saved in the vault" not in out
    assert rows_with(listing(v), "https://old.example")


def test_delete_last_secret_allows_category_delete(ready_vault):
    v = ready_vault
    add_category(v, "Solo")
    r = v.session(add_secret_cat("1", "solosite", "https://solo.io", "su", "pw",
                                 ["note-solo"]) + ["q"])
    ok(r)
    r = v.session(["s", "solosite", "d", "y", "q"])
    ok(r)
    r = v.session(["cat", "d", "1", "y", "b", "q"])
    ok(r)
    assert "Solo" not in category_screen(v)


# ---------------------------------------------------------------- tty: hidden password edit

def test_edit_password_hidden_in_tty(one_secret):
    pytest.importorskip("pty")
    from test_qa_round1 import PtySession

    v = one_secret
    pwd = "TtyEditPw9182"
    s = PtySession(v.home)
    try:
        s.expect(r"master key:\s*$")
        s.send(MASTER)
        s.expect(r"1 saved in the vault")
        s.expect(r"\([a-z]\)\w", flags=0)
        s.send("s")
        s.expect(r"search query")
        s.send("OldNameXyz")
        s.expect(r"note-marker-1")
        # options may be advertised as "delete" or "(d)elete" (QA round 4)
        s.expect(r"\(?d\)?elete")
        s.send("e")
        s.expect(r"\(?p\)?assword")
        s.expect(r"[:>?]\s*$")
        s.send(v.keys["password"])
        s.expect(r"password[^\n]*:\s*$")
        m = s.mark()
        s.send(pwd)
        s.expect(CONFIRM_RE.pattern)
        assert pwd not in s.buf[m:], s.buf
        s.send("b")
    finally:
        s.close()
