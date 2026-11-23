"""Acceptance tests for checkpoint 3: clipboard actions, password reveal,
password suggestions and tab-completion.

The system clipboard is replaced by fake clipboard commands (pbcopy/pbpaste,
xclip, xsel, wl-copy/wl-paste) placed first on PATH. They store the clipboard
in a file and log every copy operation, so tests never touch the real
clipboard.
"""
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conftest import MASTER, SCRIPT, add_cmds
from test_qa_round1 import PtyApp, ROW_TIMEOUT

ITEM_PROMPT = re.compile(r"\(d\)elete", re.I)
SUGGEST_RX = re.compile(r"suggest|generated password", re.I)
NOTHING_RX = re.compile(r"nothing to copy", re.I)
CLIP_ERR_RX = re.compile(r"error|unavailable|not available|no clipboard|could not|cannot|"
                         r"can't|unable|failed", re.I)

PW = "Zq7#wLp2!mX9vR4tK"  # 17 characters

FAKE_CLIP = r'''
import os, signal, sys
try:
    signal.signal(signal.SIGINT, signal.SIG_IGN)
except Exception:
    pass
store, log = sys.argv[1], sys.argv[2]
name = os.path.basename(sys.argv[3])
args = sys.argv[4:]
def read():
    try:
        with open(store, "rb") as fh:
            return fh.read()
    except OSError:
        return b""
def write(data):
    with open(store, "wb") as fh:
        fh.write(data)
if "paste" in name or any(a in ("-o", "-out", "--output") for a in args):
    sys.stdout.buffer.write(read())
    sys.stdout.flush()
    sys.exit(0)
if any(a in ("-c", "--clear", "-d", "--delete") for a in args):
    write(b"")
    with open(log, "ab") as fh:
        fh.write(b"<CLEAR>\n")
    sys.exit(0)
data = sys.stdin.buffer.read()
write(data)
with open(log, "ab") as fh:
    fh.write(b"<COPY>" + data + b"\n")
'''


class Clip:
    def __init__(self, base):
        self.dir = Path(base) / "fakebin"
        self.dir.mkdir()
        self.store = Path(base) / "clip.txt"
        self.log = Path(base) / "clip.log"
        self.store.write_bytes(b"initial-clipboard")
        self.log.write_bytes(b"")
        script = Path(base) / "fakeclip.py"
        script.write_text(FAKE_CLIP)
        for name in ("pbcopy", "pbpaste", "xclip", "xsel", "wl-copy", "wl-paste"):
            p = self.dir / name
            p.write_text('#!/bin/sh\nexec "%s" "%s" "%s" "%s" "$0" "$@"\n'
                         % (sys.executable, script, self.store, self.log))
            p.chmod(0o755)

    def content(self):
        return self.store.read_bytes().decode("utf-8", "replace").rstrip("\r\n")

    def set(self, text):
        self.store.write_bytes(text.encode())

    def copies(self):
        return [l[len("<COPY>"):].rstrip("\r")
                for l in self.log.read_bytes().decode("utf-8", "replace").splitlines()
                if l.startswith("<COPY>")]

    def env(self):
        return {
            "PATH": str(self.dir) + os.pathsep + os.environ.get("PATH", ""),
            "DISPLAY": ":99",
            "WAYLAND_DISPLAY": "wayland-99",
        }


def wait_for(cond, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.1)
    return cond()


def make_env(home, extra):
    env = dict(os.environ)
    env.update({"HOME": str(home), "USERPROFILE": str(home), "TERM": "dumb",
                "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"})
    for k in ("DISPLAY", "WAYLAND_DISPLAY"):
        env.pop(k, None)
    env.update(extra)
    return env


class Res:
    def __init__(self, rc, out, timed_out):
        self.returncode, self.out, self.timed_out = rc, out, timed_out


def run_piped(home, lines, extra_env, timeout=50):
    data = "".join(l + "\n" for l in [MASTER] + list(lines))
    try:
        cp = subprocess.run([sys.executable, str(SCRIPT)], input=data.encode(),
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            cwd=str(home), env=make_env(home, extra_env),
                            timeout=timeout, start_new_session=True)
    except subprocess.TimeoutExpired as e:
        return Res(None, (e.stdout or b"").decode("utf-8", "replace"), True)
    return Res(cp.returncode, cp.stdout.decode("utf-8", "replace"), False)


