"""QA round 1 for checkpoint 3 (clipboard / reveal / suggestions / completion).

Reproduces QA's failing scenarios:
  * QA detects the item view through its prompt text "(b)ack to vault";
  * the hidden-password line must look like "password: *****" (or bare stars);
  * clipboard tools present on PATH must be used even when DISPLAY /
    WAYLAND_DISPLAY are not set (QA's fake clipboard on a headless box);
  * after login tab-completion the notes step must be announced with "notes".
"""
import re
import time

import pytest

from conftest import MASTER
from test_keyboard_clipboard import (
    FAKE_CLIP, Live, PtySession, _unlock_pty, ok, plain, wait_for,
)

BACK_RE = re.compile(r"\(b\)ack to vault", re.I)
# QA cp5 round 3: an unavailable copy key must not print a "nothing to copy"
# message (QA asserts "copy" never appears for an item without copyable
# fields); the program only has to stay on the item view (prompt shown again).
NOTHING_RE = re.compile(r"\(e\)dit", re.I)
SUGGEST_RE = re.compile(r"suggest|generated password", re.I)

PW = "Qa-Pass-77zz"
LOGIN = "carol@example.net"
URL = "https://qa.example"
VALUES = {"l": LOGIN, "p": PW, "u": URL}
FIELD_WORD = {"l": "login", "p": "password", "u": "url"}


# ------------------------------------------------------------ helpers

def headless_clipboard(tmp_path):
    """Fake xclip/xsel/wl-* only (no pbcopy), and no DISPLAY variables."""
    import stat
    import sys
    bindir = tmp_path / "headlessbin"
    bindir.mkdir()
    script = "#!" + sys.executable + "\n" + FAKE_CLIP
    for name in ("xclip", "xsel", "wl-copy", "wl-paste"):
        p = bindir / name
        p.write_text(script)
        p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    clip = tmp_path / "clipboard.txt"
    clip.write_text("initial-clip-content")
    env = {"PATH": str(bindir), "FAKE_CLIP_FILE": str(clip)}
    return env, clip


@pytest.fixture
def qa_vault(ready_vault):
    v = ready_vault
    lines = (v.add_secret("AllThree", URL, LOGIN, PW, ["note-all"])
             + v.add_secret("NoneSet", "", "", "", ["note-none"])
             + v.add_secret("LoginOnly", "", LOGIN, "", ["note-login"])
             + v.add_secret("PassOnly", "", "", PW, ["note-pass"])
             + v.add_secret("UrlOnly", URL, "", "", ["note-url"])
             + v.add_secret("PassUrl", URL, "", PW, ["note-passurl"])
             + ["q"])
    r = v.session(lines)
    ok(r)
    assert "6 saved in the vault" in r.output
    return v


def item_block(output, note):
    """Item-view text: from the secret's notes to the end of the
    '(b)ack to vault' prompt line that follows them."""
    text = plain(output)
    i = text.rfind(note)
    assert i >= 0, text
    m = BACK_RE.search(text, i)
    assert m, "item view prompt '(b)ack to vault' not found:\n" + text[i:]
    end = text.find("\n", m.end())
    end = len(text) if end < 0 else end
    # include the table row above the notes as well
    start = text.rfind("\n", 0, max(0, text.rfind("\n", 0, i)))
    return text[start + 1:end]


def open_item_live(live, query):
    live.expect(r"(?i)master key")
    live.send(MASTER)
    live.expect(r"saved in the vault")
    live.send("s")
    live.expect(r"(?i)search")
    start = live.pos()
    live.send(query)
    live.expect(BACK_RE, start)


# ------------------------------------------------------------ item view prompt

@pytest.mark.parametrize("name,note,has", [
    ("AllThree", "note-all", "lpu"),
    ("NoneSet", "note-none", ""),
    ("LoginOnly", "note-login", "l"),
    ("PassOnly", "note-pass", "p"),
    ("UrlOnly", "note-url", "u"),
    ("PassUrl", "note-passurl", "pu"),
])
def test_item_view_prompt_back_to_vault_and_copy_actions(qa_vault, name, note, has):
    r = qa_vault.session(["s", name, "b", "q"])
    ok(r)
    block = item_block(r.output, note)
    low = block.lower()
    # the notes line is part of the block; drop it for action checks
    low = low.replace(note, "")
    for key, label in (("l", "(l)ogin"), ("p", "(p)assword"), ("u", "(u)rl")):
        if key in has:
            assert label in low, block
        else:
            assert label not in low, block
    if "p" in has:
        assert "show password" in low, block
    else:
        assert "show password" not in low, block
    if not has:
        assert "copy" not in low, block
    assert "(e)dit" in low and "(d)elete" in low and "(s)earch" in low, block


# ------------------------------------------------------------ show password mask

def test_show_password_mask_line_is_only_stars(qa_vault):
    r = qa_vault.session(["s", "AllThree", "o", "b", "q"])
    ok(r)
    text = plain(r.output)
    i = text.find(PW, text.rfind("note-all"))
    assert i >= 0, text
    m = re.search(r"\n(?:password:\s*)?\*{5,}\n", text[i:], re.I)
    assert m, text[i:]


# ------------------------------------------------------------ copy (headless)

