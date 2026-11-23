"""Acceptance tests reproducing QA round 7 failures (checkpoint 3).

Observations from QA's report:
- QA recognises the item view by its prompt advertising "(b)ack to vault";
  the item-view actions (copy / show) are checked within that prompt block.
- Copy actions failed against a real X11-style clipboard tool: ``xclip``
  forks a daemon which keeps the selection (and its inherited stdout/stderr)
  alive after the parent exits. A copy must not wait for that daemon.
- Search completion must complete partial terms containing breaking
  characters (@, #, ?) to the full secret name, including when the partial
  term is a part of the name that is not at its start.
"""
import os
import re
import sys
import time
from pathlib import Path

import pytest

from conftest import MASTER, add_cmds
from test_keyboard_clipboard import (  # noqa: F401  (fixtures)
    Clip, ITEM_PROMPT, NOTHING_RX, PW, SUGGEST_RX, clip, open_item_pty,
    pty_env, run_piped, wait_for,
)

BACK_RX = re.compile(r"\(b\)ack to vault", re.I)

# Fake xclip behaving like the real one: the copy process forks a child that
# owns the selection and keeps the inherited file descriptors open for a
# while; the parent exits immediately with status 0.
FAKE_XCLIP = r'''
import os, signal, sys, time
try:
    signal.signal(signal.SIGINT, signal.SIG_IGN)
except Exception:
    pass
store, log = sys.argv[1], sys.argv[2]
args = sys.argv[3:]
def read():
    try:
        with open(store, "rb") as fh:
            return fh.read()
    except OSError:
        return b""
if any(a in ("-o", "-out") for a in args):
    sys.stdout.buffer.write(read())
    sys.stdout.flush()
    sys.exit(0)
data = sys.stdin.buffer.read()
with open(store, "wb") as fh:
    fh.write(data)
with open(log, "ab") as fh:
    fh.write(b"<COPY>" + data + b"\n")
if os.fork() == 0:
    # Selection owner daemon: keeps inherited stdout/stderr open.
    time.sleep(12)
    os._exit(0)
sys.exit(0)
'''


class DaemonXclip(Clip):
    def __init__(self, base):
        base = Path(base) / "xclip"
        base.mkdir()
        self.dir = base / "fakebin"
        self.dir.mkdir()
        self.store = base / "clip.txt"
        self.log = base / "clip.log"
        self.store.write_bytes(b"initial-clipboard")
        self.log.write_bytes(b"")
        script = base / "fakexclip.py"
        script.write_text(FAKE_XCLIP)
        p = self.dir / "xclip"
        p.write_text('#!/bin/sh\nexec "%s" "%s" "%s" "%s" "$@"\n'
                     % (sys.executable, script, self.store, self.log))
        p.chmod(0o755)

    def env(self):
        # Only xclip is available (no pbcopy/xsel/wl-copy), on an X display.
        return {"PATH": str(self.dir), "DISPLAY": ":99"}


@pytest.fixture
def xclip(tmp_path):
    return DaemonXclip(tmp_path)


def prompt_block(out):
    """The last item-view action block: from the blank line preceding the
    "(b)ack to vault" prompt line up to the end of that line."""
    matches = list(BACK_RX.finditer(out))
    assert matches, "item view prompt '(b)ack to vault' not found:\n" + out
    m = matches[-1]
    end = out.find("\n", m.end())
    end = len(out) if end == -1 else end
    start = out.rfind("\n\n", 0, m.start())
    start = 0 if start == -1 else start
    clr = out.rfind("\033[2J", 0, m.start())
    return out[max(start, clr, 0):end]


def has(block, action):
    return re.search(re.escape(action), block, re.I) is not None


# --------------------------------------------------------------------------
# Item view prompt contents
# --------------------------------------------------------------------------

def _view(app, clip, name, url, login, password, notes=()):
    app.session(add_cmds(name, url, login, password, list(notes)) + ["q"])
    r = run_piped(app.home, ["s", name, "b", "q"], clip.env(), timeout=40)
    assert not r.timed_out, r.out
    return prompt_block(r.out)


