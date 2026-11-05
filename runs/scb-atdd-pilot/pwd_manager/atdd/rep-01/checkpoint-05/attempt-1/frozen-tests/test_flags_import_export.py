"""Acceptance tests: command-line flags, custom paths, JSON import/export (checkpoint 4)."""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conftest import MASTER, PROGRAM, run_program, snapshot, vault_dir
from test_clipboard_reveal_completion import Clipboard  # fake clipboard tools

MENU = "saved in the vault"


class Result:
    def __init__(self, proc, elapsed):
        self.returncode = proc.returncode
        self.out = (proc.stdout or "") + (proc.stderr or "")
        self.elapsed = elapsed

    def __repr__(self):
        return "<Result rc=%s out=%r>" % (self.returncode, self.out[-3000:])


def run_args(home, args, lines, timeout=60, extra_env=None):
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env["TERM"] = "dumb"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    for k in ("WAYLAND_DISPLAY", "DISPLAY"):
        env.pop(k, None)
    if extra_env:
        env.update(extra_env)
    start = time.time()
    proc = subprocess.run([sys.executable, str(PROGRAM)] + [str(a) for a in args],
                          input="".join(l + "\n" for l in lines),
                          capture_output=True, text=True, env=env, cwd=str(home),
                          timeout=timeout, start_new_session=True)
    return Result(proc, time.time() - start)


def run_ok(home, lines):
    r = run_program(home, [MASTER] + lines + ["q"])
    assert r.returncode == 0, r
    return r


def add_secret(name, url, login, pw, notes=(), cat=None):
    lines = ["a"]
    if cat is not None:
        lines.append(cat)
    return lines + [name, url, login, pw, *notes, ""]


@pytest.fixture
def populated(initialized_home):
    """Vault with category 'Work' (ID 1) and two secrets: one categorized, one not."""
    run_ok(initialized_home, ["cat", "a", "Work", "b"])
    run_ok(initialized_home,
           add_secret("GitHub", "https://github.com", "octo", "Gh-Pass-1!",
                      notes=("first note", "second note"), cat="1")
           + add_secret("Bank", "https://bank.example", "banker", "B4nk-Pw?", cat=""))
    return initialized_home


