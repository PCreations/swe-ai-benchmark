import base64
import binascii
import re

from conftest import MASTER, add_lines, run_program, snapshot, vault_dir, vault_files

HEADER_RE = re.compile(r"Item.*Category.*Name.*URL.*Login")


def menu_count(out):
    return len(re.findall(r"\d+ saved in the vault", out))


def has_no_results(out):
    low = out.lower()
    return "no results" in low or "not found" in low


def populated(home, secrets):
    lines = [MASTER]
    for s in secrets:
        lines += add_lines(*s)
    lines.append("q")
    r = run_program(home, lines)
    assert r.returncode == 0, r
    return r


# ---------------------------------------------------------------- setup


def test_first_run_setup_shows_banner_and_welcome_and_creates_vault(home):
    r = run_program(home, [MASTER, MASTER, MASTER, "q"])
    assert "Vault Password Manager" in r.out
    assert "welcome" in r.out.lower()
    assert vault_dir(home).is_dir()
    assert len(vault_files(home)) >= 2, "expected config and vault payload"
    assert "salt" in r.out.lower()


def test_setup_prints_salt_value_from_config(home):
    r = run_program(home, [MASTER, MASTER, MASTER, "q"])
    # some token of the printed output must appear in a persisted vault file
    raw = b"".join(snapshot(home).values())
    tokens = set(re.findall(r"[A-Za-z0-9+/=_\-]{12,}", r.out))

    def candidates(t):
        yield t.encode()
        for dec in (binascii.unhexlify, base64.b64decode, base64.urlsafe_b64decode):
            try:
                yield dec(t)
            except Exception:
                pass

    assert any(c and len(c) >= 8 and c in raw for t in tokens for c in candidates(t)), r


def test_setup_does_not_leave_vault_open_then_unlock_reaches_menu(home):
    r = run_program(home, [MASTER, MASTER, MASTER, "q"])
    assert r.returncode == 0, r
    assert "0 saved in the vault" in r.out


def test_short_master_key_rejected_and_setup_restarts(home):
    r = run_program(home, ["short", "short", MASTER, MASTER, MASTER, "q"])
    assert r.returncode == 0, r
    assert "0 saved in the vault" in r.out
    # the short key must not have been accepted
    r2 = run_program(home, ["short", "short", "short"])
    assert "saved in the vault" not in r2.out
    r3 = run_program(home, [MASTER, "q"])
    assert "0 saved in the vault" in r3.out


def test_seven_char_key_rejected_eight_char_accepted(home):
    r = run_program(home, ["1234567", "1234567", "12345678", "12345678", "12345678", "q"])
    assert r.returncode == 0, r
    assert "0 saved in the vault" in r.out


def test_mismatched_confirmation_rejected_and_setup_restarts(home):
    r = run_program(home, [MASTER, MASTER + "x", "another-good-key", "another-good-key",
                           "another-good-key", "q"])
    assert r.returncode == 0, r
    assert "0 saved in the vault" in r.out
    r2 = run_program(home, [MASTER, MASTER, MASTER])
    assert "saved in the vault" not in r2.out


def test_salt_reused_config_not_regenerated(initialized_home):
    before = snapshot(initialized_home)
    r = run_program(initialized_home, [MASTER, "q"])
    assert "welcome" not in r.out.lower()
    after = snapshot(initialized_home)
    # at least one file (the config) stays byte-identical across runs
    assert any(after.get(k) == v for k, v in before.items())


# ---------------------------------------------------------------- unlock


def test_unlock_shows_banner_and_menu(initialized_home):
    r = run_program(initialized_home, [MASTER, "q"])
    assert r.returncode == 0, r
    assert "Vault Password Manager" in r.out
    assert "0 saved in the vault" in r.out


def test_wrong_key_then_right_key_unlocks(initialized_home):
    r = run_program(initialized_home, ["wrong-key-1", "wrong-key-2", MASTER, "q"])
    assert r.returncode == 0, r
    assert "0 saved in the vault" in r.out


def test_three_failed_attempts_lock_out(initialized_home):
    r = run_program(initialized_home, ["bad-key-01", "bad-key-02", "bad-key-03", MASTER, "q"])
    low = r.out.lower()
    assert "lock" in low and "master" in low
    assert "saved in the vault" not in r.out


def test_payload_without_config_exits_nonzero(initialized_home, copy_home):
    # Remove each persisted file in turn; removing the config (but keeping
    # the payload) must yield a non-zero exit with no menu and no setup.
    found = False
    for f in vault_files(initialized_home):
        h = copy_home(initialized_home)
        (h / f.relative_to(initialized_home)).unlink()
        r = run_program(h, [MASTER, "q"])
        if "welcome" in r.out.lower():
            continue  # that was the payload -> setup runs
        if r.returncode != 0 and "saved in the vault" not in r.out and r.out.strip():
            found = True
    assert found


# ---------------------------------------------------------------- menu


def test_menu_is_case_insensitive_quit(initialized_home):
    r = run_program(initialized_home, [MASTER, "Q"])
    assert r.returncode == 0, r


