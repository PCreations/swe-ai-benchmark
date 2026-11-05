"""Acceptance tests: command-line flags (timeouts, custom paths) and one-shot
JSON import / export modes."""
import json
import re
import time

import pytest

from conftest import MASTER, lines, run
from test_keyboard_features import make_env

YN_RE = re.compile(r"\[\s*y\s*/\s*n\s*\]", re.IGNORECASE)
MENU = "saved in the vault"
EXPORT_KEYS = {"name", "url", "login", "password", "notes", "category"}

CATS = ("Work", "Personal")
# (name, url, login, password, notes, category-ID answer)
SECRETS = (
    ("GitHub", "https://github.com", "alice", "Gh-Pass-1", ("line one", "line two"), "1"),
    ("Bank", "https://bank.example", "bob", "Bank-Pass-2", (), ""),
    ("Mail", "https://mail.example", "carol", "Mail-Pass-3", ("n1",), "2"),
)
EXPECTED = [
    {"name": "GitHub", "url": "https://github.com", "login": "alice",
     "password": "Gh-Pass-1", "notes": "line one\nline two", "category": "Work"},
    {"name": "Bank", "url": "https://bank.example", "login": "bob",
     "password": "Bank-Pass-2", "notes": "", "category": ""},
    {"name": "Mail", "url": "https://mail.example", "login": "carol",
     "password": "Mail-Pass-3", "notes": "n1", "category": "Personal"},
]


# ---------------------------------------------------------------- helpers

def populate(home, args=(), cats=CATS, secrets=SECRETS, env=None):
    s = lines(MASTER)
    for c in cats:
        s += lines("cat", "a", c, "b")
    for name, url, login, pw, notes, cat in secrets:
        pre = [cat] if cats else []
        s += lines("a", *pre, name, url, login, pw, *notes, "")
    s += "q\n"
    r = run(home, s, args=args, env=env)
    assert f"{len(secrets)} saved in the vault" in r.out, r
    return r


def export(home, path, args=()):
    r = run(home, lines(MASTER), args=["-x", path, *args])
    assert path.exists(), r
    return r, json.loads(path.read_text(encoding="utf-8"))


