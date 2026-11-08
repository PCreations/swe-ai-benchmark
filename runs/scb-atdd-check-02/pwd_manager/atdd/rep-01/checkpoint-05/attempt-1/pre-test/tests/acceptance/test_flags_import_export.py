"""Acceptance tests: command-line flags, custom paths, JSON import/export (checkpoint 4)."""
import json
import re
import subprocess
import sys
import threading
import time

import pytest

from conftest import MASTER, PROGRAM, Result, strip_ansi
from kbd_helpers import Clipboard, base_env, clip_env

YN_RE = re.compile(r"\[\s*y\s*/\s*n\s*\]", re.IGNORECASE)
BACKUP_RE = re.compile(r"back\s*-?\s*up", re.IGNORECASE)
ERR_RE = re.compile(
    r"error|unsupported|not supported|invalid|unknown|cannot|can't|could not|unable|failed",
    re.IGNORECASE,
)
MENU_MARK = "saved in the vault"
IMPORTED_RE = re.compile(r"(\d+) items have been imported\.")


# ---------------------------------------------------------------- helpers


def run_args(v, args, lines, env=None, timeout=60):
    data = "".join(line + "\n" for line in lines)
    proc = subprocess.run(
        [sys.executable, str(PROGRAM)] + list(args),
        input=data, capture_output=True, text=True, encoding="utf-8",
        errors="replace", cwd=str(v.home), env=env or base_env(v.home),
        timeout=timeout, start_new_session=True,
    )
    return Result(proc)


