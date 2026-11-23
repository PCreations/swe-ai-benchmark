"""Acceptance tests reproducing QA round 15 failures (checkpoint 5, QA round 3).

QA's report shows an expect-style harness ("Timed out waiting for pattern
'search'"), i.e. the program runs on a terminal. The same scenarios run with
piped stdin already pass (see test_qa_round13/14), so these tests replay them
on a pseudo-terminal:
- with ``-a 2``, interactions spaced below the threshold must never lock;
- copying a password, waiting for the clipboard clear, going back and
  quitting must end the process (and the clipboard held the right value);
- Ctrl-C during the countdown leaves a clipboard changed by another app;
- a full session for a secret without a login never offers a login action,
  and a secret with no login/password/URL never shows a copy section.
"""
import os
import re
import signal
import subprocess
import sys
import time

import pytest

from conftest import MASTER, SCRIPT, add_cmds
from test_qa_round1 import PtyApp, _make_ctty
from test_keyboard_clipboard import Clip, make_env, wait_for

PW = "Zq7#wLp2!mX9vR4tK"


class ArgPty(PtyApp):
    def __init__(self, home, args, extra_env):
        import pty
        self.master, slave = pty.openpty()
        self.proc = subprocess.Popen(
            [sys.executable, str(SCRIPT)] + list(args),
            stdin=slave, stdout=slave, stderr=slave, cwd=str(home),
            env=make_env(home, extra_env), preexec_fn=_make_ctty, close_fds=True)
        os.close(slave)
        self.buf = ""

    def type(self, text):
        os.write(self.master, text.encode())

    def wait_exit(self, seconds):
        deadline = time.monotonic() + seconds
        while self.proc.poll() is None and time.monotonic() < deadline:
            self._read_some(0.1)
        return self.proc.poll()


@pytest.fixture
def ptys():
    apps = []

    def make(home, args=(), extra_env=None):
        a = ArgPty(home, args, extra_env or {})
        apps.append(a)
        return a

    yield make
    for a in apps:
        try:
            a.close()
        except Exception:
            if a.proc.poll() is None:
                a.proc.kill()


def _unlock(p):
    p.expect(r"master key:\s*$", flags=re.I | re.M)
    p.send(MASTER)
    p.expect(r"saved in the vault")


def test_pty_auto_lock_does_not_trigger_before_threshold(ready_app, ptys):
    p = ptys(ready_app.home, ["-a", "2"])
    _unlock(p)
    for _ in range(3):
        time.sleep(1.0)
        pos = p.mark()
        p.send("s")
        p.expect_after(pos, r"search", timeout=10, flags=re.I)
        time.sleep(1.0)
        pos = p.mark()
        p.send("b")
        p.expect_after(pos, r"saved in the vault", timeout=10)
    assert not re.search(r"locked", p.buf, re.I), p.buf
    p.send("q")
    assert p.wait_exit(20) == 0, p.buf


def test_pty_clipboard_value_then_cleared_then_exit(ready_app, tmp_path, ptys):
    ready_app.session(add_cmds("GitHub", "github.com", "alice", "hunter2") + ["q"])
    clip = Clip(tmp_path)
    p = ptys(ready_app.home, ["-t", "2"], clip.env())
    _unlock(p)
    pos = p.mark()
    p.send("s")
    p.expect_after(pos, r"search[^\n]*:\s*$", flags=re.I | re.M)
    pos = p.mark()
    p.send("GitHub")
    p.expect_after(pos, r"\(b\)ack", flags=re.I)
    pos = p.mark()
    p.send("p")
    p.expect_after(pos, r"copied", flags=re.I)
    assert wait_for(lambda: clip.content() == "hunter2", 5)
    p.expect_after(pos, r"clipboard cleared", flags=re.I)
    p.expect_after(pos, r"\(b\)ack", flags=re.I)
    p.send("b")
    p.expect_after(pos, r"saved in the vault")
    p.send("q")
    assert p.wait_exit(20) == 0, p.buf
    assert [c for c in clip.copies() if c] == ["hunter2"]


def test_pty_ctrl_c_leaves_changed_clipboard_untouched(ready_app, tmp_path, ptys):
    ready_app.session(add_cmds("GitHub", "github.com", "alice", "hunter2") + ["q"])
    clip = Clip(tmp_path)
    p = ptys(ready_app.home, [], clip.env())
    _unlock(p)
    pos = p.mark()
    p.send("s")
    p.expect_after(pos, r"search[^\n]*:\s*$", flags=re.I | re.M)
    pos = p.mark()
    p.send("GitHub")
    p.expect_after(pos, r"\(b\)ack", flags=re.I)
    pos = p.mark()
    p.send("p")
    p.expect_after(pos, r"copied", flags=re.I)
    assert wait_for(lambda: clip.content() == "hunter2", 5)
    clip.set("changed-by-other-app")
    pos = p.mark()
    p.type("\x03")
    p.expect_after(pos, r"\(b\)ack", flags=re.I)
    time.sleep(0.5)
    assert clip.content() == "changed-by-other-app", p.buf
    p.send("b")
    p.send("q")
    p.wait_exit(20)


@pytest.mark.parametrize("name,url,password,notes,forbidden", [
    ("PwUrl", "pw.example.com", PW, (), [r"\(l\)ogin", r"copy[^\n]*login"]),
    ("PwOnly", "", PW, (), [r"\(l\)ogin", r"copy[^\n]*login"]),
    ("UrlOnly", "url.example.com", "", (), [r"\(l\)ogin", r"copy[^\n]*login"]),
    ("Bare", "", "", ("a-note",), [r"copy"]),
])
def test_pty_one_session_item_view_without_login(tmp_path, ptys, name, url,
                                                  password, notes, forbidden):
    home = tmp_path / "home"
    home.mkdir()
    p = ptys(home)
    for _ in range(2):
        p.expect(r"master key:\s*$", flags=re.I | re.M)
        pos = p.mark()
        p.send(MASTER)
        p.expect_after(pos, r"\S", flags=re.I)
    _unlock(p)
    for line in ["a", name, url, "", password] + list(notes) + [""]:
        time.sleep(0.2)
        p.send(line)
    p.expect(r"saved!", flags=re.I)
    pos = p.mark()
    p.send("s")
    p.expect_after(pos, r"search[^\n]*:\s*$", flags=re.I | re.M)
    pos = p.mark()
    p.send(name)
    p.expect_after(pos, r"\(d\)elete", flags=re.I)
    p.send("b")
    p.expect_after(pos, r"saved in the vault")
    p.send("q")
    assert p.wait_exit(20) == 0, p.buf
    out = p.buf.lower()
    out = "\n".join(l for l in out.splitlines() if not l.startswith("suggested password"))
    for rx in forbidden:
        assert not re.search(rx, out), (rx, out)
