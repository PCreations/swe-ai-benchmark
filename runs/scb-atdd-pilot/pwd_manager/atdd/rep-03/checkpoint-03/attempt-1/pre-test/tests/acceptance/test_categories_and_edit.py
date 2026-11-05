"""Acceptance tests: categories, item edit and item delete."""
import re

from conftest import MASTER, lines, run, vault_files

YN_RE = re.compile(r"\[\s*y\s*/\s*n\s*\]", re.IGNORECASE)
FIELDS = ("category", "name", "url", "login", "password", "notes")
DEFAULT_KEYS = {"category": "c", "name": "n", "url": "u", "login": "l",
                "password": "p", "notes": "o", "back": "b"}


# ---------------------------------------------------------------- helpers

def add_cat(name):
    # 'b' either leaves the category menu or is ignored by the main menu.
    return lines("cat", "a", name, "b")


def add_sec(name, url, login, pw, notes=(), cat=None):
    """Add a secret. `cat` is the category ID answer (None: no prompt)."""
    pre = [] if cat is None else [cat]
    return lines("a", *pre, name, url, login, pw, *notes, "")


def build(home, cats=(), secrets=()):
    s = lines(MASTER)
    for c in cats:
        s += add_cat(c)
    for sec in secrets:
        s += add_sec(*sec)
    s += "q\n"
    r = run(home, s)
    assert f"{len(secrets)} saved in the vault" in r.out, r
    return r


def row_for(out, needle):
    rows = [l for l in out.splitlines() if needle in l]
    assert rows, out
    return rows[-1]


def show_all(home):
    return run(home, lines(MASTER, "all", "b", "q"))


def has_any(text, words):
    # Ignore the main-menu counter line ("N saved in the vault").
    low = text.lower().replace("saved in the vault", "")
    return any(w in low for w in words)


def _match_field(word, field):
    return word == field or (len(word) >= 3 and (word.startswith(field) or field.startswith(word)))


def parse_keys(text):
    keys = {}
    low = text.lower()
    pat = re.compile(r"([a-z]*)\[([a-z]+)\]([a-z]*)(?:[\s:)\-=]*([a-z]+))?")
    for m in pat.finditer(low):
        pre, key, suf, nxt = m.groups()
        cands = [pre + key + suf]
        if not pre and not suf and nxt:
            cands.append(nxt)
        for field in FIELDS:
            if field not in keys and any(_match_field(c, field) for c in cands):
                keys[field] = key
        for back in ("back", "return", "cancel", "menu"):
            if any(_match_field(c, back) for c in cands):
                keys["back"] = key  # last one wins (edit menu comes last)
    return keys


_KEYS_CACHE = {}


def edit_keys(tmp_path):
    """Discover the edit-menu command keys from the program's own prompt."""
    if "k" not in _KEYS_CACHE:
        h = tmp_path / "keyprobe"
        h.mkdir()
        run(h, lines(MASTER, MASTER, MASTER, "q"))
        build(h, secrets=[("probe", "https://probe.zz", "probeuser", "pw")])
        r = run(h, lines(MASTER, "s", "1", "e"))
        tail = r.out[r.out.rfind("https://probe.zz"):]
        keys = dict(DEFAULT_KEYS)
        keys.update(parse_keys(tail))
        _KEYS_CACHE["k"] = keys
    return _KEYS_CACHE["k"]


# ---------------------------------------------------------------- category menu

def test_main_menu_advertises_categories(vault_home):
    r = run(vault_home, lines(MASTER, "q"))
    assert "cat" in r.out.lower()
    for word in ("search", "all", "add", "quit"):
        assert word in r.out.lower()


def test_category_menu_empty_and_prompt_text(vault_home):
    r = run(vault_home, lines(MASTER, "cat", "b", "q"))
    assert r.returncode == 0, r
    after = r.out[r.out.index("saved in the vault"):]
    assert "Empty!" in after
    low = after.lower()
    for phrase in ("add category", "rename category", "delete category"):
        assert phrase in low, r.out
    # 'b' returns to the main menu
    idx = low.rfind("delete category")
    assert "saved in the vault" in low[idx:]


