"""Acceptance tests for command-line flags and JSON import/export (checkpoint 4).

Contract chosen for unspecified details:
  * Flags are passed on the command line (``python pwd_manager.py -x out.json``).
  * The one-shot import/export modes never show the main menu (whose prompt
    advertises "[cat] categories").
  * Imported secrets get new IDs in the order they appear in the file, so an
    export after an import lists them after the already existing secrets.
  * Settings set with -t / -p / -a are remembered for later runs that do not
    pass the flag.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import MASTER, PROGRAM, TIMEOUT, out_of, saved_count
from interact import FakeClipboard, base_env

MENU_MARK = "[cat] categories"
YN = re.compile(r"\[\s*y\s*/\s*n\s*\]", re.I)


def run(home: Path, args, stdin: str, env=None, timeout=TIMEOUT):
    if env is None:
        env = base_env(home)
    try:
        return subprocess.run(
            [sys.executable, str(PROGRAM), *[str(a) for a in args]],
            input=stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            cwd=str(home),
            timeout=timeout,
            start_new_session=True,
        )
    except subprocess.TimeoutExpired as exc:  # pragma: no cover
        out = exc.stdout or b""
        if isinstance(out, bytes):
            out = out.decode("utf-8", "replace")
        pytest.fail(f"program timed out; output so far:\n{out[-3000:]}")


def add_cat(name):
    return f"cat\na\n{name}\nb\n"


def add_secret(name, url="u.example", login="lg", pw="pw", notes=(), category=None):
    lines = ["a"]
    if category is not None:
        lines.append(category)
    lines += [name, url, login, pw, *notes, ""]
    return "\n".join(lines) + "\n"


def export(vault, path=None, extra=()):
    path = path or (vault.home / "export_check.json")
    if path.exists():
        path.unlink()
    res = run(vault.home, [*extra, "-x", path], f"{MASTER}\n")
    assert path.exists(), out_of(res)
    return json.loads(path.read_text(encoding="utf-8")), res


def write_json(path: Path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def record(name, url="", login="", password="", notes="", category=""):
    return dict(name=name, url=url, login=login, password=password,
                notes=notes, category=category)


def count(vault):
    res = vault.session("q\n")
    counts = saved_count(out_of(res))
    assert counts, out_of(res)
    return counts[-1]


def snapshot(vault):
    return {p: p.read_bytes() for p in vault.vault_files()}


@pytest.fixture
def populated(vault):
    stdin = (add_cat("Work")
             + add_secret("alpha", "https://a.example", "a.user", "Alpha-Pw-1",
                          notes=("line one", "line two"), category="1")
             # A category exists now, so the add flow asks for a category
             # ID first; answer it with Enter (uncategorized).
             + add_secret("beta", "b.example", "b.user", "Beta-Pw-2", category="")
             + "q\n")
    res = vault.session(stdin)
    assert res.returncode == 0, out_of(res)
    assert count(vault) == 2
    return vault


# ------------------------------------------------------------------ export

def test_export_writes_all_secrets_and_exits(populated):
    out_file = populated.home / "out" / "export.json"
    out_file.parent.mkdir()
    res = run(populated.home, ["-x", out_file], f"{MASTER}\n")
    out = out_of(res)
    assert out_file.exists(), out
    assert str(out_file) in out or "export.json" in out
    assert MENU_MARK not in out
    data = json.loads(out_file.read_text(encoding="utf-8"))
    assert isinstance(data, list)
    assert len(data) == 2
    keys = {"name", "url", "login", "password", "notes", "category"}
    for obj in data:
        assert keys <= set(obj)
    assert data[0]["name"] == "alpha"
    assert data[0]["url"] == "https://a.example"
    assert data[0]["login"] == "a.user"
    assert data[0]["password"] == "Alpha-Pw-1"
    assert "line one" in data[0]["notes"] and "line two" in data[0]["notes"]
    assert data[0]["category"] == "Work"
    assert data[1]["name"] == "beta"
    assert data[1]["password"] == "Beta-Pw-2"
    assert data[1]["category"] == ""


def test_export_confirmation_includes_path(populated):
    out_file = populated.home / "my_export_file.json"
    res = run(populated.home, ["-x", out_file], f"{MASTER}\n")
    out = out_of(res)
    assert out_file.exists(), out
    assert "my_export_file.json" in out


def test_export_requires_master_key(populated):
    out_file = populated.home / "bad.json"
    res = run(populated.home, ["-x", out_file], "wrongkey1\nwrongkey2\nwrongkey3\n")
    out = out_of(res)
    assert "Master key" in out
    assert not out_file.exists() or "Alpha-Pw-1" not in out_file.read_text(encoding="utf-8")
    assert MENU_MARK not in out


def test_export_order_by_id(vault):
    stdin = "".join(add_secret(n, pw=f"{n}-pw") for n in ("zeta", "mid", "aaa")) + "q\n"
    vault.session(stdin)
    data, _ = export(vault)
    assert [d["name"] for d in data] == ["zeta", "mid", "aaa"]


def test_export_empty_vault(vault):
    data, res = export(vault)
    assert data == []
    assert MENU_MARK not in out_of(res)


def test_export_with_explicit_json_format(populated):
    data, res = export(populated, extra=("-f", "json"))
    assert len(data) == 2


def test_unsupported_format_with_export_errors(populated):
    out_file = populated.home / "x.json"
    res = run(populated.home, ["-f", "xml", "-x", out_file], f"{MASTER}\n")
    out = out_of(res)
    assert not out_file.exists()
    assert MENU_MARK not in out
    assert "xml" in out or "format" in out.lower()


def test_unsupported_format_with_import_errors(populated):
    src = write_json(populated.home / "in.json", [record("newone")])
    before = snapshot(populated)
    res = run(populated.home, ["-f", "csv", "-i", src], f"{MASTER}\ny\n")
    out = out_of(res)
    assert MENU_MARK not in out
    assert "items have been imported" not in out
    assert snapshot(populated) == before


def test_format_ignored_without_import_or_export(populated):
    res = run(populated.home, ["-f", "xml"], f"{MASTER}\nq\n")
    out = out_of(res)
    assert res.returncode == 0, out
    assert MENU_MARK in out
    assert 2 in saved_count(out)


# ------------------------------------------------------------------ import

def test_import_preview_confirm_and_import(populated):
    src = write_json(populated.home / "in.json", [
        record("gamma", "g.example", "g.user", "Gamma-Pw-3", "g notes", "Work"),
        record("delta", "d.example", "d.user", "Delta-Pw-4", "", "Personal"),
        record("epsilon", "e.example", "e.user", "Eps-Pw-5", "", ""),
    ])
    res = run(populated.home, ["-i", src], f"{MASTER}\ny\n")
    out = out_of(res)
    assert "back up" in out.lower() or "backup" in out.lower()
    for col in ("Name", "URL", "Login", "Category"):
        assert col in out
    for val in ("gamma", "g.example", "g.user", "delta", "Personal", "epsilon"):
        assert val in out
    assert YN.search(out), out
    assert "3 items have been imported." in out
    assert MENU_MARK not in out
    assert count(populated) == 5
    data, _ = export(populated)
    by_name = {d["name"]: d for d in data}
    assert [d["name"] for d in data] == ["alpha", "beta", "gamma", "delta", "epsilon"]
    assert by_name["gamma"]["password"] == "Gamma-Pw-3"
    assert by_name["gamma"]["notes"] == "g notes"
    assert by_name["gamma"]["category"] == "Work"
    assert by_name["delta"]["category"] == "Personal"
    assert by_name["epsilon"]["category"] == ""


def test_import_reuses_and_creates_categories_once(populated):
    src = write_json(populated.home / "in.json", [
        record("one", category="Work"),
        record("two", category="Personal"),
        record("three", category="Personal"),
    ])
    res = run(populated.home, ["-i", src], f"{MASTER}\ny\n")
    assert "3 items have been imported." in out_of(res)
    out = out_of(populated.session("cat\nb\nq\n"))
    rows = [ln for ln in out.splitlines() if "|" in ln]
    assert len([ln for ln in rows if re.search(r"\bWork\b", ln)]) == 1, out
    assert len([ln for ln in rows if re.search(r"\bPersonal\b", ln)]) == 1, out


def test_import_preview_shows_preview_before_prompt(populated):
    src = write_json(populated.home / "in.json", [record("previewme", "p.example", "p.login")])
    res = run(populated.home, ["-i", src], f"{MASTER}\nn\n")
    out = out_of(res)
    m = YN.search(out)
    assert m, out
    assert out.index("previewme") < m.start()
    assert out.lower().find("back") < out.index("previewme")


@pytest.mark.parametrize("answer", ["n\n", "\n"])
def test_import_declined_changes_nothing(populated, answer):
    src = write_json(populated.home / "in.json", [record("nope", password="x")])
    before = snapshot(populated)
    res = run(populated.home, ["-i", src], f"{MASTER}\n{answer}")
    out = out_of(res)
    assert "items have been imported" not in out
    assert MENU_MARK not in out
    assert snapshot(populated) == before
    assert count(populated) == 2


def test_import_reprompts_on_other_answer(populated):
    src = write_json(populated.home / "in.json", [record("maybe", password="x")])
    res = run(populated.home, ["-i", src], f"{MASTER}\nmaybe\nyes\ny\n")
    out = out_of(res)
    assert len(YN.findall(out)) >= 3, out
    assert "1 items have been imported." in out
    assert count(populated) == 3


def test_import_into_empty_vault(vault):
    src = write_json(vault.home / "in.json", [record("solo", "s.example", "s.u", "Solo-Pw", "n1")])
    res = run(vault.home, ["-i", src], f"{MASTER}\ny\n")
    assert "1 items have been imported." in out_of(res)
    data, _ = export(vault)
    assert data == [dict(name="solo", url="s.example", login="s.u", password="Solo-Pw",
                         notes="n1", category="")]


def test_import_export_roundtrip(populated, tmp_path):
    data, _ = export(populated)
    other = tmp_path / "other"
    other.mkdir()
    from conftest import Runner
    r = Runner(other)
    r.setup()
    src = write_json(other / "in.json", data)
    res = run(other, ["-i", src], f"{MASTER}\ny\n")
    assert "2 items have been imported." in out_of(res)
    again, _ = export(r)
    assert [{k: d[k] for k in ("name", "url", "login", "password", "notes", "category")}
            for d in again] == \
        [{k: d[k] for k in ("name", "url", "login", "password", "notes", "category")}
         for d in data]


def test_import_rejects_non_object_elements(populated):
    src = write_json(populated.home / "in.json", [record("ok1"), "not an object", 5])
    before = snapshot(populated)
    res = run(populated.home, ["-i", src], f"{MASTER}\ny\n")
    out = out_of(res)
    assert "items have been imported" not in out
    assert MENU_MARK not in out
    assert snapshot(populated) == before
    assert count(populated) == 2


def test_import_missing_file(populated):
    missing = populated.home / "does_not_exist_file.json"
    before = snapshot(populated)
    res = run(populated.home, ["-i", missing], f"{MASTER}\ny\n")
    out = out_of(res)
    assert "does_not_exist_file.json" in out
    assert "items have been imported" not in out
    assert MENU_MARK not in out
    assert snapshot(populated) == before


def test_import_invalid_json(populated):
    src = populated.home / "broken.json"
    src.write_text('[{"name": "x", ', encoding="utf-8")
    before = snapshot(populated)
    res = run(populated.home, ["-i", src], f"{MASTER}\ny\n")
    out = out_of(res)
    assert "items have been imported" not in out
    assert MENU_MARK not in out
    assert snapshot(populated) == before
    assert count(populated) == 2


# ------------------------------------------------------------------ custom paths

def test_custom_vault_and_config_paths(runner):
    home = runner.home
    vpath = home / "custom" / "deep" / "my.vault"
    cpath = home / "conf" / "nested" / "my.json"
    res = run(home, ["-v", vpath, "-c", cpath], f"{MASTER}\n{MASTER}\n{MASTER}\nq\n")
    assert vpath.is_file(), out_of(res)
    assert cpath.is_file(), out_of(res)
    assert not (home / ".vault" / "vault.dat").exists()
    assert not (home / ".vault" / "config.json").exists()
    res = run(home, ["-v", vpath, "-c", cpath],
              f"{MASTER}\n" + add_secret("custom1", pw="C-Pw") + "q\n")
    assert res.returncode == 0, out_of(res)
    res = run(home, ["-v", vpath, "-c", cpath], f"{MASTER}\nq\n")
    assert 1 in saved_count(out_of(res)), out_of(res)
    # The default vault is untouched: a plain run starts setup instead.
    assert not (home / ".vault" / "vault.dat").exists()


def test_custom_vault_path_only_keeps_default_config(runner):
    home = runner.home
    vpath = home / "only_v" / "sub" / "payload.bin"
    res = run(home, ["-v", vpath], f"{MASTER}\n{MASTER}\n{MASTER}\nq\n")
    assert vpath.is_file(), out_of(res)
    assert (home / ".vault" / "config.json").is_file()
    assert not (home / ".vault" / "vault.dat").exists()
    res = run(home, ["-v", vpath], f"{MASTER}\nq\n")
    assert res.returncode == 0
    assert 0 in saved_count(out_of(res)), out_of(res)


def test_custom_config_path_only_keeps_default_vault(runner):
    home = runner.home
    cpath = home / "only_c" / "sub" / "settings.json"
    res = run(home, ["-c", cpath], f"{MASTER}\n{MASTER}\n{MASTER}\nq\n")
    assert cpath.is_file(), out_of(res)
    assert (home / ".vault" / "vault.dat").is_file()
    assert not (home / ".vault" / "config.json").exists()
    res = run(home, ["-c", cpath], f"{MASTER}\nq\n")
    assert 0 in saved_count(out_of(res)), out_of(res)


def test_export_import_with_custom_paths(runner):
    home = runner.home
    vpath = home / "cv" / "v.dat"
    cpath = home / "cc" / "c.json"
    run(home, ["-v", vpath, "-c", cpath], f"{MASTER}\n{MASTER}\n{MASTER}\nq\n")
    src = write_json(home / "in.json", [record("cp1", password="P1")])
    res = run(home, ["-v", vpath, "-c", cpath, "-i", src], f"{MASTER}\ny\n")
    assert "1 items have been imported." in out_of(res)
    out_file = home / "exp.json"
    run(home, ["-v", vpath, "-c", cpath, "-x", out_file], f"{MASTER}\n")
    data = json.loads(out_file.read_text(encoding="utf-8"))
    assert [d["name"] for d in data] == ["cp1"]
    assert not (home / ".vault" / "vault.dat").exists()


# ------------------------------------------------------------------ TTL flags

def copy_session(vault, clip, args):
    env = clip.env(base_env(vault.home))
    return run(vault.home, args, f"{MASTER}\ns\nttlsite\np\nb\nq\n", env=env)


@pytest.fixture
def clip(tmp_path):
    return FakeClipboard(tmp_path / "clip")


def test_clipboard_ttl_flag_applies_now_and_later(vault, clip):
    vault.session(add_secret("ttlsite", pw="Ttl-Pw-1") + "q\n")
    res = copy_session(vault, clip, ["-t", "2"])
    out = out_of(res)
    assert res.returncode == 0, out
    assert re.search(r"\b2\b", out)
    assert "Clearing the clipboard in 2 s" in out
    assert "in 15 s" not in out
    assert "in 3 s" not in out
    assert clip.get() == ""
    # Future run without the flag keeps the setting.
    res = copy_session(vault, clip, [])
    out = out_of(res)
    assert "Clearing the clipboard in 2 s" in out
    assert "in 15 s" not in out
    assert "in 3 s" not in out


def test_clipboard_ttl_default_is_15(vault, clip):
    vault.session(add_secret("ttlsite", pw="Ttl-Pw-1") + "q\n")
    env = clip.env(base_env(vault.home))
    live_in = f"{MASTER}\ns\nttlsite\np\n"
    proc = subprocess.Popen([sys.executable, str(PROGRAM)], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            env=env, cwd=str(vault.home), start_new_session=True)
    try:
        proc.stdin.write(live_in.encode())
        proc.stdin.close()
        import time
        buf = b""
        deadline = time.monotonic() + 30
        os.set_blocking(proc.stdout.fileno(), False)
        while time.monotonic() < deadline and b"Ctrl-C" not in buf:
            try:
                chunk = os.read(proc.stdout.fileno(), 4096)
            except BlockingIOError:
                chunk = None
            if chunk:
                buf += chunk
            elif chunk == b"":
                break
            else:
                time.sleep(0.05)
        assert b"Clearing the clipboard in 15 s" in buf, buf.decode("utf-8", "replace")
    finally:
        proc.kill()
        proc.wait(5)


def test_negative_clipboard_ttl_accepted(vault, clip):
    vault.session(add_secret("ttlsite", pw="Ttl-Pw-1") + "q\n")
    res = copy_session(vault, clip, ["-t", "-3"])
    out = out_of(res)
    assert res.returncode == 0, out
    assert "-3" in out
    assert MENU_MARK in out
    assert "in 15 s" not in out


@pytest.mark.parametrize("flag,value", [("-p", "3"), ("-a", "1234"), ("-p", "-2"), ("-a", "-7")])
def test_other_ttl_flags_print_confirmation_and_continue(vault, flag, value):
    res = run(vault.home, [flag, value], f"{MASTER}\nq\n")
    out = out_of(res)
    assert res.returncode == 0, out
    assert value in out
    assert MENU_MARK in out
    assert 0 in saved_count(out)


def test_ttl_flag_with_export_still_exports(populated):
    out_file = populated.home / "e.json"
    res = run(populated.home, ["-t", "4", "-x", out_file], f"{MASTER}\n")
    assert out_file.exists(), out_of(res)
    assert len(json.loads(out_file.read_text(encoding="utf-8"))) == 2
