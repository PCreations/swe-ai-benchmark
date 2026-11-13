"""Acceptance tests: command-line flags (TTLs, custom paths) and JSON import/export."""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conftest import MASTER, SCRIPT, TIMEOUT, Result, add_lines, run_app
from test_quick_actions import FakeClipboard, base_env

MENU_MARK = "[s] search"


def run_args(home, args, lines, env=None, timeout=TIMEOUT):
    if env is None:
        env = base_env(home)
    data = "".join(line + "\n" for line in lines)
    try:
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            input=data.encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=str(home),
            env=env,
            timeout=timeout,
            start_new_session=True,
        )
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or b"").decode("utf-8", "replace")
        pytest.fail("program timed out; output so far:\n" + out)
    return Result(None, proc.stdout.decode("utf-8", "replace"), proc.returncode)


def make(home, lines, args=()):
    res = run_args(home, list(args), [MASTER, *lines, "q"])
    assert res.code == 0, res.out
    return res


def cat_add(name):
    return ["cat", "a", name, "b"]


def export(home, path, args=()):
    res = run_args(home, ["-x", str(path), *args], [MASTER])
    assert res.code == 0, res.out
    assert path.is_file(), res.out
    return res, json.loads(path.read_text(encoding="utf-8"))


def vault_bytes(home):
    d = Path(home) / ".vault"
    return {p.name: p.read_bytes() for p in sorted(d.iterdir()) if p.is_file()}


def has_number(out, n):
    return re.search(r"(?<![\d.\-])" + re.escape(str(n)) + r"(?![\d])", out) is not None


