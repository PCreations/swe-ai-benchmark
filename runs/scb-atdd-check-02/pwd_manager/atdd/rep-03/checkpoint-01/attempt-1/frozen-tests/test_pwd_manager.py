import re

from conftest import MASTER, SAMPLE, add_cmd


def header_line(output):
    for line in output.splitlines():
        if re.search(r"Item.*Category.*Name.*URL.*Login", line):
            return line
    return None


def row_lines(output, name):
    return [l for l in output.splitlines() if name in l]


# ---------------------------------------------------------------- setup


def test_setup_banner_welcome_and_salt_reminder(runner):
    r = runner.setup()
    out = r.all_output
    assert "Vault Password Manager" in out
    assert "welcome" in out.lower()
    assert "write" in out.lower()
    assert runner.vault_dir.is_dir()
    files = [p for p in runner.vault_dir.rglob("*") if p.is_file()]
    assert len(files) >= 2, files  # config + payload


def test_setup_prints_salt_from_config(runner):
    r = runner.setup()
    out = r.stdout
    files = [p for p in runner.vault_dir.rglob("*") if p.is_file()]
    # Some token of length >= 8 printed during setup must appear in a vault file.
    tokens = set(re.findall(r"[A-Za-z0-9+/=_\-]{8,}", out))
    tokens.discard(MASTER)
    contents = [p.read_bytes().decode("latin-1") for p in files]
    assert any(t in c for t in tokens for c in contents), out


def test_setup_rejects_short_key_and_restarts(runner):
    r = runner.run(f"short\nshort\n{MASTER}\n{MASTER}\n{MASTER}\nq\n")
    assert r.returncode == 0, r.all_output
    # Restart shows the welcome again
    assert r.all_output.lower().count("welcome") >= 2
    # The valid key works afterwards
    r2 = runner.session("q\n")
    assert "saved in the vault" in r2.all_output


def test_setup_rejects_mismatch_and_restarts(runner):
    r = runner.run(f"{MASTER}\nother-key-999\n{MASTER}\n{MASTER}\n{MASTER}\nq\n")
    assert r.returncode == 0, r.all_output
    assert r.all_output.lower().count("welcome") >= 2
    r2 = runner.session("q\n")
    assert "saved in the vault" in r2.all_output
    bad = runner.run("other-key-999\nother-key-999\nother-key-999\n")
    assert "saved in the vault" not in bad.all_output


def test_setup_does_not_open_vault_without_unlock(runner):
    # Only key + confirmation: the program must not reach the main menu.
    r = runner.run(f"{MASTER}\n{MASTER}\n")
    assert "Vault Password Manager" in r.all_output
    assert runner.vault_dir.is_dir()
    assert "saved in the vault" not in r.all_output


# ---------------------------------------------------------------- unlock


def test_unlock_shows_banner_and_menu(ready):
    r = ready.session("q\n")
    assert r.returncode == 0, r.all_output
    out = r.all_output
    assert "Vault Password Manager" in out
    assert "0 saved in the vault" in out


def test_unlock_retry_after_wrong_key(ready):
    r = ready.run(f"wrongkey1\n{MASTER}\nq\n")
    assert r.returncode == 0, r.all_output
    assert "0 saved in the vault" in r.all_output


def test_unlock_third_attempt_succeeds(ready):
    r = ready.run(f"wrongkey1\nwrongkey2\n{MASTER}\nq\n")
    assert "0 saved in the vault" in r.all_output


def test_lockout_after_three_failures(ready):
    r = ready.run(f"wrongkey1\nwrongkey2\nwrongkey3\n{MASTER}\nq\n")
    out = r.all_output
    assert "saved in the vault" not in out
    assert "lock" in out.lower()
    assert "master" in out.lower()


def test_config_salt_is_stable_across_runs(ready):
    files_before = {p: p.read_bytes() for p in ready.vault_dir.rglob("*") if p.is_file()}
    ready.add_secrets([SAMPLE[0]])
    ready.session("q\n")
    files_after = {p: p.read_bytes() for p in ready.vault_dir.rglob("*") if p.is_file()}
    # At least one file (the config) is unchanged across runs
    unchanged = [p for p in files_before if files_after.get(p) == files_before[p]]
    assert unchanged, "config file should persist unchanged"


