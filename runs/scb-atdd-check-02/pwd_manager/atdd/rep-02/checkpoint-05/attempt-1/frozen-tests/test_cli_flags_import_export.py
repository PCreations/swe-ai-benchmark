"""Acceptance tests for checkpoint 4: command-line flags (timeouts, custom
paths) and one-shot JSON import / export."""
import json
import re
import subprocess
import sys
import time

import pytest

from conftest import MASTER, PROGRAM, Result, add_input
from cp3_support import program_env

PW_ALPHA = "pw-alpha-SECRET"
YN_MARKER = re.compile(r"\[\s*y\s*/\s*n\s*\]", re.I)
MENU = "saved in the vault"


def run_args(vault, args, stdin_text, timeout=60, extra_env=None):
    env = program_env(vault.home, vault.clipboard, extra_env)
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), *[str(a) for a in args]],
        input=stdin_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        cwd=str(vault.home),
        timeout=timeout,
        start_new_session=True,
    )
    return Result(proc)


def session_args(vault, args, commands, key=MASTER, **kw):
    return run_args(vault, args, f"{key}\n{commands}q\nq\nq\n", **kw)


def export(vault, path, extra_args=()):
    r = run_args(vault, [*extra_args, "-x", path], f"{MASTER}\n")
    assert path.exists(), r
    return json.loads(path.read_text(encoding="utf-8")), r


