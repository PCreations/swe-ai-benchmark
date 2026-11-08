"""Acceptance tests: clipboard copy, password reveal, suggestions, tab-completion (checkpoint 3)."""
import re
import time

import pytest

from conftest import MASTER, strip_ansi
from kbd_helpers import (
    Clipboard, Live, Pty, clip_env, no_clip_env, run_with_env, unlock_pty,
)

CLEAR_RE = re.compile(r"\x1b\[2J|\x1bc")
SUGGEST_RE = re.compile(r"suggest|generated password", re.IGNORECASE)
NOTHING_RE = re.compile(r"nothing to copy", re.IGNORECASE)
CLIP_ERR_RE = re.compile(
    r"error|unavailable|not available|no clipboard|cannot|can't|could not|unable|failed",
    re.IGNORECASE,
)


# ---------------------------------------------------------------- fixtures / helpers


@pytest.fixture
def clip(tmp_path):
    return Clipboard(tmp_path)


@pytest.fixture
def kb_vault(ready_vault):
    v = ready_vault
    v.add("GitHub", "https://github.com", "alice", "gh-Secret-Pass-77", ["gh note"])
    v.add("NoLoginUrl", "", "", "only-pw-123")
    v.add("NoPassword", "https://nopw.example", "nopw-user", "")
    v.add("Bare", "", "", "")
    return v


def item_screen(v, query):
    """Text of the last cleared screen while sitting in the item view of `query`."""
    r = v.session(["s", query])
    screens = CLEAR_RE.split(r.raw)
    return strip_ansi(screens[-1])


def live(v, clip):
    return Live(v.home, clip_env(v.home, clip))


def copy_and_interrupt(v, clip, query, key):
    """Copy a field, check it landed on the clipboard, Ctrl-C, return (session, value)."""
    s = live(v, clip)
    try:
        s.send(MASTER, "s", query, key)
        m = s.expect(r"copied")
        value = clip.read()
        time.sleep(0.5)
        t0 = time.monotonic()
        s.sigint()
        return s, value, m, t0
    except BaseException:
        s.kill()
        raise


def wait_clip(clip, expected, timeout=8):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if clip.read() == expected:
            return True
        time.sleep(0.05)
    return clip.read() == expected


# ---------------------------------------------------------------- item view menu


def test_item_view_advertises_all_copy_actions(kb_vault):
    text = item_screen(kb_vault, "GitHub")
    assert "(l)ogin" in text, text
    assert "(p)assword" in text, text
    assert "(u)rl" in text, text
    assert "show password" in text.lower(), text
    low = text.lower()
    for word in ("edit", "delete", "search", "back"):
        assert word in low, text


def test_item_view_omits_missing_login_and_url(kb_vault):
    text = item_screen(kb_vault, "NoLoginUrl")
    assert "(p)assword" in text, text
    assert "(l)ogin" not in text, text
    assert "(u)rl" not in text, text
    assert "show password" in text.lower(), text


def test_item_view_without_password_has_no_password_actions(kb_vault):
    text = item_screen(kb_vault, "NoPassword")
    assert "(l)ogin" in text and "(u)rl" in text, text
    assert "(p)assword" not in text, text
    assert "show password" not in text.lower(), text


def test_item_view_without_any_value_omits_copy_section(kb_vault):
    text = item_screen(kb_vault, "Bare")
    assert "(l)ogin" not in text and "(p)assword" not in text and "(u)rl" not in text
    assert "copy" not in text.lower(), text
    assert "show password" not in text.lower(), text
    low = text.lower()
    for word in ("edit", "delete", "search", "back"):
        assert word in low, text


# ---------------------------------------------------------------- nothing to copy


@pytest.mark.parametrize("query,key", [
    ("NoLoginUrl", "l"), ("NoLoginUrl", "u"), ("NoPassword", "p"),
    ("Bare", "l"), ("Bare", "p"), ("Bare", "u"),
])
def test_copy_empty_field_says_nothing_to_copy(kb_vault, clip, query, key):
    clip.write("untouched")
    r = run_with_env(kb_vault, [MASTER, "s", query, key, "b", "q"],
                     clip_env(kb_vault.home, clip), timeout=40)
    assert NOTHING_RE.search(r.out), r.out
    assert "Traceback" not in r.all
    assert r.returncode == 0
    # still in item view: 'b' goes back to the main menu
    after = r.out[NOTHING_RE.search(r.out).end():]
    assert "saved in the vault" in after, r.out
    assert clip.read() == "untouched"


# ---------------------------------------------------------------- clipboard copy


@pytest.mark.parametrize("key,field,expected", [
    ("l", "login", "alice"),
    ("p", "password", "gh-Secret-Pass-77"),
    ("u", "url", "https://github.com"),
])
def test_copy_field_then_ctrl_c_clears(kb_vault, clip, key, field, expected):
    s, value, m, t0 = copy_and_interrupt(kb_vault, clip, "GitHub", key)
    try:
        assert value == expected
        line = s.text[s.text.rfind("\n", 0, m.start()) + 1:]
        line = line.split("\n", 1)[0]
        assert field in line.lower(), line
        assert wait_clip(clip, ""), f"clipboard not cleared: {clip.read()!r}"
        assert time.monotonic() - t0 < 10
        mark = len(s.text)
        rc = s.finish("b", "q")
        assert rc == 0, s.text
        assert "saved in the vault" in s.text[mark:], s.text
        assert "Traceback" not in s.text
    finally:
        s.kill()