def test_prompt_login_only(ready_app, clip):
    block = _view(ready_app, clip, "Alpha", "", "solo-user", "")
    assert has(block, "(l)ogin"), block
    assert not has(block, "(p)assword"), block
    assert not has(block, "(u)rl"), block
    assert "show password" not in block.lower(), block
    for a in ("(e)dit", "(d)elete", "(s)earch"):
        assert has(block, a), (a, block)


def test_prompt_password_and_url_without_login(ready_app, clip):
    block = _view(ready_app, clip, "Bravo", "bravo.example", "", "pw-bravo")
    assert has(block, "(p)assword") and has(block, "(u)rl"), block
    assert "show password" in block.lower(), block
    assert not has(block, "(l)ogin"), block


def test_prompt_password_only(ready_app, clip):
    block = _view(ready_app, clip, "Charlie", "", "", "pw-charlie")
    assert has(block, "(p)assword"), block
    assert "show password" in block.lower(), block
    assert not has(block, "(l)ogin") and not has(block, "(u)rl"), block


def test_prompt_url_only(ready_app, clip):
    block = _view(ready_app, clip, "Delta", "delta.example", "", "")
    assert has(block, "(u)rl"), block
    assert not has(block, "(l)ogin") and not has(block, "(p)assword"), block
    assert "show password" not in block.lower(), block


def test_prompt_without_copyable_fields_omits_copy_section(ready_app, clip):
    block = _view(ready_app, clip, "Echo", "", "", "", ["a note"])
    low = block.lower()
    assert "cop" not in low, block
    for a in ("(l)ogin", "(p)assword", "(u)rl", "show password"):
        assert a not in low, (a, block)
    for a in ("(e)dit", "(d)elete", "(s)earch"):
        assert has(block, a), (a, block)


# --------------------------------------------------------------------------
# Copy with an xclip-like (daemonizing) clipboard tool
# --------------------------------------------------------------------------

@pytest.mark.parametrize("key,field,value", [
    ("l", "login", "alice@corp"),
    ("u", "url", "https://git.example.com"),
    ("p", "password", PW),
])
def test_copy_confirmation_with_daemonizing_xclip(ready_app, xclip, key, field, value):
    ready_app.session(add_cmds("GitHub", "https://git.example.com", "alice@corp", PW)
                      + ["q"])
    started = time.monotonic()
    r = run_piped(ready_app.home, ["s", "GitHub", key, "b", "q"], xclip.env(), timeout=50)
    assert not r.timed_out, r.out
    assert r.returncode == 0, r.out
    assert "Traceback" not in r.out, r.out
    low = r.out.lower()
    # Only look at what is printed after the key was typed at the item view
    # (the item view's own action list must not count as a confirmation).
    first_prompt = low.find("(d)elete")
    assert first_prompt != -1, r.out
    low = low[low.find("\n", first_prompt):]
    assert re.search(r"copied[^\n]*%s|%s[^\n]*copied" % (field, field), low), r.out
    assert value in xclip.copies(), (xclip.copies(), r.out)
    # Cleared after the 15 second time-to-live.
    assert xclip.content() == "", (xclip.content(), r.out)
    assert time.monotonic() - started >= 14, r.out


def test_copy_with_daemonizing_xclip_skips_clear_when_changed(ready_app, xclip, pty_env):
    ready_app.session(add_cmds("GitHub", "github.com", "alice", PW) + ["q"])
    p = pty_env(ready_app.home, xclip.env())
    open_item_pty(p, "alice")
    pos = p.mark()
    p.send("l")
    p.expect_after(pos, r"login[^\n]*copied|copied[^\n]*login", timeout=8, flags=re.I)
    assert wait_for(lambda: xclip.content() == "alice", 5), xclip.content()
    xclip.set("changed-by-other-app")
    p.expect_after(pos, BACK_RX.pattern, timeout=30, flags=re.I)
    p.drain(0.5)
    assert xclip.content() == "changed-by-other-app"
    p.send("b")
    p.send("q")
    assert p.wait_exit() == 0


