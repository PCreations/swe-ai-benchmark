import re

from conftest import MASTER, add_input, copy_home, lines, run, vault_files

HEADERS = ["Item", "Category", "Name", "URL", "Login"]


def assert_table_header(out):
    hdr = [l for l in out.splitlines() if all(h in l for h in HEADERS)]
    assert hdr, out
    line = hdr[0]
    positions = [line.index(h) for h in HEADERS]
    assert positions == sorted(positions), line


# ---------------------------------------------------------------- setup

def test_first_run_setup_creates_vault_and_requires_unlock(home):
    r = run(home, lines(MASTER, MASTER, MASTER, "q"))
    assert r.returncode == 0, r
    assert "Vault Password Manager" in r.out
    assert "welcome" in r.out.lower()
    assert (home / ".vault").is_dir()
    assert len(vault_files(home)) >= 2  # config + payload
    assert "salt" in r.out.lower()
    # Setup does not leave vault open: the unlock must happen, then menu
    assert "0 saved in the vault" in r.out


def test_setup_without_unlock_does_not_reach_menu(home):
    # Only setup input then EOF: menu must not be shown
    r = run(home, lines(MASTER, MASTER))
    assert "saved in the vault" not in r.out
    assert (home / ".vault").is_dir()


def test_setup_rejects_short_key_and_restarts(home):
    r = run(home, lines("short", "short", MASTER, MASTER, MASTER, "q"))
    assert r.returncode == 0, r
    assert r.out.lower().count("welcome") >= 2, r.out
    assert "0 saved in the vault" in r.out


def test_setup_rejects_mismatch_and_restarts(home):
    r = run(home, lines(MASTER, MASTER + "x", MASTER, MASTER, MASTER, "q"))
    assert r.returncode == 0, r
    assert r.out.lower().count("welcome") >= 2, r.out
    assert "0 saved in the vault" in r.out


def test_seven_char_key_rejected_eight_accepted(home):
    r = run(home, lines("1234567", "1234567", "12345678", "12345678", "12345678", "q"))
    assert r.out.lower().count("welcome") >= 2, r.out
    assert "0 saved in the vault" in r.out


def test_salt_printed_at_setup_is_persisted_in_config(home):
    r = run(home, lines(MASTER, MASTER, MASTER, "q"))
    contents = ""
    for f in vault_files(home):
        contents += f.read_bytes().decode("utf-8", errors="replace")
    tokens = set(re.findall(r"[A-Za-z0-9+/=_\-]{12,}", r.out))
    assert any(t in contents for t in tokens), r.out


def test_payload_without_config_errors(vault_home, tmp_path):
    files = vault_files(vault_home)
    failures = 0
    for i, f in enumerate(files):
        h = copy_home(vault_home, tmp_path / f"h{i}")
        (h / f.relative_to(vault_home)).unlink()
        r = run(h, lines(MASTER, MASTER, MASTER, "q"))
        if r.returncode != 0 and "config" in r.out.lower():
            assert "saved in the vault" not in r.out
            failures += 1
    assert failures >= 1


# ---------------------------------------------------------------- unlock

def test_existing_vault_unlock(vault_home):
    r = run(vault_home, lines(MASTER, "q"))
    assert r.returncode == 0, r
    assert "Vault Password Manager" in r.out
    assert "welcome" not in r.out.lower()
    assert "0 saved in the vault" in r.out


def test_wrong_key_then_right_key(vault_home):
    r = run(vault_home, lines("wrong-key-1", "wrong-key-2", MASTER, "q"))
    assert r.returncode == 0, r
    assert "0 saved in the vault" in r.out


def test_three_failures_lock_out(vault_home):
    r = run(vault_home, lines("wrong-key-1", "wrong-key-2", "wrong-key-3", MASTER, "q"))
    low = r.out.lower()
    assert "lock" in low and "master" in low
    assert "saved in the vault" not in r.out


# ---------------------------------------------------------------- menu / add

def test_menu_advertises_actions(vault_home):
    r = run(vault_home, lines(MASTER, "q"))
    low = r.out.lower()
    for word in ("search", "all", "add", "quit"):
        assert word in low


def test_menu_case_insensitive_quit(vault_home):
    r = run(vault_home, lines(MASTER, "Q", "this-should-not-matter"))
    assert r.returncode == 0, r
    assert r.out.count("saved in the vault") == 1


def test_add_secret_and_count_persists(vault_home):
    r = run(vault_home, lines(MASTER) + add_input("github", "https://github.com", "octo", "pw-123456", ["n1"]) + "q\n")
    assert r.returncode == 0, r
    assert "1 saved in the vault" in r.out
    r2 = run(vault_home, lines(MASTER, "q"))
    assert "1 saved in the vault" in r2.out


