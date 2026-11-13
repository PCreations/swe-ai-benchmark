"""Acceptance tests: clipboard copy, password reveal, suggestions, tab-completion.

The system clipboard is replaced by fake `pbcopy`/`pbpaste`/`xclip`/`xsel`/
`wl-copy`/`wl-paste` executables (see fakeclip.py) placed first on PATH.
"""
import json
import os
import re
import select
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from conftest import MASTER, SCRIPT, TIMEOUT, Result, add_lines

HERE = Path(__file__).resolve().parent
FAKECLIP = HERE / "fakeclip.py"
TOOLS = ("pbcopy", "pbpaste", "xclip", "xsel", "wl-copy", "wl-paste")
HIJACK = "SOMEONE-ELSE-COPIED-THIS"

PW = "Gh-Secret-9xq"
LOGIN = "octo@example.com"
URL = "https://github.com"


# ---------------------------------------------------------------- environment helpers

def base_env(home):
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env["TERM"] = "dumb"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    for k in ("DISPLAY", "WAYLAND_DISPLAY"):
        env.pop(k, None)
    return env


class FakeClipboard:
    def __init__(self, root, hijack=None):
        self.bin = root / "fakebin"
        self.bin.mkdir()
        self.store = root / "clip_store.txt"
        self.log = root / "clip_log.jsonl"
        self.store.write_text("", encoding="utf-8")
        self.log.write_text("", encoding="utf-8")
        self.hijack = hijack
        for tool in TOOLS:
            p = self.bin / tool
            p.write_text(
                "#!/bin/sh\n"
                f'exec "{sys.executable}" "{FAKECLIP}" {tool} "$@"\n',
                encoding="utf-8",
            )
            p.chmod(0o755)

    def apply(self, env):
        env["PATH"] = str(self.bin) + os.pathsep + env.get("PATH", "")
        env["DISPLAY"] = ":99"
        env["FAKE_CLIP_STORE"] = str(self.store)
        env["FAKE_CLIP_LOG"] = str(self.log)
        if self.hijack:
            env["FAKE_CLIP_HIJACK"] = self.hijack
        return env

    def entries(self):
        text = self.log.read_text(encoding="utf-8")
        return [json.loads(l) for l in text.splitlines() if l.strip()]

    def sets(self):
        return [e for e in self.entries() if e["value"].strip()]

    def content(self):
        return self.store.read_text(encoding="utf-8")


def run_env(home, lines, env, timeout=TIMEOUT):
    data = "".join(line + "\n" for line in lines)
    try:
        proc = subprocess.run(
            [sys.executable, str(SCRIPT)],
            input=data.encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=str(home),
            env=env,
            timeout=timeout,
            start_new_session=True,
        )
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or b"").decode("utf-8", "replace")
        pytest.fail("program timed out; output so far:\n" + out)
    return Result(None, proc.stdout.decode("utf-8", "replace"), proc.returncode)


def make(home, lines):
    res = run_env(home, [MASTER, *lines, "q"], base_env(home))
    assert res.code == 0, res.out
    return res


def add_github(home):
    make(home, add_lines("GitHub", URL, LOGIN, PW))


def after_query(out):
    """Output after the last search prompt (i.e. the item view part)."""
    low = out.lower()
    idx = low.rfind("search query")
    assert idx >= 0, out
    return out[idx:]


