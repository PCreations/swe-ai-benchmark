"""Acceptance tests reproducing QA round 1 failures."""
import fcntl
import os
import pty
import re
import select
import subprocess
import sys
import termios
import time

import pytest

from conftest import MASTER, SCRIPT, add_cmds, vault_files

# The main menu advertises its commands with a parenthesised letter,
# e.g. "(s)earch", "(a)dd", "(q)uit".
MENU_HINT = re.compile(r"\([a-z]\)\w")
ROW_TIMEOUT = 20


# --------------------------------------------------------------------------
# Pseudo-terminal helper
# --------------------------------------------------------------------------

def _make_ctty():
    os.setsid()
    try:
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    except OSError:
        pass


class PtyApp:
    def __init__(self, home):
        env = dict(os.environ)
        env["HOME"] = str(home)
        env["USERPROFILE"] = str(home)
        env["TERM"] = "dumb"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUNBUFFERED"] = "1"
        self.master, slave = pty.openpty()
        self.proc = subprocess.Popen(
            [sys.executable, str(SCRIPT)],
            stdin=slave, stdout=slave, stderr=slave,
            cwd=str(home), env=env, preexec_fn=_make_ctty, close_fds=True,
        )
        os.close(slave)
        self.buf = ""

    def _read_some(self, wait):
        r, _, _ = select.select([self.master], [], [], wait)
        if not r:
            return False
        try:
            data = os.read(self.master, 4096)
        except OSError:
            return None
        if not data:
            return None
        self.buf += data.decode("utf-8", "replace")
        return True

    def expect(self, pattern, timeout=ROW_TIMEOUT, flags=0):
        rx = re.compile(pattern, flags)
        deadline = time.monotonic() + timeout
        while True:
            m = rx.search(self.buf)
            if m:
                return m
            left = deadline - time.monotonic()
            if left <= 0:
                break
            if self._read_some(min(left, 0.5)) is None:
                m = rx.search(self.buf)
                if m:
                    return m
                break
        raise AssertionError("Timed out waiting for %r. Tail: %r" % (pattern, self.buf[-600:]))

    def mark(self):
        return len(self.buf)

    def expect_after(self, pos, pattern, timeout=ROW_TIMEOUT, flags=0):
        rx = re.compile(pattern, flags)
        deadline = time.monotonic() + timeout
        while True:
            m = rx.search(self.buf, pos)
            if m:
                return m
            left = deadline - time.monotonic()
            if left <= 0 or self._read_some(min(left, 0.5)) is None:
                m = rx.search(self.buf, pos)
                if m:
                    return m
                raise AssertionError(
                    "Timed out waiting for %r. Tail: %r" % (pattern, self.buf[-600:]))

    def send(self, line):
        os.write(self.master, (line + "\r").encode())

    def wait_exit(self, timeout=ROW_TIMEOUT):
        # Keep draining the pty: on macOS a process exiting on a terminal
        # blocks until its pending output has been read.
        deadline = time.monotonic() + timeout
        while self.proc.poll() is None:
            left = deadline - time.monotonic()
            if left <= 0:
                raise AssertionError("program did not exit. Tail: %r" % self.buf[-600:])
            if self._read_some(min(left, 0.2)) is None:
                time.sleep(0.05)
        return self.proc.returncode

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()
        try:
            os.close(self.master)
        except OSError:
            pass
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass


@pytest.fixture
def pty_app_factory():
    apps = []

    def make(home):
        a = PtyApp(home)
        apps.append(a)
        return a

    yield make
    for a in apps:
        a.close()


# --------------------------------------------------------------------------
# Table format
# --------------------------------------------------------------------------

HEADER_RX = re.compile(r"^\s*Item\s+Category\s+Name\s+URL\s+Login\s*$", re.M)


def test_list_table_headers_and_column_order(ready_app):
    r = ready_app.session(add_cmds("Alpha", "https://alpha.example.com", "alpha-user", "pw")
                          + ["all", "b", "q"])
    assert HEADER_RX.search(r.out), r.out
    assert re.search(r"^\s*1\s+Alpha\s+https://alpha\.example\.com\s+alpha-user$",
                     r.out, re.M), r.out


