"""Acceptance tests for item-view copy actions and password reveal (checkpoint 3).

Contract chosen for unspecified details (see also interact.py):
  * Item-view actions: l / p / u copy login / password / URL, o shows the
    password, e edit, d delete, s new search, b back.
  * Copy confirmation contains the word "copied" and the field name.
  * "Nothing to copy" message contains the text "nothing to copy".
  * After a copy (countdown done or interrupted) and after a reveal, the
    program returns to the item view and keeps reading commands.
"""
import re
import time

import pytest

from conftest import out_of, saved_count
from interact import FakeClipboard, Live, base_env, no_clipboard_env

FULL = dict(name="fullsite", url="https://full.example", login="full.user@corp",
            pw="Full-Pw-Value-90210")


def add(vault, name, url, login, pw):
    res = vault.session(vault.add_input(name, url, login, pw) + "q\n")
    assert res.returncode == 0, out_of(res)


@pytest.fixture
def clip(tmp_path):
    return FakeClipboard(tmp_path / "clip")


def live(vault, clip, stdin):
    env = clip.env(base_env(vault.home)) if clip is not None else base_env(vault.home)
    return Live(env, vault.home, stdin)


def item_view_text(vault, name, extra=""):
    return out_of(vault.session(f"s\n{name}\n{extra}b\nq\n"))


# ------------------------------------------------------------- advertised actions

def test_item_view_advertises_all_copy_actions_and_show(vault):
    add(vault, **FULL)
    out = item_view_text(vault, FULL["name"])
    assert "(l)ogin" in out
    assert "(p)assword" in out
    assert "(u)rl" in out
    assert "show password" in out.lower()


def test_item_view_login_only(vault):
    add(vault, "loginonly", "", "solo.login", "")
    out = item_view_text(vault, "loginonly")
    assert "(l)ogin" in out
    assert "(p)assword" not in out
    assert "(u)rl" not in out
    assert "show password" not in out.lower()


def test_item_view_password_and_url_without_login(vault):
    add(vault, "nologin", "https://nl.example", "", "NoLoginPw1")
    out = item_view_text(vault, "nologin")
    assert "(l)ogin" not in out
    assert "(p)assword" in out
    assert "(u)rl" in out
    assert "show password" in out.lower()


def test_item_view_without_copyable_values_has_no_copy_section(vault):
    add(vault, "bare", "", "", "")
    res = vault.session("s\nbare\nb\nq\n")
    out = out_of(res)
    assert "bare" in out
    assert "(l)ogin" not in out
    assert "(p)assword" not in out
    assert "(u)rl" not in out
    assert "copy" not in out.lower()
    assert "show password" not in out.lower()
    # still a working item view: edit/delete/search/back
    assert "edit" in out.lower() and "delete" in out.lower()
    assert res.returncode == 0


# ------------------------------------------------------------- nothing to copy

def test_copy_empty_values_reports_nothing_to_copy_and_stays(vault, clip):
    add(vault, "bare", "", "", "")
    p = live(vault, clip, "s\nbare\nl\np\nu\nb\nq\n")
    rc = p.wait(30)
    out = p.output
    assert rc == 0, out
    assert out.lower().count("nothing to copy") >= 3, out
    # stayed in the item view: menu shown only at start and after 'b'
    assert len(saved_count(out)) == 2, out
    assert clip.get() == "initial-clipboard-content"
    assert "Traceback" not in out


def test_copy_login_not_offered_reports_nothing(vault, clip):
    add(vault, "nologin", "https://nl.example", "", "NoLoginPw1")
    p = live(vault, clip, "s\nnologin\nl\nb\nq\n")
    rc = p.wait(30)
    out = p.output
    assert rc == 0, out
    assert "nothing to copy" in out.lower(), out
    assert len(saved_count(out)) == 2, out
    assert clip.get() == "initial-clipboard-content"


# ------------------------------------------------------------- copying

def test_copy_password_confirms_then_clears_after_ttl(vault, clip):
    add(vault, **FULL)
    p = live(vault, clip, f"s\n{FULL['name']}\np\nb\nq\n")
    try:
        m = p.expect(r"(?i)copied", timeout=20)
        line = p.output[p.output.rfind("\n", 0, m.start()) + 1:]
        line = line.split("\n", 1)[0]
        assert "password" in line.lower(), line
        # clipboard holds the password during the countdown
        deadline = time.monotonic() + 5
        while clip.get().rstrip("\n") != FULL["pw"] and time.monotonic() < deadline:
            time.sleep(0.05)
        assert clip.get().rstrip("\n") == FULL["pw"]
        t0 = time.monotonic()
        time.sleep(3)
        # countdown is 15 s: still there and still waiting
        assert clip.get().rstrip("\n") == FULL["pw"]
        assert p.proc.poll() is None
        rc = p.wait(45)
        elapsed = time.monotonic() - t0
    finally:
        p.kill()
    assert rc == 0, p.output
    assert clip.get().strip() == "", repr(clip.get())
    assert elapsed >= 9, elapsed
    assert len(saved_count(p.output)) == 2, p.output


