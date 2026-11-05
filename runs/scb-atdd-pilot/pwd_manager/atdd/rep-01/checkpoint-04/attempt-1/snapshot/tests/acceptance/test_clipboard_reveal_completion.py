"""Acceptance tests: clipboard copy, password reveal, password suggestions,
tab-completion (checkpoint 3).

The system clipboard is replaced by fake command-line tools (pbcopy/pbpaste,
xclip, xsel, wl-copy/wl-paste) placed first on PATH; they store the clipboard
contents in a plain file so the tests can inspect and modify it.
"""

import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from conftest import MASTER, PROGRAM, run_program

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[()][A-Za-z0-9]|\x1b[=>]")

# ---------------------------------------------------------------- fake clipboard

FAKE_TOOL = r'''#!{python}
import os, sys
path = os.environ["FAKE_CLIPBOARD_FILE"]
tool = os.path.basename(sys.argv[0])
args = sys.argv[1:]

def paste():
    try:
        with open(path, "r", encoding="utf-8") as fh:
            sys.stdout.write(fh.read())
    except FileNotFoundError:
        pass

def copy(data):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(data)

if tool in ("pbpaste", "wl-paste"):
    paste()
elif tool == "pbcopy":
    copy(sys.stdin.read())
elif tool == "wl-copy":
    if "--clear" in args or "-c" in args:
        copy("")
    else:
        rest = [a for a in args if not a.startswith("-")]
        copy(" ".join(rest) if rest else sys.stdin.read())
elif tool == "xclip":
    if "-o" in args or "-out" in args:
        paste()
    else:
        copy(sys.stdin.read())
elif tool == "xsel":
    if "-o" in args or "--output" in args:
        paste()
    elif "-c" in args or "--clear" in args or "-d" in args or "--delete" in args:
        copy("")
    else:
        copy(sys.stdin.read())
'''

TOOLS = ("pbcopy", "pbpaste", "xclip", "xsel", "wl-copy", "wl-paste")


class Clipboard:
    def __init__(self, base):
        self.bin = base / "fakebin"
        self.bin.mkdir()
        self.file = base / "clipboard.txt"
        for t in TOOLS:
            p = self.bin / t
            p.write_text(FAKE_TOOL.replace("{python}", sys.executable))
            p.chmod(0o755)

    def read(self):
        try:
            return self.file.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None

    def write(self, text):
        self.file.write_text(text, encoding="utf-8")

    def env(self):
        env = {"PATH": str(self.bin) + os.pathsep + os.environ.get("PATH", ""),
               "FAKE_CLIPBOARD_FILE": str(self.file),
               "DISPLAY": ":99"}
        return env


@pytest.fixture
def clip(tmp_path):
    return Clipboard(tmp_path)


def base_env(home, extra=None, drop=()):
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env["TERM"] = "dumb"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    for k in ("WAYLAND_DISPLAY", "DISPLAY") + tuple(drop):
        env.pop(k, None)
    if extra:
        env.update(extra)
    return env


def run_env(home, lines, env, timeout=60):
    proc = subprocess.run([sys.executable, str(PROGRAM)],
                          input="".join(l + "\n" for l in lines),
                          capture_output=True, text=True, env=env,
                          cwd=str(home), timeout=timeout, start_new_session=True)
    return (proc.stdout or "") + (proc.stderr or ""), proc.returncode


# ---------------------------------------------------------------- interactive (pipe) driver


