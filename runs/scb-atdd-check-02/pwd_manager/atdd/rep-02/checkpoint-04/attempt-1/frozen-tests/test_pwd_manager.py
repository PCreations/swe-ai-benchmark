import re
import shutil

from conftest import MASTER, add_input


def after_last(text, marker):
    idx = text.lower().rfind(marker.lower())
    assert idx >= 0, f"{marker!r} not found in output:\n{text}"
    return text[idx:]


def has_row(output, *parts):
    pattern = r".*".join(re.escape(p) for p in parts)
    return any(re.search(pattern, line) for line in output.splitlines())


def header_ok(output):
    return any(
        re.search(r"Item.*Category.*Name.*URL.*Login", line)
        for line in output.splitlines()
    )


# ---------------------------------------------------------------- setup


def test_creates_vault_directory_on_startup(vault):
    vault.run("")
    assert vault.dir.is_dir()


def test_first_run_shows_banner_and_welcome(vault):
    r = vault.setup()
    assert "Vault Password Manager" in r.output, r
    assert "welcome" in r.output.lower(), r


def test_setup_creates_persistent_vault(vault):
    vault.setup()
    assert vault.files(), "setup should persist files in ~/.vault"
    r = vault.session("")
    assert "welcome" not in r.output.lower(), r
    assert "0 saved in the vault" in r.output, r
    assert r.returncode == 0, r


def test_setup_mentions_salt_reminder(vault):
    r = vault.setup()
    assert "salt" in r.output.lower(), r


def test_setup_does_not_open_vault(vault):
    r = vault.setup()
    assert "saved in the vault" not in r.output, r


def test_setup_rejects_short_key_and_restarts(vault):
    r = vault.run("short\nshort\nabcdefgh\nabcdefgh\n")
    assert r.output.lower().count("welcome") >= 2, r
    r2 = vault.session("", key="abcdefgh")
    assert "0 saved in the vault" in r2.output, r2


def test_setup_short_key_not_accepted(vault):
    vault.run("short\nshort\nabcdefgh\nabcdefgh\n")
    r = vault.run("short\nshort\nshort\n")
    assert "saved in the vault" not in r.output, r


def test_setup_rejects_mismatch_and_restarts(vault):
    r = vault.run("goodpass1\ngoodpass2\ngoodpass1\ngoodpass1\n")
    assert r.output.lower().count("welcome") >= 2, r
    r2 = vault.session("", key="goodpass1")
    assert "0 saved in the vault" in r2.output, r2


# ---------------------------------------------------------------- unlock


def test_unlock_shows_banner(ready_vault):
    r = ready_vault.session("")
    assert "Vault Password Manager" in r.output, r


def test_wrong_key_then_right_key(ready_vault):
    r = ready_vault.run(f"wrongkey1\n{MASTER}\nq\n")
    assert "0 saved in the vault" in r.output, r


def test_three_failures_lock_out(ready_vault):
    r = ready_vault.run(f"wrong1xx\nwrong2xx\nwrong3xx\n{MASTER}\nq\n")
    low = r.output.lower()
    assert "lock" in low and "master" in low, r
    assert "saved in the vault" not in r.output, r


def test_two_failures_then_success(ready_vault):
    r = ready_vault.run(f"wrong1xx\nwrong2xx\n{MASTER}\nq\n")
    assert "0 saved in the vault" in r.output, r


def test_missing_config_errors_nonzero(ready_vault):
    v = ready_vault
    files = v.files()
    backup = v.home / "backup"
    shutil.copytree(v.dir, backup)
    found = False
    for f in files:
        rel = f.relative_to(v.dir)
        f.unlink()
        r = v.run(f"{MASTER}\nq\n")
        if r.returncode != 0 and "welcome" not in r.output.lower() and r.output.strip():
            found = True
        shutil.rmtree(v.dir)
        shutil.copytree(backup, v.dir)
        if found:
            break
    assert found, "removing the config file should yield a non-zero exit with an error"


# ---------------------------------------------------------------- menu & add