def write_json(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def record(name, url="", login="", password="", notes="", category=""):
    return {"name": name, "url": url, "login": login, "password": password,
            "notes": notes, "category": category}


# ---------------------------------------------------------------- export

def populate(home):
    make(home, cat_add("Work") + cat_add("Home")
         + ["a", "1", "GitHub", "https://github.com", "octo@example.com", "Pw-One-1",
            "line one", "line two", ""]
         + ["a", "", "Plain", "https://plain.example", "plainuser", "Pw-Two-2", ""]
         + ["a", "2", "Bank", "https://bank.example", "banker", "Pw-Three-3", "pin 1234", ""])


def test_export_writes_all_secrets_in_id_order_and_exits(home, tmp_path):
    populate(home)
    out = tmp_path / "export.json"
    res, data = export(home, out)
    assert str(out) in res.out, res.out
    assert MENU_MARK not in res.out, "export must exit without entering the menu"
    assert isinstance(data, list)
    assert [d["name"] for d in data] == ["GitHub", "Plain", "Bank"]
    for d in data:
        assert set(["name", "url", "login", "password", "notes", "category"]) <= set(d)
    assert data[0] == {**data[0], "url": "https://github.com", "login": "octo@example.com",
                       "password": "Pw-One-1", "notes": "line one\nline two",
                       "category": "Work"}
    assert data[1]["category"] == ""
    assert data[1]["password"] == "Pw-Two-2"
    assert data[1]["notes"] == ""
    assert data[2]["category"] == "Home"
    assert data[2]["notes"] == "pin 1234"


def test_export_explicit_json_format(home, tmp_path):
    populate(home)
    out = tmp_path / "e.json"
    res, data = export(home, out, ["-f", "json"])
    assert len(data) == 3


def test_export_empty_vault_writes_empty_array(home, tmp_path):
    out = tmp_path / "empty.json"
    res, data = export(home, out)
    assert data == []


def test_export_requires_master_key(home, tmp_path):
    populate(home)
    out = tmp_path / "bad.json"
    res = run_args(home, ["-x", str(out)], ["wrong-key-1", "wrong-key-2", "wrong-key-3"])
    assert not out.exists()
    assert "Pw-One-1" not in res.out


def test_export_unsupported_format_errors_and_exits(home, tmp_path):
    populate(home)
    out = tmp_path / "e.csv"
    res = run_args(home, ["-x", str(out), "-f", "csv"], [MASTER, "q"])
    assert "error" in res.low, res.out
    assert not out.exists()
    assert MENU_MARK not in res.out


def test_format_flag_ignored_without_import_or_export(home):
    res = run_args(home, ["-f", "csv"], [MASTER, "q"])
    assert res.code == 0, res.out
    assert MENU_MARK in res.out, res.out


# ---------------------------------------------------------------- import

IMPORT_DATA = [
    record("Alpha", "https://alpha.example", "alice", "A-pass-1", "note a", "Work"),
    record("Beta", "https://beta.example", "bob", "B-pass-2", "", ""),
    record("Gamma", "https://gamma.example", "gina", "G-pass-3", "l1\nl2", "NewCat"),
]


def test_import_preview_confirm_and_import(home, tmp_path):
    make(home, cat_add("Work"))
    src = write_json(tmp_path / "in.json", IMPORT_DATA)
    res = run_args(home, ["-i", str(src)], [MASTER, "y"])
    assert res.code == 0, res.out
    assert re.search(r"back\s*-?\s*up", res.low), res.out
    assert re.search(r"Name\s*\|?\s*URL\s*\|?\s*Login\s*\|?\s*Category", res.out), res.out
    for r in IMPORT_DATA:
        assert r["name"] in res.out and r["url"] in res.out and r["login"] in res.out
    assert "NewCat" in res.out
    assert "y / n" in res.out
    assert "3 items have been imported." in res.out
    assert MENU_MARK not in res.out
    assert "A-pass-1" not in res.out

    _, data = export(home, tmp_path / "out.json")
    assert [d["name"] for d in data] == ["Alpha", "Beta", "Gamma"]
    by = {d["name"]: d for d in data}
    assert by["Alpha"]["password"] == "A-pass-1"
    assert by["Alpha"]["notes"] == "note a"
    assert by["Alpha"]["category"] == "Work"
    assert by["Beta"]["category"] == ""
    assert by["Gamma"]["category"] == "NewCat"
    assert by["Gamma"]["notes"] == "l1\nl2"


def test_import_reuses_existing_category_and_creates_missing_once(home, tmp_path):
    make(home, cat_add("Work"))
    data = [record("A", category="Work"), record("B", category="Fresh"),
            record("C", category="Fresh")]
    src = write_json(tmp_path / "in.json", data)
    res = run_args(home, ["-i", str(src)], [MASTER, "y"])
    assert "3 items have been imported." in res.out, res.out
    cats = make(home, ["cat", "b"]).out
    seg = cats[cats.rfind("Categories"):]
    assert seg.count("Work") == 1, cats
    assert seg.count("Fresh") == 1, cats


def test_import_adds_to_existing_secrets(home, tmp_path):
    make(home, add_lines("Existing", "https://ex.example", "exuser", "Ex-pw-1"))
    src = write_json(tmp_path / "in.json", IMPORT_DATA[:2])
    res = run_args(home, ["-i", str(src)], [MASTER, "y"])
    assert "2 items have been imported." in res.out, res.out
    _, data = export(home, tmp_path / "out.json")
    assert [d["name"] for d in data] == ["Existing", "Alpha", "Beta"]


@pytest.mark.parametrize("answer", ["n", ""])
def test_import_declined_changes_nothing(home, tmp_path, answer):
    make(home, add_lines("Existing", "https://ex.example", "exuser", "Ex-pw-1"))
    before = vault_bytes(home)
    src = write_json(tmp_path / "in.json", IMPORT_DATA)
    res = run_args(home, ["-i", str(src)], [MASTER, answer, "y", "q"])
    assert "items have been imported" not in res.out, res.out
    assert MENU_MARK not in res.out
    assert vault_bytes(home) == before


def test_import_confirmation_reprompts_on_invalid_answer(home, tmp_path):
    src = write_json(tmp_path / "in.json", IMPORT_DATA)
    res = run_args(home, ["-i", str(src)], [MASTER, "maybe", "yes", "y"])
    assert res.out.count("y / n") >= 3, res.out
    assert "3 items have been imported." in res.out


def test_import_with_explicit_json_format(home, tmp_path):
    src = write_json(tmp_path / "in.json", IMPORT_DATA[:1])
    res = run_args(home, ["-i", str(src), "-f", "json"], [MASTER, "y"])
    assert "1 items have been imported." in res.out, res.out


def test_import_unsupported_format_errors_and_changes_nothing(home, tmp_path):
    before = vault_bytes(home)
    src = write_json(tmp_path / "in.json", IMPORT_DATA)
    res = run_args(home, ["-i", str(src), "-f", "xml"], [MASTER, "y", "q"])
    assert "error" in res.low, res.out
    assert "items have been imported" not in res.out
    assert MENU_MARK not in res.out
    assert vault_bytes(home) == before


def test_import_missing_file_errors_with_path(home, tmp_path):
    before = vault_bytes(home)
    missing = tmp_path / "nope" / "missing.json"
    res = run_args(home, ["-i", str(missing)], [MASTER, "y", "q"])
    assert str(missing) in res.out, res.out
    assert "items have been imported" not in res.out
    assert MENU_MARK not in res.out
    assert vault_bytes(home) == before


def test_import_invalid_json_changes_nothing(home, tmp_path):
    before = vault_bytes(home)
    src = tmp_path / "bad.json"
    src.write_text('[{"name": "x", ', encoding="utf-8")
    res = run_args(home, ["-i", str(src)], [MASTER, "y", "q"])
    assert "items have been imported" not in res.out, res.out
    assert MENU_MARK not in res.out
    assert vault_bytes(home) == before


def test_import_rejects_non_object_element(home, tmp_path):
    make(home, add_lines("Existing", "https://ex.example", "exuser", "Ex-pw-1"))
    before = vault_bytes(home)
    src = write_json(tmp_path / "in.json", [IMPORT_DATA[0], "not an object", 5])
    res = run_args(home, ["-i", str(src)], [MASTER, "y", "q"])
    assert "items have been imported" not in res.out, res.out
    assert MENU_MARK not in res.out
    assert vault_bytes(home) == before


def test_export_import_roundtrip(home, tmp_path):
    populate(home)
    out = tmp_path / "rt.json"
    _, original = export(home, out)
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    run_app(fresh, [MASTER, MASTER, "q"])
    res = run_args(fresh, ["-i", str(out)], [MASTER, "y"])
    assert "3 items have been imported." in res.out, res.out
    _, copy = export(fresh, tmp_path / "rt2.json")
    keys = ("name", "url", "login", "password", "notes", "category")
    assert [{k: d[k] for k in keys} for d in copy] == [{k: d[k] for k in keys} for d in original]


# ---------------------------------------------------------------- custom paths

def test_custom_vault_and_config_paths(home, tmp_path):
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    vpath = tmp_path / "a" / "b" / "my.vault"
    cpath = tmp_path / "c" / "d" / "meta.json"
    args = ["-v", str(vpath), "-c", str(cpath)]
    res = run_args(fresh, args, [MASTER, MASTER, MASTER,
                                 *add_lines("Custom", "https://c.example", "cuser", "C-pw-1"),
                                 "q"])
    assert res.code == 0, res.out
    assert vpath.is_file() and cpath.is_file()
    default = fresh / ".vault"
    assert not (default / "vault.dat").exists()
    assert not (default / "config.json").exists()
    res2 = run_args(fresh, args, [MASTER, "all", "b", "q"])
    assert "Custom" in res2.out, res2.out
    # Without the flags, the default (absent) vault is used: setup is offered.
    res3 = run_args(fresh, [], [MASTER, MASTER, MASTER, "all", "b", "q"])
    assert "Custom" not in res3.out


def test_custom_vault_path_only_keeps_default_config(tmp_path):
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    vpath = tmp_path / "nested" / "dir" / "only.vault"
    res = run_args(fresh, ["-v", str(vpath)], [MASTER, MASTER, MASTER, "q"])
    assert res.code == 0, res.out
    assert vpath.is_file()
    assert (fresh / ".vault" / "config.json").is_file()
    assert not (fresh / ".vault" / "vault.dat").exists()


def test_custom_config_path_only_keeps_default_vault(tmp_path):
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    cpath = tmp_path / "x" / "y" / "only-config.json"
    res = run_args(fresh, ["-c", str(cpath)], [MASTER, MASTER, MASTER, "q"])
    assert res.code == 0, res.out
    assert cpath.is_file()
    assert (fresh / ".vault" / "vault.dat").is_file()
    assert not (fresh / ".vault" / "config.json").exists()


def test_export_with_custom_paths(tmp_path):
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    vpath = tmp_path / "v" / "p.vault"
    cpath = tmp_path / "v" / "p.json"
    args = ["-v", str(vpath), "-c", str(cpath)]
    run_args(fresh, args, [MASTER, MASTER, MASTER,
                           *add_lines("Pathy", "https://p.example", "puser", "P-pw-1"), "q"])
    out = tmp_path / "p-export.json"
    res = run_args(fresh, [*args, "-x", str(out)], [MASTER])
    assert res.code == 0, res.out
    data = json.loads(out.read_text(encoding="utf-8"))
    assert [d["name"] for d in data] == ["Pathy"]


# ---------------------------------------------------------------- TTL flags

def add_gh(home):
    make(home, add_lines("GitHub", "https://github.com", "octo@example.com", "Gh-Pw-7"))


def clip_delta(clip, value):
    entries = clip.entries()
    idx = [i for i, e in enumerate(entries) if e["value"].strip() == value]
    assert idx, entries
    clears = [e for e in entries[idx[0] + 1:] if e["value"].strip() == ""]
    assert clears, entries
    return clears[0]["t"] - entries[idx[0]]["t"]


def test_clipboard_ttl_flag_confirms_and_applies_immediately(home, tmp_path):
    add_gh(home)
    clip = FakeClipboard(tmp_path)
    env = clip.apply(base_env(home))
    res = run_args(home, ["-t", "3"], [MASTER, "s", "GitHub", "p", "b", "q"], env=env)
    assert res.code == 0, res.out
    assert has_number(res.out, 3), res.out
    delta = clip_delta(clip, "Gh-Pw-7")
    assert 2 <= delta <= 10, f"cleared after {delta:.1f}s, expected ~3s"


def test_clipboard_ttl_flag_persists_to_future_runs(home, tmp_path):
    add_gh(home)
    res = run_args(home, ["-t", "3"], [MASTER, "q"])
    assert res.code == 0, res.out
    clip = FakeClipboard(tmp_path)
    env = clip.apply(base_env(home))
    res = run_args(home, [], [MASTER, "s", "GitHub", "p", "b", "q"], env=env)
    assert res.code == 0, res.out
    delta = clip_delta(clip, "Gh-Pw-7")
    assert 2 <= delta <= 10, f"cleared after {delta:.1f}s, expected ~3s"


def test_negative_clipboard_ttl_accepted(home, tmp_path):
    add_gh(home)
    clip = FakeClipboard(tmp_path)
    env = clip.apply(base_env(home))
    res = run_args(home, ["-t", "-1"], [MASTER, "s", "GitHub", "p", "b", "q"], env=env)
    assert res.code == 0, res.out
    assert has_number(res.out, -1) or "-1" in res.out, res.out
    assert MENU_MARK in res.out
    assert "copied" in res.low
    assert clip_delta(clip, "Gh-Pw-7") < 10


def test_hide_delay_flag_applies_immediately(home):
    add_gh(home)
    start = time.monotonic()
    res = run_args(home, ["-p", "12"], [MASTER, "s", "GitHub", "o", "b", "q"], timeout=55)
    elapsed = time.monotonic() - start
    assert res.code == 0, res.out
    assert has_number(res.out, 12), res.out
    assert "Gh-Pw-7" in res.out
    assert elapsed >= 10, f"password hidden after {elapsed:.1f}s, expected ~12s"


def test_hide_delay_flag_persists_to_future_runs(home):
    add_gh(home)
    res = run_args(home, ["-p", "12"], [MASTER, "q"])
    assert res.code == 0, res.out
    start = time.monotonic()
    res = run_args(home, [], [MASTER, "s", "GitHub", "o", "b", "q"], timeout=55)
    elapsed = time.monotonic() - start
    assert res.code == 0, res.out
    assert elapsed >= 10, f"password hidden after {elapsed:.1f}s, expected ~12s"


def test_auto_lock_flag_confirms_and_continues(home):
    res = run_args(home, ["-a", "1234"], [MASTER, "q"])
    assert res.code == 0, res.out
    assert has_number(res.out, 1234), res.out
    assert MENU_MARK in res.out


def test_multiple_ttl_flags_together(home):
    res = run_args(home, ["-t", "21", "-p", "4", "-a", "777"], [MASTER, "q"])
    assert res.code == 0, res.out
    assert has_number(res.out, 21) and has_number(res.out, 777), res.out
    assert MENU_MARK in res.out