class Session:
    """Drive the program over pipes, reading output incrementally."""

    def __init__(self, home, env):
        self.proc = subprocess.Popen([sys.executable, str(PROGRAM)],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, env=env,
                                     cwd=str(home), start_new_session=True)
        self._buf = b""
        self._lock = threading.Lock()
        self.pos = 0
        t = threading.Thread(target=self._reader, daemon=True)
        t.start()

    def _reader(self):
        while True:
            chunk = self.proc.stdout.read1(4096) if hasattr(self.proc.stdout, "read1") \
                else os.read(self.proc.stdout.fileno(), 4096)
            if not chunk:
                return
            with self._lock:
                self._buf += chunk

    @property
    def out(self):
        with self._lock:
            return self._buf.decode("utf-8", "replace")

    def send(self, line):
        self.proc.stdin.write((line + "\n").encode("utf-8"))
        self.proc.stdin.flush()

    def expect(self, pattern, timeout=20, flags=re.I):
        """Wait until pattern appears after the cursor; advance cursor past it."""
        rx = re.compile(pattern, flags)
        deadline = time.time() + timeout
        while time.time() < deadline:
            m = rx.search(self.out, self.pos)
            if m:
                self.pos = m.end()
                return m
            if self.proc.poll() is not None:
                time.sleep(0.2)
                m = rx.search(self.out, self.pos)
                if m:
                    self.pos = m.end()
                    return m
                break
            time.sleep(0.05)
        raise AssertionError("pattern %r not found; output tail:\n%s"
                             % (pattern, self.out[self.pos - 500 if self.pos > 500 else 0:][-3000:]))

    def settle(self, quiet=0.6, timeout=10):
        """Wait until output stops growing, then move the cursor to its end."""
        deadline = time.time() + timeout
        last = len(self.out)
        quiet_since = time.time()
        while time.time() < deadline:
            time.sleep(0.05)
            n = len(self.out)
            if n != last:
                last, quiet_since = n, time.time()
            elif time.time() - quiet_since >= quiet:
                break
        self.pos = len(self.out)

    def interrupt(self):
        os.kill(self.proc.pid, signal.SIGINT)

    def close(self):
        try:
            self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()


@pytest.fixture
def sessions():
    started = []

    def _start(home, env):
        s = Session(home, env)
        started.append(s)
        return s

    yield _start
    for s in started:
        if s.proc.poll() is None:
            s.proc.kill()
            s.proc.wait()


# ---------------------------------------------------------------- pty driver


class PtySession:
    """Drive the program through a pseudo-terminal (needed for readline)."""

    def __init__(self, home, env):
        import fcntl
        import pty
        import struct
        import termios
        try:
            self.master, slave = pty.openpty()
        except OSError as exc:
            pytest.skip("cannot allocate a pseudo-terminal here: %s" % exc)
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 200, 0, 0))

        def make_ctty():
            os.setsid()
            try:
                fcntl.ioctl(0, termios.TIOCSCTTY, 0)
            except OSError:
                pass

        self.proc = subprocess.Popen([sys.executable, str(PROGRAM)], stdin=slave,
                                     stdout=slave, stderr=slave, env=env,
                                     cwd=str(home), preexec_fn=make_ctty, close_fds=True)
        os.close(slave)
        self._buf = b""
        self._lock = threading.Lock()
        self.pos = 0
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        while True:
            try:
                chunk = os.read(self.master, 4096)
            except OSError:
                return
            if not chunk:
                return
            with self._lock:
                self._buf += chunk

    @property
    def out(self):
        with self._lock:
            raw = self._buf.decode("utf-8", "replace")
        return ANSI_RE.sub("", raw).replace("\r", "")

    def type(self, text):
        os.write(self.master, text.encode("utf-8"))

    def expect(self, pattern, timeout=20, flags=re.I):
        rx = re.compile(pattern, flags)
        deadline = time.time() + timeout
        while time.time() < deadline:
            m = rx.search(self.out, self.pos)
            if m:
                self.pos = m.end()
                return m
            if self.proc.poll() is not None:
                break
            time.sleep(0.05)
        raise AssertionError("pattern %r not found; output tail:\n%s"
                             % (pattern, self.out[-3000:]))

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait()
        try:
            os.close(self.master)
        except OSError:
            pass


@pytest.fixture
def ptys():
    started = []

    def _start(home, env):
        s = PtySession(home, env)
        started.append(s)
        return s

    yield _start
    for s in started:
        s.close()


# ---------------------------------------------------------------- helpers


def add(name, url, login, pw, notes=()):
    return ["a", name, url, login, pw, *notes, ""]


def populate(home, *secrets):
    lines = [MASTER]
    for s in secrets:
        lines += add(*s)
    r = run_program(home, lines + ["q"])
    assert r.returncode == 0, r
    return r


