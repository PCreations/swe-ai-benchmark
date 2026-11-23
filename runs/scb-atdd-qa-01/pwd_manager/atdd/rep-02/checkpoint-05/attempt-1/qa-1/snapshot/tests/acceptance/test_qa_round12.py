"""Acceptance tests reproducing QA round 12 failures (checkpoint 4, QA round 3).

Observations from QA's report (checkpoint 3 regressions only):
- The output QA inspects starts with the setup banner and
  "hello and welcome! let's create your vault." : QA runs each checkpoint 3
  scenario as ONE terminal session, from vault creation through unlock,
  adding the secret and opening its item view (our earlier tests created the
  vault and the secret in separate runs).
- QA checks the item-view actions against that whole (lowercased) session
  output: an action for a field the secret does not have must not appear
  anywhere in it, and for a secret without login / password / URL the word
  "copy" must not appear at all.
- In the same single-session flow, after copying the password, changing the
  clipboard from another application and pressing Ctrl-C, the clipboard
  must keep the other application's content ("changed-by-other-app"); QA
  found "hunter2" in it.
"""
import re

from conftest import MASTER
from test_keyboard_clipboard import ITEM_PROMPT, PW, clip, copied_rx, pty_env, wait_for  # noqa: F401

LOGIN_ACTION = re.compile(r"\(l\)ogin|copy login", re.I)
PASSWORD_ACTION = re.compile(r"\(p\)assword|copy password|show password", re.I)
URL_ACTION = re.compile(r"\(u\)rl|copy url", re.I)


def _one_session_item_view(app, clip, pty_env, name, url, login, password, notes=()):
    """Create the vault, unlock, add one secret and open it: one session."""
    p = pty_env(app.home, clip.env())
    p.expect(r"choose(?: a)? master key:\s*$", flags=re.I)
    pos = p.mark()
    p.send(MASTER)
    p.expect_after(pos, r"(repeat|confirm|again)[^\n]*:\s*$", flags=re.I | re.M)
    p.send(MASTER)
    p.expect_after(pos, r"\nmaster key:\s*$", flags=re.I)
    p.send(MASTER)
    p.expect_after(pos, r"saved in the vault")
    pos = p.mark()
    p.send("a")
    p.expect_after(pos, r"name:\s*$", flags=re.I)
    pos = p.mark()
    p.send(name)
    p.expect_after(pos, r"url:\s*$", flags=re.I)
    pos = p.mark()
    p.send(url)
    p.expect_after(pos, r"login:\s*$", flags=re.I)
    pos = p.mark()
    p.send(login)
    p.expect_after(pos, r"password:\s*$", flags=re.I)
    pos = p.mark()
    p.send(password)
    p.expect_after(pos, r"notes[^\n]*:?\s*$", flags=re.I)
    for line in list(notes) + [""]:
        p.send(line)
    p.expect_after(pos, r"saved in the vault")
    pos = p.mark()
    p.send("s")
    p.expect_after(pos, r"search[^\n]*:\s*$", flags=re.I | re.M)
    pos = p.mark()
    p.send(name)
    p.expect_after(pos, ITEM_PROMPT.pattern, flags=re.I)
    p.drain(0.5)
    return p


def _finish(p):
    p.send("b")
    p.send("q")
    p.wait_exit()
    return p.buf.lower()


def test_one_session_item_view_login_only_has_no_password_or_url_action(app, clip, pty_env):
    p = _one_session_item_view(app, clip, pty_env, "LoginOnly", "", "solo-user", "")
    out = _finish(p)
    assert LOGIN_ACTION.search(out), out
    assert not PASSWORD_ACTION.search(out), out
    assert not URL_ACTION.search(out), out


def test_one_session_item_view_password_and_url_has_no_login_action(app, clip, pty_env):
    p = _one_session_item_view(app, clip, pty_env, "PwUrl", "pw.example.com", "", PW)
    out = _finish(p)
    assert PASSWORD_ACTION.search(out) and URL_ACTION.search(out), out
    assert not LOGIN_ACTION.search(out), out


def test_one_session_item_view_password_only_has_only_password_actions(app, clip, pty_env):
    p = _one_session_item_view(app, clip, pty_env, "PwOnly", "", "", PW)
    out = _finish(p)
    assert "show password" in out and "(p)assword" in out, out
    assert not LOGIN_ACTION.search(out), out
    assert not URL_ACTION.search(out), out


def test_one_session_item_view_url_only_has_only_url_action(app, clip, pty_env):
    p = _one_session_item_view(app, clip, pty_env, "UrlOnly", "url.example.com", "", "")
    out = _finish(p)
    assert URL_ACTION.search(out), out
    assert not LOGIN_ACTION.search(out), out
    assert not PASSWORD_ACTION.search(out), out


def test_one_session_item_view_without_login_password_url_never_says_copy(app, clip, pty_env):
    p = _one_session_item_view(app, clip, pty_env, "Bare", "", "", "", ["a-note"])
    out = _finish(p)
    assert "copy" not in out, out
    assert not (LOGIN_ACTION.search(out) or PASSWORD_ACTION.search(out)
                or URL_ACTION.search(out)), out


def test_one_session_copy_password_ctrl_c_leaves_changed_clipboard(app, clip, pty_env):
    p = _one_session_item_view(app, clip, pty_env, "GitHub", "github.com", "alice", "hunter2")
    pos = p.mark()
    p.send("p")
    p.expect_after(pos, copied_rx("password").pattern, flags=re.I)
    assert wait_for(lambda: clip.content() == "hunter2", 5), clip.content()
    clip.set("changed-by-other-app")
    pos = p.mark()
    p.type("\x03")
    p.expect_after(pos, ITEM_PROMPT.pattern, timeout=10, flags=re.I)
    p.drain(1.0)
    assert clip.content() == "changed-by-other-app"
    p.send("b")
    p.send("q")
    assert p.wait_exit() == 0
