import re
import shutil

from conftest import MASTER, add_lines, run_app, setup_vault, unlock_and, vault_dir


HEADER_RE = re.compile(r"Item\s*\|?\s*Category\s*\|?\s*Name\s*\|?\s*URL\s*\|?\s*Login")


def header_count(out):
    return len(HEADER_RE.findall(out))


def row_line(out, *cells):
    """Return the first line containing all cells in order."""
    pat = re.compile(".*".join(re.escape(c) for c in cells))
    for line in out.splitlines():
        if pat.search(line):
            return line
    return None


def populate(home, items):
    lines = []
    for it in items:
        lines += add_lines(*it)
    res = unlock_and(home, lines + ["q"])
    assert f"{len(items)} saved in the vault" in res.out, res.out
    return res


ITEMS = [
    ("GitHub", "https://github.com", "octo_user", "pw-github-SECRET", ["gh note one"]),
    ("Gmail", "https://mail.google.com", "mail_user", "pw-gmail-SECRET", ["gmail note"]),
    ("Bank99", "https://bank.example", "bank_user", "pw-bank-SECRET", []),
]


# ---------------------------------------------------------------- setup

def test_first_run_shows_banner_and_welcome_and_creates_vault(tmp_path):
    res = setup_vault(tmp_path)
    assert "Vault Password Manager" in res.out
    assert "welcome" in res.low
    assert vault_dir(tmp_path).is_dir()
    files = [p for p in vault_dir(tmp_path).rglob("*") if p.is_file()]
    assert len(files) >= 2, files  # config + encrypted payload


def test_setup_mentions_salt_and_write_it_down(tmp_path):
    res = setup_vault(tmp_path)
    assert "salt" in res.low
    assert "write" in res.low


def test_second_run_goes_to_unlock_not_setup(home):
    res = unlock_and(home, ["q"])
    assert "Vault Password Manager" in res.out
    assert "welcome" not in res.low
    assert "0 saved in the vault" in res.out


def test_setup_does_not_leave_vault_open(tmp_path):
    res = run_app(tmp_path, [MASTER, MASTER, "q"])
    # "q" is consumed as a (wrong) unlock attempt, not as a menu choice
    assert "saved in the vault" not in res.out
    res2 = unlock_and(tmp_path, ["q"])
    assert "0 saved in the vault" in res2.out


def test_short_key_rejected_and_setup_restarts(tmp_path):
    run_app(tmp_path, ["short1", "short1", MASTER, MASTER])
    bad = run_app(tmp_path, ["short1", "q"])
    assert "saved in the vault" not in bad.out
    # restore vault state is unaffected by failed attempt; unlock with real key
    good = unlock_and(tmp_path, ["q"])
    assert "0 saved in the vault" in good.out


def test_seven_char_key_rejected_eight_accepted(tmp_path):
    run_app(tmp_path, ["abcdefg", "abcdefg", "abcdefgh", "abcdefgh"])
    good = run_app(tmp_path, ["abcdefgh", "q"])
    assert "0 saved in the vault" in good.out


def test_mismatched_confirmation_rejected_and_setup_restarts(tmp_path):
    run_app(tmp_path, ["FirstKey123", "OtherKey123", MASTER, MASTER])
    bad = run_app(tmp_path, ["FirstKey123", "q"])
    assert "saved in the vault" not in bad.out
    good = unlock_and(tmp_path, ["q"])
    assert "0 saved in the vault" in good.out


# ---------------------------------------------------------------- unlock

def test_wrong_key_then_right_key_unlocks(home):
    res = run_app(home, ["wrongkey1", MASTER, "q"])
    assert "0 saved in the vault" in res.out


def test_two_wrong_then_right_unlocks(home):
    res = run_app(home, ["wrongkey1", "wrongkey2", MASTER, "q"])
    assert "0 saved in the vault" in res.out


def test_three_failures_lock_out(home):
    res = run_app(home, ["wrongkey1", "wrongkey2", "wrongkey3", MASTER, "q"])
    assert "lock" in res.low
    assert "master" in res.low
    assert "saved in the vault" not in res.out


def test_payload_without_config_errors_nonzero(home):
    files = sorted(p for p in vault_dir(home).rglob("*") if p.is_file())
    backup = home.parent / "backup_vault"
    shutil.copytree(vault_dir(home), backup)
    saw_config_error = False
    for f in files:
        shutil.rmtree(vault_dir(home))
        shutil.copytree(backup, vault_dir(home))
        f.unlink()
        res = run_app(home, [MASTER, MASTER, MASTER, MASTER, "q"])
        if "welcome" in res.low:
            continue  # this was the payload; setup runs again
        if res.code != 0 and "saved in the vault" not in res.out:
            saw_config_error = True
            assert res.out.strip(), "expected an explanatory error message"
    assert saw_config_error, "removing the config file must cause a non-zero exit"


