"""Acceptance tests: auto-lock, manual lock, erase mode, master-key advisory,
config integrity guard (checkpoint 5)."""

import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from conftest import MASTER, PROGRAM, run_program, snapshot, vault_dir
from test_flags_import_export import run_args

MENU = "saved in the vault"
BIG_BANNER_LINE = "=" * 46
PROMPT = "Enter master key"


def banner_count(out):
    return sum(1 for line in out.splitlines() if line.strip() == BIG_BANNER_LINE) // 2


# ---------------------------------------------------------------- live process helper


class Live:
    """Program driven through pipes with timed input; output collected by a thread."""

    def __init__(self, home, args):
        env = dict(os.environ)
        env.update(HOME=str(home), USERPROFILE=str(home), TERM="dumb",
                   PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        for k in ("WAYLAND_DISPLAY", "DISPLAY"):
            env.pop(k, None)
        self.proc = subprocess.Popen([sys.executable, str(PROGRAM)] + list(args),
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, env=env, cwd=str(home),
                                     start_new_session=True)
        self._buf = []
        self._lock = threading.Lock()
        self._t = threading.Thread(target=self._pump, daemon=True)
        self._t.start()

    def _pump(self):
        while True:
            chunk = self.proc.stdout.read1(4096) if hasattr(self.proc.stdout, "read1") \
                else self.proc.stdout.read(1)
            if not chunk:
                return
            with self._lock:
                self._buf.append(chunk)

    @property
    def out(self):
        with self._lock:
            return b"".join(self._buf).decode("utf-8", "replace")

    def send(self, line):
        self.proc.stdin.write((line + "\n").encode("utf-8"))
        self.proc.stdin.flush()

    def wait_for(self, predicate, timeout=15):
        end = time.time() + timeout
        while time.time() < end:
            if predicate(self.out):
                return True
            time.sleep(0.05)
        return predicate(self.out)

    def wait_count(self, text, n, timeout=15):
        return self.wait_for(lambda o: o.count(text) >= n, timeout)

    def finish(self, timeout=15):
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self._t.join(timeout=5)
        return self.proc.returncode

    def __repr__(self):
        return "<Live out=%r>" % self.out[-3000:]


@pytest.fixture
def live():
    procs = []

    def _start(home, args=()):
        p = Live(home, args)
        procs.append(p)
        return p

    yield _start
    for p in procs:
        if p.proc.poll() is None:
            p.proc.kill()
            p.proc.wait()


# ---------------------------------------------------------------- auto-lock


def test_idle_at_main_menu_locks_without_further_input(initialized_home, live):
    p = live(initialized_home, ["-a", "2"])
    assert p.wait_count(PROMPT, 1), p
    p.send(MASTER)
    assert p.wait_count(MENU, 1), p
    # no input at all: the vault must lock on its own and ask for the key again
    assert p.wait_count(PROMPT, 2, timeout=12), p
    after = p.out[p.out.find(MENU):]
    assert "lock" in after.lower(), p
    assert banner_count(p.out) >= 2, "the application banner must be shown again on lock"
    p.send(MASTER)
    assert p.wait_count(MENU, 2), p
    p.send("q")
    assert p.finish() == 0, p


def test_auto_lock_does_not_happen_before_timeout(initialized_home, live):
    p = live(initialized_home, ["-a", "6"])
    assert p.wait_count(PROMPT, 1), p
    p.send(MASTER)
    assert p.wait_count(MENU, 1), p
    time.sleep(2)
    assert p.out.count(PROMPT) == 1, p
    p.send("q")
    assert p.finish() == 0, p


def test_auto_lock_uses_persisted_value_from_config(initialized_home, live):
    r = run_args(initialized_home, ["-a", "2"], [MASTER, "q"])
    assert r.returncode == 0, r
    p = live(initialized_home, [])  # no flag: the configured 2 s value applies
    assert p.wait_count(PROMPT, 1), p
    p.send(MASTER)
    assert p.wait_count(MENU, 1), p
    assert p.wait_count(PROMPT, 2, timeout=12), p
    p.send(MASTER)
    assert p.wait_count(MENU, 2), p
    p.send("q")
    assert p.finish() == 0, p


def test_interaction_resets_inactivity_timer(initialized_home, live):
    p = live(initialized_home, ["-a", "3"])
    assert p.wait_count(PROMPT, 1), p
    p.send(MASTER)
    assert p.wait_count(MENU, 1), p
    # interact every ~1 s for ~6 s: twice the timeout, but never 3 s idle
    for _ in range(6):
        time.sleep(1)
        p.send("cat")
        p.send("b")
    time.sleep(0.5)
    assert p.out.count(PROMPT) == 1, p
    p.send("q")
    assert p.finish() == 0, p


def test_timer_resets_after_reauthentication(initialized_home, live):
    p = live(initialized_home, ["-a", "2"])
    assert p.wait_count(PROMPT, 1), p
    p.send(MASTER)
    assert p.wait_count(PROMPT, 2, timeout=12), p
    p.send(MASTER)
    assert p.wait_count(MENU, 2), p
    t0 = time.time()
    # after re-authentication the vault locks again after another full period
    assert p.wait_count(PROMPT, 3, timeout=12), p
    assert time.time() - t0 >= 1.0, "timer was not reset after re-authentication"
    p.send(MASTER)
    assert p.wait_count(MENU, 3), p
    p.send("q")
    assert p.finish() == 0, p


def test_auto_lock_three_failures_lock_out(initialized_home, live):
    p = live(initialized_home, ["-a", "2"])
    assert p.wait_count(PROMPT, 1), p
    p.send(MASTER)
    assert p.wait_count(PROMPT, 2, timeout=12), p
    for _ in range(3):
        p.send("wrong-key-xyz")
    rc = p.finish()
    assert rc != 0, p
    tail = p.out[p.out.rfind(MENU):]
    assert MENU not in tail[len(MENU):], "must not return to the menu after lockout"


def test_idle_in_sub_prompt_requires_reauthentication(initialized_home, live):
    p = live(initialized_home, ["-a", "2"])
    assert p.wait_count(PROMPT, 1), p
    p.send(MASTER)
    assert p.wait_count(MENU, 1), p
    p.send("s")
    assert p.wait_count("search query", 1), p
    time.sleep(3.5)
    if p.out.count(PROMPT) < 2:
        p.send("b")  # implementation checks the timeout on the next input
    assert p.wait_count(PROMPT, 2, timeout=12), p
    p.send(MASTER)
    assert p.wait_count(MENU, 2), p
    p.send("q")
    assert p.finish() == 0, p


# ---------------------------------------------------------------- manual lock


def _menu_line(out):
    lines = [l for l in out.splitlines() if "[s]" in l and "[q]" in l]
    assert lines, out
    return lines[-1]


def test_menu_advertises_lock_command(initialized_home):
    r = run_program(initialized_home, [MASTER, "q"])
    line = _menu_line(r.out)
    assert re.search(r"[\[(]l[\])]", line, re.I), line
    assert "lock" in line.lower(), line


@pytest.mark.parametrize("key", ["l", "L"])
def test_manual_lock_requires_reauthentication(initialized_home, key):
    r = run_program(initialized_home, [MASTER, key, MASTER, "q"])
    assert r.returncode == 0, r
    assert r.out.count(PROMPT) == 2, r
    assert banner_count(r.out) == 2, r
    second = r.out[r.out.find(PROMPT) + 1:]
    second = second[second.find(PROMPT):]
    assert MENU in second, "a successful re-authentication returns to the main menu"
    first_menu = r.out.find(MENU)
    assert "lock" in r.out[first_menu:r.out.rfind(PROMPT)].lower(), r


def test_manual_lock_wrong_then_right_key(initialized_home):
    r = run_program(initialized_home, [MASTER, "l", "bad-key-1", "bad-key-2", MASTER, "q"])
    assert r.returncode == 0, r
    assert r.out.count(PROMPT) == 4, r
    assert MENU in r.out[r.out.rfind(PROMPT):], r


def test_manual_lock_three_failures_exit_nonzero(initialized_home):
    r = run_program(initialized_home, [MASTER, "l", "bad-1", "bad-2", "bad-3", "q"])
    assert r.returncode != 0, r
    assert r.out.count(PROMPT) == 4, r
    assert MENU not in r.out[r.out.rfind(PROMPT):], r


def test_manual_lock_keeps_vault_data(initialized_home):
    run_program(initialized_home, [MASTER, "a", "Keep", "k.example", "ku", "kp", "", "q"])
    r = run_program(initialized_home, [MASTER, "l", MASTER, "all", "b", "q"])
    assert r.returncode == 0, r
    assert "Keep" in r.out[r.out.rfind(PROMPT):], r


# ---------------------------------------------------------------- erase mode


def _files(home):
    return sorted(snapshot(home))


def test_erase_yes_deletes_vault_and_config(initialized_home):
    assert {"vault.enc", "config.json"} <= set(_files(initialized_home))
    r = run_args(initialized_home, ["-e"], ["y"])
    assert r.returncode == 0, r
    assert "y / n" in r.out, r
    d = vault_dir(initialized_home)
    assert not (d / "vault.enc").exists(), r
    assert not (d / "config.json").exists(), r
    after = r.out[r.out.find("y / n"):].lower()
    assert "delet" in after or "erase" in after or "removed" in after, r
    assert MENU not in r.out, r


@pytest.mark.parametrize("answer", ["", "n", "N"])
def test_erase_default_and_no_keep_files(initialized_home, answer):
    before = snapshot(initialized_home)
    r = run_args(initialized_home, ["-e"], [answer])
    assert "y / n" in r.out, r
    assert snapshot(initialized_home) == before, r
    assert MENU not in r.out, r
    assert r.out.count("y / n") == 1, r


def test_erase_reprompts_on_invalid_answer(initialized_home):
    before = snapshot(initialized_home)
    r = run_args(initialized_home, ["-e"], ["maybe", "yes", "x", "y"])
    assert r.returncode == 0, r
    assert r.out.count("y / n") == 4, r
    assert before
    d = vault_dir(initialized_home)
    assert not (d / "vault.enc").exists()
    assert not (d / "config.json").exists()


def test_erase_reprompt_then_enter_keeps_files(initialized_home):
    before = snapshot(initialized_home)
    r = run_args(initialized_home, ["-e"], ["what", ""])
    assert r.out.count("y / n") == 2, r
    assert snapshot(initialized_home) == before, r


def test_erase_does_not_ask_for_master_key_and_exits(initialized_home):
    r = run_args(initialized_home, ["-e"], ["y", "q"])
    assert r.returncode == 0, r
    assert PROMPT not in r.out, r
    assert "Welcome" not in r.out, "erase must not run vault setup"
    assert not (vault_dir(initialized_home) / "vault.enc").exists()


def test_erase_uses_custom_paths(home, tmp_path):
    vpath = tmp_path / "custom" / "my.vault"
    cpath = tmp_path / "custom" / "my.config"
    r = run_args(home, ["-v", vpath, "-c", cpath], [MASTER, MASTER, MASTER, "q"])
    assert r.returncode == 0, r
    assert vpath.exists() and cpath.exists()
    # a default vault too, which must not be touched
    run_program(home, [MASTER, MASTER, MASTER, "q"])
    default_before = snapshot(home)
    assert default_before
    r = run_args(home, ["-v", vpath, "-c", cpath, "-e"], ["y"])
    assert r.returncode == 0, r
    assert not vpath.exists(), r
    assert not cpath.exists(), r
    assert snapshot(home) == default_before


def test_erase_then_next_start_runs_setup(initialized_home):
    r = run_args(initialized_home, ["-e"], ["y"])
    assert r.returncode == 0, r
    r = run_program(initialized_home, [MASTER, MASTER, MASTER, "q"])
    assert "Welcome" in r.out, r


# ---------------------------------------------------------------- master key advisory


def test_change_key_flag_prints_guidance_and_exits(initialized_home):
    before = snapshot(initialized_home)
    r = run_args(initialized_home, ["-k"], [MASTER, "q"])
    assert r.returncode == 0, r
    low = r.out.lower()
    assert "export" in low, r
    assert "import" in low, r
    assert "json" in low, r
    assert "new vault" in low, r
    assert low.find("export") < low.rfind("import"), r
    assert PROMPT not in r.out, "-k must not unlock the vault"
    assert MENU not in r.out, r
    assert snapshot(initialized_home) == before


def test_change_key_flag_does_not_create_vault(home):
    r = run_args(home, ["-k"], [])
    assert r.returncode == 0, r
    assert "export" in r.out.lower(), r
    assert not (vault_dir(home) / "vault.enc").exists()
    assert "Welcome" not in r.out, r


# ---------------------------------------------------------------- integrity guard


def _guard_ok(r):
    assert r.returncode != 0, r
    low = r.out.lower()
    assert "config" in low, r
    assert "restore" in low, r
    assert MENU not in r.out, r
    assert "Welcome" not in r.out, r


def test_missing_config_with_existing_vault_errors(initialized_home):
    (vault_dir(initialized_home) / "config.json").unlink()
    payload = (vault_dir(initialized_home) / "vault.enc").read_bytes()
    r = run_program(initialized_home, [MASTER, MASTER, MASTER, "q"])
    _guard_ok(r)
    assert (vault_dir(initialized_home) / "vault.enc").read_bytes() == payload
    assert not (vault_dir(initialized_home) / "config.json").exists()


def test_missing_custom_config_with_existing_vault_errors(home, tmp_path):
    vpath = tmp_path / "v" / "vault.bin"
    cpath = tmp_path / "v" / "conf.json"
    r = run_args(home, ["-v", vpath, "-c", cpath], [MASTER, MASTER, MASTER, "q"])
    assert r.returncode == 0, r
    cpath.unlink()
    r = run_args(home, ["-v", vpath, "-c", cpath], [MASTER, MASTER, MASTER, "q"])
    _guard_ok(r)
    assert vpath.exists()