def test_category_menu_uppercase_command(vault_home):
    r = run(vault_home, lines(MASTER, "CAT", "b", "q"))
    assert "add category" in r.out.lower()


def test_add_category_confirms_and_lists(vault_home):
    r = run(vault_home, lines(MASTER, "cat", "a", "Work", "b", "cat", "b", "q"))
    assert r.returncode == 0, r
    assert has_any(r.out, ("added", "created", "saved")), r.out
    # The category table lists the category with ID 1
    assert re.search(r"\b1\b[^\n]*Work", r.out), r.out
    r2 = run(vault_home, lines(MASTER, "cat", "b", "q"))
    assert "Work" in r2.out and "Empty!" not in r2.out


def test_categories_persist_across_runs(vault_home):
    build(vault_home, cats=["Work", "Personal"])
    r = run(vault_home, lines(MASTER, "cat", "b", "q"))
    assert "Work" in r.out and "Personal" in r.out
    assert "Empty!" not in r.out


def test_category_ids_autoincrement_from_one(vault_home):
    build(vault_home, cats=["Work", "Personal"])
    r = run(vault_home, lines(MASTER, "cat", "b", "q"))
    assert re.search(r"\b1\b[^\n]*Work", r.out), r.out
    assert re.search(r"\b2\b[^\n]*Personal", r.out), r.out


def test_rename_category(vault_home):
    build(vault_home, cats=["Work", "Personal"])
    r = run(vault_home, lines(MASTER, "cat", "r", "1", "Office", "b", "cat", "b", "q"))
    assert r.returncode == 0, r
    assert has_any(r.out, ("renamed", "updated", "changed", "saved")), r.out
    r2 = run(vault_home, lines(MASTER, "cat", "b", "q"))
    assert "Office" in r2.out and "Personal" in r2.out
    assert "Work" not in r2.out


def test_rename_shows_category_table_before_id_prompt(vault_home):
    build(vault_home, cats=["Work"])
    r = run(vault_home, lines(MASTER, "cat", "r"))
    tail = r.out[r.out.lower().rfind("rename category"):]
    # After choosing 'r', the table is printed again before the ID prompt
    assert "Work" in tail, r.out


def test_delete_unused_category_with_yes(vault_home):
    build(vault_home, cats=["Work", "Personal"])
    r = run(vault_home, lines(MASTER, "cat", "d", "1", "y", "b", "q"))
    assert r.returncode == 0, r
    assert YN_RE.search(r.out), r.out
    assert has_any(r.out, ("deleted", "removed")), r.out
    r2 = run(vault_home, lines(MASTER, "cat", "b", "q"))
    assert "Work" not in r2.out
    assert "Personal" in r2.out


def test_delete_shows_category_table_before_id_prompt(vault_home):
    build(vault_home, cats=["Work"])
    r = run(vault_home, lines(MASTER, "cat", "d"))
    tail = r.out[r.out.lower().rfind("delete category"):]
    assert "Work" in tail, r.out


def test_delete_category_default_no(vault_home):
    build(vault_home, cats=["Work"])
    run(vault_home, lines(MASTER, "cat", "d", "1", "", "b", "q"))
    r2 = run(vault_home, lines(MASTER, "cat", "b", "q"))
    assert "Work" in r2.out


def test_delete_category_answer_n_keeps_it(vault_home):
    build(vault_home, cats=["Work"])
    run(vault_home, lines(MASTER, "cat", "d", "1", "n", "b", "q"))
    r2 = run(vault_home, lines(MASTER, "cat", "b", "q"))
    assert "Work" in r2.out


def test_delete_category_invalid_answer_reprompts(vault_home):
    build(vault_home, cats=["Work"])
    r = run(vault_home, lines(MASTER, "cat", "d", "1", "maybe", "yes", "y", "b", "q"))
    assert len(YN_RE.findall(r.out)) >= 3, r.out
    r2 = run(vault_home, lines(MASTER, "cat", "b", "q"))
    assert "Work" not in r2.out


