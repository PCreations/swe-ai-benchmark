import re

from conftest import MASTER


HEADERS = ["Item", "Category", "Name", "URL", "Login"]


def assert_quit_ok(r):
    assert not r.timed_out, r.output
    assert r.returncode == 0, r.output


def has_table_header(text):
    for line in text.splitlines():
        positions = [line.find(h) for h in HEADERS]
        if all(p >= 0 for p in positions) and positions == sorted(positions):
            return True
    return False


# ---------------------------------------------------------------- setup

def test_first_run_setup_shows_banner_welcome_and_creates_vault(vault):
    r = vault.run([MASTER, MASTER, MASTER, "q"])
    assert not r.timed_out, r.output
    assert "Vault Password Manager" in r.output
    assert "welcome" in r.output.lower()
    assert vault.dir.is_dir()
    assert len(vault.files()) >= 2  # config + encrypted payload


def test_setup_does_not_open_vault_must_unlock_afterwards(vault):
    vault.setup()
    r = vault.session(["q"])
    assert "Vault Password Manager" in r.output
    assert "welcome" not in r.output.lower()
    assert "0 saved in the vault" in r.output
    assert_quit_ok(r)


def test_setup_rejects_short_key_and_restarts(vault):
    r = vault.run(["short", "short", MASTER, MASTER, MASTER, "q"])
    assert not r.timed_out, r.output
    assert r.output.lower().count("welcome") >= 2, r.output
    r2 = vault.session(["q"])
    assert "0 saved in the vault" in r2.output
    # the short key must not have been accepted
    r3 = vault.run(["short", "short", "short"])
    assert "saved in the vault" not in r3.output


def test_setup_rejects_mismatched_confirmation_and_restarts(vault):
    r = vault.run([MASTER, "Different123", MASTER, MASTER, MASTER, "q"])
    assert not r.timed_out, r.output
    assert r.output.lower().count("welcome") >= 2, r.output
    r2 = vault.session(["q"])
    assert "0 saved in the vault" in r2.output
    assert_quit_ok(r2)


def test_setup_prints_salt_reminder(vault):
    r = vault.setup()
    assert "salt" in r.output.lower()


# ---------------------------------------------------------------- unlock

def test_wrong_key_then_right_key_unlocks(ready_vault):
    r = ready_vault.run(["WrongKey111", MASTER, "q"])
    assert "Vault Password Manager" in r.output
    assert "0 saved in the vault" in r.output
    assert_quit_ok(r)


def test_three_failed_attempts_lock_out(ready_vault):
    r = ready_vault.run(["WrongKey111", "WrongKey222", "WrongKey333"])
    assert not r.timed_out, r.output
    low = r.output.lower()
    assert "lock" in low and "master" in low
    assert "saved in the vault" not in r.output


def test_lockout_does_not_accept_fourth_attempt(ready_vault):
    r = ready_vault.run(["WrongKey111", "WrongKey222", "WrongKey333", MASTER, "q"])
    assert not r.timed_out, r.output
    assert "saved in the vault" not in r.output


def test_missing_config_with_payload_exits_nonzero(ready_vault):
    files = sorted(ready_vault.files(), key=lambda p: ("conf" not in p.name.lower(), p.name))
    assert files
    found = False
    for f in files[:3]:
        backup = f.read_bytes()
        f.unlink()
        r = ready_vault.run([MASTER, "q"], timeout=12)
        f.write_bytes(backup)
        if r.timed_out:
            continue
        if r.returncode != 0 and "saved in the vault" not in r.output \
                and "welcome" not in r.output.lower() and r.output.strip():
            found = True
            break
    assert found, "removing the config file should produce an error and non-zero exit"


# ---------------------------------------------------------------- menu & add

def test_menu_quit_and_case_insensitive(ready_vault):
    r = ready_vault.session(["Q"])
    assert "0 saved in the vault" in r.output
    assert_quit_ok(r)