def test_copy_does_not_clear_clipboard_changed_by_other_app(vault, clip):
    add(vault, **FULL)
    p = live(vault, clip, f"s\n{FULL['name']}\nu\nb\nq\n")
    try:
        p.expect(r"(?i)copied", timeout=20)
        deadline = time.monotonic() + 5
        while clip.get().rstrip("\n") != FULL["url"] and time.monotonic() < deadline:
            time.sleep(0.05)
        assert clip.get().rstrip("\n") == FULL["url"]
        clip.set("changed by another application")
        rc = p.wait(45)
    finally:
        p.kill()
    assert rc == 0, p.output
    assert clip.get() == "changed by another application"


def test_ctrl_c_during_countdown_clears_immediately(vault, clip):
    add(vault, **FULL)
    p = live(vault, clip, f"s\n{FULL['name']}\nl\nb\nq\n")
    try:
        p.expect(r"(?i)copied", timeout=20)
        deadline = time.monotonic() + 5
        while clip.get().rstrip("\n") != FULL["login"] and time.monotonic() < deadline:
            time.sleep(0.05)
        assert clip.get().rstrip("\n") == FULL["login"]
        time.sleep(0.5)
        p.interrupt()
        t0 = time.monotonic()
        while clip.get().strip() != "" and time.monotonic() - t0 < 8:
            time.sleep(0.05)
        cleared_after = time.monotonic() - t0
        rc = p.wait(20)
        total = time.monotonic() - t0
    finally:
        p.kill()
    assert clip.get().strip() == "", repr(clip.get())
    assert cleared_after < 6, cleared_after
    assert total < 10, total
    assert rc == 0, p.output
    assert "Traceback" not in p.output
    # returned to the item view, then 'b' went back to the menu
    assert len(saved_count(p.output)) == 2, p.output


def test_ctrl_c_during_countdown_leaves_changed_clipboard(vault, clip):
    add(vault, **FULL)
    p = live(vault, clip, f"s\n{FULL['name']}\np\nb\nq\n")
    try:
        p.expect(r"(?i)copied", timeout=20)
        deadline = time.monotonic() + 5
        while clip.get().rstrip("\n") != FULL["pw"] and time.monotonic() < deadline:
            time.sleep(0.05)
        clip.set("someone else's text")
        time.sleep(0.5)
        p.interrupt()
        t0 = time.monotonic()
        rc = p.wait(20)
        total = time.monotonic() - t0
    finally:
        p.kill()
    assert rc == 0, p.output
    assert total < 10, total
    assert clip.get() == "someone else's text"


def test_no_clipboard_mechanism_prints_error(vault, tmp_path):
    add(vault, **FULL)
    env = no_clipboard_env(vault.home, tmp_path / "emptybin")
    p = Live(env, vault.home, f"s\n{FULL['name']}\np\nb\nq\n")
    try:
        rc = p.wait(40)
    finally:
        p.kill()
    out = p.output
    assert rc == 0, out
    assert "Traceback" not in out, out
    assert re.search(r"(?i)error|unavailable|not available|no clipboard", out), out
    assert len(saved_count(out)) == 2, out


# ------------------------------------------------------------- show password

def stars_after(out, pw):
    pos = out.rfind(pw)
    assert pos >= 0
    return [len(s) for s in re.findall(r"\*+", out[pos + len(pw):])]


@pytest.mark.parametrize("pw", ["Ab3!x", "Twenty-Three-Chars-Pw!!"])
def test_show_password_reveals_then_masks(vault, pw):
    add(vault, "showme", "https://show.example", "shower", pw)
    p = Live(base_env(vault.home), vault.home, "s\nshowme\no\nb\nq\n")
    try:
        m = p.expect(re.escape(pw), timeout=20)
        t0 = time.monotonic()
        time.sleep(2)
        # still revealed: no mask yet and no further prompt yet
        assert not re.search(r"\*{3,}", p.output[m.end():]), p.output
        p.expect(r"\*{3,}", timeout=15, start=m.end())
        masked_after = time.monotonic() - t0
        rc = p.wait(20)
    finally:
        p.kill()
    out = p.output
    assert rc == 0, out
    assert masked_after >= 3.5, masked_after
    runs = stars_after(out, pw)
    assert runs, out
    assert len(pw) not in runs, (len(pw), runs)
    assert len(saved_count(out)) == 2, out


def test_ctrl_c_hides_password_immediately(vault):
    pw = "Interrupt-Me-Pw-4242"
    add(vault, "showme", "https://show.example", "shower", pw)
    p = Live(base_env(vault.home), vault.home, "s\nshowme\no\nb\nq\n")
    try:
        m = p.expect(re.escape(pw), timeout=20)
        time.sleep(0.3)
        p.interrupt()
        t0 = time.monotonic()
        p.expect(r"\*{3,}", timeout=10, start=m.end())
        hidden_after = time.monotonic() - t0
        rc = p.wait(20)
    finally:
        p.kill()
    assert hidden_after < 3, hidden_after
    assert rc == 0, p.output
    assert "Traceback" not in p.output
    assert len(saved_count(p.output)) == 2, p.output
