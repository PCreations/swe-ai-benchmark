"""Acceptance tests for checkpoint 5: auto-lock, manual lock command,
erase mode (-e), master-key change advisory (-k) and the startup
integrity guard (vault file present but config file missing).

Conventions:

* Idle auto-lock is driven through a pseudo-terminal (stdlib ``pty``) so
  that the program sits at the main menu with stdin open and no input; the
  test then waits for the lock message to appear without sending anything.
* Small ``-a`` values (seconds) are used to keep the tests fast; they are
  persisted in the config like in earlier checkpoints.
* Erase mode is not assumed to require the master key: only the
  confirmation answer is fed on stdin.
"""
import os
import pty
import re
import select
import signal
import struct
import subprocess
import sys
import time

import pytest

from conftest import MASTER, PROGRAM

ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[()][A-Za-z0-9]|\x1b[=>]|\x1b\][^\x07]*\x07")
LOCK_MSG = r"\blocked\b"
KEY_PROMPT = r"master key[^\n]*:"
MENU = r"saved in the vault"


def clean(text):
    text = ANSI.sub("", text)
    while True:
        new = re.sub(r"[^\x08\n]\x08", "", text)
        if new == text:
            break
        text = new
    return text.replace("\x08", "").replace("\r", "")


class Session:
    """Run the program in a pseudo-terminal (fallback: pipes)."""

    def __init__(self, home, args=()):
        env = dict(os.environ)
        env["HOME"] = str(home)
        env["USERPROFILE"] = str(home)
        env["TERM"] = "dumb"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUNBUFFERED"] = "1"
        argv = [sys.executable, str(PROGRAM), *[str(a) for a in args]]
        self.raw = b""
        self.pos = 0
        self.status = None
        self.proc = None
        try:
            pid, fd = pty.fork()
        except OSError:
            self.proc = subprocess.Popen(
                argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, cwd=str(home), env=env,
                start_new_session=True, bufsize=0)
            self.pid, self.fd = self.proc.pid, self.proc.stdout.fileno()
            self.newline = "\n"
            return
        if pid == 0:
            try:
                os.chdir(str(home))
                os.execve(sys.executable, argv, env)
            finally:
                os._exit(127)
        self.pid, self.fd = pid, fd
        self.newline = "\r"
        try:
            import fcntl
            import termios
            fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 200, 0, 0))
        except Exception:
            pass

    @property
    def text(self):
        return clean(self.raw.decode("utf-8", "replace"))

    def _pump(self, timeout):
        r, _, _ = select.select([self.fd], [], [], timeout)
        if r:
            try:
                data = os.read(self.fd, 65536)
            except OSError:
                data = b""
            if not data:
                return False
            self.raw += data
        return True

    def expect(self, pattern, timeout=10):
        rx = re.compile(pattern, re.I | re.S)
        end = time.time() + timeout
        while True:
            m = rx.search(self.text, self.pos)
            if m:
                self.pos = m.end()
                return m
            left = end - time.time()
            if left <= 0:
                raise AssertionError(
                    f"timeout waiting for {pattern!r}; output so far:\n"
                    f"{self.text[-3000:]}")
            if not self._pump(min(left, 0.2)):
                time.sleep(0.05)
                m = rx.search(self.text, self.pos)
                if m:
                    self.pos = m.end()
                    return m
                raise AssertionError(
                    f"process ended while waiting for {pattern!r}; output:\n"
                    f"{self.text[-3000:]}")

    def drain(self, seconds):
        end = time.time() + seconds
        while time.time() < end:
            if not self._pump(min(0.1, max(0.0, end - time.time()))):
                time.sleep(0.05)

    def unconsumed(self):
        return self.text[self.pos:]

    def sendline(self, s=""):
        data = (s + self.newline).encode("utf-8")
        if self.proc is not None:
            try:
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
            except BrokenPipeError:
                pass
        else:
            os.write(self.fd, data)

    def wait(self, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.status = status
                self.drain(0.2)
                return os.waitstatus_to_exitcode(status)
            self._pump(0.1)
        self.close()
        raise AssertionError(f"process did not exit; output:\n{self.text[-3000:]}")

    def close(self):
        if self.status is None:
            try:
                os.kill(self.pid, signal.SIGKILL)
                os.waitpid(self.pid, 0)
            except OSError:
                pass
            self.status = -1
        if self.proc is None:
            try:
                os.close(self.fd)
            except OSError:
                pass


@pytest.fixture
def session_factory(ready_vault):
    sessions = []

    def make(args=()):
        s = Session(ready_vault.home, args)
        sessions.append(s)
        return s

    yield make
    for s in sessions:
        s.close()


def unlock_to_menu(s, key=MASTER):
    s.expect(KEY_PROMPT, timeout=15)
    s.sendline(key)
    s.expect(MENU, timeout=15)
    s.expect(r">", timeout=5)


posix_only = pytest.mark.skipif(sys.platform.startswith("win"),
                                reason="needs POSIX select/pty")


# ---------------------------------------------------------------- auto-lock


@posix_only
def test_idle_at_menu_locks_without_further_input(session_factory):
    s = session_factory(["-a", "2"])
    unlock_to_menu(s)
    start = time.time()
    # No input is sent: the lock must happen on its own.
    s.expect(LOCK_MSG, timeout=10)
    assert time.time() - start >= 1.0
    s.expect(KEY_PROMPT, timeout=5)
    s.sendline(MASTER)
    s.expect(MENU, timeout=10)
    s.expect(r">", timeout=5)
    s.sendline("q")
    assert s.wait() == 0


@posix_only
def test_idle_lock_shows_banner_again(session_factory):
    s = session_factory(["-a", "2"])
    unlock_to_menu(s)
    s.expect(LOCK_MSG, timeout=10)
    s.expect(KEY_PROMPT, timeout=5)
    starts = [m.start() for m in re.finditer(LOCK_MSG, s.text, re.I)]
    after_lock = s.text[starts[-1]:]
    assert "Vault Password Manager" in after_lock, s.text[-2000:]


@posix_only
def test_idle_lock_three_failures_lock_out(session_factory):
    s = session_factory(["-a", "2"])
    unlock_to_menu(s)
    s.expect(LOCK_MSG, timeout=10)
    for _ in range(3):
        s.expect(KEY_PROMPT, timeout=5)
        s.sendline("wrong-key-xyz")
    rc = s.wait(timeout=20)
    assert rc != 0, s.text[-2000:]
    tail = s.text[s.pos:]
    assert "saved in the vault" not in tail


@posix_only
def test_idle_lock_two_failures_then_success(session_factory):
    s = session_factory(["-a", "2"])
    unlock_to_menu(s)
    s.expect(LOCK_MSG, timeout=10)
    for _ in range(2):
        s.expect(KEY_PROMPT, timeout=5)
        s.sendline("wrong-key-xyz")
    s.expect(KEY_PROMPT, timeout=10)
    s.sendline(MASTER)
    s.expect(MENU, timeout=10)
    s.expect(r">", timeout=5)
    s.sendline("q")
    assert s.wait() == 0


@posix_only
def test_relock_after_reauthentication_idle_again(session_factory):
    """The timer restarts after re-authentication: idle again -> lock again."""
    s = session_factory(["-a", "2"])
    unlock_to_menu(s)
    s.expect(LOCK_MSG, timeout=10)
    unlock_to_menu(s)
    s.expect(LOCK_MSG, timeout=10)
    s.expect(KEY_PROMPT, timeout=5)


@posix_only
def test_activity_resets_inactivity_timer(session_factory):
    s = session_factory(["-a", "4"])
    unlock_to_menu(s)
    s.pos = len(s.text)
    # Interact every ~1.5 s for ~7.5 s total (> 4 s timeout).
    for cmd in ("cat", "b", "cat", "b", "cat", "b"):
        time.sleep(1.25)
        s.sendline(cmd)
        s.drain(0.25)
    assert not re.search(LOCK_MSG, s.unconsumed(), re.I), s.unconsumed()
    assert not re.search(KEY_PROMPT, s.unconsumed(), re.I), s.unconsumed()
    # Once idle, the lock eventually happens.
    s.expect(LOCK_MSG, timeout=12)


@posix_only
def test_configured_timeout_persists_without_flag(ready_vault, session_factory):
    res = ready_vault.run([MASTER, "q"], args=["-a", "2"])
    assert res.returncode == 0, res
    s = session_factory()
    unlock_to_menu(s)
    s.expect(LOCK_MSG, timeout=10)
    s.expect(KEY_PROMPT, timeout=5)


@posix_only
def test_default_timeout_does_not_lock_quickly(session_factory):
    s = session_factory()
    unlock_to_menu(s)
    s.pos = len(s.text)
    s.drain(3)
    assert not re.search(LOCK_MSG, s.unconsumed(), re.I), s.unconsumed()
    assert not re.search(KEY_PROMPT, s.unconsumed(), re.I), s.unconsumed()
    s.sendline("q")
    assert s.wait() == 0


# ---------------------------------------------------------------- lock command


def menu_text(out):
    i = out.find("saved in the vault")
    assert i >= 0, out
    j = out.find(">", i)
    return out[i:j if j > 0 else None]


def test_menu_advertises_lock_command(ready_vault):
    res = ready_vault.run([MASTER, "q"])
    menu = menu_text(res.output)
    assert re.search(r"lock", menu, re.I), menu
    assert re.search(r"[\[(]\s*l\s*[\])]", menu, re.I), menu


@pytest.mark.parametrize("cmd", ["l", "L"])
def test_lock_command_requires_reauthentication(ready_vault, cmd):
    res = ready_vault.run([MASTER, cmd, MASTER, "q"])
    out = res.output
    assert res.returncode == 0, res
    assert len(re.findall(KEY_PROMPT, out, re.I)) == 2, res
    after = out[out.find("saved in the vault"):]
    assert re.search(LOCK_MSG, after[after.find(">"):], re.I), res
    # Banner shown again for the second unlock, then back to the menu.
    assert out.count("Vault Password Manager") >= 3, res
    second_prompt = [m.end() for m in re.finditer(KEY_PROMPT, out, re.I)][1]
    assert "saved in the vault" in out[second_prompt:], res
    assert "Goodbye" in out[second_prompt:], res


def test_lock_command_three_failures_lock_out(ready_vault):
    res = ready_vault.run([MASTER, "l", "bad-key-111", "bad-key-222",
                           "bad-key-333", "q"])
    out = res.output
    assert res.returncode != 0, res
    prompts = list(re.finditer(KEY_PROMPT, out, re.I))
    assert len(prompts) == 4, res
    assert "saved in the vault" not in out[prompts[1].end():], res


def test_lock_command_retry_then_success(ready_vault):
    res = ready_vault.run([MASTER, "l", "bad-key-111", MASTER, "q"])
    out = res.output
    assert res.returncode == 0, res
    prompts = list(re.finditer(KEY_PROMPT, out, re.I))
    assert len(prompts) == 3, res
    assert "saved in the vault" in out[prompts[2].end():], res


def test_lock_command_keeps_vault_contents(ready_vault):
    ready_vault.add("GitHub", "https://github.com", "octo", "pw-123")
    res = ready_vault.run([MASTER, "l", MASTER, "all", "", "q"])
    assert res.returncode == 0, res
    second = [m.end() for m in re.finditer(KEY_PROMPT, res.output, re.I)][1]
    assert "1 saved in the vault" in res.output[second:], res
    assert "GitHub" in res.output[second:], res


# ---------------------------------------------------------------- erase mode


def default_files(v):
    return v.dir / "vault.dat", v.dir / "config.json"


def test_erase_yes_deletes_vault_and_config(ready_vault):
    vfile, cfile = default_files(ready_vault)
    assert vfile.is_file() and cfile.is_file()
    res = ready_vault.run(["y"], args=["-e"])
    assert res.returncode == 0, res
    assert "y / n" in res.output, res
    assert not vfile.exists(), res
    assert not cfile.exists(), res
    assert re.search(r"delet|eras|remov", res.output.split("y / n", 1)[1], re.I), res
    assert "saved in the vault" not in res.output


@pytest.mark.parametrize("answer", ["", "n", "N"])
def test_erase_no_or_default_keeps_files(ready_vault, answer):
    before = ready_vault.files()
    res = ready_vault.run([answer], args=["-e"])
    assert res.returncode == 0, res
    assert "y / n" in res.output, res
    assert ready_vault.files() == before
    assert "saved in the vault" not in res.output


def test_erase_invalid_answer_reprompts(ready_vault):
    before = ready_vault.files()
    res = ready_vault.run(["maybe", "yes please", "n"], args=["-e"])
    assert res.returncode == 0, res
    assert res.output.count("y / n") >= 3, res
    assert ready_vault.files() == before


def test_erase_invalid_then_yes_deletes(ready_vault):
    vfile, cfile = default_files(ready_vault)
    res = ready_vault.run(["what", "y"], args=["-e"])
    assert res.output.count("y / n") >= 2, res
    assert not vfile.exists() and not cfile.exists(), res


def test_erase_does_not_require_master_key(ready_vault):
    res = ready_vault.run(["y"], args=["-e"])
    assert not re.search(KEY_PROMPT, res.output, re.I), res


def test_erase_custom_paths_only(ready_vault, tmp_path):
    vpath = tmp_path / "custom" / "my.vault"
    cpath = tmp_path / "custom" / "my.conf"
    args = ["-v", str(vpath), "-c", str(cpath)]
    ready_vault.run([MASTER, MASTER, MASTER, "q"], args=args)
    assert vpath.is_file() and cpath.is_file()
    default_before = ready_vault.files()
    res = ready_vault.run(["y"], args=["-e", *args])
    assert res.returncode == 0, res
    assert not vpath.exists() and not cpath.exists(), res
    assert ready_vault.files() == default_before


def test_after_erase_next_start_runs_setup(ready_vault):
    ready_vault.run(["y"], args=["-e"])
    res = ready_vault.run(["new-master-key", "new-master-key",
                           "new-master-key", "q"])
    assert res.returncode == 0, res
    assert "saved in the vault" in res.output, res
    assert ready_vault.files()


# ---------------------------------------------------------------- -k advisory


def test_change_key_prints_guidance_and_exits(ready_vault):
    before = ready_vault.files()
    res = ready_vault.run([], args=["-k"])
    out = res.output.lower()
    assert res.returncode == 0, res
    assert "export" in out and "import" in out and "json" in out, res
    assert "new vault" in out, res
    assert "saved in the vault" not in out
    assert not re.search(KEY_PROMPT, res.output, re.I), res
    assert ready_vault.files() == before


def test_change_key_ignores_stdin_and_modifies_nothing(ready_vault):
    before = ready_vault.files()
    res = ready_vault.run([MASTER, "a", "X", "", "", "", "", "q"], args=["-k"])
    assert res.returncode == 0, res
    assert "saved in the vault" not in res.output
    assert ready_vault.files() == before


# ---------------------------------------------------------------- integrity


def test_missing_config_with_vault_is_an_error(ready_vault):
    vfile, cfile = default_files(ready_vault)
    cfile.unlink()
    res = ready_vault.run([MASTER, MASTER, MASTER, "q"])
    out = res.output.lower()
    assert res.returncode != 0, res
    assert "config" in out and "restore" in out, res
    assert "saved in the vault" not in out
    assert vfile.is_file()
    assert not cfile.exists(), "must not silently recreate the config"


def test_missing_custom_config_with_custom_vault_is_an_error(vault, tmp_path):
    vpath = tmp_path / "c" / "v.dat"
    cpath = tmp_path / "c" / "v.conf"
    args = ["-v", str(vpath), "-c", str(cpath)]
    vault.run([MASTER, MASTER, MASTER, "q"], args=args)
    cpath.unlink()
    res = vault.run([MASTER, "q"], args=args)
    out = res.output.lower()
    assert res.returncode != 0, res
    assert "config" in out and "restore" in out, res
    assert "saved in the vault" not in out