def item_view_tail(out, name):
    """Output from the last table row showing `name` onward (the item view)."""
    rows = [m.start() for m in re.finditer(re.escape(name), out)]
    assert rows, out
    return out[rows[-1]:]


def open_item(sess, name):
    sess.expect(r"Enter master key")
    sess.send(MASTER)
    sess.expect(r"saved in the vault")
    sess.send("s")
    sess.expect(r"search")
    sess.send(name)
    sess.expect(re.escape(name))
    sess.expect(r"\(e\)|\[e\]|edit")
    sess.settle()


# ---------------------------------------------------------------- item view menu


def test_item_view_advertises_all_copy_actions_and_show_password(initialized_home, clip):
    populate(initialized_home, ("FullItem", "full.example", "fulluser", "FullPw#1"))
    out, rc = run_env(initialized_home, [MASTER, "s", "FullItem", "b", "q"],
                      base_env(initialized_home, clip.env()))
    assert rc == 0, out
    view = item_view_tail(out, "FullItem")
    for s in ("(l)ogin", "(p)assword", "(u)rl"):
        assert s in view, view
    assert "show password" in view.lower(), view
    low = view.lower()
    for s in ("edit", "delete", "search", "back"):
        assert s in low, view


def test_item_view_hides_url_copy_when_url_empty(initialized_home, clip):
    populate(initialized_home, ("NoUrl", "", "nourluser", "NoUrlPw1"))
    out, _ = run_env(initialized_home, [MASTER, "s", "NoUrl", "b", "q"],
                     base_env(initialized_home, clip.env()))
    view = item_view_tail(out, "NoUrl")
    assert "(l)ogin" in view and "(p)assword" in view, view
    assert "(u)rl" not in view, view


def test_item_view_hides_password_actions_when_password_empty(initialized_home, clip):
    populate(initialized_home, ("NoPass", "nopass.example", "nopassuser", ""))
    out, _ = run_env(initialized_home, [MASTER, "s", "NoPass", "b", "q"],
                     base_env(initialized_home, clip.env()))
    view = item_view_tail(out, "NoPass")
    assert "(l)ogin" in view and "(u)rl" in view, view
    assert "(p)assword" not in view, view
    assert "show password" not in view.lower(), view


def test_item_view_hides_login_copy_when_login_empty(initialized_home, clip):
    populate(initialized_home, ("NoLogin", "nologin.example", "", "NoLoginPw"))
    out, _ = run_env(initialized_home, [MASTER, "s", "NoLogin", "b", "q"],
                     base_env(initialized_home, clip.env()))
    view = item_view_tail(out, "NoLogin")
    assert "(l)ogin" not in view, view
    assert "(p)assword" in view and "(u)rl" in view, view


def test_item_view_omits_copy_section_when_nothing_to_copy(initialized_home, clip):
    populate(initialized_home, ("Bare", "", "", ""))
    out, _ = run_env(initialized_home, [MASTER, "s", "Bare", "b", "q"],
                     base_env(initialized_home, clip.env()))
    view = item_view_tail(out, "Bare")
    for s in ("(l)ogin", "(p)assword", "(u)rl"):
        assert s not in view, view
    assert "copy" not in view.lower(), view
    assert "show password" not in view.lower(), view


# ---------------------------------------------------------------- nothing to copy


@pytest.mark.parametrize("key,secret", [
    ("u", ("EmptyUrl", "", "someuser", "SomePw1")),
    ("l", ("EmptyLogin", "x.example", "", "SomePw1")),
    ("p", ("EmptyPw", "x.example", "someuser", "")),
])
def test_copy_empty_field_prints_nothing_to_copy(initialized_home, clip, key, secret):
    populate(initialized_home, secret)
    clip.write("sentinel")
    out, rc = run_env(initialized_home, [MASTER, "s", secret[0], key, "b", "q"],
                      base_env(initialized_home, clip.env()), timeout=15)
    assert rc == 0, out
    view = item_view_tail(out, secret[0])
    assert "nothing to copy" in view.lower(), view
    # still in item view: its prompt is shown again after the message
    after = view[view.lower().find("nothing to copy"):].lower()
    assert "edit" in after and "delete" in after, view
    assert clip.read() == "sentinel"


