"""QA round 2 for checkpoint 5: regressions reported by QA.

Scenarios follow QA's report: item view prompts, edit menu, multi-result
selection, clipboard handling under the auto-lock clock harness.
"""
import os
import re
import signal
import stat
import sys

import pytest

from conftest import MASTER
from test_qa_cp5_round1 import FAKE_CLIP, plain, start, clock, sessions  # noqa: F401


def _item_prompt(out, marker):
    """Last item-view action prompt shown after `marker`."""
    text = plain(out)
    text = text[text.rindex(marker):]
    lines = [l for l in text.splitlines() if "(e)dit" in l or "(s)earch again" in l]
    assert lines, text
    return lines[-1].lower()


def _add(v, name, url="", login="", pw=""):
    r = v.session(v.add_secret(name, url, login, pw) + ["q"])
    assert r.returncode == 0, r.output


@pytest.mark.parametrize("url,login,pw,present,absent", [
    ("", "onlylogin", "", ["(l)"], ["(p)", "(u)", "show password"]),
    ("https://pu.example", "", "pw1", ["(p)", "(u)"], ["(l)"]),
    ("", "", "pw1", ["(p)", "show password"], ["(l)", "(u)"]),
    ("https://u.example", "", "", ["(u)"], ["(l)", "(p)", "show password"]),
    ("", "", "", [], ["copy", "(l)", "(p)", "(u)"]),
])
def test_item_view_prompt_lists_only_available_actions(ready_vault, url, login, pw,
                                                       present, absent):
    _add(ready_vault, "PromptItemZ", url, login, pw)
    r = ready_vault.session(["s", "PromptItemZ", "b", "q"])
    prompt = _item_prompt(r.output, "PromptItemZ")
    for a in present:
        assert a in prompt, prompt
    for a in absent:
        assert a not in prompt, prompt
    # nothing outside the item view (main menu, lock hint...) advertises a
    # copy/show action for a field the item does not have
    whole = plain(r.output).lower()
    if not (url or login or pw):
        assert "copy" not in whole, whole


def test_multi_result_invalid_selection_returns_to_menu(ready_vault):
    _add(ready_vault, "gamma one", login="g1")
    _add(ready_vault, "gamma backup", login="g2")
    r = ready_vault.session(["s", "gamma", "99", "q"])
    out = plain(r.output).lower()
    after = out[out.rindex("99"):] if "99" in out else out
    idx = out.find("invalid")
    assert idx >= 0, out
    assert "gamma backup" not in out[idx:], out
    assert "saved in the vault" in out[idx:], out


@pytest.mark.parametrize("field,key,new", [
    ("name", "n", "RenamedQ"),
    ("url", "u", "https://new.example"),
    ("login", "l", "newlogin"),
])
def test_edit_menu_advertises_and_applies_field(ready_vault, field, key, new):
    _add(ready_vault, "EditTargetQ", "https://old.example", "oldlogin", "oldpw")
    r = ready_vault.session(["s", "EditTargetQ", "e"])
    menu = plain(r.output)
    menu = menu[menu.rindex("(e)dit"):].lower()
    for word in ("category", "name", "url", "login", "password", "notes"):
        assert re.search(r"\(\w\)\s*%s|\w*\(\w\)\w*" % word, menu) and word in menu.replace("(", "").replace(")", ""), menu
    r = ready_vault.session(["s", "EditTargetQ", "e", key, new, "b", "q"])
    assert r.returncode == 0, r.output
    r = ready_vault.session(["all", "b", "q"])
    assert new in plain(r.output), r.output


def _fake_clip(tmp_path):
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
    return clip, extra