def test_copy_changed_before_interrupt_is_kept(kb_vault, clip):
    s = live(kb_vault, clip)
    try:
        s.send(MASTER, "s", "GitHub", "l")
        s.expect(r"copied")
        assert clip.read() == "alice"
        clip.write("other-app-data")
        time.sleep(0.5)
        s.sigint()
        rc = s.finish("b", "q")
        assert rc == 0, s.text
        assert clip.read() == "other-app-data"
    finally:
        s.kill()


def test_copy_countdown_expires_and_clears(kb_vault, clip):
    s = live(kb_vault, clip)
    try:
        s.send(MASTER, "s", "GitHub", "p")
        s.expect(r"copied")
        assert clip.read() == "gh-Secret-Pass-77"
        time.sleep(1)
        # countdown is 15 s by default: not cleared yet
        assert clip.read() == "gh-Secret-Pass-77"
        rc = s.finish("b", "q", timeout=40)
        assert rc == 0, s.text
        assert clip.read() == ""
        assert "Traceback" not in s.text
    finally:
        s.kill()


def test_copy_countdown_expires_keeps_changed_clipboard(kb_vault, clip):
    s = live(kb_vault, clip)
    try:
        s.send(MASTER, "s", "GitHub", "u")
        s.expect(r"copied")
        assert clip.read() == "https://github.com"
        clip.write("changed-by-user")
        rc = s.finish("b", "q", timeout=40)
        assert rc == 0, s.text
        assert clip.read() == "changed-by-user"
    finally:
        s.kill()


def test_copy_without_clipboard_prints_error(kb_vault, tmp_path):
    empty = tmp_path / "emptybin"
    empty.mkdir()
    r = run_with_env(kb_vault, [MASTER, "s", "GitHub", "p", "b", "q"],
                     no_clip_env(kb_vault.home, empty), timeout=40)
    assert r.returncode == 0, r.all
    assert "Traceback" not in r.all
    idx = r.out.find("(p)assword")
    assert idx >= 0, r.out
    tail = r.all[idx:]
    assert "clipboard" in tail.lower(), r.all
    assert CLIP_ERR_RE.search(tail), r.all
    assert r.out.count("saved in the vault") >= 2  # 'b' went back to the menu


# ---------------------------------------------------------------- show password


def masks_after(text, pw):
    i = text.find(pw)
    assert i >= 0, f"cleartext password not shown:\n{text}"
    m = re.search(r"\*{3,}", text[i + len(pw):])
    assert m, f"password never masked:\n{text}"
    return m.group(0)


def test_show_password_then_mask(kb_vault):
    r = kb_vault.session(["s", "GitHub", "o", "b", "q"])
    assert r.returncode == 0
    mask = masks_after(r.out, "gh-Secret-Pass-77")
    assert len(mask) != len("gh-Secret-Pass-77")
    assert "Traceback" not in r.all
    # back in the item view, then 'b' reaches the main menu
    after = r.out[r.out.find(mask):]
    assert "saved in the vault" in after


def test_show_password_mask_hides_length(ready_vault):
    v = ready_vault
    v.add("Short", "", "s", "abc12")
    v.add("Long", "", "l", "a-much-longer-password-42")
    r = v.session(["s", "Short", "o", "s", "Long", "o", "b", "q"])
    assert r.returncode == 0
    assert len(masks_after(r.out, "abc12")) != 5
    assert len(masks_after(r.out, "a-much-longer-password-42")) != len("a-much-longer-password-42")


def test_show_password_ctrl_c_hides_immediately(kb_vault, clip):
    s = live(kb_vault, clip)
    try:
        s.send(MASTER, "s", "GitHub", "o")
        m = s.expect(r"gh-Secret-Pass-77")
        time.sleep(0.5)
        t0 = time.monotonic()
        s.sigint()
        s.expect(r"\*{3,}", start=m.end(), timeout=10)
        assert time.monotonic() - t0 < 3.5
        mark = len(s.text)
        rc = s.finish("b", "q")
        assert rc == 0, s.text
        assert "saved in the vault" in s.text[mark:], s.text
        assert "Traceback" not in s.text
    finally:
        s.kill()


# ---------------------------------------------------------------- password suggestions


def test_add_shows_suggestion_before_password_prompt(ready_vault):
    r = ready_vault.session(["a", "Site", "https://s.example", "sam", "own-typed-pw", "", "q"])
    out = r.out
    login_at = out.find("Login")
    assert login_at >= 0, out
    m = SUGGEST_RE.search(out, login_at)
    assert m, out
    eol = out.find("\n", m.end())
    notes_at = out.find("Notes", eol)
    assert eol >= 0 and notes_at > eol, out
    assert "password" in out[eol:notes_at].lower(), out  # real prompt still shown
    assert "1 saved in the vault" in out


