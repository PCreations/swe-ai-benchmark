"""Acceptance tests for checkpoint 5: auto-lock, manual lock command, erase
mode (-e), change-master-key advisory (-k) and the startup integrity guard."""
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from conftest import MASTER, SCRIPT, add_cmds, vault_files
from test_keyboard_clipboard import make_env, wait_for

TIMEOUT = 40
MENU = "saved in the vault"
PAYLOAD = Path(".vault") / ".secure.db"
CONFIG = Path(".vault") / "config.json"
MASTER_PROMPT = re.compile(r"master key:", re.I)
YN_MARKER = re.compile(r"[\[(]\s*y\s*/\s*n\s*[\])]", re.I)
BAD = "wrong-key-123"


class Res:
    def __init__(self, rc, out, timed_out):
        self.returncode, self.out, self.timed_out = rc, out, timed_out


def run_cli(home, args, lines, timeout=TIMEOUT):
    data = "".join(l + "\n" for l in lines)
    try:
        cp = subprocess.run([sys.executable, str(SCRIPT)] + list(args),
                            input=data.encode(), stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, cwd=str(home),
                            env=make_env(home, {}), timeout=timeout,
                            start_new_session=True)
    except subprocess.TimeoutExpired as e:
        return Res(None, (e.stdout or b"").decode("utf-8", "replace"), True)
    return Res(cp.returncode, cp.stdout.decode("utf-8", "replace"), False)


def setup(home, args=()):
    r = run_cli(home, list(args), [MASTER, MASTER, MASTER, "q"])
    assert not r.timed_out, r.out
    return r


class Live:
    """A running program fed line by line through a pipe."""

    def __init__(self, home, args=()):
        self.proc = subprocess.Popen([sys.executable, str(SCRIPT)] + list(args),
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, cwd=str(home),
                                     env=make_env(home, {}), start_new_session=True)
        self.chunks = []
        self.t = threading.Thread(target=self._reader, daemon=True)
        self.t.start()

    def _reader(self):
        while True:
            data = self.proc.stdout.read1(4096)
            if not data:
                return
            self.chunks.append(data)

    def text(self):
        return b"".join(self.chunks).decode("utf-8", "replace")

    def send(self, line):
        self.proc.stdin.write((line + "\n").encode())
        self.proc.stdin.flush()

    def wait_count(self, needle, n, timeout=20):
        return wait_for(lambda: self.text().count(needle) >= n, timeout)

    def close(self):
        try:
            self.proc.kill()
        except OSError:
            pass
        self.proc.wait(timeout=10)
        self.t.join(timeout=5)


def after(text, needle, nth=1):
    pos = -1
    for _ in range(nth):
        pos = text.find(needle, pos + 1)
        assert pos >= 0, text
    return text[pos + len(needle):]


def relock_sequence(segment):
    """Lock message, banner, master key prompt, then the menu again, in order."""
    return re.search(r"locked.*?Vault Password Manager.*?master key:.*?" + MENU,
                     segment, re.I | re.S)


# --------------------------------------------------------------------------
# Manual lock command
# --------------------------------------------------------------------------

def test_menu_advertises_lock_command(ready_app):
    r = ready_app.session(["q"])
    menu_line = after(r.out, MENU).lower()
    menu_line = menu_line[:menu_line.find(">")] if ">" in menu_line else menu_line
    assert "lock" in menu_line, r.out


@pytest.mark.parametrize("cmd", ["l", "L"])
def test_lock_command_relocks_and_reauthenticates(ready_app, cmd):
    r = ready_app.session([cmd, MASTER, "q"])
    assert r.returncode == 0, r.out
    tail = after(r.out, MENU)
    assert relock_sequence(tail), r.out
    assert len(MASTER_PROMPT.findall(r.out)) >= 2, r.out


def test_lock_keeps_vault_content(ready_app):
    ready_app.session(add_cmds("LockedItem", "lock.example", "locky", "pw-lock") + ["q"])
    r = ready_app.session(["l", MASTER, "all", "b", "q"])
    assert r.returncode == 0, r.out
    assert relock_sequence(after(r.out, MENU)), r.out
    tail = after(r.out, MENU, 2)
    assert "LockedItem" in tail, r.out


def test_lock_two_failures_then_success_returns_to_menu(ready_app):
    r = ready_app.session(["l", BAD, BAD, MASTER, "q"])
    assert r.returncode == 0, r.out
    tail = after(r.out, MENU)
    assert MENU in tail, r.out
    assert len(MASTER_PROMPT.findall(tail)) >= 3, r.out