def test_clipboard_receives_value_then_clears_and_exits(ready_vault, clock, sessions, tmp_path):
    _add(ready_vault, "ClipItemQ", pw="hunter2")
    clip, extra = _fake_clip(tmp_path)
    live = start(ready_vault, clock, sessions, extra)
    live.send("s")
    live.send("ClipItemQ")
    live.expect(r"\(e\)dit", timeout=10)
    base = live.pos()
    live.send("p")
    live.expect(r"(?i)copied", base, timeout=10)
    assert clip.read_text() == "hunter2"
    clock.advance(20)
    live.expect(r"(?i)clipboard cleared", base, timeout=8)
    assert clip.read_text() == ""
    out = live.finish(["b", "q"], timeout=10)
    assert live.proc.returncode == 0, out


def test_ctrl_c_leaves_changed_clipboard_untouched(ready_vault, clock, sessions, tmp_path):
    _add(ready_vault, "ClipItemR", pw="hunter2")
    clip, extra = _fake_clip(tmp_path)
    live = start(ready_vault, clock, sessions, extra)
    live.send("s")
    live.send("ClipItemR")
    live.expect(r"\(e\)dit", timeout=10)
    base = live.pos()
    live.send("p")
    live.expect(r"(?i)cleared in", base, timeout=10)
    clip.write_text("changed-by-other-app")
    live.proc.send_signal(signal.SIGINT)
    live.expect(r"(?i)untouched|changed", base, timeout=8)
    out = live.finish(["b", "q"], timeout=10)
    assert clip.read_text() == "changed-by-other-app", out


# ------------------------------------------------------------ typed-ahead input on a terminal
#
# QA drives the program with stdin attached to a terminal and stdout captured
# through a pipe, typing answers ahead of the prompts. The hidden password
# read must not swallow the lines typed after it (it used to read through
# sys.stdin's buffer, where the following prompts, which read the terminal
# descriptor directly, never saw them: notes and later commands were lost).

def _tty_session(home, args=()):
    pytest.importorskip("pty")
    from test_qa_cp4_round1 import TtyIn
    return TtyIn(home, args)


def test_typed_ahead_add_flow_on_terminal_keeps_following_lines(ready_vault):
    s = _tty_session(ready_vault.home)
    try:
        pos = s.wait(r"Master key:")
        s.send(MASTER)
        pos = s.wait(r"saved in the vault", pos)
        os.write(s.master, b"a\rTypeAheadQ\rhttps://ta.example\rtauser\rTaPass-123\r"
                           b"note-ta-1\rnote-ta-2\r\r")
        pos = s.wait(r"Secret 'TypeAheadQ' saved", pos)
        pos = s.wait(r"1 saved in the vault", pos)
        os.write(s.master, b"s\rTypeAheadQ\r")
        pos = s.wait(r"note-ta-2", pos)
        pos = s.wait(r"\(e\)dit[^\n]*:", pos)
        s.send("e")
        pos = s.wait(r"\(b\)ack[^\n]*:", pos)
        s.send("b")
        pos = s.wait(r"\(e\)dit", pos)
        s.send("q")
        s.proc.wait(timeout=20)
    finally:
        s.close()
    text = plain(s.text)
    menu = text[text.index("note-ta-2"):]
    for word in ("category", "name", "url", "login", "password", "notes"):
        assert re.search(r"\(\w\) %s\b" % word, menu), (word, menu)


def test_typed_ahead_items_then_tab_completion_on_terminal(ready_vault):
    s = _tty_session(ready_vault.home)
    try:
        pos = s.wait(r"Master key:")
        s.send(MASTER)
        pos = s.wait(r"saved in the vault", pos)
        os.write(s.master, b"a\rportal@work\r\r\rpw-at\r\r"
                           b"a\rportal#prod\r\r\rpw-hash\r\r")
        pos = s.wait(r"2 saved in the vault", pos)
        s.send("s")
        pos = s.wait(r"search query", pos)
        os.write(s.master, b"portal@\t")
        pos = s.wait(r"portal@work", pos)
        os.write(s.master, b"\r")
        pos = s.wait(r"\(e\)dit", pos)
        s.send("b")
        pos = s.wait(r"saved in the vault", pos)
        s.send("q")
        s.proc.wait(timeout=20)
    finally:
        s.close()
    assert s.proc.returncode == 0, plain(s.text)