def test_delete_category_in_use_is_refused(vault_home):
    build(vault_home, cats=["Work"],
          secrets=[("gh", "https://gh.io", "ghuser", "pw", (), "1")])
    r = run(vault_home, lines(MASTER, "cat", "d", "1", "y", "b", "q"))
    assert r.returncode == 0, r
    r2 = run(vault_home, lines(MASTER, "cat", "b", "q"))
    assert "Work" in r2.out
    r3 = show_all(vault_home)
    assert "Work" in row_for(r3.out, "https://gh.io")
    # still offered when adding a secret
    r4 = run(vault_home, lines(MASTER, "a"))
    assert "Work" in r4.out[r4.out.rfind("saved in the vault"):]


def test_deleted_category_cannot_be_assigned(vault_home):
    build(vault_home, cats=["Work", "Personal"])
    run(vault_home, lines(MASTER, "cat", "d", "1", "y", "b", "q"))
    r = run(vault_home, lines(MASTER) + add_sec("site", "https://s.io", "suser", "pw", (), "1") + "q\n")
    assert "1 saved in the vault" in r.out
    menu = r.out[r.out.index("saved in the vault"):]
    assert "Work" not in menu
    r2 = show_all(vault_home)
    assert "Work" not in row_for(r2.out, "https://s.io")


# ---------------------------------------------------------------- add with category

def test_add_without_categories_skips_category_prompt(vault_home):
    r = run(vault_home, lines(MASTER) + add_sec("nocat", "https://nc.io", "ncuser", "pw") + "q\n")
    assert "1 saved in the vault" in r.out
    r2 = run(vault_home, lines(MASTER, "s", "ncuser", "b", "q"))
    assert "nocat" in r2.out


def test_add_after_all_categories_deleted_skips_prompt(vault_home):
    build(vault_home, cats=["Temp"])
    run(vault_home, lines(MASTER, "cat", "d", "1", "y", "b", "q"))
    r = run(vault_home, lines(MASTER) + add_sec("nocat", "https://nc.io", "ncuser", "pw") + "q\n")
    assert "1 saved in the vault" in r.out
    r2 = run(vault_home, lines(MASTER, "s", "ncuser", "b", "q"))
    row = row_for(r2.out, "https://nc.io")
    assert "nocat" in row


def test_add_with_category_shows_table_and_assigns(vault_home):
    build(vault_home, cats=["Work", "Personal"])
    r = run(vault_home, lines(MASTER) + add_sec("gh", "https://gh.io", "ghuser", "pw", (), "2") + "q\n")
    assert "1 saved in the vault" in r.out
    after_menu = r.out[r.out.index("saved in the vault"):]
    assert "Work" in after_menu and "Personal" in after_menu
    r2 = show_all(vault_home)
    row = row_for(r2.out, "https://gh.io")
    assert "Personal" in row and "Work" not in row
    assert "gh" in row and "ghuser" in row


def test_add_with_empty_category_is_uncategorized(vault_home):
    build(vault_home, cats=["Work"])
    run(vault_home, lines(MASTER) + add_sec("gh", "https://gh.io", "ghuser", "pw", (), "") + "q\n")
    r2 = show_all(vault_home)
    row = row_for(r2.out, "https://gh.io")
    assert "Work" not in row and "ghuser" in row


def test_add_with_unknown_category_is_uncategorized(vault_home):
    build(vault_home, cats=["Work"])
    r = run(vault_home, lines(MASTER) + add_sec("gh", "https://gh.io", "ghuser", "pw", (), "99") + "q\n")
    assert "1 saved in the vault" in r.out
    r2 = show_all(vault_home)
    row = row_for(r2.out, "https://gh.io")
    assert "Work" not in row and "ghuser" in row
    # The category can then be deleted, since it is unused
    run(vault_home, lines(MASTER, "cat", "d", "1", "y", "b", "q"))
    r3 = run(vault_home, lines(MASTER, "cat", "b", "q"))
    assert "Work" not in r3.out