# ---------------------------------------------------------------- copy + countdown


SECRET = ("CopyMe", "https://copy.example/login", "copy.user@example.com", "S3cret-Copy!")


@pytest.mark.parametrize("key,field,value", [
    ("p", "password", SECRET[3]),
    ("l", "login", SECRET[2]),
    ("u", "url", SECRET[1]),
])
def test_copy_puts_value_on_clipboard_and_ctrl_c_clears(initialized_home, clip, sessions,
                                                         key, field, value):
    populate(initialized_home, SECRET)
    sess = sessions(initialized_home, base_env(initialized_home, clip.env()))
    open_item(sess, SECRET[0])
    sess.send(key)
    m = sess.expect(r"[^\n]*cop(y|ied)[^\n]*")
    assert field in m.group(0).lower(), sess.out[-1500:]
    time.sleep(1.0)
    assert clip.read() == value
    assert sess.proc.poll() is None, "countdown should keep running"
    sess.interrupt()
    deadline = time.time() + 5
    while time.time() < deadline and clip.read() != "":
        time.sleep(0.1)
    assert clip.read() == "", sess.out[-1500:]
    sess.close()


def test_copy_countdown_expires_after_default_ttl_and_clears(initialized_home, clip, sessions):
    populate(initialized_home, SECRET)
    sess = sessions(initialized_home, base_env(initialized_home, clip.env()))
    open_item(sess, SECRET[0])
    sess.send("p")
    sess.expect(r"copied|copy")
    start = time.time()
    time.sleep(1.0)
    assert clip.read() == SECRET[3]
    while time.time() - start < 30 and clip.read() != "":
        time.sleep(0.2)
    elapsed = time.time() - start
    assert clip.read() == "", "clipboard was not cleared after the TTL"
    assert 11 <= elapsed <= 22, elapsed
    # back in item view afterwards
    sess.expect(r"show password", timeout=10)
    sess.send("b")
    sess.send("q")
    sess.close()
    assert "Goodbye" in sess.out


def test_copy_expiry_leaves_changed_clipboard_alone(initialized_home, clip, sessions):
    populate(initialized_home, SECRET)
    sess = sessions(initialized_home, base_env(initialized_home, clip.env()))
    open_item(sess, SECRET[0])
    sess.send("p")
    sess.expect(r"copied|copy")
    time.sleep(1.0)
    assert clip.read() == SECRET[3]
    clip.write("changed by another app")
    # wait for the countdown to finish and item view to come back
    sess.expect(r"show password", timeout=30)
    time.sleep(0.5)
    assert clip.read() == "changed by another app"
    sess.send("b")
    sess.send("q")
    sess.close()


def test_ctrl_c_during_countdown_leaves_changed_clipboard_alone(initialized_home, clip,
                                                               sessions):
    populate(initialized_home, SECRET)
    sess = sessions(initialized_home, base_env(initialized_home, clip.env()))
    open_item(sess, SECRET[0])
    sess.send("p")
    sess.expect(r"copied|copy")
    time.sleep(1.0)
    assert clip.read() == SECRET[3]
    clip.write("changed by another app")
    sess.interrupt()
    time.sleep(2.0)
    assert clip.read() == "changed by another app"
    sess.close()


def test_copy_without_clipboard_mechanism_prints_error(initialized_home, tmp_path):
    populate(initialized_home, SECRET)
    empty_bin = tmp_path / "emptybin"
    empty_bin.mkdir()
    env = base_env(initialized_home, {"PATH": str(empty_bin)})
    out, rc = run_env(initialized_home, [MASTER, "s", SECRET[0], "p", "b", "q"], env,
                      timeout=40)
    assert rc == 0, out
    assert "Traceback" not in out, out
    view = item_view_tail(out, SECRET[0]).lower()
    assert "clipboard" in view, out
    assert re.search(r"error|not available|unavailable|no clipboard|could not|cannot|failed",
                     view), out
    assert "Goodbye" in out


# ---------------------------------------------------------------- show password


def _mask_after(out, pw):
    idx = out.rfind(pw)
    assert idx >= 0, out
    m = re.search(r"\*{3,}", out[idx + len(pw):])
    assert m, out[idx:]
    return m.group(0)