class Live:
    """Program running on pipes, read incrementally by a thread."""

    def __init__(self, home, env):
        self.proc = subprocess.Popen(
            [sys.executable, str(SCRIPT)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=str(home),
            env=env,
            start_new_session=True,
        )
        self._buf = b""
        self._lock = threading.Lock()
        self._t = threading.Thread(target=self._reader, daemon=True)
        self._t.start()

    def _reader(self):
        fd = self.proc.stdout.fileno()
        while True:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            with self._lock:
                self._buf += chunk

    @property
    def out(self):
        with self._lock:
            return self._buf.decode("utf-8", "replace")

    def send(self, *lines):
        self.proc.stdin.write("".join(l + "\n" for l in lines).encode("utf-8"))
        self.proc.stdin.flush()

    def wait_for(self, pred, timeout=20):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if pred(self.out):
                return True
            time.sleep(0.05)
        return pred(self.out)

    def interrupt(self):
        os.kill(self.proc.pid, signal.SIGINT)

    def finish(self, timeout=30):
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            code = self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.kill()
            pytest.fail("program did not exit; output:\n" + self.out)
        self._t.join(timeout=5)
        return code

    def kill(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=10)


@pytest.fixture
def live_procs():
    procs = []
    yield procs
    for p in procs:
        p.kill()


# ---------------------------------------------------------------- item view advertising

def test_item_view_advertises_all_copy_actions_and_show(home):
    add_github(home)
    res = run_env(home, [MASTER, "s", "GitHub"], base_env(home))
    view = after_query(res.out)
    assert "(l)ogin" in view, res.out
    assert "(p)assword" in view, res.out
    assert "(u)rl" in view, res.out
    assert "show password" in view.lower(), res.out
    low = view.lower()
    assert "edit" in low and "delete" in low and "back" in low


def test_item_view_without_password_hides_password_actions(home):
    make(home, add_lines("NoPw", "https://np.example", "npuser", ""))
    res = run_env(home, [MASTER, "s", "NoPw"], base_env(home))
    view = after_query(res.out)
    assert "(l)ogin" in view, res.out
    assert "(u)rl" in view, res.out
    assert "(p)assword" not in view, res.out
    assert "show password" not in view.lower(), res.out


def test_item_view_only_password(home):
    make(home, add_lines("OnlyPw", "", "", "pw-only-1"))
    res = run_env(home, [MASTER, "s", "OnlyPw"], base_env(home))
    view = after_query(res.out)
    assert "(p)assword" in view, res.out
    assert "show password" in view.lower(), res.out
    assert "(l)ogin" not in view, res.out
    assert "(u)rl" not in view, res.out


def test_item_view_omits_copy_section_when_nothing_copyable(home):
    make(home, add_lines("Bare", "", "", ""))
    res = run_env(home, [MASTER, "s", "Bare"], base_env(home))
    view = after_query(res.out)
    low = view.lower()
    assert "(l)ogin" not in view and "(p)assword" not in view and "(u)rl" not in view, res.out
    assert "copy" not in low, res.out
    assert "show password" not in low, res.out
    assert "edit" in low and "delete" in low


# ---------------------------------------------------------------- copy to clipboard

def test_copy_password_confirms_then_clears_after_ttl(home, tmp_path):
    add_github(home)
    clip = FakeClipboard(tmp_path)
    env = clip.apply(base_env(home))
    res = run_env(home, [MASTER, "s", "GitHub", "p", "b", "q"], env, timeout=55)
    assert res.code == 0, res.out
    view = after_query(res.out).lower()
    assert "copied" in view and "password" in view, res.out
    assert PW not in res.out, "password must not be printed when copying"
    entries = clip.entries()
    set_idx = [i for i, e in enumerate(entries) if e["value"].strip() == PW]
    assert set_idx, entries
    clears = [e for e in entries[set_idx[0] + 1:] if e["value"].strip() == ""]
    assert clears, entries
    delta = clears[0]["t"] - entries[set_idx[0]]["t"]
    assert 12 <= delta <= 30, f"clipboard cleared after {delta:.1f}s, expected ~15s"
    assert clip.content().strip() == ""


def test_copy_login_and_url(home, tmp_path):
    add_github(home)
    clip = FakeClipboard(tmp_path)
    env = clip.apply(base_env(home))
    res = run_env(home, [MASTER, "s", "GitHub", "l", "u", "b", "q"], env, timeout=58)
    assert res.code == 0, res.out
    values = [e["value"].strip() for e in clip.sets()]
    assert LOGIN in values, clip.entries()
    assert URL in values, clip.entries()
    assert values.index(LOGIN) < values.index(URL)
    low = after_query(res.out).lower()
    assert "login" in low and "url" in low and "copied" in low
    assert clip.content().strip() == ""


def test_copy_does_not_clear_clipboard_changed_by_other_app(home, tmp_path):
    add_github(home)
    clip = FakeClipboard(tmp_path, hijack=HIJACK)
    env = clip.apply(base_env(home))
    res = run_env(home, [MASTER, "s", "GitHub", "p", "b", "q"], env, timeout=55)
    assert res.code == 0, res.out
    assert any(e["value"].strip() == PW for e in clip.entries()), clip.entries()
    assert clip.content() == HIJACK, clip.entries()


def test_ctrl_c_during_clipboard_countdown_clears_immediately(home, tmp_path, live_procs):
    add_github(home)
    clip = FakeClipboard(tmp_path)
    env = clip.apply(base_env(home))
    app = Live(home, env)
    live_procs.append(app)
    app.send(MASTER, "s", "GitHub", "p")
    assert app.wait_for(lambda o: "copied" in after_query(o).lower() if "search query" in o.lower() else False), app.out
    assert any(e["value"].strip() == PW for e in clip.entries()), clip.entries()
    time.sleep(0.5)
    t0 = time.monotonic()
    app.interrupt()
    deadline = t0 + 6
    while time.monotonic() < deadline and clip.content().strip() != "":
        time.sleep(0.05)
    elapsed = time.monotonic() - t0
    assert clip.content().strip() == "", clip.entries()
    assert elapsed < 6, elapsed
    app.send("b", "q")
    code = app.finish()
    assert code == 0, app.out
    assert "Traceback" not in app.out


def test_ctrl_c_during_countdown_keeps_changed_clipboard(home, tmp_path, live_procs):
    add_github(home)
    clip = FakeClipboard(tmp_path, hijack=HIJACK)
    env = clip.apply(base_env(home))
    app = Live(home, env)
    live_procs.append(app)
    app.send(MASTER, "s", "GitHub", "p")
    assert app.wait_for(lambda o: "copied" in o.lower()), app.out
    time.sleep(0.5)
    app.interrupt()
    app.send("b", "q")
    code = app.finish(timeout=30)
    assert code == 0, app.out
    assert clip.content() == HIJACK


def test_copy_without_clipboard_mechanism_prints_error(home, tmp_path):
    add_github(home)
    empty_bin = tmp_path / "emptybin"
    empty_bin.mkdir()
    env = base_env(home)
    env["PATH"] = str(empty_bin)
    res = run_env(home, [MASTER, "s", "GitHub", "p", "b", "q"], env, timeout=55)
    assert res.code == 0, res.out
    assert "Traceback" not in res.out
    view = after_query(res.out).lower()
    assert "error" in view, res.out


def test_copy_empty_password_says_nothing_to_copy(home, tmp_path):
    make(home, add_lines("NoPw", "https://np.example", "npuser", ""))
    clip = FakeClipboard(tmp_path)
    env = clip.apply(base_env(home))
    res = run_env(home, [MASTER, "s", "NoPw", "p", "b", "q"], env, timeout=40)
    assert res.code == 0, res.out
    view = after_query(res.out)
    low = view.lower()
    idx = low.find("nothing to copy")
    assert idx >= 0, res.out
    # still in item view: the item view prompt is shown again afterwards
    assert "(l)ogin" in view[idx:], res.out
    assert clip.sets() == [], clip.entries()


def test_copy_all_empty_fields_say_nothing_to_copy(home, tmp_path):
    make(home, add_lines("Bare", "", "", ""))
    clip = FakeClipboard(tmp_path)
    env = clip.apply(base_env(home))
    res = run_env(home, [MASTER, "s", "Bare", "l", "p", "u", "b", "q"], env, timeout=40)
    assert res.code == 0, res.out
    assert after_query(res.out).lower().count("nothing to copy") >= 3, res.out
    assert clip.sets() == [], clip.entries()


# ---------------------------------------------------------------- show password

def mask_runs_after_reveal(out, pw):
    idx = out.rfind(pw)
    assert idx >= 0, out
    tail = out[idx + len(pw):]
    return [len(m) for m in re.findall(r"\*{3,}", tail)]


def test_password_not_shown_without_o(home):
    add_github(home)
    res = run_env(home, [MASTER, "s", "GitHub", "b", "q"], base_env(home))
    assert PW not in res.out


@pytest.mark.parametrize("pw", ["Ab3$x", "Very-Long-Password-123!"])
def test_show_password_then_masks_without_revealing_length(home, pw):
    make(home, add_lines("Shown", "https://s.example", "suser", pw))
    start = time.monotonic()
    res = run_env(home, [MASTER, "s", "Shown", "o", "b", "q"], base_env(home), timeout=40)
    assert res.code == 0, res.out
    assert pw in res.out, res.out
    runs = mask_runs_after_reveal(res.out, pw)
    assert runs, res.out
    assert len(pw) not in runs, f"mask reveals password length: {runs}"
    assert time.monotonic() - start >= 4, "password must stay visible for the hide delay"
    # back in item view after hiding
    tail = res.out[res.out.rfind(pw):].lower()
    assert "edit" in tail


def test_ctrl_c_during_show_hides_immediately(home, live_procs):
    add_github(home)
    app = Live(home, base_env(home))
    live_procs.append(app)
    app.send(MASTER, "s", "GitHub", "o")
    assert app.wait_for(lambda o: PW in o), app.out
    time.sleep(0.3)
    t0 = time.monotonic()
    app.interrupt()
    hidden = app.wait_for(lambda o: bool(mask_runs_after_reveal(o, PW)), timeout=3.5)
    elapsed = time.monotonic() - t0
    assert hidden, app.out
    assert elapsed < 3.5, elapsed
    app.send("b", "q")
    code = app.finish()
    assert code == 0, app.out
    assert "Traceback" not in app.out


# ---------------------------------------------------------------- password suggestions

SUGGEST_RE = re.compile(r"suggest|generated password", re.IGNORECASE)


def suggestion_lines(out):
    return [l for l in out.splitlines() if SUGGEST_RE.search(l)]


def test_add_shows_suggestion_before_password_prompt(home):
    res = make(home, add_lines("S1", "https://s1.example", "u1", "typed-pw-1"))
    lines = suggestion_lines(res.out)
    assert len(lines) == 1, res.out
    low = res.out.lower()
    login_idx = low.find("login:")
    m = SUGGEST_RE.search(res.out)
    assert login_idx >= 0 and m.start() > login_idx, res.out
    rest = res.out[res.out.find("\n", m.start()):]
    notes_idx = rest.lower().find("notes")
    assert "password" in rest[:notes_idx].lower(), "real password prompt must follow"


def test_typed_password_is_stored_not_suggestion(home):
    make(home, add_lines("S1", "https://s1.example", "u1", "typed-pw-1"))
    res = run_env(home, [MASTER, "s", "S1", "o", "b", "q"], base_env(home), timeout=40)
    assert "typed-pw-1" in res.out, res.out


def test_consecutive_suggestions_differ(home):
    res = make(home, add_lines("S1", "", "u1", "pw1") + add_lines("S2", "", "u2", "pw2")
               + add_lines("S3", "", "u3", "pw3"))
    lines = suggestion_lines(res.out)
    assert len(lines) == 3, res.out
    assert lines[0] != lines[1] and lines[1] != lines[2], lines


def test_edit_password_shows_fresh_suggestion(home):
    add_github(home)
    res = make(home, ["s", "GitHub", "e", "p", "edited-pw-7", "b",
                      "s", "GitHub", "e", "p", "edited-pw-8", "b"])
    lines = suggestion_lines(res.out)
    assert len(lines) == 2, res.out
    assert lines[0] != lines[1]
    res2 = run_env(home, [MASTER, "s", "GitHub", "o", "b", "q"], base_env(home), timeout=40)
    assert "edited-pw-8" in res2.out, res2.out


# ---------------------------------------------------------------- tab completion (pty)

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b[\]P][^\x07\x1b]*(\x07|\x1b\\)?|\x1b[=>()][0-9A-Za-z]?")