def test_add_secret_increments_count_and_persists(ready_vault):
    v = ready_vault
    r = v.session(v.add_secret("github", "https://github.com", "alice", "pw1", ["n1"]) + ["q"])
    assert "1 saved in the vault" in r.output
    assert_quit_ok(r)
    r2 = v.session(["q"])
    assert "1 saved in the vault" in r2.output


def test_add_uppercase_A(ready_vault):
    v = ready_vault
    r = v.session(["A", "site", "https://x.org", "bob", "pw", "", "q"])
    assert "1 saved in the vault" in r.output
    assert_quit_ok(r)


def test_password_and_notes_not_stored_in_plaintext(ready_vault):
    v = ready_vault
    pwd = "Sup3rS3cretPwdZZ"
    note = "HiddenNoteQQ"
    r = v.session(v.add_secret("mail", "https://mail.example", "carol", pwd, [note]) + ["q"])
    assert_quit_ok(r)
    for f in v.files():
        data = f.read_bytes()
        assert pwd.encode() not in data
        assert note.encode() not in data


# ---------------------------------------------------------------- listing

def test_all_on_empty_vault_prints_empty(ready_vault):
    r = ready_vault.session(["all", "b", "q"])
    assert "Empty!" in r.output
    assert_quit_ok(r)


def test_all_lists_table_sorted_with_ids_and_goes_to_search(ready_vault):
    v = ready_vault
    lines = []
    lines += v.add_secret("alpha-site", "https://alpha.io", "user-alpha", "p1")
    lines += v.add_secret("beta-site", "https://beta.io", "user-beta", "p2")
    lines += v.add_secret("gamma-site", "https://gamma.io", "user-gamma", "p3")
    r = v.session(lines + ["all", "b", "q"])
    assert_quit_ok(r)
    assert "3 saved in the vault" in r.output
    assert has_table_header(r.output), r.output
    out = r.output
    a, b, g = (out.rfind(n) for n in ("alpha-site", "beta-site", "gamma-site"))
    assert 0 <= a < b < g
    for line in out.splitlines():
        if "alpha-site" in line and "https://alpha.io" in line:
            assert re.search(r"\b1\b", line)
            assert "user-alpha" in line
        if "gamma-site" in line and "https://gamma.io" in line:
            assert re.search(r"\b3\b", line)
    # after `all` comes the search prompt
    tail = out[out.rfind("gamma.io"):]
    assert "search query" in tail.lower()


def test_all_then_q_at_search_prompt_exits(ready_vault):
    r = ready_vault.session(["all", "q"])
    assert_quit_ok(r)


def test_all_then_a_dispatches_add(ready_vault):
    r = ready_vault.session(["all", "a", "viaSearch", "https://v.io", "vic", "pw", "", "q"])
    assert_quit_ok(r)
    assert "1 saved in the vault" in r.output


# ---------------------------------------------------------------- search

def make_items(v):
    lines = []
    lines += v.add_secret("github", "https://github.com", "alice", "pw1", ["note-github"])
    lines += v.add_secret("gitlab", "https://gitlab.com", "bob", "pw2", ["note-gitlab"])
    lines += v.add_secret("bank42", "https://bank.example", "carol", "pw3", ["note-bank"])
    r = v.session(lines + ["q"])
    assert_quit_ok(r)
    assert "3 saved in the vault" in r.output


def test_search_prompt_text_and_empty_query(ready_vault):
    r = ready_vault.session(["s", "", "q"])
    assert_quit_ok(r)
    low = r.output.lower()
    assert "search query" in low
    m = [l for l in low.splitlines() if "query" in l and ("empty" in l or "blank" in l)]
    assert m, r.output


def test_search_single_match_opens_item_view_with_notes(ready_vault):
    v = ready_vault
    make_items(v)
    r = v.session(["s", "bank", "b", "q"])
    assert_quit_ok(r)
    assert "Notes:" in r.output
    assert "note-bank" in r.output
    assert "note-github" not in r.output
    assert has_table_header(r.output)