def test_missing_config_errors_nonzero(populated):
    files = [p for p in populated.vault_dir.rglob("*") if p.is_file()]
    found_error = False
    for f in files:
        data = f.read_bytes()
        f.unlink()
        try:
            r = populated.run(f"{MASTER}\n{MASTER}\n{MASTER}\nq\n")
            if r.returncode != 0 and "saved in the vault" not in r.all_output:
                assert r.all_output.strip(), "error message expected"
                found_error = True
        finally:
            f.write_bytes(data)
    assert found_error


# ---------------------------------------------------------------- menu


def test_menu_case_insensitive_quit(ready):
    r = ready.session("Q\n")
    assert r.returncode == 0
    assert "0 saved in the vault" in r.all_output


def test_menu_advertises_actions(ready):
    out = ready.session("q\n").all_output.lower()
    for word in ("search", "all", "add", "quit"):
        assert word in out


def test_add_secret_and_count(ready):
    r = ready.add_secrets([SAMPLE[0]])
    assert r.returncode == 0, r.all_output
    assert "1 saved in the vault" in r.all_output
    r2 = ready.session("q\n")
    assert "1 saved in the vault" in r2.all_output


def test_count_multiple(populated):
    assert "3 saved in the vault" in populated.session("q\n").all_output


def test_secrets_not_in_plaintext(populated):
    blobs = b"".join(p.read_bytes() for p in populated.vault_dir.rglob("*") if p.is_file())
    for s in SAMPLE:
        assert s["password"].encode() not in blobs
        for n in s["notes"]:
            assert n.encode() not in blobs


def test_list_all_empty(ready):
    r = ready.session("all\nb\nq\n")
    assert "Empty!" in r.all_output
    assert "search query" in r.all_output.lower()


def test_list_all_table_sorted(populated):
    r = populated.session("ALL\nb\nq\n")
    out = r.stdout
    hdr = header_line(out)
    assert hdr is not None, out
    pos = [out.find(s["name"]) for s in SAMPLE]
    assert all(p > out.find(hdr) for p in pos)
    assert pos == sorted(pos)
    for i, s in enumerate(SAMPLE, start=1):
        rows = row_lines(out, s["name"])
        assert rows and re.search(rf"\b{i}\b", rows[0])
        assert s["url"] in rows[0] and s["login"] in rows[0]
    assert "search query" in out.lower()
    assert "SecretPw" not in out


def test_ids_persist_across_sessions(populated):
    populated.add_secrets([dict(name="deltaforum", url="forum.example", login="dee",
                                password="SecretPw-DELTA", notes=[])])
    r = populated.session("s\n4\nb\nq\n")
    rows = row_lines(r.stdout, "deltaforum")
    assert rows and re.search(r"\b4\b", rows[-1])


# ---------------------------------------------------------------- search


def test_search_empty_query(populated):
    r = populated.session("s\n\nq\n")
    out = r.all_output.lower()
    assert "search query" in out
    assert "query" in out and ("empty" in out or "blank" in out)
    assert r.returncode == 0


def test_search_single_result_opens_item_view(populated):
    r = populated.session("s\nbetabank\nb\nq\n")
    out = r.stdout
    assert header_line(out) is not None
    assert "Notes:" in out
    assert "pin-hint-BETA" in out
    assert out.index("Notes:") < out.index("pin-hint-BETA")
    assert r.returncode == 0


def test_item_view_without_notes_has_no_notes_header(populated):
    r = populated.session("s\ngammashop\nb\nq\n")
    assert "gammashop" in r.stdout
    assert "Notes:" not in r.stdout


def test_search_matches_url_and_login(populated):
    r = populated.session("s\nbank.example.org\nb\nq\n")
    assert "pin-hint-BETA" in r.stdout
    r = populated.session("s\nbob\nb\nq\n")
    assert "pin-hint-BETA" in r.stdout


