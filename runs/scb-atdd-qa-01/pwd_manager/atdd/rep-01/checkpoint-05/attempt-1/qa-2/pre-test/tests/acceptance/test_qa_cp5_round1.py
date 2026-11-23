"""QA round 1 for checkpoint 5.

The inactivity timeout (900 s by default) and the clipboard countdown are
exercised with a controllable clock: a `sitecustomize` module injected via
PYTHONPATH shifts time.time() / time.monotonic() by an offset read from a
file the test writes. Advancing the offset simulates the passage of time
without waiting for it.
"""
import os
import re
import stat
import subprocess
import sys
import threading
import time

import pytest

from conftest import MASTER, PROGRAM

ANSI_RE = re.compile(r"\x1b(\[[0-9;?]*[A-Za-z]|\][^\x07]*\x07|[()][A-Za-z0-9]|[=>c])")
MENU = "saved in the vault"
KEY_PROMPT = re.compile(r"(?i)master key")
LOCK_MSG = re.compile(r"(?i)locked")

SITECUSTOMIZE = r'''
import os, time
_path = os.environ.get("FAKE_CLOCK_FILE")
if _path:
    _real_time, _real_mono = time.time, time.monotonic
    def _offset():
        try:
            with open(_path) as fh:
                return float(fh.read().strip() or 0)
        except (OSError, ValueError):
            return 0.0
    time.time = lambda: _real_time() + _offset()
    time.monotonic = lambda: _real_mono() + _offset()
'''

FAKE_CLIP = r'''
import os, sys
path = os.environ["FAKE_CLIP_FILE"]
name = os.path.basename(sys.argv[0])
args = sys.argv[1:]
if name in ("pbpaste", "wl-paste") or any(a in ("-o", "-out", "--output") for a in args):
    try:
        with open(path, "rb") as fh:
            sys.stdout.buffer.write(fh.read())
    except FileNotFoundError:
        pass
    sys.exit(0)
data = sys.stdin.buffer.read()
with open(path, "wb") as fh:
    fh.write(data)
'''


def plain(text):
    return ANSI_RE.sub("", text).replace("\r", "")


class Clock:
    def __init__(self, tmp_path):
        self.dir = tmp_path / "fakeclock"
        self.dir.mkdir()
        (self.dir / "sitecustomize.py").write_text(SITECUSTOMIZE)
        self.file = tmp_path / "clock_offset.txt"
        self.offset = 0.0
        self.file.write_text("0")

    def advance(self, seconds):
        self.offset += seconds
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(repr(self.offset))
        os.replace(tmp, self.file)

    def env(self):
        pp = os.environ.get("PYTHONPATH", "")
        return {"FAKE_CLOCK_FILE": str(self.file),
                "PYTHONPATH": str(self.dir) + (os.pathsep + pp if pp else "")}


class Live:
    def __init__(self, home, extra_env=None, args=()):
        env = dict(os.environ)
        env.pop("DISPLAY", None)
        env.pop("WAYLAND_DISPLAY", None)
        env.update(HOME=str(home), USERPROFILE=str(home), TERM="dumb",
                   PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        env.update(extra_env or {})
        self.proc = subprocess.Popen(
            [sys.executable, str(PROGRAM), *[str(a) for a in args]],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            cwd=str(home), env=env, start_new_session=True,
        )
        self.buf = b""
        self.lock = threading.Lock()
        threading.Thread(target=self._read, daemon=True).start()
        self.deadline = time.monotonic() + 50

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
                time.sleep(0.2)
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
        time.sleep(0.2)
        return self.text

    def kill(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(5)


@pytest.fixture
def clock(tmp_path):
    return Clock(tmp_path)


@pytest.fixture
def sessions():
    started = []
    yield started
    for s in started:
        s.kill()


def start(vault, clock, sessions, extra=None, args=()):
    env = clock.env()
    env.update(extra or {})
    live = Live(vault.home, env, args)
    sessions.append(live)
    live.expect(KEY_PROMPT)
    live.send(MASTER)
    live.expect(MENU)
    return live


def test_default_timeout_locks_idle_menu(ready_vault, clock, sessions):
    live = start(ready_vault, clock, sessions)
    base = live.pos()
    time.sleep(1)
    assert not KEY_PROMPT.search(live.text, base), live.text
    clock.advance(905)
    live.expect(LOCK_MSG, base, timeout=10)
    live.expect(KEY_PROMPT, base, timeout=10)
    base2 = live.pos()
    live.send(MASTER)
    live.expect(MENU, base2, timeout=15)
    out = live.finish(["q"])
    assert live.proc.returncode == 0, out


def test_timed_out_add_command_requires_reauth_first(ready_vault, clock, sessions):
    live = start(ready_vault, clock, sessions)
    base = live.pos()
    clock.advance(905)
    live.send("a")
    live.expect(KEY_PROMPT, base, timeout=10)
    live.send(MASTER)
    live.expect(MENU, base, timeout=15)
    out = live.finish(["q"])
    after = out[base:]
    assert LOCK_MSG.search(after), out
    assert "name:" not in after.lower(), out


def test_autolock_during_all_returns_to_menu_without_resuming(ready_vault, clock, sessions):
    ready_vault.session(ready_vault.add_secret("Interrupted All Item", "https://x.example",
                                               "", "pw") + ["q"])
    live = start(ready_vault, clock, sessions)
    live.send("all")
    live.expect(r"(?i)search query", timeout=10)
    base = live.pos()
    clock.advance(905)
    live.expect(LOCK_MSG, base, timeout=10)
    live.expect(KEY_PROMPT, base, timeout=10)
    base2 = live.pos()
    live.send(MASTER)
    live.expect(MENU, base2, timeout=15)
    out = live.finish(["q"])
    assert "Interrupted All Item" not in out[base2:], out
    assert live.proc.returncode == 0, out


def test_clipboard_countdown_follows_clock(ready_vault, clock, sessions, tmp_path):
    ready_vault.session(ready_vault.add_secret("ClipItem", "", "", "hunter2") + ["q"])
    bindir = tmp_path / "fakebin"
    bindir.mkdir()
    script = "#!" + sys.executable + "\n" + FAKE_CLIP
    for name in ("pbcopy", "pbpaste", "xclip", "xsel", "wl-copy", "wl-paste"):
        p = bindir / name
        p.write_text(script)
        p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    clip = tmp_path / "clipboard.txt"
    clip.write_text("initial")
    extra = {"PATH": str(bindir) + os.pathsep + os.environ.get("PATH", ""),
             "FAKE_CLIP_FILE": str(clip), "DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0"}
    live = start(ready_vault, clock, sessions, extra)
    live.send("s")
    live.send("ClipItem")
    live.expect(r"\(e\)dit", timeout=10)
    base = live.pos()
    live.send("p")
    live.expect(r"(?i)copied", base, timeout=10)
    assert clip.read_text() == "hunter2"
    clock.advance(30)
    live.expect(r"(?i)clipboard cleared", base, timeout=8)
    assert clip.read_text() == ""
    live.send("b")
    out = live.finish(["q"], timeout=10)
    assert live.proc.returncode == 0, out


def test_main_menu_lock_hint_does_not_look_like_item_action(ready_vault):
    r = ready_vault.session(["q"])
    out = plain(r.output)
    menu = out[out.index(MENU):]
    assert "lock" in menu.lower(), out
    # "(l)" is the item view's copy-login action: the main menu must not
    # advertise another "(l)" action that could be mistaken for it
    assert "(l)" not in out.lower(), out