def test_menu_advertises_actions(ready_vault):
    r = ready_vault.session("")
    low = re.sub(r"[^a-z]", "", r.output.lower())  # tolerate "(s)earch", "[a]dd"
    for word in ("search", "all", "add", "quit"):
        assert word in low, (word, r)


def test_quit_exits_zero(ready_vault):
    r = ready_vault.run(f"{MASTER}\nq\n")
    assert r.returncode == 0, r


def test_quit_uppercase(ready_vault):
    r = ready_vault.run(f"{MASTER}\nQ\n")
    assert r.returncode == 0, r
    assert r.output.count("saved in the vault") == 1, r


def test_add_increments_count_and_confirms(ready_vault):
    r = ready_vault.session(add_input("site", "https://s.example", "me", "pw12345"))
    assert "1 saved in the vault" in r.output, r
    assert "0 saved in the vault" in r.output, r


def test_add_uppercase_command(ready_vault):
    r = ready_vault.session("A\nsite\nhttps://s.example\nme\npw12345\n\n")
    assert "1 saved in the vault" in r.output, r


def test_secrets_persist_across_runs(populated):
    r = populated.session("")
    assert "3 saved in the vault" in r.output, r


def test_password_and_notes_not_in_plain_storage(populated):
    blob = b"".join(f.read_bytes() for f in populated.files())
    for secret in (b"pw-alpha-SECRET", b"pw-beta-SECRET", b"alpha note one", b"gamma note"):
        assert secret not in blob


def test_ids_continue_after_restart(populated):
    populated.session(add_input("delta", "https://delta.example", "dave", "pw-delta"))
    r = populated.session("s\n4\nb\n")
    view = after_last(r.output, "search query")
    assert has_row(view, "4", "delta", "https://delta.example", "dave"), r


# ---------------------------------------------------------------- listing


def test_all_empty_vault(ready_vault):
    r = ready_vault.session("all\nb\n")
    assert "Empty!" in r.output, r
    assert "search query" in r.output.lower(), r


def test_all_lists_table_sorted(populated):
    r = populated.session("all\nb\n")
    out = r.output
    assert header_ok(out), r
    assert "Empty!" not in out
    assert has_row(out, "1", "alpha", "https://alpha.example.com", "user2"), r
    assert has_row(out, "2", "beta", "https://beta.example.org", "bob"), r
    assert has_row(out, "3", "gamma99", "https://gamma.example.com", "carol"), r
    assert out.index("alpha") < out.index("beta") < out.index("gamma99")
    assert "search query" in out.lower(), r
    assert "pw-alpha-SECRET" not in out


def test_all_uppercase(populated):
    r = populated.session("ALL\nb\n")
    assert has_row(r.output, "2", "beta", "https://beta.example.org", "bob"), r


def test_all_then_search_continues(populated):
    r = populated.session("all\nbeta\nb\n")
    view = after_last(r.output, "search query")
    assert has_row(view, "2", "beta", "https://beta.example.org", "bob"), r
    assert "alpha" not in view


# ---------------------------------------------------------------- search


def test_search_empty_query(populated):
    r = populated.session("s\n\n")
    tail = after_last(r.output, "search query")
    low = tail.lower()
    assert "query" in low and ("empty" in low or "blank" in low), r
    assert r.output.count("saved in the vault") >= 2, r


def test_search_single_match_opens_item_with_notes(populated):
    r = populated.session("s\nalpha\nb\n")
    view = after_last(r.output, "search query")
    assert header_ok(view), r
    assert has_row(view, "1", "alpha", "https://alpha.example.com", "user2"), r
    assert "Notes:" in view, r
    assert "alpha note one\nalpha note two" in view, r
    assert "beta" not in view


def test_item_without_notes_has_no_notes_header(populated):
    r = populated.session("s\nbeta\nb\n")
    view = after_last(r.output, "search query")
    assert has_row(view, "2", "beta", "https://beta.example.org", "bob"), r
    assert "Notes:" not in view, r


def test_search_uppercase_s(populated):
    r = populated.session("S\nbeta\nb\n")
    assert has_row(after_last(r.output, "search query"), "2", "beta"), r


