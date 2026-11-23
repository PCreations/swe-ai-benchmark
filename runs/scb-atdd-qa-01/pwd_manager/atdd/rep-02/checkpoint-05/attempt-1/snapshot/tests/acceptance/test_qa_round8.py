"""Acceptance tests reproducing QA round 2 (checkpoint 3) failures.

Observations from QA's report:
- The Ctrl-C copy scenario waits for the confirmation "copied password to
  clipboard." (the confirmation names the field and reads
  "Copied <field> to clipboard.").
- The copy confirmations for login / url never appeared in QA's (headless,
  Linux) environment: the clipboard command line tools are on PATH but no
  DISPLAY / WAYLAND_DISPLAY variable is set. A clipboard tool found on PATH
  must be used (and its failure reported) rather than skipped.
- The item-view checks find the labels of absent fields on the item-view
  screen: an item view must not mention login / password / url when those
  values are empty (the "Item Category Name URL Login" table header shown
  inside the item view names them all).
- The checkpoint-1 regression now waits for the setup prompt with
  r"\\nmaster key:\\s*$" (the prompt text "master key:" starts a line).
"""
import re
import sys
from pathlib import Path

import pytest

from conftest import MASTER, add_cmds, vault_files
from test_keyboard_clipboard import (  # noqa: F401  (fixtures)
    FAKE_CLIP, PW, Clip, clip, item_views, run_piped,
)
from test_qa_round1 import pty_app_factory  # noqa: F401  (fixture)


class HeadlessClip(Clip):
    """Fake xclip / xsel only, PATH limited to them, no display variable."""

    def __init__(self, base):
        base = Path(base) / "headless"
        base.mkdir()
        self.dir = base / "fakebin"
        self.dir.mkdir()
        self.store = base / "clip.txt"
        self.log = base / "clip.log"
        self.store.write_bytes(b"initial-clipboard")
        self.log.write_bytes(b"")
        script = base / "fakeclip.py"
        script.write_text(FAKE_CLIP)
        for name in ("xclip", "xsel"):
            p = self.dir / name
            p.write_text('#!/bin/sh\nexec "%s" "%s" "%s" "%s" "$0" "$@"\n'
                         % (sys.executable, script, self.store, self.log))
            p.chmod(0o755)

    def env(self):
        # make_env removes DISPLAY / WAYLAND_DISPLAY.
        return {"PATH": str(self.dir)}


@pytest.fixture
def headless(tmp_path):
    return HeadlessClip(tmp_path)