# ---------------------------------------------------------------- menu

def test_menu_advertises_actions(home):
    res = unlock_and(home, ["q"])
    text = re.sub(r"[\[\]()<>{}]", "", res.low)
    for word in ("search", "all", "add", "quit"):
        assert word in text, word


def test_quit_exits_cleanly(home):
    res = unlock_and(home, ["q"])
    assert res.code == 0


def test_menu_is_case_insensitive(home):
    res = unlock_and(home, ["A", "Site", "u", "l", "p", "", "Q"])
    assert res.code == 0
    assert "1 saved in the vault" in res.out


def test_all_with_no_secrets_prints_empty(home):
    res = unlock_and(home, ["all", "b", "q"])
    assert "Empty!" in res.out
    assert "search query" in res.low


# ---------------------------------------------------------------- add

def test_add_secret_increments_count_and_persists(home):
    res = unlock_and(home, add_lines("GitHub", "https://github.com", "octo", "pw123456", ["n1"]) + ["q"])
    assert "1 saved in the vault" in res.out
    res2 = unlock_and(home, ["q"])
    assert "1 saved in the vault" in res2.out


def test_secrets_not_stored_in_plaintext(home):
    populate(home, [("SiteX", "https://x.example", "userx", "TopSecretPw!987",
                     ["PrivateNoteLine-Alpha", "PrivateNoteLine-Beta"])])
    for p in vault_dir(home).rglob("*"):
        if p.is_file():
            data = p.read_bytes()
            assert b"TopSecretPw!987" not in data, p
            assert b"PrivateNoteLine" not in data, p


def test_ids_auto_increment_from_one(home):
    populate(home, ITEMS)
    res = unlock_and(home, ["all", "b", "q"])
    assert header_count(res.out) >= 1
    assert row_line(res.out, "1", "GitHub", "https://github.com", "octo_user")
    assert row_line(res.out, "2", "Gmail", "https://mail.google.com", "mail_user")
    assert row_line(res.out, "3", "Bank99", "https://bank.example", "bank_user")
    out = res.out
    assert out.index("GitHub") < out.index("Gmail") < out.index("Bank99")


def test_all_lists_then_prompts_search(home):
    populate(home, ITEMS)
    res = unlock_and(home, ["all", "b", "q"])
    tail = res.out[res.out.index("Bank99"):]
    assert "search query" in tail.lower()
    assert res.code == 0


def test_table_header_order(home):
    populate(home, ITEMS[:1])
    res = unlock_and(home, ["all", "b", "q"])
    assert HEADER_RE.search(res.out), res.out


# ---------------------------------------------------------------- notes

def test_notes_max_15_lines(home):
    notes = [f"note{i:02d}" for i in range(1, 18)]
    populate(home, [("NoteSite", "https://n.example", "nuser", "pw", notes)])
    res = unlock_and(home, ["s", "NoteSite", "b", "q"])
    assert "Notes:" in res.out
    assert "note15" in res.out
    assert "note16" not in res.out
    assert "note17" not in res.out
    # extra note lines must not be consumed as menu commands: program quit normally
    assert res.code == 0


def test_notes_extra_lines_end_at_blank(home):
    # lines after the blank line go back to the menu
    res = unlock_and(home, add_lines("Multi", "u", "l", "p", ["first", "second"]) + ["q"])
    assert "1 saved in the vault" in res.out
    view = unlock_and(home, ["s", "Multi", "b", "q"])
    assert "first" in view.out and "second" in view.out


# ---------------------------------------------------------------- search

def test_search_prompt_text(home):
    res = unlock_and(home, ["s", "b", "q"])
    assert "search query" in res.low


def test_empty_query_message(home):
    populate(home, ITEMS)
    res = unlock_and(home, ["s", "", "q"])
    low = res.low
    after = low[low.index("search query"):]
    assert "query" in after[len("search query"):]
    assert "empty" in after or "blank" in after
    assert res.code == 0


def test_single_match_opens_item_view(home):
    populate(home, ITEMS)
    res = unlock_and(home, ["s", "octo_user", "b", "q"])
    after = res.out[res.out.lower().index("search query"):]
    assert row_line(after, "1", "GitHub", "https://github.com", "octo_user")
    assert "Notes:" in after
    assert "gh note one" in after
    assert "Gmail" not in after
    assert res.code == 0