def test_search_matches_url_and_login(populated):
    r = populated.session("s\nexample.org\nb\n")
    assert has_row(after_last(r.output, "search query"), "2", "beta"), r
    r = populated.session("s\ncarol\nb\n")
    assert has_row(after_last(r.output, "search query"), "3", "gamma99"), r


def test_search_case_sensitive(populated):
    r = populated.session("s\nALPHA\n")
    tail = after_last(r.output, "search query").lower()
    assert "no results" in tail or "not found" in tail, r


def test_search_no_results(populated):
    r = populated.session("s\nzzznothing\n")
    tail = after_last(r.output, "search query").lower()
    assert "no results" in tail or "not found" in tail, r
    assert r.output.count("saved in the vault") >= 2, r


def test_numeric_query_exact_id_first(populated):
    # "2" is a substring of alpha's login "user2", but id 2 exists -> beta
    r = populated.session("s\n2\nb\n")
    view = after_last(r.output, "search query")
    assert has_row(view, "2", "beta", "https://beta.example.org", "bob"), r
    assert "alpha" not in view


def test_numeric_query_falls_back_to_keyword(populated):
    r = populated.session("s\n99\nb\n")
    view = after_last(r.output, "search query")
    assert has_row(view, "3", "gamma99", "https://gamma.example.com", "carol"), r


def test_multiple_matches_choose_by_id(populated):
    r = populated.session("s\nexample.com\n3\nb\n")
    out = after_last(r.output, "search query")
    assert header_ok(out), r
    assert has_row(out, "1", "alpha"), r
    assert has_row(out, "3", "gamma99"), r
    assert "beta" not in out
    assert out.index("alpha") < out.index("gamma99")
    # item view of 3 shows its notes after the choice
    assert "gamma note" in out, r
    assert "alpha note one" not in out


def test_multiple_matches_invalid_choice_returns_to_menu(populated):
    r = populated.session("s\nexample.com\n2\n")
    out = after_last(r.output, "search query")
    assert "Notes:" not in out, r
    assert r.output.count("saved in the vault") >= 2, r


def test_search_prompt_b_returns_to_menu(populated):
    r = populated.session("s\nb\n")
    tail = after_last(r.output, "search query")
    assert "saved in the vault" in tail, r
    low = tail.lower()
    assert "no results" not in low and "not found" not in low


def test_search_prompt_s_new_search(populated):
    r = populated.session("s\ns\nbeta\nb\n")
    assert r.output.lower().count("search query") >= 2, r
    assert has_row(after_last(r.output, "search query"), "2", "beta"), r


def test_search_prompt_a_dispatches_add(populated):
    r = populated.session("s\nA\ndelta\nhttps://d.example\ndave\npwd\n\n")
    assert "4 saved in the vault" in r.output, r


def test_search_prompt_q_exits(populated):
    r = populated.run(f"{MASTER}\ns\nQ\n")
    assert r.returncode == 0, r
    assert r.output.count("saved in the vault") == 1, r


def test_search_all_is_ordinary_term(ready_vault):
    ready_vault.session(
        add_input("smallbox", "https://small.example", "sam", "pw1")
        + add_input("other", "https://other.example", "olga", "pw2")
    )
    r = ready_vault.session("s\nall\nb\n")
    view = after_last(r.output, "search query")
    assert has_row(view, "1", "smallbox"), r
    assert "other" not in view


def test_item_view_s_starts_new_search(populated):
    r = populated.session("s\nalpha\ns\nbeta\nb\n")
    assert r.output.lower().count("search query") >= 2, r
    assert has_row(after_last(r.output, "search query"), "2", "beta"), r


# ---------------------------------------------------------------- notes


def test_notes_limited_to_15_lines(ready_vault):
    notes = [f"noteline{i:02d}" for i in range(1, 18)]
    ready_vault.session(add_input("longnotes", "https://ln.example", "lnuser", "pw", notes))
    r = ready_vault.session("s\nlongnotes\nb\n")
    view = after_last(r.output, "search query")
    assert "Notes:" in view, r
    expected = "\n".join(notes[:15])
    assert expected in view, r
    assert "noteline16" not in view
    assert "noteline17" not in view