class EnvPtyApp(PtyApp):
    """PtyApp with extra environment variables (fake clipboard on PATH)."""

    def __init__(self, home, extra_env):
        import pty
        from test_qa_round1 import _make_ctty
        self.master, slave = pty.openpty()
        self.proc = subprocess.Popen(
            [sys.executable, str(SCRIPT)],
            stdin=slave, stdout=slave, stderr=slave, cwd=str(home),
            env=make_env(home, extra_env), preexec_fn=_make_ctty, close_fds=True)
        os.close(slave)
        self.buf = ""

    def type(self, text):
        os.write(self.master, text.encode())

    def drain(self, seconds):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self._read_some(0.1) is None:
                return


@pytest.fixture
def clip(tmp_path):
    return Clip(tmp_path)


@pytest.fixture
def pty_env():
    apps = []

    def make(home, extra_env):
        a = EnvPtyApp(home, extra_env)
        apps.append(a)
        return a

    yield make
    for a in apps:
        a.close()


def item_views(out):
    """Text of each item-view screen (from screen clear up to its prompt)."""
    views = []
    for m in ITEM_PROMPT.finditer(out):
        start = out.rfind("\033[2J", 0, m.start())
        line_end = out.find("\n", m.end())
        views.append(out[max(start, 0):line_end if line_end != -1 else len(out)])
    return views


def open_item_pty(p, query):
    p.expect(r"master key:\s*$", flags=re.I | re.M)
    p.send(MASTER)
    p.expect(r"saved in the vault")
    pos = p.mark()
    p.send("s")
    p.expect_after(pos, r"search[^\n]*:\s*$", flags=re.I | re.M)
    pos = p.mark()
    p.send(query)
    p.expect_after(pos, ITEM_PROMPT.pattern, flags=re.I)


def copied_rx(field):
    return re.compile(r"%s[^\n]*copied|copied[^\n]*%s" % (field, field), re.I)


# --------------------------------------------------------------------------
# Item view advertising
# --------------------------------------------------------------------------

def test_item_view_advertises_copy_and_show_actions(ready_app, clip):
    ready_app.session(add_cmds("GitHub", "github.com", "alice", PW) + ["q"])
    r = run_piped(ready_app.home, ["s", "alice", "b", "q"], clip.env())
    assert not r.timed_out, r.out
    view = item_views(r.out)[0]
    for word in (r"\(l\)ogin", r"\(p\)assword", r"\(u\)rl", r"show password",
                 r"\(e\)dit", r"\(d\)elete", r"\(s\)earch", r"\(b\)ack"):
        assert re.search(word, view, re.I), (word, r.out)


def test_item_view_only_advertises_non_empty_fields(ready_app, clip):
    ready_app.session(add_cmds("OnlyLogin", "", "solo-user", "") + ["q"])
    r = run_piped(ready_app.home, ["s", "solo-user", "b", "q"], clip.env())
    view = item_views(r.out)[0]
    assert re.search(r"\(l\)ogin", view, re.I), r.out
    assert not re.search(r"\(p\)assword", view, re.I), r.out
    assert not re.search(r"\(u\)rl", view, re.I), r.out
    assert "show password" not in view.lower(), r.out


def test_item_view_omits_copy_section_when_nothing_to_copy(ready_app, clip):
    ready_app.session(add_cmds("EmptyOne", "", "", "", ["just-a-note"]) + ["q"])
    r = run_piped(ready_app.home, ["s", "EmptyOne", "b", "q"], clip.env())
    view = item_views(r.out)[0]
    assert "EmptyOne" in view, r.out
    low = view.lower()
    for word in ("(l)ogin", "(p)assword", "(u)rl", "copy", "show password"):
        assert word not in low, (word, r.out)
    assert re.search(r"\(e\)dit", view, re.I), r.out


# --------------------------------------------------------------------------
# Copy actions (piped)
# --------------------------------------------------------------------------

def test_copy_password_confirms_and_clears_after_ttl(ready_app, clip):
    ready_app.session(add_cmds("GitHub", "github.com", "alice", PW) + ["q"])
    r = run_piped(ready_app.home, ["s", "alice", "p", "b", "q"], clip.env())
    assert not r.timed_out, r.out
    assert r.returncode == 0, r.out
    assert PW in clip.copies(), (clip.copies(), r.out)
    m = copied_rx("password").search(r.out)
    assert m, r.out
    assert re.search(r"\b15\b", r.out[m.start():]), r.out
    assert clip.content() == "", (clip.content(), r.out)