def test_add_uppercase_command(vault_home):
    r = run(vault_home, lines(MASTER) + add_input("x1", "u", "l", "p").replace("a\n", "A\n", 1) + "q\n")
    assert "1 saved in the vault" in r.out


def test_password_and_notes_not_stored_in_plaintext(vault_home):
    secret_pw = "SuperSecretPw987"
    secret_note = "TopSecretNoteText654"
    run(vault_home, lines(MASTER) + add_input("site", "https://x.io", "me", secret_pw, [secret_note]) + "q\n")
    for f in vault_files(vault_home):
        data = f.read_bytes()
        assert secret_pw.encode() not in data, f
        assert secret_note.encode() not in data, f


def test_wrong_key_still_fails_after_secrets(vault_home):
    run(vault_home, lines(MASTER) + add_input("site", "u", "l", "pw") + "q\n")
    r = run(vault_home, lines("bad-key-11", "bad-key-22", "bad-key-33"))
    assert "saved in the vault" not in r.out


# ---------------------------------------------------------------- listing

def seed(home, items):
    s = lines(MASTER)
    for name, url, login, pw, notes in items:
        s += add_input(name, url, login, pw, notes)
    s += "q\n"
    r = run(home, s)
    assert f"{len(items)} saved in the vault" in r.out, r
    return r


ITEMS = [
    ("zeta", "https://zeta.com", "zuser", "pw1", ["zeta note"]),
    ("Alpha", "https://alpha.org", "auser", "pw2", []),
    ("beta-zeta", "https://b.net", "buser", "pw3", ["line one", "line two"]),
]


def test_show_all_lists_table_by_id_then_search_prompt(vault_home):
    seed(vault_home, ITEMS)
    r = run(vault_home, lines(MASTER, "all", "b", "q"))
    assert r.returncode == 0, r
    assert_table_header(r.out)
    i_z = r.out.index("https://zeta.com")
    i_a = r.out.index("https://alpha.org")
    i_b = r.out.index("https://b.net")
    assert i_z < i_a < i_b
    assert "search query" in r.out[i_b:]
    # 'b' returned to menu: menu shown again after listing
    assert "saved in the vault" in r.out[i_b:]


def test_show_all_uppercase(vault_home):
    seed(vault_home, ITEMS[:1])
    r = run(vault_home, lines(MASTER, "ALL", "b", "q"))
    assert "https://zeta.com" in r.out


def test_show_all_empty(vault_home):
    r = run(vault_home, lines(MASTER, "all", "b", "q"))
    assert "Empty!" in r.out
    assert "search query" in r.out


def test_ids_start_at_one_and_increment(vault_home):
    seed(vault_home, ITEMS)
    r = run(vault_home, lines(MASTER, "all", "b", "q"))
    rows = {}
    for l in r.out.splitlines():
        for name, url, *_ in ITEMS:
            if url in l:
                m = re.search(r"\b(\d+)\b", l)
                rows[name] = int(m.group(1))
    assert rows == {"zeta": 1, "Alpha": 2, "beta-zeta": 3}


# ---------------------------------------------------------------- search

def test_search_prompt_and_empty_query(vault_home):
    seed(vault_home, ITEMS)
    r = run(vault_home, lines(MASTER, "s", "", "q"))
    assert r.returncode == 0, r
    assert "search query" in r.out
    low = r.out.lower()
    after = low[low.index("search query"):]
    assert "query" in after and ("empty" in after or "blank" in after)
    assert after.count("saved in the vault") >= 1


def test_single_match_opens_item_view_with_notes(vault_home):
    seed(vault_home, ITEMS)
    r = run(vault_home, lines(MASTER, "s", "alpha.org", "b", "q"))
    assert r.returncode == 0, r
    assert_table_header(r.out)
    assert "auser" in r.out
    assert "zuser" not in r.out
    r = run(vault_home, lines(MASTER, "s", "buser", "b", "q"))
    assert "Notes:" in r.out
    assert "line one\nline two" in r.out


def test_item_view_without_notes_has_no_notes_header(vault_home):
    seed(vault_home, ITEMS)
    r = run(vault_home, lines(MASTER, "s", "Alpha", "b", "q"))
    assert "auser" in r.out
    assert "Notes:" not in r.out


def test_search_is_case_sensitive(vault_home):
    seed(vault_home, ITEMS)
    r = run(vault_home, lines(MASTER, "s", "ALPHA", "q"))
    low = r.out.lower()
    assert "no results" in low or "not found" in low
    assert "auser" not in r.out


def test_no_results_returns_to_menu(vault_home):
    seed(vault_home, ITEMS)
    r = run(vault_home, lines(MASTER, "s", "nomatchxyz", "q"))
    assert r.returncode == 0, r
    low = r.out.lower()
    idx = max(low.rfind("no results"), low.rfind("not found"))
    assert idx >= 0
    assert "saved in the vault" in low[idx:]