def test_add_secret_increments_count(initialized_home):
    r = run_program(initialized_home, [MASTER] + add_lines("GitHub", "github.com", "alice", "pw-123")
                    + ["q"])
    assert r.returncode == 0, r
    assert "0 saved in the vault" in r.out
    assert "1 saved in the vault" in r.out
    r2 = run_program(initialized_home, [MASTER, "q"])
    assert "1 saved in the vault" in r2.out


def test_add_is_case_insensitive(initialized_home):
    lines = [MASTER] + add_lines("GitHub", "github.com", "alice", "pw-123")
    lines[1] = "A"
    r = run_program(initialized_home, lines + ["q"])
    assert "1 saved in the vault" in r.out, r


def test_password_and_notes_not_stored_in_plaintext(initialized_home):
    pw = "SuperSecretPw987"
    note = "MyPrivateNoteXYZ"
    populated(initialized_home, [("GitHub", "github.com", "alice", pw, [note])])
    for f in vault_files(initialized_home):
        data = f.read_bytes()
        assert pw.encode() not in data
        assert note.encode() not in data


def test_list_all_empty(initialized_home):
    r = run_program(initialized_home, [MASTER, "all", "b", "q"])
    assert r.returncode == 0, r
    assert "Empty!" in r.out
    assert "search query" in r.out.lower()


def test_list_all_table_sorted_then_search_prompt(initialized_home):
    populated(initialized_home, [
        ("Zeta", "zeta.example", "zuser", "pw1"),
        ("Alpha", "alpha.example", "auser", "pw2"),
        ("Mid", "mid.example", "muser", "pw3"),
    ])
    r = run_program(initialized_home, [MASTER, "ALL", "b", "q"])
    assert r.returncode == 0, r
    lines = r.out.splitlines()
    header_idx = [i for i, l in enumerate(lines) if HEADER_RE.search(l)]
    assert header_idx, r
    after = "\n".join(lines[header_idx[0]:])
    zi, ai, mi = after.find("Zeta"), after.find("Alpha"), after.find("Mid")
    assert 0 <= zi < ai < mi, r
    for s in ("zeta.example", "zuser", "alpha.example", "auser"):
        assert s in after
    assert "pw1" not in after
    assert "search query" in after.lower()
    # 'b' returned to the menu
    assert menu_count(r.out) >= 2


def test_ids_auto_increment_and_persist(initialized_home):
    populated(initialized_home, [("First", "f.example", "fu", "p")])
    populated(initialized_home, [("Second", "s.example", "su", "p")])
    r = run_program(initialized_home, [MASTER, "all", "b", "q"])
    row1 = [l for l in r.out.splitlines() if "First" in l]
    row2 = [l for l in r.out.splitlines() if "Second" in l]
    assert row1 and re.search(r"\b1\b", row1[0]), r
    assert row2 and re.search(r"\b2\b", row2[0]), r


# ---------------------------------------------------------------- search


def test_search_empty_query(initialized_home):
    populated(initialized_home, [("GitHub", "github.com", "alice", "p")])
    r = run_program(initialized_home, [MASTER, "s", "", "q"])
    assert r.returncode == 0, r
    assert "search query" in r.out.lower()
    low = r.out.lower()
    tail = low[low.find("search query"):]
    assert "query" in tail and ("empty" in tail or "blank" in tail)
    assert menu_count(r.out) >= 2


def test_search_single_match_opens_item_view_with_notes(initialized_home):
    populated(initialized_home, [
        ("GitHub", "github.com", "alice", "p", ["line one", "line two"]),
        ("Mail", "mail.example", "bob", "p"),
    ])
    r = run_program(initialized_home, [MASTER, "S", "Git", "b", "q"])
    assert r.returncode == 0, r
    assert "Notes:" in r.out
    assert "line one\nline two" in r.out
    hdr = [l for l in r.out.splitlines() if HEADER_RE.search(l)]
    assert hdr, r
    low = r.out.lower()
    assert "mail.example" not in r.out[low.rfind("search query"):]
    assert menu_count(r.out) >= 2


def test_search_matches_url_and_login(initialized_home):
    populated(initialized_home, [
        ("One", "uniqueurl.example", "x1", "p", ["note-one"]),
        ("Two", "two.example", "uniquelogin", "p", ["note-two"]),
    ])
    r = run_program(initialized_home, [MASTER, "s", "uniqueurl", "b", "s", "uniquelogin", "b", "q"])
    assert r.returncode == 0, r
    assert "note-one" in r.out and "note-two" in r.out


def test_search_is_case_sensitive(initialized_home):
    populated(initialized_home, [("GitHub", "github.com", "alice", "p")])
    r = run_program(initialized_home, [MASTER, "s", "GITHUB", "q"])
    assert r.returncode == 0, r
    assert has_no_results(r.out)


def test_search_no_results(initialized_home):
    populated(initialized_home, [("GitHub", "github.com", "alice", "p")])
    r = run_program(initialized_home, [MASTER, "s", "nothing-here", "q"])
    assert r.returncode == 0, r
    assert has_no_results(r.out)
    assert menu_count(r.out) >= 2


