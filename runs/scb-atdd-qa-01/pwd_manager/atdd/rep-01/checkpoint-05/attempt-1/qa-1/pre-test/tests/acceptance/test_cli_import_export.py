"""Checkpoint 4: command-line flags, custom paths, JSON import / export."""
import json
import re

import pytest

from conftest import MASTER

MENU_MARK = "saved in the vault"
ANSI = re.compile(r"\x1b(\[[0-9;?]*[A-Za-z]|c)")


def plain(text):
    return ANSI.sub("", text)


def ok(r):
    assert not r.timed_out, r.output
    assert "Traceback" not in r.output, r.output
    return r


def add_category(v, name):
    ok(v.session(["cat", "a", name, "b", "q"]))


def export(v, path, args=()):
    r = ok(v.session([], args=["-x", str(path), *args]))
    assert path.is_file(), r.output
    with open(path, encoding="utf-8") as fh:
        return json.load(fh), r


def write_json(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def rec(name, url="", login="", password="", notes="", category=""):
    return {"name": name, "url": url, "login": login, "password": password,
            "notes": notes, "category": category}


@pytest.fixture
def filled(ready_vault):
    """Vault with category 1 'Work', and two secrets added in non-alpha order."""
    v = ready_vault
    add_category(v, "Work")
    lines = (["a", "1", "Zeta", "https://zeta.example", "zed@example.com",
              "Zz-pass-1", "line one", "line two", ""]
             + ["a", "", "Alpha", "https://alpha.example", "al@example.com",
                "Aa-pass-2", ""]
             + ["q"])
    ok(v.session(lines))
    return v


def payload(v):
    return (v.dir / ".secure.db").read_bytes()


# ---------------------------------------------------------------- export

def test_export_writes_all_secrets_ordered_by_id(filled, tmp_path):
    out = tmp_path / "export.json"
    data, r = export(filled, out)
    assert isinstance(data, list)
    assert data == [
        rec("Zeta", "https://zeta.example", "zed@example.com", "Zz-pass-1",
            "line one\nline two", "Work"),
        rec("Alpha", "https://alpha.example", "al@example.com", "Aa-pass-2",
            "", ""),
    ]


def test_export_prints_confirmation_with_path_and_exits(filled, tmp_path):
    out = tmp_path / "sub_export.json"
    before = payload(filled)
    # extra lines would add a secret if the menu loop were entered
    r = ok(filled.run([MASTER, "a", "Ghost", "", "", "", "", "q"],
                      args=["-x", str(out)]))
    assert out.is_file()
    assert str(out) in r.output
    assert MENU_MARK not in r.output
    assert payload(filled) == before


def test_export_requires_master_key(filled, tmp_path):
    out = tmp_path / "export.json"
    r = filled.run(["wrong-key-1", "wrong-key-2", "wrong-key-3"],
                   args=["-x", str(out)])
    assert not r.timed_out, r.output
    assert not out.exists()
    assert "Master key" in r.output


def test_export_explicit_json_format(filled, tmp_path):
    out = tmp_path / "export.json"
    data, _ = export(filled, out, args=["-f", "json"])
    assert [d["name"] for d in data] == ["Zeta", "Alpha"]


def test_export_empty_vault_writes_empty_array(ready_vault, tmp_path):
    out = tmp_path / "export.json"
    data, _ = export(ready_vault, out)
    assert data == []


def test_export_unsupported_format_errors_and_exits(filled, tmp_path):
    out = tmp_path / "export.csv"
    r = filled.run([MASTER, "q"], args=["-x", str(out), "-f", "csv"])
    assert not r.timed_out, r.output
    assert "Traceback" not in r.output
    assert "error" in r.output.lower()
    assert not out.exists()
    assert MENU_MARK not in r.output


def test_format_flag_ignored_without_import_or_export(filled):
    r = ok(filled.session(["q"], args=["-f", "csv"]))
    assert MENU_MARK in r.output


# ---------------------------------------------------------------- import

IMPORT_DATA = [
    rec("Bank", "https://bank.example", "me@bank", "B-pass-1", "acct 1\nacct 2", "Finance"),
    rec("Mail", "https://mail.example", "me@mail", "M-pass-2", "", "Work"),
    rec("Shop", "https://shop.example", "me@shop", "S-pass-3", "", ""),
    rec("Broker", "https://broker.example", "me@broker", "Br-pass-4", "", "Finance"),
]


def test_import_preview_confirm_and_import(filled, tmp_path):
    src = write_json(tmp_path / "in.json", IMPORT_DATA)
    r = ok(filled.run([MASTER, "y"], args=["-i", str(src)]))
    out = plain(r.output)
    assert re.search(r"back ?up", out, re.I), out
    header = next((ln for ln in out.splitlines()
                   if all(c in ln for c in ("Name", "URL", "Login", "Category"))), None)
    assert header is not None, out
    for d in IMPORT_DATA:
        assert d["name"] in out and d["url"] in out and d["login"] in out
    assert "[y / n]" in out
    assert "4 items have been imported." in out
    assert MENU_MARK not in out

    data, _ = export(filled, tmp_path / "after.json")
    assert data[:2] == [
        rec("Zeta", "https://zeta.example", "zed@example.com", "Zz-pass-1",
            "line one\nline two", "Work"),
        rec("Alpha", "https://alpha.example", "al@example.com", "Aa-pass-2", "", ""),
    ]
    assert data[2:] == IMPORT_DATA


def test_import_creates_and_reuses_categories(filled, tmp_path):
    src = write_json(tmp_path / "in.json", IMPORT_DATA)
    ok(filled.run([MASTER, "y"], args=["-i", str(src)]))
    r = ok(filled.session(["cat", "b", "q"]))
    out = plain(r.output)
    rows = [ln.split() for ln in out.splitlines()]
    work = [row for row in rows if row[-1:] == ["Work"] and row[0].isdigit()]
    fin = [row for row in rows if row[-1:] == ["Finance"] and row[0].isdigit()]
    # each listing shows the table once; the category menu is shown once here
    assert {tuple(w) for w in work} == {("1", "Work")}
    assert len({tuple(f) for f in fin}) == 1
    assert fin[0][0] == "2"


def test_import_secrets_are_searchable_with_passwords(filled, tmp_path):
    src = write_json(tmp_path / "in.json", [rec("Lonely", "https://l.example",
                                                "lone@x", "Lone-pw-9", "my note")])
    r = ok(filled.run([MASTER, "y"], args=["-i", str(src)]))
    assert "1 items have been imported." in r.output
    r = ok(filled.session(["s", "Lonely", "b", "q"]))
    assert "lone@x" in r.output
    assert "my note" in r.output
    assert "3 saved in the vault" in r.output


@pytest.mark.parametrize("answer", ["n", ""])
def test_import_declined_changes_nothing(filled, tmp_path, answer):
    src = write_json(tmp_path / "in.json", IMPORT_DATA)
    before = payload(filled)
    r = ok(filled.run([MASTER, answer, "y", "q"], args=["-i", str(src)]))
    assert "[y / n]" in r.output
    assert "items have been imported" not in r.output
    assert MENU_MARK not in r.output
    assert payload(filled) == before


def test_import_reprompts_on_invalid_answer(filled, tmp_path):
    src = write_json(tmp_path / "in.json", IMPORT_DATA)
    r = ok(filled.run([MASTER, "maybe", "yes", "y"], args=["-i", str(src)]))
    assert r.output.count("[y / n]") >= 3
    assert "4 items have been imported." in r.output


def test_import_non_object_element_rejected(filled, tmp_path):
    src = write_json(tmp_path / "in.json", [rec("Good"), "not an object", 3])
    before = payload(filled)
    r = filled.run([MASTER, "y", "q"], args=["-i", str(src)])
    assert not r.timed_out, r.output
    assert "Traceback" not in r.output
    assert "items have been imported" not in r.output
    assert MENU_MARK not in r.output
    assert payload(filled) == before


def test_import_missing_file_errors_with_path(filled, tmp_path):
    src = tmp_path / "does_not_exist.json"
    before = payload(filled)
    r = filled.run([MASTER, "y", "q"], args=["-i", str(src)])
    assert not r.timed_out, r.output
    assert "Traceback" not in r.output
    assert str(src) in r.output
    assert MENU_MARK not in r.output
    assert payload(filled) == before


def test_import_invalid_json_changes_nothing(filled, tmp_path):
    src = tmp_path / "bad.json"
    src.write_text('[{"name": "x", ', encoding="utf-8")
    before = payload(filled)
    r = filled.run([MASTER, "y", "q"], args=["-i", str(src)])
    assert not r.timed_out, r.output
    assert "Traceback" not in r.output
    assert "items have been imported" not in r.output
    assert MENU_MARK not in r.output
    assert payload(filled) == before


def test_import_unsupported_format_errors(filled, tmp_path):
    src = write_json(tmp_path / "in.json", IMPORT_DATA)
    before = payload(filled)
    r = filled.run([MASTER, "y", "q"], args=["-i", str(src), "-f", "xml"])
    assert not r.timed_out, r.output
    assert "Traceback" not in r.output
    assert "error" in r.output.lower()
    assert "items have been imported" not in r.output
    assert MENU_MARK not in r.output
    assert payload(filled) == before


def test_export_import_roundtrip_into_fresh_vault(filled, tmp_path):
    out = tmp_path / "export.json"
    original, _ = export(filled, out)
    from conftest import Vault
    home2 = tmp_path / "home2"
    home2.mkdir()
    v2 = Vault(home2)
    v2.setup()
    r = ok(v2.run([MASTER, "y"], args=["-i", str(out)]))
    assert "2 items have been imported." in r.output
    again, _ = export(v2, tmp_path / "again.json")
    assert again == original


# ---------------------------------------------------------------- custom paths

def test_custom_vault_and_config_paths(vault, tmp_path):
    vp = tmp_path / "deep" / "a" / "my.vault"
    cp = tmp_path / "other" / "b" / "meta.json"
    args = ["-v", str(vp), "-c", str(cp)]
    r = vault.setup(args=args)
    ok(r)
    assert vp.is_file() and cp.is_file()
    assert not (vault.dir / ".secure.db").exists()
    assert not (vault.dir / "config.json").exists()
    ok(vault.session(vault.add_secret("Custom", "u", "l", "p") + ["q"], args=args))
    r = ok(vault.session(["q"], args=args))
    assert "1 saved in the vault" in r.output
    # default location is untouched: a run without flags starts a new setup
    r = vault.run([MASTER, MASTER, MASTER, "q"])
    assert not r.timed_out
    assert (vault.dir / ".secure.db").is_file()
    r = ok(vault.session(["q"]))
    assert "0 saved in the vault" in r.output


def test_custom_vault_path_only_keeps_default_config(vault, tmp_path):
    vp = tmp_path / "x" / "y" / "only.vault"
    ok(vault.setup(args=["-v", str(vp)]))
    assert vp.is_file()
    assert (vault.dir / "config.json").is_file()
    assert not (vault.dir / ".secure.db").exists()
    r = ok(vault.session(["q"], args=["-v", str(vp)]))
    assert MENU_MARK in r.output


def test_custom_config_path_only_keeps_default_vault(vault, tmp_path):
    cp = tmp_path / "x" / "y" / "only.json"
    ok(vault.setup(args=["-c", str(cp)]))
    assert cp.is_file()
    assert (vault.dir / ".secure.db").is_file()
    assert not (vault.dir / "config.json").exists()
    r = ok(vault.session(["q"], args=["-c", str(cp)]))
    assert MENU_MARK in r.output


def test_export_from_custom_paths(vault, tmp_path):
    vp = tmp_path / "c" / "v.enc"
    cp = tmp_path / "c" / "m.json"
    args = ["-v", str(vp), "-c", str(cp)]
    ok(vault.setup(args=args))
    ok(vault.session(vault.add_secret("Custom", "u", "l", "p") + ["q"], args=args))
    data, _ = export(vault, tmp_path / "e.json", args=args)
    assert data == [rec("Custom", "u", "l", "p", "", "")]


# ---------------------------------------------------------------- ttl flags

@pytest.mark.parametrize("flag", ["-t", "-p", "-a"])
@pytest.mark.parametrize("value", ["30", "-5"])
def test_ttl_flags_accepted_and_menu_continues(ready_vault, flag, value):
    r = ok(ready_vault.session(["q"], args=[flag, value]))
    assert value in r.output       # confirmation mentions the new value
    assert MENU_MARK in r.output
    assert "Goodbye" in r.output


def _reveal_lines(v):
    return ["s", "Secret", "o", "b", "q"]


@pytest.fixture
def reveal_vault(ready_vault):
    ok(ready_vault.session(ready_vault.add_secret("Secret", "", "", "Pw-123456") + ["q"]))
    return ready_vault


def test_hide_delay_flag_takes_effect_immediately(reveal_vault):
    # A 40s hide delay keeps the program busy past a 12s window.
    r = reveal_vault.run([MASTER] + _reveal_lines(reveal_vault),
                         args=["-p", "40"], timeout=12)
    assert r.timed_out, r.output


def test_hide_delay_flag_persists_to_future_runs(reveal_vault):
    ok(reveal_vault.session(["q"], args=["-p", "40"]))
    r = reveal_vault.run([MASTER] + _reveal_lines(reveal_vault), timeout=12)
    assert r.timed_out, r.output
    # and setting a short delay again is also persisted
    ok(reveal_vault.session(["q"], args=["-p", "1"]))
    r = reveal_vault.run([MASTER] + _reveal_lines(reveal_vault), timeout=30)
    assert not r.timed_out, r.output
    assert "Pw-123456" in r.output
