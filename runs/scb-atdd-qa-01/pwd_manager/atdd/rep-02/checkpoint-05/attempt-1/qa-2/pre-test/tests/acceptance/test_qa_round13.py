"""Acceptance tests reproducing QA round 13 failures (checkpoint 5, QA round 1).

Observations from QA's report (checkpoint 3 regressions):
- QA checks the item-view actions against the whole (lowercased) output of
  ONE session, from vault creation to quitting. For a secret without a
  login, QA finds a login action in that output.
- Since this checkpoint the main menu advertises the lock command as
  "(l) lock". "(l)" is exactly the key marker the item view uses for the
  "copy login" action ("Copy: (l)ogin ..."), so the main menu shown before
  and after the item view makes every session look as if a login action
  were offered. The lock command must still be advertised, but without
  reusing the "(l)" marker of the login copy action.

These tests use piped stdin (no terminal needed) and are deterministic.
"""
import os
import subprocess
import sys

import pytest

from conftest import MASTER, SCRIPT

PW = "Zq7#wLp2!mX9vR4tK"


def _env(home):
    env = dict(os.environ)
    env.update({"HOME": str(home), "USERPROFILE": str(home), "TERM": "dumb",
                "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"})
    for k in ("DISPLAY", "WAYLAND_DISPLAY"):
        env.pop(k, None)
    return env


def _one_session(home, name, url, login, password, notes=()):
    """Create the vault, unlock, add one secret, open it, go back, quit."""
    lines = [MASTER, MASTER, MASTER,
             "a", name, url, login, password] + list(notes) + ["",
             "s", name, "b", "q"]
    data = "".join(l + "\n" for l in lines)
    try:
        cp = subprocess.run([sys.executable, str(SCRIPT)], input=data.encode(),
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            cwd=str(home), env=_env(home), timeout=40,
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
def test_one_session_without_login_never_shows_login_key_marker(
        tmp_path, name, url, login, password, notes):
    home = tmp_path / "home"
    home.mkdir()
    rc, out = _one_session(home, name, url, login, password, notes)
    assert rc == 0, out
    assert "(l)" not in out, out


def test_one_session_with_login_still_offers_login_copy(tmp_path):
    # Guard: the login copy action keeps its marker when a login exists.
    home = tmp_path / "home"
    home.mkdir()
    rc, out = _one_session(home, "LoginOnly", "", "solo-user", "")
    assert rc == 0, out
    assert "(l)ogin" in out, out


def test_main_menu_still_advertises_lock_command(tmp_path):
    # Guard (spec): the main menu must advertise the lock command, and "l"
    # must still lock the vault.
    home = tmp_path / "home"
    home.mkdir()
    rc, out = _one_session(home, "Bare", "", "", "", ("a-note",))
    menu = [l for l in out.splitlines() if "(q)uit" in l]
    assert menu and all("lock" in l for l in menu), out