def test_search_multiple_matches_table_then_choose_id(initialized_home):
    populated(initialized_home, [
        ("Bank A", "bank-a.example", "u1", "p", ["note-for-a"]),
        ("Other", "other.example", "u2", "p", ["note-for-other"]),
        ("Bank B", "bank-b.example", "u3", "p", ["note-for-b"]),
    ])
    r = run_program(initialized_home, [MASTER, "s", "Bank", "3", "b", "q"])
    assert r.returncode == 0, r
    out = r.out
    assert HEADER_RE.search(out)
    after = out[out.lower().rfind("search query"):]
    assert after.find("Bank A") < after.find("Bank B")
    assert "other.example" not in after
    assert "note-for-b" in out
    assert "note-for-a" not in out


def test_search_multiple_matches_invalid_choice_returns_to_menu(initialized_home):
    populated(initialized_home, [
        ("Bank A", "bank-a.example", "u1", "p", ["note-for-a"]),
        ("Other", "other.example", "u2", "p"),
        ("Bank B", "bank-b.example", "u3", "p", ["note-for-b"]),
    ])
    r = run_program(initialized_home, [MASTER, "s", "Bank", "2", "q"])
    assert r.returncode == 0, r
    assert "note-for-a" not in r.out and "note-for-b" not in r.out
    assert menu_count(r.out) >= 2


def test_numeric_query_exact_id_lookup(initialized_home):
    populated(initialized_home, [
        ("Site2", "two.example", "u", "p", ["note-id1"]),
        ("Site", "site.example", "u", "p", ["note-id2"]),
    ])
    # "2" matches ID 2 exactly even though "Site2" (ID 1) contains "2"
    r = run_program(initialized_home, [MASTER, "s", "2", "b", "q"])
    assert r.returncode == 0, r
    assert "note-id2" in r.out
    assert "note-id1" not in r.out


def test_numeric_query_falls_back_to_keyword(initialized_home):
    populated(initialized_home, [
        ("Port 8080", "local.example", "u", "p", ["note-port"]),
        ("Other", "other.example", "u", "p", ["note-other"]),
    ])
    r = run_program(initialized_home, [MASTER, "s", "8080", "b", "q"])
    assert r.returncode == 0, r
    assert "note-port" in r.out
    assert "note-other" not in r.out


def test_notes_limited_to_15_lines(initialized_home):
    notes = ["noteline%02d" % i for i in range(1, 18)]
    populated(initialized_home, [("Many", "many.example", "u", "p", notes)])
    r = run_program(initialized_home, [MASTER, "s", "Many", "b", "q"])
    assert r.returncode == 0, r
    assert "\n".join(notes[:15]) in r.out
    assert "noteline16" not in r.out
    assert "noteline17" not in r.out


def test_no_notes_header_when_notes_empty(initialized_home):
    populated(initialized_home, [("Plain", "plain.example", "u", "p")])
    r = run_program(initialized_home, [MASTER, "s", "Plain", "b", "q"])
    assert r.returncode == 0, r
    assert "plain.example" in r.out
    assert "Notes:" not in r.out


# ---------------------------------------------------------------- search prompt shortcuts


def test_search_prompt_b_returns_to_menu(initialized_home):
    r = run_program(initialized_home, [MASTER, "s", "B", "q"])
    assert r.returncode == 0, r
    assert menu_count(r.out) >= 2
    assert not has_no_results(r.out)


def test_search_prompt_q_quits(initialized_home):
    r = run_program(initialized_home, [MASTER, "s", "Q"])
    assert r.returncode == 0, r
    assert menu_count(r.out) == 1


def test_search_prompt_a_dispatches_add(initialized_home):
    r = run_program(initialized_home, [MASTER, "s", "a", "Added", "add.example", "u", "p", "", "q"])
    assert r.returncode == 0, r
    assert "1 saved in the vault" in r.out


def test_search_prompt_s_starts_new_search(initialized_home):
    populated(initialized_home, [("Target", "t.example", "u", "p", ["note-target"])])
    r = run_program(initialized_home, [MASTER, "s", "S", "Target", "b", "q"])
    assert r.returncode == 0, r
    assert r.out.lower().count("search query") >= 2
    assert "note-target" in r.out


def test_all_is_plain_search_term_at_search_prompt(initialized_home):
    populated(initialized_home, [
        ("Ball", "ball.example", "u", "p", ["note-ball"]),
        ("Cup", "cup.example", "u", "p", ["note-cup"]),
    ])
    r = run_program(initialized_home, [MASTER, "s", "all", "b", "q"])
    assert r.returncode == 0, r
    assert "note-ball" in r.out
    assert "note-cup" not in r.out


# ---------------------------------------------------------------- item view


def test_item_view_s_starts_new_search(initialized_home):
    populated(initialized_home, [
        ("Alpha", "a.example", "u", "p", ["note-alpha"]),
        ("Beta", "b.example", "u", "p", ["note-beta"]),
    ])
    r = run_program(initialized_home, [MASTER, "s", "Alpha", "s", "Beta", "b", "q"])
    assert r.returncode == 0, r
    assert "note-alpha" in r.out and "note-beta" in r.out
    assert menu_count(r.out) == 2