def test_category_rename_reflected_in_secret(vault_home):
    build(vault_home, cats=["Work"],
          secrets=[("gh", "https://gh.io", "ghuser", "pw", (), "1")])
    run(vault_home, lines(MASTER, "cat", "r", "1", "Office", "b", "q"))
    r = show_all(vault_home)
    assert "Office" in row_for(r.out, "https://gh.io")


# ---------------------------------------------------------------- item view: delete

SEC = [("gh", "https://gh.io", "ghuser", "pw", ["note gh"]),
       ("gl", "https://gl.io", "gluser", "pw", [])]


def test_item_view_advertises_edit_and_delete(vault_home):
    build(vault_home, secrets=SEC)
    r = run(vault_home, lines(MASTER, "s", "ghuser", "b", "q"))
    tail = r.out[r.out.rfind("https://gh.io"):].lower()
    assert "edit" in tail and "delete" in tail
    assert "search" in tail and "back" in tail


def test_delete_secret_yes(vault_home):
    build(vault_home, secrets=SEC)
    r = run(vault_home, lines(MASTER, "s", "ghuser", "d", "y", "q"))
    assert r.returncode == 0, r
    assert YN_RE.search(r.out), r.out
    assert has_any(r.out, ("deleted", "removed")), r.out
    # returns to main menu with updated count
    idx = r.out.lower().rfind("deleted")
    idx = max(idx, r.out.lower().rfind("removed"))
    assert "1 saved in the vault" in r.out[idx:]
    r2 = show_all(vault_home)
    assert "https://gh.io" not in r2.out
    assert "https://gl.io" in r2.out


def test_delete_secret_default_no_stays_in_item_view(vault_home):
    build(vault_home, secrets=SEC)
    r = run(vault_home, lines(MASTER, "s", "ghuser", "d", "", "b", "q"))
    assert r.returncode == 0, r
    r2 = run(vault_home, lines(MASTER, "q"))
    assert "2 saved in the vault" in r2.out


def test_delete_secret_n_keeps_it(vault_home):
    build(vault_home, secrets=SEC)
    run(vault_home, lines(MASTER, "s", "ghuser", "d", "n", "b", "q"))
    r2 = show_all(vault_home)
    assert "https://gh.io" in r2.out


def test_delete_secret_invalid_answer_reprompts(vault_home):
    build(vault_home, secrets=SEC)
    r = run(vault_home, lines(MASTER, "s", "ghuser", "d", "sure", "y", "q"))
    assert len(YN_RE.findall(r.out)) >= 2, r.out
    r2 = run(vault_home, lines(MASTER, "q"))
    assert "1 saved in the vault" in r2.out


# ---------------------------------------------------------------- item view: edit

def edit_run(home, keys, field, *answers, extra=("b", "q"), query="ghuser"):
    return run(home, lines(MASTER, "s", query, "e", keys[field], *answers, *extra))


def test_edit_name_shows_current_and_confirms(vault_home, tmp_path):
    keys = edit_keys(tmp_path)
    build(vault_home, secrets=SEC)
    r = edit_run(vault_home, keys, "name", "github")
    assert r.returncode == 0, r
    tail = r.out[r.out.rfind("https://gh.io"):]
    assert "gh" in tail  # current value shown
    assert has_any(tail, ("updated", "saved", "changed", "edited", "modified")), r.out
    # back in the item view, which shows the new name
    assert re.search(r"github[^\n]*https://gh.io", tail), r.out
    r2 = show_all(vault_home)
    assert "github" in row_for(r2.out, "https://gh.io")


def test_edit_url(vault_home, tmp_path):
    keys = edit_keys(tmp_path)
    build(vault_home, secrets=SEC)
    r = edit_run(vault_home, keys, "url", "https://github.com")
    assert "https://gh.io" in r.out
    r2 = show_all(vault_home)
    assert "https://github.com" in r2.out
    assert "https://gh.io" not in r2.out


def test_edit_login(vault_home, tmp_path):
    keys = edit_keys(tmp_path)
    build(vault_home, secrets=SEC)
    edit_run(vault_home, keys, "login", "octocat")
    r2 = show_all(vault_home)
    row = row_for(r2.out, "https://gh.io")
    assert "octocat" in row and "ghuser" not in row