def short_ttl(app, seconds=2):
    """Persist a short clipboard time-to-live with the ``-t`` flag so the
    copy scenarios (which do not test the default 15 s value, covered
    elsewhere) do not each wait 15 seconds; keeps the suite well within its
    overall time limit."""
    import os
    import subprocess
    from conftest import SCRIPT
    env = dict(os.environ, HOME=str(app.home), USERPROFILE=str(app.home), TERM="dumb",
               PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    cp = subprocess.run([sys.executable, str(SCRIPT), "-t", str(seconds)],
                        input=(MASTER + "\nq\n").encode(), stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT, cwd=str(app.home), env=env,
                        timeout=30, start_new_session=True)
    assert "saved in the vault" in cp.stdout.decode("utf-8", "replace")


def _after_first_item_prompt(out):
    low = out.lower()
    first = low.find("(d)elete")
    assert first != -1, out
    return low[low.find("\n", first):]


# --------------------------------------------------------------------------
# Confirmation wording
# --------------------------------------------------------------------------

@pytest.mark.parametrize("key,field", [("p", "password"), ("l", "login"), ("u", "url")])
def test_copy_confirmation_reads_copied_field_to_clipboard(ready_app, clip, key, field):
    ready_app.session(add_cmds("GitHub", "https://git.example.com", "alice", PW) + ["q"])
    short_ttl(ready_app)
    r = run_piped(ready_app.home, ["s", "GitHub", key, "b", "q"], clip.env(), timeout=50)
    assert not r.timed_out, r.out
    tail = _after_first_item_prompt(r.out)
    assert re.search(r"copied %s to clipboard\." % field, tail), r.out


# --------------------------------------------------------------------------
# Clipboard tools on PATH without a display variable
# --------------------------------------------------------------------------

@pytest.mark.parametrize("key,field,value", [
    ("l", "login", "alice@corp"),
    ("u", "url", "https://git.example.com"),
    ("p", "password", PW),
])
def test_copy_works_with_clipboard_tool_and_no_display(ready_app, headless, key, field, value):
    ready_app.session(add_cmds("GitHub", "https://git.example.com", "alice@corp", PW)
                      + ["q"])
    short_ttl(ready_app)
    r = run_piped(ready_app.home, ["s", "GitHub", key, "b", "q"], headless.env(), timeout=50)
    assert not r.timed_out, r.out
    assert r.returncode == 0, r.out
    assert "Traceback" not in r.out, r.out
    # Ignore the redisplayed item-view prompt ("Copy: ... (p)assword ...").
    tail = "\n".join(l for l in _after_first_item_prompt(r.out).splitlines()
                     if "(d)elete" not in l)
    assert re.search(r"cop\w*[^\n]*%s|%s[^\n]*cop\w*" % (field, field), tail), r.out
    assert value in headless.copies(), (headless.copies(), r.out)
    # Cleared when the (shortened) time-to-live expires.
    assert headless.content() == "", (headless.content(), r.out)


# --------------------------------------------------------------------------
# Item view does not mention absent fields
# --------------------------------------------------------------------------

def _item_screen(app, clip, name, url, login, password, notes=()):
    app.session(add_cmds(name, url, login, password, list(notes)) + ["q"])
    r = run_piped(app.home, ["s", name, "b", "q"], clip.env(), timeout=40)
    assert not r.timed_out, r.out
    views = item_views(r.out)
    assert views, r.out
    return views[-1].lower()


@pytest.mark.parametrize("name,url,login,password,absent,present", [
    ("Alpha", "", "solo-user", "", ("password", "url"), ("(l)ogin",)),
    ("Bravo", "bravo.example", "", "pw-bravo", ("login",), ("(p)assword", "(u)rl",
                                                            "show password")),
    ("Charlie", "", "", "pw-charlie", ("login", "url"), ("(p)assword", "show password")),
    ("Delta", "delta.example", "", "", ("login", "password"), ("(u)rl",)),
    ("Echo", "", "", "", ("login", "password", "url", "cop"), ()),
])
def test_item_view_screen_never_names_absent_fields(ready_app, clip, name, url, login,
                                                     password, absent, present):
    screen = _item_screen(ready_app, clip, name, url, login, password, ["a note"])
    for word in absent:
        assert word not in screen, (word, screen)
    for action in present:
        assert action in screen, (action, screen)
    for action in ("(e)dit", "(d)elete", "(s)earch"):
        assert action in screen, (action, screen)


# --------------------------------------------------------------------------
# Setup prompt: "master key:" starting its own line
# --------------------------------------------------------------------------

# QA round 3 of checkpoint 3 waits again for r"choose(?: a)? master key:\s*$"
# (see test_qa_round9.py). Both QA patterns are anchored at the end of the
# output, so no single prompt satisfies both: accept either form here.
QA_SETUP_PROMPT = r"(?:\n|choose(?: a)? )master key:\s*$"


def test_setup_master_key_prompt_starts_line_piped(app):
    r = app.run([MASTER, MASTER, MASTER, "q"])
    assert not r.timed_out, r.out
    welcome = re.search(r"welcome", r.out, re.I)
    assert welcome, r.out
    assert re.search(r"(?:\n|choose(?: a)? )master key:", r.out[welcome.end():], re.I), r.out
    assert vault_files(app.home)
    assert "0 saved in the vault" in r.out, r.out


def test_setup_master_key_entries_do_not_echo_in_tty_newline_pattern(app, pty_app_factory):
    p = pty_app_factory(app.home)
    p.expect(r"welcome", flags=re.I)
    p.expect(QA_SETUP_PROMPT, flags=re.I)
    pos = p.mark()
    p.send(MASTER)
    p.expect_after(pos, r"(repeat|confirm|again)[^\n]*:\s*$", flags=re.I | re.M)
    pos2 = p.mark()
    p.send(MASTER)
    p.expect_after(pos2, r"master key:\s*$", flags=re.I | re.M)
    assert MASTER not in p.buf[pos:], p.buf
    assert vault_files(app.home)
    pos3 = p.mark()
    p.send(MASTER)
    p.expect_after(pos3, r"0 saved in the vault")
    assert MASTER not in p.buf[pos3:], p.buf
    p.send("q")
    p.wait_exit()
