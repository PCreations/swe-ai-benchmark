"""Acceptance tests reproducing QA round 10 failures (checkpoint 4).

Observations from QA's report:
- With only ``-c`` supplied, QA expects the payload on its default location
  ``~/.vault/.secure.db``. The default payload file is therefore
  ``~/.vault/.secure.db`` (the metadata stays ``~/.vault/config.json``).
  Several regression scenarios (missing config, config without payload,
  item view prompts, Ctrl-C clipboard) locate the payload there too.
- A persisted ``-a N`` must apply on the next run: the vault locks after N
  idle seconds while waiting at the menu, without further input.
- In a terminal, the prompt shown once setup is done (the unlock prompt) is
  "Master key: " on its own line (QA waits for r"\\nmaster key:\\s*$"), while
  the first setup prompt still reads "... choose a master key: ".
"""
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from conftest import MASTER, SCRIPT, add_cmds, run_app
from test_keyboard_clipboard import (  # noqa: F401  (fixtures)
    ITEM_PROMPT, PW, clip, copied_rx, item_views, open_item_pty, pty_env,
    run_piped, wait_for,
)
from test_qa_round1 import pty_app_factory  # noqa: F401

PAYLOAD = Path(".vault") / ".secure.db"
CONFIG = Path(".vault") / "config.json"


def env_for(home):
    env = dict(os.environ)
    env.update({"HOME": str(home), "USERPROFILE": str(home), "TERM": "dumb",
                "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"})
    return env


def run_args(home, args, lines, timeout=30):
    data = "".join(l + "\n" for l in lines)
    cp = subprocess.run([sys.executable, str(SCRIPT)] + list(args), input=data.encode(),
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=str(home),
                        env=env_for(home), timeout=timeout, start_new_session=True)
    return cp.stdout.decode("utf-8", "replace")


def setup_default(app):
    r = app.run([MASTER, MASTER, MASTER, "q"])
    assert not r.timed_out, r.out
    assert (app.home / PAYLOAD).is_file(), \
        ("payload not at ~/.vault/.secure.db", sorted(os.listdir(app.home / ".vault")))
    return r


# --------------------------------------------------------------------------
# Default payload location
# --------------------------------------------------------------------------

def test_default_setup_writes_payload_to_secure_db(app):
    setup_default(app)
    assert (app.home / CONFIG).is_file()


def test_c_flag_only_uses_custom_config_with_default_payload(app):
    out = run_args(app.home, ["-c", "custom/meta/settings.json"],
                   [MASTER, MASTER, MASTER, "q"])
    assert (app.home / "custom" / "meta" / "settings.json").is_file(), out
    assert (app.home / PAYLOAD).is_file(), (out, list((app.home / ".vault").glob("*"))
                                           if (app.home / ".vault").exists() else None)
    assert not (app.home / CONFIG).exists(), out


# --------------------------------------------------------------------------
# Checkpoint 1 regressions
# --------------------------------------------------------------------------

def test_config_without_payload_restarts_setup_flow(app):
    setup_default(app)
    (app.home / PAYLOAD).unlink()
    r = app.run([MASTER, MASTER, MASTER, "q"])
    assert not r.timed_out, r.out
    assert "welcome" in r.out.lower(), r.out
    assert (app.home / PAYLOAD).is_file(), r.out


def test_missing_config_exits_before_master_key_prompt(app):
    setup_default(app)
    for p in (app.home / ".vault").iterdir():
        if p.name != ".secure.db" and p.is_file():
            p.unlink()
    r = app.run([MASTER, MASTER, MASTER, "q"])
    assert not r.timed_out, r.out
    low = r.out.lower()
    assert "master key" not in low, r.out
    assert "welcome" not in low, r.out
    assert "config" in low, r.out
    assert r.returncode != 0, r.out


def test_setup_then_unlock_prompt_on_its_own_line_in_tty(app, pty_app_factory):
    p = pty_app_factory(app.home)
    p.expect(r"choose(?: a)? master key:\s*$", flags=re.I)
    pos = p.mark()
    p.send(MASTER)
    p.expect_after(pos, r"(repeat|confirm|again)[^\n]*:\s*$", flags=re.I | re.M)
    p.send(MASTER)
    p.expect_after(pos, r"\nmaster key:\s*$", flags=re.I)
    assert MASTER not in p.buf[pos:], p.buf
    p.send(MASTER)
    p.expect_after(pos, r"saved in the vault")
    p.send("q")
    assert p.wait_exit() == 0
    assert (app.home / PAYLOAD).is_file()


