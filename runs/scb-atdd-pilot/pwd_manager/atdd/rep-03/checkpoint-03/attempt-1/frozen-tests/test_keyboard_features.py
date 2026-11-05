"""Acceptance tests: clipboard copy, password reveal, password suggestions and
tab-completion (search prompt and login prompt).

The system clipboard is replaced by fake command-line tools (pbcopy/pbpaste,
xclip, xsel, wl-copy/wl-paste) placed first on PATH; they store the clipboard
content in a plain file so the tests can observe and modify it, as another
application would.
"""
import os
import pty
import re
import select
import signal
import subprocess
import sys
import threading
import time

import pytest

from conftest import MASTER, PROGRAM, lines

TTL = 15          # default clipboard time-to-live (seconds)
HIDE = 5          # default password hide delay (seconds)
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b[()][A-Za-z0-9]|\x1b[=>]")
SUGGEST_RE = re.compile(r"suggest|generated password", re.IGNORECASE)

FAKE_CLIP = """#!/bin/sh
CLIP="{clip}"
name=$(basename "$0")
mode=in
case "$name" in
  pbpaste|wl-paste) mode=out ;;
esac
for a in "$@"; do
  case "$a" in
    -o|-out|--output) mode=out ;;
    -i|-in|--input) mode=in ;;
    -c|--clear|--delete) mode=clear ;;
  esac
done
if [ "$mode" = out ]; then
  [ -f "$CLIP" ] && cat "$CLIP"
  exit 0
fi
if [ "$mode" = clear ]; then
  : > "$CLIP"
  exit 0
fi
if [ "$name" = wl-copy ]; then
  args=""
  for a in "$@"; do
    case "$a" in -*) ;; *) args="$a" ;; esac
  done
  if [ -n "$args" ]; then printf '%s' "$args" > "$CLIP"; exit 0; fi
fi
cat > "$CLIP"
exit 0
"""

WHICH = """#!/bin/sh
for a in "$@"; do command -v "$a" >/dev/null 2>&1 || exit 1; done
exit 0
"""


# ---------------------------------------------------------------- environment

def _script(path, text):
    path.write_text(text)
    path.chmod(0o755)


def make_env(tmp_path, home, clipboard=True):
    """Environment with a fake clipboard (or no clipboard tool at all)."""
    bindir = tmp_path / ("fakebin" if clipboard else "noclipbin")
    bindir.mkdir(exist_ok=True)
    clip = tmp_path / "clipboard.txt"
    _script(bindir / "which", WHICH)
    if clipboard:
        body = FAKE_CLIP.format(clip=str(clip))
        for tool in ("pbcopy", "pbpaste", "xclip", "xsel", "wl-copy", "wl-paste"):
            _script(bindir / tool, body)
    env = {k: v for k, v in os.environ.items()
           if k not in ("DISPLAY", "WAYLAND_DISPLAY")}
    env.update({
        "HOME": str(home), "USERPROFILE": str(home), "TERM": "dumb",
        "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1",
        "PATH": f"{bindir}:/bin",
    })
    if clipboard:
        env["DISPLAY"] = ":99"
        env["WAYLAND_DISPLAY"] = "wayland-99"
        env["PATH"] = f"{bindir}:/usr/bin:/bin"
    return env, clip


def read_clip(clip):
    try:
        return clip.read_text()
    except FileNotFoundError:
        return None


def run_env(home, env, stdin_text, timeout=60):
    proc = subprocess.run(
        [sys.executable, str(PROGRAM)], input=stdin_text.encode("utf-8"),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=str(home),
        env=env, timeout=timeout, start_new_session=True)
    return proc.returncode, proc.stdout.decode("utf-8", errors="replace")


