"""Acceptance tests reproducing QA round 14 failures (checkpoint 5, QA round 2).

Observations from QA's report:
- Checkpoint 3 item-view regressions persist: QA checks the item-view
  actions against the whole lowercased output of one session. The main menu
  advertises the lock command as "lock: l", a stand-alone "l" key, which is
  the key of the "copy login" action. A session for a secret without a login
  therefore still looks like a login action is offered. The lock command
  must be advertised without a stand-alone key letter that collides with an
  item-view action key.
- "clipboard receives correct value before clearing" (this checkpoint): the
  interactive process did not exit. The clipboard countdown runs after the
  user's copy command and is not idle time. When the auto-lock timeout is
  shorter than the clipboard time-to-live, the next command after the
  countdown must still be accepted, not swallowed by a lock prompt.
- "copy password ctrl c leaves changed clipboard untouched": after Ctrl-C
  (SIGINT) during the countdown, a clipboard changed by another application
  must keep that content.

All tests use piped stdin and fake clipboard tools, with no terminal needed.
"""
import os
import re
import signal
import subprocess
import sys
import time

import pytest

from conftest import MASTER, SCRIPT, add_cmds
from test_keyboard_clipboard import Clip, make_env, wait_for

PW = "Zq7#wLp2!mX9vR4tK"
# A stand-alone "l" (not part of a word such as "lock" or "login").
BARE_L = re.compile(r"(?<![\w-])l(?![\w-])")


def _one_session(home, name, url, login, password, notes=()):
    lines = [MASTER, MASTER, MASTER,
             "a", name, url, login, password] + list(notes) + ["",
             "s", name, "b", "q"]
    data = "".join(l + "\n" for l in lines)
    try:
        cp = subprocess.run([sys.executable, str(SCRIPT)], input=data.encode(),
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            cwd=str(home), env=make_env(home, {}), timeout=40,
                            start_new_session=True)
    except subprocess.TimeoutExpired as e:
        raise AssertionError("program hung:\n" + (e.stdout or b"").decode("utf-8", "replace"))
    out = cp.stdout.decode("utf-8", "replace")
    assert "(d)elete" in out.lower(), "item view not reached:\n" + out
    return cp.returncode, out.lower()


@pytest.mark.parametrize("name,url,login,password,notes", [
    ("PwUrl", "pw.example.com", "", PW, ()),
    ("PwOnly", "", "", PW, ()),
    ("UrlOnly", "url.example.com", "", "", ()),
    ("Bare", "", "", "", ("a-note",)),
])
def test_session_without_login_has_no_standalone_login_key(
        tmp_path, name, url, login, password, notes):
    home = tmp_path / "home"
    home.mkdir()
    rc, out = _one_session(home, name, url, login, password, notes)
    assert rc == 0, out
    # The random password suggestion may itself contain a stand-alone "l".
    offending = [l for l in out.splitlines()
                 if BARE_L.search(l) and not l.startswith("suggested password")]
    assert offending == [], offending
    menus = [l for l in out.splitlines() if "(q)uit" in l]
    assert menus and all("lock" in l for l in menus), out


class Live:
    """Program on piped stdin kept open; output collected in a thread."""

    def __init__(self, home, args, extra_env):
        import threading
        self.proc = subprocess.Popen(
            [sys.executable, str(SCRIPT)] + list(args),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            cwd=str(home), env=make_env(home, extra_env), start_new_session=True)
        self.chunks = []
        self.t = threading.Thread(target=self._pump, daemon=True)
        self.t.start()

    def _pump(self):
        while True:
            data = self.proc.stdout.read1(4096)
            if not data:
                break
            self.chunks.append(data)

    def text(self):
        return b"".join(self.chunks).decode("utf-8", "replace")

    def send(self, line):
        self.proc.stdin.write((line + "\n").encode())
        self.proc.stdin.flush()

    def close(self):
        if self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except OSError:
                pass
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass


@pytest.fixture
def live_factory():
    lives = []

    def make(*a):
        l = Live(*a)
        lives.append(l)
        return l

    yield make
    for l in lives:
        l.close()


def _prepare(app):
    app.setup()
    app.session(add_cmds("GitHub", "github.com", "alice", "hunter2") + ["q"])


def test_command_after_clipboard_countdown_longer_than_auto_lock_is_accepted(
        ready_app, tmp_path, live_factory):
    ready_app.session(add_cmds("GitHub", "github.com", "alice", "hunter2") + ["q"])
    clip = Clip(tmp_path)
    live = live_factory(ready_app.home, ["-t", "4", "-a", "2"], clip.env())
    for line in (MASTER, "s", "GitHub"):
        live.send(line)
    assert wait_for(lambda: "(b)ack" in live.text().lower(), 20), live.text()
    live.send("p")
    assert wait_for(lambda: re.search(r"copied", live.text(), re.I), 20), live.text()
    assert wait_for(lambda: clip.content() == "hunter2", 5)
    assert wait_for(lambda: re.search(r"clipboard cleared", live.text(), re.I), 20), \
        live.text()
    live.send("b")
    live.send("q")
    deadline = time.monotonic() + 20
    while live.proc.poll() is None and time.monotonic() < deadline:
        time.sleep(0.1)
    assert live.proc.poll() == 0, "process did not exit:\n" + live.text()
    # Clearing through pbcopy copies an empty value: ignore it.
    assert [c for c in clip.copies() if c] == ["hunter2"]


def test_sigint_during_countdown_leaves_changed_clipboard_untouched(
        ready_app, tmp_path, live_factory):
    ready_app.session(add_cmds("GitHub", "github.com", "alice", "hunter2") + ["q"])
    clip = Clip(tmp_path)
    live = live_factory(ready_app.home, [], clip.env())
    for line in (MASTER, "s", "GitHub"):
        live.send(line)
    assert wait_for(lambda: "(b)ack" in live.text().lower(), 20), live.text()
    live.send("p")
    assert wait_for(lambda: re.search(r"copied", live.text(), re.I), 20), live.text()
    assert wait_for(lambda: clip.content() == "hunter2", 5)
    clip.set("changed-by-other-app")
    mark = len(live.text())
    os.killpg(live.proc.pid, signal.SIGINT)
    assert wait_for(lambda: re.search(r"\(b\)ack", live.text()[mark:], re.I), 20), live.text()
    time.sleep(0.5)
    assert clip.content() == "changed-by-other-app", live.text()
    assert clip.copies() == ["hunter2"]
    live.send("b")
    live.send("q")
    deadline = time.monotonic() + 20
    while live.proc.poll() is None and time.monotonic() < deadline:
        time.sleep(0.1)
    assert live.proc.poll() == 0, live.text()
