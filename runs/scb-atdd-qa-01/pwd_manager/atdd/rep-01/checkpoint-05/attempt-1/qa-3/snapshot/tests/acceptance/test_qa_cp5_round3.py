"""QA round 3 for checkpoint 5.

Item view: QA presses the copy key of a field the secret does not have.
The program used to answer "Nothing to copy: the <field> is empty.", which
advertises a copy action (and names the missing field) on the item view of
a secret that offers no such action. A key for an unavailable action must
be handled like any other invalid choice: no "copy" wording, no mention of
the missing field as an action.

Search: Tab completion of names containing word-breaking characters (@, #, ?)
on a real terminal (stdin and stdout on the same pty, TERM=dumb), typed
without pausing after the prompt appears.
"""
import os
import re
import select
import subprocess
import sys
import time

import pytest

from conftest import MASTER, PROGRAM
from test_qa_cp5_round1 import plain


def _add(v, name, url="", login="", pw=""):
    r = v.session(v.add_secret(name, url, login, pw) + ["q"])
    assert r.returncode == 0, r.output


def _after_item(out, name):
    text = plain(out).lower()
    return text[text.index(name.lower()):]


@pytest.mark.parametrize("url,login,pw,absent_keys,absent_words", [
    ("", "onlylogin", "", ["p", "u", "o"], ["password", "url"]),
    ("https://pu.example", "", "pw1", ["l"], ["login"]),
    ("", "", "pw1", ["l", "u"], ["login", "url"]),
    ("https://u.example", "", "", ["l", "p", "o"], ["login", "password"]),
])
def test_unavailable_item_action_key_does_not_advertise_copy(ready_vault, url, login, pw,
                                                             absent_keys, absent_words):
    name = "ActionItemR3"
    _add(ready_vault, name, url, login, pw)
    r = ready_vault.session(["s", name, *absent_keys, "b", "q"])
    assert r.returncode == 0, r.output
    tail = _after_item(r.output, name)
    for line in tail.splitlines():
        if "copy" in line or "show" in line:
            for word in absent_words:
                assert word not in line, (word, line, tail)
    assert "nothing to copy" not in tail, tail
    assert "nothing to show" not in tail, tail


def test_item_without_copyable_fields_never_mentions_copy(ready_vault):
    name = "BareItemR3"
    _add(ready_vault, name)
    r = ready_vault.session(["s", name, "l", "p", "u", "o", "b", "q"])
    assert r.returncode == 0, r.output
    whole = plain(r.output).lower()
    assert "copy" not in whole, whole
    assert "password is empty" not in whole, whole


# ------------------------------------------------------------ full terminal tab completion

class FullPty:
    def __init__(self, home, budget=40):
        import fcntl
        import pty
        import struct
        import termios
        self.deadline = time.monotonic() + budget
        self.fd, slave = pty.openpty()
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 160, 0, 0))
        except OSError:
            pass
        env = dict(os.environ)
        env.update(HOME=str(home), USERPROFILE=str(home), TERM="dumb",
                   PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")

        def make_ctty():
            os.setsid()
            try:
                fcntl.ioctl(0, termios.TIOCSCTTY, 0)
            except OSError:
                pass

        self.proc = subprocess.Popen([sys.executable, str(PROGRAM)], stdin=slave,
                                     stdout=slave, stderr=slave, cwd=str(home), env=env,
                                     preexec_fn=make_ctty, close_fds=True)
        os.close(slave)
        os.set_blocking(self.fd, False)
        self.buf = b""
        self.eof = False

    def _pump(self, timeout):
        if self.eof:
            return False
        left = max(0.0, min(timeout, self.deadline - time.monotonic()))
        r, _, _ = select.select([self.fd], [], [], left)
        if r:
            try:
                data = os.read(self.fd, 65536)
            except BlockingIOError:
                return True
            except OSError:
                data = b""
            if not data:
                self.eof = True
                return False
            self.buf += data
        return True

    @property
    def text(self):
        return plain(self.buf.decode("utf-8", "replace"))

    def expect(self, regex, start=0, timeout=10):
        pat = re.compile(regex)
        end = min(time.monotonic() + timeout, self.deadline)
        while True:
            m = pat.search(self.text, start)
            if m:
                return m
            if time.monotonic() >= end or not self._pump(0.1):
                break
        m = pat.search(self.text, start)
        if m:
            return m
        raise AssertionError("did not see %r; output:\n%s" % (pat.pattern, self.text[-3000:]))

    def write(self, s):
        data = s.encode()
        while data:
            if time.monotonic() > self.deadline:
                raise AssertionError("could not send input:\n" + self.text[-3000:])
            try:
                n = os.write(self.fd, data)
                data = data[n:]
            except BlockingIOError:
                self._pump(0.05)

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            pass
        try:
            os.close(self.fd)
        except OSError:
            pass


@pytest.fixture
def portal_vault(ready_vault):
    v = ready_vault
    r = v.session(v.add_secret("portal@work", "", "", "pw-at")
                  + v.add_secret("portal#prod", "", "", "pw-hash")
                  + v.add_secret("portal?prod", "", "", "pw-q")
                  + ["q"])
    assert r.returncode == 0, r.output
    assert "3 saved in the vault" in plain(r.output), r.output
    return v


@pytest.mark.parametrize("typed,full", [
    ("portal@", "portal@work"),
    ("portal#", "portal#prod"),
    ("portal?", "portal?prod"),
])
def test_search_tab_completion_breaking_char_on_full_terminal(portal_vault, typed, full):
    pytest.importorskip("pty")
    s = FullPty(portal_vault.home)
    try:
        s.expect(r"(?i)master key")
        s.write(MASTER + "\r")
        s.expect(r"saved in the vault")
        s.write("s\r")
        start = s.expect(r"(?i)search query").end()
        s.write(typed + "\t")
        s.expect(re.escape(full), start, timeout=10)
        s.write("\r")
        s.expect(r"\(e\)dit", start, timeout=10)
        s.write("b\r")
        s.write("q\r")
        s.expect(r"Goodbye", start, timeout=10)
    finally:
        s.close()