# --------------------------------------------------------------------------
# Staying in the item view ("(b)ack to vault" prompt shown again)
# --------------------------------------------------------------------------

@pytest.mark.parametrize("key,name,url,login,password", [
    ("l", "MissingLogin", "ml.example", "", "pw-ml"),
    ("p", "MissingPassword", "mp.example", "mp-user", ""),
    ("u", "MissingUrl", "", "mu-user", "pw-mu"),
])
def test_copy_unavailable_field_stays_in_item_view(ready_app, clip, pty_env,
                                                   key, name, url, login, password):
    ready_app.session(add_cmds(name, url, login, password) + ["q"])
    p = pty_env(ready_app.home, clip.env())
    open_item_pty(p, name)
    pos = p.mark()
    p.send(key)
    m = p.expect_after(pos, NOTHING_RX.pattern, timeout=8, flags=re.I)
    p.expect_after(m.end(), BACK_RX.pattern, timeout=8, flags=re.I)
    assert clip.copies() == []
    p.send("b")
    p.send("q")
    assert p.wait_exit() == 0


def test_copy_password_ctrl_c_returns_to_item_view(ready_app, clip, pty_env):
    ready_app.session(add_cmds("GitHub", "github.com", "alice", PW) + ["q"])
    p = pty_env(ready_app.home, clip.env())
    open_item_pty(p, "alice")
    pos = p.mark()
    p.send("p")
    p.expect_after(pos, r"password[^\n]*copied|copied[^\n]*password", timeout=8, flags=re.I)
    assert wait_for(lambda: clip.content() == PW, 5)
    clip.set("changed-by-other-app")
    pos = p.mark()
    p.type("\x03")
    p.expect_after(pos, BACK_RX.pattern, timeout=8, flags=re.I)
    p.drain(0.5)
    assert clip.content() == "changed-by-other-app"
    p.send("b")
    p.send("q")
    assert p.wait_exit() == 0


def test_edit_password_suggestion_then_back_in_item_view(ready_app):
    ready_app.session(add_cmds("GitHub", "github.com", "alice", "OldPw-1") + ["q"])
    r = ready_app.session(["s", "alice", "e", "p", "NewPw-2", "b", "q"])
    start = re.search(r"would like to edit|choose what", r.out, re.I)
    assert start, r.out
    sug = SUGGEST_RX.search(r.out, start.end())
    assert sug, r.out
    prompt = re.search(r"password[^\n]*:", r.out[r.out.find("\n", sug.end()):], re.I)
    assert prompt, r.out
    assert BACK_RX.search(r.out, sug.end()), r.out


# --------------------------------------------------------------------------
# Search tab completion with breaking characters inside the partial term
# --------------------------------------------------------------------------

@pytest.mark.parametrize("name,partial", [
    ("corp portal@work", "portal@w"),
    ("corp portal#prod", "portal#p"),
    ("corp portal?prod", "portal?p"),
])
def test_search_tab_completes_partial_with_breaking_char(ready_app, clip, pty_env,
                                                         name, partial):
    ready_app.session(add_cmds(name, "target.example", "tgt", "pw1")
                      + add_cmds("unrelated", "other.example", "oth", "pw2") + ["q"])
    p = pty_env(ready_app.home, clip.env())
    p.expect(r"master key:\s*$", flags=re.I | re.M)
    p.send(MASTER)
    p.expect(r"saved in the vault")
    pos = p.mark()
    p.send("s")
    p.expect_after(pos, r"search[^\n]*:\s*$", flags=re.I | re.M)
    pos = p.mark()
    p.type(partial + "\t")
    # The completed full name is displayed on the input line before Enter.
    p.expect_after(pos, re.escape(name), timeout=5)
    p.type("\r")
    p.expect_after(pos, ITEM_PROMPT.pattern, flags=re.I)
    p.send("b")
    p.send("q")
    assert p.wait_exit() == 0