@pytest.mark.parametrize("key,field,value", [
    ("l", "login", ""), ("p", "password", ""), ("u", "url", ""),
])
def test_copy_empty_field_says_nothing_to_copy(ready_app, clip, key, field, value):
    # Secret with no login, password nor URL.
    ready_app.session(add_cmds("Bare", "", "", "", ["bare-note"]) + ["q"])
    r = run_piped(ready_app.home, ["s", "Bare", key, "b", "q"], clip.env(), timeout=30)
    assert not r.timed_out, r.out
    assert NOTHING_RX.search(r.out), r.out
    assert clip.copies() == [], clip.copies()
    assert clip.content() == "initial-clipboard"
    # Still in the item view: its prompt is shown again after the message.
    tail = r.out[NOTHING_RX.search(r.out).end():]
    assert ITEM_PROMPT.search(tail), r.out
    assert r.returncode == 0


def test_copy_not_offered_field_on_partial_secret(ready_app, clip):
    ready_app.session(add_cmds("NoUrl", "", "urlless", "pw-x") + ["q"])
    r = run_piped(ready_app.home, ["s", "urlless", "u", "b", "q"], clip.env(), timeout=30)
    assert not r.timed_out, r.out
    assert NOTHING_RX.search(r.out), r.out
    assert clip.copies() == []
    assert ITEM_PROMPT.search(r.out[NOTHING_RX.search(r.out).end():]), r.out


def test_copy_without_clipboard_prints_error(ready_app, tmp_path):
    ready_app.session(add_cmds("GitHub", "github.com", "alice", PW) + ["q"])
    empty = tmp_path / "emptybin"
    empty.mkdir()
    r = run_piped(ready_app.home, ["s", "alice", "p", "b", "q"],
                  {"PATH": str(empty)}, timeout=40)
    assert not r.timed_out, r.out
    assert "Traceback" not in r.out, r.out
    after = r.out[r.out.find("(d)elete"):]
    assert CLIP_ERR_RX.search(after), r.out
    assert r.returncode == 0, r.out


# --------------------------------------------------------------------------
# Copy actions (terminal)
# --------------------------------------------------------------------------

@pytest.mark.parametrize("key,field,value", [
    ("l", "login", "alice@corp"), ("u", "url", "https://git.example.com"),
    ("p", "password", PW),
])
def test_copy_field_then_ctrl_c_clears_immediately(ready_app, clip, pty_env,
                                                   key, field, value):
    ready_app.session(add_cmds("GitHub", "https://git.example.com", "alice@corp", PW) + ["q"])
    p = pty_env(ready_app.home, clip.env())
    open_item_pty(p, "GitHub")
    pos = p.mark()
    p.send(key)
    p.expect_after(pos, copied_rx(field).pattern, flags=re.I)
    assert wait_for(lambda: clip.content() == value, 5), clip.content()
    assert clip.copies() == [value], clip.copies()
    p.type("\x03")
    # Cleared well before the 15 second time-to-live.
    assert wait_for(lambda: clip.content() == "", 8), (clip.content(), p.buf[-600:])


def test_ctrl_c_leaves_clipboard_changed_by_another_app(ready_app, clip, pty_env):
    ready_app.session(add_cmds("GitHub", "github.com", "alice", PW) + ["q"])
    p = pty_env(ready_app.home, clip.env())
    open_item_pty(p, "alice")
    pos = p.mark()
    p.send("p")
    p.expect_after(pos, copied_rx("password").pattern, flags=re.I)
    assert wait_for(lambda: clip.content() == PW, 5)
    clip.set("changed-by-other-app")
    pos = p.mark()
    p.type("\x03")
    # Back in the item view well before the TTL would have expired.
    p.expect_after(pos, ITEM_PROMPT.pattern, timeout=10, flags=re.I)
    p.drain(0.5)
    assert clip.content() == "changed-by-other-app"
    p.send("b")
    p.send("q")
    assert p.wait_exit() == 0


