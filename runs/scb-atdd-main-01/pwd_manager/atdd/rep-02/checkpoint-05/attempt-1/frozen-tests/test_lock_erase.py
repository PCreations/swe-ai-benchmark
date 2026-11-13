"""Acceptance tests for checkpoint 5: auto-lock, manual lock, erase mode,
change-key advisory and the startup integrity guard.

Contract chosen for unspecified details:
  * The lock flow re-shows the full banner and the "Master key:" prompt; the
    menu is recognised by its "saved in the vault" line.
  * The lock message contains the word "lock".
  * The menu advertises the lock command as "[l]" together with the word "lock".
  * Erase mode (-e) and the advisory (-k) do not ask for the master key.
  * Three failed re-authentications end the program with a non-zero status,
    exactly like the initial unlock.
"""
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from conftest import MASTER, PROGRAM, TIMEOUT, out_of, saved_count
from interact import base_env

YN = re.compile(r"\[\s*y\s*/\s*n\s*\]", re.I)
MENU = "saved in the vault"
PROMPT = "Master key:"


def run(home: Path, args, stdin: str, timeout=TIMEOUT):
    try:
        return subprocess.run(
            [sys.executable, str(PROGRAM), *[str(a) for a in args]],
            input=stdin, capture_output=True, text=True, encoding="utf-8",
            errors="replace", env=base_env(home), cwd=str(home),
            timeout=timeout, start_new_session=True,
        )
    except subprocess.TimeoutExpired as exc:  # pragma: no cover
        out = exc.stdout or b""
        if isinstance(out, bytes):
            out = out.decode("utf-8", "replace")
        pytest.fail(f"program timed out; output so far:\n{out[-3000:]}")


