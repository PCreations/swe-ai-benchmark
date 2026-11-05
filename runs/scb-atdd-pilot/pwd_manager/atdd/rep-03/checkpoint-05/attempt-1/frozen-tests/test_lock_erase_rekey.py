"""Acceptance tests: inactivity auto-lock, manual lock command, erase mode (-e),
change-master-key advisory (-k) and the config/vault integrity guard."""
import os
import re
import subprocess
import sys
import threading
import time

import pytest

from conftest import MASTER, PROGRAM, lines, run

MENU = "saved in the vault"
FULL_BANNER = "=" * 20
UNLOCK_PROMPT = "Enter your master key"
YN_RE = re.compile(r"\[?\s*y\s*/\s*n\s*\]?", re.IGNORECASE)
LOCKOUT_RE = re.compile(r"too many|locked out|lockout", re.IGNORECASE)


# ---------------------------------------------------------------- helpers

def _env(home):
    env = dict(os.environ)
    env.update({"HOME": str(home), "USERPROFILE": str(home), "TERM": "dumb",
                "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"})
    return env


class Live:
    """A running program with piped stdin and a background output reader."""

    def __init__(self, home, args=(), stdin_text=""):
        self.p = subprocess.Popen(
            [sys.executable, str(PROGRAM), *[str(a) for a in args]],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, cwd=str(home), env=_env(home),
            start_new_session=True)
        self.buf = ""
        self.lock = threading.Lock()
        self.t = threading.Thread(target=self._read, daemon=True)
        self.t.start()
        if stdin_text:
            self.send(stdin_text)

    def _read(self):
        fd = self.p.stdout.fileno()
        while True:
            chunk = os.read(fd, 4096)
            if not chunk:
                return
            with self.lock:
                self.buf += chunk.decode("utf-8", errors="replace")

    @property
    def out(self):
        with self.lock:
            return self.buf

    def send(self, text):
        self.p.stdin.write(text.encode("utf-8"))
        self.p.stdin.flush()

    def wait_count(self, text, n, timeout):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.out.count(text) >= n:
                return time.monotonic()
            if self.p.poll() is not None and self.out.count(text) < n:
                time.sleep(0.2)
                return time.monotonic() if self.out.count(text) >= n else None
            time.sleep(0.05)
        return None

    def finish(self, text="", timeout=30):
        try:
            if text:
                self.send(text)
            self.p.stdin.close()
        except (BrokenPipeError, OSError):
            pass
        try:
            rc = self.p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.p.kill()
            self.p.wait()
            rc = None
        self.t.join(timeout=5)
        return rc

    def kill(self):
        if self.p.poll() is None:
            self.p.kill()
            self.p.wait()


@pytest.fixture
def procs():
    started = []
    yield started
    for p in started:
        p.kill()


def start(procs, home, args=(), stdin_text=""):
    live = Live(home, args, stdin_text)
    procs.append(live)
    return live


def default_paths(home):
    return home / ".vault" / "vault.dat", home / ".vault" / "config.json"


def after(out, marker, nth=1):
    """Text following the nth occurrence of marker ('' when absent)."""
    pos = -1
    for _ in range(nth):
        pos = out.find(marker, pos + 1)
        if pos < 0:
            return ""
    return out[pos + len(marker):]


# ---------------------------------------------------------------- idle auto-lock

def test_idle_menu_locks_without_any_input(vault_home, procs):
    live = start(procs, vault_home, ["-a", "2"], lines(MASTER))
    t_menu = live.wait_count(MENU, 1, 30)
    assert t_menu, live.out
    # No further input: the program must lock on its own and ask for the key.
    t_lock = live.wait_count(UNLOCK_PROMPT, 2, 15)
    assert t_lock, live.out
    assert t_lock - t_menu >= 1.5, live.out
    tail = after(live.out, MENU)
    assert "lock" in tail.lower(), live.out          # a lock message is shown
    assert FULL_BANNER in tail, live.out              # the banner is shown again
    assert "Vault Password Manager" in tail, live.out
    # Re-authenticating returns to the main menu.
    live.send(lines(MASTER))
    assert live.wait_count(MENU, 2, 30), live.out
    live.finish(lines("q"))


def test_auto_lock_setting_persists_to_next_run(vault_home, procs):
    r = run(vault_home, lines(MASTER, "q"), args=["-a", "2"])
    assert MENU in r.out, r
    live = start(procs, vault_home, (), lines(MASTER))
    t_menu = live.wait_count(MENU, 1, 30)
    assert t_menu, live.out
    assert live.wait_count(UNLOCK_PROMPT, 2, 15), live.out
    live.finish(lines(MASTER, "q"))