def test_ttl_expiry_leaves_clipboard_changed_by_another_app(ready_app, clip, pty_env):
    ready_app.session(add_cmds("GitHub", "github.com", "alice", PW) + ["q"])
    p = pty_env(ready_app.home, clip.env())
    open_item_pty(p, "alice")
    pos = p.mark()
    p.send("p")
    p.expect_after(pos, copied_rx("password").pattern, flags=re.I)
    assert wait_for(lambda: clip.content() == PW, 5)
    clip.set("changed-by-other-app")
    p.expect_after(pos, ITEM_PROMPT.pattern, timeout=35, flags=re.I)
    p.drain(0.5)
    assert clip.content() == "changed-by-other-app"
    p.send("b")
    p.send("q")
    assert p.wait_exit() == 0


# --------------------------------------------------------------------------
# Show password
# --------------------------------------------------------------------------

def _mask_after(out, pw):
    idx = out.find(pw)
    assert idx != -1, out
    m = re.search(r"\*{3,}", out[idx + len(pw):])
    assert m, out
    return m.group(0)


def test_show_password_then_masks_without_length(ready_app, clip):
    ready_app.session(add_cmds("GitHub", "github.com", "alice", PW) + ["q"])
    r = run_piped(ready_app.home, ["s", "alice", "o", "b", "q"], clip.env(), timeout=40)
    assert not r.timed_out, r.out
    assert r.returncode == 0, r.out
    after = r.out[r.out.find("(d)elete"):]
    mask = _mask_after(after, PW)
    assert len(mask) != len(PW), r.out
    # Back to item view after hiding.
    assert ITEM_PROMPT.search(after[after.find(mask):]), r.out
    # Showing is not copying.
    assert clip.copies() == []


def test_show_password_ctrl_c_hides_immediately(ready_app, clip, pty_env):
    ready_app.session(add_cmds("GitHub", "github.com", "alice", PW) + ["q"])
    p = pty_env(ready_app.home, clip.env())
    open_item_pty(p, "alice")
    pos = p.mark()
    p.send("o")
    p.expect_after(pos, re.escape(PW))
    pos2 = p.mark()
    p.type("\x03")
    p.expect_after(pos2, r"\*{3,}", timeout=3)
    p.expect_after(pos2, ITEM_PROMPT.pattern, timeout=4, flags=re.I)
    p.send("b")
    p.send("q")
    assert p.wait_exit() == 0


# --------------------------------------------------------------------------
# Password suggestions
# --------------------------------------------------------------------------

def _suggestion_before_prompt(out, start):
    m = SUGGEST_RX.search(out, start)
    assert m, out[start:]
    line_end = out.find("\n", m.end())
    assert line_end != -1, out
    line = out[out.rfind("\n", 0, m.start()) + 1:line_end]
    prompt = re.search(r"password[^\n]*:", out[line_end:], re.I)
    assert prompt, out
    return line, line_end + prompt.end()


def test_add_shows_fresh_suggestions_and_keeps_typed_password(ready_app):
    r = ready_app.session(add_cmds("One", "one.example", "u1", "TypedPw-111")
                          + add_cmds("Two", "two.example", "u2", "TypedPw-222") + ["q"])
    pos = r.out.find("Login")
    line1, end1 = _suggestion_before_prompt(r.out, pos)
    pos2 = r.out.find("Login", end1)
    assert pos2 != -1, r.out
    line2, _ = _suggestion_before_prompt(r.out, pos2)
    assert line1 != line2, r.out
    assert "TypedPw-111" not in line1 and "TypedPw-222" not in line2
    assert "2 saved in the vault" in r.out
    # The typed password (not the suggestion) was stored.
    r = run_piped(ready_app.home, ["s", "u1", "o", "b", "q"], {}, timeout=40)
    assert "TypedPw-111" in r.out, r.out


def test_edit_password_shows_suggestion_before_prompt(ready_app):
    ready_app.session(add_cmds("GitHub", "github.com", "alice", "OldPw-1") + ["q"])
    r = ready_app.session(["s", "alice", "e", "p", "NewPw-2", "e", "p", "NewPw-3", "b", "q"])
    first = re.search(r"would like to edit|choose what", r.out, re.I)
    assert first, r.out
    line1, end1 = _suggestion_before_prompt(r.out, first.end())
    second = re.search(r"would like to edit|choose what", r.out[end1:], re.I)
    assert second, r.out
    line2, _ = _suggestion_before_prompt(r.out, end1 + second.end())
    assert line1 != line2, r.out
    r = ready_app.session(["s", "alice", "e", "p", "Final-4", "b", "q"])
    assert "NewPw-3" in r.out, r.out