def clean(text):
    text = ANSI_RE.sub("", text)
    return text.replace("\r", "").replace("\x07", "").replace("\x08", "")


class PtyApp:
    def __init__(self, home, env):
        import pty
        try:
            pid, fd = pty.fork()
        except OSError as exc:
            pytest.skip(f"cannot allocate a pseudo-terminal: {exc}")
        if pid == 0:  # child
            try:
                os.chdir(str(home))
                os.execve(sys.executable, [sys.executable, str(SCRIPT)], env)
            finally:
                os._exit(127)
        self.pid, self.fd = pid, fd
        try:
            import fcntl
            import struct
            import termios
            fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 200, 0, 0))
        except Exception:
            pass
        self.raw = b""
        self.pos = 0
        self.eof = False

    @property
    def text(self):
        return clean(self.raw.decode("utf-8", "replace"))

    def _pump(self, timeout):
        if self.eof:
            time.sleep(min(timeout, 0.05))
            return
        r, _, _ = select.select([self.fd], [], [], timeout)
        if r:
            try:
                chunk = os.read(self.fd, 4096)
            except OSError:
                chunk = b""
            if chunk:
                self.raw += chunk
            else:
                self.eof = True

    def expect(self, pattern, timeout=20):
        rx = re.compile(pattern)
        deadline = time.monotonic() + timeout
        while True:
            m = rx.search(self.text, self.pos)
            if m:
                self.pos = m.end()
                return m
            if time.monotonic() >= deadline:
                return None
            self._pump(0.05)

    def must(self, pattern, timeout=20):
        m = self.expect(pattern, timeout)
        assert m, f"did not see {pattern!r}; output:\n{self.text}"
        return m

    def ends_with(self, pattern, timeout=20):
        rx = re.compile(pattern + r"\s*\Z")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if rx.search(self.text):
                self.pos = len(self.text)
                return True
            self._pump(0.05)
        return False

    def send(self, s):
        os.write(self.fd, s.encode("utf-8"))

    def unlock(self):
        assert self.ends_with(r"master key:"), self.text
        time.sleep(0.2)
        self.send(MASTER + "\r")
        self.must(r"saved in the vault")
        self.must(r"> ")

    def wait_exit(self, timeout=20):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.pid = None
                return os.waitstatus_to_exitcode(status)
            self._pump(0.05)
        return None

    def close(self):
        if self.pid:
            try:
                os.kill(self.pid, signal.SIGKILL)
                os.waitpid(self.pid, 0)
            except OSError:
                pass
            self.pid = None
        try:
            os.close(self.fd)
        except OSError:
            pass


