"""Acceptance tests for checkpoint 4: command-line flags, JSON import/export.

Conventions:
* Flags are passed on the command line; interactive answers are piped.
* Import/export are one-shot: the main menu ("N saved in the vault") must
  never be shown during an import/export run.
* Exported/imported data is inspected through the public interface only
  (the export file, the "all" listing, the categories screen).
"""
import json
import re
import time

import pytest

from conftest import MASTER, Vault
from test_keyboard_qol import clip  # noqa: F401  (fixture re-export)

MENU_MARK = "saved in the vault"


def low(s):
    return s.lower()


def add_category(v, name):
    return v.run([MASTER, "cat", "a", name, "b", "q"])


def add_secret(v, cat_choice, name, url, login, password, notes=()):
    """Add a secret when at least one category exists."""
    return v.run([MASTER, "a", cat_choice, name, url, login, password,
                  *notes, "", "q"])


def export(v, path, extra=()):
    return v.run([MASTER], args=["-x", str(path), *extra])


def load(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def category_lines(v, name):
    res = v.run([MASTER, "cat", "b", "q"])
    return [l for l in res.output.splitlines()
            if name in l and re.search(r"(?<!\d)\d+(?!\d)", l)]


@pytest.fixture
def populated(ready_vault):
    v = ready_vault
    v.add("alpha", "https://alpha.example", "alice", "Pw-Alpha-1",
          notes=("first line", "second line"))
    add_category(v, "Work")
    add_category(v, "Home")
    add_secret(v, "1", "beta", "https://beta.example", "bob", "Pw-Beta-2")
    add_secret(v, "", "gamma", "", "gary", "Pw-Gamma-3")
    add_secret(v, "2", "delta", "https://delta.example", "dora", "Pw-Delta-4",
               notes=("only note",))
    return v


RECORDS = [
    {"name": "imp-one", "url": "https://one.example", "login": "uone",
     "password": "Imp-Pw-1", "notes": "note one\nline two", "category": "Work"},
    {"name": "imp-two", "url": "https://two.example", "login": "utwo",
     "password": "Imp-Pw-2", "notes": "", "category": "NewCat"},
    {"name": "imp-three", "url": "", "login": "uthree",
     "password": "Imp-Pw-3", "notes": "", "category": ""},
]


# ================================================================ export


def test_export_writes_all_secrets_in_id_order(populated, tmp_path):
    out = tmp_path / "out" / "export.json"
    out.parent.mkdir()
    res = export(populated, out)
    assert out.exists(), res
    assert str(out) in res.output or out.name in res.output
    data = load(out)
    assert isinstance(data, list)
    assert [d["name"] for d in data] == ["alpha", "beta", "gamma", "delta"]
    for d in data:
        assert set(d) >= {"name", "url", "login", "password", "notes",
                          "category"}
    assert data[0] == {"name": "alpha", "url": "https://alpha.example",
                       "login": "alice", "password": "Pw-Alpha-1",
                       "notes": "first line\nsecond line", "category": ""}
    assert data[1]["category"] == "Work"
    assert data[1]["password"] == "Pw-Beta-2"
    assert data[2]["category"] == ""
    assert data[2]["url"] == ""
    assert data[3]["category"] == "Home"
    assert data[3]["notes"] == "only note"


def test_export_confirmation_includes_path_and_exits(populated, tmp_path):
    out = tmp_path / "exported.json"
    res = export(populated, out)
    assert str(out) in res.output, res
    assert MENU_MARK not in res.output
    assert res.returncode == 0


def test_export_requires_master_key(populated, tmp_path):
    out = tmp_path / "bad.json"
    res = populated.run(["wrong-key-1", "wrong-key-2", "wrong-key-3"],
                        args=["-x", str(out)])
    assert not out.exists() or "Pw-Alpha-1" not in out.read_text()
    assert MENU_MARK not in res.output


def test_export_empty_vault_is_empty_array(ready_vault, tmp_path):
    out = tmp_path / "empty.json"
    export(ready_vault, out)
    assert load(out) == []


def test_export_with_explicit_json_format(populated, tmp_path):
    out = tmp_path / "fmt.json"
    res = export(populated, out, extra=["-f", "json"])
    assert len(load(out)) == 4, res


def test_export_unsupported_format_errors_and_exits(populated, tmp_path):
    out = tmp_path / "out.csv"
    res = populated.run([MASTER, "q"], args=["-x", str(out), "-f", "csv"])
    assert not out.exists()
    assert "error" in low(res.output) or "unsupported" in low(res.output)
    assert MENU_MARK not in res.output


def test_format_flag_ignored_without_import_export(ready_vault):
    res = ready_vault.run([MASTER, "q"], args=["-f", "csv"])
    assert "0 saved in the vault" in res.output, res
    assert res.returncode == 0


# ================================================================ import


def test_import_warns_previews_and_imports(populated, tmp_path):
    src = write_json(tmp_path / "in.json", RECORDS)
    before = populated.files()
    res = populated.run([MASTER, "y"], args=["-i", str(src)])
    out = res.output
    assert re.search(r"back\s*-?\s*up", low(out)), out
    # warning appears before the master key prompt is answered / preview
    for col in ("Name", "URL", "Login", "Category"):
        assert col in out
    for r in RECORDS:
        assert r["name"] in out
        assert r["login"] in out
    assert "y / n" in out
    assert "3 items have been imported." in out
    assert MENU_MARK not in out
    assert populated.files() != before


def test_import_records_are_readable_after_import(populated, tmp_path):
    src = write_json(tmp_path / "in.json", RECORDS)
    populated.run([MASTER, "y"], args=["-i", str(src)])
    out = tmp_path / "after.json"
    export(populated, out)
    data = load(out)
    names = [d["name"] for d in data]
    assert names[:4] == ["alpha", "beta", "gamma", "delta"]
    assert names[4:] == ["imp-one", "imp-two", "imp-three"]
    by = {d["name"]: d for d in data}
    for r in RECORDS:
        got = {k: by[r["name"]][k] for k in r}
        assert got == r
    # visible in the interactive listing too
    res = populated.run([MASTER, "all", "b", "q"])
    assert "7 saved in the vault" in res.output
    assert "imp-two" in res.output and "NewCat" in res.output


def test_import_creates_missing_and_reuses_existing_categories(populated,
                                                                tmp_path):
    src = write_json(tmp_path / "in.json", RECORDS)
    populated.run([MASTER, "y"], args=["-i", str(src)])
    assert len(category_lines(populated, "Work")) == 1
    assert len(category_lines(populated, "NewCat")) == 1
    assert len(category_lines(populated, "Home")) == 1


def test_import_same_new_category_twice_creates_it_once(ready_vault, tmp_path):
    recs = [dict(RECORDS[1], name="x1"), dict(RECORDS[1], name="x2")]
    src = write_json(tmp_path / "in.json", recs)
    res = ready_vault.run([MASTER, "y"], args=["-i", str(src)])
    assert "2 items have been imported." in res.output, res
    assert len(category_lines(ready_vault, "NewCat")) == 1


def test_import_enter_means_no(populated, tmp_path):
    src = write_json(tmp_path / "in.json", RECORDS)
    before = populated.files()
    res = populated.run([MASTER, ""], args=["-i", str(src)])
    assert "y / n" in res.output
    assert "have been imported" not in res.output
    assert MENU_MARK not in res.output
    assert populated.files() == before


def test_import_n_means_no(populated, tmp_path):
    src = write_json(tmp_path / "in.json", RECORDS)
    before = populated.files()
    res = populated.run([MASTER, "n"], args=["-i", str(src)])
    assert "have been imported" not in res.output
    assert populated.files() == before


def test_import_invalid_answer_reprompts(populated, tmp_path):
    src = write_json(tmp_path / "in.json", RECORDS)
    res = populated.run([MASTER, "maybe", "yes", "y"], args=["-i", str(src)])
    assert res.output.count("y / n") >= 3, res
    assert "3 items have been imported." in res.output


def test_import_round_trip_from_export(populated, tmp_path):
    out = tmp_path / "rt.json"
    export(populated, out)
    other = Vault(tmp_path / "home2")
    other.home.mkdir()
    other.setup()
    res = other.run([MASTER, "y"], args=["-i", str(out), "-f", "json"])
    assert "4 items have been imported." in res.output, res
    out2 = tmp_path / "rt2.json"
    export(other, out2)
    assert load(out2) == load(out)


def test_import_missing_file_errors_with_path(populated, tmp_path):
    missing = tmp_path / "nope" / "missing.json"
    before = populated.files()
    res = populated.run([MASTER, "y"], args=["-i", str(missing)])
    assert str(missing) in res.output, res
    assert "have been imported" not in res.output
    assert MENU_MARK not in res.output
    assert populated.files() == before


def test_import_invalid_json_leaves_vault_unchanged(populated, tmp_path):
    src = tmp_path / "broken.json"
    src.write_text('[{"name": "x", ', encoding="utf-8")
    before = populated.files()
    res = populated.run([MASTER, "y"], args=["-i", str(src)])
    assert "have been imported" not in res.output
    assert MENU_MARK not in res.output
    assert "Traceback" not in res.output
    assert populated.files() == before


def test_import_rejects_non_object_elements(populated, tmp_path):
    src = write_json(tmp_path / "mixed.json", [RECORDS[0], 5, "text"])
    before = populated.files()
    res = populated.run([MASTER, "y", "y"], args=["-i", str(src)])
    assert "have been imported" not in res.output
    assert MENU_MARK not in res.output
    assert "Traceback" not in res.output
    assert populated.files() == before


def test_import_unsupported_format_errors(populated, tmp_path):
    src = write_json(tmp_path / "in.json", RECORDS)
    before = populated.files()
    res = populated.run([MASTER, "y"], args=["-i", str(src), "-f", "xml"])
    assert "error" in low(res.output) or "unsupported" in low(res.output)
    assert "have been imported" not in res.output
    assert MENU_MARK not in res.output
    assert populated.files() == before


# ================================================================ custom paths


def test_custom_vault_and_config_paths(vault, tmp_path):
    vpath = tmp_path / "custom" / "deep" / "my.vault"
    cpath = tmp_path / "cfgdir" / "nested" / "my.json"
    args = ["-v", str(vpath), "-c", str(cpath)]
    vault.run([MASTER, MASTER, MASTER, "q"], args=args)
    assert vpath.is_file() and cpath.is_file()
    assert not (vault.dir / "vault.dat").exists()
    assert not (vault.dir / "config.json").exists()
    vault.run([MASTER, "a", "pathy", "https://p.example", "pl", "Pw-P-1", "",
               "q"], args=args)
    res = vault.run([MASTER, "q"], args=args)
    assert "1 saved in the vault" in res.output, res
    # the default location is unaffected: a new vault is set up there
    res = vault.run([MASTER, MASTER, MASTER, "q"])
    assert "0 saved in the vault" in res.output


def test_custom_vault_path_only_keeps_default_config(vault, tmp_path):
    vpath = tmp_path / "only" / "payload.bin"
    vault.run([MASTER, MASTER, MASTER, "q"], args=["-v", str(vpath)])
    assert vpath.is_file()
    assert (vault.dir / "config.json").is_file()
    assert not (vault.dir / "vault.dat").exists()


def test_custom_config_path_only_keeps_default_vault(vault, tmp_path):
    cpath = tmp_path / "onlycfg" / "conf.json"
    vault.run([MASTER, MASTER, MASTER, "q"], args=["-c", str(cpath)])
    assert cpath.is_file()
    assert (vault.dir / "vault.dat").is_file()
    assert not (vault.dir / "config.json").exists()


def test_export_from_custom_paths(vault, tmp_path):
    vpath = tmp_path / "cv" / "v.dat"
    cpath = tmp_path / "cc" / "c.json"
    args = ["-v", str(vpath), "-c", str(cpath)]
    vault.run([MASTER, MASTER, MASTER, "q"], args=args)
    vault.run([MASTER, "a", "cust", "", "cl", "Pw-C-1", "", "q"], args=args)
    out = tmp_path / "cust.json"
    vault.run([MASTER], args=[*args, "-x", str(out)])
    assert [d["name"] for d in load(out)] == ["cust"]


# ================================================================ TTL flags


@pytest.mark.parametrize("flag,value", [("-t", "37"), ("-p", "23"),
                                        ("-a", "4242"), ("-t", "-3"),
                                        ("-p", "-1"), ("-a", "-60")])
def test_ttl_flag_prints_confirmation(ready_vault, flag, value):
    res = ready_vault.run([MASTER, "q"], args=[flag, value])
    assert value in res.output, res
    assert "usage" not in low(res.output)
    assert "Traceback" not in res.output
    assert res.returncode == 0


@pytest.fixture
def item_vault(ready_vault):
    ready_vault.add("full", "https://full.example", "fuller", "Pw-Full-12345")
    return ready_vault


def test_clipboard_ttl_flag_applies_now_and_later(item_vault, clip):
    lines = [MASTER, "s", "full", "p", "b", "q"]
    res = item_vault.run(lines, args=["-t", "2"], extra_env=clip.env)
    assert "cleared in 2s" in res.output, res
    assert "cleared in 15s" not in res.output
    assert clip.read().strip() == ""
    # persisted for a future run without the flag
    res = item_vault.run(lines, extra_env=clip.env)
    assert "cleared in 2s" in res.output, res
    assert "cleared in 15s" not in res.output


def test_negative_clipboard_ttl_clears_immediately(item_vault, clip):
    lines = [MASTER, "s", "full", "p", "b", "q"]
    start = time.time()
    res = item_vault.run(lines, args=["-t", "-5"], extra_env=clip.env)
    assert time.time() - start < 10
    assert "copied" in low(res.output), res
    assert clip.read().strip() == ""


def test_password_delay_flag_applies_now_and_later(item_vault):
    lines = [MASTER, "s", "full", "o", "b", "q"]
    start = time.time()
    res = item_vault.run(lines, args=["-p", "0"])
    assert "Pw-Full-12345" in res.output
    first = time.time() - start
    start = time.time()
    res = item_vault.run(lines)
    second = time.time() - start
    assert "Pw-Full-12345" in res.output
    assert first < 4.5 and second < 4.5, (first, second)
