import re

from conftest import MASTER


def low(s):
    return s.lower()


def row_line(output, *cells):
    """Return the first output line containing all given cells."""
    for line in output.splitlines():
        if all(c in line for c in cells):
            return line
    return None


def header_ok(output):
    for line in output.splitlines():
        idx = [line.find(h) for h in ("Item", "Category", "Name", "URL", "Login")]
        if all(i >= 0 for i in idx) and idx == sorted(idx):
            return True
    return False


# ---------------------------------------------------------------- setup


def test_first_run_setup_banner_welcome_and_creates_vault(vault):
    res = vault.run([MASTER, MASTER])
    assert "Vault Password Manager" in res.output
    assert "welcome" in low(res.output)
    assert vault.dir.is_dir()
    assert len(vault.files()) >= 2, "expected config file and vault payload"
    assert "write" in low(res.output)
    # setup does not leave the vault open
    assert "saved in the vault" not in res.output


def test_setup_prints_salt_reminder(vault):
    res = vault.run([MASTER, MASTER])
    assert "salt" in low(res.output)
    assert "write it down" in low(res.output) or "write" in low(res.output)


def test_setup_rejects_short_key_and_restarts(vault):
    res = vault.run(["short", "short", MASTER, MASTER, MASTER, "q"])
    out = low(res.output)
    assert "welcome" in out
    assert out.count("welcome") >= 2, "setup should restart from the beginning"
    assert "saved in the vault" in out  # eventually unlocked with valid key


def test_setup_rejects_mismatch_and_restarts(vault):
    res = vault.run([MASTER, MASTER + "x", MASTER, MASTER, MASTER, "q"])
    out = low(res.output)
    assert out.count("welcome") >= 2
    assert "0 saved in the vault" in out


def test_setup_requires_unlock_then_menu(vault):
    res = vault.run([MASTER, MASTER, MASTER, "q"])
    assert "0 saved in the vault" in res.output
    assert res.returncode == 0


# ---------------------------------------------------------------- unlock


def test_unlock_success_shows_menu(ready_vault):
    res = ready_vault.run([MASTER, "q"])
    assert "Vault Password Manager" in res.output
    assert "welcome" not in low(res.output)
    assert "0 saved in the vault" in res.output
    assert res.returncode == 0


def test_unlock_retry_after_failure(ready_vault):
    res = ready_vault.run(["wrong-key-1", MASTER, "q"])
    assert "0 saved in the vault" in res.output


def test_three_failures_lock_out(ready_vault):
    res = ready_vault.run(["bad-key-01", "bad-key-02", "bad-key-03", MASTER, "q"])
    out = low(res.output)
    assert "lock" in out and "master" in out
    assert "saved in the vault" not in out


def test_two_failures_then_success(ready_vault):
    res = ready_vault.run(["bad-key-01", "bad-key-02", MASTER, "q"])
    assert "0 saved in the vault" in res.output


def test_salt_config_reused_across_runs(ready_vault):
    before = ready_vault.files()
    ready_vault.run([MASTER, "q"])
    after = ready_vault.files()
    unchanged = [p for p in before if after.get(p) == before[p]]
    assert unchanged, "config file (salt) should be persisted unchanged"


def test_payload_without_config_errors(ready_vault):
    before = ready_vault.files()
    ready_vault.add("site", "https://x.example", "me", "pw-123456")
    after = ready_vault.files()
    config = [p for p in before if after.get(p) == before[p]]
    if not config:
        config = [p for p in after if "conf" in p.name.lower()]
    assert config, "could not identify config file"
    for p in config:
        p.unlink()
    res = ready_vault.run([MASTER, "q"])
    assert res.returncode != 0
    assert res.output.strip()
    assert "saved in the vault" not in res.output


# ---------------------------------------------------------------- menu / add


def test_menu_advertises_actions(ready_vault):
    res = ready_vault.run([MASTER, "q"])
    # tolerate decorations like "[s]earch" or "(a)dd"
    out = re.sub(r"[\[\]()<>{}*_|]", "", low(res.output))
    for word in ("search", "all", "add", "quit"):
        assert word in out


def test_menu_case_insensitive_quit(ready_vault):
    res = ready_vault.run([MASTER, "Q"])
    assert res.returncode == 0
    assert "0 saved in the vault" in res.output


def test_add_secret_increments_count(ready_vault):
    res = ready_vault.add("github", "https://github.com", "alice", "s3cret-pw!",
                          ["note one"])
    assert "1 saved in the vault" in res.output
    res = ready_vault.run([MASTER, "q"])
    assert "1 saved in the vault" in res.output


