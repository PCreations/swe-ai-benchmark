import re

from conftest import MASTER

HEADER_RE = re.compile(r"Item\s+.*Category\s+.*Name\s+.*URL\s+.*Login")


def has_header(text):
    return any(HEADER_RE.search(line) for line in text.splitlines())


def row_ids(text):
    """IDs of table rows (lines that start with an integer, after optional border chars)."""
    ids = []
    in_table = False
    for line in text.splitlines():
        if HEADER_RE.search(line):
            in_table = True
            continue
        if not in_table:
            continue
        m = re.match(r"^[\s|+]*(\d+)\s*[|\s]", line)
        if m:
            ids.append(int(m.group(1)))
    return ids


# ---------------------------------------------------------------- setup


def test_first_run_setup_banner_welcome_and_files(vault):
    r = vault.setup()
    assert "Vault Password Manager" in r.out
    assert "welcome" in r.out.lower()
    assert vault.dir.is_dir()
    files = vault.files()
    assert len(files) >= 2, f"expected config + payload, got {list(files)}"


def test_setup_prints_salt_stored_in_config(vault):
    r = vault.setup()
    blobs = b"".join(vault.files().values())
    tokens = set(re.findall(r"[A-Za-z0-9+/=_\-]{8,}", r.out))
    assert any(t.encode() in blobs for t in tokens), r.out


def test_setup_then_unlock_reaches_menu(vault):
    vault.setup()
    r = vault.session(["q"])
    assert "0 saved in the vault" in r.out
    assert r.returncode == 0


def test_setup_rejects_short_key_and_restarts(vault):
    r = vault.run(["short", "short", MASTER, MASTER, MASTER, "q"])
    assert r.out.lower().count("welcome") >= 2, r.out
    r2 = vault.session(["q"])
    assert "0 saved in the vault" in r2.out


def test_setup_rejects_mismatch_and_restarts(vault):
    r = vault.run([MASTER, MASTER + "x", MASTER, MASTER, MASTER, "q"])
    assert r.out.lower().count("welcome") >= 2, r.out
    r2 = vault.session(["q"])
    assert "0 saved in the vault" in r2.out


def test_salt_persists_across_runs(ready_vault):
    before = ready_vault.files()
    ready_vault.session(["q"])
    after = ready_vault.files()
    # Config file(s) (everything present after setup) still exist
    for p in before:
        assert p in after


# ---------------------------------------------------------------- unlock


def test_existing_vault_shows_banner_no_setup(ready_vault):
    r = ready_vault.session(["q"])
    assert "Vault Password Manager" in r.out
    assert "0 saved in the vault" in r.out
    assert r.out.count("Vault Password Manager") >= 1


def test_wrong_key_then_correct(ready_vault):
    r = ready_vault.run(["wrong-key-1", MASTER, "q"])
    assert "0 saved in the vault" in r.out


def test_lockout_after_three_failures(ready_vault):
    r = ready_vault.run(["bad-key-1", "bad-key-2", "bad-key-3", MASTER, "q"])
    low = r.all.lower()
    assert "lock" in low and "master" in low
    assert "saved in the vault" not in r.out


def test_two_failures_then_success(ready_vault):
    r = ready_vault.run(["bad-key-1", "bad-key-2", MASTER, "q"])
    assert "0 saved in the vault" in r.out


def test_missing_config_errors_nonzero(ready_vault):
    v = ready_vault
    before = v.files()
    v.add("GitHub", "https://github.com", "alice", "pw-github-1")
    after = v.files()
    unchanged = [p for p in before if p in after and before[p] == after[p]]
    if not unchanged:
        unchanged = [p for p in after if "conf" in p.name.lower() or "cfg" in p.name.lower()]
    assert unchanged, "could not identify config file"
    for p in unchanged:
        p.unlink()
    r = v.session(["q"])
    assert r.returncode != 0
    assert r.all.strip()
    assert "saved in the vault" not in r.out


# ---------------------------------------------------------------- menu / add


def test_add_secret_increments_count(ready_vault):
    r = ready_vault.session(
        ["a", "GitHub", "https://github.com", "alice", "s3cret-pass", "n1", "", "q"]
    )
    assert "0 saved in the vault" in r.out
    assert "1 saved in the vault" in r.out
    r2 = ready_vault.session(["q"])
    assert "1 saved in the vault" in r2.out


def test_menu_is_case_insensitive(ready_vault):
    r = ready_vault.session(
        ["A", "GitHub", "https://github.com", "alice", "s3cret-pass", "", "Q"]
    )
    assert "1 saved in the vault" in r.out
    assert r.returncode == 0


def test_quit_exits_zero(ready_vault):
    r = ready_vault.session(["q"])
    assert r.returncode == 0


def test_password_and_notes_encrypted_at_rest(ready_vault):
    ready_vault.add(
        "GitHub", "https://github.com", "alice", "Zq9-UniquePassw0rd",
        ["MyVerySecretNoteLine"],
    )
    blob = b"".join(ready_vault.files().values())
    assert b"Zq9-UniquePassw0rd" not in blob
    assert b"MyVerySecretNoteLine" not in blob


