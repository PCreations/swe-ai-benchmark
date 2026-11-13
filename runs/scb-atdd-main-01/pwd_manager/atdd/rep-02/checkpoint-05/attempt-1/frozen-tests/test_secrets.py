import re

from conftest import out_of, saved_count

HEADER = re.compile(r"Item.*Category.*Name.*URL.*Login")


def row_re(item_id, name):
    return re.compile(rf"^[\s|+:]*{item_id}[\s|:]+.*{re.escape(name)}", re.M)


def populate(vault):
    cmds = (
        vault.add_input("alpha1", "https://alpha.example", "ann", "PwAlpha1!", ["note-a1"])
        + vault.add_input("alpha2", "https://two.example", "bob", "PwAlpha2!", ["note-a2"])
        + vault.add_input("gamma", "https://g9.example", "carl", "PwGamma!", ["note-g"])
        + "q\n"
    )
    res = vault.session(cmds)
    assert 3 in saved_count(out_of(res))
    return res


def test_add_secret_confirms_and_counts(vault):
    res = vault.add("mysite", "https://my.example", "me@x", "Secret123", ["line one"])
    out = out_of(res)
    assert 1 in saved_count(out)
    res2 = vault.session("q\n")
    assert saved_count(out_of(res2))[-1] == 1


def test_menu_case_insensitive(vault):
    cmds = vault.add_input("upper", "u.example", "u", "pw", []).replace("a\n", "A\n", 1)
    res = vault.session(cmds + "Q\n")
    assert res.returncode == 0
    assert 1 in saved_count(out_of(res))


def test_passwords_and_notes_encrypted_at_rest(vault):
    vault.add("enc", "https://enc.example", "encuser", "VerySecretPassword987",
              ["TopSecretNoteLine42"])
    for p in vault.vault_files():
        data = p.read_bytes()
        assert b"VerySecretPassword987" not in data
        assert b"TopSecretNoteLine42" not in data


def test_show_all_empty(vault):
    res = vault.session("all\nb\nq\n")
    out = out_of(res)
    assert "Empty!" in out
    assert "search query" in out.lower()


def test_show_all_lists_table_sorted_by_id(vault):
    populate(vault)
    res = vault.session("all\nb\nq\n")
    out = out_of(res)
    assert HEADER.search(out)
    positions = []
    for i, name in [(1, "alpha1"), (2, "alpha2"), (3, "gamma")]:
        m = row_re(i, name).search(out)
        assert m, f"row {i} {name} missing:\n{out}"
        positions.append(m.start())
    assert positions == sorted(positions)
    assert "search query" in out.lower()


def test_search_single_match_opens_item_view_with_notes(vault):
    populate(vault)
    res = vault.session("s\ngamma\nb\nq\n")
    out = out_of(res)
    assert HEADER.search(out)
    assert row_re(3, "gamma").search(out)
    assert "Notes:" in out
    assert "note-g" in out
    assert res.returncode == 0


def test_search_empty_query(vault):
    populate(vault)
    res = vault.session("s\n\nq\n")
    low = out_of(res).lower()
    assert "search query" in low
    assert "query" in low and ("empty" in low or "blank" in low)
    assert res.returncode == 0


def test_search_no_results(vault):
    populate(vault)
    res = vault.session("s\nzzznomatch\nq\n")
    low = out_of(res).lower()
    assert "no results" in low or "not found" in low
    assert res.returncode == 0


def test_search_is_case_sensitive(vault):
    populate(vault)
    res = vault.session("s\nALPHA\nq\n")
    low = out_of(res).lower()
    assert "no results" in low or "not found" in low
    assert "note-a1" not in out_of(res)


def test_search_matches_url_and_login(vault):
    populate(vault)
    res = vault.session("s\ntwo.example\nb\ns\ncarl\nb\nq\n")
    out = out_of(res)
    assert "note-a2" in out
    assert "note-g" in out


def test_multiple_matches_then_choose_id(vault):
    populate(vault)
    res = vault.session("s\nalpha\n2\nb\nq\n")
    out = out_of(res)
    assert HEADER.search(out)
    m1 = row_re(1, "alpha1").search(out)
    m2 = row_re(2, "alpha2").search(out)
    assert m1 and m2 and m1.start() < m2.start()
    assert "note-a2" in out
    assert "note-a1" not in out


def test_multiple_matches_invalid_choice_returns_to_menu(vault):
    populate(vault)
    res = vault.session("s\nalpha\n3\nq\n")
    out = out_of(res)
    assert "note-g" not in out
    assert "note-a1" not in out and "note-a2" not in out
    assert res.returncode == 0
    assert len(saved_count(out)) >= 2


def test_numeric_query_exact_id(vault):
    populate(vault)
    res = vault.session("s\n2\nb\nq\n")
    out = out_of(res)
    assert "note-a2" in out
    assert "note-a1" not in out and "note-g" not in out


def test_numeric_query_falls_back_to_keyword(vault):
    populate(vault)
    # No ID 9; "g9.example" contains 9.
    res = vault.session("s\n9\nb\nq\n")
    out = out_of(res)
    assert "note-g" in out


def test_search_prompt_back_shortcut(vault):
    populate(vault)
    res = vault.session("s\nB\nq\n")
    out = out_of(res)
    low = out.lower()
    assert "no results" not in low and "not found" not in low
    assert len(saved_count(out)) >= 2
    assert res.returncode == 0


def test_search_prompt_quit_shortcut(vault):
    populate(vault)
    res = vault.session("s\nQ\n")
    assert res.returncode == 0


def test_search_prompt_add_shortcut(vault):
    populate(vault)
    res = vault.session("s\na\nnewone\nhttp://n\nnu\nnpw\n\nq\n")
    assert 4 in saved_count(out_of(res))


def test_search_prompt_all_is_search_term(vault):
    populate(vault)
    res = vault.session("s\nall\nq\n")
    low = out_of(res).lower()
    assert "no results" in low or "not found" in low


def test_search_prompt_s_starts_new_search(vault):
    populate(vault)
    res = vault.session("s\ns\ngamma\nb\nq\n")
    assert "note-g" in out_of(res)


def test_item_view_s_starts_new_search(vault):
    populate(vault)
    res = vault.session("s\ngamma\ns\n2\nb\nq\n")
    out = out_of(res)
    assert "note-g" in out and "note-a2" in out


def test_notes_limited_to_15_lines(vault):
    notes = [f"nl{i:02d}x" for i in range(1, 21)]
    vault.add("notey", "n.example", "nuser", "pw", notes)
    res = vault.session("s\nnotey\nb\nq\n")
    out = out_of(res)
    assert "Notes:" in out
    for i in range(1, 16):
        assert f"nl{i:02d}x" in out
    for i in range(16, 21):
        assert f"nl{i:02d}x" not in out


def test_ids_persist_and_increment(vault):
    populate(vault)
    vault.add("delta", "d.example", "dan", "pw")
    res = vault.session("s\n4\nb\nq\n")
    out = out_of(res)
    assert row_re(4, "delta").search(out)