def test_lock_three_failures_lock_out(ready_app):
    r = ready_app.session(["l", BAD, BAD, BAD, "q"])
    assert r.returncode not in (0, None), r.out
    tail = after(r.out, MENU)
    assert MENU not in tail, r.out
    assert len(MASTER_PROMPT.findall(tail)) == 3, r.out


def test_lock_failures_count_fresh_per_lock(ready_app):
    # A failed attempt at the initial unlock does not reduce the attempts
    # available after a later lock.
    r = ready_app.run([BAD, MASTER, "l", BAD, BAD, MASTER, "q"])
    assert not r.timed_out, r.out
    assert r.returncode == 0, r.out
    tail = after(r.out, MENU)
    assert re.search(r"locked.*?master key:.*?master key:.*?master key:.*?" + MENU,
                     tail, re.I | re.S), r.out


# --------------------------------------------------------------------------
# Automatic lock
# --------------------------------------------------------------------------

def test_auto_lock_idle_at_menu_then_reauth_returns_to_menu(app):
    setup(app.home, ["-a", "2"])
    live = Live(app.home)
    try:
        live.send(MASTER)
        assert live.wait_count(MENU, 1), live.text()
        # No input: the vault locks by itself and asks for the master key.
        assert wait_for(lambda: len(MASTER_PROMPT.findall(live.text())) >= 2, 20), \
            live.text()
        tail = after(live.text(), MENU)
        assert re.search(r"locked.*?Vault Password Manager.*?master key:", tail,
                         re.I | re.S), live.text()
        live.send(MASTER)
        assert live.wait_count(MENU, 2), live.text()
        live.send("q")
        assert wait_for(lambda: live.proc.poll() is not None, 15), live.text()
        assert live.proc.returncode == 0, live.text()
    finally:
        live.close()


def test_auto_lock_flag_applies_in_same_run(app):
    setup(app.home)
    live = Live(app.home, ["-a", "2"])
    try:
        live.send(MASTER)
        assert live.wait_count(MENU, 1), live.text()
        assert wait_for(lambda: re.search(r"locked", after(live.text(), MENU), re.I)
                        and MASTER_PROMPT.search(after(live.text(), MENU)), 20), live.text()
    finally:
        live.close()


def test_auto_lock_timer_resets_on_interaction(app):
    setup(app.home, ["-a", "4"])
    live = Live(app.home)
    try:
        live.send(MASTER)
        assert live.wait_count(MENU, 1), live.text()
        # Interact every ~1.5 s for ~9 s: well past the 4 s timeout overall,
        # but never idle long enough to lock.
        for i, cmd in enumerate(["s", "b", "s", "b", "s", "b"]):
            time.sleep(1.5)
            live.send(cmd)
        assert live.wait_count(MENU, 4), live.text()
        assert not re.search(r"locked", live.text(), re.I), live.text()
        assert len(MASTER_PROMPT.findall(live.text())) == 1, live.text()
        # Then idling locks it.
        assert wait_for(lambda: re.search(r"locked", live.text(), re.I), 20), live.text()
    finally:
        live.close()


def test_auto_lock_after_idle_in_submenu(app):
    setup(app.home, ["-a", "2"])
    live = Live(app.home)
    try:
        live.send(MASTER)
        assert live.wait_count(MENU, 1), live.text()
        live.send("s")
        assert wait_for(lambda: "search query" in live.text().lower(), 15), live.text()
        time.sleep(3.5)
        # Idle past the timeout inside the search prompt. Whatever is typed
        # now must not run as a command: "q" would otherwise quit unlocked.
        live.send("zzz-nothing\nq")
        assert wait_for(lambda: re.search(r"locked", after(live.text(), MENU), re.I)
                        and MASTER_PROMPT.search(after(live.text(), MENU)), 20), live.text()
        live.send(MASTER)
        assert live.wait_count(MENU, 2), live.text()
    finally:
        live.close()


# --------------------------------------------------------------------------
# Erase mode
# --------------------------------------------------------------------------

def test_erase_yes_deletes_vault_and_config(app):
    setup(app.home)
    assert (app.home / PAYLOAD).is_file() and (app.home / CONFIG).is_file()
    r = run_cli(app.home, ["-e"], ["y"])
    assert not r.timed_out, r.out
    assert YN_MARKER.search(r.out), r.out
    assert not MASTER_PROMPT.search(r.out), r.out
    assert not (app.home / PAYLOAD).exists(), r.out
    assert not (app.home / CONFIG).exists(), r.out
    assert re.search(r"delet|eras|remov", after(r.out, "y / n") if "y / n" in r.out
                     else r.out, re.I), r.out
    assert MENU not in r.out, r.out


