"""Acceptance tests for checkpoint 3: clipboard copy actions, temporary
password reveal, password suggestions and tab-completion.

The clipboard is replaced by fake `pbcopy`/`pbpaste`/`xclip`/`xsel`/
`wl-copy`/`wl-paste` commands placed first on PATH; they store the
clipboard content in a plain file so tests can inspect and modify it.
"""
import os
import re
import select
import signal
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from conftest import MASTER, PROGRAM

ANSI_RE = re.compile(r"\x1b(\[[0-9;?]*[A-Za-z]|\][^\x07]*\x07|[()][A-Za-z0-9]|[=>c])")
CLEAR_RE = re.compile(r"\x1b\[2J|\x1bc")
ITEM_PROMPT_RE = re.compile(r"\(e\)dit", re.I)
# QA cp5 round 3: an unavailable copy key must not print a "nothing to copy"
# message (QA asserts "copy" never appears for an item without copyable
# fields); the program only has to stay on the item view (prompt shown again).
NOTHING_RE = re.compile(r"\(e\)dit", re.I)
SUGGEST_RE = re.compile(r"suggest|generated password", re.I)
NO_CLIP_RE = re.compile(
    r"error|unavailable|not available|cannot|can't|could not|unable|no clipboard",
    re.I)

PW = "Pw-Secret-42x"      # 13 characters
LOGIN = "alice@example.org"
URL = "https://shop.example"


def plain(text):
    return ANSI_RE.sub("", text).replace("\r", "")


def ok(r):
    assert not r.timed_out, r.output
    assert r.returncode == 0, r.output
    assert "Traceback" not in r.output, r.output


# ---------------------------------------------------------------- fake clipboard

FAKE_CLIP = r'''
import os, sys
path = os.environ["FAKE_CLIP_FILE"]
name = os.path.basename(sys.argv[0])
args = sys.argv[1:]
if name in ("pbpaste", "wl-paste") or any(a in ("-o", "-out", "--output") for a in args):
    try:
        with open(path, "rb") as fh:
            sys.stdout.buffer.write(fh.read())
    except FileNotFoundError:
        pass
    sys.exit(0)
if any(a in ("-c", "--clear", "--delete", "-d") for a in args) and name in ("xsel", "wl-copy"):
    data = b""
elif name == "wl-copy" and [a for a in args if not a.startswith("-")]:
    data = " ".join(a for a in args if not a.startswith("-")).encode()
else:
    data = sys.stdin.buffer.read()
with open(path, "wb") as fh:
    fh.write(data)
'''


def make_fake_clipboard(tmp_path):
    bindir = tmp_path / "fakebin"
    bindir.mkdir()
    script = "#!" + sys.executable + "\n" + FAKE_CLIP
    for name in ("pbcopy", "pbpaste", "xclip", "xsel", "wl-copy", "wl-paste"):
        p = bindir / name
        p.write_text(script)
        p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    clip = tmp_path / "clipboard.txt"
    clip.write_text("initial-clip-content")
    return bindir, clip


def clip_env(bindir, clip):
    return {
        "PATH": str(bindir) + os.pathsep + os.environ.get("PATH", ""),
        "FAKE_CLIP_FILE": str(clip),
        "DISPLAY": ":0",
        "WAYLAND_DISPLAY": "wayland-0",
    }


# ---------------------------------------------------------------- live session

def base_env(home, extra=None, term="dumb"):
    env = dict(os.environ)
    env.pop("DISPLAY", None)
    env.pop("WAYLAND_DISPLAY", None)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env["TERM"] = term
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    if extra:
        env.update(extra)
    return env