def test_no_auto_lock_before_default_timeout(vault_home, procs):
    live = start(procs, vault_home, (), lines(MASTER))
    assert live.wait_count(MENU, 1, 30), live.out
    time.sleep(4)
    assert live.out.count(UNLOCK_PROMPT) == 1, live.out
    rc = live.finish(lines("q"))
    assert rc == 0, live.out


def test_interaction_resets_inactivity_timer(vault_home, procs):
    live = start(procs, vault_home, ["-a", "4"], lines(MASTER))
    assert live.wait_count(MENU, 1, 30), live.out
    # Interact every second for ~7 seconds: longer than the timeout overall,
    # but never idle for 4 seconds in a row.
    for i in range(7):
        time.sleep(1)
        live.send(lines("all", "b"))
        assert live.wait_count(MENU, i + 2, 10), live.out
    assert live.out.count(UNLOCK_PROMPT) == 1, live.out
    # Now stay idle: the lock must follow.
    assert live.wait_count(UNLOCK_PROMPT, 2, 15), live.out
    live.finish(lines(MASTER, "q"))


def test_auto_lock_two_failures_then_success(vault_home, procs):
    live = start(procs, vault_home, ["-a", "2"], lines(MASTER))
    assert live.wait_count(MENU, 1, 30), live.out
    assert live.wait_count(UNLOCK_PROMPT, 2, 15), live.out
    live.send(lines("wrong-key-1", "wrong-key-2", MASTER))
    assert live.wait_count(MENU, 2, 30), live.out
    live.finish(lines("q"))


def test_auto_lock_three_failures_lock_out(vault_home, procs):
    live = start(procs, vault_home, ["-a", "2"], lines(MASTER))
    assert live.wait_count(MENU, 1, 30), live.out
    assert live.wait_count(UNLOCK_PROMPT, 2, 15), live.out
    live.send(lines("wrong-key-1", "wrong-key-2", "wrong-key-3", MASTER, "q"))
    live.finish(timeout=30)
    out = live.out
    assert out.count(MENU) == 1, out
    assert LOCKOUT_RE.search(after(out, MENU)), out


# ---------------------------------------------------------------- manual lock

def _menu_block(out):
    start_ = out.find(MENU)
    end = out.find(">", start_)
    return out[start_:end]


def test_menu_advertises_lock_command(vault_home):
    r = run(vault_home, lines(MASTER, "q"))
    block = _menu_block(r.out)
    assert re.search(r"\[l\]", block, re.IGNORECASE), r
    assert "lock" in block.lower(), r


@pytest.mark.parametrize("cmd", ["l", "L"])
def test_lock_command_locks_and_reauthenticates(vault_home, cmd):
    r = run(vault_home, lines(MASTER, cmd, MASTER, "q"))
    out = r.out
    assert out.count(MENU) == 2, r
    assert out.count(UNLOCK_PROMPT) == 2, r
    tail = after(out, MENU)
    # Lock message then the full banner again before the master key prompt.
    before_prompt = tail[:tail.find(UNLOCK_PROMPT)]
    assert "locked" in before_prompt.lower(), r
    assert FULL_BANNER in before_prompt, r
    assert "Vault Password Manager" in before_prompt, r


def test_lock_command_two_failures_then_success(vault_home):
    r = run(vault_home, lines(MASTER, "l", "bad-key-1", "bad-key-2", MASTER, "q"))
    assert r.out.count(MENU) == 2, r


def test_lock_command_three_failures_lock_out(vault_home):
    r = run(vault_home, lines(MASTER, "l", "bad-key-1", "bad-key-2", "bad-key-3",
                              MASTER, "q"))
    assert r.out.count(MENU) == 1, r
    assert LOCKOUT_RE.search(after(r.out, MENU)), r


def test_lock_command_keeps_vault_contents(vault_home):
    s = lines(MASTER, "a", "GitHub", "https://github.com", "alice", "Pw-1", "",
              "l", MASTER, "q")
    r = run(vault_home, s)
    assert "1 saved in the vault" in after(r.out, UNLOCK_PROMPT, 2), r


# ---------------------------------------------------------------- erase mode

def test_erase_confirm_yes_deletes_both_files(vault_home):
    vpath, cpath = default_paths(vault_home)
    assert vpath.is_file() and cpath.is_file()
    r = run(vault_home, lines("y"), args=["-e"])
    assert YN_RE.search(r.out) and "y / n" in r.out, r
    assert not vpath.exists(), r
    assert not cpath.exists(), r
    assert MENU not in r.out, r
    assert re.search(r"delet|eras", r.out, re.IGNORECASE), r
    assert r.returncode == 0, r