@pytest.fixture
def ptys():
    apps = []
    yield apps
    for a in apps:
        a.close()


def pty_env(home):
    env = base_env(home)
    env["TERM"] = "xterm"
    return env


ZETA = "Zeta #1 @home? x"


def test_search_tab_completes_name_with_special_chars(home, ptys):
    if not hasattr(os, "fork"):
        pytest.skip("pty needed")
    make(home, add_lines(ZETA, "https://z.example", "zuser", "p1"))
    # "Other" has a login containing the partial term, so the uncompleted
    # partial would match two secrets; the completed name matches only one.
    make(home, add_lines("Other", "https://o.example", "Zeta #1 @h", "p2"))
    app = PtyApp(home, pty_env(home))
    ptys.append(app)
    app.unlock()
    app.send("s\r")
    app.must(r"(?i)search query")
    time.sleep(0.3)
    app.send("Zeta #1 @h\t")
    app.expect(re.escape("ome? x"), timeout=5)
    time.sleep(0.3)
    app.send("\r")
    m = app.must(r"(?i)choose|edit")
    assert m.group(0).lower() == "edit", app.text
    assert "Other" not in app.text[app.text.rfind("search query"):], app.text
    app.send("b\r")
    app.must(r"saved in the vault")
    app.must(r"> ")
    app.send("q\r")
    assert app.wait_exit() == 0, app.text


