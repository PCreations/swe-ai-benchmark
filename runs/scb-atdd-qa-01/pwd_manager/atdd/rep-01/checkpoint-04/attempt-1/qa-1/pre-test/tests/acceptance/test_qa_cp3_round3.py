"""QA round 3 for checkpoint 3.

Reproduced observations:
  * item-view prompt checks: QA inspects the line holding the item-view
    prompt. Over a pipe the typed key is not echoed, so whatever the program
    prints next (e.g. "Nothing to copy: the password is empty.") lands on the
    prompt line and makes QA believe absent actions (password / url / login /
    copy) are advertised. Messages printed after the item-view prompt must
    start on a new line.
  * copy / TTL failures: QA's clipboard tool behaves like a real X11
    selection owner that keeps running after it has taken the clipboard.
    The program must not block on that process: the confirmation has to be
    printed promptly, the TTL countdown must clear the clipboard, and the
    value must not be written again later (which would overwrite changes
    made by other applications).
"""
import re
import stat
import sys
import time

import pytest

from conftest import MASTER
from test_keyboard_clipboard import Live, ok, plain, wait_for

ITEM_PROMPT_RE = re.compile(r"\(e\)dit", re.I)
PW = "Qa3-Pass-55yy"
LOGIN = "dave@example.net"
URL = "https://qa3.example"


@pytest.fixture
def r3_vault(ready_vault):
    v = ready_vault
    lines = (v.add_secret("AllThree", URL, LOGIN, PW, ["note-all"])
             + v.add_secret("NoneSet", "", "", "", ["note-none"])
             + v.add_secret("LoginOnly", "", LOGIN, "", ["note-login"])
             + v.add_secret("PassOnly", "", "", PW, ["note-pass"])
             + v.add_secret("UrlOnly", URL, "", "", ["note-url"])
             + v.add_secret("PassUrl", URL, "", PW, ["note-passurl"])
             + ["q"])
    ok(v.session(lines))
    return v


def prompt_lines(output):
    return [ln.lower() for ln in plain(output).split("\n") if ITEM_PROMPT_RE.search(ln)]


@pytest.mark.parametrize("name,keys,absent", [
    ("LoginOnly", ["p", "u"], ["password", "url"]),
    ("PassUrl", ["l"], ["login"]),
    ("PassOnly", ["l", "u"], ["login", "url"]),
    ("UrlOnly", ["l", "p"], ["login", "password"]),
    ("NoneSet", ["l", "p", "u"], ["copy", "login", "password", "url"]),
])
def test_item_prompt_line_not_polluted_by_following_messages(r3_vault, name, keys, absent):
    r = r3_vault.session(["s", name] + keys + ["b", "q"])
    ok(r)
    lines = prompt_lines(r.output)
    assert lines, r.output
    for ln in lines:
        for word in absent:
            assert word not in ln, (word, ln)


# ------------------------------------------------------------ lingering clipboard owner

LINGER_CLIP = r'''
import os, sys, time
path = os.environ["FAKE_CLIP_FILE"]
args = sys.argv[1:]
if any(a in ("-o", "-out", "--output") for a in args):
    try:
        with open(path, "rb") as fh:
            sys.stdout.buffer.write(fh.read())
    except FileNotFoundError:
        pass
    sys.exit(0)
data = sys.stdin.buffer.read()
with open(path, "wb") as fh:
    fh.write(data)
sys.stdout.flush()
# keep owning the selection (like xclip -loops / a foreground owner) until
# another program takes the clipboard, at most 30 seconds
end = time.monotonic() + 30
while time.monotonic() < end:
    time.sleep(0.1)
    try:
        with open(path, "rb") as fh:
            if fh.read() != data:
                break
    except FileNotFoundError:
        break
'''


def lingering_clipboard(tmp_path):
    bindir = tmp_path / "lingerbin"
    bindir.mkdir()
    p = bindir / "xclip"
    p.write_text("#!" + sys.executable + "\n" + LINGER_CLIP)
    p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    clip = tmp_path / "clipboard.txt"
    clip.write_text("initial-clip-content")
    return {"PATH": str(bindir), "FAKE_CLIP_FILE": str(clip), "DISPLAY": ":0"}, clip


def open_item(live, query):
    live.expect(r"(?i)master key", 0, timeout=10)
    live.send(MASTER)
    live.expect(r"saved in the vault", 0, timeout=15)
    live.send("s")
    live.expect(r"(?i)search query", 0, timeout=10)
    start = live.pos()
    live.send(query)
    live.expect(ITEM_PROMPT_RE, start, timeout=10)


@pytest.mark.parametrize("key,word,value", [
    ("l", "login", LOGIN), ("u", "url", URL), ("p", "password", PW)])
def test_copy_confirmation_prompt_with_lingering_clipboard_owner(r3_vault, tmp_path, key, word, value):
    env, clip = lingering_clipboard(tmp_path)
    live = Live(r3_vault.home, env)
    try:
        open_item(live, "AllThree")
        start = live.pos()
        live.send(key)
        live.expect(re.compile(r"copied[^\n]*%s|%s[^\n]*copied" % (word, word), re.I),
                    start, timeout=5)
        assert wait_for(lambda: clip.read_text() == value, 3), clip.read_text()
    finally:
        live.kill()


@pytest.mark.parametrize("key", ["l", "p"])
def test_copy_ttl_clears_with_lingering_clipboard_owner(r3_vault, tmp_path, key):
    env, clip = lingering_clipboard(tmp_path)
    live = Live(r3_vault.home, env)
    try:
        open_item(live, "AllThree")
        start = live.pos()
        live.send(key)
        live.expect(r"(?i)copied", start, timeout=5)
        out = live.finish(["b", "q"], timeout=25)
        assert "Traceback" not in out, out
        assert clip.read_text().strip() == "", clip.read_text()
    finally:
        live.kill()


def test_copy_ctrl_c_leaves_changed_clipboard_with_lingering_owner(r3_vault, tmp_path):
    env, clip = lingering_clipboard(tmp_path)
    live = Live(r3_vault.home, env)
    try:
        open_item(live, "AllThree")
        start = live.pos()
        live.send("p")
        assert wait_for(lambda: clip.read_text() == PW, 5), clip.read_text()
        live.expect(r"(?i)copied", start, timeout=5)
        clip.write_text("changed-by-other-app")
        live.sigint()
        live.expect(r"\(e\)dit", live.pos(), timeout=8)
        time.sleep(1)
        assert clip.read_text() == "changed-by-other-app"
    finally:
        live.kill()