# --------------------------------------------------------------------------
# Persisted auto-lock applies (idle) on the next run
# --------------------------------------------------------------------------

def test_persisted_auto_lock_flag_locks_idle_vault_on_next_run(app):
    out = run_args(app.home, ["-a", "2"], [MASTER, MASTER, MASTER, "q"])
    assert "2" in out, out
    proc = subprocess.Popen([sys.executable, str(SCRIPT)], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            cwd=str(app.home), env=env_for(app.home),
                            start_new_session=True)
    chunks = []

    def reader():
        while True:
            data = proc.stdout.read1(4096)
            if not data:
                return
            chunks.append(data)

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    try:
        proc.stdin.write((MASTER + "\n").encode())
        proc.stdin.flush()
        text = lambda: b"".join(chunks).decode("utf-8", "replace")  # noqa: E731
        assert wait_for(lambda: "saved in the vault" in text(), 15), text()
        menu_at = text().find("saved in the vault")
        # No further input: the vault must lock by itself after ~2 s.
        assert wait_for(lambda: re.search(r"lock", text()[menu_at:], re.I), 20), text()
    finally:
        proc.kill()
        proc.wait(timeout=10)
        t.join(timeout=5)


# --------------------------------------------------------------------------
# Checkpoint 3 regressions on the default payload location
# --------------------------------------------------------------------------

def _view_prompt(app, clip, name, url, login, password, notes=()):
    setup_default(app)
    app.session(add_cmds(name, url, login, password, list(notes)) + ["q"])
    r = run_piped(app.home, ["s", name, "b", "q"], clip.env())
    assert not r.timed_out, r.out
    views = item_views(r.out)
    assert views, r.out
    return views[0].lower()


def test_item_view_login_only(app, clip):
    v = _view_prompt(app, clip, "LoginOnly", "", "solo-user", "")
    assert "(l)ogin" in v and "(p)assword" not in v and "(u)rl" not in v, v
    assert "show password" not in v, v


def test_item_view_password_and_url(app, clip):
    v = _view_prompt(app, clip, "PwUrl", "pw.example.com", "", PW)
    assert "(p)assword" in v and "(u)rl" in v and "(l)ogin" not in v, v


def test_item_view_password_only(app, clip):
    v = _view_prompt(app, clip, "PwOnly", "", "", PW)
    assert "(p)assword" in v and "show password" in v, v
    assert "(l)ogin" not in v and "(u)rl" not in v, v


def test_item_view_url_only(app, clip):
    v = _view_prompt(app, clip, "UrlOnly", "url.example.com", "", "")
    assert "(u)rl" in v and "(l)ogin" not in v and "(p)assword" not in v, v
    assert "show password" not in v, v


def test_item_view_without_login_password_url(app, clip):
    v = _view_prompt(app, clip, "Bare", "", "", "", ["a-note"])
    for word in ("copy", "(l)ogin", "(p)assword", "(u)rl", "show password"):
        assert word not in v, (word, v)


def test_copy_password_ctrl_c_leaves_changed_clipboard(app, clip, pty_env):
    setup_default(app)
    app.session(add_cmds("GitHub", "github.com", "alice", "hunter2") + ["q"])
    p = pty_env(app.home, clip.env())
    open_item_pty(p, "alice")
    pos = p.mark()
    p.send("p")
    p.expect_after(pos, copied_rx("password").pattern, flags=re.I)
    assert wait_for(lambda: clip.content() == "hunter2", 5)
    clip.set("changed-by-other-app")
    pos = p.mark()
    p.type("\x03")
    p.expect_after(pos, ITEM_PROMPT.pattern, timeout=10, flags=re.I)
    p.drain(0.5)
    assert clip.content() == "changed-by-other-app"
    p.send("b")
    p.send("q")
    assert p.wait_exit() == 0
