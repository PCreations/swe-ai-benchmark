import re

from conftest import add_cmds

NOTFOUND = re.compile(r"no results|not found", re.I)


def three(app):
    cmds = (
        add_cmds("GitHub", "https://github.com", "alice", "pw1", ["note-gh"])
        + add_cmds("GitLab", "https://gitlab.com", "bob", "pw2", ["note-gl"])
        + add_cmds("Mail", "mail.host99.org", "carol", "pw3", ["note-mail"])
        + ["q"]
    )
    r = app.session(cmds)
    assert "3 saved in the vault" in r.out, r.out
    return r


def test_add_secret_increments_count(ready_app):
    r = ready_app.session(add_cmds("Site", "site.example", "user", "secret", ["n1"]) + ["q"])
    assert "0 saved in the vault" in r.out
    assert "1 saved in the vault" in r.out
    assert r.returncode == 0


def test_menu_case_insensitive(ready_app):
    r = ready_app.session(["A", "Site", "site.example", "user", "secret", "", "Q"])
    assert "1 saved in the vault" in r.out
    assert r.returncode == 0


def test_menu_quit_exits(ready_app):
    r = ready_app.session(["q", "a", "x"])
    assert r.returncode == 0
    assert "1 saved in the vault" not in r.out


def test_show_all_empty(ready_app):
    r = ready_app.session(["all", "b", "q"])
    assert "Empty!" in r.out
    assert "search query" in r.out


def test_show_all_table_columns_and_order(ready_app):
    three(ready_app)
    r = ready_app.session(["all", "b", "q"])
    m = re.search(r"Item.*Category.*Name.*URL.*Login", r.out)
    assert m, r.out
    tail = r.out[m.end():]
    i1, i2, i3 = tail.find("GitHub"), tail.find("GitLab"), tail.find("Mail")
    assert -1 < i1 < i2 < i3, r.out
    assert "search query" in r.out[m.end():]
    assert "Empty!" not in r.out


def test_ids_start_at_one(ready_app):
    three(ready_app)
    r = ready_app.session(["all", "b", "q"])
    lines = r.out.splitlines()
    for ident, name in (("1", "GitHub"), ("2", "GitLab"), ("3", "Mail")):
        row = [l for l in lines if name in l]
        assert row, r.out
        assert re.search(r"(^|[^0-9])" + ident + r"([^0-9]|$)", row[0]), row[0]


def test_empty_query_message(ready_app):
    r = ready_app.session(["s", "", "q"])
    assert "search query" in r.out
    low = r.out.lower()
    assert "query" in low and ("empty" in low or "blank" in low)
    assert r.returncode == 0


def test_single_match_opens_item_view_with_notes(ready_app):
    three(ready_app)
    r = ready_app.session(["s", "alice", "b", "q"])
    assert "Notes:" in r.out
    assert "note-gh" in r.out
    assert "note-gl" not in r.out
    assert re.search(r"Item.*Category.*Name.*URL.*Login", r.out)


def test_numeric_query_exact_id(ready_app):
    three(ready_app)
    r = ready_app.session(["s", "2", "b", "q"])
    assert "note-gl" in r.out
    assert "note-gh" not in r.out and "note-mail" not in r.out


def test_numeric_query_falls_back_to_keyword(ready_app):
    three(ready_app)
    r = ready_app.session(["s", "99", "b", "q"])
    assert "note-mail" in r.out


def test_search_case_sensitive_no_results(ready_app):
    three(ready_app)
    r = ready_app.session(["s", "GITHUB", "q"])
    assert NOTFOUND.search(r.out), r.out
    assert "note-gh" not in r.out


def test_zero_matches_returns_to_menu(ready_app):
    three(ready_app)
    r = ready_app.session(["s", "zzznomatch", "a", "New", "n.example", "nu", "np", "", "q"])
    assert NOTFOUND.search(r.out)
    assert "4 saved in the vault" in r.out


def test_multiple_matches_choose_by_id(ready_app):
    three(ready_app)
    r = ready_app.session(["s", "Git", "2", "b", "q"])
    assert re.search(r"Item.*Category.*Name.*URL.*Login", r.out)
    assert "note-gl" in r.out
    assert "note-gh" not in r.out


def test_multiple_matches_invalid_choice_returns_to_menu(ready_app):
    three(ready_app)
    r = ready_app.session(["s", "Git", "3", "q"])
    assert "GitHub" in r.out and "GitLab" in r.out
    assert "note-" not in r.out
    assert r.returncode == 0


def test_search_url_and_login_fields(ready_app):
    three(ready_app)
    r = ready_app.session(["s", "gitlab.com", "b", "s", "carol", "b", "q"])
    assert "note-gl" in r.out
    assert "note-mail" in r.out


def test_search_prompt_q_exits(ready_app):
    three(ready_app)
    r = ready_app.session(["s", "Q"])
    assert r.returncode == 0
    assert not NOTFOUND.search(r.out)


def test_search_prompt_b_returns_to_menu(ready_app):
    r = ready_app.session(["s", "B", "a", "X", "x.example", "xu", "xp", "", "q"])
    assert not NOTFOUND.search(r.out)
    assert "1 saved in the vault" in r.out


def test_search_prompt_a_dispatches_add(ready_app):
    r = ready_app.session(["s", "a", "Added", "ad.example", "aduser", "adpw", "", "q"])
    assert "1 saved in the vault" in r.out


def test_search_prompt_s_new_search(ready_app):
    three(ready_app)
    r = ready_app.session(["s", "S", "alice", "b", "q"])
    assert r.out.count("search query") >= 2
    assert "note-gh" in r.out


def test_search_prompt_all_is_ordinary_term(ready_app):
    three(ready_app)
    r = ready_app.session(["s", "all", "q"])
    assert NOTFOUND.search(r.out), r.out


def test_all_then_search_from_prompt(ready_app):
    three(ready_app)
    r = ready_app.session(["all", "carol", "b", "q"])
    assert "note-mail" in r.out


def test_item_view_s_new_search(ready_app):
    three(ready_app)
    r = ready_app.session(["s", "alice", "s", "bob", "b", "q"])
    assert "note-gh" in r.out and "note-gl" in r.out


def test_item_view_without_notes_has_no_notes_header(ready_app):
    r = ready_app.session(add_cmds("Plain", "plain.example", "pu", "pp") + ["s", "Plain", "b", "q"])
    assert "Plain" in r.out
    assert "Notes:" not in r.out


def test_password_not_shown_in_listing(ready_app):
    r = ready_app.session(add_cmds("Pw", "pw.example", "pwu", "HiddenPw123Z") + ["all", "b", "q"])
    assert "HiddenPw123Z" not in r.out


def test_notes_multiline_capped_at_15(ready_app):
    notes = ["noteline%02d" % i for i in range(1, 18)]
    r = ready_app.session(add_cmds("Notes", "n.example", "nu", "np", notes) + ["s", "Notes", "b", "q"])
    assert "1 saved in the vault" in r.out
    assert "noteline01" in r.out and "noteline15" in r.out
    view = r.out[r.out.rfind("Notes:"):]
    assert "noteline01" in view and "noteline15" in view
    assert "noteline16" not in view and "noteline17" not in view
    assert view.find("noteline01") < view.find("noteline02") < view.find("noteline15")


def test_notes_end_on_blank_line(ready_app):
    r = ready_app.session(add_cmds("N2", "n2.example", "n2u", "n2p", ["first", "second"]) + ["q"])
    assert "1 saved in the vault" in r.out
    assert r.returncode == 0
