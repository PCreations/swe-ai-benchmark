"""Acceptance tests: command-line flags (timeouts, custom paths) and one-shot
JSON import / export modes."""
import json
import os
import re
import subprocess
import sys
import time

import pytest

from conftest import MASTER, PROGRAM, SAMPLE, TIMEOUT
from test_categories_edit import add_category, add_secret_cmd
from test_keyboard_features import Live, clip_text, fake_clip, wait_for  # noqa: F401

MENU = "saved in the vault"


def run_args(home, args, stdin_text, extra_env=None):
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env["TERM"] = "dumb"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    if extra_env:
        env.update(extra_env)
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), *[str(a) for a in args]],
        input=stdin_text, capture_output=True, text=True, env=env,
        cwd=str(home), timeout=TIMEOUT, start_new_session=True,
    )
    proc.all_output = proc.stdout + proc.stderr
    return proc


def export(runner, path, key=MASTER):
    r = run_args(runner.home, ["-x", path], f"{key}\n")
    assert "Traceback" not in r.all_output, r.all_output
    return r


def exported(runner, tmp_path, name="dump.json"):
    out = tmp_path / name
    if out.exists():
        out.unlink()
    r = export(runner, out)
    assert out.exists(), r.all_output
    return json.loads(out.read_text(encoding="utf-8"))