class LiveArgs:
    """Interactive pipe session with command-line arguments."""

    def __init__(self, home, env, args):
        self.proc = subprocess.Popen(
            [sys.executable, str(PROGRAM)] + list(args),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            cwd=str(home), env=env, start_new_session=True,
        )
        self.buf = bytearray()
        self.lock = threading.Lock()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        while True:
            chunk = self.proc.stdout.read1(4096)
            if not chunk:
                return
            with self.lock:
                self.buf += chunk

    @property
    def text(self):
        with self.lock:
            return strip_ansi(self.buf.decode("utf-8", "replace"))

    def send(self, *lines):
        for line in lines:
            self.proc.stdin.write((line + "\n").encode("utf-8"))
        self.proc.stdin.flush()

    def expect(self, pattern, start=0, timeout=20):
        rx = re.compile(pattern, re.IGNORECASE)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            m = rx.search(self.text, start)
            if m:
                return m
            time.sleep(0.05)
        raise AssertionError(f"timeout waiting for {pattern!r} in:\n{self.text}")

    def finish(self, *lines, timeout=40):
        try:
            if lines:
                self.send(*lines)
            self.proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass
        self.proc.wait(timeout=timeout)
        self.reader.join(timeout=5)
        return self.proc.returncode

    def kill(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()


def wait_clip(clip, expected, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if clip.read() == expected:
            return True
        time.sleep(0.05)
    return clip.read() == expected


def add_category(v, name):
    return v.session(["cat", "a", name, "b", "q"])


def add_secret(v, cat, name, url, login, password, notes=()):
    return v.session(["a", cat, name, url, login, password] + list(notes) + ["", "q"])


def write_json(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def export(v, path, extra_args=()):
    r = run_args(v, ["-x", str(path)] + list(extra_args), [MASTER])
    return r


def exported(v, tmp_path, name="check-export.json"):
    out = tmp_path / name
    r = export(v, out)
    assert out.is_file(), r.all
    return json.loads(out.read_text(encoding="utf-8"))


def category_lines(v, name):
    r = v.session(["cat", "b", "q"])
    return [l for l in r.out.splitlines() if name in l]


RECORDS = [
    {"name": "Imported1", "url": "https://one.example", "login": "uone",
     "password": "pw-one-1", "notes": "line a\nline b", "category": "Work"},
    {"name": "Imported2", "url": "https://two.example", "login": "utwo",
     "password": "pw-two-2", "notes": "", "category": "NewCat"},
    {"name": "Imported3", "url": "https://three.example", "login": "uthree",
     "password": "pw-three-3", "notes": "n3", "category": ""},
    {"name": "Imported4", "url": "https://four.example", "login": "ufour",
     "password": "pw-four-4", "notes": "n4", "category": "NewCat"},
]


@pytest.fixture
def exp_vault(ready_vault):
    v = ready_vault
    add_category(v, "Work")
    add_category(v, "Home")
    add_secret(v, "1", "GitHub", "https://github.com", "alice", "pw-gh-1",
               ["first line", "second line"])
    add_secret(v, "", "NoCat", "https://nocat.example", "bob", "pw-nc-2", ["nc"])
    add_secret(v, "2", "Bank", "https://bank.example", "carol", "pw-bank-3")
    return v


@pytest.fixture
def imp_vault(ready_vault):
    v = ready_vault
    add_category(v, "Work")
    add_secret(v, "1", "Existing", "https://existing.example", "zed", "pw-ex-0", ["ex"])
    return v


# ---------------------------------------------------------------- export


def test_export_writes_all_secrets_in_id_order(exp_vault, tmp_path):
    out = tmp_path / "export.json"
    r = export(exp_vault, out)
    assert r.returncode == 0, r.all
    assert "Traceback" not in r.all
    data = json.loads(out.read_text(encoding="utf-8"))
    assert isinstance(data, list)
    assert [d["name"] for d in data] == ["GitHub", "NoCat", "Bank"]
    for d in data:
        for key in ("name", "url", "login", "password", "notes", "category"):
            assert key in d, d
    gh, nc, bank = data
    assert gh["url"] == "https://github.com"
    assert gh["login"] == "alice"
    assert gh["password"] == "pw-gh-1"
    assert gh["notes"] == "first line\nsecond line"
    assert gh["category"] == "Work"
    assert nc["category"] == ""
    assert nc["password"] == "pw-nc-2"
    assert bank["category"] == "Home"
    assert bank["notes"] == ""


def test_export_prompts_master_key_and_confirms_path(exp_vault, tmp_path):
    out = tmp_path / "confirm-export.json"
    r = export(exp_vault, out)
    assert "master key" in r.out.lower()
    assert str(out) in r.out or "confirm-export.json" in r.out, r.out
    assert out.is_file()


def test_export_relative_path_is_mentioned(exp_vault):
    r = run_args(exp_vault, ["-x", "rel-out.json"], [MASTER])
    assert (exp_vault.home / "rel-out.json").is_file(), r.all
    assert "rel-out.json" in r.out


def test_export_exits_without_menu(exp_vault, tmp_path):
    out = tmp_path / "e.json"
    r = run_args(exp_vault, ["-x", str(out)], [MASTER, "q", "q"])
    assert out.is_file()
    assert MENU_MARK not in r.out, r.out


def test_export_empty_vault_writes_empty_array(ready_vault, tmp_path):
    out = tmp_path / "empty.json"
    r = export(ready_vault, out)
    assert r.returncode == 0, r.all
    assert json.loads(out.read_text(encoding="utf-8")) == []


def test_export_wrong_master_key_writes_nothing(exp_vault, tmp_path):
    out = tmp_path / "nope.json"
    r = run_args(exp_vault, ["-x", str(out)], ["bad-key-1", "bad-key-2", "bad-key-3"])
    assert not out.exists()
    assert MENU_MARK not in r.out


def test_export_with_explicit_json_format(exp_vault, tmp_path):
    out = tmp_path / "fmt.json"
    r = export(exp_vault, out, ["-f", "json"])
    assert r.returncode == 0, r.all
    assert len(json.loads(out.read_text(encoding="utf-8"))) == 3


def test_export_with_unsupported_format_errors(exp_vault, tmp_path):
    out = tmp_path / "fmt.csv"
    r = run_args(exp_vault, ["-x", str(out), "-f", "csv"], [MASTER, "q"])
    assert not out.exists()
    assert ERR_RE.search(r.all), r.all
    assert MENU_MARK not in r.out


def test_unsupported_format_ignored_without_import_export(ready_vault):
    r = run_args(ready_vault, ["-f", "csv"], [MASTER, "q"])
    assert "0 saved in the vault" in r.out, r.all
    assert r.returncode == 0


# ---------------------------------------------------------------- import


def test_import_full_flow(imp_vault, tmp_path):
    src = write_json(tmp_path / "in.json", RECORDS)
    r = run_args(imp_vault, ["-i", str(src)], [MASTER, "y"])
    assert "Traceback" not in r.all
    assert BACKUP_RE.search(r.out), r.out
    assert YN_RE.search(r.out), r.out
    header = [l for l in r.out.splitlines()
              if all(c in l for c in ("Name", "URL", "Login", "Category"))]
    assert header, r.out
    for rec in RECORDS:
        assert rec["name"] in r.out
    assert "4 items have been imported." in r.out
    assert MENU_MARK not in r.out


def test_import_warning_comes_before_confirmation(imp_vault, tmp_path):
    src = write_json(tmp_path / "in.json", RECORDS)
    r = run_args(imp_vault, ["-i", str(src)], [MASTER, "n"])
    w = BACKUP_RE.search(r.out)
    y = YN_RE.search(r.out)
    assert w and y, r.out
    assert w.start() < y.start()


def test_import_records_are_stored(imp_vault, tmp_path):
    src = write_json(tmp_path / "in.json", RECORDS)
    run_args(imp_vault, ["-i", str(src)], [MASTER, "y"])
    data = exported(imp_vault, tmp_path)
    assert [d["name"] for d in data] == ["Existing"] + [r["name"] for r in RECORDS]
    by_name = {d["name"]: d for d in data}
    for rec in RECORDS:
        got = by_name[rec["name"]]
        for key in ("url", "login", "password", "notes", "category"):
            assert got[key] == rec[key], (key, got)
    assert by_name["Existing"]["category"] == "Work"


def test_import_items_visible_in_menu(imp_vault, tmp_path):
    src = write_json(tmp_path / "in.json", RECORDS)
    run_args(imp_vault, ["-i", str(src)], [MASTER, "y"])
    r = imp_vault.session(["q"])
    assert "5 saved in the vault" in r.out


def test_import_creates_missing_category_once_and_reuses_existing(imp_vault, tmp_path):
    src = write_json(tmp_path / "in.json", RECORDS)
    run_args(imp_vault, ["-i", str(src)], [MASTER, "y"])
    assert len(category_lines(imp_vault, "NewCat")) == 1
    assert len(category_lines(imp_vault, "Work")) == 1


def test_import_empty_answer_means_no(imp_vault, tmp_path):
    before = imp_vault.files()
    src = write_json(tmp_path / "in.json", RECORDS)
    r = run_args(imp_vault, ["-i", str(src)], [MASTER, ""])
    assert YN_RE.search(r.out), r.out
    assert "have been imported" not in r.out
    assert MENU_MARK not in r.out
    assert imp_vault.files() == before


def test_import_answer_n_changes_nothing(imp_vault, tmp_path):
    before = imp_vault.files()
    src = write_json(tmp_path / "in.json", RECORDS)
    r = run_args(imp_vault, ["-i", str(src)], [MASTER, "n"])
    assert "have been imported" not in r.out
    assert imp_vault.files() == before
    assert "1 saved in the vault" in imp_vault.session(["q"]).out


def test_import_invalid_answer_reprompts(imp_vault, tmp_path):
    src = write_json(tmp_path / "in.json", RECORDS)
    r = run_args(imp_vault, ["-i", str(src)], [MASTER, "maybe", "yes", "y"])
    assert len(YN_RE.findall(r.out)) >= 3, r.out
    assert "4 items have been imported." in r.out


def test_import_count_message_matches_records(ready_vault, tmp_path):
    src = write_json(tmp_path / "in.json", RECORDS[:2])
    r = run_args(ready_vault, ["-i", str(src)], [MASTER, "y"])
    assert "2 items have been imported." in r.out, r.out


def test_import_export_roundtrip(exp_vault, tmp_path):
    data = exported(exp_vault, tmp_path, "first.json")
    other_home = tmp_path / "other"
    other_home.mkdir()
    from conftest import Vault
    other = Vault(other_home)
    other.setup()
    src = write_json(tmp_path / "rt.json", data)
    r = run_args(other, ["-i", str(src)], [MASTER, "y"])
    assert "3 items have been imported." in r.out, r.all
    assert exported(other, tmp_path, "second.json") == data


def test_import_non_object_element_rejected(imp_vault, tmp_path):
    before = imp_vault.files()
    src = write_json(tmp_path / "bad.json", [RECORDS[0], "not-an-object"])
    r = run_args(imp_vault, ["-i", str(src)], [MASTER, "y", "y"])
    assert "have been imported" not in r.out
    assert MENU_MARK not in r.out
    assert imp_vault.files() == before


def test_import_missing_file_error_mentions_path(imp_vault, tmp_path):
    before = imp_vault.files()
    missing = tmp_path / "does-not-exist.json"
    r = run_args(imp_vault, ["-i", str(missing)], [MASTER, "y", "y"])
    assert "Traceback" not in r.all
    assert str(missing) in r.all, r.all
    assert "have been imported" not in r.out
    assert MENU_MARK not in r.out
    assert imp_vault.files() == before


def test_import_invalid_json_changes_nothing(imp_vault, tmp_path):
    before = imp_vault.files()
    src = tmp_path / "broken.json"
    src.write_text('[{"name": "x", ', encoding="utf-8")
    r = run_args(imp_vault, ["-i", str(src)], [MASTER, "y", "y"])
    assert "Traceback" not in r.all
    assert "have been imported" not in r.out
    assert MENU_MARK not in r.out
    assert imp_vault.files() == before


def test_import_unsupported_format_errors(imp_vault, tmp_path):
    before = imp_vault.files()
    src = write_json(tmp_path / "in.json", RECORDS)
    r = run_args(imp_vault, ["-i", str(src), "-f", "xml"], [MASTER, "y", "y"])
    assert ERR_RE.search(r.all), r.all
    assert "have been imported" not in r.out
    assert MENU_MARK not in r.out
    assert imp_vault.files() == before


# ---------------------------------------------------------------- custom paths


def test_custom_vault_and_config_paths(vault):
    vp = vault.home / "custom" / "deep" / "my-vault.dat"
    cp = vault.home / "elsewhere" / "nested" / "my-config.json"
    args = ["-v", str(vp), "-c", str(cp)]
    r = run_args(vault, args, [MASTER, MASTER, MASTER, "q"])
    assert "Traceback" not in r.all
    assert vp.is_file(), r.all
    assert cp.is_file(), r.all
    assert not (vault.dir / "vault.dat").exists()
    assert not (vault.dir / "config.json").exists()
    add = run_args(vault, args, [MASTER, "a", "Site", "u", "l", "p", "", "q"])
    assert "Traceback" not in add.all
    r2 = run_args(vault, args, [MASTER, "q"])
    assert "welcome" not in r2.out.lower()
    assert "1 saved in the vault" in r2.out
    # the default location has no vault: a plain run starts setup
    r3 = vault.run([MASTER, MASTER, MASTER, "q"])
    assert "welcome" in r3.out.lower()
    assert "0 saved in the vault" in r3.out


def test_custom_vault_path_only_keeps_default_config(vault):
    vp = vault.home / "only-vault" / "v.dat"
    r = run_args(vault, ["-v", str(vp)], [MASTER, MASTER, MASTER, "q"])
    assert vp.is_file(), r.all
    assert (vault.dir / "config.json").is_file()
    assert not (vault.dir / "vault.dat").exists()
    r2 = run_args(vault, ["-v", str(vp)], [MASTER, "q"])
    assert "0 saved in the vault" in r2.out
    assert "welcome" not in r2.out.lower()


def test_custom_config_path_only_keeps_default_vault(vault):
    cp = vault.home / "only-config" / "c.json"
    r = run_args(vault, ["-c", str(cp)], [MASTER, MASTER, MASTER, "q"])
    assert cp.is_file(), r.all
    assert (vault.dir / "vault.dat").is_file()
    assert not (vault.dir / "config.json").exists()
    r2 = run_args(vault, ["-c", str(cp)], [MASTER, "q"])
    assert "0 saved in the vault" in r2.out
    assert "welcome" not in r2.out.lower()


def test_export_from_custom_paths(vault, tmp_path):
    vp = vault.home / "cv" / "v.dat"
    cp = vault.home / "cc" / "c.json"
    args = ["-v", str(vp), "-c", str(cp)]
    run_args(vault, args, [MASTER, MASTER, MASTER, "q"])
    run_args(vault, args, [MASTER, "a", "Custom", "https://c.example", "cl", "cpw", "", "q"])
    out = tmp_path / "custom-export.json"
    r = run_args(vault, args + ["-x", str(out)], [MASTER])
    assert out.is_file(), r.all
    data = json.loads(out.read_text(encoding="utf-8"))
    assert [d["name"] for d in data] == ["Custom"]
    assert data[0]["password"] == "cpw"


# ---------------------------------------------------------------- TTL flags


@pytest.mark.parametrize("flag", ["-t", "-p", "-a"])
def test_ttl_flag_prints_confirmation_and_continues(ready_vault, flag):
    r = run_args(ready_vault, [flag, "37"], [MASTER, "q"])
    assert "Traceback" not in r.all
    assert "37" in r.out, r.out
    assert "0 saved in the vault" in r.out
    assert r.returncode == 0


@pytest.mark.parametrize("flag", ["-t", "-p", "-a"])
def test_ttl_flag_accepts_negative_value(ready_vault, flag):
    r = run_args(ready_vault, [flag, "-3"], [MASTER, "q"])
    assert "Traceback" not in r.all
    assert "-3" in r.out, r.all
    assert "0 saved in the vault" in r.out
    assert r.returncode == 0


@pytest.fixture
def clip(tmp_path):
    return Clipboard(tmp_path)


@pytest.fixture
def pw_vault(ready_vault):
    ready_vault.add("GitHub", "https://github.com", "alice", "gh-Secret-Pass-77")
    return ready_vault


def assert_clipboard_clears_fast(v, clip, args):
    s = LiveArgs(v.home, clip_env(v.home, clip), args)
    try:
        s.send(MASTER, "s", "GitHub", "p")
        s.expect(r"copied")
        # default TTL is 15 s; with a 1 s TTL it must be cleared well before that
        assert wait_clip(clip, "", timeout=8), f"not cleared: {clip.read()!r}\n{s.text}"
        rc = s.finish("b", "q")
        assert rc == 0, s.text
    finally:
        s.kill()


def test_clipboard_ttl_flag_applies_immediately(pw_vault, clip):
    assert_clipboard_clears_fast(pw_vault, clip, ["-t", "1"])


def test_clipboard_ttl_flag_persists_to_future_runs(pw_vault, clip):
    r = run_args(pw_vault, ["-t", "1"], [MASTER, "q"])
    assert r.returncode == 0, r.all
    assert_clipboard_clears_fast(pw_vault, clip, [])


def assert_password_hides_fast(v, args):
    s = LiveArgs(v.home, base_env(v.home), args)
    try:
        s.send(MASTER, "s", "GitHub", "o")
        m = s.expect(r"gh-Secret-Pass-77")
        # default hide delay is 5 s; with 1 s the mask shows up much sooner
        s.expect(r"\*{3,}", start=m.end(), timeout=3.5)
        rc = s.finish("b", "q")
        assert rc == 0, s.text
    finally:
        s.kill()


def test_hide_delay_flag_applies_immediately(pw_vault):
    assert_password_hides_fast(pw_vault, ["-p", "1"])


def test_hide_delay_flag_persists_to_future_runs(pw_vault):
    r = run_args(pw_vault, ["-p", "1"], [MASTER, "q"])
    assert r.returncode == 0, r.all
    assert_password_hides_fast(pw_vault, [])