def test_listing_shows_incrementing_ids_starting_at_one(ready_app):
    cmds = (add_cmds("First", "https://one.example.com", "user-one", "p1")
            + add_cmds("Second", "https://two.example.com", "user-two", "p2")
            + add_cmds("Third", "https://three.example.com", "user-three", "p3")
            + ["all", "b", "q"])
    r = ready_app.session(cmds)
    h = HEADER_RX.search(r.out)
    assert h, r.out
    tail = r.out[h.end():]
    rows = [
        re.search(r"^\s+%d\s+%s\s+https://%s\.example\.com\s+user-%s$" % (i, n, u, u), tail, re.M)
        for i, n, u in ((1, "First", "one"), (2, "Second", "two"), (3, "Third", "three"))
    ]
    assert all(rows), r.out
    assert rows[0].start() < rows[1].start() < rows[2].start()
    assert " 1" in tail


def test_ids_continue_auto_incrementing_after_restart(ready_app):
    ready_app.session(add_cmds("Persisted First Entry", "https://persist-one.example.com",
                               "persist-one", "pw1") + ["q"])
    ready_app.session(add_cmds("Persisted Second Entry", "https://persist-two.example.com",
                               "persist-two", "pw2") + ["q"])
    r = ready_app.session(["all", "b", "q"])
    assert "2 saved in the vault" in r.out, r.out
    assert re.search(
        r"^\s*1\s+Persisted First Entry\s+https://persist-one\.example\.com\s+persist-one$",
        r.out, re.M), r.out
    assert re.search(
        r"^\s*2\s+Persisted Second Entry\s+https://persist-two\.example\.com\s+persist-two$",
        r.out, re.M), r.out


# --------------------------------------------------------------------------
# Setup messages
# --------------------------------------------------------------------------

def test_setup_accepts_exactly_eight_character_key(app):
    r = app.run(["abcdefgh", "abcdefgh", "abcdefgh", "q"])
    assert not r.timed_out, r.out
    assert vault_files(app.home)
    low = r.out.lower()
    for bad in ("at least", "too short", "characters", "error", "mismatch", "do not match"):
        assert bad not in low, (bad, r.out)
    assert "0 saved in the vault" in r.out


# --------------------------------------------------------------------------
# Hidden entries in a terminal
# --------------------------------------------------------------------------

def _setup_via_pty(make, home, key=MASTER):
    p = make(home)
    # QA (round 3) waits for the setup prompt on its own line, "master key:";
    # the former "choose a master key:" wording was a guess not in the spec.
    p.expect(r"master key:\s*$", flags=re.I | re.M)
    pos = p.mark()
    p.send(key)
    p.expect_after(pos, r"(repeat|confirm|again)[^\n]*:\s*$", flags=re.I | re.M)
    pos2 = p.mark()
    p.send(key)
    p.expect_after(pos2, r"master key:\s*$", flags=re.I | re.M)
    return p, pos


def test_setup_master_key_entries_do_not_echo(app, pty_app_factory):
    p, pos = _setup_via_pty(pty_app_factory, app.home)
    assert MASTER not in p.buf[pos:], p.buf
    assert vault_files(app.home)


def test_master_key_prompt_does_not_echo(app, pty_app_factory):
    p, _ = _setup_via_pty(pty_app_factory, app.home)
    pos = p.mark()
    p.send(MASTER)
    p.expect_after(pos, MENU_HINT.pattern)
    p.expect_after(pos, r"0 saved in the vault")
    assert MASTER not in p.buf[pos:], p.buf
    p.send("q")
    p.wait_exit()


def test_add_secret_password_entry_does_not_echo(app, pty_app_factory):
    p, _ = _setup_via_pty(pty_app_factory, app.home)
    p.send(MASTER)
    p.expect(MENU_HINT.pattern)
    secret = "TtyHiddenPw987X"
    pos = p.mark()
    for line in ("a", "TtyItem", "tty.example", "ttyuser"):
        p.send(line)
    p.expect_after(pos, r"password[^\n]*:\s*$", flags=re.I | re.M)
    pos2 = p.mark()
    p.send(secret)
    p.send("")
    p.expect_after(pos2, r"1 saved in the vault")
    assert secret not in p.buf[pos2:], p.buf
    p.send("q")
    p.wait_exit()