def write_json(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def rec(name, url="", login="", password="", notes="", category=""):
    return {"name": name, "url": url, "login": login, "password": password,
            "notes": notes, "category": category}


def add_cat_input(name):
    return f"cat\na\n{name}\nb\n"


def add_with_cat(cat_id, name, url, login, password, notes=()):
    text = f"a\n{cat_id}\n{name}\n{url}\n{login}\n{password}\n"
    for line in notes:
        text += f"{line}\n"
    return text + "\n"


def category_rows(output, name):
    return [l for l in output.splitlines() if re.search(r"^\s*\d+\s*\|\s*" + re.escape(name) + r"\s*$", l)]


@pytest.fixture
def cat_vault(ready_vault):
    """Categories Work(1), Personal(2); alpha(1, Work, notes), beta(2, none),
    gamma(3, Personal)."""
    r = ready_vault.session(
        add_cat_input("Work") + add_cat_input("Personal")
        + add_with_cat(1, "alpha", "https://alpha.example.com", "alice", PW_ALPHA,
                       ["note one", "note two"])
        + add_with_cat("", "beta", "https://beta.example.org", "bob", "pw-beta-SECRET")
        + add_with_cat(2, "gamma", "https://gamma.example.com", "carol", "pw-gamma")
    )
    assert "3 saved in the vault" in r.output, r
    return ready_vault


EXPECTED_EXPORT = [
    rec("alpha", "https://alpha.example.com", "alice", PW_ALPHA, "note one\nnote two", "Work"),
    rec("beta", "https://beta.example.org", "bob", "pw-beta-SECRET", "", ""),
    rec("gamma", "https://gamma.example.com", "carol", "pw-gamma", "", "Personal"),
]


# ---------------------------------------------------------------- export


def test_export_writes_json_array_ordered_by_id(cat_vault, tmp_path):
    out = tmp_path / "export.json"
    data, r = export(cat_vault, out)
    assert data == EXPECTED_EXPORT, (data, r)
    assert "Traceback" not in r.output, r


def test_export_confirms_with_path_and_does_not_enter_menu(cat_vault, tmp_path):
    out = tmp_path / "out" / "export.json"
    out.parent.mkdir()
    r = run_args(cat_vault, ["-x", out], f"{MASTER}\nq\nq\n")
    assert out.exists(), r
    assert str(out) in r.output, r
    assert MENU not in r.output, r
    assert "Traceback" not in r.output, r


def test_export_with_explicit_json_format(cat_vault, tmp_path):
    out = tmp_path / "export.json"
    data, r = export(cat_vault, out, extra_args=["-f", "json"])
    assert data == EXPECTED_EXPORT, (data, r)


def test_export_requires_master_key(cat_vault, tmp_path):
    out = tmp_path / "export.json"
    r = run_args(cat_vault, ["-x", out], "wrong-key-1\nwrong-key-2\nwrong-key-3\n")
    assert not out.exists(), r
    assert PW_ALPHA not in r.output, r
    assert MENU not in r.output, r
    assert "Traceback" not in r.output, r


def test_export_empty_vault_writes_empty_array(ready_vault, tmp_path):
    out = tmp_path / "export.json"
    data, r = export(ready_vault, out)
    assert data == [], r


def test_export_unsupported_format_errors_and_exits(cat_vault, tmp_path):
    out = tmp_path / "export.csv"
    r = run_args(cat_vault, ["-f", "csv", "-x", out], f"{MASTER}\nq\n")
    assert not out.exists(), r
    assert "error" in r.output.lower(), r
    assert MENU not in r.output, r
    assert "Traceback" not in r.output, r


def test_format_flag_ignored_without_import_or_export(cat_vault):
    r = session_args(cat_vault, ["-f", "csv"], "")
    assert "3 saved in the vault" in r.output, r
    assert "Traceback" not in r.output, r


# ---------------------------------------------------------------- import


def test_import_previews_confirms_and_imports(cat_vault, tmp_path):
    src = write_json(tmp_path / "in.json", [
        rec("delta", "https://delta.example.com", "dave", "pw-delta", "d1\nd2", "Work"),
        rec("epsilon", "https://eps.example.com", "erin", "pw-eps", "", "Travel"),
        rec("zeta", "https://zeta.example.com", "zed", "pw-zeta", "", ""),
    ])
    r = run_args(cat_vault, ["-i", src], f"{MASTER}\ny\n")
    out = r.output
    assert re.search(r"back\s*-?\s*up", out, re.I), r
    header = next((l for l in out.splitlines()
                   if all(c in l for c in ("Name", "URL", "Login", "Category"))), None)
    assert header is not None, r
    assert re.search(r"delta.*https://delta\.example\.com.*dave.*Work", out), r
    assert re.search(r"epsilon.*https://eps\.example\.com.*erin.*Travel", out), r
    assert YN_MARKER.search(out), r
    assert "3 items have been imported." in out, r
    assert MENU not in out, r
    assert "Traceback" not in out, r

    data, _ = export(cat_vault, tmp_path / "after.json")
    assert data == EXPECTED_EXPORT + [
        rec("delta", "https://delta.example.com", "dave", "pw-delta", "d1\nd2", "Work"),
        rec("epsilon", "https://eps.example.com", "erin", "pw-eps", "", "Travel"),
        rec("zeta", "https://zeta.example.com", "zed", "pw-zeta", "", ""),
    ], data


def test_import_reuses_existing_category_and_creates_new_once(cat_vault, tmp_path):
    src = write_json(tmp_path / "in.json", [
        rec("delta", category="Work"),
        rec("epsilon", category="Travel"),
        rec("zeta", category="Travel"),
    ])
    r = run_args(cat_vault, ["-i", src], f"{MASTER}\ny\n")
    assert "3 items have been imported." in r.output, r
    r = cat_vault.session("cat\nb\n")
    assert len(category_rows(r.output, "Work")) == 1, r
    assert len(category_rows(r.output, "Travel")) == 1, r
    assert len(category_rows(r.output, "Personal")) == 1, r


def test_import_into_empty_vault_then_export_roundtrip(ready_vault, tmp_path):
    records = [
        rec("one", "https://one.example", "u1", "p1", "n1", "A"),
        rec("two", "https://two.example", "u2", "p2", "", ""),
    ]
    src = write_json(tmp_path / "in.json", records)
    r = run_args(ready_vault, ["-i", src, "-f", "json"], f"{MASTER}\ny\n")
    assert "2 items have been imported." in r.output, r
    data, _ = export(ready_vault, tmp_path / "out.json")
    assert data == records, data


@pytest.mark.parametrize("answer", ["", "n", "N"])
def test_import_declined_changes_nothing(cat_vault, tmp_path, answer):
    src = write_json(tmp_path / "in.json", [rec("delta", category="NewCat")])
    r = run_args(cat_vault, ["-i", src], f"{MASTER}\n{answer}\ny\n")
    assert YN_MARKER.search(r.output), r
    assert "items have been imported" not in r.output, r
    assert MENU not in r.output, r
    data, _ = export(cat_vault, tmp_path / "after.json")
    assert data == EXPECTED_EXPORT, data
    r = cat_vault.session("cat\nb\n")
    assert "NewCat" not in r.output, r


def test_import_reprompts_on_invalid_answer(cat_vault, tmp_path):
    src = write_json(tmp_path / "in.json", [rec("delta")])
    r = run_args(cat_vault, ["-i", src], f"{MASTER}\nmaybe\nyes\ny\n")
    assert len(YN_MARKER.findall(r.output)) >= 3, r
    assert "1 items have been imported." in r.output, r
    data, _ = export(cat_vault, tmp_path / "after.json")
    assert [d["name"] for d in data] == ["alpha", "beta", "gamma", "delta"], data


def test_import_rejects_non_object_elements(cat_vault, tmp_path):
    src = write_json(tmp_path / "in.json", [rec("delta"), "not an object", 3])
    r = run_args(cat_vault, ["-i", src], f"{MASTER}\ny\ny\n")
    assert "items have been imported" not in r.output, r
    assert MENU not in r.output, r
    assert "Traceback" not in r.output, r
    data, _ = export(cat_vault, tmp_path / "after.json")
    assert data == EXPECTED_EXPORT, data


def test_import_missing_file_reports_path(cat_vault, tmp_path):
    missing = tmp_path / "nope" / "missing.json"
    r = run_args(cat_vault, ["-i", missing], f"{MASTER}\ny\n")
    assert "error" in r.output.lower(), r
    assert str(missing) in r.output, r
    assert "items have been imported" not in r.output, r
    assert MENU not in r.output, r
    assert "Traceback" not in r.output, r
    data, _ = export(cat_vault, tmp_path / "after.json")
    assert data == EXPECTED_EXPORT, data


def test_import_invalid_json_changes_nothing(cat_vault, tmp_path):
    src = tmp_path / "bad.json"
    src.write_text('[{"name": "delta", ', encoding="utf-8")
    r = run_args(cat_vault, ["-i", src], f"{MASTER}\ny\n")
    assert "items have been imported" not in r.output, r
    assert MENU not in r.output, r
    assert "Traceback" not in r.output, r
    data, _ = export(cat_vault, tmp_path / "after.json")
    assert data == EXPECTED_EXPORT, data


def test_import_unsupported_format_errors_and_exits(cat_vault, tmp_path):
    src = write_json(tmp_path / "in.json", [rec("delta")])
    r = run_args(cat_vault, ["-i", src, "-f", "xml"], f"{MASTER}\ny\n")
    assert "error" in r.output.lower(), r
    assert "items have been imported" not in r.output, r
    assert MENU not in r.output, r
    data, _ = export(cat_vault, tmp_path / "after.json")
    assert data == EXPECTED_EXPORT, data


def test_import_wrong_master_key_changes_nothing(cat_vault, tmp_path):
    src = write_json(tmp_path / "in.json", [rec("delta")])
    r = run_args(cat_vault, ["-i", src], "bad-key-01\nbad-key-02\nbad-key-03\ny\n")
    assert "items have been imported" not in r.output, r
    data, _ = export(cat_vault, tmp_path / "after.json")
    assert data == EXPECTED_EXPORT, data


# ---------------------------------------------------------------- custom paths


def test_custom_vault_and_config_paths(vault, tmp_path):
    vpath = tmp_path / "custom" / "deep" / "my.vault"
    cpath = tmp_path / "conf" / "nested" / "my.conf"
    flags = ["-v", vpath, "-c", cpath]
    r = run_args(vault, flags, f"{MASTER}\n{MASTER}\n")
    assert vpath.is_file() and cpath.is_file(), r
    assert not (vault.home / ".vault" / "vault.dat").exists(), vault.files()
    assert not (vault.home / ".vault" / "config.json").exists(), vault.files()
    r = session_args(vault, flags, add_input("alpha", "u", "l", "p"))
    assert "1 saved in the vault" in r.output, r
    r = session_args(vault, flags, "")
    assert "1 saved in the vault" in r.output, r
    # the default location still holds no vault: a plain run starts setup
    r = vault.run(f"{MASTER}\n{MASTER}\n")
    assert "1 saved in the vault" not in r.output, r


def test_custom_vault_path_only_keeps_default_config(vault, tmp_path):
    vpath = tmp_path / "only" / "v.dat"
    r = run_args(vault, ["-v", vpath], f"{MASTER}\n{MASTER}\n")
    assert vpath.is_file(), r
    assert (vault.home / ".vault" / "config.json").is_file(), vault.files()
    assert not (vault.home / ".vault" / "vault.dat").exists(), vault.files()
    r = session_args(vault, ["-v", vpath], add_input("alpha", "u", "l", "p"))
    assert "1 saved in the vault" in r.output, r


def test_custom_config_path_only_keeps_default_vault(vault, tmp_path):
    cpath = tmp_path / "only" / "c.json"
    r = run_args(vault, ["-c", cpath], f"{MASTER}\n{MASTER}\n")
    assert cpath.is_file(), r
    assert (vault.home / ".vault" / "vault.dat").is_file(), vault.files()
    assert not (vault.home / ".vault" / "config.json").exists(), vault.files()
    r = session_args(vault, ["-c", cpath], add_input("alpha", "u", "l", "p"))
    assert "1 saved in the vault" in r.output, r


def test_export_from_custom_paths(vault, tmp_path):
    flags = ["-v", tmp_path / "a" / "v.dat", "-c", tmp_path / "b" / "c.json"]
    run_args(vault, flags, f"{MASTER}\n{MASTER}\n")
    session_args(vault, flags, add_input("alpha", "https://a", "al", "pw1"))
    out = tmp_path / "e.json"
    data, r = export(vault, out, extra_args=flags)
    assert data == [rec("alpha", "https://a", "al", "pw1", "", "")], (data, r)


# ---------------------------------------------------------------- timeouts


@pytest.fixture
def pw_vault(ready_vault):
    r = ready_vault.session(add_input("alpha", "https://alpha.example.com", "alice", PW_ALPHA))
    assert "1 saved in the vault" in r.output, r
    return ready_vault


def _copy_session(vault, args):
    start = time.monotonic()
    r = session_args(vault, args, "s\nalpha\np\nb\n", timeout=90)
    return r, time.monotonic() - start


def test_clipboard_ttl_flag_applies_immediately(pw_vault):
    r, elapsed = _copy_session(pw_vault, ["-t", "1"])
    assert pw_vault.clipboard.writes()[:1] == [PW_ALPHA], r
    assert (pw_vault.clipboard.content() or "").strip() == "", r
    assert elapsed < 10, (elapsed, r)
    assert "Traceback" not in r.output, r


def test_clipboard_ttl_flag_persists_for_future_runs(pw_vault):
    r = session_args(pw_vault, ["-t", "1"], "")
    assert "1 saved in the vault" in r.output, r
    r, elapsed = _copy_session(pw_vault, [])
    assert (pw_vault.clipboard.content() or "").strip() == "", r
    assert elapsed < 10, (elapsed, r)


def test_hide_delay_flag_applies_and_persists(pw_vault):
    start = time.monotonic()
    r = session_args(pw_vault, ["-p", "15"], "s\nalpha\no\nb\n", timeout=90)
    assert time.monotonic() - start >= 14, r
    assert PW_ALPHA in r.output, r
    start = time.monotonic()
    r = pw_vault.session("s\nalpha\no\nb\n", timeout=90)
    assert time.monotonic() - start >= 14, r
    assert "Traceback" not in r.output, r


@pytest.mark.parametrize("flag", ["-t", "-p", "-a"])
def test_negative_timeouts_are_accepted(pw_vault, flag):
    r = session_args(pw_vault, [flag, "-5"], "", timeout=90)
    assert "1 saved in the vault" in r.output, r
    assert "Traceback" not in r.output, r
    assert "usage" not in r.output.lower(), r


@pytest.mark.parametrize("flag", ["-t", "-p", "-a"])
def test_timeout_flags_print_confirmation_and_continue(pw_vault, flag):
    r = session_args(pw_vault, [flag, "42"], "")
    assert "42" in r.output, r
    assert "1 saved in the vault" in r.output, r
    assert "Traceback" not in r.output, r


def test_auto_lock_flag_keeps_session_usable(pw_vault):
    r = session_args(pw_vault, ["-a", "600"], "s\nalpha\nb\n")
    assert "alice" in r.output, r
    assert "Traceback" not in r.output, r