def write_json(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def rec(name, url="", login="", password="", notes="", category=""):
    return dict(name=name, url=url, login=login, password=password,
                notes=notes, category=category)


IMPORT_DATA = [
    rec("deltasite", "https://delta.example.com", "dave", "SecretPw-DELTA-111",
        "delta-note-1\ndelta-note-2", "ImportedCat"),
    rec("epsilonapp", "https://eps.example.com", "eve", "SecretPw-EPS-222", "", ""),
]


def import_run(runner, path, answers, key=MASTER, extra_args=()):
    r = run_args(runner.home, ["-i", path, *extra_args], f"{key}\n{answers}")
    assert "Traceback" not in r.all_output, r.all_output
    return r


def snapshot(runner):
    return {p.name: p.read_bytes() for p in runner.vault_dir.iterdir() if p.is_file()}


# ---------------------------------------------------------------- export


@pytest.fixture
def categorized(ready):
    add_category(ready, "WorkCat")
    add_category(ready, "HomeCat")
    cmds = add_secret_cmd("2", **SAMPLE[0])
    cmds += add_secret_cmd("", **SAMPLE[1])
    cmds += add_secret_cmd("1", **SAMPLE[2])
    r = ready.session(cmds + "q\n")
    assert r.returncode == 0, r.all_output
    return ready


def test_export_writes_all_secrets_in_id_order(categorized, tmp_path):
    out = tmp_path / "export.json"
    r = export(categorized, out)
    assert out.exists(), r.all_output
    data = json.loads(out.read_text(encoding="utf-8"))
    assert isinstance(data, list)
    assert [d["name"] for d in data] == ["alphamail", "betabank", "gammashop"]
    first = data[0]
    assert first["url"] == "https://mail.example.com"
    assert first["login"] == "alice"
    assert first["password"] == "SecretPw-ALPHA-777"
    assert first["notes"] == "recovery-code-ALPHA\nsecond-note-ALPHA"
    assert first["category"] == "HomeCat"
    assert data[1]["category"] == ""
    assert data[1]["password"] == "SecretPw-BETA-888"
    assert data[2]["category"] == "WorkCat"
    assert data[2]["notes"] == ""
    for d in data:
        assert set(d) >= {"name", "url", "login", "password", "notes", "category"}


def test_export_prints_path_and_exits_without_menu(populated, tmp_path):
    out = tmp_path / "export.json"
    r = export(populated, out)
    assert str(out) in r.all_output
    assert MENU not in r.stdout
    assert r.returncode == 0, r.all_output


def test_export_prompts_for_master_key(populated, tmp_path):
    out = tmp_path / "export.json"
    r = export(populated, out)
    assert "master key" in r.all_output.lower()


def test_export_wrong_key_writes_nothing(populated, tmp_path):
    out = tmp_path / "export.json"
    r = run_args(populated.home, ["-x", out], "wrongkey1\nwrongkey2\nwrongkey3\n")
    assert not out.exists()
    assert "wrong master key" in r.all_output.lower()
    assert MENU not in r.stdout


def test_export_empty_vault_is_empty_array(ready, tmp_path):
    assert exported(ready, tmp_path) == []


def test_export_explicit_json_format(populated, tmp_path):
    out = tmp_path / "export.json"
    r = run_args(populated.home, ["-x", out, "-f", "json"], f"{MASTER}\n")
    assert out.exists(), r.all_output
    assert len(json.loads(out.read_text(encoding="utf-8"))) == 3


def test_export_unsupported_format_errors(populated, tmp_path):
    out = tmp_path / "export.xml"
    r = run_args(populated.home, ["-x", out, "-f", "xml"], f"{MASTER}\n")
    assert not out.exists()
    assert "error" in r.all_output.lower()
    assert MENU not in r.stdout


def test_format_flag_ignored_without_import_export(ready):
    r = run_args(ready.home, ["-f", "xml"], f"{MASTER}\nq\n")
    assert MENU in r.stdout, r.all_output
    assert "Goodbye" in r.stdout


# ---------------------------------------------------------------- import


def test_import_full_flow(ready, tmp_path):
    src = write_json(tmp_path / "in.json", IMPORT_DATA)
    r = import_run(ready, src, "y\n")
    out = r.all_output
    assert re.search(r"(?i)back\s*-?\s*up", out), out
    assert "y / n" in out
    for col in ("Name", "URL", "Login", "Category"):
        assert col in out
    assert "deltasite" in out and "epsilonapp" in out
    assert "2 items have been imported." in out
    assert MENU not in r.stdout
    data = exported(ready, tmp_path)
    assert data == IMPORT_DATA


def test_import_warning_before_master_key(ready, tmp_path):
    src = write_json(tmp_path / "in.json", IMPORT_DATA)
    r = import_run(ready, src, "n\n")
    out = r.all_output
    m = re.search(r"(?i)back\s*-?\s*up", out)
    assert m, out
    assert m.start() < out.lower().find("master key")


def test_import_preview_shown_before_prompt(ready, tmp_path):
    src = write_json(tmp_path / "in.json", IMPORT_DATA)
    r = import_run(ready, src, "n\n")
    out = r.stdout
    header = next((l for l in out.splitlines()
                   if all(c in l for c in ("Name", "URL", "Login", "Category"))), None)
    assert header is not None, out
    assert out.find(header) < out.find("y / n")
    assert out.find("https://delta.example.com") < out.find("y / n")
    assert "SecretPw-DELTA-111" not in out


def test_import_answer_n_changes_nothing(populated, tmp_path):
    before = snapshot(populated)
    src = write_json(tmp_path / "in.json", IMPORT_DATA)
    r = import_run(populated, src, "n\n")
    assert "items have been imported" not in r.all_output
    assert MENU not in r.stdout
    assert snapshot(populated) == before


def test_import_empty_answer_is_no(populated, tmp_path):
    before = snapshot(populated)
    src = write_json(tmp_path / "in.json", IMPORT_DATA)
    r = import_run(populated, src, "\n")
    assert "items have been imported" not in r.all_output
    assert snapshot(populated) == before


def test_import_invalid_answer_reprompts(ready, tmp_path):
    src = write_json(tmp_path / "in.json", IMPORT_DATA)
    r = import_run(ready, src, "maybe\nyes\ny\n")
    assert r.stdout.count("y / n") >= 3, r.stdout
    assert "2 items have been imported." in r.all_output
    assert len(exported(ready, tmp_path)) == 2


def test_import_appends_to_existing_secrets(populated, tmp_path):
    src = write_json(tmp_path / "in.json", IMPORT_DATA)
    import_run(populated, src, "y\n")
    data = exported(populated, tmp_path)
    assert [d["name"] for d in data] == [
        "alphamail", "betabank", "gammashop", "deltasite", "epsilonapp"]
    r = populated.session("q\n")
    assert "5 saved in the vault" in r.stdout


def test_import_reuses_existing_category(ready, tmp_path):
    add_category(ready, "WorkCat")
    src = write_json(tmp_path / "in.json", [
        rec("one", category="WorkCat"), rec("two", category="NewCat"),
        rec("three", category="NewCat"), rec("four")])
    r = import_run(ready, src, "y\n")
    assert "4 items have been imported." in r.all_output
    cats = ready.session("cat\n").stdout
    assert len([l for l in cats.splitlines() if re.search(r"\bWorkCat\b", l)]) == 1, cats
    assert len([l for l in cats.splitlines() if re.search(r"\bNewCat\b", l)]) == 1, cats
    data = exported(ready, tmp_path)
    assert [(d["name"], d["category"]) for d in data] == [
        ("one", "WorkCat"), ("two", "NewCat"), ("three", "NewCat"), ("four", "")]


def test_import_non_object_element_rejected(populated, tmp_path):
    before = snapshot(populated)
    src = write_json(tmp_path / "in.json", [IMPORT_DATA[0], "not-an-object", 42])
    r = import_run(populated, src, "y\n")
    assert "items have been imported" not in r.all_output
    assert MENU not in r.stdout
    assert snapshot(populated) == before


def test_import_missing_file_errors_with_path(populated, tmp_path):
    before = snapshot(populated)
    src = tmp_path / "does-not-exist.json"
    r = import_run(populated, src, "y\n")
    assert str(src) in r.all_output
    assert "error" in r.all_output.lower()
    assert "items have been imported" not in r.all_output
    assert MENU not in r.stdout
    assert snapshot(populated) == before


def test_import_invalid_json_changes_nothing(populated, tmp_path):
    before = snapshot(populated)
    src = tmp_path / "bad.json"
    src.write_text('[{"name": "x", ', encoding="utf-8")
    r = import_run(populated, src, "y\n")
    assert "items have been imported" not in r.all_output
    assert MENU not in r.stdout
    assert snapshot(populated) == before


def test_import_unsupported_format_errors(populated, tmp_path):
    before = snapshot(populated)
    src = write_json(tmp_path / "in.json", IMPORT_DATA)
    r = import_run(populated, src, "y\n", extra_args=("-f", "csv"))
    assert "error" in r.all_output.lower()
    assert "items have been imported" not in r.all_output
    assert MENU not in r.stdout
    assert snapshot(populated) == before


def test_export_import_roundtrip(categorized, tmp_path):
    data = exported(categorized, tmp_path, "first.json")
    other_home = tmp_path / "other"
    other_home.mkdir()
    from conftest import Runner
    other = Runner(other_home)
    other.setup()
    src = write_json(tmp_path / "copy.json", data)
    r = import_run(other, src, "y\n")
    assert "3 items have been imported." in r.all_output
    assert exported(other, tmp_path, "second.json") == data


# ---------------------------------------------------------------- custom paths


def test_custom_vault_and_config_paths(runner, tmp_path):
    vault = tmp_path / "a" / "b" / "my.vault"
    conf = tmp_path / "c" / "d" / "my.json"
    args = ["-v", vault, "-c", conf]
    r = run_args(runner.home, args, f"{MASTER}\n{MASTER}\n{MASTER}\nq\n")
    assert vault.is_file(), r.all_output
    assert conf.is_file(), r.all_output
    assert not (runner.vault_dir / "vault.dat").exists()
    assert not (runner.vault_dir / "config.json").exists()
    salt = json.loads(conf.read_text())["salt"]
    assert salt in r.stdout
    # Reuse: unlock the custom vault and add a secret.
    from conftest import add_cmd
    r = run_args(runner.home, args, f"{MASTER}\n" + add_cmd(**SAMPLE[0]) + "q\n")
    assert "Welcome" not in r.stdout, r.all_output
    r = run_args(runner.home, args, f"{MASTER}\nq\n")
    assert "1 saved in the vault" in r.stdout, r.all_output


def test_custom_paths_apply_only_to_that_run(runner, tmp_path):
    vault = tmp_path / "x" / "v.dat"
    conf = tmp_path / "x" / "c.json"
    run_args(runner.home, ["-v", vault, "-c", conf], f"{MASTER}\n{MASTER}\n{MASTER}\nq\n")
    assert vault.is_file() and conf.is_file()
    r = runner.run(f"{MASTER}\n{MASTER}\n{MASTER}\nq\n")
    assert "Welcome" in r.stdout  # default location has no vault yet
    assert (runner.vault_dir / "vault.dat").exists()


def test_custom_vault_only_keeps_default_config(runner, tmp_path):
    vault = tmp_path / "only" / "deep" / "v.dat"
    r = run_args(runner.home, ["-v", vault], f"{MASTER}\n{MASTER}\n{MASTER}\nq\n")
    assert vault.is_file(), r.all_output
    assert (runner.vault_dir / "config.json").is_file()
    assert not (runner.vault_dir / "vault.dat").exists()


def test_custom_config_only_keeps_default_vault(runner, tmp_path):
    conf = tmp_path / "only" / "deep" / "c.json"
    r = run_args(runner.home, ["-c", conf], f"{MASTER}\n{MASTER}\n{MASTER}\nq\n")
    assert conf.is_file(), r.all_output
    assert (runner.vault_dir / "vault.dat").is_file()
    assert not (runner.vault_dir / "config.json").exists()


def test_export_with_custom_paths(runner, tmp_path):
    vault = tmp_path / "cv" / "v.dat"
    conf = tmp_path / "cv" / "c.json"
    args = ["-v", vault, "-c", conf]
    from conftest import add_cmd
    run_args(runner.home, args, f"{MASTER}\n{MASTER}\n{MASTER}\n"
             + add_cmd(**SAMPLE[1]) + "q\n")
    out = tmp_path / "e.json"
    r = run_args(runner.home, [*args, "-x", out], f"{MASTER}\n")
    assert out.exists(), r.all_output
    assert [d["name"] for d in json.loads(out.read_text())] == ["betabank"]


# ---------------------------------------------------------------- timeouts


@pytest.mark.parametrize("flag,value", [("-t", "37"), ("-p", "43"), ("-a", "1234")])
def test_ttl_flag_prints_confirmation(ready, flag, value):
    r = run_args(ready.home, [flag, value], f"{MASTER}\nq\n")
    assert "Traceback" not in r.all_output
    before_menu = r.stdout.split(MENU)[0]
    assert value in before_menu, r.all_output
    assert MENU in r.stdout


@pytest.mark.parametrize("flag", ["-t", "-p", "-a"])
def test_negative_ttl_accepted(ready, flag):
    r = run_args(ready.home, [flag, "-3"], f"{MASTER}\nq\n")
    assert "Traceback" not in r.all_output
    assert "-3" in r.stdout.split(MENU)[0], r.all_output
    assert MENU in r.stdout
    assert "Goodbye" in r.stdout


def timed_show(home, args=()):
    start = time.monotonic()
    r = run_args(home, list(args), f"{MASTER}\ns\nalphamail\no\nb\nq\n")
    elapsed = time.monotonic() - start
    assert "SecretPw-ALPHA-777" in r.stdout, r.all_output
    assert re.search(r"\*{3,}", r.stdout.split("SecretPw-ALPHA-777", 1)[1])
    return elapsed


def test_hide_delay_flag_immediate_and_persistent(populated):
    assert timed_show(populated.home, ["-p", "8"]) >= 7.5
    assert timed_show(populated.home) >= 7.5  # persisted for future runs


def test_hide_delay_zero_persists(populated):
    assert timed_show(populated.home, ["-p", "0"]) < 4
    assert timed_show(populated.home) < 4


def test_clipboard_ttl_flag_immediate_and_persistent(populated, fake_clip):
    clip, env = fake_clip
    for args in (["-t", "2"], []):
        live = _live_with_args(populated.home, env, args)
        live.send(f"{MASTER}\ns\ngammashop\n")
        live.expect("show password")
        live.send("p\n")
        live.expect(r"(?i)copied")
        start = time.monotonic()
        assert wait_for(lambda: clip_text(clip) == "SecretPw-GAMMA-999", 5)
        assert wait_for(lambda: clip_text(clip) == "", 8), clip_text(clip)
        assert time.monotonic() - start < 8
        live.expect("show password", timeout=10)
        assert live.finish("b\nq\n") == 0, live.text


def _live_with_args(home, env, args):
    import threading
    from test_keyboard_features import _restore_sigint, base_env
    live = Live.__new__(Live)
    live.proc = subprocess.Popen(
        [sys.executable, str(PROGRAM), *args],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        env=base_env(home, env), cwd=str(home),
        start_new_session=True, preexec_fn=_restore_sigint,
    )
    live.buf = b""
    live.pos = 0
    live.lock = threading.Lock()
    live.thread = threading.Thread(target=live._reader, daemon=True)
    live.thread.start()
    return live