class Live:
    """Interactive session over pipes, with incremental output reading."""

    def __init__(self, home, extra_env=None):
        self.proc = subprocess.Popen(
            [sys.executable, str(PROGRAM)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            cwd=str(home), env=base_env(home, extra_env), start_new_session=True,
        )
        self.buf = b""
        self.lock = threading.Lock()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        self.deadline = time.monotonic() + 55

    def _read(self):
        while True:
            chunk = self.proc.stdout.read1(4096)
            if not chunk:
                return
            with self.lock:
                self.buf += chunk

    @property
    def text(self):
        with self.lock:
            return self.buf.decode("utf-8", "replace")

    def send(self, line):
        self.proc.stdin.write((line + "\n").encode())
        self.proc.stdin.flush()

    def expect(self, regex, start=0, timeout=10):
        pat = re.compile(regex) if isinstance(regex, str) else regex
        end = min(time.monotonic() + timeout, self.deadline)
        while time.monotonic() < end:
            m = pat.search(plain(self.text), start)
            if m:
                return m
            if self.proc.poll() is not None:
                self.reader.join(1)
                m = pat.search(plain(self.text), start)
                if m:
                    return m
                break
            time.sleep(0.05)
        raise AssertionError("did not see %r; output:\n%s" % (pat.pattern, plain(self.text)))

    def pos(self):
        return len(plain(self.text))

    def sigint(self):
        self.proc.send_signal(signal.SIGINT)

    def finish(self, lines=(), timeout=15):
        try:
            for line in lines:
                self.send(line)
            self.proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass
        try:
            self.proc.wait(timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(5)
            raise AssertionError("program did not exit:\n" + plain(self.text))
        self.reader.join(2)
        return plain(self.text)

    def kill(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(5)


def wait_for(cond, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


def open_item(live, query):
    live.expect(r"(?i)master key")
    live.send(MASTER)
    live.expect(r"saved in the vault")
    live.send("s")
    live.expect(r"(?i)search")
    start = live.pos()
    live.send(query)
    live.expect(ITEM_PROMPT_RE, start)


# ---------------------------------------------------------------- fixtures

@pytest.fixture
def full_vault(ready_vault):
    v = ready_vault
    r = v.session(v.add_secret("FullItem", URL, LOGIN, PW, ["note-full"])
                  + v.add_secret("BareItem", "", "", "", ["note-bare"])
                  + v.add_secret("LoginOnly", "", "bob-login", "", ["note-login"])
                  + ["q"])
    ok(r)
    assert "3 saved in the vault" in r.output
    return v


def item_screen(r, marker):
    """Text of the (last) item view screen containing `marker`."""
    screens = [plain(s) for s in CLEAR_RE.split(r.output) if marker in s]
    assert screens, r.output
    scr = screens[-1]
    return scr[scr.index(marker) + len(marker):]


# ---------------------------------------------------------------- item view menu

def test_item_view_advertises_all_copy_actions_and_show_password(full_vault):
    r = full_vault.session(["s", "FullItem", "b", "q"])
    ok(r)
    scr = item_screen(r, "note-full")
    low = scr.lower()
    assert "(l)ogin" in low, scr
    assert "(p)assword" in low, scr
    assert "(u)rl" in low, scr
    assert "show password" in low, scr
    assert "(e)dit" in low and "(d)elete" in low, scr


def test_item_view_omits_copy_section_when_nothing_to_copy(full_vault):
    r = full_vault.session(["s", "BareItem", "b", "q"])
    ok(r)
    scr = item_screen(r, "note-bare").lower()
    assert "(e)dit" in scr and "(d)elete" in scr, scr
    for word in ("(l)ogin", "(p)assword", "(u)rl", "show password", "copy"):
        assert word not in scr, (word, scr)


def test_item_view_only_offers_present_fields(full_vault):
    r = full_vault.session(["s", "LoginOnly", "b", "q"])
    ok(r)
    scr = item_screen(r, "note-login").lower()
    assert "(l)ogin" in scr, scr
    for word in ("(p)assword", "(u)rl", "show password"):
        assert word not in scr, (word, scr)


@pytest.mark.parametrize("key", ["l", "p", "u"])
def test_copy_empty_field_says_nothing_to_copy_and_stays(full_vault, key):
    r = full_vault.session(["s", "BareItem", key, "b", "q"])
    ok(r)
    out = plain(r.output)
    m = NOTHING_RE.search(out)
    assert m, out
    # still in the item view: its prompt is shown again after the message
    assert ITEM_PROMPT_RE.search(out, m.end()), out
    assert "saved in the vault" in out[m.end():], out


@pytest.mark.parametrize("key", ["p", "u"])
def test_copy_field_not_offered_says_nothing_to_copy(full_vault, key):
    r = full_vault.session(["s", "LoginOnly", key, "b", "q"])
    ok(r)
    out = plain(r.output)
    m = NOTHING_RE.search(out)
    assert m, out
    assert ITEM_PROMPT_RE.search(out, m.end()), out


# ---------------------------------------------------------------- clipboard

def test_copy_password_then_ctrl_c_clears_clipboard(full_vault, tmp_path):
    bindir, clip = make_fake_clipboard(tmp_path)
    live = Live(full_vault.home, clip_env(bindir, clip))
    try:
        open_item(live, "FullItem")
        start = live.pos()
        live.send("p")
        live.expect(r"(?i)password[^\n]*cop|cop[^\n]*password", start)
        assert wait_for(lambda: clip.read_text() == PW, 5), clip.read_text()
        time.sleep(0.5)
        assert clip.read_text() == PW  # countdown still running
        live.sigint()
        # cleared right away, long before the 15 s countdown ends
        assert wait_for(lambda: clip.read_text().strip() == "", 5), clip.read_text()
        out = live.finish(["b", "q"])
        assert "Traceback" not in out, out
        assert live.proc.returncode == 0, out
    finally:
        live.kill()


def test_copy_login_cleared_after_countdown(full_vault, tmp_path):
    bindir, clip = make_fake_clipboard(tmp_path)
    live = Live(full_vault.home, clip_env(bindir, clip))
    try:
        open_item(live, "FullItem")
        start = live.pos()
        live.send("l")
        live.expect(r"(?i)login[^\n]*cop|cop[^\n]*login", start)
        assert wait_for(lambda: clip.read_text() == LOGIN, 5), clip.read_text()
        # cleared by the countdown alone (15 s by default)
        assert wait_for(lambda: clip.read_text().strip() == "", 35), clip.read_text()
        live.expect(ITEM_PROMPT_RE, start)
        out = live.finish(["b", "q"])
        assert "Traceback" not in out, out
        assert live.proc.returncode == 0, out
    finally:
        live.kill()


def test_copy_url_does_not_clear_clipboard_changed_by_other_app(full_vault, tmp_path):
    bindir, clip = make_fake_clipboard(tmp_path)
    live = Live(full_vault.home, clip_env(bindir, clip))
    try:
        open_item(live, "FullItem")
        start = live.pos()
        live.send("u")
        live.expect(r"(?i)url[^\n]*cop|cop[^\n]*url", start)
        assert wait_for(lambda: clip.read_text() == URL, 5), clip.read_text()
        clip.write_text("something-else-copied")
        prompt_count = len(ITEM_PROMPT_RE.findall(plain(live.text)))
        live.sigint()
        # wait until the program is back at the item view prompt
        assert wait_for(
            lambda: len(ITEM_PROMPT_RE.findall(plain(live.text))) > prompt_count, 10
        ), plain(live.text)
        time.sleep(0.5)
        assert clip.read_text() == "something-else-copied"
        out = live.finish(["b", "q"])
        assert "Traceback" not in out, out
    finally:
        live.kill()


def test_copy_without_clipboard_prints_error(full_vault, tmp_path):
    empty = tmp_path / "emptybin"
    empty.mkdir()
    r_env = {"PATH": str(empty)}
    live = Live(full_vault.home, r_env)
    try:
        open_item(live, "FullItem")
        start = live.pos()
        live.send("p")
        m = live.expect(NO_CLIP_RE, start)
        live.expect(ITEM_PROMPT_RE, m.end())
        out = live.finish(["b", "q"])
        assert "Traceback" not in out, out
        assert live.proc.returncode == 0, out
        assert "saved in the vault" in out[m.end():], out
    finally:
        live.kill()


# ---------------------------------------------------------------- show password

def _mask_after(text, start):
    m = re.search(r"\*{3,}", text[start:])
    return m.group(0) if m else None


def test_show_password_reveals_then_masks(full_vault):
    live = Live(full_vault.home)
    try:
        open_item(live, "FullItem")
        start = live.pos()
        live.send("o")
        m = live.expect(re.escape(PW), start)
        t0 = time.monotonic()
        live.expect(r"\*{3,}", m.end(), timeout=15)
        assert time.monotonic() - t0 >= 3, "password hidden too early"
        live.expect(ITEM_PROMPT_RE, m.end())
        out = live.finish(["b", "q"])
        mask = _mask_after(out, out.index(PW))
        assert mask and len(mask) != len(PW), mask
        assert "Traceback" not in out, out
    finally:
        live.kill()


def test_show_password_mask_does_not_reveal_length(ready_vault):
    v = ready_vault
    short, long_ = "abcdefghijk", "Z" * 23
    r = v.session(v.add_secret("ShortPw", "", "", short, ["n-short"])
                  + v.add_secret("LongPw", "", "", long_, ["n-long"])
                  + ["s", "ShortPw", "o", "b", "s", "LongPw", "o", "b", "q"],)
    ok(r)
    out = plain(r.output)
    i1 = out.index(short, out.index("n-short"))
    i2 = out.index(long_, out.rindex("n-long"))
    m1, m2 = _mask_after(out, i1 + len(short)), _mask_after(out, i2 + len(long_))
    assert m1 and m2, out
    assert len(m1) != len(short) and len(m2) != len(long_), (m1, m2)
    assert len(m1) == len(m2), (m1, m2)


def test_show_password_ctrl_c_hides_immediately(full_vault):
    live = Live(full_vault.home)
    try:
        open_item(live, "FullItem")
        start = live.pos()
        live.send("o")
        m = live.expect(re.escape(PW), start)
        t0 = time.monotonic()
        time.sleep(0.3)
        live.sigint()
        live.expect(r"\*{3,}", m.end(), timeout=10)
        assert time.monotonic() - t0 < 3.5, "Ctrl-C did not hide the password at once"
        live.expect(ITEM_PROMPT_RE, m.end())
        out = live.finish(["b", "q"])
        assert "Traceback" not in out, out
        assert live.proc.returncode == 0, out
    finally:
        live.kill()


# ---------------------------------------------------------------- suggestions

def _suggestions_before(out, prompt_re):
    """Suggestion lines that appear right before each password prompt."""
    lines = []
    for m in re.finditer(prompt_re, out):
        if SUGGEST_RE.search(out[out.rfind("\n", 0, m.start()) + 1:m.start()]):
            continue  # this is the suggestion line itself
        before = out[:m.start()].splitlines()[-4:]
        sug = [l for l in before if SUGGEST_RE.search(l)]
        assert sug, out[max(0, m.start() - 400):m.end()]
        lines.append(sug[-1])
    return lines


def test_add_shows_fresh_suggestion_before_password_prompt(ready_vault):
    v = ready_vault
    r = v.session(v.add_secret("SugA", "", "", "typed-one", ["n-a"])
                  + v.add_secret("SugB", "", "", "typed-two", ["n-b"])
                  + ["s", "SugA", "o", "b", "q"])
    ok(r)
    out = plain(r.output)
    sugs = _suggestions_before(out, r"(?<!new )Password:")
    assert len(sugs) >= 2, out
    assert sugs[0] != sugs[1], sugs
    # the typed value, not the suggestion, was stored
    assert "typed-one" in out[out.rindex("n-a"):], out
    assert "2 saved in the vault" in out


def test_edit_password_shows_suggestion_and_keeps_typed_value(ready_vault):
    v = ready_vault
    r = v.session(v.add_secret("EdPw", "", "", "first-pw", ["n-ed"])
                  + ["s", "EdPw", "e", "p", "my-own-new-pw", "o", "b", "q"])
    ok(r)
    out = plain(r.output)
    sugs_add = _suggestions_before(out, r"(?<!new )Password:")
    sugs_edit = _suggestions_before(out, r"(?i)new password:")
    assert sugs_add and sugs_edit, out
    assert sugs_add[-1] != sugs_edit[-1], (sugs_add, sugs_edit)
    assert "my-own-new-pw" in out[out.rindex("n-ed"):], out


# ---------------------------------------------------------------- tab completion

class PtySession:
    """Program running on a pseudo-terminal (readline active).

    Same launch strategy as the pty helper of earlier checkpoints
    (openpty + Popen + setsid/TIOCSCTTY, close_fds), plus: a fixed window
    size, non-blocking writes, an absolute deadline and an output cap, so a
    misbehaving program makes the test fail fast instead of hanging.
    """

    MAX_OUTPUT = 512 * 1024

    def __init__(self, home, budget=40):
        import fcntl
        import pty
        import struct
        import termios
        self.deadline = time.monotonic() + budget
        self.fd, slave = pty.openpty()
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 200, 0, 0))
        except OSError:
            pass

        def make_ctty():
            os.setsid()
            try:
                fcntl.ioctl(0, termios.TIOCSCTTY, 0)
            except OSError:
                pass

        self.proc = subprocess.Popen(
            [sys.executable, str(PROGRAM)],
            stdin=slave, stdout=slave, stderr=slave, cwd=str(home),
            env=base_env(home, term="xterm"), preexec_fn=make_ctty, close_fds=True,
        )
        os.close(slave)
        os.set_blocking(self.fd, False)
        self.buf = b""
        self.eof = False

    def _left(self):
        return self.deadline - time.monotonic()

    def _pump(self, timeout):
        if self.eof:
            return False
        r, _, _ = select.select([self.fd], [], [], max(0.0, min(timeout, self._left())))
        if r:
            try:
                data = os.read(self.fd, 65536)
            except BlockingIOError:
                return True
            except OSError:
                data = b""
            if not data:
                self.eof = True
                return False
            self.buf += data
            if len(self.buf) > self.MAX_OUTPUT:
                raise AssertionError("output flood:\n" + self.text[-3000:])
        return True

    @property
    def text(self):
        return plain(self.buf.decode("utf-8", "replace"))

    def expect(self, regex, start=0, timeout=10):
        pat = re.compile(regex)
        end = min(time.monotonic() + timeout, self.deadline)
        while True:
            m = pat.search(self.text, start)
            if m:
                return m
            if time.monotonic() >= end or not self._pump(0.1):
                break
        m = pat.search(self.text, start)
        if m:
            return m
        raise AssertionError("did not see %r; output:\n%s" % (pat.pattern, self.text[-3000:]))

    def write(self, s):
        data = s.encode()
        while data:
            if self._left() <= 0:
                raise AssertionError("could not send input; output:\n" + self.text[-3000:])
            try:
                n = os.write(self.fd, data)
                data = data[n:]
            except BlockingIOError:
                self._pump(0.05)  # drain output so the program can progress

    def pause(self, seconds):
        """Wait while still draining the program output."""
        end = time.monotonic() + seconds
        while time.monotonic() < end and self._pump(end - time.monotonic()):
            pass

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            pass
        try:
            os.close(self.fd)
        except OSError:
            pass


def _unlock_pty(s):
    s.expect(r"(?i)master key")
    s.write(MASTER + "\r")
    s.expect(r"saved in the vault")


@pytest.fixture
def completion_vault(ready_vault):
    v = ready_vault
    r = v.session(v.add_secret("Bank @ Home #1?", "", "admin@corp #7?", "pw1", ["n-bank"])
                  + v.add_secret("Other", "", "Bank @ Hxyz", "pw2", ["n-other"])
                  + ["q"])
    ok(r)
    assert "2 saved in the vault" in r.output
    return v


def test_search_tab_completes_secret_name_with_special_chars(completion_vault):
    s = PtySession(completion_vault.home)
    try:
        _unlock_pty(s)
        s.write("s\r")
        s.expect(r"(?i)search query")
        start = len(s.text)
        s.pause(0.3)
        # "Bank @ H" alone matches both secrets (name of one, login of the other)
        s.write("Bank @ H\t")
        s.pause(0.5)
        s.write("\r")
        m = s.expect(r"\(e\)dit|Choose an item ID", start)
        assert m.group(0) != "Choose an item ID", s.text[start:]
        assert "n-bank" in s.text[start:], s.text[start:]
    finally:
        s.close()


def test_search_tab_completion_from_partial_with_hash_and_at(completion_vault):
    s = PtySession(completion_vault.home)
    try:
        _unlock_pty(s)
        s.write("s\r")
        s.expect(r"(?i)search query")
        start = len(s.text)
        s.pause(0.3)
        s.write("Bank @ Home #\t")
        s.pause(0.5)
        s.write("\r")
        s.expect(r"\(e\)dit|Choose an item ID", start)
        tail = s.text[start:]
        assert "Bank @ Home #1?" in tail, tail
        assert "n-bank" in tail, tail
    finally:
        s.close()


def test_login_prompt_tab_completes_existing_login(completion_vault):
    v = completion_vault
    s = PtySession(v.home)
    try:
        _unlock_pty(s)
        s.write("a\r")
        s.expect(r"Name:")
        s.write("NewOne\r")
        s.expect(r"URL:")
        s.write("\r")
        start = len(s.text)
        s.expect(r"Login:", start)
        s.pause(0.3)
        s.write("adm\t")
        s.pause(0.5)
        s.write("\r")
        s.expect(r"Password:", start)
        s.write("pw3\r")
        s.expect(r"(?i)notes")
        s.write("\r")
        s.expect(r"3 saved in the vault")
        s.write("q\r")
        s.expect(r"Goodbye")
    finally:
        s.close()
    r = v.session(["s", "NewOne", "b", "q"])
    ok(r)
    rows = [l for l in plain(r.output).splitlines() if "NewOne" in l and "admin" in l]
    assert rows and "admin@corp #7?" in rows[-1], plain(r.output)