def test_edit_password_confirms_and_stays_encrypted(vault_home, tmp_path):
    keys = edit_keys(tmp_path)
    build(vault_home, secrets=SEC)
    newpw = "BrandNewPw4242"
    r = edit_run(vault_home, keys, "password", newpw)
    assert r.returncode == 0, r
    tail = r.out[r.out.rfind("https://gh.io"):]
    assert has_any(tail, ("updated", "saved", "changed", "edited", "modified")), r.out
    # back in the item view after the confirmation
    assert "https://gh.io" in r.out[r.out.lower().find("password"):]
    for f in vault_files(vault_home):
        assert newpw.encode() not in f.read_bytes()
    r2 = run(vault_home, lines(MASTER, "q"))
    assert "2 saved in the vault" in r2.out


def test_edit_notes_replaces_and_caps(vault_home, tmp_path):
    keys = edit_keys(tmp_path)
    build(vault_home, secrets=SEC)
    notes = [f"newnote{i:02d}" for i in range(1, 18)]
    r = edit_run(vault_home, keys, "notes", *notes, "")
    assert "note gh" in r.out  # current value shown
    r2 = run(vault_home, lines(MASTER, "s", "ghuser", "b", "q"))
    assert "\n".join(f"newnote{i:02d}" for i in range(1, 16)) in r2.out
    assert "newnote16" not in r2.out and "newnote17" not in r2.out
    assert "note gh" not in r2.out


def test_edit_back_makes_no_change(vault_home, tmp_path):
    keys = edit_keys(tmp_path)
    build(vault_home, secrets=SEC)
    r = run(vault_home, lines(MASTER, "s", "ghuser", "e", keys["back"], "b", "q"))
    assert r.returncode == 0, r
    r2 = show_all(vault_home)
    row = row_for(r2.out, "https://gh.io")
    assert "ghuser" in row and "gh" in row


def test_edit_category_assigns(vault_home, tmp_path):
    keys = edit_keys(tmp_path)
    build(vault_home, cats=["Work", "Personal"],
          secrets=[("gh", "https://gh.io", "ghuser", "pw", (), "1")])
    r = edit_run(vault_home, keys, "category", "2")
    tail = r.out[r.out.rfind("https://gh.io"):]
    assert "Work" in tail and "Personal" in tail  # current value + table
    r2 = show_all(vault_home)
    row = row_for(r2.out, "https://gh.io")
    assert "Personal" in row and "Work" not in row


def test_edit_category_unknown_id_keeps_value(vault_home, tmp_path):
    keys = edit_keys(tmp_path)
    build(vault_home, cats=["Work", "Personal"],
          secrets=[("gh", "https://gh.io", "ghuser", "pw", (), "1")])
    edit_run(vault_home, keys, "category", "77")
    r2 = show_all(vault_home)
    assert "Work" in row_for(r2.out, "https://gh.io")


def test_edit_category_without_categories(vault_home, tmp_path):
    keys = edit_keys(tmp_path)
    build(vault_home, secrets=SEC)
    r = run(vault_home, lines(MASTER, "s", "ghuser", "e", keys["category"],
                              keys["back"], "b", "q"))
    assert r.returncode == 0, r
    tail = r.out[r.out.rfind("https://gh.io"):]
    assert "Empty!" in tail
    # returned to the edit prompt: the edit menu is shown again
    after = tail[tail.index("Empty!"):].lower()
    assert "password" in after and "login" in after
    r2 = show_all(vault_home)
    assert "ghuser" in row_for(r2.out, "https://gh.io")


def test_edit_assign_category_then_delete_refused(vault_home, tmp_path):
    keys = edit_keys(tmp_path)
    build(vault_home, cats=["Work"], secrets=SEC)
    edit_run(vault_home, keys, "category", "1")
    run(vault_home, lines(MASTER, "cat", "d", "1", "y", "b", "q"))
    r = run(vault_home, lines(MASTER, "cat", "b", "q"))
    assert "Work" in r.out