def test_show_all_lists_table_sorted(populated):
    r = populated.session(["all", "b", "q"])
    assert has_header(r.out)
    for name in ["GitHub", "GitLab", "mail", "srv99"]:
        assert name in r.out
    ids = [i for i in row_ids(r.out) if i in (1, 2, 3, 4)]
    assert ids[:4] == [1, 2, 3, 4]
    assert "search query" in r.out.lower()
    assert "4 saved in the vault" in r.out


def test_show_all_empty(ready_vault):
    r = ready_vault.session(["all", "b", "q"])
    assert "Empty!" in r.out
    assert r.returncode == 0


def test_show_all_then_search_continues(populated):
    r = populated.session(["all", "GitHub", "b", "q"])
    assert "Notes:" in r.out
    assert "gh note" in r.out


# ---------------------------------------------------------------- search


def test_search_single_result_opens_item_view(populated):
    r = populated.session(["s", "GitHub", "b", "q"])
    assert "search query" in r.out.lower()
    assert has_header(r.out)
    assert "Notes:" in r.out
    assert "gh note" in r.out
    assert "gl note" not in r.out
    assert r.returncode == 0


def test_search_is_case_sensitive(populated):
    r = populated.session(["s", "GITHUB", "q"])
    low = r.out.lower()
    assert "no results" in low or "not found" in low
    assert "gh note" not in r.out


def test_search_matches_url_and_login(populated):
    r = populated.session(["s", "example.org", "b", "q"])
    assert "mail note" in r.out
    r = populated.session(["s", "dave", "b", "q"])
    assert "srv note" in r.out


def test_search_multiple_results_then_choose(populated):
    r = populated.session(["s", "Git", "2", "b", "q"])
    assert "gl note" in r.out
    assert "gh note" not in r.out
    assert "GitHub" in r.out and "GitLab" in r.out


def test_search_multiple_results_invalid_choice_returns_menu(populated):
    r = populated.session(["s", "Git", "3", "q"])
    assert "gh note" not in r.out
    assert "gl note" not in r.out
    assert "mail note" not in r.out
    assert r.returncode == 0
    assert r.out.count("4 saved in the vault") >= 2


def test_search_no_results(populated):
    r = populated.session(["s", "nothing-like-this", "q"])
    low = r.out.lower()
    assert "no results" in low or "not found" in low
    assert r.out.count("4 saved in the vault") >= 2


def test_search_empty_query(populated):
    r = populated.session(["s", "", "q"])
    low = r.out.lower()
    assert any(
        "query" in line and ("empty" in line or "blank" in line)
        for line in low.splitlines()
    ) or ("query" in low and ("empty" in low or "blank" in low))
    assert r.out.count("4 saved in the vault") >= 2


def test_search_numeric_id_lookup(populated):
    r = populated.session(["s", "3", "b", "q"])
    assert "mail note" in r.out
    assert "gh note" not in r.out


def test_search_numeric_falls_back_to_keyword(populated):
    r = populated.session(["s", "99", "b", "q"])
    assert "srv note" in r.out


def test_search_prompt_b_returns_to_menu(populated):
    r = populated.session(["s", "b", "q"])
    assert r.out.count("4 saved in the vault") >= 2
    assert r.returncode == 0


def test_search_prompt_q_exits(populated):
    r = populated.session(["s", "q"])
    assert r.returncode == 0
    assert r.out.count("4 saved in the vault") == 1


def test_search_prompt_a_dispatches_add(populated):
    r = populated.session(
        ["s", "a", "NewOne", "https://new.example", "eve", "pw-new", "", "q"]
    )
    assert "5 saved in the vault" in r.out


def test_search_prompt_shortcuts_case_insensitive(populated):
    r = populated.session(["s", "S", "GitHub", "B", "q"])
    assert "gh note" in r.out
    assert r.out.lower().count("search query") >= 2


def test_search_prompt_all_is_plain_term(populated):
    r = populated.session(["s", "all", "q"])
    low = r.out.lower()
    assert "no results" in low or "not found" in low


def test_item_view_s_starts_new_search(populated):
    r = populated.session(["s", "GitHub", "s", "GitLab", "b", "q"])
    assert "gh note" in r.out and "gl note" in r.out


def test_item_view_without_notes_has_no_notes_header(ready_vault):
    ready_vault.add("Plain", "https://plain.example", "zed", "pw-plain")
    r = ready_vault.session(["s", "Plain", "b", "q"])
    assert has_header(r.out)
    assert "Notes:" not in r.out


def test_notes_limited_to_15_lines(ready_vault):
    notes = [f"note-{i:02d}-end" for i in range(1, 21)]
    ready_vault.add("Many", "https://many.example", "manny", "pw-many", notes)
    r = ready_vault.session(["s", "Many", "b", "q"])
    assert "note-01-end" in r.out
    assert "note-15-end" in r.out
    assert "note-16-end" not in r.out
    assert "note-20-end" not in r.out


def test_ids_start_at_one_and_increment(populated):
    r = populated.session(["s", "1", "b", "q"])
    assert "gh note" in r.out
    r = populated.session(["s", "4", "b", "q"])
    assert "srv note" in r.out


def test_category_column_blank(populated):
    r = populated.session(["all", "b", "q"])
    lines = [l for l in r.out.splitlines() if "GitHub" in l and "alice" in l]
    assert lines
    cells = [c for c in re.split(r"\s{2,}|\|", lines[0]) if c.strip()]
    assert [c.strip() for c in cells][:4] == ["1", "GitHub", "https://github.com", "alice"]