def test_item_view_without_notes_has_no_notes_header(home):
    populate(home, ITEMS)
    res = unlock_and(home, ["s", "Bank99", "b", "q"])
    after = res.out[res.out.lower().index("search query"):]
    assert row_line(after, "3", "Bank99")
    assert "Notes:" not in after


def test_search_matches_url(home):
    populate(home, ITEMS)
    res = unlock_and(home, ["s", "bank.example", "b", "q"])
    after = res.out[res.out.lower().index("search query"):]
    assert row_line(after, "3", "Bank99", "https://bank.example", "bank_user")


def test_search_is_case_sensitive(home):
    populate(home, ITEMS)
    res = unlock_and(home, ["s", "GITHUB", "q"])
    low = res.low
    assert "no results" in low or "not found" in low
    assert "gh note one" not in res.out


def test_zero_matches_returns_to_menu(home):
    populate(home, ITEMS)
    res = unlock_and(home, ["s", "nothing-matches-this", "q"])
    low = res.low
    idx = max(low.rfind("no results"), low.rfind("not found"))
    assert idx >= 0
    assert "saved in the vault" in low[idx:]
    assert res.code == 0


def test_multiple_matches_show_table_and_choose_by_id(home):
    populate(home, ITEMS)
    # "https://" matches all three; choose ID 2
    res = unlock_and(home, ["s", "https://", "2", "b", "q"])
    out = res.out
    after = out[out.lower().index("search query"):]
    assert header_count(after) >= 2  # table of results + item view table
    assert "gmail note" in after
    assert "gh note one" not in after


def test_multiple_matches_invalid_choice_returns_to_menu(home):
    populate(home, ITEMS)
    res = unlock_and(home, ["s", "_user", "zzz", "q"])
    out = res.out
    after = out[out.lower().index("search query"):]
    assert row_line(after, "1", "GitHub")
    assert row_line(after, "2", "Gmail")
    idx = after.index("Bank99")
    assert "saved in the vault" in after[idx:]
    assert "Notes:" not in after
    assert res.code == 0


def test_multiple_matches_id_outside_results_returns_to_menu(home):
    populate(home, ITEMS)
    # "G" matches GitHub (1), Gmail (2) only; 3 is not among results
    res = unlock_and(home, ["s", "G", "3", "q"])
    after = res.out[res.out.lower().index("search query"):]
    assert "Notes:" not in after
    assert "saved in the vault" in after
    assert res.code == 0


def test_numeric_query_exact_id(home):
    populate(home, ITEMS)
    res = unlock_and(home, ["s", "2", "b", "q"])
    after = res.out[res.out.lower().index("search query"):]
    assert "gmail note" in after
    assert row_line(after, "2", "Gmail")


def test_numeric_query_falls_back_to_keyword(home):
    populate(home, ITEMS)
    res = unlock_and(home, ["s", "99", "b", "q"])
    after = res.out[res.out.lower().index("search query"):]
    assert row_line(after, "3", "Bank99")


def test_search_all_is_ordinary_term(home):
    populate(home, ITEMS)
    res = unlock_and(home, ["s", "all", "q"])
    low = res.low
    assert "no results" in low or "not found" in low


def test_search_shortcut_b_returns_to_menu(home):
    populate(home, ITEMS)
    res = unlock_and(home, ["s", "B", "q"])
    low = res.low
    after = low[low.index("search query"):]
    assert "saved in the vault" in after
    assert "no results" not in after and "not found" not in after
    assert res.code == 0


def test_search_shortcut_q_exits(home):
    res = unlock_and(home, ["s", "Q"])
    assert res.code == 0


def test_search_shortcut_s_new_search(home):
    populate(home, ITEMS)
    res = unlock_and(home, ["s", "S", "Gmail", "b", "q"])
    assert res.low.count("search query") >= 2
    assert "gmail note" in res.out


def test_search_shortcut_a_adds(home):
    res = unlock_and(home, ["s", "a", "NewOne", "u", "l", "p", "", "q"])
    assert "1 saved in the vault" in res.out


def test_all_then_search_query(home):
    populate(home, ITEMS)
    res = unlock_and(home, ["all", "Gmail", "b", "q"])
    assert "gmail note" in res.out


def test_item_view_s_starts_new_search(home):
    populate(home, ITEMS)
    res = unlock_and(home, ["s", "GitHub", "s", "Gmail", "b", "q"])
    assert "gh note one" in res.out
    assert "gmail note" in res.out
    assert res.code == 0


def test_item_view_b_returns_to_menu(home):
    populate(home, ITEMS)
    res = unlock_and(home, ["s", "GitHub", "b", "q"])
    idx = res.out.rindex("gh note one")
    assert "saved in the vault" in res.out[idx:]
    assert res.code == 0
