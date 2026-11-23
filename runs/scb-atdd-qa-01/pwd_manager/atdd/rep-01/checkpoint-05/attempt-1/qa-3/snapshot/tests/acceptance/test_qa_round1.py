"""Acceptance tests reproducing QA round 1 findings."""
import os
import re
import select
import subprocess
import sys
import time

import pytest

from conftest import MASTER, PROGRAM

CLEAR_RE = re.compile(r"\x1b\[2J|\x1bc")
MENU_OPTION_RE = re.compile(r"\([a-z]\)\w")


def clear_count(text):
    return len(CLEAR_RE.findall(text))


def last_screen(text):
    parts = CLEAR_RE.split(text)
    return parts[-1]


# ---------------------------------------------------------------- pty helper

pty = pytest.importorskip("pty")
termios = pytest.importorskip("termios")
fcntl = pytest.importorskip("fcntl")


class PtySession:
    def __init__(self, home):
        self.master, slave = pty.openpty()
        env = dict(os.environ)
        env["HOME"] = str(home)
        env["USERPROFILE"] = str(home)
        env["TERM"] = "xterm"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUNBUFFERED"] = "1"

        def make_ctty():
            os.setsid()
            try:
                fcntl.ioctl(0, termios.TIOCSCTTY, 0)
            except OSError:
                pass

        self.proc = subprocess.Popen(
            [sys.executable, str(PROGRAM)],
            stdin=slave, stdout=slave, stderr=slave,
            cwd=str(home), env=env, preexec_fn=make_ctty, close_fds=True,
        )
        os.close(slave)
        self.buf = ""
        self.cursor = 0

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

    def expect(self, pattern, timeout=20, flags=re.I):
        """Wait for `pattern` in output produced after the previous match."""
        rx = re.compile(pattern, flags)
        deadline = time.monotonic() + timeout
        while True:
            m = rx.search(self.buf, self.cursor)
            if m:
                self.cursor = m.end()
                return
            left = deadline - time.monotonic()
            if left <= 0:
                raise AssertionError(
                    "Timed out waiting for %r. Tail: %r" % (pattern, self.buf[-600:]))
            got = self._read_some(min(left, 0.5))
            if got is None:
                m = rx.search(self.buf, self.cursor)
                if m:
                    self.cursor = m.end()
                    return
                raise AssertionError(
                    "Program ended while waiting for %r. Tail: %r" % (pattern, self.buf[-600:]))

    def send(self, line):
        os.write(self.master, (line + "\r").encode())

    def mark(self):
        return len(self.buf)

    def close(self):
        try:
            self.proc.kill()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        try:
            os.close(self.master)
        except OSError:
            pass


@pytest.fixture
def pty_session(vault):
    sessions = []

    def factory():
        s = PtySession(vault.home)
        sessions.append(s)
        return s

    yield factory
    for s in sessions:
        s.close()


# ---------------------------------------------------------------- tty: hidden input

def test_setup_master_key_entries_do_not_echo_in_tty(vault, pty_session):
    secret = "TtySetupKey77"
    s = pty_session()
    s.expect(r"welcome")
    s.expect(r"master key:\s*$")
    m = s.mark()
    s.send(secret)
    s.expect(r"confirm master key:\s*$")
    s.send(secret)
    s.expect(r"salt")
    assert secret not in s.buf[m:], s.buf


def test_master_key_prompt_does_not_echo_typed_secret(ready_vault, pty_session):
    s = pty_session()
    s.expect(r"master key:\s*$")
    m = s.mark()
    s.send(MASTER)
    s.expect(r"0 saved in the vault")
    s.expect(MENU_OPTION_RE.pattern, flags=0)
    assert MASTER not in s.buf[m:], s.buf
    s.send("q")


def test_add_secret_password_entry_does_not_echo_in_tty(ready_vault, pty_session):
    pwd = "EchoCheckPwd55"
    s = pty_session()
    s.expect(r"master key:\s*$")
    s.send(MASTER)
    s.expect(MENU_OPTION_RE.pattern, flags=0)
    s.send("a")
    s.expect(r"name:\s*$")
    s.send("ttysite")
    s.expect(r"url:\s*$")
    s.send("https://tty.example")
    s.expect(r"login:\s*$")
    s.send("ttyuser")
    s.expect(r"password:\s*$")
    m = s.mark()
    s.send(pwd)
    s.expect(r"notes")
    s.send("")
    s.expect(r"1 saved in the vault")
    assert pwd not in s.buf[m:], s.buf
    s.send("q")


# ---------------------------------------------------------------- menu wording

def test_menu_advertises_options_with_parenthesised_letters(ready_vault):
    r = ready_vault.session(["q"])
    assert not r.timed_out and r.returncode == 0, r.output
    assert "0 saved in the vault" in r.output
    assert MENU_OPTION_RE.search(r.output), r.output


# ---------------------------------------------------------------- clear screen

def test_menu_and_item_view_emit_clear_screen(ready_vault):
    v = ready_vault
    r = v.session(v.add_secret("solo", "https://solo.io", "sam", "pw", ["note-solo"])
                  + ["s", "solo", "b", "q"])
    assert not r.timed_out and r.returncode == 0, r.output
    # at least: menu (x3: start, after add, after item view) + item view
    assert clear_count(r.output) >= 2, repr(r.output[-400:])
    # the item view starts on a cleared screen
    seg = r.output[r.output.find("search query"):]
    item_screen = [p for p in CLEAR_RE.split(seg) if "note-solo" in p]
    assert item_screen, repr(seg)
    assert "search query" not in item_screen[0].lower()


def test_multi_result_invalid_selection_returns_to_menu(ready_vault):
    v = ready_vault
    lines = []
    lines += v.add_secret("alpha backup", "https://a.io", "ann", "p1", ["note-a"])
    lines += v.add_secret("beta backup", "https://b.io", "ben", "p2", ["note-b"])
    lines += v.add_secret("gamma backup", "https://g.io", "gus", "p3", ["note-g"])
    lines += v.add_secret("delta", "https://d.io", "dan", "p4", ["note-d"])
    r = v.session(lines + ["s", "backup", "4", "q"])
    assert not r.timed_out and r.returncode == 0, r.output
    low = r.output.lower()
    assert "gamma backup" in low  # the result table was shown
    # split on the raw output: lowercasing would turn ESC[2J into ESC[2j
    final = last_screen(r.output).lower()
    assert "4 saved in the vault" in final, repr(final)
    assert "gamma backup" not in final, repr(final)
    assert "note-" not in final


# ---------------------------------------------------------------- listing ids

def test_listing_shows_incrementing_ids_starting_at_one(ready_vault):
    v = ready_vault
    lines = []
    lines += v.add_secret("first-site", "https://one.io", "u-one", "p1")
    lines += v.add_secret("second-site", "https://two.io", "u-two", "p2")
    lines += v.add_secret("third-site", "https://three.io", "u-three", "p3")
    r = v.session(lines + ["all", "b", "q"])
    assert not r.timed_out and r.returncode == 0, r.output
    for item_id, name in ((1, "first-site"), (2, "second-site"), (3, "third-site")):
        rows = [l for l in r.output.splitlines() if name in l and "https://" in l]
        assert rows, r.output
        assert re.search(r"(^|[\s|])\s*%d\s" % item_id, rows[-1]), rows[-1]
        # the ID cell is padded / delimited like the other table cells
        assert (" %d" % item_id) in rows[-1], rows[-1]
