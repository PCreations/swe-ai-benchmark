"""Acceptance tests for checkpoint 3: clipboard copy, password reveal,
password suggestions and tab-completion."""
import re
import time

import pytest

from conftest import add_input
from cp3_support import pty_available

PW_ALPHA = "pw-alpha-SECRET"  # 15 characters
PW_LONG = "Long-Pass-phrase-0123#x"  # 23 characters
SUGGEST = re.compile(r"suggest|generated password", re.I)
CLIPBOARD_TTL = 15
HIDE_DELAY = 5


def item_segment(output, name):
    """Output from the last table row showing `name` to the end."""
    lines = output.splitlines()
    row = re.compile(r"\b\d+\b.*" + re.escape(name))
    rows = [i for i, line in enumerate(lines) if row.search(line)]
    assert rows, f"no row for {name!r} in:\n{output}"
    return "\n".join(lines[max(rows):])


def first_item_view(output, name):
    """Output from the first table row showing `name` up to the next main menu."""
    lines = output.splitlines()
    row = re.compile(r"\b\d+\b.*" + re.escape(name))
    start = next(i for i, line in enumerate(lines) if row.search(line))
    text = "\n".join(lines[start:])
    end = text.find("saved in the vault")
    return text if end < 0 else text[:end]


@pytest.fixture
def secrets_vault(ready_vault):
    cmds = (
        add_input("alpha", "https://alpha.example.com", "alice", PW_ALPHA)
        + add_input("longpw", "https://long.example.com", "lou", PW_LONG)
        + add_input("urlonly", "https://only-url.example.net", "", "")
        + add_input("loginonly", "", "lonely-login", "")
        + add_input("bare", "", "", "")
    )
    r = ready_vault.session(cmds)
    assert "5 saved in the vault" in r.output, r
    return ready_vault


# ---------------------------------------------------------------- item view prompt


def test_item_view_advertises_all_copy_actions_and_show_password(secrets_vault):
    r = secrets_vault.session("s\nalpha\nb\n")
    seg = first_item_view(r.output, "alpha")
    for text in ("(l)ogin", "(p)assword", "(u)rl"):
        assert text in seg, (text, r)
    assert "show password" in seg.lower(), r
    low = seg.lower()
    for word in ("edit", "delete", "search", "back"):
        assert word in low, (word, r)


def test_item_view_only_offers_url_when_only_url_exists(secrets_vault):
    r = secrets_vault.session("s\nurlonly\nb\n")
    seg = first_item_view(r.output, "urlonly")
    assert "(u)rl" in seg, r
    assert "(l)ogin" not in seg, r
    assert "(p)assword" not in seg, r
    assert "show password" not in seg.lower(), r


def test_item_view_only_offers_login_when_only_login_exists(secrets_vault):
    r = secrets_vault.session("s\nloginonly\nb\n")
    seg = first_item_view(r.output, "loginonly")
    assert "(l)ogin" in seg, r
    assert "(u)rl" not in seg, r
    assert "(p)assword" not in seg, r
    assert "show password" not in seg.lower(), r


def test_item_view_omits_copy_section_when_nothing_to_copy(secrets_vault):
    r = secrets_vault.session("s\nbare\nb\n")
    seg = first_item_view(r.output, "bare")
    low = seg.lower()
    for text in ("(l)ogin", "(p)assword", "(u)rl"):
        assert text not in seg, (text, r)
    assert "copy" not in low, r
    assert "show password" not in low, r
    for word in ("edit", "delete", "search", "back"):
        assert word in low, (word, r)


# ---------------------------------------------------------------- copying


def test_copy_password_confirms_and_clears_after_default_ttl(secrets_vault):
    clip = secrets_vault.clipboard
    start = time.monotonic()
    r = secrets_vault.session("s\nalpha\np\nb\n", timeout=90)
    elapsed = time.monotonic() - start
    assert clip.writes()[:1] == [PW_ALPHA], (clip.writes(), r)
    assert any(
        "cop" in line.lower() and "password" in line.lower()
        for line in r.output.splitlines()
    ), r
    assert elapsed >= CLIPBOARD_TTL - 1, (elapsed, r)
    assert (clip.content() or "").strip() == "", (clip.content(), r)
    assert "Traceback" not in r.output, r
    assert r.returncode == 0, r


@pytest.mark.parametrize(
    "key, value, word",
    [("l", "alice", "login"), ("u", "https://alpha.example.com", "url")],
)
def test_copy_login_and_url_with_ctrl_c_clears_immediately(secrets_vault, key, value, word):
    clip = secrets_vault.clipboard
    p = secrets_vault.spawn(f"s\nalpha\n{key}\nb\n")
    try:
        assert p.wait_for(lambda: clip.content() == value, timeout=30), p.output
        copied_at = time.monotonic()
        time.sleep(1.5)
        p.interrupt()
        assert p.wait_for(lambda: (clip.content() or "").strip() == "", timeout=5), (
            clip.writes(), p.output)
        cleared_after = time.monotonic() - copied_at
    finally:
        out = p.finish()
    assert cleared_after < CLIPBOARD_TTL - 5, cleared_after
    assert any("cop" in l.lower() and word in l.lower() for l in out.splitlines()), out
    assert "Traceback" not in out, out
    # after the interruption the program keeps going (back to menu, then quit)
    assert "saved in the vault" in out[out.lower().rfind("cop"):], out
    assert p.proc.returncode == 0, out