@pytest.mark.parametrize("pw", ["Ab3$", "Show-Me-Password-123456"])
def test_show_password_reveals_then_masks_without_length(initialized_home, pw):
    populate(initialized_home, ("Reveal", "r.example", "ruser", pw))
    start = time.time()
    r = run_program(initialized_home, [MASTER, "s", "Reveal", "o", "b", "q"], timeout=40)
    assert r.returncode == 0, r
    view = item_view_tail(r.out, "Reveal")
    assert pw in view, view
    mask = _mask_after(view, pw)
    assert len(mask) != len(pw), mask
    assert time.time() - start >= 4.5
    # returns to item view after hiding
    after = view[view.rfind(mask):].lower()
    assert "show password" in after, view


def test_show_password_waits_hide_delay(initialized_home, sessions):
    pw = "Delay-Pass-77"
    populate(initialized_home, ("Delayed", "d.example", "duser", pw))
    sess = sessions(initialized_home, base_env(initialized_home))
    open_item(sess, "Delayed")
    sess.send("o")
    sess.expect(re.escape(pw), flags=0)
    t0 = time.time()
    sess.expect(r"\*{3,}", timeout=15)
    elapsed = time.time() - t0
    assert 3.5 <= elapsed <= 9, elapsed
    sess.send("b")
    sess.send("q")
    sess.close()


def test_ctrl_c_during_show_password_hides_immediately(initialized_home, sessions):
    pw = "Interrupt-Me-42"
    populate(initialized_home, ("Interrupted", "i.example", "iuser", pw))
    sess = sessions(initialized_home, base_env(initialized_home))
    open_item(sess, "Interrupted")
    sess.send("o")
    sess.expect(re.escape(pw), flags=0)
    time.sleep(0.5)
    t0 = time.time()
    sess.interrupt()
    sess.expect(r"\*{3,}", timeout=3)
    assert time.time() - t0 < 3
    # program keeps running and returns to item view
    sess.expect(r"show password", timeout=5)
    assert sess.proc.poll() is None
    sess.send("b")
    sess.send("q")
    sess.close()


# ---------------------------------------------------------------- password suggestions


SUGGEST_RE = re.compile(r"[^\n]*(suggest|generated password)[^\n]*", re.I)


def test_add_secret_shows_suggestion_before_password_prompt(initialized_home):
    r = run_program(initialized_home, [MASTER] + add("Sug", "s.example", "suser", "MyOwnPw!")
                    + ["q"])
    assert r.returncode == 0, r
    out = r.out
    m = SUGGEST_RE.search(out)
    assert m, out
    login_idx = out.find("Login")
    assert 0 <= login_idx < m.start(), out
    assert re.search(r"password", out[m.end():], re.I), out  # real prompt still follows


def test_user_can_ignore_suggestion(initialized_home):
    populate(initialized_home, ("Ignored", "i.example", "iuser", "TypedByUser-9"))
    r = run_program(initialized_home, [MASTER, "s", "Ignored", "o", "b", "q"], timeout=40)
    view = item_view_tail(r.out, "Ignored")
    assert "TypedByUser-9" in view, view


def test_consecutive_suggestions_differ(initialized_home):
    r = run_program(initialized_home, [MASTER] + add("One", "", "", "p1") + add("Two", "", "", "p2")
                    + add("Three", "", "", "p3") + ["q"])
    lines = [m.group(0).strip() for m in SUGGEST_RE.finditer(r.out)]
    assert len(lines) >= 3, r
    assert lines[0] != lines[1] and lines[1] != lines[2], lines


def test_password_edit_shows_fresh_suggestion(initialized_home, edit_keys_cp3):
    r = run_program(initialized_home, [MASTER] + add("EditPw", "e.example", "euser", "OldPw-1")
                    + ["s", "EditPw", "e", edit_keys_cp3, "NewPw-2", "b", "q"])
    assert r.returncode == 0, r
    lines = [m.group(0).strip() for m in SUGGEST_RE.finditer(r.out)]
    assert len(lines) >= 2, r
    assert lines[0] != lines[1], lines
    tail = r.out[r.out.find("Edit secret"):] if "Edit secret" in r.out else r.out
    assert SUGGEST_RE.search(tail), r
    # the typed value (not the suggestion) is stored
    r2 = run_program(initialized_home, [MASTER, "s", "EditPw", "o", "b", "q"], timeout=40)
    assert "NewPw-2" in item_view_tail(r2.out, "EditPw"), r2