def write_json(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def category_rows(home, name):
    r = run(home, lines(MASTER, "cat", "b", "q"))
    start = r.out.find("Categories")
    assert start >= 0, r
    seg = r.out[start:r.out.find("[a]", start)]
    return [l for l in seg.splitlines() if re.search(rf"\b{re.escape(name)}\b", l)]


def no_menu(r):
    assert MENU not in r.out, r


@pytest.fixture
def full_home(vault_home):
    populate(vault_home)
    return vault_home


IMPORT_RECORDS = [
    {"name": "Shop", "url": "https://shop.example", "login": "dave",
     "password": "Shop-Pw-4", "notes": "a\nb", "category": "Shopping"},
    {"name": "Cloud", "url": "https://cloud.example", "login": "erin",
     "password": "Cloud-Pw-5", "notes": "", "category": "Work"},
    {"name": "Forum", "url": "https://forum.example", "login": "frank",
     "password": "Forum-Pw-6", "notes": "", "category": ""},
]


# ---------------------------------------------------------------- export

def test_export_writes_all_secrets_in_id_order(full_home, tmp_path):
    out = tmp_path / "export.json"
    r, data = export(full_home, out)
    assert data == EXPECTED, data
    assert str(out) in r.out, r
    no_menu(r)


def test_export_objects_have_exact_schema(full_home, tmp_path):
    _, data = export(full_home, tmp_path / "e.json")
    assert isinstance(data, list)
    for obj in data:
        assert set(obj) == EXPORT_KEYS, obj


def test_export_requires_master_key(full_home, tmp_path):
    out = tmp_path / "e.json"
    r = run(full_home, lines("wrong-key-1", "wrong-key-2", "wrong-key-3", "q"),
            args=["-x", out])
    assert "invalid master key" in r.out.lower(), r
    assert not out.exists(), r
    no_menu(r)


def test_export_empty_vault_writes_empty_array(vault_home, tmp_path):
    out = tmp_path / "empty.json"
    r, data = export(vault_home, out)
    assert data == []
    no_menu(r)


def test_export_with_explicit_json_format(full_home, tmp_path):
    out = tmp_path / "f.json"
    r, data = export(full_home, out, args=["-f", "json"])
    assert data == EXPECTED


def test_export_unsupported_format_errors_and_exits(full_home, tmp_path):
    out = tmp_path / "f.xml"
    r = run(full_home, lines(MASTER, "q"), args=["-x", out, "-f", "xml"])
    assert "error" in r.out.lower(), r
    assert not out.exists(), r
    no_menu(r)


def test_format_flag_ignored_without_import_or_export(full_home):
    r = run(full_home, lines(MASTER, "q"), args=["-f", "xml"])
    assert "3 saved in the vault" in r.out, r


# ---------------------------------------------------------------- import

def test_import_preview_confirm_and_import(full_home, tmp_path):
    src = write_json(tmp_path / "in.json", IMPORT_RECORDS)
    r = run(full_home, lines(MASTER, "y"), args=["-i", src])
    assert "3 items have been imported." in r.out, r
    no_menu(r)
    _, data = export(full_home, tmp_path / "after.json")
    assert data == EXPECTED + IMPORT_RECORDS, data


def test_import_warns_about_backup_first(full_home, tmp_path):
    src = write_json(tmp_path / "in.json", IMPORT_RECORDS)
    r = run(full_home, lines(MASTER, "n"), args=["-i", src])
    low = r.out.lower()
    assert "back" in low and "up" in low, r
    assert low.find("back") < low.find("master key"), r


def test_import_shows_preview_table_before_prompt(full_home, tmp_path):
    src = write_json(tmp_path / "in.json", IMPORT_RECORDS)
    r = run(full_home, lines(MASTER, "n"), args=["-i", src])
    m = YN_RE.search(r.out)
    assert m, r
    before = r.out[:m.start()]
    header = [l for l in before.splitlines()
              if all(h in l for h in ("Name", "URL", "Login", "Category"))]
    assert header, r
    for rec in IMPORT_RECORDS:
        row = [l for l in before.splitlines() if rec["name"] in l]
        assert row, (rec, r)
        assert rec["url"] in row[-1] and rec["login"] in row[-1], r
        if rec["category"]:
            assert rec["category"] in row[-1], r
        assert rec["password"] not in before, r


@pytest.mark.parametrize("answer", ["n", "N", ""])
def test_import_declined_changes_nothing(full_home, tmp_path, answer):
    src = write_json(tmp_path / "in.json", IMPORT_RECORDS)
    r = run(full_home, lines(MASTER, answer, "y"), args=["-i", src])
    assert "items have been imported" not in r.out, r
    no_menu(r)
    _, data = export(full_home, tmp_path / "after.json")
    assert data == EXPECTED
    assert category_rows(full_home, "Shopping") == []


def test_import_reprompts_on_invalid_answer(full_home, tmp_path):
    src = write_json(tmp_path / "in.json", IMPORT_RECORDS)
    r = run(full_home, lines(MASTER, "maybe", "yes", "y"), args=["-i", src])
    assert len(YN_RE.findall(r.out)) >= 3, r
    assert "3 items have been imported." in r.out, r
    _, data = export(full_home, tmp_path / "after.json")
    assert data == EXPECTED + IMPORT_RECORDS


def test_import_creates_missing_and_reuses_existing_categories(full_home, tmp_path):
    src = write_json(tmp_path / "in.json", IMPORT_RECORDS)
    run(full_home, lines(MASTER, "y"), args=["-i", src])
    assert len(category_rows(full_home, "Shopping")) == 1
    assert len(category_rows(full_home, "Work")) == 1


def test_import_same_new_category_twice_created_once(vault_home, tmp_path):
    recs = [dict(IMPORT_RECORDS[0], name="A"), dict(IMPORT_RECORDS[0], name="B")]
    src = write_json(tmp_path / "in.json", recs)
    r = run(vault_home, lines(MASTER, "y"), args=["-i", src])
    assert "2 items have been imported." in r.out, r
    assert len(category_rows(vault_home, "Shopping")) == 1
    _, data = export(vault_home, tmp_path / "after.json")
    assert [d["category"] for d in data] == ["Shopping", "Shopping"]


def test_import_into_empty_vault_roundtrip(full_home, tmp_path):
    exp = tmp_path / "exp.json"
    export(full_home, exp)
    other = tmp_path / "other"
    other.mkdir()
    run(other, lines(MASTER, MASTER, MASTER, "q"))
    r = run(other, lines(MASTER, "y"), args=["-i", exp, "-f", "json"])
    assert "3 items have been imported." in r.out, r
    _, data = export(other, tmp_path / "again.json")
    assert data == EXPECTED


def test_import_requires_master_key(full_home, tmp_path):
    src = write_json(tmp_path / "in.json", IMPORT_RECORDS)
    r = run(full_home, lines("bad-key-111", "bad-key-222", "bad-key-333", "y"),
            args=["-i", src])
    assert "items have been imported" not in r.out, r
    no_menu(r)
    _, data = export(full_home, tmp_path / "after.json")
    assert data == EXPECTED


def test_import_missing_file_errors_with_path(full_home, tmp_path):
    src = tmp_path / "does-not-exist.json"
    r = run(full_home, lines(MASTER, "y", "q"), args=["-i", src])
    assert str(src) in r.out, r
    assert "error" in r.out.lower(), r
    assert "items have been imported" not in r.out, r
    no_menu(r)
    _, data = export(full_home, tmp_path / "after.json")
    assert data == EXPECTED


def test_import_invalid_json_changes_nothing(full_home, tmp_path):
    src = tmp_path / "bad.json"
    src.write_text('[{"name": "x", ', encoding="utf-8")
    r = run(full_home, lines(MASTER, "y", "q"), args=["-i", src])
    assert "items have been imported" not in r.out, r
    assert "Traceback" not in r.out, r
    no_menu(r)
    _, data = export(full_home, tmp_path / "after.json")
    assert data == EXPECTED


@pytest.mark.parametrize("bad", [42, "str", None, ["nested"]])
def test_import_rejects_non_object_elements(full_home, tmp_path, bad):
    src = write_json(tmp_path / "in.json", [IMPORT_RECORDS[0], bad])
    r = run(full_home, lines(MASTER, "y", "q"), args=["-i", src])
    assert "items have been imported" not in r.out, r
    assert "Traceback" not in r.out, r
    no_menu(r)
    _, data = export(full_home, tmp_path / "after.json")
    assert data == EXPECTED
    assert category_rows(full_home, "Shopping") == []


def test_import_unsupported_format_errors_and_exits(full_home, tmp_path):
    src = write_json(tmp_path / "in.json", IMPORT_RECORDS)
    r = run(full_home, lines(MASTER, "y", "q"), args=["-i", src, "-f", "csv"])
    assert "error" in r.out.lower(), r
    assert "items have been imported" not in r.out, r
    no_menu(r)
    _, data = export(full_home, tmp_path / "after.json")
    assert data == EXPECTED


# ---------------------------------------------------------------- custom paths

def test_custom_vault_and_config_paths(home, tmp_path):
    vpath = tmp_path / "a" / "b" / "my.vault"
    cpath = tmp_path / "c" / "d" / "meta.json"
    args = ["-v", vpath, "-c", cpath]
    r = run(home, lines(MASTER, MASTER, MASTER, "q"), args=args)
    assert MENU in r.out, r
    assert vpath.is_file() and cpath.is_file(), r
    assert not (home / ".vault" / "vault.dat").exists()
    assert not (home / ".vault" / "config.json").exists()
    populate(home, args=args, cats=(), secrets=SECRETS[:1])
    r = run(home, lines(MASTER, "q"), args=args)
    assert "1 saved in the vault" in r.out, r


def test_custom_vault_path_only_keeps_default_config(home, tmp_path):
    vpath = tmp_path / "x" / "y" / "v.dat"
    r = run(home, lines(MASTER, MASTER, MASTER, "q"), args=["-v", vpath])
    assert MENU in r.out, r
    assert vpath.is_file()
    assert (home / ".vault" / "config.json").is_file()
    assert not (home / ".vault" / "vault.dat").exists()
    r = run(home, lines(MASTER, "q"), args=["-v", vpath])
    assert "0 saved in the vault" in r.out, r


def test_custom_config_path_only_keeps_default_vault(home, tmp_path):
    cpath = tmp_path / "m" / "n" / "c.json"
    r = run(home, lines(MASTER, MASTER, MASTER, "q"), args=["-c", cpath])
    assert MENU in r.out, r
    assert cpath.is_file()
    assert (home / ".vault" / "vault.dat").is_file()
    assert not (home / ".vault" / "config.json").exists()
    r = run(home, lines(MASTER, "q"), args=["-c", cpath])
    assert "0 saved in the vault" in r.out, r


def test_export_from_custom_paths(home, tmp_path):
    args = ["-v", tmp_path / "p" / "v.dat", "-c", tmp_path / "p" / "c.json"]
    run(home, lines(MASTER, MASTER, MASTER, "q"), args=args)
    populate(home, args=args)
    out = tmp_path / "e.json"
    r = run(home, lines(MASTER), args=[*args, "-x", out])
    assert json.loads(out.read_text(encoding="utf-8")) == EXPECTED, r


# ---------------------------------------------------------------- TTL flags

@pytest.mark.parametrize("flag,value", [("-t", "7"), ("-p", "3"), ("-a", "120"),
                                        ("-t", "-4"), ("-p", "-2"), ("-a", "-10")])
def test_ttl_flags_confirm_and_continue_to_menu(full_home, flag, value):
    r = run(full_home, lines(MASTER, "q"), args=[flag, value])
    assert value in r.out.replace("3 saved in the vault", ""), r
    assert "Traceback" not in r.out, r
    assert "3 saved in the vault" in r.out, r


def _reveal(home, args=()):
    start = time.monotonic()
    r = run(home, lines(MASTER, "s", "GitHub", "o", "b", "q"), args=args, timeout=60)
    elapsed = time.monotonic() - start
    assert "Password: Gh-Pass-1" in r.out, r
    return elapsed


def test_hide_delay_flag_applies_now_and_persists(full_home):
    assert _reveal(full_home, ["-p", "0"]) < 4
    assert _reveal(full_home) < 4               # persisted 0
    assert _reveal(full_home, ["-p", "3"]) >= 3
    assert _reveal(full_home) >= 3              # persisted 3


def _copy(home, env, args=()):
    start = time.monotonic()
    r = run(home, lines(MASTER, "s", "GitHub", "p", "b", "q"), args=args, env=env,
            timeout=60)
    elapsed = time.monotonic() - start
    assert "copied" in r.out.lower(), r
    return elapsed, r


def test_clipboard_ttl_flag_applies_now_and_persists(full_home, tmp_path):
    env, clip = make_env(tmp_path, full_home)
    elapsed, r = _copy(full_home, env, ["-t", "1"])
    assert elapsed < 8, r                       # default is 15 seconds
    assert clip.read_text() == "", r            # cleared after the TTL
    elapsed, r = _copy(full_home, env)
    assert elapsed < 8, r
    elapsed, r = _copy(full_home, env, ["-t", "3"])
    assert elapsed >= 3, r