def test_clipboard_changed_by_other_app_is_left_alone_after_ttl(secrets_vault):
    clip = secrets_vault.clipboard
    r = secrets_vault.session(
        "s\nalpha\np\nb\n", timeout=90, extra_env={"FAKE_CLIP_FOREIGN": "other app data"}
    )
    assert clip.writes() == [PW_ALPHA], (clip.writes(), r)
    assert "Traceback" not in r.output, r
    assert r.returncode == 0, r


def test_clipboard_changed_by_other_app_is_left_alone_on_ctrl_c(secrets_vault):
    clip = secrets_vault.clipboard
    p = secrets_vault.spawn("s\nalpha\np\nb\n", extra_env={"FAKE_CLIP_FOREIGN": "other"})
    try:
        assert p.wait_for(lambda: clip.writes() == [PW_ALPHA], timeout=30), p.output
        time.sleep(1.5)
        p.interrupt()
        assert p.wait_for(lambda: p.proc.poll() is not None, timeout=10), p.output
    finally:
        out = p.finish()
    assert clip.writes() == [PW_ALPHA], (clip.writes(), out)
    assert "Traceback" not in out, out


@pytest.mark.parametrize(
    "name, key",
    [("urlonly", "l"), ("urlonly", "p"), ("loginonly", "u"), ("bare", "l"),
     ("bare", "p"), ("bare", "u")],
)
def test_copy_of_empty_field_says_nothing_to_copy_and_stays(secrets_vault, name, key):
    clip = secrets_vault.clipboard
    r = secrets_vault.session(f"s\n{name}\n{key}\ne\nb\nb\n")
    assert clip.writes() == [], (clip.writes(), r)
    seg = item_segment(r.output, name)
    assert "nothing to copy" in seg.lower(), r
    # still in item view: the following 'e' opens the edit menu
    after = seg[seg.lower().find("nothing to copy"):]
    assert re.search(r"[\[\(]\s*o\s*[\]\)]\s*notes", after, re.I), r
    assert "Traceback" not in r.output, r


def test_copy_without_clipboard_mechanism_prints_error(secrets_vault):
    r = secrets_vault.session("s\nalpha\np\nb\n", no_clipboard=True, timeout=90)
    assert "Traceback" not in r.output, r
    seg = item_segment(r.output, "alpha")
    assert re.search(r"clipboard", seg, re.I), r
    assert re.search(r"error|unavailable|not available|no clipboard|cannot|could not|failed",
                     seg, re.I), r
    assert "Goodbye" in r.output, r
    assert r.returncode == 0, r


# ---------------------------------------------------------------- show password


def _masks(text):
    return [len(m) for m in re.findall(r"\*{3,}", text)]


@pytest.mark.parametrize("name, password", [("alpha", PW_ALPHA), ("longpw", PW_LONG)])
def test_show_password_reveals_then_masks(secrets_vault, name, password):
    start = time.monotonic()
    r = secrets_vault.session(f"s\n{name}\no\nb\n", timeout=60)
    elapsed = time.monotonic() - start
    seg = item_segment(r.output, name)
    idx = seg.find(password)
    assert idx >= 0, r
    after = seg[idx + len(password):]
    masks = _masks(after)
    assert masks, r
    assert len(password) not in masks, (masks, r)
    assert elapsed >= HIDE_DELAY - 0.5, elapsed
    # back in item view afterwards
    assert "show password" in after.lower(), r
    assert secrets_vault.clipboard.writes() == [], r


def test_show_password_ctrl_c_hides_immediately(secrets_vault):
    p = secrets_vault.spawn("s\nalpha\no\nb\n")
    try:
        assert p.wait_for(lambda: PW_ALPHA in p.output, timeout=30), p.output
        shown_at = time.monotonic()
        time.sleep(1)
        p.interrupt()
        assert p.wait_for(
            lambda: _masks(p.output[p.output.find(PW_ALPHA):]), timeout=10), p.output
        hidden_after = time.monotonic() - shown_at
    finally:
        out = p.finish()
    assert hidden_after < HIDE_DELAY - 1, hidden_after
    after = out[out.find(PW_ALPHA) + len(PW_ALPHA):]
    assert len(PW_ALPHA) not in _masks(after), out
    assert "Traceback" not in out, out
    assert p.proc.returncode == 0, out


def test_show_password_not_offered_without_password(secrets_vault):
    r = secrets_vault.session("s\nurlonly\no\nb\n")
    assert "Traceback" not in r.output, r
    assert "*****" not in item_segment(r.output, "urlonly"), r