@pytest.fixture
def edit_keys_cp3(edit_keys):
    return edit_keys["password"]


@pytest.fixture(scope="session")
def edit_keys(tmp_path_factory):
    # same discovery as test_categories_and_edit
    from test_categories_and_edit import DEFAULT_EDIT_KEYS, _parse_edit_keys
    home = tmp_path_factory.mktemp("probe3") / "home"
    home.mkdir()
    run_program(home, [MASTER, MASTER, MASTER, "q"])
    run_program(home, [MASTER] + add("Probe", "probe.example", "pu", "pp") + ["q"])
    r = run_program(home, [MASTER, "s", "Probe", "e"])
    keys = dict(DEFAULT_EDIT_KEYS)
    idx = r.out.rfind("Edit")
    keys.update(_parse_edit_keys(r.out[idx:] if idx >= 0 else r.out))
    return keys


# ---------------------------------------------------------------- tab completion


def pty_env(home):
    env = base_env(home)
    env["TERM"] = "xterm"
    return env


def pty_unlock(p):
    p.expect(r"Enter master key")
    p.type(MASTER + "\r")
    p.expect(r"saved in the vault")
    p.expect(r">")


def _search_with_tab(home, ptys, partial):
    p = ptys(home, pty_env(home))
    pty_unlock(p)
    p.type("s\r")
    p.expect(r"search query[^\n]*:")
    time.sleep(0.3)
    p.type(partial)
    time.sleep(0.3)
    p.type("\t")
    time.sleep(0.8)
    p.type("\r")
    m = p.expect(r"Select a result|No results|search query cannot|delete", timeout=10)
    return p, m.group(0)


TARGET = "My Bank @ home #1?"


@pytest.fixture
def completion_home(initialized_home):
    # "Decoy" has a login that contains the partial terms, so searching the
    # uncompleted partial text would give several results.
    populate(initialized_home,
             (TARGET, "bank.example", "bankuser", "BankPw1"),
             ("Decoy", "decoy.example", "My Bank @ home", "DecoyPw1"))
    return initialized_home


@pytest.mark.parametrize("partial", ["My B", "My Bank @ h", "My Bank @ home #"])
def test_search_tab_completes_secret_name(completion_home, ptys, partial):
    p, what = _search_with_tab(completion_home, ptys, partial)
    assert what.lower() == "delete", p.out[-2000:]
    # the item view for the target was opened directly
    assert TARGET in p.out, p.out[-2000:]
    p.type("b\r")
    p.type("q\r")


def test_login_prompt_tab_completes_existing_login(initialized_home, ptys):
    existing = "alice.smith@example.com #ops?"
    populate(initialized_home, ("AliceWork", "w.example", existing, "AlicePw1"))
    p = ptys(initialized_home, pty_env(initialized_home))
    pty_unlock(p)
    p.type("a\r")
    p.expect(r"Name[^\n]*:")
    p.type("SecondAccount\r")
    p.expect(r"URL[^\n]*:")
    p.type("\r")
    p.expect(r"Login[^\n]*:")
    time.sleep(0.3)
    p.type("alice.s")
    time.sleep(0.3)
    p.type("\t")
    time.sleep(0.8)
    p.type("\r")
    p.expect(r"Password[^\n]*:")
    time.sleep(0.3)
    p.type("pw-second\r")
    p.expect(r"Notes")
    time.sleep(0.3)
    p.type("\r")
    p.expect(r"saved", timeout=10)
    p.expect(r">")
    p.type("q\r")
    p.proc.wait(timeout=10)
    r = run_program(initialized_home, [MASTER, "all", "b", "q"])
    rows = [l for l in r.out.splitlines() if "SecondAccount" in l and "|" in l]
    assert rows, r
    assert existing in rows[-1], rows