class Live:
    """A running program with piped stdin and a timestamped output reader."""

    def __init__(self, home, env, stdin_text=""):
        self.p = subprocess.Popen(
            [sys.executable, str(PROGRAM)], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=str(home),
            env=env, start_new_session=True)
        self.buf = ""
        self.lock = threading.Lock()
        self.t = threading.Thread(target=self._read, daemon=True)
        self.t.start()
        if stdin_text:
            self.send(stdin_text)

    def _read(self):
        fd = self.p.stdout.fileno()
        while True:
            chunk = os.read(fd, 4096)
            if not chunk:
                return
            with self.lock:
                self.buf += chunk.decode("utf-8", errors="replace")

    @property
    def out(self):
        with self.lock:
            return self.buf

    def send(self, text):
        self.p.stdin.write(text.encode("utf-8"))
        self.p.stdin.flush()

    def wait_for(self, predicate, timeout):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if predicate():
                return time.monotonic()
            time.sleep(0.05)
        return None

    def wait_text(self, pattern, timeout, start=0):
        rx = re.compile(pattern)
        return self.wait_for(lambda: rx.search(self.out, start) is not None, timeout)

    def sigint(self):
        os.kill(self.p.pid, signal.SIGINT)

    def finish(self, text="", timeout=30):
        try:
            if text:
                self.send(text)
            self.p.stdin.close()
        except (BrokenPipeError, OSError):
            pass
        try:
            rc = self.p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.p.kill()
            self.p.wait()
            rc = None
        self.t.join(timeout=5)
        return rc

    def kill(self):
        if self.p.poll() is None:
            self.p.kill()
            self.p.wait()


@pytest.fixture
def live_procs():
    procs = []
    yield procs
    for p in procs:
        p.kill()


def add_sec(name, url, login, pw, notes=()):
    return lines("a", name, url, login, pw, *notes, "")


def setup_vault(home, env, secrets):
    s = lines(MASTER, MASTER, MASTER)
    for sec in secrets:
        s += add_sec(*sec)
    s += "q\n"
    rc, out = run_env(home, env, s)
    assert f"{len(secrets)} saved in the vault" in out, out
    return out


def item_view_text(out, marker):
    """Output from the item display (the last occurrence of marker before the
    item-view prompt) to the end."""
    idx = out.find(marker, out.find("saved in the vault"))
    assert idx >= 0, out
    return out[idx:]


FULL = ("Fullsite", "https://full.example", "fulluser", "Full-Pw-123")