def test_multiple_matches_table_then_choose_id(vault_home):
    seed(vault_home, ITEMS)
    r = run(vault_home, lines(MASTER, "s", "zeta", "3", "b", "q"))
    assert r.returncode == 0, r
    assert "https://zeta.com" in r.out and "https://b.net" in r.out
    assert r.out.index("https://zeta.com") < r.out.index("https://b.net")
    assert "https://alpha.org" not in r.out
    # chose ID 3 -> item view with its notes
    assert "Notes:" in r.out
    assert "line one" in r.out
    assert "zeta note" not in r.out


def test_multiple_matches_invalid_choice_returns_to_menu(vault_home):
    seed(vault_home, ITEMS)
    r = run(vault_home, lines(MASTER, "s", "zeta", "2", "q"))
    assert r.returncode == 0, r
    assert "Notes:" not in r.out
    assert "auser" not in r.out
    assert r.out.count("saved in the vault") >= 2


def test_numeric_query_exact_id(vault_home):
    seed(vault_home, ITEMS)
    r = run(vault_home, lines(MASTER, "s", "2", "b", "q"))
    assert "auser" in r.out
    assert "zuser" not in r.out and "buser" not in r.out


def test_numeric_query_falls_back_to_keyword(vault_home):
    seed(vault_home, [("site", "https://port8080.io", "u1", "p", ["n8080"])])
    r = run(vault_home, lines(MASTER, "s", "8080", "b", "q"))
    assert "u1" in r.out
    assert "Notes:" in r.out and "n8080" in r.out


def test_search_matches_login_field(vault_home):
    seed(vault_home, ITEMS)
    r = run(vault_home, lines(MASTER, "s", "zuser", "b", "q"))
    assert "zeta note" in r.out


def test_search_does_not_match_notes(vault_home):
    seed(vault_home, ITEMS)
    r = run(vault_home, lines(MASTER, "s", "line one", "q"))
    low = r.out.lower()
    assert "no results" in low or "not found" in low


# ---------------------------------------------------------------- search prompt shortcuts

def test_search_prompt_b_returns_to_menu(vault_home):
    seed(vault_home, ITEMS)
    r = run(vault_home, lines(MASTER, "s", "B", "q"))
    assert r.returncode == 0, r
    low = r.out.lower()
    assert "no results" not in low and "not found" not in low
    assert low[low.index("search query"):].count("saved in the vault") >= 1


def test_search_prompt_q_exits(vault_home):
    seed(vault_home, ITEMS)
    r = run(vault_home, lines(MASTER, "s", "Q", "garbage"))
    assert r.returncode == 0, r
    assert r.out.count("saved in the vault") == 1


def test_search_prompt_s_restarts_search(vault_home):
    seed(vault_home, ITEMS)
    r = run(vault_home, lines(MASTER, "s", "s", "zuser", "b", "q"))
    assert r.out.count("search query") >= 2
    assert "zeta note" in r.out


def test_search_prompt_a_dispatches_add(vault_home):
    seed(vault_home, ITEMS)
    r = run(vault_home, lines(MASTER, "s") + add_input("newone", "https://n.io", "nl", "pw") + "q\n")
    assert "4 saved in the vault" in r.out


def test_after_all_a_shortcut_dispatches_add(vault_home):
    r = run(vault_home, lines(MASTER, "all") + add_input("newone", "https://n.io", "nl", "pw") + "q\n")
    assert "1 saved in the vault" in r.out


def test_all_at_search_prompt_is_search_term(vault_home):
    seed(vault_home, [("wallet", "https://w.io", "walluser", "p", ["wnote"])])
    r = run(vault_home, lines(MASTER, "s", "all", "b", "q"))
    assert "Notes:" in r.out and "wnote" in r.out


def test_item_view_s_starts_new_search(vault_home):
    seed(vault_home, ITEMS)
    r = run(vault_home, lines(MASTER, "s", "auser", "s", "zuser", "b", "q"))
    assert r.out.count("search query") >= 2
    assert "zeta note" in r.out


# ---------------------------------------------------------------- notes

def test_notes_capped_at_fifteen_lines(vault_home):
    notes = [f"noteline{i:02d}" for i in range(1, 18)]
    run(vault_home, lines(MASTER) + add_input("cap", "https://cap.io", "capuser", "pw", notes) + "q\n")
    r = run(vault_home, lines(MASTER, "s", "capuser", "b", "q"))
    assert "Notes:" in r.out
    assert "\n".join(f"noteline{i:02d}" for i in range(1, 16)) in r.out
    assert "noteline16" not in r.out
    assert "noteline17" not in r.out