def test_add_uppercase_command(ready_vault):
    ready_vault.run([MASTER, "A", "n1", "u1", "l1", "pw-aaaa", "", "q"])
    res = ready_vault.run([MASTER, "q"])
    assert "1 saved in the vault" in res.output


def test_password_and_notes_encrypted_at_rest(ready_vault):
    ready_vault.add("bank", "https://bank.example", "bob",
                    "UniquePassw0rdXYZ", ["SecretNoteMarkerQQ"])
    data = ready_vault.all_bytes()
    assert b"UniquePassw0rdXYZ" not in data
    assert b"SecretNoteMarkerQQ" not in data


def test_list_all_table_and_ids(ready_vault):
    ready_vault.add("alpha", "https://a.example", "ann", "pw-aaaaa")
    ready_vault.add("beta", "https://b.example", "ben", "pw-bbbbb")
    res = ready_vault.run([MASTER, "all", "b", "q"])
    assert header_ok(res.output)
    l1 = row_line(res.output, "alpha", "https://a.example", "ann")
    l2 = row_line(res.output, "beta", "https://b.example", "ben")
    assert l1 and l2
    assert re.search(r"\b1\b", l1) and re.search(r"\b2\b", l2)
    assert res.output.index(l1) < res.output.index(l2)
    assert "pw-aaaaa" not in res.output


def test_list_all_empty(ready_vault):
    res = ready_vault.run([MASTER, "all", "b", "q"])
    assert "Empty!" in res.output


def test_all_continues_to_search_prompt(ready_vault):
    ready_vault.add("alpha", "https://a.example", "ann", "pw-aaaaa")
    res = ready_vault.run([MASTER, "all", "b", "q"])
    out = res.output
    assert "search query" in low(out)
    assert out.find("alpha") < low(out).rfind("search query")


# ---------------------------------------------------------------- search


def test_empty_query(ready_vault):
    res = ready_vault.run([MASTER, "s", "", "q"])
    out = low(res.output)
    assert "search query" in out
    tail = out[out.find("search query"):]
    assert "query" in tail and ("empty" in tail or "blank" in tail)
    assert res.returncode == 0


def test_no_results(ready_vault):
    ready_vault.add("alpha", "https://a.example", "ann", "pw-aaaaa")
    res = ready_vault.run([MASTER, "s", "zzzzz", "q"])
    out = low(res.output)
    assert "no results" in out or "not found" in out
    assert res.returncode == 0


def test_search_is_case_sensitive(ready_vault):
    ready_vault.add("alpha", "https://a.example", "ann", "pw-aaaaa")
    res = ready_vault.run([MASTER, "s", "ALPHA", "q"])
    out = low(res.output)
    assert "no results" in out or "not found" in out


def test_single_match_opens_item_view_with_notes(ready_vault):
    ready_vault.add("github", "https://github.com", "alice", "pw-gggggg",
                    ["line one", "line two"])
    res = ready_vault.run([MASTER, "s", "git", "b", "q"])
    out = res.output
    assert header_ok(out)
    assert row_line(out, "github", "https://github.com", "alice")
    assert "Notes:" in out
    assert "line one\nline two" in out
    assert res.returncode == 0


def test_search_matches_url_and_login(ready_vault):
    ready_vault.add("alpha", "https://only-url.example", "ann", "pw-aaaaa")
    ready_vault.add("beta", "https://b.example", "loginmarker", "pw-bbbbb")
    res = ready_vault.run([MASTER, "s", "only-url", "b", "q"])
    assert row_line(res.output, "alpha", "https://only-url.example", "ann")
    res = ready_vault.run([MASTER, "s", "loginmark", "b", "q"])
    assert row_line(res.output, "beta", "https://b.example", "loginmarker")


def test_numeric_query_id_lookup(ready_vault):
    ready_vault.add("alpha", "https://a.example", "ann", "pw-aaaaa")
    ready_vault.add("beta", "https://b.example", "ben", "pw-bbbbb")
    res = ready_vault.run([MASTER, "s", "2", "b", "q"])
    assert row_line(res.output, "beta", "https://b.example", "ben")
    assert row_line(res.output, "alpha", "https://a.example", "ann") is None


def test_numeric_query_falls_back_to_keyword(ready_vault):
    ready_vault.add("site404", "https://a.example", "ann", "pw-aaaaa")
    res = ready_vault.run([MASTER, "s", "404", "b", "q"])
    assert row_line(res.output, "site404", "https://a.example", "ann")
    assert "Notes:" not in res.output