@pytest.mark.parametrize("answers", [[""], ["n"]])
def test_erase_default_no_keeps_files(app, answers):
    setup(app.home)
    before = vault_files(app.home)
    r = run_cli(app.home, ["-e"], answers)
    assert not r.timed_out, r.out
    assert YN_MARKER.search(r.out), r.out
    assert vault_files(app.home) == before, r.out
    assert MENU not in r.out, r.out
    assert not MASTER_PROMPT.search(r.out), r.out


def test_erase_invalid_answer_reprompts_then_yes(app):
    setup(app.home)
    r = run_cli(app.home, ["-e"], ["maybe", "yes please", "y"])
    assert not r.timed_out, r.out
    assert len(YN_MARKER.findall(r.out)) >= 3, r.out
    assert not (app.home / PAYLOAD).exists(), r.out
    assert not (app.home / CONFIG).exists(), r.out


def test_erase_invalid_answer_then_empty_keeps_files(app):
    setup(app.home)
    before = vault_files(app.home)
    r = run_cli(app.home, ["-e"], ["maybe", ""])
    assert not r.timed_out, r.out
    assert len(YN_MARKER.findall(r.out)) >= 2, r.out
    assert vault_files(app.home) == before, r.out


def test_erase_uses_custom_paths(app):
    setup(app.home)
    default_before = vault_files(app.home)
    v = app.home / "alt" / "store.db"
    c = app.home / "alt" / "meta.json"
    args = ["-v", str(v), "-c", str(c)]
    setup(app.home, args)
    assert v.is_file() and c.is_file()
    r = run_cli(app.home, args + ["-e"], ["y"])
    assert not r.timed_out, r.out
    assert not v.exists(), r.out
    assert not c.exists(), r.out
    assert vault_files(app.home) == default_before, r.out


def test_erase_then_next_run_starts_setup(app):
    setup(app.home)
    r = run_cli(app.home, ["-e"], ["y"])
    assert not r.timed_out, r.out
    r = run_cli(app.home, [], [MASTER, MASTER, MASTER, "q"])
    assert not r.timed_out, r.out
    assert "welcome" in r.out.lower(), r.out


# --------------------------------------------------------------------------
# Change master key advisory
# --------------------------------------------------------------------------

def test_change_key_flag_prints_guidance_without_unlocking(app):
    setup(app.home)
    before = vault_files(app.home)
    r = run_cli(app.home, ["-k"], [])
    assert not r.timed_out, r.out
    assert r.returncode == 0, r.out
    low = r.out.lower()
    assert "export" in low and "import" in low and "json" in low, r.out
    assert re.search(r"new vault", low), r.out
    assert not MASTER_PROMPT.search(r.out), r.out
    assert MENU not in r.out, r.out
    assert vault_files(app.home) == before


def test_change_key_flag_guidance_order(app):
    setup(app.home)
    r = run_cli(app.home, ["-k"], [MASTER, "q"])
    assert not r.timed_out, r.out
    low = r.out.lower()
    i_exp, i_new, i_imp = low.find("export"), low.find("new vault"), low.rfind("import")
    assert 0 <= i_exp < i_new < i_imp, r.out
    assert MENU not in r.out, r.out


# --------------------------------------------------------------------------
# Integrity guard
# --------------------------------------------------------------------------

def test_missing_config_error_advises_restore(app):
    setup(app.home)
    (app.home / CONFIG).unlink()
    r = run_cli(app.home, [], [MASTER, MASTER, MASTER, "q"])
    assert not r.timed_out, r.out
    assert r.returncode != 0, r.out
    low = r.out.lower()
    assert "config" in low and "restore" in low, r.out
    assert not MASTER_PROMPT.search(r.out), r.out
    assert (app.home / PAYLOAD).is_file()
    assert not (app.home / CONFIG).exists()


def test_missing_custom_config_error_advises_restore(app):
    v = app.home / "alt" / "store.db"
    c = app.home / "alt" / "meta.json"
    args = ["-v", str(v), "-c", str(c)]
    setup(app.home, args)
    c.unlink()
    r = run_cli(app.home, args, [MASTER, MASTER, MASTER, "q"])
    assert not r.timed_out, r.out
    assert r.returncode != 0, r.out
    low = r.out.lower()
    assert "config" in low and "restore" in low, r.out
    assert not MASTER_PROMPT.search(r.out), r.out
    assert v.is_file() and not c.exists()
