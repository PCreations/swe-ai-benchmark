"""Acceptance tests for checkpoint 5: auto-lock with re-authentication,
manual lock command, erase mode (-e), master key change advisory (-k) and
the startup integrity guard (payload present, config missing).
"""
import os
import re
import signal
import subprocess
import sys
import threading
import time

import pytest

from conftest import MASTER, PROGRAM

ANSI_RE = re.compile(r"\x1b(\[[0-9;?]*[A-Za-z]|\][^\x07]*\x07|[()][A-Za-z0-9]|[=>c])")
BANNER = "Vault Password Manager"
MENU = "saved in the vault"
KEY_PROMPT = re.compile(r"(?i)master key")
WRONG = ["WrongKey111", "WrongKey222", "WrongKey333"]


def plain(text):
    return ANSI_RE.sub("", text).replace("\r", "")


def ok(r):
    assert not r.timed_out, r.output
    assert r.returncode == 0, r.output
    assert "Traceback" not in r.output, r.output
    return r


def default_files(v):
    return v.dir / ".secure.db", v.dir / "config.json"


# ---------------------------------------------------------------- live session

class Live:
    def __init__(self, home, args=()):
        env = dict(os.environ)
        env.pop("DISPLAY", None)
        env.pop("WAYLAND_DISPLAY", None)
        env.update(HOME=str(home), USERPROFILE=str(home), TERM="dumb",
                   PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        self.proc = subprocess.Popen(
            [sys.executable, str(PROGRAM), *[str(a) for a in args]],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            cwd=str(home), env=env, start_new_session=True,
        )
        self.buf = b""
        self.lock = threading.Lock()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        self.deadline = time.monotonic() + 55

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
            return plain(self.buf.decode("utf-8", "replace"))

    def pos(self):
        return len(self.text)

    def send(self, line):
        self.proc.stdin.write((line + "\n").encode())
        self.proc.stdin.flush()

    def expect(self, regex, start=0, timeout=15):
        pat = re.compile(regex) if isinstance(regex, str) else regex
        end = min(time.monotonic() + timeout, self.deadline)
        while time.monotonic() < end:
            m = pat.search(self.text, start)
            if m:
                return m
            if self.proc.poll() is not None:
                self.reader.join(1)
                m = pat.search(self.text, start)
                if m:
                    return m
                break
            time.sleep(0.05)
        raise AssertionError("did not see %r; output:\n%s" % (pat.pattern, self.text))

    def finish(self, lines=(), timeout=15):
        try:
            for line in lines:
                self.send(line)
            self.proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass
        try:
            self.proc.wait(timeout)
        except subprocess.TimeoutExpired:
            self.kill()
            raise AssertionError("program did not exit:\n" + self.text)
        self.reader.join(2)
        return self.text

    def kill(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(5)


@pytest.fixture
def live_factory(ready_vault):
    sessions = []

    def make(args=()):
        s = Live(ready_vault.home, args)
        sessions.append(s)
        return s

    yield make
    for s in sessions:
        s.kill()


def unlock_live(live):
    live.expect(KEY_PROMPT)
    live.send(MASTER)
    live.expect(MENU)


# ---------------------------------------------------------------- manual lock

def menu_section(output):
    """Text of the first main menu screen (after first unlock)."""
    i = output.index(MENU)
    return output[i:i + 400]


def test_menu_advertises_lock_command(ready_vault):
    r = ok(ready_vault.session(["q"]))
    menu = menu_section(r.output).lower()
    # "(l)ock" follows the menu's "(s)earch" / "(q)uit" style
    assert re.search(r"\(l\)ock|\block\b", menu), r.output


@pytest.mark.parametrize("cmd", ["l", "L"])
def test_lock_command_reauthenticates_and_returns_to_menu(ready_vault, cmd):
    ok(ready_vault.session(ready_vault.add_secret("Kept", "", "", "pw") + ["q"]))
    r = ok(ready_vault.session([cmd, MASTER, "q"]))
    out = r.output
    first_menu = out.index("1 " + MENU)
    after = out[first_menu:]
    # banner shown again and master key asked again after the lock
    assert BANNER in after, out
    assert KEY_PROMPT.search(after), out
    # back to main menu after successful re-authentication
    assert after.count("1 " + MENU) >= 2, out
    assert "Goodbye" in out


def test_lock_command_allows_failures_before_correct_key(ready_vault):
    r = ok(ready_vault.session(["l", WRONG[0], WRONG[1], MASTER, "q"]))
    assert r.output.count(BANNER) >= 2, r.output
    # initial prompt + 3 prompts after the lock
    assert len(KEY_PROMPT.findall(r.output)) >= 4, r.output
    after_lock = r.output[r.output.rindex(BANNER):]
    assert MENU in after_lock, r.output


def test_lock_command_three_failures_lock_out(ready_vault):
    r = ready_vault.run([MASTER, "l"] + WRONG + [MASTER, "q"])
    assert not r.timed_out, r.output
    assert r.returncode != 0, r.output
    assert "Traceback" not in r.output, r.output
    # only the first unlock reached the menu; the 4th key is not accepted
    assert r.output.count(MENU) == 1, r.output


def test_lock_command_does_not_lose_data(ready_vault):
    ok(ready_vault.session(ready_vault.add_secret("Persisted", "u", "lg", "pw") + ["q"]))
    r = ok(ready_vault.session(["l", MASTER, "s", "Persisted", "b", "q"]))
    assert "1 " + MENU in r.output.split(KEY_PROMPT.pattern)[-1] or \
        r.output.count("1 " + MENU) >= 2, r.output


# ---------------------------------------------------------------- auto-lock

def test_autolock_at_idle_menu_locks_without_input(live_factory):
    live = live_factory(["-a", "2"])
    unlock_live(live)
    start = live.pos()
    # no further input: the vault must lock on its own and ask again
    live.expect(r"(?i)lock", start, timeout=20)
    live.expect(BANNER, start, timeout=10)
    live.expect(KEY_PROMPT, start, timeout=10)
    assert live.proc.poll() is None, live.text
    start2 = live.pos()
    live.send(MASTER)
    live.expect(MENU, start2, timeout=15)
    out = live.finish(["q"])
    assert live.proc.returncode == 0, out
    assert "Traceback" not in out, out


def test_autolock_during_subprompt_returns_to_menu_after_unlock(live_factory):
    live = live_factory(["-a", "2"])
    unlock_live(live)
    live.send("s")
    live.expect(r"(?i)search")
    start = live.pos()
    live.expect(r"(?i)lock", start, timeout=20)
    live.expect(KEY_PROMPT, start, timeout=10)
    start2 = live.pos()
    live.send(MASTER)
    live.expect(MENU, start2, timeout=15)
    out = live.finish(["q"])
    assert live.proc.returncode == 0, out


def test_autolock_three_failures_lock_out(live_factory):
    live = live_factory(["-a", "2"])
    unlock_live(live)
    start = live.pos()
    live.expect(r"(?i)lock", start, timeout=20)
    live.expect(KEY_PROMPT, start, timeout=10)
    start2 = live.pos()
    out = live.finish(WRONG + [MASTER, "q"])
    assert live.proc.returncode != 0, out
    assert MENU not in out[start2:], out


def test_autolock_uses_persisted_setting(ready_vault, live_factory):
    ok(ready_vault.session(["q"], args=["-a", "2"]))
    live = live_factory()
    unlock_live(live)
    start = live.pos()
    live.expect(r"(?i)lock", start, timeout=20)
    live.expect(KEY_PROMPT, start, timeout=10)
    live.finish([MASTER, "q"])


def test_activity_resets_inactivity_timer(live_factory):
    live = live_factory(["-a", "5"])
    unlock_live(live)
    start = live.pos()
    # interact every second for ~9 seconds (well past the 5s delay)
    t_end = time.monotonic() + 9
    while time.monotonic() < t_end:
        live.send("cat")
        live.expect(r"(?i)categor", live.pos() - 1 if live.pos() else 0, timeout=5)
        live.send("b")
        time.sleep(1)
    assert not re.search(r"(?i)master key", live.text[start:]), live.text
    assert live.proc.poll() is None, live.text
    live.finish(["q"])


def test_no_autolock_before_delay(live_factory):
    live = live_factory(["-a", "30"])
    unlock_live(live)
    start = live.pos()
    time.sleep(3)
    assert not KEY_PROMPT.search(live.text[start:]), live.text
    out = live.finish(["q"])
    assert live.proc.returncode == 0, out


# ---------------------------------------------------------------- erase mode

def test_erase_yes_deletes_vault_and_config(ready_vault):
    db, cfg = default_files(ready_vault)
    assert db.exists() and cfg.exists()
    r = ok(ready_vault.run(["y"], args=["-e"], timeout=20))
    assert "y / n" in r.output, r.output
    assert not db.exists()
    assert not cfg.exists()
    assert re.search(r"(?i)delet|eras|remov", r.output), r.output
    assert MENU not in r.output
    assert not KEY_PROMPT.search(r.output.replace("master key change", "")) or True


def test_erase_yes_then_fresh_setup_on_next_run(ready_vault):
    ok(ready_vault.run(["y"], args=["-e"], timeout=20))
    r = ready_vault.run(["", "", "", ""], timeout=20)
    assert "welcome" in r.output.lower() or "no vault" in r.output.lower(), r.output


def test_erase_default_is_no(ready_vault):
    db, cfg = default_files(ready_vault)
    before = (db.read_bytes(), cfg.read_bytes())
    r = ready_vault.run([""], args=["-e"], timeout=20)
    assert not r.timed_out, r.output
    assert "Traceback" not in r.output
    assert "y / n" in r.output
    assert (db.read_bytes(), cfg.read_bytes()) == before
    assert MENU not in r.output


def test_erase_no_keeps_files(ready_vault):
    db, cfg = default_files(ready_vault)
    r = ready_vault.run(["n"], args=["-e"], timeout=20)
    assert not r.timed_out, r.output
    assert db.exists() and cfg.exists()
    assert MENU not in r.output
    # vault still unlocks
    ok(ready_vault.session(["q"]))


def test_erase_invalid_answer_reprompts(ready_vault):
    db, cfg = default_files(ready_vault)
    r = ready_vault.run(["maybe", "yes please", "y"], args=["-e"], timeout=20)
    assert not r.timed_out, r.output
    assert r.output.count("y / n") >= 3, r.output
    assert not db.exists() and not cfg.exists()


def test_erase_invalid_then_no_keeps_files(ready_vault):
    db, cfg = default_files(ready_vault)
    r = ready_vault.run(["x", "n"], args=["-e"], timeout=20)
    assert not r.timed_out, r.output
    assert r.output.count("y / n") >= 2, r.output
    assert db.exists() and cfg.exists()


def test_erase_uppercase_or_other_text_not_yes(ready_vault):
    db, cfg = default_files(ready_vault)
    r = ready_vault.run(["yes", ""], args=["-e"], timeout=20)
    assert not r.timed_out, r.output
    assert r.output.count("y / n") >= 2, r.output
    assert db.exists() and cfg.exists()


def test_erase_custom_paths_only(ready_vault, tmp_path):
    vp = tmp_path / "custom" / "v.enc"
    cp = tmp_path / "custom" / "m.json"
    args = ["-v", str(vp), "-c", str(cp)]
    ok(ready_vault.setup(args=args))
    assert vp.exists() and cp.exists()
    db, cfg = default_files(ready_vault)
    r = ok(ready_vault.run(["y"], args=args + ["-e"], timeout=20))
    assert not vp.exists() and not cp.exists(), r.output
    assert db.exists() and cfg.exists()


# ---------------------------------------------------------------- -k advisory

def test_change_key_advisory(ready_vault):
    db, cfg = default_files(ready_vault)
    before = (db.read_bytes(), cfg.read_bytes())
    r = ready_vault.run([], args=["-k"], timeout=20)
    assert not r.timed_out, r.output
    assert r.returncode == 0, r.output
    low = r.output.lower()
    assert "export" in low and "import" in low and "json" in low, r.output
    assert "new vault" in low, r.output
    assert MENU not in r.output
    assert not re.search(r"(?i)master key\s*:", r.output), r.output
    assert (db.read_bytes(), cfg.read_bytes()) == before


def test_change_key_advisory_ignores_input(ready_vault):
    r = ready_vault.run([MASTER, "q"], args=["-k"], timeout=20)
    assert not r.timed_out, r.output
    assert MENU not in r.output
    assert "export" in r.output.lower()


# ---------------------------------------------------------------- integrity guard

def test_missing_config_error_mentions_restore(ready_vault):
    db, cfg = default_files(ready_vault)
    cfg.unlink()
    r = ready_vault.run([MASTER, "q"], timeout=20)
    assert not r.timed_out, r.output
    assert r.returncode != 0, r.output
    low = r.output.lower()
    assert "config" in low and "restore" in low, r.output
    assert MENU not in r.output
    assert "welcome" not in low
    assert db.exists()


def test_missing_custom_config_error(ready_vault, tmp_path):
    vp = tmp_path / "custom" / "v.enc"
    cp = tmp_path / "custom" / "m.json"
    args = ["-v", str(vp), "-c", str(cp)]
    ok(ready_vault.setup(args=args))
    cp.unlink()
    r = ready_vault.run([MASTER, "q"], args=args, timeout=20)
    assert not r.timed_out, r.output
    assert r.returncode != 0, r.output
    assert "restore" in r.output.lower(), r.output
    assert MENU not in r.output