def test_search_tab_completes_prefix_with_space(home, ptys):
    if not hasattr(os, "fork"):
        pytest.skip("pty needed")
    make(home, add_lines("My Bank #2", "https://bank.example", "banker", "p1"))
    make(home, add_lines("Mail", "https://mail.example", "My Ba", "p2"))
    app = PtyApp(home, pty_env(home))
    ptys.append(app)
    app.unlock()
    app.send("s\r")
    app.must(r"(?i)search query")
    time.sleep(0.3)
    app.send("My Ba\t")
    app.expect(re.escape("nk #2"), timeout=5)
    time.sleep(0.3)
    app.send("\r")
    m = app.must(r"(?i)choose|edit")
    assert m.group(0).lower() == "edit", app.text
    app.send("b\r")
    app.must(r"saved in the vault")
    app.must(r"> ")
    app.send("q\r")
    assert app.wait_exit() == 0, app.text


def test_login_prompt_tab_completes_existing_login(home, ptys):
    if not hasattr(os, "fork"):
        pytest.skip("pty needed")
    make(home, add_lines("First", "", "bob#1@x?.org", "p1"))
    app = PtyApp(home, pty_env(home))
    ptys.append(app)
    app.unlock()
    app.send("a\r")
    app.must(r"Name:")
    time.sleep(0.2)
    app.send("Second\r")
    app.must(r"URL:")
    time.sleep(0.2)
    app.send("\r")
    app.must(r"Login:")
    time.sleep(0.3)
    app.send("bob#1@\t")
    app.expect(re.escape("x?.org"), timeout=5)
    time.sleep(0.3)
    app.send("\r")
    assert app.ends_with(r"(?i)password:"), app.text
    time.sleep(0.3)
    app.send("pw2\r")
    app.must(r"(?i)notes")
    time.sleep(0.2)
    app.send("\r")
    app.must(r"2 saved in the vault")
    app.must(r"> ")
    app.send("q\r")
    assert app.wait_exit() == 0, app.text
    res = run_env(home, [MASTER, "all", "b", "q"], base_env(home))
    rows = [l for l in res.out.splitlines() if "Second" in l and "|" in l]
    assert rows and "bob#1@x?.org" in rows[-1], res.out