def test_search_no_results(ready_vault):
    v = ready_vault
    make_items(v)
    r = v.session(["s", "zzznomatch", "q"])
    assert_quit_ok(r)
    low = r.output.lower()
    assert "no results" in low or "not found" in low


def test_search_is_case_sensitive(ready_vault):
    v = ready_vault
    make_items(v)
    r = v.session(["s", "GITHUB", "q"])
    assert_quit_ok(r)
    low = r.output.lower()
    assert "no results" in low or "not found" in low
    assert "note-github" not in r.output


def test_search_matches_url_and_login(ready_vault):
    v = ready_vault
    make_items(v)
    r = v.session(["s", "bank.example", "b", "s", "carol", "b", "q"])
    assert_quit_ok(r)
    assert r.output.count("note-bank") >= 2


def test_search_multiple_matches_choose_by_id(ready_vault):
    v = ready_vault
    make_items(v)
    r = v.session(["s", "git", "2", "b", "q"])
    assert_quit_ok(r)
    assert has_table_header(r.output)
    assert "note-gitlab" in r.output
    assert "note-github" not in r.output
    gh = r.output.find("github")
    gl = r.output.find("gitlab")
    assert 0 <= gh < gl


def test_search_multiple_matches_invalid_choice_returns_to_menu(ready_vault):
    v = ready_vault
    make_items(v)
    r = v.session(["s", "git", "3", "q"])
    assert_quit_ok(r)
    assert "Notes:" not in r.output
    assert "note-bank" not in r.output


def test_numeric_query_exact_id(ready_vault):
    v = ready_vault
    make_items(v)
    r = v.session(["s", "2", "b", "q"])
    assert_quit_ok(r)
    assert "note-gitlab" in r.output
    assert "note-github" not in r.output


def test_numeric_query_falls_back_to_keyword(ready_vault):
    v = ready_vault
    make_items(v)
    r = v.session(["s", "42", "b", "q"])
    assert_quit_ok(r)
    assert "note-bank" in r.output


def test_search_prompt_b_returns_to_menu(ready_vault):
    v = ready_vault
    make_items(v)
    r = v.session(["s", "b", "q"])
    assert_quit_ok(r)
    assert r.output.count("3 saved in the vault") >= 2
    low = r.output.lower()
    assert "no results" not in low and "not found" not in low


def test_search_prompt_s_starts_new_search(ready_vault):
    v = ready_vault
    make_items(v)
    r = v.session(["s", "S", "bank", "b", "q"])
    assert_quit_ok(r)
    assert r.output.lower().count("search query") >= 2
    assert "note-bank" in r.output


def test_search_prompt_all_is_ordinary_term(ready_vault):
    v = ready_vault
    make_items(v)
    r = v.session(["s", "all", "q"])
    assert_quit_ok(r)
    low = r.output.lower()
    assert "no results" in low or "not found" in low


def test_item_view_s_starts_new_search(ready_vault):
    v = ready_vault
    make_items(v)
    r = v.session(["s", "bank", "s", "1", "b", "q"])
    assert_quit_ok(r)
    assert "note-bank" in r.output
    assert "note-github" in r.output


def test_notes_multiline_capped_at_15(ready_vault):
    v = ready_vault
    notes = ["nl%02d" % i for i in range(1, 18)]
    r = v.session(v.add_secret("noted", "https://n.io", "nina", "pw", notes) + ["q"])
    assert_quit_ok(r)
    assert "1 saved in the vault" in r.output
    r2 = v.session(["s", "noted", "b", "q"])
    assert_quit_ok(r2)
    out = r2.output[r2.output.find("Notes:"):]
    for n in notes[:15]:
        assert n in out
    assert "nl16" not in out and "nl17" not in out
    assert "nl01\nnl02" in out