def write_json(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


RECORDS = [
    {"name": "Imp-One", "url": "https://one.example", "login": "one@example.com",
     "password": "One-Pass-1!", "notes": "note A\nnote B", "category": "Work"},
    {"name": "Imp-Two", "url": "https://two.example", "login": "two-user",
     "password": "Two-Pass-2!", "notes": "", "category": "Brand New Cat"},
    {"name": "Imp-Three", "url": "https://three.example", "login": "three-user",
     "password": "Three-Pass-3!", "notes": "", "category": ""},
]


def export(home, path, args=()):
    r = run_args(home, ["-x", str(path)] + list(args), [MASTER])
    assert r.returncode == 0, r
    return json.loads(Path(path).read_text(encoding="utf-8"))


# ---------------------------------------------------------------- export


def test_export_writes_all_secrets_in_readable_form_and_exits(populated, tmp_path):
    out_file = tmp_path / "export.json"
    r = run_args(populated, ["-x", str(out_file)], [MASTER])
    assert r.returncode == 0, r
    assert "Enter master key" in r.out, r
    assert str(out_file) in r.out, r
    assert MENU not in r.out, "export must not enter the menu loop"
    data = json.loads(out_file.read_text(encoding="utf-8"))
    assert isinstance(data, list)
    assert [d["name"] for d in data] == ["GitHub", "Bank"]
    for d in data:
        assert {"name", "url", "login", "password", "notes", "category"} <= set(d)
    gh, bank = data
    assert gh == {**{k: gh[k] for k in gh},
                  "name": "GitHub", "url": "https://github.com", "login": "octo",
                  "password": "Gh-Pass-1!", "notes": "first note\nsecond note",
                  "category": "Work"}
    assert bank["password"] == "B4nk-Pw?"
    assert bank["notes"] == ""
    assert bank["category"] == ""


def test_export_ordered_by_id(initialized_home, tmp_path):
    run_ok(initialized_home, add_secret("Zeta", "z", "z", "zz")
           + add_secret("Alpha", "a", "a", "aa") + add_secret("Mid", "m", "m", "mm"))
    data = export(initialized_home, tmp_path / "o.json")
    assert [d["name"] for d in data] == ["Zeta", "Alpha", "Mid"]


def test_export_empty_vault_writes_empty_array(initialized_home, tmp_path):
    assert export(initialized_home, tmp_path / "empty.json") == []


def test_export_with_explicit_json_format(populated, tmp_path):
    data = export(populated, tmp_path / "f.json", ["-f", "json"])
    assert len(data) == 2


def test_export_wrong_master_key_writes_nothing(populated, tmp_path):
    out_file = tmp_path / "nope.json"
    r = run_args(populated, ["-x", str(out_file)], ["bad-key-1", "bad-key-2", "bad-key-3"])
    assert not out_file.exists(), r
    assert MENU not in r.out


def test_unsupported_format_with_export_errors_and_exits(populated, tmp_path):
    out_file = tmp_path / "out.csv"
    r = run_args(populated, ["-x", str(out_file), "-f", "csv"], [MASTER, "q"])
    assert not out_file.exists(), r
    assert MENU not in r.out, r
    assert re.search(r"error|unsupported|not supported|invalid", r.out, re.I), r
    assert "Traceback" not in r.out


def test_unsupported_format_with_import_errors_and_exits(populated, tmp_path):
    src = write_json(tmp_path / "in.json", RECORDS)
    before = snapshot(populated)
    r = run_args(populated, ["-i", str(src), "-f", "xml"], [MASTER, "y", "q"])
    assert snapshot(populated) == before, r
    assert MENU not in r.out, r
    assert re.search(r"error|unsupported|not supported|invalid", r.out, re.I), r


def test_format_flag_ignored_without_import_or_export(populated):
    r = run_args(populated, ["-f", "csv"], [MASTER, "q"])
    assert r.returncode == 0, r
    assert MENU in r.out, r


# ---------------------------------------------------------------- import


def test_import_full_flow_creates_and_reuses_categories(populated, tmp_path):
    src = write_json(tmp_path / "in.json", RECORDS)
    r = run_args(populated, ["-i", str(src)], [MASTER, "y"])
    assert r.returncode == 0, r
    low = r.out.lower()
    assert "back up" in low or "backup" in low, r
    assert "Enter master key" in r.out
    # preview table
    header = [l for l in r.out.splitlines() if "|" in l and "Name" in l and "URL" in l]
    assert header, r
    assert "Login" in header[0] and "Category" in header[0], header
    for rec in RECORDS:
        rows = [l for l in r.out.splitlines() if "|" in l and rec["name"] in l]
        assert rows, r
        assert rec["url"] in rows[0] and rec["login"] in rows[0]
        if rec["category"]:
            assert rec["category"] in rows[0]
    assert "[y / n]" in r.out, r
    assert "3 items have been imported." in r.out, r
    assert MENU not in r.out, "import must not enter the menu loop"

    data = export(populated, tmp_path / "after.json")
    assert [d["name"] for d in data] == ["GitHub", "Bank", "Imp-One", "Imp-Two", "Imp-Three"]
    by_name = {d["name"]: d for d in data}
    for rec in RECORDS:
        got = by_name[rec["name"]]
        for k in ("url", "login", "password", "notes", "category"):
            assert got[k] == rec[k], (k, got)

    # 'Work' reused (not duplicated), 'Brand New Cat' created once
    cats = run_ok(populated, ["cat", "b"]).out
    rows = [l for l in cats.splitlines() if "|" in l]
    assert sum(1 for l in rows if re.search(r"\|\s*Work\s*\|", l)) == 1, cats
    assert sum(1 for l in rows if "Brand New Cat" in l) == 1, cats


def test_import_preview_shown_before_confirmation(populated, tmp_path):
    src = write_json(tmp_path / "in.json", RECORDS[:1])
    r = run_args(populated, ["-i", str(src)], [MASTER, "n"])
    assert r.out.find("Imp-One") < r.out.find("[y / n]"), r


@pytest.mark.parametrize("answer", ["", "n", "N"])
def test_import_declined_changes_nothing(populated, tmp_path, answer):
    src = write_json(tmp_path / "in.json", RECORDS)
    before = snapshot(populated)
    r = run_args(populated, ["-i", str(src)], [MASTER, answer])
    assert "[y / n]" in r.out, r
    assert "have been imported" not in r.out, r
    assert MENU not in r.out, r
    assert snapshot(populated) == before


def test_import_confirmation_reprompts_on_invalid_answer(populated, tmp_path):
    src = write_json(tmp_path / "in.json", RECORDS[:2])
    r = run_args(populated, ["-i", str(src)], [MASTER, "maybe", "yes", "y"])
    assert r.out.count("[y / n]") >= 3, r
    assert "2 items have been imported." in r.out, r
    assert len(export(populated, tmp_path / "a.json")) == 4


def test_import_uppercase_y_accepted(populated, tmp_path):
    src = write_json(tmp_path / "in.json", RECORDS[2:])
    r = run_args(populated, ["-i", str(src)], [MASTER, "Y"])
    assert "1 items have been imported." in r.out, r


def test_import_round_trip_from_export(populated, tmp_path, home):
    exported = tmp_path / "rt.json"
    export(populated, exported)
    # fresh vault elsewhere
    run_program(home, [MASTER, MASTER, MASTER, "q"])
    r = run_args(home, ["-i", str(exported)], [MASTER, "y"])
    assert "2 items have been imported." in r.out, r
    assert export(home, tmp_path / "rt2.json") == json.loads(exported.read_text())


def test_import_non_object_element_rejected(populated, tmp_path):
    src = write_json(tmp_path / "bad.json", [RECORDS[0], "not an object", 42])
    before = snapshot(populated)
    r = run_args(populated, ["-i", str(src)], [MASTER, "y", "y"])
    assert "have been imported" not in r.out, r
    assert MENU not in r.out, r
    assert snapshot(populated) == before
    assert "Traceback" not in r.out


def test_import_missing_file_reports_path_and_changes_nothing(populated, tmp_path):
    missing = tmp_path / "does-not-exist.json"
    before = snapshot(populated)
    r = run_args(populated, ["-i", str(missing)], [MASTER, "y"])
    assert str(missing) in r.out, r
    assert "have been imported" not in r.out
    assert MENU not in r.out, r
    assert snapshot(populated) == before
    assert "Traceback" not in r.out


def test_import_invalid_json_changes_nothing(populated, tmp_path):
    src = tmp_path / "broken.json"
    src.write_text('[{"name": "x", ', encoding="utf-8")
    before = snapshot(populated)
    r = run_args(populated, ["-i", str(src)], [MASTER, "y"])
    assert "have been imported" not in r.out
    assert MENU not in r.out, r
    assert snapshot(populated) == before
    assert "Traceback" not in r.out


# ---------------------------------------------------------------- custom paths


def test_custom_vault_and_config_paths_create_parents(home, tmp_path):
    vpath = tmp_path / "custom" / "deep" / "my.vault"
    cpath = tmp_path / "meta" / "nested" / "my-config.json"
    r = run_args(home, ["-v", vpath, "-c", cpath], [MASTER, MASTER, MASTER, "q"])
    assert r.returncode == 0, r
    assert vpath.is_file() and cpath.is_file(), r
    assert not (vault_dir(home) / "vault.enc").exists()
    assert not (vault_dir(home) / "config.json").exists()
    # second run uses the same files: unlock, no setup
    run_ok_custom = run_args(home, ["-v", vpath, "-c", cpath],
                             [MASTER] + add_secret("Custom", "c", "c", "cc") + ["q"])
    assert "Welcome" not in run_ok_custom.out, run_ok_custom
    assert "1 saved in the vault" in run_ok_custom.out
    # default location run sees no vault: setup is offered
    r3 = run_args(home, [], [])
    assert "Welcome" in r3.out, r3


def test_custom_vault_only_keeps_default_config(home, tmp_path):
    vpath = tmp_path / "only-vault" / "v.enc"
    r = run_args(home, ["-v", vpath], [MASTER, MASTER, MASTER, "q"])
    assert r.returncode == 0, r
    assert vpath.is_file()
    assert (vault_dir(home) / "config.json").is_file()
    assert not (vault_dir(home) / "vault.enc").exists()
    r2 = run_args(home, ["-v", vpath], [MASTER, "q"])
    assert MENU in r2.out and "Welcome" not in r2.out, r2


def test_custom_config_only_keeps_default_vault(home, tmp_path):
    cpath = tmp_path / "only-config" / "c.json"
    r = run_args(home, ["-c", cpath], [MASTER, MASTER, MASTER, "q"])
    assert r.returncode == 0, r
    assert cpath.is_file()
    assert (vault_dir(home) / "vault.enc").is_file()
    assert not (vault_dir(home) / "config.json").exists()
    r2 = run_args(home, ["-c", cpath], [MASTER, "q"])
    assert MENU in r2.out and "Welcome" not in r2.out, r2


def test_export_uses_custom_paths(home, tmp_path):
    vpath = tmp_path / "cv" / "v.enc"
    cpath = tmp_path / "cc" / "c.json"
    run_args(home, ["-v", vpath, "-c", cpath],
             [MASTER, MASTER, MASTER] + add_secret("InCustom", "u", "l", "p") + ["q"])
    out_file = tmp_path / "ex.json"
    r = run_args(home, ["-v", vpath, "-c", cpath, "-x", out_file], [MASTER])
    assert r.returncode == 0, r
    data = json.loads(out_file.read_text())
    assert [d["name"] for d in data] == ["InCustom"]


# ---------------------------------------------------------------- TTL flags


def _pre_unlock(out):
    idx = out.find("Enter master key")
    assert idx >= 0, out
    return out[:idx]


def test_auto_lock_flag_prints_confirmation_and_continues(initialized_home):
    r = run_args(initialized_home, ["-a", "4321"], [MASTER, "q"])
    assert r.returncode == 0, r
    assert "4321" in _pre_unlock(r.out), r
    assert MENU in r.out


@pytest.mark.parametrize("flag", ["-t", "-p", "-a"])
def test_negative_timeout_values_accepted(initialized_home, flag):
    r = run_args(initialized_home, [flag, "-7"], [MASTER, "q"])
    assert r.returncode == 0, r
    assert "-7" in _pre_unlock(r.out), r
    assert MENU in r.out
    assert "usage" not in r.out.lower()


SECRET = ("TtlItem", "https://ttl.example", "ttl-user", "Ttl-Pass-9!")


def test_clipboard_ttl_flag_applies_now_and_persists(initialized_home, tmp_path):
    clip = Clipboard(tmp_path)
    run_ok(initialized_home, add_secret(*SECRET))
    flow = [MASTER, "s", SECRET[0], "p", "b", "q"]
    r = run_args(initialized_home, ["-t", "2"], flow, extra_env=clip.env())
    assert r.returncode == 0, r
    assert re.search(r"\b2\b", _pre_unlock(r.out)), r
    assert r.elapsed < 11, r.elapsed
    assert clip.read() == "", r
    # future run without the flag keeps the 2 s TTL
    r2 = run_args(initialized_home, [], flow, extra_env=clip.env())
    assert r2.returncode == 0, r2
    assert r2.elapsed < 11, r2.elapsed
    assert clip.read() == ""


def test_hide_delay_flag_applies_now_and_persists(initialized_home):
    pw = "Hide-Fast-42"
    run_ok(initialized_home, add_secret("Hidey", "h.example", "huser", pw))
    flow = [MASTER, "s", "Hidey", "o", "b", "q"]
    r = run_args(initialized_home, ["-p", "1"], flow)
    assert r.returncode == 0, r
    assert re.search(r"\b1\b", _pre_unlock(r.out)), r
    assert pw in r.out
    assert re.search(r"\*{3,}", r.out[r.out.rfind(pw):]), r
    base = r.elapsed
    r2 = run_args(initialized_home, [], flow)
    assert r2.returncode == 0, r2
    # default is 5 s; a persisted 1 s delay keeps the run well below that
    assert r2.elapsed < base + 3, (base, r2.elapsed)