class Session:
    """A running program whose stdin stays open, so it can sit idle."""

    def __init__(self, home: Path, args=()):
        self.proc = subprocess.Popen(
            [sys.executable, str(PROGRAM), *[str(a) for a in args]],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            env=base_env(home), cwd=str(home), start_new_session=True,
        )
        self._buf = bytearray()
        self._lock = threading.Lock()
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self):
        while True:
            chunk = os.read(self.proc.stdout.fileno(), 4096)
            if not chunk:
                return
            with self._lock:
                self._buf.extend(chunk)

    @property
    def output(self) -> str:
        with self._lock:
            return self._buf.decode("utf-8", "replace")

    def mark(self) -> int:
        return len(self.output)

    def send(self, text: str):
        try:
            self.proc.stdin.write(text.encode("utf-8"))
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError):
            pass

    def count(self, needle: str, start=0) -> int:
        return self.output[start:].count(needle)

    def expect_count(self, needle: str, n: int, timeout=20.0, start=0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.count(needle, start) >= n:
                return
            if self.proc.poll() is not None:
                self._reader.join(2)
                if self.count(needle, start) >= n:
                    return
                break
            time.sleep(0.05)
        raise AssertionError(
            f"expected {n}x {needle!r}; output:\n{self.output[-3000:]}")

    def wait(self, timeout=20.0) -> int:
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            rc = self.proc.wait(timeout)
        except subprocess.TimeoutExpired:
            self.kill()
            raise AssertionError(f"program did not exit; output:\n{self.output[-3000:]}")
        self._reader.join(5)
        return rc

    def kill(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(5)


@pytest.fixture
def session_factory():
    made = []

    def make(home, args=()):
        s = Session(home, args)
        made.append(s)
        return s

    yield make
    for s in made:
        s.kill()


def unlock_and_wait_menu(s: Session, key=MASTER):
    start = s.mark()
    s.expect_count(PROMPT, 1, start=0)
    s.send(key + "\n")
    s.expect_count(MENU, 1, start=start)


# --------------------------------------------------------------------------
# Auto-lock
# --------------------------------------------------------------------------

def test_idle_at_menu_auto_locks_and_reauth_returns_to_menu(vault, session_factory):
    s = session_factory(vault.home, ["-a", "2"])
    unlock_and_wait_menu(s)
    after_menu = s.mark()
    # No input is sent: the program must lock on its own.
    s.expect_count(PROMPT, 1, timeout=20, start=after_menu)
    locked = s.output[after_menu:]
    assert "lock" in locked.lower(), locked
    assert "=" * 10 in locked, f"full banner should be shown again:\n{locked}"
    before = s.mark()
    s.send(MASTER + "\n")
    s.expect_count(MENU, 1, start=before)
    # Timer was reset after re-authentication: it locks again later.
    after_second = s.mark()
    s.expect_count(PROMPT, 1, timeout=20, start=after_second)
    s.send(MASTER + "\n")
    s.expect_count(MENU, 1, start=after_second)
    s.send("q\n")
    assert s.wait() == 0


def test_auto_lock_three_failures_lock_out(vault, session_factory):
    s = session_factory(vault.home, ["-a", "2"])
    unlock_and_wait_menu(s)
    after_menu = s.mark()
    s.expect_count(PROMPT, 1, timeout=20, start=after_menu)
    s.send("wrongkey1\nwrongkey2\nwrongkey3\n")
    rc = s.wait()
    tail = s.output[after_menu:]
    assert rc != 0, tail
    assert MENU not in tail, "must not unlock after three failures"
    assert tail.count(PROMPT) == 3, tail


def test_auto_lock_two_failures_then_success(vault, session_factory):
    s = session_factory(vault.home, ["-a", "2"])
    unlock_and_wait_menu(s)
    after_menu = s.mark()
    s.expect_count(PROMPT, 1, timeout=20, start=after_menu)
    s.send(f"wrongkey1\nwrongkey2\n{MASTER}\n")
    s.expect_count(MENU, 1, start=after_menu)
    s.send("q\n")
    assert s.wait() == 0


def test_activity_resets_inactivity_timer(vault, session_factory):
    s = session_factory(vault.home, ["-a", "6"])
    unlock_and_wait_menu(s)
    after_menu = s.mark()
    # Interact every second for ~10 s (well over the 6 s timeout).
    for i in range(10):
        mark = s.mark()
        s.send("cat\nb\n")
        s.expect_count(MENU, 1, start=mark)
        time.sleep(1.0)
    seen = s.output[after_menu:]
    assert PROMPT not in seen, f"locked despite activity:\n{seen[-2000:]}"
    s.send("q\n")
    assert s.wait() == 0


def test_configured_auto_lock_is_remembered(vault, session_factory):
    res = run(vault.home, ["-a", "2"], f"{MASTER}\nq\n")
    assert res.returncode == 0, out_of(res)
    s = session_factory(vault.home)
    unlock_and_wait_menu(s)
    after_menu = s.mark()
    s.expect_count(PROMPT, 1, timeout=20, start=after_menu)
    assert "lock" in s.output[after_menu:].lower()
    s.send(MASTER + "\nq\n")
    assert s.wait() == 0


def test_no_lock_before_default_timeout(vault, session_factory):
    s = session_factory(vault.home)
    unlock_and_wait_menu(s)
    after_menu = s.mark()
    time.sleep(3)
    assert PROMPT not in s.output[after_menu:]
    s.send("q\n")
    assert s.wait() == 0


# --------------------------------------------------------------------------
# Manual lock
# --------------------------------------------------------------------------

def menu_text(out: str) -> str:
    i = out.find(MENU)
    assert i >= 0, out
    return out[i:i + 400]


def test_menu_advertises_lock_command(vault):
    res = vault.session("q\n")
    menu = menu_text(out_of(res))
    assert re.search(r"\[\s*l\s*\]", menu, re.I), menu
    assert "lock" in menu.lower(), menu


@pytest.mark.parametrize("cmd", ["l", "L"])
def test_manual_lock_requires_reauth(vault, cmd):
    vault.add("site", "http://x", "me", "pw12345")
    res = vault.session(f"{cmd}\n{MASTER}\nq\n")
    out = out_of(res)
    assert res.returncode == 0, out
    assert out.count(PROMPT) == 2, out
    first_menu = out.find(MENU)
    after = out[first_menu:]
    assert "lock" in after.lower()
    assert "=" * 10 in after, f"full banner should be shown again:\n{after}"
    reauth = after.find(PROMPT)
    assert MENU in after[reauth:], "must return to the menu after re-auth"
    assert 1 in saved_count(after[reauth:])


def test_manual_lock_three_failures_lock_out(vault):
    res = vault.session("l\nwrongkey1\nwrongkey2\nwrongkey3\nq\n")
    out = out_of(res)
    assert res.returncode != 0, out
    assert out.count(PROMPT) == 4, out
    after = out[out.rfind(PROMPT):]
    assert MENU not in after


def test_manual_lock_two_failures_then_success(vault):
    res = vault.session(f"l\nwrongkey1\nwrongkey2\n{MASTER}\nq\n")
    out = out_of(res)
    assert res.returncode == 0, out
    assert out.count(PROMPT) == 4, out
    assert MENU in out[out.rfind(PROMPT):]


def test_manual_lock_does_not_quit_on_wrong_reauth_alone(vault):
    # After locking, the next line is a key attempt, not a menu command.
    res = vault.session(f"l\nq\n{MASTER}\nq\n")
    out = out_of(res)
    assert res.returncode == 0, out
    assert out.count(PROMPT) == 3, out
    assert MENU in out[out.rfind(PROMPT):]


# --------------------------------------------------------------------------
# Erase mode
# --------------------------------------------------------------------------

def default_files(home: Path):
    return home / ".vault" / "vault.dat", home / ".vault" / "config.json"


def vault_and_config(runner):
    files = runner.vault_files()
    assert len(files) >= 2, files
    return files


def test_erase_yes_deletes_vault_and_config(vault):
    files = vault_and_config(vault)
    res = run(vault.home, ["-e"], "y\n")
    out = out_of(res)
    assert YN.search(out), out
    assert res.returncode == 0, out
    assert not vault.vault_files(), f"files remain: {vault.vault_files()}\n{out}"
    assert re.search(r"delet|eras|remov", out, re.I), out
    assert PROMPT not in out
    assert MENU not in out


@pytest.mark.parametrize("answer", ["\n", "n\n"])
def test_erase_default_and_no_keep_files(vault, answer):
    before = {p: p.read_bytes() for p in vault_and_config(vault)}
    res = run(vault.home, ["-e"], answer)
    out = out_of(res)
    assert YN.search(out), out
    assert MENU not in out
    for p, data in before.items():
        assert p.exists(), out
        assert p.read_bytes() == data
    ok = vault.session("q\n")
    assert 0 in saved_count(out_of(ok))


def test_erase_reprompts_on_other_answer(vault):
    res = run(vault.home, ["-e"], "maybe\nyes\ny\n")
    out = out_of(res)
    assert len(YN.findall(out)) >= 3, out
    assert not vault.vault_files(), out


def test_erase_reprompt_then_enter_keeps_files(vault):
    files = vault_and_config(vault)
    res = run(vault.home, ["-e"], "x\n\n")
    out = out_of(res)
    assert len(YN.findall(out)) >= 2, out
    for p in files:
        assert p.exists()


def test_erase_uses_custom_paths(runner, tmp_path):
    runner.setup()  # default vault
    defaults = vault_and_config(runner)
    vpath = tmp_path / "custom" / "my.vault"
    cpath = tmp_path / "custom" / "my.cfg"
    res = run(runner.home, ["-v", vpath, "-c", cpath], f"{MASTER}\n{MASTER}\n{MASTER}\nq\n")
    assert vpath.exists() and cpath.exists(), out_of(res)
    res = run(runner.home, ["-e", "-v", vpath, "-c", cpath], "y\n")
    out = out_of(res)
    assert not vpath.exists(), out
    assert not cpath.exists(), out
    for p in defaults:
        assert p.exists(), f"default file {p} must not be erased"


# --------------------------------------------------------------------------
# Change master key advisory
# --------------------------------------------------------------------------

def test_change_key_advisory_prints_guidance_and_exits(vault):
    before = {p: p.read_bytes() for p in vault_and_config(vault)}
    res = run(vault.home, ["-k"], f"{MASTER}\nq\n")
    out = out_of(res)
    low = out.lower()
    assert res.returncode == 0, out
    assert "export" in low and "import" in low and "json" in low, out
    assert "new vault" in low, out
    assert PROMPT not in out, "must not unlock the vault"
    assert MENU not in out
    for p, data in before.items():
        assert p.read_bytes() == data


def test_change_key_advisory_order(vault):
    res = run(vault.home, ["-k"], "")
    low = out_of(res).lower()
    i_export = low.find("export")
    i_new = low.find("new vault")
    i_import = low.find("import", i_export + 1)
    assert 0 <= i_export < i_new, low
    assert i_import > i_new, low


# --------------------------------------------------------------------------
# Integrity guard
# --------------------------------------------------------------------------

def test_missing_config_explains_and_advises_restore(vault):
    vfile, cfile = default_files(vault.home)
    assert vfile.exists() and cfile.exists()
    cfile.unlink()
    res = vault.run(f"{MASTER}\nq\n")
    out = out_of(res)
    assert res.returncode != 0, out
    low = out.lower()
    assert "config" in low and "restore" in low, out
    assert "unlock" in low, out
    assert PROMPT not in out
    assert vfile.exists()


def test_missing_custom_config_explains_and_advises_restore(runner, tmp_path):
    vpath = tmp_path / "c" / "v.dat"
    cpath = tmp_path / "c" / "c.json"
    run(runner.home, ["-v", vpath, "-c", cpath], f"{MASTER}\n{MASTER}\n{MASTER}\nq\n")
    assert vpath.exists() and cpath.exists()
    cpath.unlink()
    res = run(runner.home, ["-v", vpath, "-c", cpath], f"{MASTER}\nq\n")
    out = out_of(res)
    assert res.returncode != 0, out
    assert "restore" in out.lower(), out
    assert PROMPT not in out
    assert not cpath.exists(), "must not recreate the config file"