def test_search_case_sensitive(populated):
    r = populated.session("s\nBETABANK\nq\n")
    out = r.all_output.lower()
    assert "no results" in out or "not found" in out
    assert "pin-hint-BETA" not in r.all_output


def test_search_no_results(populated):
    r = populated.session("s\nzzznomatch\nq\n")
    out = r.all_output.lower()
    assert "no results" in out or "not found" in out
    assert r.returncode == 0


def test_search_multiple_results_then_choose(populated):
    # "alice" matches alphamail (login alice) and gammashop (login alice.g)
    r = populated.session("s\nalice\n1\nb\nq\n")
    out = r.stdout
    assert "alphamail" in out and "gammashop" in out
    assert out.find("alphamail") < out.find("gammashop")
    assert "recovery-code-ALPHA" in out
    assert "second-note-ALPHA" in out
    assert "betabank" not in out


def test_search_multiple_results_invalid_choice_returns_menu(populated):
    r = populated.session("s\nalice\n2\nq\n")
    out = r.stdout
    assert "alphamail" in out and "gammashop" in out
    assert "recovery-code-ALPHA" not in out
    assert r.returncode == 0
    # back at the menu after invalid choice
    last = out.rfind("gammashop")
    assert "saved in the vault" in out[last:]


def test_search_numeric_id_lookup(populated):
    r = populated.session("s\n2\nb\nq\n")
    assert "pin-hint-BETA" in r.stdout
    assert "alphamail" not in r.stdout


def test_search_numeric_falls_back_to_keyword(ready):
    ready.add_secrets([
        dict(name="first", url="u1", login="l1", password="pw111111", notes=["n-first"]),
        dict(name="site77", url="u2", login="l2", password="pw222222", notes=["n-site77"]),
    ])
    r = ready.session("s\n77\nb\nq\n")
    assert "n-site77" in r.stdout


def test_search_prompt_back_shortcut(populated):
    r = populated.session("s\nB\nq\n")
    out = r.all_output.lower()
    assert "no results" not in out and "not found" not in out
    assert out.count("saved in the vault") >= 2
    assert r.returncode == 0


def test_search_prompt_quit_shortcut(populated):
    r = populated.session("s\nq\n")
    assert r.returncode == 0
    assert r.all_output.count("saved in the vault") == 1


def test_search_prompt_new_search_shortcut(populated):
    r = populated.session("s\ns\nbetabank\nb\nq\n")
    assert "pin-hint-BETA" in r.stdout
    assert r.stdout.lower().count("search query") >= 2


def test_search_prompt_add_shortcut(populated):
    r = populated.session("s\nA\n" + add_cmd("epsilon", "e.example", "eve", "pw-eps-123", ["n-eps"]) + "q\n")
    assert "4 saved in the vault" in r.all_output


def test_search_prompt_all_is_search_term(populated):
    r = populated.session("s\nall\nq\n")
    out = r.all_output.lower()
    assert "no results" in out or "not found" in out


def test_all_continues_into_search(populated):
    r = populated.session("all\nbetabank\nb\nq\n")
    assert "pin-hint-BETA" in r.stdout


def test_item_view_new_search(populated):
    r = populated.session("s\nbetabank\ns\ngammashop\nb\nq\n")
    out = r.stdout
    assert "pin-hint-BETA" in out
    assert out.rfind("gammashop") > out.find("pin-hint-BETA")


# ---------------------------------------------------------------- notes


def test_notes_capped_at_15_lines(ready):
    notes = [f"noteline{i:02d}" for i in range(1, 18)]
    ready.add_secrets([dict(name="manynotes", url="m.example", login="m",
                            password="pw-many-123", notes=notes)])
    r = ready.session("s\nmanynotes\nb\nq\n")
    out = r.stdout
    for i in range(1, 16):
        assert f"noteline{i:02d}" in out
    assert "noteline16" not in out
    assert "noteline17" not in out
    # stored joined with newlines: lines appear on consecutive lines
    lines = out.splitlines()
    idx = [i for i, l in enumerate(lines) if "noteline01" in l][0]
    assert "noteline02" in lines[idx + 1]