# ---------------------------------------------------------------- suggestions


def _suggestion_lines(text):
    return [line for line in text.splitlines() if SUGGEST.search(line)]


def test_add_shows_suggestion_before_password_prompt(ready_vault):
    r = ready_vault.session(add_input("site", "https://s.example", "me", "my-own-Pass-77"))
    low = r.output.lower()
    login_at = low.find("login:")
    assert login_at >= 0, r
    seg = r.output[login_at:]
    m = SUGGEST.search(seg)
    assert m, r
    rest = seg[m.end():]
    # the real password prompt still follows the suggestion line
    nl = rest.find("\n")
    assert nl >= 0 and "password" in rest[nl:].lower(), r
    assert "1 saved in the vault" in r.output, r


def test_typed_password_is_stored_not_the_suggestion(ready_vault):
    ready_vault.session(add_input("site", "https://s.example", "me", "my-own-Pass-77"))
    r = ready_vault.session("s\nsite\no\nb\n")
    assert "my-own-Pass-77" in r.output, r


def test_consecutive_suggestions_differ(ready_vault):
    r = ready_vault.session(
        add_input("one", "", "a", "pw-one-1111") + add_input("two", "", "b", "pw-two-2222")
    )
    lines = _suggestion_lines(r.output)
    assert len(lines) >= 2, r
    assert lines[0] != lines[1], r


def test_edit_password_shows_fresh_suggestion(ready_vault):
    ready_vault.session(add_input("site", "https://s.example", "me", "first-Pass-001"))
    r = ready_vault.session("s\nsite\ne\np\nsecond-Pass-002\nb\n")
    seg = item_segment(r.output, "site")
    edit_at = seg.lower().find("[p] password")
    lines = _suggestion_lines(seg[edit_at:])
    assert lines, r
    assert "password updated" in r.output.lower(), r
    r2 = ready_vault.session("s\nsite\no\nb\n")
    assert "second-Pass-002" in r2.output, r2


def test_add_then_edit_suggestions_differ(ready_vault):
    r = ready_vault.session(
        add_input("site", "", "me", "first-Pass-001") + "s\nsite\ne\np\nother-Pass-9\nb\n"
    )
    lines = _suggestion_lines(r.output)
    assert len(lines) >= 2, r
    assert lines[0] != lines[1], r


# ---------------------------------------------------------------- tab completion

needs_pty = pytest.mark.skipif(not pty_available(), reason="no pseudo-terminal available")

NAME_A = "team @work #ops? main"
NAME_B = "zz team @work #ops? m"


@pytest.fixture
def completion_vault(ready_vault):
    r = ready_vault.session(
        add_input(NAME_A, "https://a.example", "alice.smith@corp.example", "pw-A-123456")
        + add_input(NAME_B, "https://b.example", "ops team #1@corp?", "pw-B-123456")
    )
    assert "2 saved in the vault" in r.output, r
    return ready_vault


def _open_menu(vault):
    s = vault.pty_session()
    assert s.expect(r"master key"), s.text
    s.send("correct-horse-1\r")
    assert s.expect(r"saved in the vault"), s.text
    s.settle(0.5)
    return s


@needs_pty
@pytest.mark.parametrize("partial", ["team @w", "team @work #ops? m"])
def test_search_prompt_completes_secret_name(completion_vault, partial):
    s = _open_menu(completion_vault)
    try:
        s.send("s\r")
        assert s.expect(r"search query"), s.text
        s.settle(0.5)
        s.send(partial + "\t")
        s.settle(1.0)
        s.send("\r")
        # completion yields the full, unique name: straight to the item view,
        # whereas the bare partial would match both secrets.
        assert s.expect(r"show password"), s.text
        assert "choose a result" not in s.text.lower(), s.text
        assert NAME_A in s.text, s.text
    finally:
        s.close()


@needs_pty
@pytest.mark.parametrize(
    "partial, full",
    [("alice.s", "alice.smith@corp.example"), ("ops team #", "ops team #1@corp?")],
)
def test_login_prompt_completes_existing_login(completion_vault, partial, full):
    s = _open_menu(completion_vault)
    try:
        s.send("a\r")
        assert s.expect(r"name:"), s.text
        s.send("fresh-entry\r")
        assert s.expect(r"url:"), s.text
        s.send("\r")
        assert s.expect(r"login:"), s.text
        s.settle(0.5)
        s.send(partial + "\t")
        s.settle(1.0)
        s.send("\r")
        assert s.expect(r"password:"), s.text
        s.settle(0.5)
        s.send("pw-fresh-9876\r")
        assert s.expect(r"notes"), s.text
        s.send("\r")
        assert s.expect(r"3 saved in the vault"), s.text
    finally:
        s.close()
    r = completion_vault.session("all\nb\n")
    assert any("fresh-entry" in line and full in line for line in r.output.splitlines()), r