@pytest.mark.parametrize("key", ["l", "p", "u"])
def test_copy_confirmation_with_headless_clipboard_tools(qa_vault, tmp_path, key):
    env, clip = headless_clipboard(tmp_path)
    live = Live(qa_vault.home, env)
    try:
        open_item_live(live, "AllThree")
        start = live.pos()
        live.send(key)
        word = FIELD_WORD[key]
        live.expect(re.compile(r"cop\w*[^\n]*%s|%s[^\n]*cop\w*" % (word, word), re.I),
                    start, timeout=8)
        assert wait_for(lambda: clip.read_text().strip() == VALUES[key], 5), clip.read_text()
        live.sigint()
        live.expect(BACK_RE, start, timeout=8)
        live.finish(["b", "q"])
    finally:
        live.kill()


@pytest.mark.parametrize("key", ["l", "p"])
def test_copy_ttl_expiry_clears_clipboard(qa_vault, tmp_path, key):
    env, clip = headless_clipboard(tmp_path)
    live = Live(qa_vault.home, env)
    try:
        open_item_live(live, "AllThree")
        start = live.pos()
        live.send(key)
        live.expect(r"(?i)copied", start, timeout=8)
        assert wait_for(lambda: clip.read_text().strip() == VALUES[key], 5), clip.read_text()
        out = live.finish(["b", "q"], timeout=35)
        assert "Traceback" not in out, out
        assert clip.read_text().strip() == "", clip.read_text()
    finally:
        live.kill()


@pytest.mark.parametrize("key", ["l", "p", "u"])
def test_copy_ttl_leaves_changed_clipboard(qa_vault, tmp_path, key):
    env, clip = headless_clipboard(tmp_path)
    live = Live(qa_vault.home, env)
    try:
        open_item_live(live, "AllThree")
        start = live.pos()
        live.send(key)
        live.expect(r"(?i)copied", start, timeout=8)
        assert wait_for(lambda: clip.read_text().strip() == VALUES[key], 5), clip.read_text()
        clip.write_text("other-app-content")
        out = live.finish(["b", "q"], timeout=35)
        assert "Traceback" not in out, out
        assert clip.read_text() == "other-app-content"
    finally:
        live.kill()


def test_copy_password_ctrl_c_leaves_changed_clipboard(qa_vault, tmp_path):
    env, clip = headless_clipboard(tmp_path)
    live = Live(qa_vault.home, env)
    try:
        open_item_live(live, "AllThree")
        start = live.pos()
        live.send("p")
        live.expect(r"(?i)copied", start, timeout=8)
        assert wait_for(lambda: clip.read_text().strip() == PW, 5), clip.read_text()
        clip.write_text("other-app-content")
        t0 = time.monotonic()
        live.sigint()
        live.expect(BACK_RE, start, timeout=8)
        assert time.monotonic() - t0 < 8
        assert clip.read_text() == "other-app-content"
        live.finish(["b", "q"])
    finally:
        live.kill()


# ------------------------------------------------------------ nothing to copy

@pytest.mark.parametrize("name,key", [
    ("PassUrl", "l"),     # missing login
    ("UrlOnly", "p"),     # missing password
    ("LoginOnly", "u"),   # missing url
])
def test_copy_unavailable_field_stays_in_item_view(qa_vault, tmp_path, name, key):
    env, clip = headless_clipboard(tmp_path)
    live = Live(qa_vault.home, env)
    try:
        open_item_live(live, name)
        start = live.pos()
        live.send(key)
        m = live.expect(NOTHING_RE, start, timeout=8)
        # still in item view: edit menu is reachable, back works
        live.expect(BACK_RE, start, timeout=8)
        live.send("b")
        live.expect(r"saved in the vault", m.end(), timeout=8)
        live.finish(["q"])
        assert clip.read_text() == "initial-clip-content"
    finally:
        live.kill()


# ------------------------------------------------------------ edit password suggestion

def test_edit_password_suggestion_then_back_to_item_view(qa_vault):
    r = qa_vault.session(["s", "AllThree", "e", "p", "Edited-Pw-1", "o", "b", "q"])
    ok(r)
    text = plain(r.output)
    i = text.find("Choose what you would like to edit")
    assert i >= 0, text
    p = re.search(r"(?i)new password", text[i:])
    assert p, text[i:]
    assert SUGGEST_RE.search(text[i:i + p.start()]), text[i:]
    after = text[i + p.end():]
    assert BACK_RE.search(after), after
    assert "Edited-Pw-1" in after, after


# ------------------------------------------------------------ login completion

def test_login_tab_completion_then_notes_prompt(ready_vault):
    v = ready_vault
    ok(v.session(v.add_secret("First", "", "dave@corp #1?", "pw1", ["n1"]) + ["q"]))
    s = PtySession(v.home)
    try:
        _unlock_pty(s)
        s.write("a\r")
        s.expect(r"Name:")
        s.write("Second\r")
        s.expect(r"URL:")
        s.write("\r")
        start = len(s.text)
        s.expect(r"Login:", start)
        s.pause(0.3)
        s.write("dav\t")
        s.pause(0.5)
        s.write("\r")
        s.expect(r"Password:", start)
        s.write("pw2\r")
        s.expect(r"notes", start)   # QA waits for lowercase 'notes'
        s.write("\r")
        s.expect(r"2 saved in the vault")
        s.write("q\r")
        s.expect(r"Goodbye")
    finally:
        s.close()
    r = v.session(["s", "Second", "b", "q"])
    ok(r)
    rows = [l for l in plain(r.output).splitlines() if "Second" in l and "dave" in l]
    assert rows and "dave@corp #1?" in rows[-1], plain(r.output)