def test_typed_password_is_stored_not_suggestion(ready_vault):
    ready_vault.session(["a", "Site", "https://s.example", "sam", "own-typed-pw", "", "q"])
    r = ready_vault.session(["s", "Site", "o", "b", "q"])
    assert "own-typed-pw" in r.out


def test_consecutive_suggestions_differ(ready_vault):
    r = ready_vault.session([
        "a", "One", "", "u1", "pw1", "",
        "a", "Two", "", "u2", "pw2", "",
        "q",
    ])
    lines = [l for l in r.out.splitlines() if SUGGEST_RE.search(l)]
    assert len(lines) >= 2, r.out
    assert lines[0] != lines[1]
    assert "2 saved in the vault" in r.out


def test_edit_password_shows_suggestion(ready_vault):
    from test_categories_edit import edit_keys
    ready_vault.add("Site", "https://s.example", "sam", "old-pw-1")
    k = edit_keys(ready_vault, "Site")
    r = ready_vault.session(["s", "Site", "e", k["password"], "brand-new-pw", "b", "q"])
    out = r.out
    m = SUGGEST_RE.search(out)
    assert m, out
    rest = out[out.find("\n", m.end()):]
    assert "password" in rest.lower()
    r = ready_vault.session(["s", "Site", "o", "b", "q"])
    assert "brand-new-pw" in r.out
    assert "old-pw-1" not in r.out


def test_suggestions_differ_between_add_and_edit(ready_vault):
    from test_categories_edit import edit_keys
    ready_vault.add("Site", "https://s.example", "sam", "old-pw-1")
    k = edit_keys(ready_vault, "Site")
    r = ready_vault.session([
        "a", "Other", "", "o1", "pw-o", "",
        "s", "Site", "e", k["password"], "new-pw", "b", "q",
    ])
    lines = [l for l in r.out.splitlines() if SUGGEST_RE.search(l)]
    assert len(lines) >= 2, r.out
    assert len(set(lines)) == len(lines)


# ---------------------------------------------------------------- tab completion


@pytest.fixture
def tab_vault(ready_vault):
    v = ready_vault
    v.add("Team Wiki @home #1?", "https://wiki.example", "alice.smith@example.com", "pw1")
    v.add("Bank", "https://bank.example", "bob#77", "pw2")
    v.add("Shop #42 ?promo", "https://shop.example", "carol", "pw3")
    return v


def pty_search_complete(v, partial, full, url):
    p = Pty(v.home)
    try:
        unlock_pty(p)
        p.type("s\r")
        p.expect(r"search")
        p.type(partial)
        p.expect(re.escape(partial))
        p.type("\t")
        p.expect(re.escape(full), timeout=10)
        p.type("\r")
        p.expect(re.escape(url), timeout=10)
    finally:
        p.close()


def test_tab_completes_search_simple(tab_vault):
    pty_search_complete(tab_vault, "Ban", "Bank", "https://bank.example")


def test_tab_completes_search_name_with_spaces(tab_vault):
    pty_search_complete(tab_vault, "Team W", "Team Wiki @home #1?", "https://wiki.example")


def test_tab_completes_search_partial_with_special_chars(tab_vault):
    pty_search_complete(tab_vault, "Team Wiki @h", "Team Wiki @home #1?",
                        "https://wiki.example")


def test_tab_completes_search_partial_with_hash(tab_vault):
    pty_search_complete(tab_vault, "Shop #4", "Shop #42 ?promo", "https://shop.example")


def test_tab_completes_login_on_add(tab_vault):
    p = Pty(tab_vault.home)
    try:
        unlock_pty(p)
        p.type("a\r")
        p.expect(r"Name")
        p.type("NewOne\r")
        p.expect(r"URL")
        p.type("https://new.example\r")
        p.expect(r"Login")
        p.type("alice.s")
        p.expect(re.escape("alice.s"))
        p.type("\t")
        p.expect(re.escape("alice.smith@example.com"), timeout=10)
        p.type("\r")
        p.expect(r"Password")
        p.type("new-pw\r")
        p.expect(r"Notes")
        p.type("\r")
        p.expect(r"4 saved in the vault")
        p.type("q\r")
        p.proc.wait(timeout=20)
    finally:
        p.close()
    r = tab_vault.session(["s", "NewOne", "b", "q"])
    rows = [l for l in r.out.splitlines() if "NewOne" in l]
    assert rows and "alice.smith@example.com" in rows[0], r.out


def test_tab_completes_login_with_hash(tab_vault):
    p = Pty(tab_vault.home)
    try:
        unlock_pty(p)
        p.type("a\r")
        p.expect(r"Name")
        p.type("Another\r")
        p.expect(r"URL")
        p.type("\r")
        p.expect(r"Login")
        p.type("bob")
        p.expect(r"bob")
        p.type("\t")
        p.expect(re.escape("bob#77"), timeout=10)
    finally:
        p.close()