@pytest.mark.parametrize("answer", ["n", ""])
def test_erase_declined_or_default_keeps_files(vault_home, answer):
    vpath, cpath = default_paths(vault_home)
    vbytes, cbytes = vpath.read_bytes(), cpath.read_bytes()
    r = run(vault_home, lines(answer), args=["-e"])
    assert "y / n" in r.out, r
    assert vpath.read_bytes() == vbytes, r
    assert cpath.read_bytes() == cbytes, r
    assert MENU not in r.out, r
    # still usable afterwards
    r2 = run(vault_home, lines(MASTER, "q"))
    assert "0 saved in the vault" in r2.out, r2


def test_erase_reprompts_on_invalid_answer(vault_home):
    vpath, cpath = default_paths(vault_home)
    r = run(vault_home, lines("maybe", "yes", "y"), args=["-e"])
    assert r.out.count("y / n") >= 3, r
    assert not vpath.exists() and not cpath.exists(), r


def test_erase_invalid_then_enter_keeps_files(vault_home):
    vpath, cpath = default_paths(vault_home)
    r = run(vault_home, lines("x", ""), args=["-e"])
    assert r.out.count("y / n") >= 2, r
    assert vpath.is_file() and cpath.is_file(), r


def test_erase_does_not_unlock_or_show_menu(vault_home):
    r = run(vault_home, lines("y"), args=["-e"])
    assert UNLOCK_PROMPT not in r.out, r
    assert MENU not in r.out, r


def test_erase_uses_custom_paths(vault_home, tmp_path):
    vpath = tmp_path / "custom" / "v.dat"
    cpath = tmp_path / "custom" / "c.json"
    args = ["-v", vpath, "-c", cpath]
    run(vault_home, lines(MASTER, MASTER, MASTER, "q"), args=args)
    assert vpath.is_file() and cpath.is_file()
    dv, dc = default_paths(vault_home)
    dvb, dcb = dv.read_bytes(), dc.read_bytes()
    r = run(vault_home, lines("y"), args=[*args, "-e"])
    assert not vpath.exists() and not cpath.exists(), r
    assert dv.read_bytes() == dvb and dc.read_bytes() == dcb, r


def test_after_erase_next_run_creates_new_vault(vault_home):
    run(vault_home, lines("y"), args=["-e"])
    r = run(vault_home, lines("another-key-9", "another-key-9", "another-key-9", "q"))
    assert "welcome" in r.out.lower(), r
    assert "0 saved in the vault" in r.out, r


# ---------------------------------------------------------------- change key advisory

def test_change_key_flag_prints_guidance_and_exits(vault_home):
    vpath, cpath = default_paths(vault_home)
    vbytes, cbytes = vpath.read_bytes(), cpath.read_bytes()
    r = run(vault_home, "", args=["-k"])
    low = r.out.lower()
    assert "export" in low and "import" in low and "json" in low, r
    assert "new vault" in low, r
    assert UNLOCK_PROMPT not in r.out, r
    assert MENU not in r.out, r
    assert r.returncode == 0, r
    assert vpath.read_bytes() == vbytes and cpath.read_bytes() == cbytes


def test_change_key_flag_does_not_consume_input(vault_home):
    r = run(vault_home, lines(MASTER, "q"), args=["-k"])
    assert UNLOCK_PROMPT not in r.out, r
    assert MENU not in r.out, r


# ---------------------------------------------------------------- integrity guard

def test_missing_config_with_existing_vault_errors(vault_home):
    vpath, cpath = default_paths(vault_home)
    vbytes = vpath.read_bytes()
    cpath.unlink()
    r = run(vault_home, lines(MASTER, MASTER, MASTER, "q"))
    assert r.returncode != 0, r
    low = r.out.lower()
    assert "config" in low and "restore" in low, r
    assert "error" in low, r
    assert MENU not in r.out, r
    assert "welcome" not in low, r
    assert vpath.read_bytes() == vbytes
    assert not cpath.exists()


def test_missing_custom_config_with_existing_vault_errors(home, tmp_path):
    vpath = tmp_path / "q" / "v.dat"
    cpath = tmp_path / "q" / "c.json"
    args = ["-v", vpath, "-c", cpath]
    run(home, lines(MASTER, MASTER, MASTER, "q"), args=args)
    cpath.unlink()
    r = run(home, lines(MASTER, "q"), args=args)
    assert r.returncode != 0, r
    assert "restore" in r.out.lower(), r
    assert MENU not in r.out, r