def test_multiple_matches_choose_by_id(ready_vault):
    ready_vault.add("mail-a", "https://a.example", "ann", "pw-aaaaa", ["NOTE-A"])
    ready_vault.add("other", "https://o.example", "oscar", "pw-ooooo")
    ready_vault.add("mail-b", "https://b.example", "ben", "pw-bbbbb", ["NOTE-B"])
    res = ready_vault.run([MASTER, "s", "mail", "3", "b", "q"])
    out = res.output
    assert header_ok(out)
    la = row_line(out, "mail-a", "https://a.example", "ann")
    lb = row_line(out, "mail-b", "https://b.example", "ben")
    assert la and lb
    assert out.index(la) < out.index(lb)
    assert "NOTE-B" in out
    assert "NOTE-A" not in out
    assert row_line(out, "other", "https://o.example", "oscar") is None


def test_multiple_matches_invalid_choice_returns_to_menu(ready_vault):
    ready_vault.add("mail-a", "https://a.example", "ann", "pw-aaaaa", ["NOTE-A"])
    ready_vault.add("mail-b", "https://b.example", "ben", "pw-bbbbb", ["NOTE-B"])
    res = ready_vault.run([MASTER, "s", "mail", "99", "q"])
    assert "NOTE-A" not in res.output and "NOTE-B" not in res.output
    assert res.output.count("2 saved in the vault") >= 2
    assert res.returncode == 0


def test_search_prompt_b_returns_to_menu(ready_vault):
    res = ready_vault.run([MASTER, "s", "B", "q"])
    out = low(res.output)
    assert out.count("0 saved in the vault") >= 2
    assert "no results" not in out and "not found" not in out
    assert res.returncode == 0


def test_search_prompt_q_quits(ready_vault):
    res = ready_vault.run([MASTER, "s", "Q"])
    assert res.returncode == 0
    assert low(res.output).count("0 saved in the vault") == 1


def test_search_prompt_a_dispatches_to_add(ready_vault):
    ready_vault.run([MASTER, "s", "a", "nm", "https://u", "lg", "pw-zzzzz", "", "q"])
    res = ready_vault.run([MASTER, "q"])
    assert "1 saved in the vault" in res.output


def test_search_prompt_s_starts_new_search(ready_vault):
    ready_vault.add("alpha", "https://a.example", "ann", "pw-aaaaa", ["NOTE-A"])
    res = ready_vault.run([MASTER, "s", "S", "alpha", "b", "q"])
    assert low(res.output).count("search query") >= 2
    assert "NOTE-A" in res.output


def test_all_at_search_prompt_is_search_term(ready_vault):
    ready_vault.add("alpha", "https://a.example", "ann", "pw-aaaaa")
    ready_vault.add("ballpark", "https://b.example", "ben", "pw-bbbbb", ["NOTE-B"])
    res = ready_vault.run([MASTER, "s", "all", "b", "q"])
    assert "NOTE-B" in res.output
    assert row_line(res.output, "alpha", "https://a.example", "ann") is None


def test_item_view_s_starts_new_search(ready_vault):
    ready_vault.add("alpha", "https://a.example", "ann", "pw-aaaaa", ["NOTE-A"])
    ready_vault.add("beta", "https://b.example", "ben", "pw-bbbbb", ["NOTE-B"])
    res = ready_vault.run([MASTER, "s", "alpha", "s", "beta", "b", "q"])
    assert "NOTE-A" in res.output and "NOTE-B" in res.output
    assert res.returncode == 0


# ---------------------------------------------------------------- notes


def test_notes_limited_to_15_nonempty_lines(ready_vault):
    notes = [f"noteline{i:02d}" for i in range(1, 21)]
    ready_vault.add("many", "https://m.example", "mm", "pw-mmmmm", notes)
    res = ready_vault.run([MASTER, "s", "many", "b", "q"])
    out = res.output
    assert "Notes:" in out
    assert "\n".join(notes[:15]) in out
    assert "noteline16" not in out
    # 16th+ lines must not have been consumed as menu commands breaking state
    assert "1 saved in the vault" in out


def test_secret_without_notes_has_no_notes_header(ready_vault):
    ready_vault.add("plain", "https://p.example", "pp", "pw-ppppp")
    res = ready_vault.run([MASTER, "s", "plain", "b", "q"])
    assert row_line(res.output, "plain", "https://p.example", "pp")
    assert "Notes:" not in res.output


def test_add_prints_confirmation(ready_vault):
    before = ready_vault.run([MASTER, "q"]).output
    res = ready_vault.add("x", "https://x.example", "xx", "pw-xxxxx")
    assert "1 saved in the vault" in res.output
    assert len(res.output) > len(before)