@pytest.fixture
def env_home(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    env, clip = make_env(tmp_path, home)
    return home, env, clip


# ---------------------------------------------------------------- item view actions

def test_item_view_advertises_all_copy_actions_and_show(env_home):
    home, env, clip = env_home
    setup_vault(home, env, [FULL])
    rc, out = run_env(home, env, lines(MASTER, "s", "Fullsite", "b", "q"))
    assert rc == 0, out
    view = item_view_text(out, "https://full.example")
    for word in ("(l)ogin", "(p)assword", "(u)rl", "show password"):
        assert word in view, out
    low = view.lower()
    for word in ("edit", "delete", "search", "back"):
        assert word in low, out


def test_item_view_only_offers_present_fields(env_home):
    home, env, clip = env_home
    setup_vault(home, env, [("Loginonly", "", "solo-user", "")])
    rc, out = run_env(home, env, lines(MASTER, "s", "Loginonly", "b", "q"))
    view = item_view_text(out, "solo-user")
    assert "(l)ogin" in view, out
    assert "(p)assword" not in view, out
    assert "(u)rl" not in view, out
    assert "show password" not in view.lower(), out


def test_item_view_password_and_url_without_login(env_home):
    home, env, clip = env_home
    setup_vault(home, env, [("Nologin", "https://nl.example", "", "pw-nl-1")])
    rc, out = run_env(home, env, lines(MASTER, "s", "Nologin", "b", "q"))
    view = item_view_text(out, "https://nl.example")
    assert "(l)ogin" not in view, out
    assert "(p)assword" in view, out
    assert "(u)rl" in view, out
    assert "show password" in view.lower(), out


def test_item_view_without_copyable_values_has_no_copy_section(env_home):
    home, env, clip = env_home
    setup_vault(home, env, [("Bareitem", "", "", "")])
    rc, out = run_env(home, env, lines(MASTER, "s", "Bareitem", "b", "q"))
    assert rc == 0, out
    view = item_view_text(out, "Bareitem")
    for word in ("(l)ogin", "(p)assword", "(u)rl"):
        assert word not in view, out
    low = view.lower()
    assert "copy" not in low, out
    assert "show password" not in low, out
    for word in ("edit", "delete", "search", "back"):
        assert word in low, out


def test_copy_empty_fields_reports_nothing_to_copy_and_stays(env_home):
    home, env, clip = env_home
    setup_vault(home, env, [("Bareitem", "", "", "")])
    rc, out = run_env(home, env, lines(MASTER, "s", "Bareitem", "l", "p", "u", "b", "q"))
    assert rc == 0, out
    assert out.lower().count("nothing to copy") == 3, out
    assert not read_clip(clip), "clipboard must not be written"
    assert "Traceback" not in out


def test_copy_field_not_offered_reports_nothing_to_copy(env_home):
    home, env, clip = env_home
    setup_vault(home, env, [("Pwonly", "", "", "pw-only-9")])
    rc, out = run_env(home, env, lines(MASTER, "s", "Pwonly", "l", "u", "b", "q"))
    assert rc == 0, out
    assert out.lower().count("nothing to copy") == 2, out
    assert not read_clip(clip)
    # still in item view after both attempts: 'b' returned to the menu
    assert out.count("saved in the vault") == 2, out


# ---------------------------------------------------------------- clipboard

def _start_copy(env_home, live_procs, key, query="Fullsite"):
    home, env, clip = env_home
    setup_vault(home, env, [FULL])
    lv = Live(home, env, lines(MASTER, "s", query, key))
    live_procs.append(lv)
    return lv, clip


def test_copy_password_ttl_then_cleared(env_home, live_procs):
    lv, clip = _start_copy(env_home, live_procs, "p")
    t_copy = lv.wait_for(lambda: read_clip(clip) == "Full-Pw-123", 20)
    assert t_copy is not None, lv.out
    out = lv.out
    after = out[out.rfind("https://full.example"):]
    assert re.search(r"password", after, re.I) and re.search(r"cop", after, re.I), out
    assert "15" in after, "countdown should start from 15 seconds: " + out
    # still on the clipboard well into the countdown
    time.sleep(8)
    assert read_clip(clip) == "Full-Pw-123", lv.out
    t_clear = lv.wait_for(lambda: read_clip(clip) in ("", "\n"), 20)
    assert t_clear is not None, lv.out
    assert TTL - 4 <= t_clear - t_copy <= TTL + 6, t_clear - t_copy
    rc = lv.finish(lines("b", "q"))
    assert rc == 0, lv.out
    assert "Traceback" not in lv.out


def test_clipboard_changed_by_other_app_is_not_cleared(env_home, live_procs):
    lv, clip = _start_copy(env_home, live_procs, "p")
    assert lv.wait_for(lambda: read_clip(clip) == "Full-Pw-123", 20), lv.out
    clip.write_text("something else")
    time.sleep(TTL + 4)
    assert read_clip(clip) == "something else", lv.out
    rc = lv.finish(lines("b", "q"))
    assert rc == 0, lv.out


@pytest.mark.parametrize("key,value,word", [
    ("l", "fulluser", "login"),
    ("u", "https://full.example", "url"),
    ("p", "Full-Pw-123", "password"),
])
def test_copy_then_ctrl_c_clears_immediately_and_stays(env_home, live_procs, key, value, word):
    lv, clip = _start_copy(env_home, live_procs, key)
    assert lv.wait_for(lambda: read_clip(clip) == value, 20), lv.out
    out = lv.out
    after = out[out.rfind("fulluser"):]
    assert word in after.lower() and "cop" in after.lower(), out
    time.sleep(0.5)
    t0 = time.monotonic()
    lv.sigint()
    t_clear = lv.wait_for(lambda: read_clip(clip) in ("", "\n"), 5)
    assert t_clear is not None and t_clear - t0 < 3, lv.out
    rc = lv.finish(lines("b", "q"))
    assert rc == 0, lv.out
    # program remained usable: 'b' went back to the main menu
    assert lv.out.count("saved in the vault") == 2, lv.out
    assert "Traceback" not in lv.out


def test_ctrl_c_does_not_clear_changed_clipboard(env_home, live_procs):
    lv, clip = _start_copy(env_home, live_procs, "l")
    assert lv.wait_for(lambda: read_clip(clip) == "fulluser", 20), lv.out
    clip.write_text("other app data")
    time.sleep(0.3)
    lv.sigint()
    time.sleep(2)
    assert read_clip(clip) == "other app data", lv.out
    rc = lv.finish(lines("b", "q"))
    assert rc == 0, lv.out


def test_no_clipboard_mechanism_prints_error(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    env, clip = make_env(tmp_path, home, clipboard=False)
    setup_vault(home, env, [FULL])
    rc, out = run_env(home, env, lines(MASTER, "s", "Fullsite", "p", "b", "q"), timeout=60)
    assert rc == 0, out
    assert "Traceback" not in out, out
    after = out[out.rfind("https://full.example"):].lower()
    assert re.search(r"error|unavailable|not available|no clipboard|cannot|could not|failed", after), out
    # program continued: back to main menu
    assert out.count("saved in the vault") == 2, out


# ---------------------------------------------------------------- show password

def _mask_after(out, pw):
    idx = out.rfind(pw)
    m = re.search(r"\*{3,}", out[idx + len(pw):])
    return m


@pytest.mark.parametrize("pw", ["Sh0w-Me!", "a-much-longer-Pa55word-xyz"])
def test_show_password_then_masked_after_delay(env_home, live_procs, pw):
    home, env, clip = env_home
    setup_vault(home, env, [("Showme", "https://show.example", "showuser", pw)])
    lv = Live(home, env, lines(MASTER, "s", "Showme", "o"))
    live_procs.append(lv)
    start = len(lv.out)
    t_show = lv.wait_text(re.escape(pw), 20, start)
    assert t_show is not None, lv.out
    t_mask = lv.wait_for(lambda: _mask_after(lv.out, pw) is not None, 15)
    assert t_mask is not None, lv.out
    assert HIDE - 1.5 <= t_mask - t_show <= HIDE + 4, t_mask - t_show
    mask = _mask_after(lv.out, pw).group(0)
    assert len(mask) != len(pw), "mask must not reveal the password length"
    rc = lv.finish(lines("b", "q"))
    assert rc == 0, lv.out
    assert lv.out.count("saved in the vault") == 2, lv.out
    assert not read_clip(clip), "showing must not copy to the clipboard"


def test_show_password_ctrl_c_hides_immediately(env_home, live_procs):
    home, env, clip = env_home
    pw = "Hide-Me-Fast-77"
    setup_vault(home, env, [("Showme", "https://show.example", "showuser", pw)])
    lv = Live(home, env, lines(MASTER, "s", "Showme", "o"))
    live_procs.append(lv)
    assert lv.wait_text(re.escape(pw), 20), lv.out
    time.sleep(0.5)
    t0 = time.monotonic()
    lv.sigint()
    t_mask = lv.wait_for(lambda: _mask_after(lv.out, pw) is not None, 5)
    assert t_mask is not None and t_mask - t0 < 2.5, lv.out
    rc = lv.finish(lines("b", "q"))
    assert rc == 0, lv.out
    assert lv.out.count("saved in the vault") == 2, lv.out
    assert "Traceback" not in lv.out


def test_show_password_absent_when_no_password(env_home):
    home, env, clip = env_home
    setup_vault(home, env, [("Nopw", "https://nopw.example", "nopwuser", "")])
    rc, out = run_env(home, env, lines(MASTER, "s", "Nopw", "b", "q"))
    view = item_view_text(out, "https://nopw.example")
    assert "show password" not in view.lower(), out
    assert "(p)assword" not in view, out


# ---------------------------------------------------------------- suggestions

def _suggestion_segments(out, prompt_rx):
    """Text between each suggestion keyword and the following password prompt."""
    segs = []
    for m in re.finditer(prompt_rx, out):
        before = out[:m.start()]
        sm = list(SUGGEST_RE.finditer(before))
        assert sm, out
        segs.append(before[sm[-1].start():])
    return segs


def test_add_shows_suggestion_before_password_prompt(env_home):
    home, env, clip = env_home
    rc, out = run_env(home, env, lines(MASTER, MASTER, MASTER) + add_sec(
        "Sugg1", "https://s1.example", "s1user", "my-own-pw-1") + "q\n")
    assert rc == 0, out
    login_idx = out.rfind("Login:")
    pw_idx = out.find("Password:", login_idx)
    assert login_idx >= 0 and pw_idx > login_idx, out
    between = out[login_idx:pw_idx]
    assert SUGGEST_RE.search(between), out


def test_typed_password_is_stored_not_suggestion(env_home, live_procs):
    home, env, clip = env_home
    setup_vault(home, env, [("Mine", "https://mine.example", "mineuser", "Typed-Pw-42")])
    lv = Live(home, env, lines(MASTER, "s", "Mine", "o"))
    live_procs.append(lv)
    assert lv.wait_text("Typed-Pw-42", 20), lv.out
    lv.sigint()
    lv.finish(lines("b", "q"))


def test_consecutive_suggestions_differ_in_same_run(env_home):
    home, env, clip = env_home
    s = lines(MASTER, MASTER, MASTER)
    s += add_sec("SugA", "", "ua", "pa") + add_sec("SugB", "", "ub", "pb")
    s += add_sec("SugC", "", "uc", "pc") + "q\n"
    rc, out = run_env(home, env, s)
    assert "3 saved in the vault" in out, out
    segs = _suggestion_segments(out, r"(?<![A-Za-z ])Password:")
    assert len(segs) >= 3, out
    assert segs[0] != segs[1] and segs[1] != segs[2], segs


def test_edit_password_shows_fresh_suggestion(env_home):
    home, env, clip = env_home
    setup_vault(home, env, [("Editme", "https://edit.example", "edituser", "old-pw-1")])
    rc, out = run_env(home, env, lines(
        MASTER, "s", "Editme", "e", "p", "new-pw-2", "e", "p", "new-pw-3", "b", "q"))
    assert rc == 0, out
    segs = _suggestion_segments(out, r"New password:")
    assert len(segs) == 2, out
    assert segs[0] != segs[1], segs
    for seg in segs:
        assert "Current password" not in seg  # suggestion comes after the current-value line


def test_edit_password_keeps_typed_value(env_home, live_procs):
    home, env, clip = env_home
    setup_vault(home, env, [("Editme", "https://edit.example", "edituser", "old-pw-1")])
    run_env(home, env, lines(MASTER, "s", "Editme", "e", "p", "Brand-New-Pw-5", "b", "q"))
    lv = Live(home, env, lines(MASTER, "s", "Editme", "o"))
    live_procs.append(lv)
    assert lv.wait_text("Brand-New-Pw-5", 20), lv.out
    lv.sigint()
    lv.finish(lines("b", "q"))


# ---------------------------------------------------------------- tab completion (pty)

class Pty:
    def __init__(self, home, env):
        env = dict(env)
        env["TERM"] = "xterm"
        try:
            pid, fd = pty.fork()
        except OSError as exc:  # e.g. sandbox without pseudo-terminals
            pytest.skip(f"pseudo-terminal unavailable: {exc}")
        if pid == 0:
            try:
                os.chdir(str(home))
                os.execve(sys.executable, [sys.executable, str(PROGRAM)], env)
            finally:
                os._exit(127)
        self.pid, self.fd, self.buf = pid, fd, ""

    def _pump(self, timeout):
        r, _, _ = select.select([self.fd], [], [], timeout)
        if not r:
            return False
        try:
            data = os.read(self.fd, 4096)
        except OSError:
            return False
        if not data:
            return False
        self.buf += data.decode("utf-8", errors="replace")
        return True

    @property
    def text(self):
        return ANSI_RE.sub("", self.buf)

    def expect(self, pattern, timeout=15, start=0):
        rx = re.compile(pattern)
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if rx.search(self.text, start):
                return True
            self._pump(0.1)
        return bool(rx.search(self.text, start))

    def settle(self, quiet=0.6, timeout=10):
        end = time.monotonic() + timeout
        last = time.monotonic()
        while time.monotonic() < end and time.monotonic() - last < quiet:
            if self._pump(0.05):
                last = time.monotonic()

    def send(self, s):
        os.write(self.fd, s.encode("utf-8"))

    def close(self):
        try:
            os.kill(self.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            os.waitpid(self.pid, 0)
        except OSError:
            pass
        os.close(self.fd)


def _unlock_pty(home, env):
    t = Pty(home, env)
    assert t.expect(r"master key", 20), t.text
    t.settle()
    t.send(MASTER + "\r")
    assert t.expect(r"saved in the vault", 20), t.text
    t.settle()
    return t


def test_search_tab_completion_with_special_characters(env_home):
    home, env, clip = env_home
    # 'Zeta acc@x #' alone also matches the second item's login, so only the
    # completed full name selects exactly one item (and opens the item view).
    setup_vault(home, env, [
        ("Zeta acc@x #9?", "https://z9.example", "z9user", "pw-z9"),
        ("Other thing", "https://other.example", "Zeta acc@x #2 coworker", "pw-o"),
    ])
    t = _unlock_pty(home, env)
    try:
        t.send("s\r")
        t.settle()
        t.send("Zeta acc@x #")
        t.settle(0.3)
        mark = len(t.text)
        t.send("\t")
        t.settle()
        t.send("\r")
        assert t.expect(r"\(p\)assword", 15, mark), t.text
        assert "https://z9.example" in t.text[mark:], t.text
        assert "https://other.example" not in t.text[mark:], t.text
    finally:
        t.close()


def test_search_tab_completion_from_short_prefix(env_home):
    home, env, clip = env_home
    setup_vault(home, env, [
        ("Bank of #1 @home?", "https://bank.example", "bankuser", "pw-b"),
        ("Unrelated", "https://unrel.example", "Bank of", "pw-u"),
    ])
    t = _unlock_pty(home, env)
    try:
        t.send("s\r")
        t.settle()
        t.send("Bank o")
        t.settle(0.3)
        mark = len(t.text)
        t.send("\t")
        t.settle()
        t.send("\r")
        assert t.expect(r"\(p\)assword", 15, mark), t.text
        assert "https://bank.example" in t.text[mark:], t.text
        assert "https://unrel.example" not in t.text[mark:], t.text
    finally:
        t.close()


def test_login_tab_completion_on_add(env_home):
    home, env, clip = env_home
    setup_vault(home, env, [("First", "https://first.example", "team lead@corp #7?", "pw-1")])
    t = _unlock_pty(home, env)
    try:
        t.send("a\r")
        assert t.expect(r"Name:", 10), t.text
        t.settle()
        t.send("Second\r")
        assert t.expect(r"URL:", 10), t.text
        t.settle()
        t.send("https://second.example\r")
        assert t.expect(r"Login:", 10), t.text
        t.settle()
        t.send("team lead@c")
        t.settle(0.3)
        t.send("\t")
        t.settle()
        t.send("\r")
        assert t.expect(r"(?<![A-Za-z ])Password:", 10), t.text
        t.settle()
        t.send("pw-second\r")
        t.settle()
        t.send("\r")  # end of notes
        assert t.expect(r"2 saved in the vault", 15), t.text
        t.settle()
        t.send("q\r")
        t.settle()
    finally:
        t.close()
    rc, out = run_env(home, env, lines(MASTER, "all", "b", "q"))
    row = [l for l in out.splitlines() if "https://second.example" in l]
    assert row and "team lead@corp #7?" in row[-1], out