# --------------------------------------------------------------------------
# Tab completion (terminal)
# --------------------------------------------------------------------------

TARGET = "Bank #1 @home? x"
DECOY = "Old Bank #1 @home"


def test_search_tab_completes_name_with_special_chars(ready_app, pty_env, clip):
    ready_app.session(add_cmds(DECOY, "decoy.example", "dec", "pw1")
                      + add_cmds(TARGET, "target.example", "tgt", "pw2") + ["q"])
    p = pty_env(ready_app.home, clip.env())
    p.expect(r"master key:\s*$", flags=re.I | re.M)
    p.send(MASTER)
    p.expect(r"saved in the vault")
    pos = p.mark()
    p.send("s")
    p.expect_after(pos, r"search[^\n]*:\s*$", flags=re.I | re.M)
    pos = p.mark()
    # "Bank #1 @h" alone matches both secrets; completed, only the target.
    p.type("Bank #1 @h\t")
    p.drain(0.5)
    p.type("\r")
    m = p.expect_after(pos, ITEM_PROMPT.pattern + r"|choose an item|no results",
                       flags=re.I)
    view = p.buf[pos:m.end()]
    assert ITEM_PROMPT.search(m.group(0)), p.buf[pos:]
    assert "target.example" in view and "decoy.example" not in view, view
    p.send("b")
    p.send("q")
    assert p.wait_exit() == 0


def test_search_tab_completes_name_with_spaces(ready_app, pty_env, clip):
    ready_app.session(add_cmds("top my s", "decoy.example", "dec", "pw1")
                      + add_cmds("my shop x", "target.example", "tgt", "pw2") + ["q"])
    p = pty_env(ready_app.home, clip.env())
    p.expect(r"master key:\s*$", flags=re.I | re.M)
    p.send(MASTER)
    p.expect(r"saved in the vault")
    pos = p.mark()
    p.send("s")
    p.expect_after(pos, r"search[^\n]*:\s*$", flags=re.I | re.M)
    pos = p.mark()
    # "my s" alone matches both secrets; only "my shop x" starts with it.
    p.type("my s\t")
    p.drain(0.5)
    p.type("\r")
    m = p.expect_after(pos, ITEM_PROMPT.pattern + r"|choose an item|no results",
                       flags=re.I)
    assert ITEM_PROMPT.search(m.group(0)), p.buf[pos:]
    assert "target.example" in p.buf[pos:m.end()], p.buf[pos:]
    p.send("b")
    p.send("q")
    assert p.wait_exit() == 0


def test_login_prompt_tab_completes_existing_login(ready_app, pty_env, clip):
    ready_app.session(add_cmds("First", "first.example", "alice.smith@corp #1?", "pw1")
                      + ["q"])
    p = pty_env(ready_app.home, clip.env())
    p.expect(r"master key:\s*$", flags=re.I | re.M)
    p.send(MASTER)
    p.expect(r"saved in the vault")
    pos = p.mark()
    p.send("a")
    p.expect_after(pos, r"name:\s*$", flags=re.I | re.M)
    pos = p.mark()
    p.send("Second")
    p.expect_after(pos, r"url:\s*$", flags=re.I | re.M)
    pos = p.mark()
    p.send("second.example")
    p.expect_after(pos, r"login:\s*$", flags=re.I | re.M)
    pos = p.mark()
    p.type("alice.smith@co\t")
    p.drain(0.5)
    p.type("\r")
    p.expect_after(pos, r"password[^\n]*:\s*$", flags=re.I | re.M)
    pos = p.mark()
    p.send("pw2")
    p.expect_after(pos, r"notes", flags=re.I)
    p.send("")
    p.expect_after(pos, r"2 saved in the vault")
    p.send("q")
    assert p.wait_exit() == 0
    r = ready_app.session(["all", "b", "q"])
    assert re.search(r"^\s*2\s+Second\s+second\.example\s+alice\.smith@corp #1\?\s*$",
                     r.out, re.M), r.out
